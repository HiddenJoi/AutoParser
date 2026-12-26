import asyncio
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from aiogram import Bot, Dispatcher
from aiogram.methods import EditMessageText, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from cryptography.fernet import Fernet

from autoparser.bot import make_router
from autoparser.config import AssignmentSheet, GradeSheet, Metric, Sources
from autoparser.google import CALLBACK_PATH, PURPOSES, SCOPE, Google, GoogleSettings
from autoparser.model import MOSCOW, Assignment, Grade, SourceError
from autoparser.sheets import identity_key
from autoparser.store import Database
from autoparser.sync import Sync, deliver, grade_signature


class PilotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.database = Database(':memory:')
        self.addCleanup(self.database.close)
        self.enterContext(patch('autoparser.store.now_moscow', return_value=datetime(2026, 11, 24, tzinfo=MOSCOW)))

    async def test_assignment_change_routes_to_right_groups_and_deduplicates(self):
        db = self.database
        db.set_group(1, '261')
        db.set_group(2, '262-1')
        initial = Assignment('discrete', 'hw2b', '262', 'HW2b', '2026-11-28', 'https://example.org/hw2b')
        db.save_assignments('wiki:discrete', [initial], revision=10)
        self.assertEqual(db.pending(), [])
        shifted = replace(initial, deadline='2026-11-29')
        db.save_assignments('wiki:discrete', [shifted], revision=11)
        db.save_assignments('wiki:discrete', [shifted], revision=11)
        with self.assertRaises(SourceError):
            db.save_assignments('wiki:discrete', [initial], revision=10)
        with self.assertRaises(SourceError):
            db.save_assignments('wiki:discrete', [initial, initial], revision=12)
        db.source_error('wiki:discrete', 'Нет доступа')
        self.assertEqual([task.deadline for task in db.homework('262-1')], ['2026-11-29'])
        self.assertEqual(db.homework('261'), [])
        self.assertEqual(len(db.pending()), 1)
        sender = AsyncMock()
        await deliver(db, sender, owner_id=1, open_cohort=True)
        sender.send_message.assert_awaited_once()
        self.assertEqual(sender.send_message.await_args.args[0], 2)
        self.assertIn('Изменился дедлайн', sender.send_message.await_args.args[1])
        self.assertEqual(db.pending(), [])

    async def test_google_oauth_sheet_import_and_private_grades(self):
        db = self.database
        grades_sheet = GradeSheet('scores', 'demo-grades', 'Results!A1:C5', course='discrete', audience='262',
                                  student_column='Student', metrics=(Metric('hw', 'HW2b', column='Score', maximum='10'),))
        assignments_sheet = AssignmentSheet('dates', 'demo-tasks', 'ДЗ!A1:F20')
        sources = Sources((), (assignments_sheet,), (grades_sheet,))
        current_scores = {'demo-a': '', 'demo-b': '7'}
        authorizations = []

        def google_response(request):
            if request.method == 'POST':
                fields = parse_qs(request.content.decode())
                if fields['grant_type'] == ['authorization_code']:
                    self.assertTrue(fields['code_verifier'][0])
                    self.assertEqual(fields['redirect_uri'], ['https://example.org' + CALLBACK_PATH])
                    return httpx.Response(200, json={'refresh_token': 'refresh-' + fields['code'][0],
                                                    'access_token': fields['code'][0], 'scope': ' '.join(PURPOSES['sheets'])})
                token = fields['refresh_token'][0].removeprefix('refresh-')
                return httpx.Response(200, json={'access_token': token, 'expires_in': 3600})
            if request.url.host == 'openidconnect.googleapis.com':
                return httpx.Response(200, json={'sub': request.headers['Authorization'].split()[-1]})
            authorizations.append(request.headers['Authorization'])
            if 'demo-tasks' in request.url.path:
                self.assertEqual(request.headers['Authorization'], 'Bearer demo-a')
                values = [list(assignments_sheet.columns.values()),
                          ['sheet-hw12', 'calculus', '262-1', 'Homework 12', '01.12.2026', 'https://example.org/hw']]
            else:
                self.assertEqual(request.url.params['ranges'], 'Results!A1:C5')
                values = [['Student', 'Score'], *[[key, score] for key, score in current_scores.items()]]
            return httpx.Response(200, json={'valueRanges': [{'values': values}]})

        settings = GoogleSettings('id', 'secret', 'https://example.org' + CALLBACK_PATH, Fernet.generate_key().decode())
        async with httpx.AsyncClient(transport=httpx.MockTransport(google_response)) as client:
            google = Google(settings, client, db)
            for user_id, key, group in ((101, 'demo-a', '262-1'), (102, 'demo-b', '262-2')):
                invite = db.issue_invite(user_id, group, [('scores', grade_signature(grades_sheet), identity_key(key))])
                self.assertFalse(db.redeem_invite(invite, 500))
                self.assertTrue(db.redeem_invite(invite, user_id))
                self.assertFalse(db.redeem_invite(invite, user_id))
                query = parse_qs(urlsplit(google.begin(user_id, 'sheets')).query)
                self.assertEqual(set(query['scope'][0].split()), {'openid', 'email', SCOPE})
                self.assertEqual(query['code_challenge_method'], ['S256'])
                callback = make_mocked_request('GET', f'{CALLBACK_PATH}?state={query["state"][0]}&code={key}')
                response = await google.callback(callback)
                self.assertEqual(response.status, 200)
                self.assertEqual((await google.callback(callback)).status, 400)
                confirmation = response.text.split()[-1]
                self.assertFalse(google.confirm(500, confirmation))
                self.assertTrue(google.confirm(user_id, confirmation))
                self.assertFalse(google.confirm(user_id, confirmation))
                self.assertNotIn(key.encode(), db.user(user_id)['credential'])

            sync = Sync(db, sources, client, google, 101, open_cohort=True)
            await sync.sync_assignment_sheets()
            await sync.sync_grades()
            self.assertEqual([task.key for task in db.homework('262-1')], ['sheet-hw12'])
            self.assertEqual(db.homework('262-2'), [])
            self.assertEqual(db.pending(), [])
            self.assertEqual(db.read_grades('scores', 101), [])
            self.assertEqual(db.read_grades('scores', 102)[0].value, '7')
            current_scores.update({'demo-a': '0', 'demo-b': '8'})
            await sync.sync_grades()
            await sync.sync_grades()
            self.assertEqual([(item['user_id'], item['body'].splitlines()[-1]) for item in db.pending()],
                             [(101, '0/10'), (102, '8/10')])
            self.assertEqual(set(authorizations), {'Bearer demo-a', 'Bearer demo-b'})

            router = make_router(db, sources, google, 101, True, asyncio.Event().set)
            dispatcher = Dispatcher()
            dispatcher.include_router(router)
            async with Bot('123456:demotoken') as bot:
                with patch.object(Bot, '__call__', new_callable=AsyncMock) as respond:
                    for uid in (101, 102):
                        await dispatcher.feed_update(bot, message_update(uid, '/grades'))
                        menu = respond.await_args.args[0]
                        self.assertIsInstance(menu, SendMessage)
                        self.assertTrue(menu.protect_content)
                        self.assertNotIn('/10', menu.text)
                        button = menu.reply_markup.inline_keyboard[0][0]
                        await dispatcher.feed_update(bot, callback_update(uid, button.callback_data))
                    await dispatcher.feed_update(bot, message_update(101, '/grades', private=False))
                    responses = [call.args[0] for call in respond.await_args_list if isinstance(call.args[0], EditMessageText)]
                    self.assertEqual(len(responses), 2)
                    self.assertIn('0/10', responses[0].text)
                    self.assertNotIn('8/10', responses[0].text)
                    self.assertIn('8/10', responses[1].text)

            google.disconnect(101)
            self.assertEqual(db.read_grades('scores', 101), [])
            self.assertEqual([item['user_id'] for item in db.pending()], [102])

    async def test_owner_can_enter_group_and_other_users_cannot_change_state(self):
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router(self.database, Sources(), None, 101, False, lambda: None))
        async with Bot('123456:demotoken') as bot:
            with patch.object(Bot, '__call__', new_callable=AsyncMock) as respond:
                await dispatcher.feed_update(bot, message_update(101, '/start'))
                await dispatcher.feed_update(bot, message_update(101, '/group 262-1'))
                await dispatcher.feed_update(bot, message_update(102, '/group 262-2'))
                await dispatcher.feed_update(bot, message_update(102, '/start'))
                self.assertEqual(respond.await_count, 3)
                self.assertIn('ПАД', respond.await_args_list[0].args[0].text)
                self.assertIn('владельцу', respond.await_args_list[-1].args[0].text)
        self.assertEqual(self.database.user(101)['audience'], '262-1')
        self.assertIsNone(self.database.user(102))

    async def test_homework_and_status_are_private_bot_commands(self):
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router(self.database, Sources(), None, 101, False, lambda: None))
        async with Bot('123456:demotoken') as bot:
            with patch.object(Bot, '__call__', new_callable=AsyncMock) as respond:
                for text in ('#учёба Сдать работу к пятнице', '/group 261', '/hw'):
                    await dispatcher.feed_update(bot, message_update(101, text, private=False))
                respond.assert_not_awaited()
                self.assertIsNone(self.database.user(101))
                self.assertEqual(self.database.academic.pending(101), [])
                self.assertEqual(self.database.academic.items(101), [])
                for command in ('/homework', '/hw', '/status'):
                    await dispatcher.feed_update(bot, message_update(101, command))
                messages = [call.args[0].text for call in respond.await_args_list]
                self.assertEqual(len(messages), 3)
                self.assertEqual(messages[0], messages[1])
                self.assertIn('Wiki', messages[2])

    async def test_ask_is_owner_only_and_uses_local_sources(self):
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router(self.database, Sources(), None, 101, True, lambda: None))
        self.database.study.save_lms(101, 'owner', {'events': [], 'courses': [
            {'id': 42, 'title': 'Private calculus', 'url': 'https://edu.hse.ru/course/view.php?id=42',
             'activities': []}]})
        async with Bot('123456:demotoken') as bot:
            with patch.object(Bot, '__call__', new_callable=AsyncMock) as respond:
                await dispatcher.feed_update(bot, message_update(101, '/ask Курсы в LMS', private=False))
                await dispatcher.feed_update(bot, message_update(102, '/ask Курсы в LMS'))
                respond.assert_not_awaited()
                await dispatcher.feed_update(bot, message_update(101, '/ask Курсы в LMS'))
                reply = respond.await_args.args[0]
                self.assertIn('Private calculus', reply.text)
                self.assertIn('https://edu.hse.ru/', reply.text)
                self.assertTrue(reply.protect_content)
                await dispatcher.feed_update(bot, message_update(101, '/ask новый разговор'))
                self.assertIn('сброшен', respond.await_args.args[0].text)

    async def test_desktop_oauth_completes_on_loopback(self):
        with patch.dict('os.environ', {
            'GOOGLE_OAUTH_CLIENT_ID': 'desktop-client', 'GOOGLE_OAUTH_CLIENT_SECRET': 'desktop-secret',
            'GOOGLE_TOKEN_KEY': Fernet.generate_key().decode(), 'OAUTH_HTTP_PORT': '8181',
        }, clear=True):
            settings = GoogleSettings.from_env()
            self.assertEqual(settings.redirect_uri, 'http://127.0.0.1:8181/')
            with patch.dict('os.environ', {'GOOGLE_REDIRECT_URI': 'http://192.168.0.2:8181/'}):
                with self.assertRaises(SourceError):
                    GoogleSettings.from_env()

        def google_response(request):
            if request.method == 'POST':
                fields = parse_qs(request.content.decode())
                self.assertEqual(fields['redirect_uri'], [settings.redirect_uri])
                self.assertTrue(fields['code_verifier'][0])
                return httpx.Response(200, json={'refresh_token': 'test-refresh', 'access_token': 'test-access',
                                                'scope': ' '.join(PURPOSES['identity'])})
            self.assertEqual(request.headers['Authorization'], 'Bearer test-access')
            return httpx.Response(200, json={'sub': 'desktop-subject'})

        async with httpx.AsyncClient(transport=httpx.MockTransport(google_response)) as client:
            google = Google(settings, client, self.database)
            url = urlsplit(google.begin(101))
            self.assertEqual(url.hostname, 'accounts.google.com')
            params = parse_qs(url.query)
            self.assertEqual(set(params['scope'][0].split()), {'openid', 'email'})
            self.assertEqual(params['redirect_uri'], [settings.redirect_uri])
            async with TestClient(TestServer(google.web_app(), host='127.0.0.1')) as browser:
                result = await browser.get('/', params={'state': params['state'][0], 'code': 'test-code'})
                self.assertEqual(result.status, 200)
                confirmation = (await result.text()).split()[-1]
            self.assertFalse(google.confirm(102, confirmation))
            self.assertTrue(google.confirm(101, confirmation))
            user = self.database.user(101)
            self.assertEqual(user['google_sub'], 'desktop-subject')
            self.assertNotIn(b'test-refresh', user['credential'])

    async def test_personal_owner_can_read_public_scores_without_google_login(self):
        db = self.database
        sheet = GradeSheet('public-scores', 'demo-book', 'Scores!A1:C50', course='discrete',
                           student_column='Student', group_column='Group', student_full_name=True,
                           metrics=(Metric('hw', 'Задание', column='Score'),))
        sources = Sources(grade_sheets=(sheet,))
        for user_id, group, fio in ((101, '262-1', 'Студент Первый'), (102, '262-2', 'Студент Второй')):
            db.set_group(user_id, group)
            db.set_sheet_preferences(user_id, fio=fio)

        def sheets_response(request):
            self.assertEqual(request.headers['X-Goog-Api-Key'], 'local-key')
            self.assertNotIn('Authorization', request.headers)
            return httpx.Response(200, json={'valueRanges': [{'values': [
                ['Student', 'Group', 'Score'], ['Студент Первый', '262-1', '0'], ['Студент Второй', '262-2', '9'],
            ]}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(sheets_response)) as client:
            sync = Sync(db, sources, client, None, 101, 'local-key')
            await sync.sync_grades()
            self.assertIsNone(db.user(101)['credential'])
            self.assertEqual(db.read_grades(sheet.id, 101)[0].value, '0')
            self.assertEqual(db.read_grades(sheet.id, 102), [])
            dispatcher = Dispatcher()
            dispatcher.include_router(make_router(db, sources, None, 101, False, lambda: None, sync))
            async with Bot('123456:demotoken') as bot:
                with patch.object(Bot, '__call__', new_callable=AsyncMock) as send:
                    await dispatcher.feed_update(bot, message_update(101, '/grades'))
                    await dispatcher.feed_update(bot, message_update(102, '/grades'))
                    send.assert_awaited_once()
                    menu = send.await_args.args[0]
                    self.assertTrue(menu.protect_content)
                    await dispatcher.feed_update(bot, callback_update(101, menu.reply_markup.inline_keyboard[0][0].callback_data))
                    self.assertIn('Задание — 0', send.await_args.args[0].text)
                    self.assertEqual([button.text for row in send.await_args.args[0].reply_markup.inline_keyboard for button in row],
                                     ['К предметам'])

    async def test_grades_menu_navigates_pages_and_explains_import_status(self):
        db = self.database
        db.set_group(101, '262-1')
        db.set_sheet_preferences(101, fio='Студент Первый')
        sheets = [GradeSheet(key, 'demo-book', f"'{section}'!A:B", course='english', section=section,
                             student_full_name=True)
                  for key, section in (('mock-tests', 'Тесты'), ('mock-hw', 'Домашние работы'), ('mock-att', 'Посещаемость'))]
        for sheet, grades in ((sheets[0], [Grade(str(i), f'Тест {i:02}', str(i)) for i in range(1, 26)]), (sheets[1], [])):
            db.save_grades(sheet.id, 101, grade_signature(sheet), '', None, 'english', grades, automatic=True)
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router(db, Sources(grade_sheets=tuple(sheets)), None, 101, False, lambda: None))
        async with Bot('123456:demotoken') as bot:
            with patch.object(Bot, '__call__', new_callable=AsyncMock) as send, patch.object(db, 'read_grades', wraps=db.read_grades) as read:
                async def press(view, label):
                    button = next(button for row in view.reply_markup.inline_keyboard for button in row if button.text == label)
                    self.assertLessEqual(len(button.callback_data.encode()), 64)
                    await dispatcher.feed_update(bot, callback_update(101, button.callback_data))
                    return send.await_args.args[0]

                await dispatcher.feed_update(bot, message_update(101, '/grades'))
                subjects = send.await_args.args[0]
                sections = await press(subjects, 'English Language')
                read.assert_not_called()
                tests = await press(sections, 'Тесты')
                self.assertIsInstance(tests, EditMessageText)
                self.assertEqual(tests.message_id, 1)
                read.assert_called_once_with('mock-tests', 101)
                self.assertEqual(tests.text.count('Тест '), 8)
                self.assertEqual([button.text for button in tests.reply_markup.inline_keyboard[0]], ['1/4', '→'])
                page = await press(tests, '→')
                self.assertIn('Тест 09', page.text)
                self.assertNotIn('Тест 08', page.text)
                page = await press(await press(page, '→'), '→')
                self.assertEqual(page.text.count('Тест '), 1)
                self.assertIn('Тест 25', page.text)
                self.assertEqual([button.text for button in page.reply_markup.inline_keyboard[0]], ['←', '4/4'])
                self.assertIn('Тест 17', (await press(page, '←')).text)
                sections = await press(page, 'К разделам')
                empty = await press(sections, 'Домашние работы')
                self.assertIn('В ведомости пока нет оценок', empty.text)
                loading = await press(sections, 'Посещаемость')
                self.assertIn('ожидает обновления', loading.text)
                self.assertNotIn('/name', loading.text)
                db.source_error('mock-att', 'Таблица недоступна', 101)
                self.assertIn('Таблица недоступна', (await press(sections, 'Посещаемость')).text)
                self.assertIn('Выбери предмет', (await press(loading, 'К предметам')).text)

    async def test_manual_grade_menu_handles_many_sections_and_rechecks_callback_access(self):
        db = self.database
        db.set_group(101, '262-1')
        db.set_sheet_preferences(101, mode='manual', fio='Студент Первый')
        for i in range(11):
            source = f'user-mock-{i}'
            db.add_manual_sheet(101, source, 'grades', {'id': source, 'spreadsheet': 'book',
                                'range': f"'Grades'!A{i + 1}:B{i + 3}", 'course': 'cpp', 'section': 'Ведомость',
                                'student_column': 'Student', 'student_full_name': True})
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router(db, Sources(), None, 101, True, lambda: None))
        db.set_credential(101, b'mocked-credential')
        async with Bot('123456:demotoken') as bot:
            with patch.object(Bot, '__call__', new_callable=AsyncMock) as send:
                await dispatcher.feed_update(bot, message_update(101, '/grades'))
                subject = send.await_args.args[0].reply_markup.inline_keyboard[0][0].callback_data
                await dispatcher.feed_update(bot, callback_update(101, subject))
                first = send.await_args.args[0].reply_markup.inline_keyboard
                self.assertEqual(len(first), 12)
                self.assertEqual(len({row[0].text for row in first[:10]}), 10)
                self.assertIn("'Grades'!", first[0][0].text)
                await dispatcher.feed_update(bot, callback_update(101, first[-2][-1].callback_data))
                second = send.await_args.args[0].reply_markup.inline_keyboard
                self.assertEqual(len(second), 3)
                self.assertEqual([button.text for button in second[-2]], ['←', '2/2'])

                old_section = first[0][0].callback_data
                send.reset_mock()
                await dispatcher.feed_update(bot, callback_update(102, old_section, chat_user_id=101))
                await dispatcher.feed_update(bot, callback_update(101, old_section, private=False))
                self.assertFalse(any(isinstance(call.args[0], EditMessageText) for call in send.await_args_list))
                db.remove_manual_sheet(101, 'user-mock-0')
                await dispatcher.feed_update(bot, callback_update(101, old_section))
                self.assertIn('Раздел недоступен', send.await_args.args[0].text)
                db.set_group(101, '263')
                await dispatcher.feed_update(bot, callback_update(101, subject))
                self.assertIn('Открой /grades заново', send.await_args.args[0].text)


def message_update(user_id: int, text: str, private: bool = True) -> Update:
    return Update(update_id=1, message=Message(
        message_id=1, date=datetime.now(timezone.utc), text=text,
        chat=Chat(id=user_id if private else -1000, type='private' if private else 'group'),
        from_user=User(id=user_id, is_bot=False, first_name='Demo'),
    ))


def callback_update(user_id: int, data: str, *, chat_user_id: int | None = None, private: bool = True) -> Update:
    message = message_update(chat_user_id or user_id, 'Меню оценок', private).message
    sender = User(id=user_id, is_bot=False, first_name='Demo')
    return Update(update_id=2, callback_query=CallbackQuery(id='demo', from_user=sender, message=message,
                                                           data=data, chat_instance='demo'))
