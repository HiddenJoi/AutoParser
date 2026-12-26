"""Resource bounds and privacy of the local AI runtime, including former cloud settings."""
import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx

from autoparser.local_qwen import MODEL, QwenRuntime
from autoparser.model import SourceError
from autoparser.student_ai import StudentAI, measure_request
from qwen_fixture import call, completion, message


class QwenRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.weights = folder / 'model.gguf'
        self.weights.write_bytes(b'GGUF Qwen3 4B Instruct 2507')
        self.server = folder / 'llama-server.exe'
        self.server.touch()
        self.enterContext(patch.dict(os.environ, {
            'STUDENT_AI_SERVER': str(self.server), 'STUDENT_AI_GGUF': str(self.weights),
            'STUDENT_AI_THREADS': '4', 'STUDENT_AI_ENABLED': '1',
            'HTTPS_PROXY': 'https://proxy.invalid', 'STUDENT_AI_API_KEY': 'retired',
            'TELEGRAM_BOT_TOKEN': 'private', 'LLAMA_ARG_HOST': '0.0.0.0'}))
        self.queries = []
        self.ready = True
        self.response = httpx.Response(200, json=completion(message('Ответ')))
        self.process = Mock()
        self.process.poll.return_value = None
        self.launch = self.enterContext(patch('autoparser.local_qwen.subprocess.Popen', return_value=self.process))
        client = httpx.AsyncClient
        def factory(**kwargs):
            self.assertFalse(kwargs['trust_env'])
            self.assertFalse(kwargs['follow_redirects'])
            return client(transport=httpx.MockTransport(self.send), **kwargs)
        self.enterContext(patch('autoparser.local_qwen.httpx.AsyncClient', side_effect=factory))
        self.ai = StudentAI.configured()
        self.addAsyncCleanup(self.ai.aclose)

    async def send(self, request):
        self.assertEqual(request.url.host, '127.0.0.1')
        self.assertEqual(request.url.scheme, 'http')
        self.assertEqual(request.headers['authorization'],
                         'Bearer ' + self.launch.call_args.kwargs['env']['LLAMA_API_KEY'])
        if request.url.path == '/health':
            return httpx.Response(200 if self.ready else 503)
        if request.url.path == '/v1/models':
            return httpx.Response(200, json=dict(data=[dict(id=MODEL)]))
        self.assertEqual(request.url.path, '/v1/chat/completions')
        self.queries.append(json.loads(request.content))
        if callable(self.response):
            return await self.response()
        return self.response

    async def test_no_remote_credentials_or_fallback_even_if_configured(self):
        self.assertIsNone(self.ai.runtime._process)
        with patch.dict(os.environ, STUDENT_AI_ENABLED='0'):
            self.assertIsNone(StudentAI.configured())
        with patch.dict(os.environ, STUDENT_AI_THREADS='0'), self.assertRaises(SourceError):
            StudentAI.configured()
        with patch.dict(os.environ, STUDENT_AI_SERVER='https://invalid.test'):
            self.assertIsNone(StudentAI.configured())
        self.weights.unlink()
        self.assertIsNone(StudentAI.configured())
        self.launch.assert_not_called()

    async def test_verified_local_start_and_reuse(self):
        with measure_request() as cost:
            self.assertEqual(await self.ai.generate('system', 'text'), 'Ответ')
            self.assertEqual(await self.ai.answer('text', {}), 'Ответ')
        self.assertEqual(cost.public(), {'cost_usd': 0, 'model_calls': 2, 'cost_reserved': False})
        self.assertEqual(cost.model, MODEL)
        self.launch.assert_called_once()
        args = self.launch.call_args.args[0]
        self.assertEqual(args[args.index('--host') + 1], '127.0.0.1')
        self.assertIn('--offline', args)
        self.assertIn('--no-webui', args)
        self.assertEqual('--no-repack' in args, os.name == 'nt')
        env = self.launch.call_args.kwargs['env']
        for k in ('TELEGRAM_BOT_TOKEN', 'STUDENT_AI_API_KEY', 'HTTPS_PROXY', 'LLAMA_ARG_HOST'):
            self.assertNotIn(k, env)
        for payload in self.queries:
            self.assertEqual(payload['model'], MODEL)
            self.assertNotIn('retired', str(payload))
        await self.ai.aclose()
        self.process.terminate.assert_called_once()
        with self.assertRaises(SourceError):
            await self.ai.answer('Ещё', {})

    async def test_unavailable_binary_does_not_send_prompts(self):
        self.launch.side_effect = OSError('unreadable')
        with self.assertRaises(SourceError):
            await self.ai.generate('system', 'text')
        self.assertFalse(self.queries)

    async def test_wrong_model_is_rejected(self):
        self.weights.write_bytes(b'GGUF Qwen3 4B Thinking')
        with self.assertRaisesRegex(SourceError, 'Instruct'):
            await self.ai.generate('system', 'text')
        self.launch.assert_not_called()

    async def test_dead_process_and_start_timeout_leave_no_client(self):
        self.process.poll.return_value = 1
        with self.assertRaises(SourceError):
            await self.ai.generate('system', 'text')
        self.process.poll.return_value = None
        self.ready = False
        with patch('autoparser.local_qwen.STARTUP_SECONDS', .1), self.assertRaisesRegex(SourceError, 'загрузиться'):
            await self.ai.generate('system', 'text')
        self.assertIsNone(self.ai.runtime._client)
        self.assertFalse(self.queries)

    async def test_transport_errors_and_redirects_do_not_retry(self):
        for status in (301, 307, 400, 401, 403, 413, 429, 500):
            with self.subTest(status=status), measure_request() as cost:
                self.response = httpx.Response(status, headers={'location': 'https://invalid.test'})
                with self.assertRaises(SourceError):
                    await self.ai.answer('Проверка', {})
                self.assertEqual(cost.calls, 1)
        self.assertEqual(len(self.queries), 8)

    async def test_timeout_and_cancellation_stop_the_server(self):
        started = asyncio.Event()
        async def stall():
            started.set()
            await asyncio.Event().wait()
        self.response = stall
        with patch('autoparser.local_qwen.REQUEST_SECONDS', .08), self.assertRaises(SourceError):
            await self.ai.answer('Тест', {})
        self.assertIsNone(self.ai.runtime._process)
        started.clear()
        task = asyncio.create_task(self.ai.answer('Тест', {}))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.process.terminate.call_count, 2)
        self.assertIsNone(self.ai.runtime._client)

    async def test_background_skips_busy_model_and_queue_is_bounded(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def pause():
            entered.set()
            await release.wait()
            return httpx.Response(200, json=completion(message('Да')))
        self.response = pause
        first = asyncio.create_task(self.ai.generate('Контекст', 'Вопрос'))
        await asyncio.wait_for(entered.wait(), 2)
        with self.assertRaisesRegex(SourceError, 'занята'):
            await self.ai.generate('Фон', 'Заметка', background=True)
        with patch('autoparser.local_qwen.MAX_PENDING', 1), self.assertRaisesRegex(SourceError, 'занята'):
            await self.ai.generate('Контекст', 'Вопрос')
        release.set()
        self.assertEqual(await first, 'Да')
        self.assertEqual(self.ai.runtime._pending, 0)
        self.assertEqual(len(self.queries), 1)

    async def test_idle_process_releases_memory(self):
        with patch('autoparser.local_qwen.IDLE_SECONDS', .01):
            await self.ai.generate('Текст', 'Задание')
            await asyncio.wait_for(self.ai.runtime._idle, 2)
        self.assertIsNone(self.ai.runtime._process)
        await self.ai.generate('Текст', 'Задание')
        self.assertEqual(self.launch.call_count, 2)

    async def test_old_ledger_untouched_and_model_output_budget_is_bounded(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        with db:
            db.execute('CREATE TABLE academic_ai_usage (units INTEGER)')
            db.execute('INSERT INTO academic_ai_usage VALUES (123)')
            ai = StudentAI.configured(None, db)
            self.addAsyncCleanup(ai.aclose)
            for size in (0, -1, 1200, True):
                with self.assertRaises(SourceError):
                    await ai.generate('system', 'text', max_tokens=size)
            with self.assertRaises(SourceError):
                await ai.answer('a'*30000, {})
            self.assertFalse(self.queries)
            await ai.answer('Вопрос', {})
            self.assertEqual(db.execute('SELECT * FROM academic_ai_usage').fetchall(), [(123,)])

    async def test_unfinished_and_invalid_messages_are_rejected(self):
        for bad in (None, {}, [None], message(None), message('<think>'), {'role': 'user', 'content': 'text'}):
            self.response = httpx.Response(200, json=completion(bad))
            with self.assertRaises(SourceError):
                await self.ai.answer('Вопрос', {})
        for reason in ('length', 'content_filter', 'cancelled'):
            self.response = httpx.Response(200, json={'choices': [
                {'message': message('Часть ответа'), 'finish_reason': reason}]})
            with self.assertRaises(SourceError):
                await self.ai.generate('Проверка', 'Вопрос')

    async def test_oversize_tool_context_does_not_trigger_a_second_request(self):
        self.response = httpx.Response(200, json=completion(call('huge')))
        with self.assertRaisesRegex(SourceError, 'много данных'):
            await self.ai.answer('Вопрос', {'huge': ('Файл', lambda: 'А'*50000)})
        self.assertEqual(len(self.queries), 1)

    async def test_malformed_tool_calls_are_never_dispatched(self):
        read = Mock()
        for bad in [call(key=''), call(args=''), call(name=''), {'type': 'function', 'function': None}]:
            self.response = httpx.Response(200, json=completion(bad))
            with self.assertRaises(SourceError):
                await self.ai.answer('Тест', {'read': ('Поиск', read)})
        read.assert_not_called()
