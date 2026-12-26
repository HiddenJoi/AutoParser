"""Opt-in CPU integration checks. Only synthetic notes and data go to the local process."""
import os
import unittest
from unittest.mock import patch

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
