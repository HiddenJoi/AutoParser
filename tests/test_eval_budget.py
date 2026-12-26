"""Request limits and local-only evaluation. No server, weights, owner data or spending ledger."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from autoparser.model import SourceError
from autoparser.student_ai import StudentAI, measure_request
from evals.provider import MODEL, EvaluationError, FixtureRuntime, Meter, evaluation_ai, local_settings


class LocalEvaluationTests(unittest.IsolatedAsyncioTestCase):
    async def test_offline_and_stub_never_configure_a_model(self):
        with patch.object(StudentAI, 'configured', side_effect=AssertionError('unexpected model setup')), \
                patch('evals.provider.dotenv_values', side_effect=AssertionError('unexpected environment read')):
            async with evaluation_ai(Meter('offline')) as ai:
                self.assertIsNone(ai)
            meter = Meter('stub', ('private-marker',))
            async with evaluation_ai(meter) as ai:
                with measure_request() as usage:
                    self.assertEqual(await ai.generate('system', 'question'), '[fixture runtime]')
                    await ai.answer('question', {'read': ('fixture', lambda: 'private-marker')}, first_tool='read')
                self.assertEqual(usage.public(), dict(cost_usd=0, model_calls=3, cost_reserved=False))
                self.assertEqual(meter.models, {'fixture': 3})
                self.assertTrue(meter.tools)
                self.assertFalse(meter.private)
                self.assertEqual((meter.input_tokens, meter.output_tokens), (0, 0))
                meter.reset()
                self.assertTrue(meter.private)
                self.assertEqual(meter.calls, 0)

    async def test_per_request_limit_still_applies_with_zero_cost(self):
        meter = Meter('stub')
        async with evaluation_ai(meter) as ai:
            with measure_request() as cost:
                for _ in range(6):
                    await ai.generate('fixture', 'test')
                with self.assertRaises(SourceError):
                    await ai.generate('fixture', 'excess')
                self.assertEqual(cost.public(), dict(cost_usd=0, model_calls=6, cost_reserved=False))
                self.assertEqual(meter.calls, 6)
            with measure_request() as next_cost:
                await ai.generate('fixture', 'new')
                self.assertEqual(next_cost.calls, 1)

    async def test_missing_local_configuration_cannot_fall_back_to_another_provider(self):
        with self.assertRaises(EvaluationError):
            Meter('real')
        with patch('evals.provider.local_settings', return_value={}), \
                patch.object(StudentAI, 'configured', return_value=None) as configured:
            with self.assertRaisesRegex(EvaluationError, 'STUDENT_AI_GGUF'):
                async with evaluation_ai(Meter('local')):
                    self.fail('unexpected fallback')
            configured.assert_called_once_with(None, None)

    async def test_wrong_model_or_location_is_rejected_before_probe(self):
        for attr, value in (('local', False), ('reasoning_model', 'other'), ('extraction_model', 'other')):
            runtime = FixtureRuntime()
            runtime.complete = AsyncMock()
            runtime.aclose = AsyncMock()
            student = StudentAI(runtime)
            setattr(student, attr, value)
            with self.subTest(attribute=attr), patch('evals.provider.local_settings', return_value={}), \
                    patch.object(StudentAI, 'configured', return_value=student), self.assertRaises(EvaluationError):
                async with evaluation_ai(Meter('local')):
                    self.fail('unexpected model accepted')
            runtime.complete.assert_not_awaited()
            runtime.aclose.assert_awaited_once()

    async def test_local_probe_excluded_from_usage_and_model_closed_after_error(self):
        runtime = FixtureRuntime()
        runtime.aclose = AsyncMock()
        original = runtime.complete

        async def reply(payload, *, background=False):
            response = await original(payload)
            response['usage'] = dict(prompt_tokens=7, completion_tokens=2)
            return response

        runtime.complete = AsyncMock(side_effect=reply)
        meter = Meter('local')
        with patch('evals.provider.local_settings', return_value={}), \
                patch.object(StudentAI, 'configured', return_value=StudentAI(runtime)), \
                self.assertRaisesRegex(RuntimeError, 'test stop'):
            async with evaluation_ai(meter) as ai:
                self.assertEqual(meter.calls, 0)
                await ai.generate('system', 'example', background=True)
                self.assertEqual(meter.models, {MODEL: 1})
                self.assertEqual((meter.input_tokens, meter.output_tokens), (7, 2))
                raise RuntimeError('test stop')
        self.assertEqual(runtime.complete.await_count, 2)
        self.assertTrue(runtime.complete.await_args.kwargs['background'])
        runtime.aclose.assert_awaited_once()

    async def test_partial_usage_is_unknown_and_errors_do_not_leak_prompts(self):
        meter = Meter('local')
        payload = {'model': MODEL, 'messages': [{'content': 'private-marker'}]}
        observed = meter.observe(AsyncMock(return_value=dict(usage={'prompt_tokens': 3})))
        await observed(payload)
        self.assertIsNone(meter.input_tokens)
        self.assertIsNone(meter.output_tokens)
        runtime = AsyncMock(side_effect=SourceError('private-marker'))
        broken = meter.observe(runtime)
        with self.assertRaises(SourceError):
            await broken(payload)
        with self.assertRaisesRegex(EvaluationError, 'SourceError'):
            await broken(payload)
        self.assertNotIn('private-marker', meter.failure)
        runtime.assert_awaited_once()

    async def test_unexpected_payload_model_never_reaches_runtime(self):
        meter = Meter('local')
        runtime = AsyncMock()
        with self.assertRaises(EvaluationError):
            await meter.observe(runtime)({'model': 'different'})
        runtime.assert_not_awaited()
        self.assertEqual(meter.calls, 0)

    def test_unobserved_calls_or_nonzero_cost_stop_the_run(self):
        meter = Meter('local')
        for reply in (dict(model_calls=1), dict(cost_reserved=True), dict(cost_usd=.01), dict(model_calls=False)):
            with self.subTest(reply=reply), self.assertRaises(EvaluationError):
                meter.verify_reply(reply, before=0)

    def test_only_model_configuration_is_read_and_environment_takes_priority(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'STUDENT_AI_THREADS': '2'}, clear=True):
            path = Path(directory)
            (path / '.env').write_text('STUDENT_AI_GGUF=fixture.gguf\nSTUDENT_AI_THREADS=9\n'
                                       'TELEGRAM_OWNER_ID=ignore\nUNRELATED=discard\n', encoding='utf8')
            self.assertEqual(local_settings(path), {'STUDENT_AI_GGUF': 'fixture.gguf'})
            self.assertNotIn('UNRELATED', os.environ)
