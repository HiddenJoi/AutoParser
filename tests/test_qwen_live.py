"""Opt-in CPU integration checks. Only synthetic notes and data go to the local process."""
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from aiohttp.test_utils import TestClient, TestServer

from autoparser.config import Sources
from autoparser.local_qwen import MODEL
from autoparser.miniapp import make_miniapp
from autoparser.store import Database
from autoparser.student_ai import StudentAI
from autoparser.study_digest import BackgroundDigest
from test_miniapp import ORIGIN, OWNER, TOKEN, signed_data


@unittest.skipUnless(os.getenv('AUTOPARSER_TEST_QWEN') == '1', 'requires local Qwen3 4B Instruct and llama.cpp')
class LiveQwenTests(unittest.IsolatedAsyncioTestCase):
    async def test_saved_chat_remembers_user_and_reads_an_attachment(self):
        ai = StudentAI.configured()
        self.assertIsNotNone(ai)
        self.addAsyncCleanup(ai.aclose)
        db = Database(':memory:')
        self.addCleanup(db.close)
        headers = {'Authorization': 'tma ' + signed_data(OWNER), 'Origin': ORIGIN}
        with patch.dict(os.environ, STUDENT_AI_BACKGROUND='0'):
            app = make_miniapp(db, Sources(), TOKEN, OWNER, ORIGIN, OWNER, ai)
            async with TestClient(TestServer(app), headers=headers) as client:
                async def ask(text, chat_id=None, **extra):
                    request_id = str(uuid4())
                    response = await client.post('/api/assistant', json={
                        'mode': 'chat', 'question': text, 'conversation_id': chat_id,
                        'request_id': request_id, 'poll': True, **extra})
                    while response.status == 202:
                        self.assertEqual(await response.json(), {'status': 'pending', 'request_id': request_id})
                        response = await client.get('/api/chats/requests/' + request_id)
                    self.assertEqual(response.status, 200, await response.text())
                    result = await response.json()
                    self.assertEqual(result['model'], MODEL)
                    self.assertEqual(result['model_calls'], 1)
                    self.assertEqual(result['cost_usd'], 0)
                    return result

                first = await ask('Мой проект называется «Кедр». Запомни его название. Ответь только «Хорошо».')
                chat_id = first['conversation_id']
                second = await ask('Чему равно два плюс три? Ответь одним числом.', chat_id, revision=first['revision'])
                path = '/api/chats/' + chat_id
                uploaded = await client.post(path + '/files?filename=plan.txt', params={'revision': second['revision']},
                                             data='Номер аудитории для защиты проекта — 538.'.encode())
                self.assertEqual(uploaded.status, 200, await uploaded.text())
                result = await ask('Как называется мой проект и в какой аудитории по файлу пройдёт защита? '
                                   'Назови только название и номер.', chat_id, revision=(await uploaded.json())['revision'])
                self.assertIn('кедр', result['answer'].casefold())
                self.assertIn('538', result['answer'])
                self.assertEqual(result['sources'][0]['filename'], 'plan.txt')
                self.assertEqual(len((await (await client.get(path)).json())['turns']), 3)

    async def test_real_model_through_offline_miniapp(self):
        ai = StudentAI.configured()
        self.assertIsNotNone(ai)
        self.addAsyncCleanup(ai.aclose)
        db = Database(':memory:')
        self.addCleanup(db.close)
        headers = {'Authorization': 'tma ' + signed_data(OWNER), 'Origin': ORIGIN}
        with patch.dict(os.environ, STUDENT_AI_BACKGROUND='0'):
            app = make_miniapp(db, Sources(), TOKEN, OWNER, ORIGIN, OWNER, ai)
            async with TestClient(TestServer(app)) as client:
                async def post(path, body):
                    r = await client.post('/api/' + path, headers=headers, json=body)
                    self.assertEqual(r.status, 200, await r.text())
                    return await r.json()

                status = await (await client.get('/api/hse/status', headers=headers)).json()
                self.assertEqual(status['ai_model'], MODEL)
                self.assertIsNone(ai.runtime._process)
                with self.subTest('import'):
                    note = 'Сдать лабораторную работу 6 по C++ до 14.01.2027 20:30.'
                    proposal = await post('imports', dict(mode='extract', text=note, subject='C++',
                                                          reference_date='2026-12-25'))
                    self.assertEqual(proposal['fields']['deadline'], '2027-01-14T20:30+03:00')
                    self.assertEqual(proposal['model_calls'], 1)
                    self.assertEqual(db.academic.items(OWNER), [])
                with self.subTest('explanation'):
                    body = await post('assistant', dict(question='Объясни в одном предложении, как работает очередь FIFO.'))
                    self.assertEqual(body['model'], MODEL)
                    self.assertRegex(body['answer'].lower(), 'перв|порядк|очер[её]д')
                    self.assertEqual(body['cost_usd'], 0)
                    self.assertFalse(body['cost_reserved'])
                with self.subTest('flashcards'):
                    db.academic.save_material(OWNER, 'Структуры данных', 'cpp',
                        'Очередь — это структура данных, в которой первый добавленный элемент извлекается первым. '
                        'Стек — это структура данных, в которой последним добавленный элемент извлекается первым.', 1, None)
                    worker = BackgroundDigest(db, OWNER, ai)
                    await worker.step()
                    self.assertTrue(any(spans != '[]' for _, spans in worker.selections().values()))
        proc = ai.runtime._process
        await ai.aclose()
        self.assertIsNotNone(proc.poll())
