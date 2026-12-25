import sqlite3
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import httpx

from evals.provider import Meter


class SharedEvaluationBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_charge_reserve_release_and_stop_across_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'budget.sqlite'
            rates = {'model': ('1', '10')}
            first = Meter('real', rates, Decimal('.01'), path)
            second = Meter('real', rates, Decimal('.01'), path)
            await first.transport.aclose()
            await second.transport.aclose()
            received = []
            def reply(request):
                received.append(request)
                return httpx.Response(200, json={'usage': {'input_tokens': 3, 'output_tokens': 2}})
            first.transport = second.transport = httpx.MockTransport(reply)
            request = httpx.Request('POST', 'https://api.openai.com/v1/responses',
                                    json={'model': 'model', 'max_output_tokens': 500})
            await first.send(request)
            self.assertEqual(first.total, Decimal('.000023'))
            self.assertTrue(first.account(Decimal('.007')))
            with self.assertRaises(httpx.TransportError):
                await second.send(request)
            self.assertEqual(len(received), 1)
            self.assertFalse(second.requests)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('SELECT used_nanos FROM budget').fetchone()[0], 7023000)
            await first.transport.aclose()

    async def test_unknown_transport_failure_keeps_reservation_and_blocks_retries(self):
        meter = Meter('real', {'model': ('1', '10')}, Decimal('.1'))
        await meter.transport.aclose()
        def fail(request):
            raise httpx.ReadTimeout('uncertain')
        meter.transport = httpx.MockTransport(fail)
        request = httpx.Request('POST', 'https://api.openai.com/v1/responses',
                                json={'model': 'model', 'max_output_tokens': 16})
        for _ in range(2):
            with self.assertRaises(httpx.TransportError):
                await meter.send(request)
        self.assertGreater(meter.total, 0)
        self.assertEqual(len(meter.requests), 1)
        await meter.transport.aclose()
