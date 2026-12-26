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
from autoparser.model import MOSCOW, SourceError, stamp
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
