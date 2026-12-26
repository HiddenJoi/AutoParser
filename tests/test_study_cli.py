import io
import json
import os
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from autoparser.__main__ import run_service
from autoparser.catalog import GROUPS
from autoparser.config import Sources
from autoparser.model import Assignment
from autoparser.store import Database
from autoparser.study_data import SMART
from autoparser.sync import WIKI_COURSES


class LocalCLITests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(11, '262-1')
        self.sources = Sources()

    async def test_local_ask_never_initialises_network_or_credentials(self):
        self.db.save_assignments('wiki:linear', [
            Assignment('linear', 'A', '262', 'HW 1', '2026-10-10', 'https://wiki.cs.hse.ru/Example')])
        args = SimpleNamespace(action='ask', local=True, json=True, question='Когда сдавать HW 1 по линалу?')
        out = io.StringIO()
        with patch.dict(os.environ, {'STUDENT_AI_API_KEY': 'fixture'}), redirect_stdout(out), \
                patch('autoparser.__main__.httpx.AsyncClient', side_effect=AssertionError('unexpected HTTP')), \
                patch('autoparser.__main__.GoogleSettings.from_env', side_effect=AssertionError('unexpected OAuth')):
            self.assertEqual(await run_service(args, self.db, self.sources, 11), 0)
        reply = json.loads(out.getvalue())
        self.assertIn('10.10.2026', reply['answer'])
        self.assertEqual(reply['model_calls'], 0)
        self.assertEqual(reply['cost_usd'], 0)
        self.assertNotIn('fixture', out.getvalue())

    async def test_study_sync_without_google_and_smartlms_reads_all_public_groups(self):
        args = SimpleNamespace(action='study-sync', my_group=None, groups=[], no_files=True)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(503)))

        async def wiki(sync, course):
            sync.database.save_assignments('wiki:' + course, [])

        out = io.StringIO()
        with patch.dict(os.environ, {'HSE_ENABLED': '0'}), redirect_stdout(out), \
                patch('autoparser.__main__.httpx.AsyncClient', return_value=client), \
                patch('autoparser.__main__.GoogleSettings.from_env', side_effect=AssertionError('unexpected OAuth')), \
                patch('autoparser.sync.Sync.sync_wiki', new=wiki), \
                patch('autoparser.study_sync.StudySync.refresh_schedule', new_callable=AsyncMock) as schedules, \
                patch('autoparser.study_sync.StudySync.refresh_public', new_callable=AsyncMock) as public:
            self.assertEqual(await run_service(args, self.db, self.sources, 11), 0)
        schedules.assert_awaited_once_with(GROUPS)
        public.assert_awaited_once_with(False)
        report = json.loads(out.getvalue())
        self.assertEqual(report['assignments'], dict.fromkeys(WIKI_COURSES, 'ok'))
        self.assertIsNone(self.db.study.snapshot(SMART, 11))
