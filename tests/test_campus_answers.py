import asyncio
import unittest

from autoparser.assistant_chat import StudyAssistant
from autoparser.config import Sources
from autoparser.model import SourceError
from autoparser.pad import BASE, PAGES, parse_programme
from autoparser.store import Database


class CampusTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(11, '262-1')
        self.reader = StudyAssistant(self.db, Sources(), 11, 11, None, asyncio.Lock())

    async def ask(self, q):
        result = await self.reader.answer({'question': q}, {})
        self.assertEqual(result['model_calls'], 0)
        return result

    def save(self, key, content):
        html = f'<div class="main"><h1>{key}</h1><div class="post__text">{content}</div></div>'
        self.db.study.save('pad:' + key, parse_programme(key, html, BASE + PAGES[key]))

    async def test_student_guide_returns_only_visible_programme_links(self):
        self.save('student_links', ''.join(f'<a href="/ba/data/{path}">{path} 2026</a>'
                                          for path in ('courses', 'requests', 'timetable', 'studentlist'))
                  + '<a href="https://elsewhere.test/ba/data/tutors">Преподаватели</a>')
        entries = self.db.study.snapshot('pad:student_links')['body']['sections']
        self.assertEqual(len(entries), 3)
        question = 'Где найти каталог учебных курсов ПАД?'
        self.assertEqual((await self.ask(question))['sources'][0]['url'], BASE + 'courses')
        self.db.study.fail('pad:student_links', 'temporary failure')
        self.assertEqual((await self.ask(question))['status'], 'insufficient')

    async def test_preserve_academic_leave_direction_and_reject_unknown_forms(self):
        self.save('forms', '<a href="/mirror/go.docx">Уход в академический отпуск</a>'
                  '<a href="/mirror/back.docx">Выход из академического отпуска</a>'
                  '<a href="https://example.org/a.docx">Заявление на отпуск</a>')
        for form, suffix in (('на академический отпуск', 'go'), ('о выходе из академического отпуска', 'back')):
            result = await self.ask('Где бланк заявления ' + form + '?')
            self.assertEqual(result['status'], 'answered')
            self.assertEqual(len(result['sources']), 2)
            self.assertTrue(result['sources'][1]['url'].endswith('/' + suffix + '.docx'))
        self.assertEqual((await self.ask('Бланк заявления на стажировку?'))['status'], 'insufficient')

    async def test_table_scopes_tuition_to_academic_year_course_and_term(self):
        table = ('<table><tr><th>2026-27 учебный год</th><th>1 курс</th><th>2 курс</th><th>3 курс</th>'
                 '<th>4 курс</th></tr><tr><td>Стоимость обучения за год, руб.</td>'
                 '<td>900</td><td>802</td><td>700</td><td>600</td></tr>'
                 '<tr><td>Стоимость обучения за семестр, руб.</td>'
                 '<td>450</td><td>401</td><td>350</td><td>300</td></tr></table>'
                 '<p>Срок оплаты за второй семестр 2026/2027 учебного года — до 21 января 2027</p>')
        self.save('tuition', table)
        result = await self.ask('Сколько стоит обучение на втором курсе ПАД?')
        self.assertIn('за год 802 руб.', result['answer'])
        self.assertIn('за семестр 401 руб.', result['answer'])
        self.assertNotIn('900', result['answer'])
        result = await self.ask('Срок оплаты за второй семестр?')
        self.assertIn('21 января 2027', result['answer'])
        for q in ('Сколько стоит первый курс ПАД со скидкой?', 'Срок оплаты за первый семестр?',
                  'Сколько стоит учиться на ПАД в 2029 году?', 'Стоимость обучения на 5 курсе?'):
            self.assertEqual((await self.ask(q))['status'], 'insufficient', q)
        for before, after in (('2026-27', '2025-26'), ('2 курс', '1 курс'), ('802', 'позже')):
            with self.assertRaises(SourceError):
                self.save('tuition', table.replace(before, after))

    async def test_filters_by_track_topic_and_recommended_year(self):
        self.save('track_business', '<div><h3>Условия перехода</h3><p>Учебная заявка</p></div>'
                  '<h4>Дисциплины специализации</h4><div class="course_program__group"><p>Бизнес-курс</p></div>')
        answer = await self.ask('Какие дисциплины в специализации анализ данных в бизнесе?')
        self.assertIn('Бизнес-курс', answer['answer'])
        self.assertNotIn('заявка', answer['answer'])
        self.assertEqual((await self.ask('Как перейти на специализацию в финансах?'))['status'], 'insufficient')
        self.save('online', '<table><tr><td>Пример</td><td>Demo</td><td>1-2 курсы</td></tr>'
                  '<tr><td>Другой</td><td>Other</td><td>3 курс</td></tr></table>')
        answer = await self.ask('Какие онлайн-курсы рекомендованы для первого курса?')
        self.assertIn('Demo', answer['answer'])
        self.assertNotIn('Other', answer['answer'])
