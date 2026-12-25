import asyncio
import sqlite3
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from autoparser.model import SourceError, now_moscow
from autoparser.student_ai import StudentAI


class AIBudgetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.month = now_moscow().strftime('%Y-%m')
        self.payload = {'model': 'gpt-6-luna', 'max_output_tokens': 500}

    def provider(self, handler):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.aclose)
        return StudentAI(client, self.db, 'test')

    async def test_rejected_requests_release_reservation_after_final_attempt(self):
        for status, expected_calls in ((400, 1), (401, 1), (403, 1), (429, 2)):
            with self.subTest(status=status):
                send = AsyncMock(side_effect=lambda request: httpx.Response(status))
                ai = self.provider(send)
                with patch('autoparser.student_ai.asyncio.sleep', new_callable=AsyncMock), self.assertRaises(SourceError):
                    await ai.complete(self.payload, 'import')
                self.assertEqual(send.await_count, expected_calls)
                self.assertEqual(ai.usage(self.month), {})

    async def test_success_after_rate_limit_records_actual_cost_once(self):
        send = AsyncMock(side_effect=[httpx.Response(429), httpx.Response(200, json={
            'status': 'completed', 'output': [], 'usage': {'input_tokens': 10, 'output_tokens': 4},
        })])
        ai = self.provider(send)
        with patch('autoparser.student_ai.asyncio.sleep', new_callable=AsyncMock):
            await ai.complete(self.payload, 'import')
        self.assertEqual(ai.usage(self.month), {'import': 4})
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM academic_ai_usage').fetchone()[0], 1)

    async def test_unknown_outcome_retains_reservation(self):
        send = AsyncMock(side_effect=httpx.ReadTimeout('Ответ не получен'))
        ai = self.provider(send)
        with self.assertRaises(SourceError):
            await ai.complete(self.payload, 'import')
        self.assertGreater(ai.usage(self.month)['import'], 0)

    async def test_pending_request_counts_towards_both_limits(self):
        for purpose, limit in (('import', 500_000), ('assistant', 5_000_000)):
            with self.subTest(purpose=purpose):
                started, release = asyncio.Event(), asyncio.Event()

                async def wait_for_response(request):
                    started.set()
                    await release.wait()
                    return httpx.Response(401)

                ai = self.provider(wait_for_response)
                with self.db:
                    self.db.execute('DELETE FROM academic_ai_usage')
                    self.db.execute('INSERT INTO academic_ai_usage(month,purpose,units) VALUES (?,?,?)',
                                    (self.month, purpose, limit - 500))
                first = asyncio.create_task(ai.complete(self.payload, purpose))
                try:
                    await asyncio.wait_for(started.wait(), 2)
                    with self.assertRaisesRegex(SourceError, 'лимит'):
                        await ai.complete(self.payload, purpose)
                finally:
                    release.set()
                    with self.assertRaises(SourceError):
                        await first
                self.assertEqual(ai.usage(self.month)[purpose], limit - 500)
