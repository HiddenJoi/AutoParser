import asyncio
import json
import os
import unittest
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import httpx

from autoparser.assistant_chat import StudyAssistant
from autoparser.assistant_tools import StudyTools
from autoparser.catalog import AUDIENCES, GROUPS
from autoparser.config import Sources
from autoparser.hse_answers import day_range
from autoparser.model import Assignment, MOSCOW, SourceError, stamp
from autoparser.pad import TIMETABLE, group_ids, parse_lessons, parse_programme
from autoparser.smartlms import Credentials, LMS, LoginError, RemoteReader, validate_snapshot
from autoparser.store import Database
from autoparser.study_data import SMART, recent
from autoparser.study_sync import StudySync

UID = 64
NOW = datetime(2026, 12, 21, 12, tzinfo=MOSCOW)


def example():
    return dict(checked=stamp(), account_ref='d' * 64, courses=[
        dict(id=45, title='Calculus 1', url=LMS + '/course/view.php?id=45',
             activities=[dict(kind='page', title='Material', dates='', url=LMS + '/mod/page/view.php?id=114')])
    ], events=[dict(id=11, course_id=45, title='Personal event', subject='Calculus 1',
                    kind='due', time=(datetime.now(MOSCOW) + timedelta(days=1)).isoformat(timespec='minutes'),
                    due=True, url=LMS + '/mod/assign/view.php?id=37')])


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(UID, '262-1')

    async def test_remote_mode_never_uses_hse_password_or_follows_redirects(self):
        variables = dict(HSE_API_URL='http://127.0.0.1:8083/', HSE_API_TOKEN='x' * 36,
                         HSE_LOGIN='private-login', HSE_PASSWORD='never-send')
        with patch.dict(os.environ, variables):
            creds = Credentials.configured()
        self.assertTrue(creds.remote)
        self.assertNotIn(variables['HSE_API_TOKEN'], repr(creds))
        requests = []

        def handler(request):
            requests.append(request)
            self.assertEqual(str(request.url), 'http://127.0.0.1:8083/v1/snapshot')
            self.assertEqual(request.headers['authorization'], 'Bearer ' + 'x' * 36)
            self.assertNotIn('never-send', str(request.headers))
            if len(requests) == 1:
                return httpx.Response(200, json=example())
            return httpx.Response(302, headers={'location': 'https://other.invalid/example'})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            reader = RemoteReader(creds, client)
            self.assertEqual((await reader.snapshot(NOW))['courses'][0]['id'], 45)
            with self.assertRaises(httpx.HTTPStatusError):
                await reader.snapshot(NOW)
        self.assertEqual(len(requests), 2)

    def test_bad_remote_source_and_bad_records_are_not_accepted(self):
        for url in ('http://external.example/', 'https://user@host.invalid', 'https://host.invalid/?secret=1'):
            with patch.dict(os.environ, {'HSE_API_URL': url, 'HSE_API_TOKEN': 'z' * 40}):
                with self.assertRaises(SourceError):
                    Credentials.configured()
        for row in (example() | {'courses': [{}]}, example() | {'account_ref': ''},
                    example() | {'checked': '1999-01-01T00:00+00:00'}, example() | {'events': [{}]}):
            with self.assertRaises(SourceError):
                validate_snapshot(row)
        row = example()
        row['events'][0]['url'] = 'javascript:alert(1)'
        with self.assertRaises(SourceError):
            validate_snapshot(row)

    async def test_only_due_is_a_task_and_lms_is_excluded_from_cloud_tools(self):
        data = example()
        data['events'].append(dict(data['events'][0], id=12, title='Opening', due=False))
        self.db.study.save_lms(UID, 'account', data)
        self.assertEqual([r['title'] for r in self.db.academic.items(UID)], ['Personal event'])
        self.assertIsNone(self.db.study.snapshot(SMART, UID + 1))
        data['events'][0]['time'] = (datetime.now(MOSCOW) + timedelta(days=2)).isoformat(timespec='minutes')
        self.db.study.save_lms(UID, 'account', data)
        tools = StudyTools(self.db, Sources(), UID, UID, [], False, None)
        self.assertTrue(tools.changes())
        self.assertTrue(tools.assignments())
        tools.cloud_scope = True
        self.assertFalse(tools.changes())
        self.assertFalse(tools.assignments())
        self.db.study.bind(UID, 'new')
        self.assertIsNone(self.db.study.snapshot(SMART, UID))
        self.assertFalse(self.db.academic.items(UID))
        self.assertFalse(self.db.academic.changes(UID))

    async def test_bad_credentials_disable_further_logins(self):
        calls = []

        @asynccontextmanager
        async def open_reader(_):
            class Client:
                async def snapshot(self, now, previous):
                    calls.append(True)
                    raise LoginError('Проверь вход')
            yield Client()

        sync = StudySync(self.db, Sources(), UID, None, credentials=Credentials('name', 'pwd'),
                         lms_factory=open_reader)
        with self.assertLogs('autoparser.study_sync', 'WARNING'):
            await sync.refresh_lms()
            await sync.refresh_lms()
        self.assertEqual(calls, [True])
        self.assertTrue(self.db.study.snapshot(SMART, UID)['error'])
        self.assertFalse(self.db.academic.items(UID))

    def test_recent_requires_bounded_timezone_aware_stamp(self):
        self.assertTrue(recent(stamp(), 1))
        for value in (None, '', 'not-a-date', '2038-01-01', (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()):
            self.assertFalse(recent(value, 24))

    def test_ownerless_sync_does_not_disconnect_personal_lms(self):
        self.db.study.save_lms(UID, 'account', example())
        StudySync(self.db, Sources(), None, None)
        self.assertTrue(self.db.study.snapshot(SMART, UID)['body'])
        StudySync(self.db, Sources(), UID, None)
        self.assertIsNone(self.db.study.snapshot(SMART, UID))

    def test_validate_external_dates_ids_and_deadline_kinds(self):
        body = example()
        body['events'][0]['time'] = '2027-01-15T21:15:00Z'
        event = validate_snapshot(body)['events'][0]
        self.assertEqual(event['time'], '2027-01-16T00:15:00+03:00')
        for change in ({'time': '2027-01-03T08:13'}, {'kind': 'open'}, {'time': None}, {'id': -1}):
            with self.assertRaises(SourceError):
                validate_snapshot({**body, 'events': [event | change]})
        with self.assertRaises(SourceError):
            validate_snapshot({**body, 'account_ref': None})
        with self.assertRaises(SourceError):
            validate_snapshot({**body, 'courses': body['courses'] * 2})

    async def test_lms_material_number_and_quoted_description_are_scoped(self):
        body = example()
        body['courses'][0]['activities'] += [
            dict(title=f'Quiz {i}', dates='', text='Instructions for variant ' + str(i),
                 section='Chapter 3', kind='quiz', url=LMS + f'/mod/quiz/view.php?id={i}') for i in (2, 12)]
        self.db.study.save_lms(UID, 'account', body)
        assistant = StudyAssistant(self.db, Sources(), UID, UID, None, asyncio.Lock())

        async def ask(q):
            return await assistant.answer({'question': q}, {})

        result = await ask('Какое описание теста «Quiz 2» в SmartLMS?')
        self.assertIn('Instructions for variant 2', result['answer'])
        self.assertNotIn('variant 12', result['answer'])
        self.assertEqual(len(result['sources']), 1)
        result = await ask('Найди тест №2 в LMS')
        self.assertIn('Quiz 2', result['answer'])
        self.assertNotIn('Quiz 12', result['answer'])
        for q in ('Когда дедлайн теста 999 в ЛМС?', 'Покажи тест №9 в ЛМС',
                  'Найди материалы по орнитологии в SmartLMS', 'Покажи тесты в LMS у группы 263'):
            self.assertEqual((await ask(q))['status'], 'insufficient', q)


class ProgrammeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(UID, '262-1')
        self.assistant = StudyAssistant(self.db, Sources(), UID, UID, None, asyncio.Lock())
        self.state = {}
        for group in GROUPS:
            rows = []
            for when in ('2026-12-21', '2026-12-22'):
                for hour, course, room in [('09:30', 'Математический анализ', 'A' + group),
                                           ('09:30', 'Математический анализ', 'B' + group),
                                           ('11:10', 'Английский язык', 'E' + group)]:
                    rows.append(dict(date=when, beginLesson=hour, endLesson='10:50' if hour == '09:30' else '12:30',
                                     discipline=course, kindOfWork='Лекция', auditorium=room, lecturer='', building=''))
            self.db.study.save('schedule:' + group,
                               dict(start='2026-12-20', end='2027-01-01', url=TIMETABLE, group=group, lessons=rows))

    async def ask(self, query):
        with patch('autoparser.hse_answers.now_moscow', return_value=NOW), \
                patch('autoparser.assistant_lookup.now_moscow', return_value=NOW):
            return await self.assistant.answer({'question': query}, self.state)

    async def test_all_groups_and_subgroups_and_do_not_change_profile(self):
        for audience in AUDIENCES[1:]:
            answer = await self.ask('Расписание для группы ' + audience + ' сегодня')
            self.assertEqual(answer['status'], 'answered', audience)
            self.assertIn('A' + audience.split('-')[0], answer['answer'])
            self.assertIn('B' + audience.split('-')[0], answer['answer'])
            self.assertEqual('-' in audience, 'общее расписание' in answer['answer'])
            self.assertEqual(answer['cost_usd'], 0)
        self.assertEqual(self.db.user(UID)['audience'], '262-1')

    async def test_followup_preserves_group_only_in_same_context(self):
        first = await self.ask('Где английский у группы 266 сегодня?')
        self.assertIn('E266', first['answer'])
        second = await self.ask('А завтра?')
        self.assertIn('22.12.2026', second['answer'])
        self.assertIn('E266', second['answer'])
        self.assertNotIn('A266', second['answer'])
        reset = await self.ask('Все мои пары на завтра')
        self.assertIn('A262', reset['answer'])
        self.assertIn('E262', reset['answer'])

    async def test_no_guessing_dates_or_individual_rooms(self):
        for q in ('В какой именно аудитории я лично пишу матан сегодня?', 'Расписание группы 262-4 на завтра',
                  'Расписание группы 267 на 29.02.2027', 'Расписание 268 сегодня',
                  'Расписание 262 на 2031-02-23', 'Расписание 261 и 267 сегодня'):
            self.assertEqual((await self.ask(q))['status'], 'insufficient', q)
        self.db.study.fail('schedule:262', 'Unavailable')
        self.assertEqual((await self.ask('Расписание на завтра'))['status'], 'insufficient')

    def test_course_ids_and_checked_schedule_parsing(self):
        rows = [['БПАД' + g, '80' + g] for g in GROUPS] + [['Other', 111]]
        options = f"""<select role="timetable-courses"><option data-groups='{json.dumps(rows)}'></option></select>"""
        self.assertEqual(group_ids(options), {g: '80' + g for g in GROUPS})
        day = date(2026, 12, 21)
        lesson = dict(date=str(day), beginLesson='09:30', endLesson='10:50', discipline='Example')
        data = {'StatusCode': {'Code': 0}, 'Count': 3, 'Lessons': [lesson, lesson, dict(lesson, deletion_mark=True)]}
        self.assertEqual(len(parse_lessons(data, day, day)), 1)
        for override in ({'Count': 1}, {'Lessons': []}, {'StatusCode': {'Code': 1}},
                         {'Count': 1, 'Lessons': [dict(lesson, endLesson='08:30')]}):
            with self.assertRaises(SourceError):
                parse_lessons(data | override, day, day)
        with self.assertRaises(SourceError):
            parse_programme('calendar', '<h1>2024/25</h1><div class="post__text"></div>', 'https://www.hse.ru/')

    async def test_sync_defaults_to_all_groups(self):
        sync = StudySync(self.db, Sources(), UID, None)
        with patch('autoparser.study_sync.refresh_timetable') as refresh:
            await sync.refresh_schedule()
            self.assertEqual(refresh.await_args.args[2], GROUPS)

    def test_dates_are_inclusive_across_the_academic_new_year(self):
        for text, first, last in (
                ('с 29 декабря по 2 января', '2026-12-29', '2027-01-02'),
                ('9–14 января', '2027-01-09', '2027-01-14'),
                ('с 10 по 15 января', '2027-01-10', '2027-01-15'),
                ('22.12.26 - 3.1.27', '2026-12-22', '2027-01-03'),
                ('в мае', '2027-05-01', '2027-05-31'),
                ('на 2026-12-26', '2026-12-26', '2026-12-26'),
                ('через 2 дня', '2026-12-23', '2026-12-23')):
            self.assertEqual(tuple(map(str, day_range(text, NOW.date()))), (first, last), text)
        for text in ('31 февраля', 'в январе или марте', 'с 30 по 4 января', 'на 2031 год', 'в пятницу или субботу'):
            with self.assertRaises(ValueError, msg=text):
                day_range(text, NOW.date())

    async def test_schedule_period_and_invalid_subgroup(self):
        ans = await self.ask('Есть ли пары у 267 с 21 декабря по 22 декабря?')
        self.assertIn('21.12.2026', ans['answer'])
        self.assertIn('22.12.2026', ans['answer'])
        self.assertEqual((await self.ask('Пары группы 262 в декабре'))['status'], 'partial')
        self.assertEqual((await self.ask('Кто семинарист по C++ для 262-3?'))['status'], 'insufficient')

    async def test_calendar_boundary_must_be_verified_before_selecting_a_lesson(self):
        question = 'Когда первая пара после каникул?'
        self.assertEqual((await self.ask(question))['status'], 'insufficient')
        self.db.study.save('pad:calendar', dict(
            title='Календарь', url='https://www.hse.ru/ba/data/calendar/',
            sections=[dict(title='Зимние каникулы', text='Зимние каникулы | 19 декабря – 21 декабря |')]))
        result = await self.ask(question)
        self.assertEqual(result['status'], 'answered')
        self.assertEqual(len(result['sources']), 2)
        self.assertIn('22.12.2026 09:30', result['answer'])
        self.assertNotIn('21.12', result['answer'])
        self.assertEqual((await self.ask('Первая пара после летних каникул?'))['status'], 'insufficient')
        self.db.study.fail('pad:calendar', 'Unavailable')
        self.assertEqual((await self.ask(question))['status'], 'insufficient')

    async def test_gaps_and_selectors_in_conversational_timetable_questions(self):
        for question in ('Есть ли завтра занятия в 262?', 'Какая следующая у меня лекция по матану?',
                         'В какие дни недели у нас матан?', 'До скольки учимся в понедельник 21 декабря?'):
            self.state.clear()
            result = await self.ask(question)
            self.assertEqual(result['status'], 'answered', question)
            if 'скольки' in question:
                self.assertIn('12:30', result['answer'])
                self.assertNotIn('09:30', result['answer'])
            if 'дни недели' in question:
                self.assertIn('пн, вт', result['answer'])
        for question in ('Пары по физике на завтра', 'Расписание на вторник 21 декабря 2026'):
            self.assertEqual((await self.ask(question))['status'], 'insufficient', question)

    async def test_deadlines_respect_each_requested_number_and_subject(self):
        self.db.save_assignments('wiki:linear', [
            Assignment('linear', str(i), '262', f'HW {i}', f'2026-12-2{i}',
                       f'https://www.dropbox.com/s/fake/sheet{i}.pdf') for i in [1, 2, 3]])
        for q in ('Дедлайны HW 1 и HW 2 по линалу', 'Когда сдавать 1 и 2 дз по линалу?',
                  'Сроки HW 1–2 по линалу у 262-1', 'Дедлайны HW 1, 2 по линалу'):
            result = await self.ask(q)
            self.assertEqual(result['status'], 'answered', q)
            self.assertEqual(len(result['sources']), 2, q)
            self.assertIn('21.12.2026', result['answer'])
            self.assertIn('22.12.2026', result['answer'])
            self.assertNotIn('23.12.2026', result['answer'])
        self.assertEqual((await self.ask('Какой дедлайн HW3 по физике?'))['status'], 'insufficient')
        self.assertEqual((await self.ask('Дедлайны HW 1 и 7 по линалу'))['status'], 'partial')
        self.assertEqual((await self.ask('Когда сдавать HW 1-87 по линалу?'))['status'], 'insufficient')

    async def test_deadlines_have_group_month_and_time_guards(self):
        url = 'https://www.dropbox.com/s/fake/sheet.pdf'
        self.db.save_assignments('wiki:linear', [
            Assignment('linear', 'A', '262', 'HW 1', '2026-12-24', url + '?a=1'),
            Assignment('linear', 'B', '262', 'HW 2', '2027-01-15T20:30+03:00', url),
            Assignment('linear', 'C', '261', 'HW 3', '2027-01-12', url + '?a=2')])
        ans = await self.ask('Что сдавать в январе по линалу?')
        self.assertIn('HW 2', ans['answer'])
        self.assertNotIn('HW 1', ans['answer'])
        self.assertNotIn('HW 3', ans['answer'])
        other = await self.ask('А для 261?')
        self.assertIn('HW 3', other['answer'])
        self.assertNotIn('HW 2', other['answer'])
        key = self.db.study.register(0, 'wiki', 'linear', 'HW 2', url)
        self.db.study.index(key, [('hw2.pdf', 1, 'Deadline: 15.01.2027, 21:30 [MSK]')])
        conflict = await self.ask('Когда дедлайн HW 2 по линалу?')
        self.assertEqual(conflict['status'], 'insufficient')
        self.assertIn('21:30', conflict['answer'])
        self.assertIn('20:30', conflict['answer'])

    async def test_public_sign_in_guide_is_separate_from_private_lms(self):
        html = ('<div class="post__text"><h2>Портал SmartLMS</h2>'
                '<p>Для авторизации используй <a href="https://lk.hse.ru/">ЕЛК</a></p>'
                '<h2>Другой сервис</h2><p>Для авторизации используйте другой путь.</p></div>')
        self.db.study.save('pad:lmshelp', parse_programme('lmshelp', html, 'https://www.hse.ru/studyspravka/lms'))
        guide = await self.ask('Как мне войти в SmartLMS?')
        self.assertIn('ЕЛК', guide['answer'])
        self.assertNotIn('другой путь', guide['answer'])
        self.assertEqual((await self.ask('Покажи мои курсы в SmartLMS'))['status'], 'insufficient')
