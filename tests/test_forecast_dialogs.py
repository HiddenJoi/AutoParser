import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from autoparser.assistant_chat import Conversations, StudyAssistant
from autoparser.config import GradeSheet, Metric, Sources
from autoparser.grade_questions import period
from autoparser.model import Grade
from autoparser.profiles import grade_signature
from autoparser.store import Database


class ForecastDialogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(5, '262')
        self.db.set_sheet_preferences(5, fio='Тестовый Студент')
        self.sheet = GradeSheet('seminars', 'fixture', 'Rows!A:B', course='cpp', student_full_name=True,
                                metrics=(Metric('practice', 'Семинары', column='B'),))
        self.save(4)
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.policy = Path(folder) / 'policy.json'
        self.policy.write_text(json.dumps({
            'course': 'cpp', 'term': 'Семестр 1', 'confirmed': True, 'source': 'https://example.test/confirmed',
            'components': [
                {'id': 'seminars', 'name': 'Семинары', 'weight': '0.3', 'maximum': 8,
                 'section': 'seminars', 'metric': 'practice'},
                {'id': 'exam', 'name': 'Экзамен', 'weight': '0.7', 'maximum': 20, 'step': 1},
            ],
        }), encoding='utf-8')
        self.enterContext(patch.dict('os.environ', {'STUDENT_GRADING_POLICY': str(self.policy)}))
        self.dialogs = Conversations()
        # Any accidental cloud request fails immediately.
        self.assistant = StudyAssistant(self.db, Sources(grade_sheets=(self.sheet,)), 5, 5, object(), asyncio.Lock())

    def save(self, value):
        self.db.save_grades(self.sheet.id, 5, grade_signature(self.sheet), '', None, 'cpp',
                            [Grade('practice', 'Семинары', str(value), '8')], automatic=True)

    async def ask(self, question, token=None, detailed=False):
        return await self.dialogs.turn(5, {'question': question, 'reasoning': detailed, 'conversation_id': token},
                                       self.assistant.answer)

    async def test_goal_uses_active_period_and_exact_component_scale_in_both_modes(self):
        for detailed in (False, True):
            answer = await self.ask('Какие шансы получить шесть за курс по C++?', detailed=detailed)
            self.assertIn('минимум 13', answer['answer'])
            self.assertIn('процентах данных нет', answer['answer'])
            self.assertIn('от 1.5 до 8.5', answer['answer'])
            self.assertEqual(answer['sources'][0]['url'], 'https://example.test/confirmed')
            self.assertIsNone(answer['model'])
        result = await self.ask('Достижим ли итог 9 по C++, если экзамен сдать на максимум?')
        self.assertIn('недостижима', result['answer'])
        self.assertIn('Результат — 8.5', result['answer'])

    async def test_scenarios_keep_roles_and_use_current_sheet_on_later_turns(self):
        answer = await self.ask('Если на экзамене по C++ получу десять, каким будет итог?')
        self.assertIn('Результат — 5', answer['answer'])
        token = answer['conversation_id']
        self.save(8)
        result = await self.ask('А если на восемь?', token)
        self.assertIn('Результат — 5.8', result['answer'])
        comparison = await self.ask('Что изменится, если сдать на 14 вместо 10?', token)
        self.assertIn('При 10 за «Экзамен» итог 6.5, при 14 — 7.9', comparison['answer'])
        self.assertIn('Изменение итога: 1.4', comparison['answer'])

    async def test_hypothetical_score_and_goal_in_one_sentence(self):
        result = await self.ask('Смогу ли я получить 7, если за экзамен по C++ поставят 16?')
        self.assertIn('Результат — 7.1', result['answer'])
        self.assertIn('Цель не ниже 7', result['answer'])

    async def test_period_numbers_never_become_exam_scores(self):
        for label in ('1 семестре', 'семестре 1', 'первом семестре', '1-м семестре'):
            with self.subTest(label=label):
                result = await self.ask(f'Если на экзамене по матану получу 8 в {label}, какой будет итог?')
                self.assertIn('Семестр 1', result['answer'])
                self.assertIn('Экзамен ? → 8', result['answer'])
                self.assertIn('Диапазон от 2 до 10', result['answer'])
        for term in ('первом модуле', 'модуле 1', '1-м модуле', 'first module', '1st module'):
            self.assertEqual(period(term), ('module', ('1',)))
        for term in ('Semester 1', 'first semester', '1st semester'):
            self.assertEqual(period(term), ('semester', ('1',)))
        self.assertEqual(period('semesters 1–2'), ('semester', ('1', '2')))
        self.assertEqual(period('modules 2–3'), ('module', ('2', '3')))

    async def test_followup_course_and_explicit_year(self):
        year = await self.ask('Какой шанс получить 6 за год по C++?')
        self.assertNotIn('https://example.test/confirmed', str(year['sources']))
        self.assertNotIn('минимум 13', year['answer'])
