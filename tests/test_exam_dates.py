import unittest

from autoparser.assistant_chat import StudyAssistant
from autoparser.config import GradeSheet, Metric, Sources
from autoparser.model import Assignment, Grade
from autoparser.profiles import grade_signature
from autoparser.store import Database


class ExamDateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(5, '262')
        self.db.set_sheet_preferences(5, fio='Fixture')
        self.sheet = GradeSheet('cpp', 'book', 'Results!A:B', course='cpp', student_full_name=True,
                                metrics=(Metric('exam', 'Экзамен', column='B'),))
        self.assistant = StudyAssistant(self.db, Sources(grade_sheets=(self.sheet,)), 5, 5, None, None)
        self.state = {}

    async def ask(self, question, **extra):
        return await self.assistant.answer({'question': question, **extra}, self.state)

    def wiki(self, text):
        self.db.save_wiki_reference('cpp', [{'title': 'Exam', 'text': text, 'url': 'https://example.test/#exam'}],
                                    'https://example.test/cpp', None)

    def cards(self, *titles):
        self.db.save_assignments('calendar', [Assignment('cpp', str(i), '262', title, f'2026-12-{21+i}',
                                                          f'https://example.test/card/{i}') for i, title in enumerate(titles)])

    async def test_card_deadline_and_published_event_date_keep_their_sources(self):
        self.cards('Экзамен по C++')
        self.wiki('Exam will be held on December 23, 2026.')
        result = await self.ask('Когда у меня экзамен по C++?')
        self.assertIn('Срок в карточке', result['answer'])
        self.assertIn('21.12.2026', result['answer'])
        self.assertIn('December 23, 2026', result['answer'])
        self.assertEqual([r['url'] for r in result['sources']],
                         ['https://example.test/card/0', 'https://example.test/#exam'])
        self.assertIsNone(result['model'])

    async def test_ambiguous_cards_are_resolved_again_on_selection(self):
        self.cards('Устный экзамен', 'Письменный экзамен')
        choices = (await self.ask('Когда у меня экзамен по C++?'))['choices']
        written = next(choice for choice in choices if 'Письменный' in choice)
        result = await self.ask(written)
        self.assertIn('22.12.2026', result['answer'])
        self.assertNotIn('21.12.2026', result['answer'])
        self.assertEqual(result['sources'][0]['url'], 'https://example.test/card/1')

    async def test_exam_date_needs_direct_evidence(self):
        self.wiki('Registration closes on 19.12.2026. The exam date is TBA.\nExam: 8/10.\nTentative exam date: 15.12.2026.')
        self.assertIn('дата экзамена не найдена', (await self.ask('Когда у меня экзамен по C++?'))['answer'])
        self.wiki('Экзамен по C++ состоится 24.12.2026.')
        result = await self.ask('Когда у меня экзамен по C++?')
        self.assertIn('24.12.2026', result['answer'])
        self.assertEqual(result['sources'][0]['url'], 'https://example.test/#exam')

    async def test_grade_publication_is_a_history_question(self):
        for score in ('5', '7'):
            self.db.save_grades('cpp', 5, grade_signature(self.sheet), '', None, 'cpp',
                                [Grade('exam', 'Экзамен', score, '10')], automatic=True)
        result = await self.ask('Когда мне выставили оценку за экзамен по C++?')
        self.assertIn('5/10, стало 7/10', result['answer'])
        self.assertIn('МСК', result['answer'])
        self.assertIn('История ведомости', result['sources'][0]['title'])
        yesterday = await self.ask('Как вчера изменилась моя оценка за экзамен по C++?')
        self.assertIn('нет изменения', yesterday['answer'])
