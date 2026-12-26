import asyncio
import json
import sqlite3
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from autoparser.model import SourceError, now_moscow
from autoparser.student_ai import (MAX_REQUEST_UNITS, RequestCost, StudentAI, measure_request,
                                   reservation, route)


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
                send = AsyncMock(side_effect=lambda request, status=status: httpx.Response(status))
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

    def test_expensive_preference_falls_back_to_capped_model(self):
        desired = {'model': 'gpt-6.2-sol', 'input': 'Проверка', 'max_output_tokens': 1600}
        selected = route(desired, RequestCost())
        self.assertEqual(selected['model'], 'gpt-6-luna')
        self.assertFalse(selected['store'])
        self.assertEqual(selected['service_tier'], 'default')
        self.assertLessEqual(reservation(selected), MAX_REQUEST_UNITS)
        short = route(desired, RequestCost(units=1500))
        self.assertGreaterEqual(short['max_output_tokens'], 160)
        self.assertLess(short['max_output_tokens'], 1600)
        self.assertLessEqual(reservation(short), 500)
        for request in (desired | {'input': 'Я' * 11000}, desired | {'tools': ['X' * 24000]}):
            with self.assertRaises(SourceError):
                route(request, RequestCost())

    async def test_request_budget_survives_nested_calls_and_unknown_costs(self):
        payloads = []
        def send(req):
            payloads.append(json.loads(req.content))
            return httpx.Response(200, json={'status': 'completed', 'output': []})
        ai = self.provider(send)
        with measure_request() as parent:
            for _ in range(10):
                try:
                    with measure_request() as nested:
                        self.assertIs(parent, nested)
                        await ai.complete(self.payload, 'assistant')
                except SourceError:
                    break
            self.assertTrue(parent.estimated)
            self.assertEqual(parent.calls, len(payloads))
            self.assertGreater(parent.calls, 1)
            self.assertLess(parent.calls, 10)
            self.assertLessEqual(parent.public()['cost_usd'], .002)
            self.assertEqual(parent.units, sum(map(reservation, payloads)))
            self.assertEqual(parent.units, ai.usage(self.month)['assistant'])
        with measure_request() as another:
            self.assertEqual(another.units, 0)

    async def test_tool_output_cannot_trigger_an_over_budget_followup(self):
        def send(request):
            return httpx.Response(200, json={
                'status': 'completed', 'usage': {'input_tokens': 120, 'output_tokens': 33},
                'output': [{'type': 'function_call', 'name': 'big', 'arguments': '{}', 'call_id': 'example'}]})
        ai = self.provider(send)
        with measure_request() as cost:
            with self.assertRaisesRegex(SourceError, 'лимит стоимости'):
                await ai.answer('Проверка', {'big': ('Инструмент', lambda: 'А' * 50000)})
            self.assertEqual(cost.calls, 1)
            self.assertFalse(cost.estimated)
            self.assertLessEqual(cost.public()['cost_usd'], .002)
            self.assertEqual(cost.units, ai.usage(self.month)['assistant'])

    async def test_rejected_key_disables_further_model_calls(self):
        send = AsyncMock(side_effect=lambda _: httpx.Response(401))
        ai = self.provider(send)
        for _ in range(2):
            with measure_request() as cost, self.assertRaises(SourceError):
                await ai.complete(self.payload, 'assistant')
            self.assertEqual(cost.units, 0)
        self.assertEqual(send.await_count, 1)

    async def test_invalid_payload_retains_usage_but_never_leads_to_tool_execution(self):
        for output in (None, {}, [None], [{'type': 'message', 'content': [{'type': 'output_text'}]}],
                       [{'type': 'function_call', 'name': 'demo', 'arguments': '{}'}]):
            with self.subTest(output=output), measure_request() as cost:
                ai = self.provider(lambda _, output=output: httpx.Response(200, json={
                    'status': 'completed', 'usage': {'input_tokens': 10, 'output_tokens': 5}, 'output': output}))
                with self.assertRaises(SourceError):
                    await ai.answer('Тест', {'demo': ('Test', lambda: self.fail('unexpected call'))})
                self.assertEqual(cost.calls, 1)
                self.assertGreater(cost.units, 0)
                self.assertFalse(cost.estimated)

    async def test_usage_greater_than_reservation_blocks_followup_spending(self):
        send = AsyncMock(return_value=httpx.Response(200, json={
            'status': 'completed', 'output': [], 'usage': {'input_tokens': 6000, 'output_tokens': 200}}))
        ai = self.provider(send)
        for _ in range(2):
            with self.assertRaisesRegex(SourceError, 'тарифы'):
                await ai.complete(self.payload, 'assistant')
        self.assertEqual(send.await_count, 1)
        self.assertEqual(ai.usage(self.month)['assistant'], 701)

    async def test_pending_request_counts_towards_both_limits(self):
        for purpose, limit in (('import', 500_000), ('assistant', 5_000_000)):
            with self.subTest(purpose=purpose):
                started, release = asyncio.Event(), asyncio.Event()

                async def wait_for_response(request, started=started, release=release):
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
