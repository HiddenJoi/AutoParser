"""CLI parsing, service lifetimes and offline administration with no real services."""
import argparse
import asyncio
import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SetChatMenuButton

from autoparser import __main__ as cli
from autoparser.config import GradeSheet, Sources
from autoparser.model import SourceError
from autoparser.profiles import grade_signature
from autoparser.sheets import identity_key
from autoparser.store import Database
from autoparser.sync import Sync

UID = 44


class CommandLine(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'TELEGRAM_OWNER_ID': str(UID)}, clear=True))
        self.enterContext(patch.object(cli, 'load_dotenv'))
        self.enterContext(patch.object(cli, 'configured_path', return_value='fixture'))
        self.enterContext(patch.object(cli, 'database_path', return_value=':memory:'))
        self.load = self.enterContext(patch.object(cli, 'load_sources', return_value=Sources()))
        self.enterContext(patch.object(cli.logging, 'basicConfig'))
        for name in ('httpx', 'httpcore'):
            logger = cli.logging.getLogger(name)
            self.addCleanup(logger.setLevel, logger.level)
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))

    def invoke(self, *args):
        with patch('sys.argv', ['autoparser', *args]):
            return cli.main()

    def test_numeric_config_rejects_non_positive_and_non_ascii(self):
        self.assertEqual(cli.read_positive('PORT', 8081), 8081)
        for value in ('0', '-1', '+42', '1.2', '１２', 'abc'):
            with self.subTest(value=value), patch.dict(os.environ, PORT=value), self.assertRaises(SourceError):
                cli.read_positive('PORT')
        with patch.dict(os.environ, PORT=' 8000 '):
            self.assertEqual(cli.read_positive('PORT'), 8000)

    def test_invalid_cohort_and_key_generation_do_not_open_sources(self):
        for command in ('check', 'study-sync'):
            with self.assertRaises(SystemExit) as exc:
                self.invoke(command, '268')
            self.assertEqual(exc.exception.code, 2)
        with patch.object(cli.Fernet, 'generate_key', return_value=b'demo-key'):
            self.assertEqual(self.invoke('key'), 0)
        self.assertEqual(self.out.getvalue().strip(), 'demo-key')
        self.load.assert_not_called()

    def test_local_ask_json_and_plain_output_need_no_credentials(self):
        with patch.object(cli.httpx, 'AsyncClient', side_effect=AssertionError('unexpected network')):
            self.assertEqual(self.invoke('ask', 'Какая следующая пара?', '--local', '--json'), 0)
            response = json.loads(self.out.getvalue())
            self.assertTrue(response['answer'])
            self.assertEqual(response['model_calls'], 0)
            self.out.seek(0)
            self.out.truncate()
            self.assertEqual(self.invoke('ask', 'Какая следующая пара?', '--local'), 0)
            self.assertIn('Модель: локальные данные', self.out.getvalue())

    def test_bad_owner_and_unavailable_sources_exit_cleanly(self):
        with patch.dict(os.environ, TELEGRAM_OWNER_ID='-1'), self.assertLogs(cli.LOG, 'ERROR'):
            self.assertEqual(self.invoke('serve'), 1)
        self.load.assert_not_called()
        self.load.side_effect = SourceError('fixture unavailable')
        with self.assertLogs(cli.LOG, 'ERROR') as log:
            self.assertEqual(self.invoke('check'), 1)
        self.assertIn('fixture unavailable', str(log.output))

    def test_model_install_and_index_are_explicit_and_database_closed_on_failure(self):
        with patch('autoparser.semantic.install') as install, \
                patch('autoparser.semantic.index_missing', new_callable=AsyncMock) as index:
            index.return_value = 15
            self.assertEqual(self.invoke('study-model'), 0)
            install.assert_called_once_with()
            self.assertEqual(index.await_args.args[1], UID)
            self.assertTrue(index.await_args.kwargs['required'])
            self.assertIn('15', self.out.getvalue())
            db = Database(':memory:')
            self.addCleanup(db.close)
            index.side_effect = OSError('fixture')
            with patch.object(cli, 'Database', return_value=db), patch.object(db, 'close', wraps=db.close) as close, \
                    self.assertLogs(cli.LOG, 'ERROR'):
                self.assertEqual(self.invoke('study-model'), 1)
                close.assert_called_once()

    def test_invite_matches_profile_and_specific_section_without_leaking_keys(self):
        first, second = [GradeSheet(key, 'book', 'Grades!A:B', course='cpp', audience='262', profile='shared')
                         for key in ('one', 'two')]
        self.load.return_value = Sources(grade_sheets=(first, second))
        records = {'shared': 'row-default', 'two': 'row-override'}
        db = Database(':memory:')
        self.addCleanup(db.close)
        # Keep the in-memory database open to redeem the generated link after main returns.
        with patch.object(cli, 'Database', return_value=db), patch.object(db, 'close'), \
                patch.object(cli.Path, 'read_text', return_value=json.dumps(records)):
            self.assertEqual(self.invoke('invite', str(UID), '262-2', 'demo_bot', '--matches', 'fixture.json'), 0)
        url = self.out.getvalue().strip()
        self.assertNotIn('row-', url)
        self.assertTrue(url.startswith('https://t.me/demo_bot?start=link_'))
        token = url.split('link_')[1]
        self.assertFalse(db.redeem_invite(token, UID + 1))
        self.assertTrue(db.redeem_invite(token, UID))
        self.assertFalse(db.redeem_invite(token, UID))
        for sheet, row in ((first, 'row-default'), (second, 'row-override')):
            self.assertEqual(db.grade_match(sheet.id, grade_signature(sheet), UID), identity_key(row))

    def test_invalid_invite_is_rejected_before_any_write(self):
        db = Database(':memory:')
        self.addCleanup(db.close)
        sources = Sources(grade_sheets=(GradeSheet('section', 'book', 'A:B', course='cpp', audience='262'),))
        for uid, bot, group, records in [
            (0, 'demo_bot', '262', {}), (UID, '@wrong', '262', {}), (UID, 'demo_bot', '262', []),
            (UID, 'demo_bot', '262', {'section': ' '}), (UID, 'demo_bot', '262', {'section': 123}),
            (UID, 'demo_bot', '261', {'section': 'row'}), (UID, 'demo_bot', '262', {'unknown': 'row'}),
        ]:
            args = argparse.Namespace(telegram_id=uid, bot_username=bot, group=group, matches=Mock())
            args.matches.read_text.return_value = json.dumps(records)
            with self.subTest(records=records), self.assertRaises(SourceError):
                cli.issue_invite(args, db, sources)
        self.assertIsNone(db.user(UID))
        self.assertEqual(self.out.getvalue(), '')


class ServiceFlows(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'HSE_ENABLED': '0'}, clear=True))
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.sources = Sources(wiki_bases=())
        self.sync = Sync(self.db, self.sources, None, None, UID)

    async def test_study_sync_reports_source_errors_sets_group_and_honors_no_files(self):
        args = argparse.Namespace(action='study-sync', groups=['262'], my_group='262-1', no_files=True)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(503)))
        out = io.StringIO()
        with patch.object(cli.httpx, 'AsyncClient', return_value=client), redirect_stdout(out), \
                patch.object(cli.StudySync, 'once', new_callable=AsyncMock) as refresh, \
                self.assertLogs('autoparser.sync', 'WARNING'):
            self.assertEqual(await cli.run_service(args, self.db, self.sources, UID), 1)
        refresh.assert_awaited_once_with(['262'], files=False)
        self.assertEqual(self.db.user(UID)['audience'], '262-1')
        self.assertTrue(all(msg != 'ok' for msg in json.loads(out.getvalue())['assignments'].values()))
        self.assertTrue(client.is_closed)

    async def test_service_no_owner_or_no_bot_token_fails_before_network(self):
        with self.assertRaisesRegex(SourceError, 'OWNER'):
            await cli.study_command(argparse.Namespace(action='ask'), self.db, self.sources, None)
        with self.assertRaisesRegex(SourceError, 'TOKEN'):
            await cli.serve(self.db, self.sync, self.sources, None, UID)
        with patch.dict(os.environ, TELEGRAM_BOT_TOKEN='fixture', MINIAPP_URL='https://example.test/'), \
                self.assertRaisesRegex(SourceError, 'OWNER'):
            await cli.serve(self.db, self.sync, self.sources, None, None)

    async def test_local_api_binds_only_loopback_and_releases_runner_on_start_error(self):
        args = argparse.Namespace(action='study-api', local=True)
        runner = AsyncMock()
        site = AsyncMock()
        site.start.side_effect = OSError('port unavailable')
        with patch.dict(os.environ, STUDY_API_PORT='9123'), patch.object(cli, 'make_study_api'), \
                patch.object(cli.web, 'AppRunner', return_value=runner), \
                patch.object(cli.web, 'TCPSite', return_value=site) as listen, self.assertRaises(OSError):
            await cli.study_command(args, self.db, self.sources, UID)
        listen.assert_called_once_with(runner, '127.0.0.1', 9123)
        runner.cleanup.assert_awaited_once()

    async def test_bot_menu_failure_keeps_app_command_and_releases_resources_when_polling_fails(self):
        bot = AsyncMock()
        bot.__aenter__.return_value = bot
        bot.set_chat_menu_button.side_effect = TelegramForbiddenError(method=SetChatMenuButton(), message='blocked')
        dispatcher = Mock()
        dispatcher.start_polling = AsyncMock(side_effect=RuntimeError('polling stopped'))
        runner, site = AsyncMock(), AsyncMock()
        cancelled = []

        async def pending(*args):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)

        with patch.dict(os.environ, TELEGRAM_BOT_TOKEN='fixture', MINIAPP_URL='https://example.test/'), \
                patch('aiogram.Bot', return_value=bot), patch('aiogram.Dispatcher', return_value=dispatcher), \
                patch('autoparser.miniapp.make_miniapp'), patch.object(cli.web, 'AppRunner', return_value=runner), \
                patch.object(cli.web, 'TCPSite', return_value=site), patch.object(cli, 'refresh_loop', pending), \
                patch.object(cli, 'notification_loop', pending), patch.object(cli.StudySync, 'run', pending), \
                self.assertLogs(cli.LOG, 'WARNING'), self.assertRaisesRegex(RuntimeError, 'polling stopped'):
            await cli.serve(self.db, self.sync, self.sources, None, UID)
        commands = {entry.command for entry in bot.set_my_commands.await_args.args[0]}
        self.assertTrue({'app', 'grades', 'setup'}.issubset(commands))
        self.assertEqual(bot.set_chat_menu_button.await_args.kwargs['chat_id'], UID)
        self.assertEqual(len(cancelled), 3)
        runner.cleanup.assert_awaited_once()
        bot.__aexit__.assert_awaited_once()

    async def test_refresh_wakeup_debounces_and_notification_pass_enqueues_only_owner(self):
        wake = asyncio.Event()
        async def refresh():
            if sync.run.await_count > 1:
                raise asyncio.CancelledError
            wake.set()

        sync = SimpleNamespace(run=AsyncMock(side_effect=refresh))
        with patch.object(cli.asyncio, 'sleep', new_callable=AsyncMock) as sleep, \
                self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(cli.refresh_loop(sync, wake, 90), 2)
        sleep.assert_awaited_once_with(10)
        self.assertEqual(sync.run.await_count, 2)
        bot = Mock()
        with patch.object(cli, 'enqueue') as enqueue, patch.object(cli, 'deliver', new_callable=AsyncMock) as send, \
                patch.object(cli.asyncio, 'sleep', side_effect=asyncio.CancelledError), self.assertRaises(asyncio.CancelledError):
            await cli.notification_loop(self.db, bot, UID, False)
        enqueue.assert_called_once_with(self.db, UID)
        send.assert_awaited_once_with(self.db, bot, UID, False)
