"""Local neural index and assistant contracts using synthetic passages and offline transports."""
import asyncio
import hashlib
import json
import os
import struct
import sys
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from autoparser import semantic, student_ai as ai
from autoparser.model import SourceError
from autoparser.store import Database

try:
    import numpy as np
except (ImportError, OSError):
    np = None


TEXT = 'Стек хранит последовательность объектов и позволяет удалить последний добавленный элемент.'


class Vector:
    """Small stand-in for the optional float32 ndarray used by the index writer."""
    def __init__(self, value=1):
        self.value = value

    def astype(self, dtype):
        if dtype != '<f4':
            raise AssertionError(dtype)
        return self

    def tobytes(self):
        return struct.pack('<ff', self.value, 0)


class SemanticTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.lib = self.db.study
        self.encoder = Mock()
        self.encoder.encode.side_effect = lambda texts: [Vector() for _ in texts]
        self.load = self.enterContext(patch.object(semantic, '_encoder', return_value=self.encoder))
        self.config = self.enterContext(patch.object(semantic, 'configured', return_value=True))
        self.enterContext(patch.object(semantic, 'model_dir', return_value=Path('fixture')))

    def put(self, title, owner=0, audience='*', body=TEXT, course='cpp', pages=1):
        key = self.lib.register(owner, 'user' if owner else 'wiki', course, title, '', audiences=audience)
        self.lib.index(key, [('notes.md', n + 1, body) for n in range(pages)])
        return key

    async def test_batch_index_visibility_version_and_replacement(self):
        doc = self.put('Учебник', pages=9)
        self.put('Личное', owner=1)
        self.put('Чужое', owner=2)
        self.lib.file_error(self.put('Недоступно'), 'unavailable')
        self.assertEqual(await semantic.index_missing(self.lib, 1, document=doc), 9)
        self.assertEqual([len(c.args[0]) for c in self.encoder.encode.call_args_list], [8, 1])
        self.assertEqual(await semantic.index_missing(self.lib, 1), 1)
        self.assertEqual(await semantic.index_missing(self.lib, 1), 0)
        self.assertEqual(self.encoder.encode.call_args.args[0], ['Личное\n' + TEXT])
        with self.lib.db as db:
            db.execute("UPDATE study_vector SET version='old' WHERE document=?", (doc,))
        self.assertEqual(await semantic.index_missing(self.lib, 1), 9)
        self.lib.index(doc, [('b.md', 1, 'Новый текст')])
        self.assertEqual(await semantic.index_missing(self.lib, 1), 1)
        self.assertEqual(self.encoder.encode.call_args.args[0], ['Учебник\nНовый текст'])

    async def test_reindex_during_inference_never_attaches_old_vector(self):
        doc = self.put('Текст', owner=1)
        replacements = []

        async def thread(func, *args):
            if func is self.encoder.encode:
                if not replacements:
                    self.lib.index(doc, [('notes.md', 1, 'Новая версия')])
                replacements.append(args[0])
                return [Vector(len(replacements))]
            return func(*args)

        with patch.object(semantic.asyncio, 'to_thread', side_effect=thread):
            self.assertEqual(await semantic.index_missing(self.lib, 1), 1)
        self.assertEqual(replacements, [['Текст\n' + TEXT], ['Текст\nНовая версия']])
        vectors = self.lib.db.execute('SELECT embedding FROM study_vector').fetchall()
        self.assertEqual([v[0] for v in vectors], [Vector(2).tobytes()])

    async def test_access_filtered_before_ranking_then_rechecked_before_return(self):
        public = self.put('Открыто', audience='261,262')
        private = self.put('Личное', owner=1)
        other = self.put('Соседняя группа', audience='263')
        self.put('Другой предмет', course='linear')
        self.put('Другой владелец', owner=2)
        noise = self.put('Мусор', body='abc')
        await semantic.index_missing(self.lib, 1)
        await semantic.index_missing(self.lib, 2)

        async def delayed(func, root, query, rows, limit):
            self.assertIs(func, semantic._nearest)
            self.assertCountEqual([row['document'] for row in rows], [public, private, noise])
            self.lib.forget(1, private)
            return [(i, 0.75) for i in range(len(rows))]

        with patch.object(semantic.asyncio, 'to_thread', side_effect=delayed):
            result = await semantic.search(self.lib, 1, 'стек', group='262-1', courses=['cpp'])
        self.assertEqual([(r['id'], r['text'], r['similarity']) for r in result], [(public, TEXT, 0.75)])
        self.assertEqual(await semantic.search(self.lib, 1, 'стек', group='262-1', identities=[other]), [])

    async def test_optional_model_and_explicit_reindex_failures(self):
        self.put('Книга')
        self.config.return_value = False
        self.assertEqual(await semantic.index_missing(self.lib, 1), 0)
        self.assertEqual(await semantic.search(self.lib, 1, 'a', group=None), [])
        self.load.assert_not_called()
        self.load.return_value = None
        with self.assertRaises(SourceError):
            await semantic.index_missing(self.lib, 1, required=True)
        self.config.return_value = True
        self.assertEqual(await semantic.index_missing(self.lib, 1), 0)
        self.load.return_value = self.encoder
        self.encoder.encode.side_effect = RuntimeError('private detail')
        with self.assertRaises(SourceError):
            await semantic.index_missing(self.lib, 1, required=True)
        with self.assertLogs(semantic.LOG, 'WARNING') as logs:
            self.assertEqual(await semantic.index_missing(self.lib, 1), 0)
        self.assertNotIn('private detail', str(logs.output))
        self.encoder.encode.side_effect = None
        self.encoder.encode.return_value = [Vector()]
        await semantic.index_missing(self.lib, 1)
        with patch.object(semantic, '_nearest', side_effect=RuntimeError), self.assertLogs(semantic.LOG):
            self.assertEqual(await semantic.search(self.lib, 1, 'стек', group=None), [])

    @unittest.skipIf(np is None, 'optional NumPy')
    async def test_cosine_search_stable_ties_and_query_mode(self):
        self.put('Первый')
        self.put('Второй')
        self.put('Третий')
        self.encoder.encode.side_effect = None
        self.encoder.encode.return_value = np.array([[0, 1], [1, 0], [1, 0]])
        await semantic.index_missing(self.lib, 1)
        self.encoder.encode.return_value = np.array([[1, 0]])
        hits = await semantic.search(self.lib, 1, 'стек', group=None, limit=2)
        self.encoder.encode.assert_called_with(['стек'], query=True)
        self.assertEqual([r['similarity'] for r in hits], [1.0, 1.0])
        entries = [dict(embedding=Vector(n).tobytes()) for n in (0, 1, 1)]
        self.assertEqual(semantic._nearest(None, 'стек', entries, 2), [(1, 1.0), (2, 1.0)])
        self.load.return_value = None
        self.assertEqual(semantic._nearest(None, 'стек', entries, 2), [])


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HSE_MODEL_DIR=str(self.root), HSE_SEMANTIC='1'))
        self.enterContext(patch.object(semantic, 'FILES', {
            'onnx/fixture.bin': (3, hashlib.sha256(b'abc').hexdigest())}))
        self.enterContext(patch.dict(sys.modules, {'onnxruntime': Mock(), 'tokenizers': Mock()}))
        if np is None:
            self.enterContext(patch.dict(sys.modules, {'numpy': Mock()}))

    def test_installer_verifies_pinned_file_skips_existing_and_cleans_failed_attempts(self):
        requests = []
        target = self.root / 'fixture.bin'

        def respond(request):
            requests.append(request.url.path)
            return httpx.Response(status, content=data)

        def install():
            client = httpx.Client(transport=httpx.MockTransport(respond), trust_env=False)
            with patch.object(semantic.httpx, 'Client', return_value=client), patch.object(semantic, '_encoder'):
                semantic.install()

        self.assertIsNone(semantic.local_encoder())
        for data, status in ((b'abcx', 200), (b'bad', 200), (b'abc', 503)):
            with self.assertRaises(SourceError):
                install()
            self.assertEqual(list(self.root.iterdir()), [])
        data, status = b'abc', 200
        install()
        self.assertTrue(semantic.configured())
        self.assertEqual(target.read_bytes(), data)
        self.assertIn(semantic.REVISION, requests[-1])
        install()
        self.assertEqual(len(requests), 4)
        with patch.dict(os.environ, HSE_SEMANTIC='0'):
            self.assertFalse(semantic.configured())

    def test_invalid_installed_weights_fail_closed_and_cache_failure(self):
        (self.root / 'fixture.bin').write_bytes(b'bad')
        semantic._encoder.cache_clear()
        self.addCleanup(semantic._encoder.cache_clear)
        with self.assertLogs(semantic.LOG) as logs:
            self.assertIsNone(semantic.local_encoder())
            self.assertIsNone(semantic.local_encoder())
        self.assertEqual(len(logs.records), 1)
        sys.modules['onnxruntime'].InferenceSession.assert_not_called()

    @unittest.skipIf(np is None, 'optional NumPy')
    def test_encoder_omits_padding_and_normalizes_masked_vectors(self):
        (self.root / 'fixture.bin').write_bytes(b'abc')
        encoder = semantic.Encoder(self.root)
        encoder.tokenizer.encode_batch.return_value = [
            SimpleNamespace(ids=[7, 1], attention_mask=[1, 0]),
            SimpleNamespace(ids=[1, 1], attention_mask=[0, 0])]
        encoder.session.get_inputs.return_value = [SimpleNamespace(name='input_ids')]
        encoder.session.run.return_value = [np.array([[[3., 4.], [80., 12.]], [[8., 7.], [2., 3.]]])]
        result = encoder.encode(['стек', ''])
        encoder.tokenizer.encode_batch.assert_called_once_with(['passage: стек', 'passage: '])
        np.testing.assert_allclose(result, [[.6, .8], [0., 0.]])
        encoder.encode(['стек', ''], query=True)
        encoder.tokenizer.encode_batch.assert_called_with(['query: стек', 'query: '])


def message(text):
    return {'type': 'message', 'content': [{'type': 'output_text', 'text': text}]}


def call(name='read', args='{}', key='one'):
    return {'type': 'function_call', 'name': name, 'arguments': args, 'call_id': key}


def completion(*items):
    return dict(status='completed', usage=dict(input_tokens=20, output_tokens=10), output=list(items))


class AssistantTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.requests = []
        self.queue = []
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.respond), trust_env=False)
        self.addAsyncCleanup(client.aclose)
        self.ai = ai.StudentAI(client, self.db.connection, '')
        self.payload = dict(model=self.ai.extraction_model, input='учёба', max_output_tokens=200)

    def respond(self, request):
        self.requests.append(json.loads(request.content))
        reply = self.queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return httpx.Response(reply)
        return httpx.Response(200, json=reply)

    def units(self):
        return self.db.connection.execute('SELECT coalesce(sum(units),0) FROM academic_ai_usage').fetchone()[0]

    async def test_tool_history_validates_arguments_deduplicates_and_accounts_locally(self):
        read = Mock(return_value={'page': 2, 'text': TEXT})
        tools = {'read': ai.ReadTool('Найти учебник', {'page': {'type': 'integer'}}, read)}
        self.queue = [completion(call(args='{"page":2}'), call(args='{ "page": 2 }', key='two'),
                                 call(args='{"page":true}', key='three'), call('missing', key='four')),
                      completion(message('Стек, стр. 2'))]
        with ai.measure_request() as cost:
            with ai.measure_request() as inner:
                answer = await self.ai.answer('Что такое стек?', tools, use_reasoning=True, first_tool='read',
                                              previous_explanation=('Список?', 'Пример структуры.'))
            self.assertIs(inner, cost)
        self.assertEqual(answer, 'Стек, стр. 2')
        read.assert_called_once_with(page=2)
        first, last = self.requests
        self.assertFalse(first['store'])
        self.assertEqual(first['tool_choice']['name'], 'read')
        self.assertEqual(first['input'][1]['role'], 'assistant')
        self.assertNotIn('tool_choice', last)
        results = [json.loads(e['output']) for e in last['input'] if e.get('type') == 'function_call_output']
        self.assertEqual(results[:2], [read.return_value] * 2)
        self.assertTrue(all('error' in row for row in results[2:]))
        self.assertEqual(cost.public(), dict(cost_usd=16 / 1e6, model_calls=2, cost_reserved=False))
        self.assertEqual(self.units(), 16)

    async def test_local_completion_short_circuits_and_unassisted_callback_is_scoped(self):
        self.queue = [completion(call()), completion(message('Определение'))]
        done = Mock()
        self.assertEqual(await self.ai.answer('Учебник', {'read': ('Поиск', lambda: {})},
                                              local_complete=lambda: True, on_unassisted_answer=done), '')
        done.assert_not_called()
        self.assertEqual(await self.ai.answer('Стек', {}, on_unassisted_answer=done), 'Определение')
        done.assert_called_once_with('Определение')

    async def test_bad_tool_json_and_loop_limit(self):
        read = Mock()
        self.queue = [completion(call(args='invalid')), completion(*[call(key=str(i)) for i in range(5)])]
        with self.assertRaisesRegex(SourceError, 'лимит'):
            await self.ai.answer('Поиск', {'read': ('Текст', read)})
        read.assert_not_called()
        self.assertIn('error', json.loads(self.requests[1]['input'][-1]['output']))
        self.queue = [completion(message('  '))]
        with self.assertRaisesRegex(SourceError, 'пустой'):
            await self.ai.answer('Поиск', {})

    async def test_refused_requests_release_reserve_and_invalid_key_locks_retries(self):
        self.queue = [429, 429, 401]
        with ai.measure_request() as cost, patch.object(asyncio, 'sleep', new=AsyncMock()) as sleep:
            for _ in range(3):
                with self.assertRaises(SourceError):
                    await self.ai.complete(self.payload, 'assistant')
            self.assertEqual((cost.units, cost.calls, cost.estimated), (0, 3, False))
            sleep.assert_awaited_once()
        self.assertEqual(self.units(), 0)
        self.assertTrue(self.ai.rejected)

    async def test_timeout_keeps_reservation_no_retry_and_rate_mismatch_locks(self):
        self.queue = [httpx.ReadTimeout('fixture'), completion(message('ok'))]
        with ai.measure_request() as cost:
            with self.assertRaises(SourceError):
                await self.ai.complete(self.payload, 'assistant')
            self.assertTrue(cost.estimated)
            reserved = ai.reservation(self.requests[0])
            self.assertEqual(self.units(), reserved)
            await self.ai.complete(self.payload, 'assistant')
            self.assertEqual((cost.units, cost.calls, cost.estimated), (reserved + 8, 2, True))
        self.queue = [completion(message('ok')) | {'usage': {'input_tokens': 100000, 'output_tokens': 0}}]
        with self.assertRaisesRegex(SourceError, 'резерв'):
            await self.ai.complete(self.payload, 'assistant')
        with self.assertRaisesRegex(SourceError, 'тарифы'):
            await self.ai.complete(self.payload, 'assistant')
        self.assertEqual(len(self.requests), 3)

    async def test_invalid_outputs_never_become_answers(self):
        examples = [[], {'status': 'incomplete'}, completion(False), completion(message(None)),
                    completion(call(args='')), completion({'type': 'message', 'content': None})]
        self.queue = list(examples)
        for response in examples:
            with self.subTest(response=response), self.assertRaises(SourceError):
                await self.ai.complete(self.payload, 'assistant')

    async def test_monthly_import_and_request_caps_block_dispatch(self):
        month = ai.now_moscow().strftime('%Y-%m')
        with self.db.connection as db:
            db.execute('INSERT INTO academic_ai_usage(month,purpose,units) VALUES(?,?,?)', (month, 'import', 500000))
        with self.assertRaisesRegex(SourceError, 'месячный'):
            await self.ai.complete(self.payload, 'import')
        with self.assertRaisesRegex(SourceError, 'одного запроса'):
            await self.ai.complete(self.payload, 'assistant', cost=ai.RequestCost(units=ai.MAX_REQUEST_UNITS))
        self.assertEqual(self.requests, [])
        self.assertEqual(self.units(), 500000)

    async def test_extract_exact_quote_and_academic_rollover(self):
        note = 'Сдать проект до 05.01 10:30'
        body = dict(title='Проект', requirements=None, quote=note, deadline_phrase='до 05.01 10:30')
        self.queue = [completion(message(json.dumps(data))) for data in
                      (body, body | {'quote': 'нет такого'}, body | {'deadline_phrase': 'завтра'})]
        self.queue.append(completion(message('bad')))
        args = (note, 'C++', date(2026, 12, 31))
        fields, quote = await self.ai.extract(*args)
        self.assertEqual(fields, dict(title='Проект', subject='C++', deadline='2027-01-05T10:30+03:00'))
        self.assertEqual(quote, note)
        for _ in range(3):
            with self.assertRaises(SourceError):
                await self.ai.extract(*args)

    def test_nullable_tool_schema_rejects_extra_parameters_and_wrong_types(self):
        tool = ai.ReadTool('Фильтр', {'name': {'type': ['null', 'string'], 'enum': ['cpp']},
                                      'minutes': {'type': 'integer'}}, lambda **kwargs: kwargs)
        self.assertEqual(tool.call({'name': None, 'minutes': 0})['name'], None)
        self.assertEqual(tool.call({'name': 'cpp', 'minutes': 1440})['minutes'], 1440)
        for args in ([], {}, dict(name='cpp', minutes=1, extra=True), dict(name='linear', minutes=2),
                     dict(name='cpp', minutes=1441), dict(name='cpp', minutes=False)):
            with self.assertRaises(SourceError):
                tool.call(args)
