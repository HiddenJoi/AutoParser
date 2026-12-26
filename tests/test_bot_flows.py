"""Telegram dispatch with real in-memory FSM and database, no network transport."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from aiogram import Bot, Dispatcher
from aiogram.methods import EditMessageText, SendMessage

from autoparser.bot import answer_list, freshness, make_router, study_message
from autoparser.config import Sources
from autoparser.model import Assignment, SourceError
from autoparser.profiles import manual_profiles
from autoparser.setup import manual_profile, sheet_ranges, workbook_id
from autoparser.store import Database
from test_pilot import callback_update, message_update

OWNER, OTHER = 51, 52
BOOK = 'https://docs.google.com/spreadsheets/d/study_book-42/edit#gid=1'


class FormatTests(unittest.TestCase):
    def test_long_unicode_answer_preserves_choices_and_only_first_three_unique_safe_links(self):
        valid = ['https://example.test/' + str(n) for n in range(4)]
        links = ['http://example.test', 'https://user@example.test', 'https://[bad', '',
                 'https://example.test/' + 'a' * 860, valid[0], *valid]
        text = study_message({'answer': '🧮' * 5000, 'choices': ['Первый', 'Второй'],
                              'sources': [{'url': link} for link in links]})
        self.assertLessEqual(len(text.encode('utf-16-le')), 8000)
        self.assertTrue(text.endswith('…\n\nПервый · Второй\n' + '\n'.join(valid[:3])))
        self.assertEqual(text.count('https://'), 3)
        self.assertEqual(study_message({'answer': 'Коротко'}), 'Коротко')

    def test_freshness_separates_old_copy_from_first_failure(self):
        self.assertIn('ожидает', freshness(None))
        self.assertEqual(freshness({'last_success': None, 'error': 'Нет доступа'}), 'Нет доступа')
        stamp = {'last_success': '2026-12-31T22:15:00Z', 'error': 'HTTP 503'}
        self.assertIn('01.01 01:15 МСК', freshness(stamp))
        self.assertIn('HTTP 503', freshness(stamp))

    def test_workbook_and_range_validate_origin_size_and_escape_tab_name(self):
        self.assertEqual(workbook_id('  ' + BOOK), 'study_book-42')
        for link in [BOOK.replace('https:', 'http:'), BOOK.replace('.com/', '.com.example/'),
                     BOOK.replace('docs', 'example@docs'), 'https://[bad', 'https://docs.google.com/files/123']:
            with self.subTest(link=link), self.assertRaises(SourceError):
                workbook_id(link)
        self.assertEqual(sheet_ranges("O'Neil", 'a2:cv2001 4'),
                         ("'O''Neil'!A2:CV2001", "'O''Neil'!A4:CV4", 3))
        for value in ('A1:CW3', 'A1:A2001', 'A4:B10 3', 'A4:B10 10', 'B1:A2', 'A0:B2', 'B2:D'):
            with self.subTest(value=value), self.assertRaises(SourceError):
                sheet_ranges('Grades', value)

    def test_manual_grades_reject_ambiguous_names_and_out_of_range_column_indices(self):
        draft = dict(kind='grades', tab='G', headers=['Имя', 'Тест', 'Тест', 'Макс', 'Статус'],
                     spreadsheet='book', range="'G'!C1:G8", course='cpp', header_row=1)
        for text in ['Имя | - | -\nДЗ | Тест | - | -', 'Имя | - | -\nДЗ | @B | - | -',
                     'Имя | Имя | -\nДЗ | @D | - | -', 'Имя | - | -\nДЗ | - | Макс | -',
                     'Имя | - | -\nнет полей', 'Имя | - | -' + '\nДЗ | @E | - | -' * 41]:
            with self.subTest(text=text[:35]), self.assertRaises(SourceError):
                manual_profile(draft, text)
        profile = manual_profile(draft, 'Имя | - | -\nТест 1 | @D | Макс | -\nЗачёт | - | - | @G')
        self.assertEqual(profile['metrics'][0]['column'], '@D')
        self.assertEqual(profile['metrics'][1]['status_column'], '@G')
        self.assertIsNone(profile['metrics'][1]['column'])


class TelegramFlows(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.refresh = Mock()
        self.bot = await self.enterAsyncContext(Bot('123456:offline_fixture', session=AsyncMock()))
        self.send = self.enterContext(patch.object(Bot, '__call__', new_callable=AsyncMock))
        self.dispatcher = Dispatcher()
        self.addAsyncCleanup(self.dispatcher.storage.close)

    def install(self, **options):
        self.dispatcher.include_router(make_router(self.db, Sources(), options.get('google'), OWNER,
                                                  options.get('open', False), self.refresh, options.get('sync'),
                                                  options.get('url', '')))

    async def post(self, text, uid=OWNER, *, callback=False, chat_id=None):
        self.send.reset_mock()
        update = callback_update(uid, text, chat_user_id=chat_id) if callback else message_update(uid, text)
        await self.dispatcher.feed_update(self.bot, update)
        return self.send.await_args.args[0] if self.send.await_count else None

    async def test_setup_wizard_recovers_from_invalid_input_and_isolates_personal_blocks(self):
        reader = AsyncMock(side_effect=[httpx.ConnectError('private url'), [], ['Tab ' + str(i) for i in range(15)] +
                                        ["O'Neil"], [[]], [['ID', 'Задача', 'Срок']]])
        self.install(sync=SimpleNamespace(sheet_data=reader), open=True)
        self.assertIn('/group', (await self.post('/add_sheet')).text)
        self.assertIn('/group', (await self.post('/group 268')).text)
        self.assertIsNone(self.db.user(OWNER))
        await self.post('/group 262-1')
        menu = await self.post('/setup')
        choice = menu.reply_markup.inline_keyboard[1][0].callback_data
        await self.post(choice, OTHER, callback=True, chat_id=OWNER)
        self.assertEqual(self.db.user(OWNER)['sheet_mode'], 'auto')
        await self.post(choice, callback=True)
        self.assertEqual(self.db.user(OWNER)['sheet_mode'], 'manual')
        await self.post('/add_sheet')
        self.assertIn('HTTPS', (await self.post('not a link')).text)
        reader.assert_not_awaited()
        self.assertNotIn('private url', (await self.post(BOOK)).text)
        self.assertIn('вкладок', (await self.post(BOOK)).text)
        last = await self.post(BOOK)
        self.assertEqual(self.send.await_count, 2)
        self.assertIn("16. O'Neil", last.text)
        self.assertTrue(last.protect_content)
        self.assertIsNone(await self.post('16', OTHER))
        for number in ('0', '17', '١', '9999999'):
            self.assertIn('номер', (await self.post(number)).text)
        await self.post('16')
        await self.post('C3:E3')
        self.assertIn('заголовков', (await self.post('C3:E99 4')).text)
        await self.post('C3:E99 4')
        self.assertEqual(reader.await_args.args[0].range, "'O''Neil'!C4:E4")
        await self.post('invalid english')
        self.assertTrue((await self.post('assignments cpp')).protect_content)
        for columns in ('ID | Задача', 'ID | Ошибка | Срок'):
            await self.post(columns)
            self.assertEqual(self.db.manual_sheets(OWNER), [])
        await self.post('ID | Задача | Срок | -')
        sheet, = manual_profiles(self.db, OWNER)
        self.assertEqual(sheet.range, "'O''Neil'!C3:E99")
        self.assertEqual(sheet.header_row, 2)
        self.assertEqual(sheet.columns, {'key': 'ID', 'title': 'Задача', 'deadline': 'Срок'})
        self.assertTrue((await self.post('/sheets')).protect_content)
        self.assertIn(sheet.id, (await self.post('/status')).text)
        await self.post('/remove_sheet ' + sheet.id, OTHER)
        self.assertEqual(len(self.db.manual_sheets(OWNER)), 1)
        await self.post('/remove_sheet ' + sheet.id)
        self.assertEqual(self.db.manual_sheets(OWNER), [])
        self.assertIn('/add_sheet', (await self.post('/sheets')).text)

    async def test_manual_grade_setup_without_email_requires_binding_and_cancel_forgets_draft(self):
        reader = AsyncMock(side_effect=[['Grades'], [['Имя', 'Балл']]])
        self.install(sync=SimpleNamespace(sheet_data=reader), open=True)
        await self.post('/group 261')
        await self.post('/setup manual')
        await self.post('/add_sheet')
        await self.post('/cancel')
        self.assertIsNone(await self.post(BOOK))
        reader.assert_not_awaited()
        for text in ('/add_sheet', BOOK, '1', 'A1:B40', 'grades cpp'):
            await self.post(text)
        result = await self.post('Имя | - | -\nРабота | Балл | - | -')
        self.assertIn('привязка', result.text)
        block, = self.db.manual_sheets(OWNER)
        self.assertEqual(json.loads(block['profile'])['metrics'][0]['column'], 'Балл')
        self.assertIsNone(await self.post('Имя | - | -\nДругая | Балл | - | -'))
        await self.post('/setup auto')
        self.assertEqual(self.db.user(OWNER)['sheet_mode'], 'auto')

    async def test_google_consent_confirmation_and_private_app_button(self):
        google = Mock()
        google.settings.local_redirect = True
        google.begin.return_value = 'https://example.test/consent'
        google.confirm.side_effect = [False, True]
        self.install(google=google, url='https://example.test/app', open=True)
        await self.post('/google unknown')
        google.begin.assert_not_called()
        reply = await self.post('/google SHEETS')
        google.begin.assert_called_once_with(OWNER, 'sheets')
        self.assertTrue(reply.protect_content)
        self.assertEqual(reply.reply_markup.inline_keyboard[0][0].url, google.begin.return_value)
        await self.post('/google_confirm invalid')
        self.refresh.assert_not_called()
        await self.post('/google_confirm ok')
        self.refresh.assert_called_once()
        await self.post('/disconnect')
        google.disconnect.assert_called_once_with(OWNER)
        self.assertIsNone(await self.post('/app', OTHER))
        app = await self.post('/app')
        self.assertEqual(app.reply_markup.inline_keyboard[0][0].web_app.url, 'https://example.test/app')
        self.assertTrue(app.protect_content)

    async def test_account_preferences_and_fallbacks_without_integrations(self):
        self.install()
        self.assertIn(str(OTHER), (await self.post('/id', OTHER)).text)
        self.assertIn('MINIAPP_URL', (await self.post('/app')).text)
        self.assertIn('OAuth', (await self.post('/google')).text)
        self.assertIn('/google', (await self.post('/google_confirm invalid')).text)
        self.assertTrue((await self.post('/grades')).protect_content)
        await self.post('/group 262')
        self.assertIn('подгруппу', (await self.post('/status')).text)
        self.assertIn('/name', (await self.post('/name Имя123')).text)
        self.assertTrue((await self.post('/name Студент   Первый')).protect_content)
        self.assertEqual(self.db.user(OWNER)['fio'], 'Студент Первый')
        self.assertIn('ведомостей', (await self.post('/grades')).text)
        self.assertTrue((await self.post('/ranking')).protect_content)
        await self.post('/setup manual')
        self.assertIn('сервере', (await self.post('/add_sheet')).text)
        for value, expected in [('off', False), ('bad', False), ('ON', True)]:
            await self.post('/notifications ' + value)
            self.assertEqual(bool(self.db.user(OWNER)['notified']), expected)
        self.db.set_credential(OWNER, b'fixture')
        await self.post('/disconnect')
        self.assertIsNone(self.db.user(OWNER)['credential'])
        self.assertIn('https://', (await self.post('/courses')).text)

    async def test_invite_is_single_use_and_homework_protected(self):
        self.install(open=True)
        token = self.db.issue_invite(OWNER, '262-1', [('s', 'signature', 'row')])
        link = '/start link_' + token
        self.assertIn('недействительна', (await self.post(link, OTHER)).text)
        self.assertIn('подтверждён', (await self.post(link)).text)
        self.assertEqual(self.db.user(OWNER)['verified_audience'], '262-1')
        self.assertIn('недействительна', (await self.post(link)).text)
        self.refresh.assert_called_once()
        tasks = [Assignment('cpp', str(i), group, group, None, 'https://example.test/')
                 for i, group in enumerate(('262-1', '262-2'))]
        self.db.save_assignments('wiki:cpp', tasks)
        reply = await self.post('/hw')
        self.assertIn('262-1', reply.text)
        self.assertNotIn('262-2', reply.text)
        self.assertTrue(reply.protect_content)

    async def test_question_context_reset_by_timeout_group_or_explicit_action(self):
        self.install()
        previous = []

        async def answer(payload, context):
            previous.append(context.get('last'))
            context['last'] = payload['question']
            return {'answer': 'Локально'}

        clock = Mock()
        clock.monotonic.return_value = 100
        with patch('autoparser.bot.time', clock), patch('autoparser.bot.StudyAssistant.answer', side_effect=answer):
            for question in ('/ask', '/ask ' + 'x' * 2001):
                self.assertIn('2000', (await self.post(question)).text)
            self.assertTrue((await self.post('/ask Один')).protect_content)
            await self.post('/ask Два')
            await self.post('/ask НОВЫЙ РАЗГОВОР')
            await self.post('/ask Три')
            await self.post('/group 262')
            await self.post('/ask Четыре')
            clock.monotonic.return_value += 7201
            await self.post('/ask Пять')
        self.assertEqual(previous, [None, 'Один', None, None, None])

    async def test_invalid_grade_navigation_is_acknowledged_without_edit(self):
        self.install()
        await self.post('/group 262-1')
        for action in ('gr:page', 'gr:262-1:auto:course:cpp:100000000', 'gr:262-1:auto:course:cpp:١',
                       'gr:262-1:auto:course:cpp:-1', 'gr:262-1:auto:section:gone:0'):
            reply = await self.post(action, callback=True)
            self.assertNotIsInstance(reply, EditMessageText)
            self.assertNotIsInstance(reply, SendMessage)
            self.assertEqual(self.send.await_count, 1)
            if action != 'gr:page':
                self.assertTrue(reply.show_alert)

    async def test_paginated_private_replies_retain_heading_and_protection(self):
        msg = AsyncMock()
        lines = [str(i) + 'x' * 1900 for i in range(4)]
        await answer_list(msg, 'Раздел', lines, private=True)
        self.assertEqual(msg.answer.await_count, 2)
        for index, call in enumerate(msg.answer.await_args_list):
            self.assertTrue(call.kwargs['protect_content'])
            self.assertEqual(call.args[0], 'Раздел\n\n' + '\n\n'.join(lines[index * 2:index * 2 + 2]))
