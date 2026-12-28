"""Use the real Mini App routes and a recording transport instead of a paid provider."""
import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from aiohttp.test_utils import TestClient, TestServer

from autoparser.config import Sources
from autoparser.miniapp import make_miniapp
from autoparser.model import SourceError
from autoparser.openai_chat import _cached_input, estimate_usd
from autoparser.store import Database
from autoparser.student_ai import StudentAI
from qwen_fixture import completion, message
from test_miniapp import ORIGIN, OWNER, TOKEN, signed_data
from test_saved_chats import request


def response(text='Ответ **Luna**'):
    return dict(status='completed', output=[
        dict(type='reasoning', summary=[]),
        dict(type='message', role='assistant', phase='commentary',
             content=[dict(type='output_text', text='Не итог')]),
        dict(type='message', role='assistant', status='completed',
             content=[dict(type='output_text', text=text)])],
        usage=dict(input_tokens=108, output_tokens=28, total_tokens=136, private='hidden'))


class OpenAIChatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.runtime = AsyncMock()
        self.runtime.complete.return_value = completion(message('Локальный ответ'))
        self.sent = []
        self.reply = httpx.Response(200, json=response())
        client = httpx.AsyncClient

        def transport(**kwargs):
            self.assertFalse(kwargs['trust_env'])
            self.assertFalse(kwargs['follow_redirects'])
            return client(transport=httpx.MockTransport(self.record), **kwargs)

        self.enterContext(patch('autoparser.openai_chat.httpx.AsyncClient', side_effect=transport))
        self.client = await self.start()

    async def start(self, key='sk-test-only', local=True):
        with patch.dict(os.environ, OPENAI_API_KEY=key):
            app = make_miniapp(self.db, Sources(), TOKEN, OWNER, ORIGIN, OWNER,
                               StudentAI(self.runtime) if local else None)
        client = TestClient(TestServer(app), headers={'Authorization': 'tma ' + signed_data(OWNER), 'Origin': ORIGIN})
        self.addAsyncCleanup(client.close)
        await client.start_server()
        return client

    async def record(self, req):
        self.assertEqual((req.method, str(req.url)), ('POST', 'https://api.openai.com/v1/responses'))
        self.assertEqual(req.headers['authorization'], 'Bearer sk-test-only')
        self.sent.append(json.loads(req.content))
        if isinstance(self.reply, Exception):
            raise self.reply
        if callable(self.reply):
            return await self.reply()
        return self.reply

    async def send(self, body, status=200):
        res = await self.client.post('/api/assistant', json=body)
        self.assertEqual(res.status, status, await res.text())
        self.assertNotIn('sk-test-only', await res.text())
        return await res.json()

    async def test_switch_keeps_actual_history_and_normalizes_old_local_receipts(self):
        url = '/api/chats/providers'
        self.assertEqual((await self.client.get(url, headers={'Authorization': ''})).status, 401)
        settings = await (await self.client.get(url)).json()
        self.assertTrue(settings['local']['enabled'])
        self.assertEqual(settings['api'], dict(enabled=True, host='api.openai.com', model='gpt-6-luna',
                                               models=['gpt-6-luna', 'gpt-5.6-luna']))
        first = request('Мой проект называется Маяк')
        local = await self.send(first)
        self.assertEqual(await self.send(first | dict(provider='local')), local)
        self.assertEqual(local['provider'], 'local')
        self.assertFalse(self.sent)
        cid = local['conversation_id']
        body = request('Как называется проект?', cid, local['revision']) | dict(provider='api', poll=True)
        api = await self.send(body)
        self.assertEqual(api['provider'], 'api')
        self.assertEqual(api['model'], 'gpt-6-luna')
        self.assertEqual(api['answer'], 'Ответ **Luna**')
        self.assertIn('<strong>Luna</strong>', api['answer_html'])
        self.assertEqual(api['usage'], dict(input_tokens=108, output_tokens=28, total_tokens=136))
        self.assertIsNone(api['cost_usd'])
        self.assertAlmostEqual(api['estimated_cost_usd'], .0000248, places=9)
        self.assertEqual(api['model_calls'], 1)
        self.assertEqual(api['conversation_id'], cid)
        sent, = self.sent
        self.assertEqual(set(sent), {'input', 'model', 'store', 'reasoning', 'max_output_tokens',
                                     'prompt_cache_options'})
        self.assertEqual(sent['prompt_cache_options'], {'mode': 'implicit', 'ttl': '30m'})
        self.assertFalse(sent['store'])
        self.assertEqual(sent['model'], 'gpt-6-luna')
        self.assertEqual(sent['reasoning'], {'effort': 'low'})
        self.assertEqual([m['role'] for m in sent['input']], ['system', 'user', 'assistant', 'user'])
        self.assertEqual([m['content'] for m in sent['input'][1:]],
                         [first['question'], local['answer'], body['question']])
        self.assertEqual(await self.send(body | dict(api_model='gpt-6-luna')), api)
        await self.send(body | dict(provider='local'), 409)
        await self.send(body | dict(api_model='gpt-5.6-luna'), 409)
        self.assertEqual(len(self.sent), 1)
        third = await self.send(request('Ещё раз', cid, api['revision']) | dict(provider='local'))
        self.assertEqual(third['provider'], 'local')
        self.assertEqual(self.runtime.complete.call_args.args[0]['messages'][-2]['content'], api['answer'])
        self.assertEqual(self.runtime.complete.await_count, 2)
        self.assertEqual(len(self.sent), 1)
        detail = await (await self.client.get('/api/chats/' + cid)).json()
        self.assertNotIn('sk-test-only', json.dumps(detail))
        self.assertEqual([t['result']['provider'] for t in detail['turns']], ['local', 'api', 'local'])

    async def test_external_only_explicitly_chosen_files_and_removal(self):
        self.client = await self.start(local=False)
        self.assertFalse((await (await self.client.get('/api/chats/providers')).json())['local']['enabled'])
        await self.send(request('Без локальной модели'), 422)
        cid = (await (await self.client.post('/api/chats', json={})).json())['id']
        path = '/api/chats/' + cid + '/files'
        file = await self.client.post(path + '?revision=0&filename=plan.md', data=b'Nova-814')
        self.assertEqual(file.status, 200, await file.text())
        self.assertFalse(self.sent)
        body = request('Перескажи plan.md', cid, 1) | dict(provider='api', api_model='gpt-5.6-luna', reasoning=True)
        self.reply = httpx.Response(200, json=response('Nova-814'))
        result = await self.send(body)
        self.assertEqual(result['model'], 'gpt-5.6-luna')
        self.assertEqual(self.sent[0]['model'], result['model'])
        self.assertEqual(self.sent[0]['reasoning'], {'effort': 'medium'})
        self.assertIn('Nova-814', self.sent[0]['input'][-1]['content'])
        self.assertEqual(self.sent[0]['prompt_cache_options'], {'mode': 'explicit', 'ttl': '30m'})
        self.assertNotIn('prompt_cache_breakpoint', json.dumps(self.sent[0]))
        self.assertEqual(result['sources'][0]['filename'], 'plan.md')
        self.reply = httpx.Response(200, json=response('Нет данных'))
        await self.send(request('Отдельный чат') | dict(provider='api'))
        self.assertNotIn('Nova-814', json.dumps(self.sent[-1]))
        deleted = await self.client.post(path + '/' + (await file.json())['id'] + '/delete', json=dict(revision=2))
        self.assertEqual(deleted.status, 200)
        await self.send(request('Что осталось?', cid, 3) | dict(provider='api'))
        self.assertNotIn('Nova-814', json.dumps(self.sent[-1]))
        self.assertNotIn('plan.md', json.dumps(self.sent[-1]))
        self.runtime.complete.assert_not_awaited()

    async def test_stale_tab_never_sends_unseen_file_or_replays_with_changed_revision(self):
        first = await self.send(request('Первый вопрос'))
        cid = first['conversation_id']
        path = '/api/chats/' + cid
        other = await self.start()
        upload = await other.post(path + '/files?filename=private.txt&revision=1', data=b'Hidden content')
        self.assertEqual(upload.status, 200, await upload.text())
        file = await upload.json()
        self.assertEqual(file['revision'], 2)
        question = request('Что написано в файле?', cid)
        for variant in (question, question | dict(revision=first['revision'])):
            await self.send(variant | dict(provider='api'), 409)
            await self.send(variant, 409)
        for invalid in [True, -1, 2.0, '2', None]:
            await self.send(question | dict(provider='api', revision=invalid), 400)
        for params in [{}, dict(revision=1)]:
            detached = await self.client.post(path + '/files/' + file['id'] + '/delete', json=params)
            self.assertEqual(detached.status, 409)
            attached = await self.client.post(path + '/files?filename=x.txt', params=params, data=b'Unexpected')
            self.assertEqual(attached.status, 409)
        self.assertEqual(self.runtime.complete.await_count, 1)
        self.assertFalse(self.sent)
        detail = await (await self.client.get(path)).json()
        self.assertEqual(detail['file_count'], 1)
        current = question | dict(provider='api', revision=detail['revision'])
        result = await self.send(current)
        self.assertIn('Hidden content', str(self.sent))
        removed = await other.post(path + '/files/' + file['id'] + '/delete', json=dict(revision=result['revision']))
        self.assertEqual(removed.status, 200)
        self.assertEqual(await self.send(current), result)
        await self.send(current | dict(revision=4), 409)
        self.assertEqual(len(self.sent), 1)
        rows = (await (await self.client.get('/api/chats/metrics')).json())['models']
        self.assertEqual(len(rows), 2)
        api = next(row for row in rows if row['model'] == result['model'])
        self.assertEqual(api['replies'], 1)
        self.assertEqual(api['estimated_usd'], result['estimated_cost_usd'])

    async def test_queued_api_rechecks_after_provider_lock_is_released(self):
        created = await (await self.client.post('/api/chats', json={})).json()
        cid = created['id']
        gate = asyncio.Event()

        async def hold():
            await gate.wait()
            return httpx.Response(200, json=response())

        self.reply = hold
        blocker = request('Первый') | dict(provider='api', poll=True)
        queued = request('Что в файле?', cid, 0) | dict(provider='api', poll=True)
        with patch('autoparser.chat_routes.POLL_SECONDS', .01):
            await self.send(blocker, 202)
            await self.send(queued, 202)
            with patch('autoparser.file_upload.extract_isolated', return_value=[['x.txt', 1, 'Secret']]):
                upload = await self.client.post(f'/api/chats/{cid}/files?filename=x.txt&revision=0', data=b'Secret')
                self.assertEqual(upload.status, 200)
        gate.set()
        self.assertEqual((await self.client.get('/api/chats/requests/' + blocker['request_id'])).status, 200)
        self.assertEqual((await self.client.get('/api/chats/requests/' + queued['request_id'])).status, 409)
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn('Secret', str(self.sent))

    async def test_detach_during_file_ranking_prevents_paid_call(self):
        created = await (await self.client.post('/api/chats', json={})).json()
        cid = created['id']
        path = f'/api/chats/{cid}/files'
        with patch('autoparser.file_upload.extract_isolated', return_value=[['x.txt', 1, 'Secret']]):
            file = await (await self.client.post(path + '?filename=x.txt&revision=0', data=b'Secret')).json()

        async def rank_and_detach(rank, *args, **kwargs):
            ranked = rank(*args, **kwargs)
            removed = await self.client.post(path + '/' + file['id'] + '/delete', json=dict(revision=1))
            self.assertEqual(removed.status, 200)
            return ranked

        with patch('autoparser.chat_context.asyncio') as runtime:
            runtime.to_thread = rank_and_detach
            await self.send(request('Перескажи x.txt', cid, 1) | dict(provider='api'), 409)
        self.assertFalse(self.sent)

    async def test_disabled_invalid_study_and_failed_local_never_send(self):
        self.runtime.complete.side_effect = SourceError('Локальная ошибка')
        await self.send(request('Тест'), 422)
        for extra in [dict(provider='cloud'), dict(provider=None), dict(provider=['api']),
                      dict(api_model='gpt-6-luna'), dict(provider='api', api_model='other'),
                      dict(provider='api', api_model=[]), dict(provider='api', api_key='unexpected'),
                      dict(provider='api', base_url='https://invalid.test'), dict(provider='api', mode='study')]:
            await self.send(request('Тест') | extra, 400)
        await self.send(dict(question='Личный вопрос', provider='api'), 400)
        self.client = await self.start(key='')
        self.assertFalse((await (await self.client.get('/api/chats/providers')).json())['api']['enabled'])
        await self.send(request('Тест') | dict(provider='api'), 503)
        self.assertEqual(self.runtime.complete.await_count, 1)
        self.assertFalse(self.sent)

    async def test_reported_cache_usage_and_no_invented_price(self):
        data = response()
        data['usage'] = dict(input_tokens=2400, output_tokens=100, total_tokens=2500,
                             input_tokens_details=dict(cached_tokens=1600, cache_write_tokens=400),
                             output_tokens_details=dict(reasoning_tokens=60))
        self.reply = httpx.Response(200, json=data)
        answer = await self.send(request('Цена') | dict(provider='api'))
        self.assertEqual(answer['usage']['cached_tokens'], 1600)
        self.assertEqual(answer['usage']['cache_write_tokens'], 400)
        self.assertEqual(answer['estimated_cost_usd'], .000156)
        self.assertEqual(estimate_usd('gpt-5.6-luna', answer['usage']), .000332)
        self.assertIsNone(estimate_usd('gpt-6-luna', dict(input_tokens=3, output_tokens=2, cached_tokens=4)))
        data.pop('usage')
        self.reply = httpx.Response(200, json=data)
        answer = await self.send(request('Без учёта токенов') | dict(provider='api'))
        self.assertNotIn('estimated_cost_usd', answer)
        self.assertIsNone(answer['cost_usd'])
        row, = (await (await self.client.get('/api/chats/metrics')).json())['models']
        self.assertEqual(row['unpriced'], 1)
        self.assertAlmostEqual(row['estimated_usd'], .000156)

    def test_explicit_caching_only_marks_reusable_prefix_of_file_turn(self):
        from autoparser.chat_context import FILE_PREFIX
        history = [dict(role=role, content=str(i)) for i in range(10) for role in ('user', 'assistant')]
        messages = [dict(role='system', content='Правила'), *history,
                    dict(role='user', content=FILE_PREFIX + 'Файл')]
        items, cache = _cached_input(messages)
        self.assertEqual(cache['mode'], 'explicit')
        self.assertEqual(items[-1], messages[-1])
        self.assertTrue(all(isinstance(m['content'], str) for m in messages))
        marked = [m for m in items if isinstance(m['content'], list)]
        self.assertEqual([m['content'][0]['text'] for m in marked], ['6', '7', '8', '9'])
        self.assertTrue(all(m['role'] == 'user' and
                            m['content'][0]['prompt_cache_breakpoint'] == {'mode': 'explicit'} for m in marked))

    async def test_errors_never_retry_leak_fall_back_or_save(self):
        for reply in [httpx.ReadTimeout('sk-test-only'), httpx.ConnectError('sk-test-only'),
                      *[httpx.Response(code, text='sk-test-only') for code in (302, 400, 401, 403, 404, 429, 503, 200)],
                      *[httpx.Response(200, json=value) for value in (None, {}, {'status': 'incomplete'},
                        response('  '), response() | dict(output=[dict(type='function_call')]))]]:
            with self.subTest(reply=reply):
                self.reply = reply
                before = len(self.sent)
                await self.send(request('Вопрос') | dict(provider='api'), 422)
                self.assertEqual(len(self.sent), before + 1)
        self.runtime.complete.assert_not_awaited()
        self.assertEqual((await (await self.client.get('/api/chats')).json())['chats'], [])

    async def test_duplicate_poll_and_cross_provider_conflict(self):
        cid = (await (await self.client.post('/api/chats', json={})).json())['id']
        gate = asyncio.Event()

        async def hold():
            await gate.wait()
            return httpx.Response(200, json=response())

        self.reply = hold
        body = request('Кто там?', cid, 0) | dict(provider='api', poll=True)
        with patch('autoparser.chat_routes.POLL_SECONDS', .01):
            pending = await self.send(body, 202)
            self.assertEqual(await self.send(body, 202), pending)
            await self.send(body | dict(provider='local'), 409)
            await self.send(request('В тот же чат', cid, 0), 409)
            await asyncio.wait_for(self.send(request('Отдельно локально')), 5)
        gate.set()
        result = await (await self.client.get('/api/chats/requests/' + body['request_id'])).json()
        self.assertEqual(result['answer'], 'Ответ **Luna**')
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.runtime.complete.await_count, 1)
