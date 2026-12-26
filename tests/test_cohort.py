import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
from aiohttp.test_utils import make_mocked_request
from aiogram import Bot, Dispatcher
from cryptography.fernet import Fernet

from autoparser.bot import make_router
from autoparser.config import GradeSheet, Metric, RosterEntry, Sources, load_sources
from autoparser.google import CALLBACK_PATH, PURPOSES, SCOPE, Google, GoogleSettings, granted_scopes
from autoparser.model import MOSCOW, PersonalTask, SourceError
from autoparser.profiles import grade_profiles, grade_signature, manual_profiles
from autoparser.sheets import identity_key
from autoparser.store import Database
from autoparser.sync import Sync
from test_pilot import message_update


class CohortTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / 'pilot.sqlite3'
        self.database = Database(self.path)
        self.addCleanup(lambda: self.database.close())
        self.enterContext(patch('autoparser.store.now_moscow', return_value=datetime(2026, 11, 24, tzinfo=MOSCOW)))

    def new_google(self, client):
        settings = GoogleSettings('demo', 'secret', 'https://example.org' + CALLBACK_PATH, Fernet.generate_key().decode())
        return Google(settings, client, self.database)

    async def login(self, google, user_id, purpose, account, required):
        request = parse_qs(urlsplit(google.begin(user_id, purpose)).query)
        self.assertEqual(set(request['scope'][0].split()), required)
        callback = make_mocked_request('GET', f'{CALLBACK_PATH}?state={request["state"][0]}&code={account}')
        response = await google.callback(callback)
        self.assertEqual(response.status, 200)
        self.assertFalse(google.confirm(user_id + 1000, response.text.split()[-1]))
        self.assertTrue(google.confirm(user_id, response.text.split()[-1]))

    async def test_workbooks_are_bound_locally_and_missing_ids_never_reach_google(self):
        config = self.path.parent / 'sources.json'
        local = self.path.parent / 'pad-books.local.json'
        local.write_text('{"calculus":"test-book","cpp":""}', encoding='utf-8')
        sources = load_sources(config, include_pad=True)
        calculus = {s.spreadsheet for s in sources.grade_sheets if s.course == 'calculus'}
        self.assertEqual(calculus, {'test-book'})
        missing = next(s for s in sources.grade_sheets if s.course == 'cpp')
        reader = AsyncMock()
        sync = Sync(self.database, sources, None, None, None, sheets_key='unused')
        with self.assertRaisesRegex(SourceError, 'pad-books'):
            await sync.sheet_data(missing, None, reader)
        reader.assert_not_awaited()
        local.write_text('{"cpp":"not a valid id"}', encoding='utf-8')
        with self.assertRaises(SourceError):
            load_sources(config, include_pad=True)

    async def test_google_login_requests_only_selected_permissions(self):
        db = self.database
        db.set_group(101, '261')
        for purpose in ('sheets', 'identity'):
            scopes = PURPOSES[purpose]

            def api(request, scopes=scopes):
                if request.method == 'POST':
                    return httpx.Response(200, json={'access_token': 'access', 'refresh_token': 'refresh',
                                                    'scope': ' '.join(scopes)})
                return httpx.Response(200, json={'sub': 'alice', 'email': 'alice@example.test',
                                                 'hd': 'example.test', 'email_verified': True})

            async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as client:
                google = self.new_google(client)
                await self.login(google, 101, purpose, 'alice', scopes)
            self.assertEqual(granted_scopes(db.user(101)), scopes)
            if purpose == 'sheets':
                db.set_sheet_preferences(101, mode='manual')
                db.add_manual_sheet(101, 'user-tasks', 'assignments', {})
                db.save_personal_tasks(db.user(101), 'user-tasks', 'C++', [PersonalTask('1', 'ДЗ', None, '')])
                self.assertTrue(db.personal_homework(101))
        self.assertFalse(db.personal_homework(101))

    async def test_verified_names_and_public_sheet_with_other_students(self):
        db = self.database
        sheet = GradeSheet('public', 'demo-doc', 'Grades!A1:D50', course='cpp', student_column='Student',
                           email_column='Email', group_column='Group', metrics=(Metric('exam', 'Экзамен', column='Score'),))
        roster_sheet = GradeSheet('short-names', 'demo-roster', 'Grades!A1:D50', course='linear', audience='261',
                                  student_column='Student', student_full_name=True, student_name_variants=('surname_given',),
                                  metrics=(Metric('exam', 'Экзамен', column='Score'),))
        sources = Sources(grade_sheets=(sheet, roster_sheet), roster=(
            RosterEntry('alice@example.test', 'Фамилия Имя Отчество', '261-1'),
            RosterEntry('coincidence@example.test', 'Фамилия Имя Другое', '261-2'),
        ))
        for user, group, email in ((101, '261', 'alice@example.test'), (102, '267-2', 'bob@example.test')):
            db.set_group(user, group)
            db.set_sheet_preferences(user, fio='Фамилия Имя Отчество')
            db.set_credential(user, b'demo', email, email, 'openid email')
        calls = []

        def api(request):
            self.assertEqual(request.headers['X-Goog-Api-Key'], 'server-key')
            self.assertNotIn('Authorization', request.headers)
            calls.append(request.url.path)
            rows = [['Student', 'Email', 'Group', 'Score'],
                    ['Фамилия Имя Отчество', 'alice@example.test', '261-1', '0'],
                    ['Фамилия Имя Отчество', 'bob@example.test', '267-2', '9']]
            return httpx.Response(200, json={'valueRanges': [{'values': rows}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as client:
            sync = Sync(db, sources, client, None, None, 'server-key', open_cohort=True)
            await sync.sync_grades()
            self.assertEqual(len(calls), 1)  # The ambiguous roster source is not read.
            self.assertEqual(db.read_grades('public', 101)[0].value, '0')
            self.assertEqual(db.read_grades('public', 102)[0].value, '9')
            self.assertEqual(db.read_grades('short-names', 101), [])
            db.set_sheet_preferences(101, fio='Чужое Имя Фамилия')
            await sync.sync_grades()
            self.assertEqual(db.read_grades('public', 101), [])
            self.assertIn('одноразовая привязка', db.source_status('public', 101)['error'])
            self.assertEqual(db.read_grades('public', 102)[0].value, '9')

    async def test_manual_wizard_keeps_multiple_blocks_private(self):
        db = self.database
        def api(request):
            if 'values:batchGet' not in request.url.path:
                return httpx.Response(200, json={'sheets': [{'properties': {'title': 'Дедлайны'}},
                                                            {'properties': {'title': 'Скрыто', 'hidden': True}}]})
            span = request.url.params['ranges']
            header = ['ID', 'Title', 'Due']
            rows = [header] if span.endswith(':C2') else [[], header, ['hw', 'Личное задание', '15.12.2026']]
            return httpx.Response(200, json={'valueRanges': [{'values': rows}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as client:
            sync = Sync(db, Sources(), client, None, None, 'server-key', open_cohort=True)
            dispatch = Dispatcher()
            dispatch.include_router(make_router(db, Sources(), None, None, True, lambda: None, sync))
            async with Bot('123456:demotoken') as bot:
                with patch.object(Bot, '__call__', new_callable=AsyncMock):
                    for text in ('/group 261', '/setup manual', '/add_sheet',
                                 'https://docs.google.com/spreadsheets/d/demo-doc/edit', '1', 'A1:C30 2',
                                 'assignments calculus', 'ID | Title | Due'):
                        await dispatch.feed_update(bot, message_update(101, text))
                    for text in ('/add_sheet', 'https://docs.google.com/spreadsheets/d/demo-doc/edit', '1', 'A1:C30 2',
                                 'assignments cpp', 'ID | Title | Due'):
                        await dispatch.feed_update(bot, message_update(101, text))
                    await dispatch.feed_update(bot, message_update(102, '/group 267-2'))
            self.assertEqual({sheet.course for sheet in manual_profiles(db, 101)}, {'calculus', 'cpp'})
            self.assertEqual(manual_profiles(db, 102), [])
            await sync.sync_manual_assignments()
            self.assertEqual(len(db.personal_homework(101)), 2)
            self.assertEqual(db.personal_homework(102), [])
            db.set_sheet_preferences(101, mode='auto')
            self.assertEqual(db.personal_homework(101), [])


class MigrationAndCatalogueTests(unittest.TestCase):
    def test_migration_preserves_group_and_admin_binding(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'legacy.sqlite3'
            old = sqlite3.connect(path)
            old.executescript('''CREATE TABLE users (id INTEGER PRIMARY KEY, audience TEXT, verified_audience TEXT,
                                 notified INTEGER NOT NULL DEFAULT 1, credential BLOB);
                                 CREATE TABLE grade_matches (user_id INTEGER NOT NULL, source TEXT NOT NULL,
                                 signature TEXT NOT NULL, row_key TEXT NOT NULL, PRIMARY KEY(user_id, source));''')
            old.execute('INSERT INTO users VALUES (101, ?, ?, 1, ?)', ('262-1', '262-1', b'old'))
            sheet = GradeSheet('demo', 'book', 'Grades!A1:B30', course='cpp', student_column='Student')
            old.execute('INSERT INTO grade_matches VALUES (101, ?, ?, ?)', (sheet.id, grade_signature(sheet), identity_key('demo')))
            old.commit()
            old.close()
            db = Database(path)
            try:
                self.assertEqual(db.user(101)['audience'], '262-1')
                self.assertEqual(granted_scopes(db.user(101)), {SCOPE})
                self.assertTrue(db.has_grade_match(sheet.id, grade_signature(sheet), 101))
                self.assertEqual(db.user(101)['sheet_mode'], 'auto')
            finally:
                db.close()

    def test_all_subgroups_have_the_six_preset_subjects(self):
        sources = load_sources(Path('config/unused.json'), include_pad=True)
        db = Database(':memory:')
        self.addCleanup(db.close)
        for group in range(261, 268):
            for subgroup in (1, 2):
                audience = f'{group}-{subgroup}'
                db.set_group(100, audience)
                sheets = grade_profiles(db, sources, db.user(100))
                self.assertEqual({sheet.course for sheet in sheets},
                                 {'cpp', 'english', 'economics', 'discrete', 'linear', 'calculus'})
                self.assertTrue(all(sheet.audience == audience for sheet in sheets if sheet.course == 'english'))

