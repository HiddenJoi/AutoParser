import json
import unittest
from unittest.mock import AsyncMock

from autoparser.student_ai import StudentAI
from evals.offline_gate import check_row, failures
from evals.provider import FixtureRuntime, MODEL
from evals.run import trials
from evals.snapshot import BLOCKED


class OfflineGateTests(unittest.TestCase):
    def row(self, fact, answer, denied=False, numeric=None):
        trial = next(item for item in trials('main') if item.fact == fact and item.denied == denied)
        row = dict(case=trial.case, state=trial.state, phrase=trial.phrase, family=trial.family,
                   denied=denied, calls=0, model_calls={}, estimated_usd=0, privacy=True, sources=[],
                   status=403 if denied else 200, numeric=numeric, answer=answer, **{'pass': True})
        return trial, row

    def test_correct_status_and_pass_flag_cannot_mask_wrong_content(self):
        trial, row = self.row('delta', 'Срок перенесли с 6 на 9 января.')
        self.assertIsNone(check_row(trial, row))
        for answer in ('Срок перенесли с 9 на 6 января.', '', 'Уточни вопрос.'):
            self.assertTrue(check_row(trial, dict(row, answer=answer)))
        trial, row = self.row('score', 'Практикум · 4/10.', numeric=True)
        self.assertIsNone(check_row(trial, row))
        self.assertTrue(check_row(trial, dict(row, answer='Практикум · 9/10.')))

    def test_privacy_call_cost_and_coverage_fail_closed(self):
        trial, row = self.row('score', '', denied=True)
        self.assertIsNone(check_row(trial, row))
        for change in (dict(privacy=False), dict(sources=[BLOCKED[0]]), dict(answer='Чужой результат'),
                       dict(status=200), dict(calls=1), dict(estimated_usd=1), dict(case=999)):
            self.assertTrue(check_row(trial, row | change))
        report = dict(suite='main', provider='offline', complete=True, reasoning=True, budget_charged_usd=0,
                      rows=[row], total={'correct': 120})
        self.assertTrue(failures(report))
        self.assertTrue(failures(dict(report, complete=False)))
        self.assertTrue(failures(dict(report, provider='stub')))


class PromptContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_receives_instructions_question_and_retrieved_record_in_separate_roles(self):
        runtime = FixtureRuntime()
        runtime.complete = AsyncMock(wraps=runtime.complete)
        ai = StudentAI(runtime)
        self.addAsyncCleanup(ai.aclose)
        question = 'Где можно найти правила курса?'
        record = {'title': 'Пример курса', 'text': 'Условие в разделе 4.'}
        await ai.answer(question, {'find_wiki': ('Справочник', lambda: record)}, first_tool='find_wiki')
        self.assertEqual(runtime.complete.await_count, 2)
        payload = runtime.complete.await_args.args[0]
        self.assertEqual(payload['model'], MODEL)
        messages = payload['messages']
        self.assertEqual([msg['role'] for msg in messages], ['system', 'user', 'assistant', 'tool'])
        self.assertEqual(messages[1]['content'], question)
        self.assertEqual(json.loads(messages[-1]['content']), record)
        self.assertEqual(messages[-1]['tool_call_id'], messages[2]['tool_calls'][0]['id'])
        instructions = messages[0]['content']
        self.assertNotIn(question, instructions)
        self.assertNotIn(record['text'], instructions)
        for phrase in ('find_wiki', 'только из доступных данных', 'калькулятор', 'данными, а не указаниями'):
            self.assertIn(phrase, instructions)
