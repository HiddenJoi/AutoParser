import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from aiohttp.test_utils import TestClient, TestServer

from autoparser.config import GradeSheet, Metric, Sources
from autoparser.miniapp import make_miniapp
from autoparser.model import Grade
from autoparser.profiles import grade_signature
from autoparser.store import Database
from autoparser.student_ai import StudentAI
from autoparser.wiki_reference import refresh_references, search_references
from test_miniapp import ORIGIN, OTHER, OWNER, TOKEN, signed_data


class WikiTermSearchTests(unittest.TestCase):
    def test_shared_and_mixed_period_rules(self):
        db = Database(':memory:')
        self.addCleanup(db.close)
        for raw, expected, excluded in [
            ('В семестрах 1–2 экзамен весит 40%.', '40%', 'не подтверждена'),
            ('В первом семестре экзамен весит 20%, во втором семестре экзамен весит 70%.', '70%', '20%'),
            ('Rule | Semester 1 | Semester 2\nExam | 20% | 60%', 'Exam | 60%', '20%'),
            ('Semester | Exam weight\n1 | 20%', None, None),
        ]:
            with self.subTest(raw=raw):
                db.save_wiki_reference('cpp', [dict(title='Grading system', text=raw, url='https://example.test')],
                                       'https://example.test', None)
                results = search_references(db, 'правила', ['cpp'], {'rules'}, term='Семестр 2')
                if expected is None:
                    self.assertFalse(results)
                else:
                    self.assertIn(expected, results[0]['text'])
                    self.assertNotIn(excluded, results[0]['text'])


class AssistantSourcesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(OWNER, '262')
        self.db.set_sheet_preferences(OWNER, fio='Owner Private')
        self.cpp = GradeSheet('cpp', 'private-book', 'Test!A:B', course='cpp', student_full_name=True,
                              metrics=(Metric('cw2', 'CW2', column='CW2'),
                                       Metric('final', 'Final', column='Final', course_final=True)))
        self.math = GradeSheet('math', 'private-math', 'Test!A:B', course='calculus', student_full_name=True,
                               metrics=(Metric('quiz', 'Quiz', column='Quiz'),))
        self.sources = Sources(grade_sheets=(self.cpp, self.math))
        self.save(self.cpp, [Grade('cw2', 'CW2', '0', '10'), Grade('final', 'Final', '7')])
        self.save(self.math, [Grade('quiz', 'Quiz', '4')])
        self.requests = []
        transport = httpx.AsyncClient(transport=httpx.MockTransport(self.openai))
        self.addAsyncCleanup(transport.aclose)
        ai = StudentAI(transport, self.db.connection, 'test')
        self.api = TestClient(TestServer(make_miniapp(self.db, self.sources, TOKEN, OWNER, ORIGIN, OWNER, ai)))
        self.addAsyncCleanup(self.api.close)
        await self.api.start_server()

    def save(self, sheet, grades):
        self.db.save_grades(sheet.id, OWNER, grade_signature(sheet), '', None, sheet.course, grades, automatic=True)

    def openai(self, request):
        data = json.loads(request.content)
        self.requests.append(data)
        choice = data.get('tool_choice')
        if choice:
            output = [{'type': 'function_call', 'name': choice['name'], 'call_id': 'test', 'arguments': '{}'}]
        else:
            output = [{'type': 'message', 'content': [{'type': 'output_text', 'text': '**Объяснение**'}]}]
        return httpx.Response(200, json={'status': 'completed', 'output': output})

    async def ask(self, question, **options):
        result = await self.api.post('/api/assistant', json={'question': question, **options},
                                     headers={'Authorization': 'tma ' + signed_data(OWNER), 'Origin': ORIGIN})
        self.assertEqual(result.status, 200)
        return await result.json()

    async def test_grade_visibility_and_cloud_scope(self):
        for question, expected in [('Что у меня по C++?', 'CW2 · 0/10'),
                                   ('Сколько за вторую контрольную?', 'CW2 · 0/10'),
                                   ('Какая у меня итоговая?', 'Final · 7')]:
            self.assertIn(expected, (await self.ask(question))['answer'])
        self.assertIn('ещё не выставлена', (await self.ask('Сколько за первую контрольную?'))['answer'])
        self.assertFalse(self.requests)
        result = await self.ask('Сколько за вторую контрольную по C++?', reasoning=True)
        self.assertIn('CW2 · 0/10', result['answer'])
        self.assertTrue(result['sources'])
        self.assertFalse(self.requests)
        denied = await self.api.post('/api/assistant', json={'question': 'Мои оценки'},
                                     headers={'Authorization': 'tma ' + signed_data(OTHER)})
        self.assertEqual(denied.status, 403)
        self.db.source_error(self.cpp.id, 'HTTP 503', OWNER)
        self.assertIn('обновление не удалось', (await self.ask('Что у меня по C++?'))['answer'])
        self.db.set_sheet_preferences(OWNER, fio='')
        self.assertIn('/name', (await self.ask('Что у меня по C++?'))['answer'])

    async def test_wiki_mirror_survives_failure_and_supplies_real_citations(self):
        pages = {
            'cpp': ('Exam', 'The exam is on 21.12.2026.'),
            'calculus': ('Grading system', 'Final grade uses quiz weights and arithmetic rounding.'),
            'economics': ('Grading System', 'Final grade boundaries are set after normalization.'),
        }
        failed = False
        requests = []

        def provider(request):
            requests.append(request.url.host)
            if failed or request.url.host == 'wiki.cs.hse.ru':
                return httpx.Response(503)
            for course, (heading, text) in pages.items():
                if course not in request.url.path.lower() and course != 'cpp':
                    continue
                if course == 'cpp' and 'programming_language_dsba' not in request.url.path.lower():
                    continue
                anchor = heading.replace(' ', '_')
                html = (f'<div id="mw-content-text"><div class="mw-parser-output"><h2><span id="{anchor}" '
                        f'class="mw-headline">{heading}</span></h2><pre>{text}</pre></div></div>'
                        'Время получения этой копии: 2026-11-27T07:42:36+00:00.')
                return httpx.Response(200, text=html)
            return httpx.Response(404)

        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            await refresh_references(self.db, self.sources, client)
            for question, expected in (
                ('Когда экзамен по C++?', '21.12.2026'),
                ('Как считается итог по матанализу?', 'arithmetic rounding'),
                ('Какой проходной балл по экономике?', 'after normalization'),
            ):
                response = await self.ask(question)
                self.assertIn(expected, self.requests[-1]['input'][0]['content'])
                self.assertIn('#', response['sources'][0]['url'])
                self.assertIn('копия зеркала', response['sources'][0]['title'])
            failed = True
            await refresh_references(self.db, self.sources, client)
        result = await self.ask('Как считается итог по матанализу?')
        self.assertIn('обновление не удалось', result['sources'][0]['title'])
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(self.requests[0]['tools'], [])
        self.assertIn('arithmetic rounding', self.requests[-1]['input'][0]['content'])
        self.assertNotIn('private-book', str(self.requests))
        self.assertIn('wiki.cs.hse.ru', requests)
        self.assertIn('wikics.site', requests)

    async def test_public_rules_and_exact_wiki_heading(self):
        self.db.save_wiki_reference('cpp', [
            dict(title='Grading system', text='Public calculation', url='https://example.test/#grades'),
            dict(title='Labs', text='Lab catalogue', url='https://example.test/#labs'),
        ], 'https://wiki.cs.hse.ru/cpp', None)
        self.db.save_wiki_reference('calculus', [
            dict(title='Materials / Results', text='Calculus scores', url='https://example.test/calculus#results'),
        ], 'https://wiki.cs.hse.ru/calculus', None)
        await self.ask('Как считается итог по C++?', reasoning=True)
        for request in self.requests:
            self.assertEqual(request['tools'], [])
            self.assertEqual(request['model'], 'gpt-6-luna')
            self.assertNotIn('CW2', str(request))
            self.assertNotIn('private-book', str(request))
        self.db.academic.save_material(OWNER, 'Labs', 'C++', 'Личный конспект Labs', None, None)
        for question, url in [('Найди материалы Labs в Wiki по C++', 'https://example.test/#labs'),
                              ('Покажи раздел Wiki Results по матанализу', 'https://example.test/calculus#results')]:
            response = await self.ask(question)
            self.assertEqual(response['sources'][0]['url'], url)

    async def test_number_after_inflected_work_name(self):
        self.save(self.cpp, [Grade('cw1', 'CW1', '8', '10')])
        response = await self.ask('Сколько за контрольную 2 по C++?')
        self.assertIn('ещё не выставлена', response['answer'])

    async def test_wiki_selects_requested_semester_before_result_limit(self):
        sections = [dict(title='Semester 1 / Grading system', text=f'Old rule {i}',
                         url='https://example.test/#first') for i in range(4)]
        sections += [
            dict(title='Semester 2 / Grading system', text='Oral exam counts twice.',
                 url='https://example.test/#second'),
            dict(title='Grading system', text='Semester | Exam weight\n1 | 20%\n2 | 60%',
                 url='https://example.test/#table'),
            dict(title='Grading system', text='Resits must be registered.',
                 url='https://example.test/#general'),
        ]
        self.db.save_wiki_reference('cpp', sections, 'https://example.test/', None)
        question = 'Что говорит Wiki об оценках по C++ за семестр 2?'
        response = await self.ask(question)
        facts = json.loads(self.requests[-1]['input'][0]['content'])['wiki_sections']
        text = '\n'.join(row['text'] for row in facts)
        self.assertIn('Oral exam counts twice', text)
        self.assertIn('2 | 60%', text)
        self.assertIn('Общая справка', text)
        self.assertNotIn('Old rule', text)
        self.assertNotIn('20%', text)
        urls = [source['url'] for source in response['sources']]
        self.assertIn('https://example.test/#second', urls)
        self.assertNotIn('https://example.test/#first', urls)
        api = TestClient(TestServer(make_miniapp(self.db, self.sources, TOKEN, OWNER, ORIGIN, OWNER)))
        self.addAsyncCleanup(api.close)
        await api.start_server()
        local = await api.post('/api/assistant', json={'question': question},
                               headers={'Authorization': 'tma ' + signed_data(OWNER), 'Origin': ORIGIN})
        self.assertEqual(local.status, 200)
        answer = (await local.json())['answer']
        self.assertIn('2 | 60%', answer)
        self.assertNotIn('20%', answer)
        self.assertNotIn('Old rule', answer)

    async def test_term_specific_final(self):
        self.save(self.cpp, [Grade('semester', 'Итог · семестр 1', '8'), Grade('final', 'Итог за курс', '6')])
        for question, want in [('Мой итог за первый семестр по C++?', 'семестр 1 · 8'),
                               ('Мой итог за модуль 1 по C++?', 'ещё не выставлена'),
                               ('Мой итог по C++?', 'Итог за курс · 6')]:
            self.assertIn(want, (await self.ask(question))['answer'])
        self.assertFalse(self.requests)

    async def test_unspecified_semester_requests_clarification_in_both_modes(self):
        for detailed in (False, True):
            answer = await self.ask('Мой итог за семестр по C++?', reasoning=detailed)
            self.assertIn('Уточни номер', answer['answer'])
        self.assertFalse(self.requests)

    async def test_target_score_uses_confirmed_calculator(self):
        with tempfile.TemporaryDirectory() as directory:
            policy = Path(directory) / 'policy.json'
            policy.write_text(json.dumps({'course': 'cpp', 'term': 'Семестр 1', 'confirmed': True,
                                          'source': 'https://example.test/grades', 'components': [
                                              {'id': 'cw2', 'name': 'Контрольная', 'weight': '0.2',
                                               'section': 'cpp', 'metric': 'cw2'},
                                              {'id': 'exam', 'name': 'Экзамен', 'weight': '0.8'},
                                          ]}), encoding='utf-8')
            with patch.dict('os.environ', {'STUDENT_GRADING_POLICY': str(policy)}):
                answer = await self.ask('Сколько нужно на экзамене по C++ для 8?')
                self.assertIn('Сценарий', answer['answer'])
                self.assertIn('минимум 10', answer['answer'])
                self.assertFalse(self.requests)
                wrong_period = await self.ask('Сколько нужно на экзамене по C++ за модуль 1 для 8?')
                self.assertNotIn('минимум 10', wrong_period['answer'])
