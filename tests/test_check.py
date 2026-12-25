import argparse
from contextlib import redirect_stdout
import io
import unittest
from unittest.mock import patch

import httpx

from autoparser.__main__ import run_service
from autoparser.config import GradeSheet, Metric, Sources
from autoparser.store import Database
from autoparser.sync import Sync


class CheckTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.owner = 51
        self.db.set_group(self.owner, '262')
        self.sheet = GradeSheet('cpp-grades', 'grade-book', 'Scores!A:B', course='cpp', audience='262',
                                student_column='Name', student_full_name=True,
                                metrics=(Metric('exam', 'Exam', column='Score'),))
        self.sources = Sources(grade_sheets=(self.sheet,))
        self.requests = []

    async def check(self, **env):
        async def wiki(sync, course):
            sync.database.save_assignments('wiki:' + course, [])

        def sheets(request):
            self.requests.append(request.url.path)
            self.assertEqual(request.url.host, 'sheets.googleapis.com')
            return httpx.Response(200, json={'valueRanges': [{'values': [
                ['Name', 'Score'], ['Test Student', '9.12'],
            ]}]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(sheets))
        output = io.StringIO()
        with patch.dict('os.environ', env, clear=True), patch.object(Sync, 'sync_wiki', wiki), \
                patch('autoparser.__main__.httpx.AsyncClient', return_value=client), redirect_stdout(output):
            code = await run_service(argparse.Namespace(action='check', groups=[]), self.db, self.sources, self.owner)
        return code, output.getvalue()

    async def test_fresh_grade_profile_without_identity_is_reported(self):
        code, output = await self.check()
        self.assertEqual(code, 1)
        self.assertIn('cpp-grades', output)
        self.assertIn('/name', output)
        self.assertFalse(self.requests)

    async def test_verified_source_passes_and_failed_refresh_returns_error(self):
        self.db.set_sheet_preferences(self.owner, fio='Test Student')
        code, output = await self.check(GOOGLE_SHEETS_API_KEY='test-key')
        self.assertEqual(code, 0)
        self.assertIn('cpp-grades', output)
        self.assertNotIn('9.12', output)
        self.assertNotIn('Test Student', output)
        self.assertEqual(self.db.read_grades(self.sheet.id, self.owner)[0].value, '9.12')
        code, output = await self.check()
        self.assertEqual(code, 1)
        self.assertIn('GOOGLE_SHEETS_API_KEY', output)

    async def test_manual_mode_reports_only_enabled_blocks_and_assignment_sheets(self):
        self.db.set_sheet_preferences(self.owner, mode='manual')
        self.db.add_manual_sheet(self.owner, 'user-book', 'grades', {
            'id': 'user-book', 'spreadsheet': 'manual-book', 'course': 'cpp', 'student_column': 'Name',
            'sections': [{'id': 'open', 'range': 'Scores!A:B'}, {'id': 'closed', 'enabled': False}],
        })
        self.db.add_manual_sheet(self.owner, 'user-tasks', 'assignments', {
            'id': 'user-tasks', 'spreadsheet': 'task-book', 'range': 'Tasks!A:F', 'course': 'cpp',
        })
        code, output = await self.check()
        self.assertEqual(code, 1)
        self.assertIn('user-book--open', output)
        self.assertIn('user-tasks', output)
        self.assertNotIn('--closed', output)
        self.assertNotIn('cpp-grades', output)
        self.db.set_group(self.owner, '261')
        self.db.set_sheet_preferences(self.owner, mode='auto')
        code, output = await self.check()
        self.assertEqual(code, 0)
        self.assertIn('wiki:cpp', output)
        self.assertNotIn('user-book', output)
        self.assertNotIn('user-tasks', output)
        self.assertNotIn('cpp-grades', output)
