"""Synchronization, source isolation and real SQLite outbox semantics."""
import asyncio
import os
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import SendMessage

from autoparser.config import Sheet, Sources
from autoparser.model import Assignment, MOSCOW, SourceError
from autoparser.smartlms import Credentials, LoginError
from autoparser.store import Database
from autoparser.student_notices import delivery, delivery_status, digest_body, enqueue, quiet, reminders, set_preferences
from autoparser.study_data import SMART
from autoparser.study_sync import StudySync, enabled
from autoparser.sync import SheetsConsent, Sync, deliver, error_label, revoked

NOW = datetime(2026, 12, 21, 10, tzinfo=MOSCOW)
UID = 71


def failure(status):
    request = httpx.Request('GET', 'https://example.test/fixture')
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError('private detail', request=request, response=response)


class SyncFlows(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(UID, '262-1')
        self.enterContext(patch('autoparser.store.now_moscow', return_value=NOW))
        self.enterContext(patch('autoparser.academic.now_moscow', return_value=NOW))

    async def test_sheet_cache_shares_public_rows_but_reloads_private_rows_for_each_identity(self):
        for uid in (UID, UID + 1):
            self.db.set_credential(uid, b'fixture', 'fixture-' + str(uid))
        google = SimpleNamespace(access_token=AsyncMock(side_effect=['first', 'second']))
        sync = Sync(self.db, Sources(), None, google, UID, sheets_key='fixture')
        cache = {}
        reader = AsyncMock(side_effect=[[['public']], failure(403), [['private-1']], [['private-2']]])
        for uid in (UID, UID + 1):
            sheet = Sheet(str(uid), 'book', 'Public!A1:C3')
            rows, owner = await sync.sheet_data(sheet, self.db.user(uid), reader, cache, with_access=True)
            self.assertEqual((rows, owner), ([['public']], None))
        self.assertEqual(reader.await_count, 1)
        for index, uid in enumerate((UID, UID + 1), 1):
            sheet = Sheet(str(uid), 'book', 'Private!A1:C3')
            rows, owner = await sync.sheet_data(sheet, self.db.user(uid), reader, cache, with_access=True)
            self.assertEqual((rows, owner), ([[f'private-{index}']], uid))
        self.assertNotIn('private-', repr(cache))
        self.assertEqual([call.args[-1] for call in reader.await_args_list[-2:]], ['first', 'second'])
        self.assertEqual([call.args[0] for call in google.access_token.await_args_list], [UID, UID + 1])
        self.assertEqual(reader.await_count, 4)

    async def test_consent_required_and_transient_errors_do_not_trigger_fallback(self):
        sheet = Sheet('source', 'book', 'A:B')
        reader = AsyncMock(side_effect=[failure(503), failure(404)])
        sync = Sync(self.db, Sources(), None, None, UID)
        with self.assertRaises(SheetsConsent):
            await sync.sheet_data(sheet, self.db.user(UID), reader)
        reader.assert_not_awaited()
        self.db.set_credential(UID, b'fixture', 'user', scopes='openid email')
        sync.sheets_key, sync.google = 'fixture', AsyncMock()
        with self.assertRaises(httpx.HTTPStatusError) as error:
            await sync.sheet_data(sheet, self.db.user(UID), reader)
        self.assertFalse(revoked(error.exception))
        self.assertEqual(error_label(error.exception), 'HTTP 503')
        with self.assertRaises(SheetsConsent) as error:
            await sync.sheet_data(sheet, self.db.user(UID), reader)
        self.assertTrue(revoked(error.exception))
        sync.google.access_token.assert_not_awaited()

    async def test_wiki_mirror_recovery_and_failed_refresh_keep_previous_snapshot(self):
        task = Assignment('cpp', 'a', '262', 'Семинар', None, 'https://example.test/hw')
        client = AsyncMock()
        client.get.side_effect = [httpx.ConnectError('private detail'),
                                  httpx.Response(200, text='page', request=httpx.Request('GET', 'https://example.test/')),
                                  httpx.ConnectError('secret'), httpx.ConnectError('secret')]
        sync = Sync(self.db, Sources(wiki_bases=('https://a.test', 'https://b.test')), client, None, UID)
        with patch('autoparser.sync.parse_wiki', return_value=([task], 1)) as parse:
            await sync.sync_wiki('cpp')
            self.assertIn('b.test', parse.call_args.args[2])
        self.assertIsNone(self.db.source_status('wiki:cpp')['error'])
        with self.assertLogs('autoparser.sync', 'WARNING') as log:
            await sync.sync_wiki('cpp')
        self.assertNotIn('secret', str(log.output))
        self.assertTrue(self.db.source_status('wiki:cpp')['error'])
        self.assertEqual([row.title for row in self.db.homework('262-1')], ['Семинар'])

    async def test_smartlms_reuses_session_then_recovers_from_network_error_and_locks_after_rejection(self):
        active = []
        first = {'events': [], 'courses': [], 'account_ref': 'A'}
        second = {'events': [], 'courses': [], 'account_ref': 'B'}
        lms = SimpleNamespace(snapshot=AsyncMock(side_effect=[first, httpx.ConnectError('private login'),
                                                               second, LoginError('Авторизация отклонена')]))

        @asynccontextmanager
        async def open_reader(credentials):
            active.append(credentials.account)
            try:
                yield lms
            finally:
                active.pop()

        sync = StudySync(self.db, Sources(), UID, None, credentials=Credentials('fixture', 'fixture'),
                         lms_factory=open_reader)
        self.addAsyncCleanup(sync.close)
        await sync.refresh_lms()
        self.assertEqual(len(active), 1)
        with self.assertLogs('autoparser.study_sync', 'WARNING') as log:
            await sync.refresh_lms()
        self.assertNotIn('private login', str(log.output))
        self.assertEqual(active, [])
        self.assertEqual(self.db.study.snapshot(SMART, UID)['body'], first)
        self.assertEqual(lms.snapshot.await_args.args[1], first)
        await sync.refresh_lms()
        self.assertEqual(self.db.study.snapshot(SMART, UID)['body'], second)
        with self.assertLogs('autoparser.study_sync', 'WARNING'):
            await sync.refresh_lms()
        await sync.refresh_lms()
        self.assertEqual(lms.snapshot.await_count, 4)
        self.assertEqual(active, [])
        self.assertIsNone(self.db.study.snapshot(SMART, UID)['body'])

    async def test_one_shot_sync_closes_failed_reader_and_refreshes_selected_public_groups(self):
        @asynccontextmanager
        async def open_reader(credentials):
            yield SimpleNamespace(snapshot=AsyncMock(side_effect=SourceError('Неверный формат')))

        sync = StudySync(self.db, Sources(), UID, None, credentials=Credentials('fixture', 'fixture'),
                         lms_factory=open_reader)
        with patch('autoparser.study_sync.refresh_timetable', new_callable=AsyncMock) as timetable, \
                patch.object(sync, 'refresh_public', new_callable=AsyncMock) as public, \
                self.assertLogs('autoparser.study_sync', 'WARNING'):
            await sync.once(['262'], files=False)
        self.assertIsNone(sync.lms)
        self.assertEqual(self.db.study.snapshot(SMART, UID)['error'], 'Неверный формат')
        self.assertEqual(timetable.await_args.args[2], ['262'])
        public.assert_awaited_once_with(False)

    async def test_public_refresh_indexes_only_after_download_and_uses_separate_client(self):
        public = Mock()
        sync = StudySync(self.db, Sources(), UID, public)
        history = []

        async def folders(library, client):
            self.assertIsNot(client, public)
            history.append('folders')

        async def files(library, client):
            self.assertIsNot(client, public)
            history.append('files')
            return {'indexed': 2}

        async def index(library, owner):
            self.assertEqual(owner, UID)
            history.append('index')

        with patch('autoparser.study_sync.refresh_references', new_callable=AsyncMock) as wiki, \
                patch('autoparser.study_sync.refresh_programme', new_callable=AsyncMock) as programme, \
                patch('autoparser.study_sync.httpx.AsyncClient', return_value=AsyncMock()) as client, \
                patch('autoparser.study_sync.refresh_folders', folders), patch('autoparser.study_sync.refresh_files', files), \
                patch('autoparser.study_sync.index_missing', index):
            await sync.refresh_public(files=False)
            client.assert_not_called()
            self.assertEqual(history, [])
            self.assertEqual(await sync.refresh_public(), {'indexed': 2})
            self.assertEqual(history, ['folders', 'files', 'index'])
            self.assertEqual(wiki.await_count, 2)
            self.assertEqual(programme.await_count, 2)
            client.return_value.__aexit__.assert_awaited_once()

    async def test_periodic_refresh_isolates_failures_avoids_logging_private_data_and_closes(self):
        sync = StudySync(self.db, Sources(), UID, None)
        finished = asyncio.Event()
        observed = []

        async def refresh_schedule():
            observed.append('schedule')
            raise ValueError('private document URL')

        async def refresh_lms():
            observed.append('lms')

        async def refresh_public(files):
            observed.append(('files', files))
            finished.set()

        with patch.dict(os.environ, HSE_INDEX_FILES='0'), patch.object(sync, 'refresh_schedule', refresh_schedule), \
                patch.object(sync, 'refresh_lms', refresh_lms), patch.object(sync, 'refresh_public', refresh_public), \
                patch.object(sync, 'close', wraps=sync.close) as close, self.assertLogs('autoparser.study_sync') as log:
            job = asyncio.create_task(sync.run())
            try:
                await asyncio.wait_for(finished.wait(), 2)
            finally:
                job.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await job
            close.assert_awaited_once()
        self.assertCountEqual(observed, ['schedule', 'lms', ('files', False)])
        self.assertIn('ValueError', str(log.output))
        self.assertNotIn('private document URL', str(log.output))
        with patch.dict(os.environ, HSE_INDEX_FILES='yes'), self.assertRaises(SourceError):
            enabled('HSE_INDEX_FILES')


class NoticeFlows(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.enterContext(patch('autoparser.student_notices.now_moscow', return_value=NOW))
        self.enterContext(patch('autoparser.academic.now_moscow', return_value=NOW))
        self.enterContext(patch('autoparser.store.now_moscow', return_value=NOW))
        self.settings = dict(digest_hour=10, quiet_start=22, quiet_end=8, reminders=True)
        for uid in (UID, UID + 1):
            self.db.set_group(uid, '262')
            set_preferences(self.db, uid, self.settings)
        self.db.save_assignments('wiki:cpp', [Assignment('cpp', 'task', '262', 'Практика', '2026-12-21',
                                                         'https://example.test/homework')])
        self.bot = AsyncMock()

    def test_quiet_boundaries_and_exact_reminder_horizon(self):
        for start, end, hours in [(22, 8, (22, 23, *range(8))), (8, 10, (8, 9)), (0, 0, ())]:
            settings = dict(quiet_start=start, quiet_end=end)
            self.assertEqual([hour for hour in range(24) if quiet(NOW.replace(hour=hour), settings)], sorted(hours))
        due = [None, NOW.isoformat(), (NOW + timedelta(hours=24)).isoformat(),
               (NOW + timedelta(hours=24, seconds=1)).isoformat(), '2026-12-21', '2026-12-22']
        entries = [dict(id=str(n), deadline=deadline, completed_at=None, title='Задание',
                        deadline_label='Дата', subject='C++') for n, deadline in enumerate(due)]
        entries.append(dict(entries[2], id='done', completed_at='now'))
        self.assertEqual([item['id'] for _, item, _ in reminders(entries, NOW)], ['2', '4'])

    def test_muted_notifications_and_quiet_window_prevent_queueing(self):
        self.db.set_notifications(UID, False)
        enqueue(self.db, UID)
        enqueue(self.db, UID + 1, NOW.replace(hour=7))
        self.assertEqual(self.db.pending(), [])
        enqueue(self.db, UID + 1)
        self.assertEqual(delivery_status(self.db, self.db.pending()[0], NOW), 'send')

    def test_digest_prioritizes_urgent_items_and_rechecks_after_completion(self):
        items = [dict(title='Позже ' + str(i), bucket='upcoming', deadline_label='Позже') for i in range(7)]
        items.extend([dict(title='Сдано', bucket='done'), dict(title='Срочно', bucket='overdue', deadline_label='Вчера')])
        body = digest_body(items)
        self.assertEqual(body.count('•'), 5)
        self.assertIn('Срочно', body.splitlines()[1])
        self.assertNotIn('Сдано', body)
        enqueue(self.db, UID)
        digest, = [e for e in self.db.pending() if e['topic'].startswith('study:digest:')]
        for hour, action in [(9, 'wait'), (10, 'send'), (13, 'send'), (14, 'drop')]:
            self.assertEqual(delivery(self.db, digest, NOW.replace(hour=hour))[0], action)
        self.db.academic.set_done(UID, self.db.academic.items(UID)[0]['id'], True)
        self.assertEqual(delivery(self.db, digest, NOW)[0], 'drop')

    async def test_quiet_hours_hold_then_send_once_and_remove_non_owner_entries(self):
        enqueue(self.db, UID)
        enqueue(self.db, UID + 1)
        set_preferences(self.db, UID, dict(self.settings, quiet_start=9, quiet_end=11))
        await deliver(self.db, self.bot, UID, False)
        self.bot.send_message.assert_not_awaited()
        self.assertEqual([e['user_id'] for e in self.db.pending()], [UID, UID])
        set_preferences(self.db, UID, self.settings)
        await deliver(self.db, self.bot, UID, False)
        enqueue(self.db, UID)
        self.assertEqual(self.db.pending(), [])
        self.assertEqual(self.bot.send_message.await_count, 2)
        for call in self.bot.send_message.await_args_list:
            self.assertTrue(call.kwargs['protect_content'])
            self.assertEqual(call.args[0], UID)
            self.assertIn('Практика', call.args[1])

    async def test_retry_after_keeps_queue_and_transient_then_permanent_errors_are_distinguished(self):
        enqueue(self.db, UID)
        method = SendMessage(chat_id=UID, text='fixture')
        self.bot.send_message.side_effect = [TelegramRetryAfter(method=method, message='wait', retry_after=3),
                                             TelegramNetworkError(method=method, message='network'),
                                             TelegramForbiddenError(method=method, message='blocked'),
                                             TelegramBadRequest(method=method, message='invalid')]
        with patch('autoparser.sync.asyncio.sleep', new_callable=AsyncMock) as sleep:
            await deliver(self.db, self.bot, UID, False)
            sleep.assert_awaited_once_with(3)
        self.assertEqual(len(self.db.pending()), 2)
        with self.assertLogs('autoparser.sync', 'WARNING'):
            await deliver(self.db, self.bot, UID, False)
        self.assertEqual(len(self.db.pending()), 2)
        await deliver(self.db, self.bot, UID, False)
        self.assertEqual(self.db.pending(), [])

    async def test_disabling_preferences_or_finishing_before_delivery_drops_stale_messages(self):
        enqueue(self.db, UID)
        set_preferences(self.db, UID, dict(self.settings, reminders=False, digest_hour=-1))
        await deliver(self.db, self.bot, UID, False)
        self.assertEqual(self.db.pending(), [])
        set_preferences(self.db, UID, self.settings)
        enqueue(self.db, UID)
        self.db.academic.set_done(UID, self.db.academic.items(UID)[0]['id'], True)
        await deliver(self.db, self.bot, UID, False)
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(self.db.pending(), [])
