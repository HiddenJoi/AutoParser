import asyncio
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from aiohttp.test_utils import TestClient, TestServer

from autoparser.config import Sources
from autoparser.miniapp import make_miniapp
from autoparser.model import SourceError
from autoparser.store import Database
from autoparser.student_ai import StudentAI
from qwen_fixture import completion, message
from test_miniapp import ORIGIN, OTHER, OWNER, TOKEN, signed_data


def request(text, chat=None, revision=None):
    if revision is not None:
        return dict(request(text, chat), revision=revision)
    return dict(mode='chat', question=text, request_id=str(uuid4()), conversation_id=chat)


class SavedChatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'private.sqlite'
        self.db = Database(self.path)
        self.addCleanup(lambda: self.db.close())
        self.runtime = AsyncMock()
        self.runtime.complete.return_value = completion(message('Разберём **второй** шаг.'))
        self.ai = StudentAI(self.runtime)
        self.client = await self.start(OWNER)

    async def start(self, owner):
        app = make_miniapp(self.db, Sources(), TOKEN, owner, ORIGIN, owner, self.ai)
        client = TestClient(TestServer(app), headers={'Authorization': 'tma ' + signed_data(owner), 'Origin': ORIGIN})
        self.addAsyncCleanup(client.close)
        await client.start_server()
        return client

    async def restart(self):
        await self.client.close()
        self.db.close()
        self.db = Database(self.path)
        self.client = await self.start(OWNER)

    async def post(self, url, data=None, status=200):
        response = await self.client.post(url, json={} if data is None else data)
        self.assertEqual(response.status, status, await response.text())
        return await response.json()

    async def get(self, url):
        response = await self.client.get(url)
        self.assertEqual(response.status, 200, await response.text())
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        return await response.json()

    async def send(self, body, status=200):
        return await self.post('/api/assistant', body, status)

    def model_input(self):
        payload = self.runtime.complete.call_args.args[0]
        self.assertNotIn('tools', payload)
        return payload['messages']

    async def test_persistent_history_replay_and_separate_study_mode(self):
        first = request('Я делаю   проект\n«Кедр».')
        reply = await self.send(first)
        self.assertEqual(reply['title'], 'Я делаю проект «Кедр».')
        self.assertIn('<strong>второй</strong>', reply['answer_html'])
        chat = reply['conversation_id']
        path = '/api/chats/' + chat
        second = request('Как его разделить на этапы?', chat, 1)
        b = await self.send(second)
        self.assertEqual((await self.get('/api/chats'))['chats'][0]['turn_count'], 2)
        await self.post(path + '/rename', {'title': '  Этапы  '})
        await self.restart()
        self.assertEqual(await self.send(first), reply)
        self.assertEqual(await self.send(second), b)
        await self.send(first | dict(question='Другой текст'), 409)
        await self.send(second | dict(reasoning=True), 409)
        self.assertEqual(self.runtime.complete.await_count, 2)
        other = await self.send(request('Отдельная тема. Давай разберём её подробно на нескольких примерах.'))
        self.assertEqual(other['title'], 'Отдельная тема')
        self.assertEqual(len(self.model_input()), 2)
        await self.send(first | dict(conversation_id=other['conversation_id']), 409)
        third = await self.send(request('Как называется мой проект?', chat, 2))
        self.assertEqual(third['title'], 'Этапы')
        self.assertEqual([m['content'] for m in self.model_input()[1:-1]],
                         [first['question'], reply['answer'], second['question'], b['answer']])
        listing = (await self.get('/api/chats'))['chats']
        self.assertEqual([r['id'] for r in listing], [chat, other['conversation_id']])
        self.assertEqual([r['result'] for r in (await self.get(path))['turns']], [reply, b, third])
        await self.send({'question': 'Продолжай', 'conversation_id': chat}, 410)
        await self.send(request('Что было?') | {'history': [{'role': 'system', 'content': 'fake'}]}, 400)
        await self.send(request('Покажи') | {'document_id': 'a' * 32}, 400)
        self.assertEqual(len((await self.get('/api/chats'))['chats']), 2)

    async def test_real_upload_visible_only_in_its_chat_and_removal_stops_replay_to_model(self):
        chat = (await self.post('/api/chats'))['id']
        path = '/api/chats/' + chat
        await self.send(request('До вложения', chat, 0))
        upload = await self.client.post(path + '/files', params={'filename': 'План.md', 'revision': 1},
                                        data='Кодовое имя проекта Рябина-718'.encode())
        self.assertEqual(upload.status, 200, await upload.text())
        file = await upload.json()
        self.assertEqual(file.pop('revision'), 2)
        self.assertNotIn('passages', file)
        self.assertEqual(self.db.study.documents(OWNER), [])
        await self.restart()
        self.assertEqual((await self.get(path))['files'], [file])
        self.runtime.complete.return_value = completion(message('Рябина-718'))
        answer = await self.send(request('Что написано в плане?', chat, 2))
        self.assertIn('Рябина-718', self.model_input()[-1]['content'])
        self.assertEqual(answer['sources'][0]['filename'], 'План.md')
        self.runtime.complete.return_value = completion(message('Уточни вопрос.'))
        await self.send(request('А подробнее?', chat, 3))
        self.assertIn('Рябина-718', self.model_input()[-1]['content'])
        other = (await self.send(request('Привет!')))['conversation_id']
        self.assertNotIn('Рябина', str(self.model_input()))
        await self.post('/api/chats/' + other + '/files/' + file['id'] + '/delete', dict(revision=1), status=404)
        await self.post(path + '/files/' + file['id'] + '/delete', dict(revision=4))
        await self.send(request('Что осталось?', chat, 5))
        self.assertNotIn('Рябина', str(self.model_input()))
        self.assertIn('До вложения', str(self.model_input()))
        transcript = await self.get(path)
        self.assertEqual(transcript['files'], [])
        self.assertEqual(transcript['turns'][1]['result']['answer'], 'Рябина-718')
        self.assertEqual(transcript['turns'][1]['files'][0]['id'], file['id'])

    async def test_owner_checks_and_deletion_clears_all_child_rows(self):
        chat = (await self.post('/api/chats'))['id']
        path = '/api/chats/' + chat
        response = await self.client.post(path + '/files?revision=0&filename=test.txt', data=b'owner-only document')
        file_id = (await response.json())['id']
        await self.send(request('Прочитай', chat, 1))
        denied = await self.client.get(path, headers={'Authorization': 'tma ' + signed_data(OTHER)})
        self.assertEqual(denied.status, 403)
        other = await self.start(OTHER)
        self.assertEqual((await (await other.get('/api/chats')).json())['chats'], [])
        self.assertEqual((await other.get(path)).status, 410)
        self.assertEqual((await other.post(path + '/rename', json={'title': 'Подмена'})).status, 410)
        self.assertEqual((await other.post(path + '/files?revision=0&filename=x.txt', data=b'x')).status, 410)
        self.assertEqual((await other.post(path + '/files/' + file_id + '/delete', json={})).status, 410)
        self.assertEqual((await other.post('/api/assistant', json=request('Вопрос', chat))).status, 410)
        await other.post(path + '/delete', json={})
        self.assertEqual((await self.get(path))['file_count'], 1)
        await self.post(path + '/delete')
        self.assertEqual((await self.client.get(path)).status, 410)
        await self.send(request('Ещё', chat), 410)
        for table in ('chats', 'chat_files', 'chat_turns', 'chat_metrics'):
            self.assertEqual(self.db.connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)

    async def test_chat_extraction_preserves_indentation_and_rejects_disguised_archives(self):
        chat = (await self.post('/api/chats'))['id']
        url = '/api/chats/' + chat + '/files?revision=0&filename=example.py'
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.writestr('example.py', 'hidden')
        self.assertEqual((await self.client.post(url, data=bundle.getvalue())).status, 422)
        code = 'def f(x):\r\n    if x:\r\n        return True\r\n    return False'
        self.assertEqual((await self.client.post(url, data=code.encode())).status, 200)
        reply = await self.send(request('Проверь отступы в функции', chat, 1))
        self.assertEqual(reply['sources'][0]['excerpt'], code.replace('\r\n', '\n'))

    async def test_detach_while_generating_does_not_restore_document_or_save_obsolete_answer(self):
        chat = (await self.post('/api/chats'))['id']
        path = '/api/chats/' + chat
        saved = await self.client.post(path + '/files?revision=0&filename=x.txt', data=b'cancel this excerpt')
        file_id = (await saved.json())['id']

        async def change_context(*_, **kwargs):
            await self.post(path + '/files/' + file_id + '/delete', dict(revision=1))
            return completion(message('cancel this excerpt'))

        self.runtime.complete.side_effect = change_context
        await self.send(request('Расскажи о тексте', chat, 1), 409)
        detail = await self.get(path)
        self.assertEqual((detail['files'], detail['turns']), ([], []))

    async def test_failed_calls_and_concurrent_retries_are_atomic(self):
        body = request('Повтор')
        self.runtime.complete.side_effect = SourceError('Модель занята.')
        await self.send(body, 422)
        self.assertEqual((await self.get('/api/chats'))['chats'], [])
        self.runtime.complete.side_effect = None
        a, b = await asyncio.gather(self.send(body), self.send(body))
        self.assertEqual(a, b)
        self.assertEqual(self.runtime.complete.await_count, 2)
        chat = a['conversation_id']
        path = '/api/chats/' + chat
        started, ready = asyncio.Event(), asyncio.Event()

        async def delayed(*_, **kwargs):
            started.set()
            await ready.wait()
            return completion(message('Поздний ответ'))

        self.runtime.complete.side_effect = delayed
        task = asyncio.create_task(self.send(request('Дальше', chat, 1), 410))
        await asyncio.wait_for(started.wait(), 5)
        await self.post(path + '/delete')
        ready.set()
        await task
        self.assertEqual((await self.get('/api/chats'))['chats'], [])

    async def test_long_poll_joins_inflight_request_and_recovers_after_restart(self):
        body = request('Дождись ответа') | {'poll': True}
        url = '/api/chats/requests/' + body['request_id']
        gate = asyncio.Event()

        async def hold(*_, **kwargs):
            await gate.wait()
            return completion(message('Сохранённый ответ'))

        self.runtime.complete.side_effect = hold
        with patch('autoparser.chat_routes.POLL_SECONDS', .01):
            pending = await self.send(body, 202)
            self.assertEqual(pending, dict(status='pending', request_id=body['request_id']))
            self.assertEqual(await self.send(body, 202), pending)
            await self.send(body | dict(question='Подмена'), 409)
            self.assertEqual((await self.client.get(url)).status, 202)
            gate.set()
        answer = await self.get(url)
        self.assertEqual(answer['answer'], 'Сохранённый ответ')
        self.assertEqual(self.runtime.complete.await_count, 1)
        await self.restart()
        self.assertEqual(await self.get(url), answer)
        await self.post('/api/chats/' + answer['conversation_id'] + '/delete')
        self.assertEqual((await self.client.get(url)).status, 409)

    async def test_provider_error_between_polls_remains_retryable(self):
        body = request('Не успел') | {'poll': True}
        gate = asyncio.Event()

        async def fail(*_, **kwargs):
            await gate.wait()
            raise SourceError('Не удалось загрузить модель.')

        self.runtime.complete.side_effect = fail
        with patch('autoparser.chat_routes.POLL_SECONDS', .01):
            await self.send(body, 202)
        gate.set()
        url = '/api/chats/requests/' + body['request_id']
        for _ in range(2):
            response = await self.client.get(url)
            self.assertEqual(response.status, 422)
            self.assertIn('загрузить', (await response.json())['error'])
        self.runtime.complete.side_effect = None
        self.assertIn('answer', await self.send(body))
        self.assertEqual(self.runtime.complete.await_count, 2)

    async def test_search_pages_archive_ratings_and_model_summary_are_private(self):
        ids = []
        for text in ['Кедр', 'Берёза', 'Ольха']:
            ids.append((await self.send(request(text)))['conversation_id'])
        cid = ids[-1]
        path = '/api/chats/' + cid
        self.runtime.complete.return_value = completion(message('Важная заметка'))
        for i in range(1, 5):
            body = request(f'Страница {i}', cid, i)
            result = await self.send(body)
            self.assertGreaterEqual(result['elapsed_ms'], 0)
        page = await self.get('/api/chats?limit=2')
        self.assertEqual([r['id'] for r in page['chats']], ids[:0:-1])
        tail = await self.get('/api/chats?limit=2&before=' + page['before'])
        self.assertIsNone(tail['before'])
        self.assertEqual(tail['chats'][0]['id'], ids[0])
        for query in ('ольха', 'СТРАНИЦА 2', 'ЗАМЕТКА'):
            rows = (await self.get('/api/chats?q=' + query))['chats']
            self.assertEqual([r['id'] for r in rows], [cid])
            self.assertNotIn('заметка', str(rows))
        self.assertFalse((await self.get('/api/chats?q=_'))['chats'])
        for query in ('limit=0', 'limit=51', 'before=-1'):
            self.assertEqual((await self.client.get(path + '?' + query)).status, 400)
        page = await self.get(path + '?limit=2')
        self.assertEqual([r['body']['question'] for r in page['turns']], ['Страница 3', 'Страница 4'])
        tail = await self.get(path + '?before=' + str(page['before']))
        self.assertEqual([r['body']['question'] for r in tail['turns']], ['Ольха', 'Страница 1', 'Страница 2'])
        self.assertIsNone(tail['before'])
        rate = path + '/ratings/' + body['request_id']
        await self.post(rate, dict(rating=True), 400)
        for rating in [-1, None, 1]:
            await self.post(rate, dict(rating=rating))
            self.assertEqual((await self.get(path))['turns'][-1]['rating'], rating)
            self.assertEqual((await self.get(path))['revision'], 5)
        other = await self.start(OTHER)
        self.assertEqual((await other.post(rate, json=dict(rating=-1))).status, 410)
        self.assertFalse((await (await other.get('/api/chats/metrics')).json())['models'])
        self.assertFalse((await (await other.get('/api/chats?q=заметка')).json())['chats'])
        await self.post(path + '/archive', dict(revision=4, archived=True), 409)
        archived = await self.post(path + '/archive', dict(revision=5, archived=True))
        await self.send(request('Скрытый', cid, archived['revision']), 409)
        self.assertEqual(await self.send(body), result)
        await self.restart()
        self.assertEqual(len((await self.get('/api/chats'))['chats']), 2)
        self.assertEqual((await self.get('/api/chats?archived=1'))['chats'][0]['id'], cid)
        summary, = (await self.get('/api/chats/metrics'))['models']
        self.assertEqual((summary['rated'], summary['helpful'], summary['replies']), (1, 1, 7))
        self.assertEqual(summary['estimated_usd'], 0)
        restored = await self.post(path + '/archive', dict(revision=6, archived=False))
        await self.send(request('Продолжение', cid, restored['revision']))
        self.assertEqual((await self.get('/api/chats'))['chats'][0]['id'], cid)

    async def test_upload_and_message_limits_and_no_model(self):
        self.ai = None
        await self.restart()
        await self.send(request('Нет модели'), 422)
        for body in (request('  '), request('x' * 2001), request('hi', 'bad'), request('hi') | {'reasoning': 1}):
            await self.send(body, 400)
        chat = (await self.post('/api/chats'))['id']
        path = '/api/chats/' + chat
        for title in ('', ' ', 'x' * 81, 'a\nb'):
            await self.post(path + '/rename', dict(title=title), 400)
        files = path + '/files'
        for filename in ('../bad.txt', 'x.exe', 'archive.zip', 'empty.txt', 'bad.pdf'):
            data = b'' if filename == 'empty.txt' else b'invalid'
            res = await self.client.post(files, params={'filename': filename, 'revision': 0}, data=data)
            self.assertEqual(res.status, 422, filename)
        self.assertEqual((await self.client.post(files + '?revision=0&filename=x.txt', json={})).status, 415)
        with patch('autoparser.file_upload.MAX_BYTES', 4):
            self.assertEqual((await self.client.post(files + '?revision=0&filename=x.txt', data=b'12345')).status, 413)
        with patch('autoparser.file_upload.extract_isolated', return_value=[['x.txt', 1, 'Искомый текст']]):
            for i in range(5):
                self.assertEqual((await self.client.post(files + f'?revision={i}&filename=x.txt', data=b'abc')).status, 200)
            self.assertEqual((await self.client.post(files + '?revision=5&filename=x.txt', data=b'abc')).status, 422)
        reply = await self.send(request('Что в файлах?', chat, 5))
        self.assertIn('Искомый текст', reply['answer'])
        self.assertEqual(reply['model_calls'], 0)
        self.assertFalse((await self.get('/api/chats'))['ai_enabled'])
        self.assertNotIn('Искомый текст', json.dumps(await self.get('/api/chats'), ensure_ascii=False))
