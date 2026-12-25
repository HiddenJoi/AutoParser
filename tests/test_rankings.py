import unittest
from dataclasses import replace
from pathlib import Path

import httpx
from aiohttp.test_utils import TestClient, TestServer

from autoparser.config import GradeSheet, Metric, MetricBand, Sources, load_sources
from autoparser.miniapp import make_miniapp
from autoparser.sheets import identity_key, parse_grades
from autoparser.store import Database
from autoparser.sync import Sync
from autoparser.views import grade_section_token
from test_miniapp import ORIGIN, OTHER, OWNER, TOKEN, signed_data


SHEET = GradeSheet('test-final', 'demo', 'Scores!A:E', course='cpp', student_column='Student',
                   group_column='Group', student_full_name=True, metrics=(
                       Metric('test', 'Контрольная', column='Test', max_column='Max'),
                       Metric('final', 'Final', column='Final', course_final=True),
                   ))
HEADER = ['Student', 'Group', 'Test', 'Max', 'Final']


class RankingTests(unittest.TestCase):
    def test_rank_excludes_incomparable_rows_and_shares_ties(self):
        rows = [
            HEADER, ['Owner Demo', '262-1', '7,5', '10', '6'], ['First Peer', '262-2', '8', '10', '8'],
            ['Tied Peer', '262-2', '7.5', '10.0', '8'], ['Other Group', '267', '9', '10', '2'],
            ['Other Scale', '261', '90', '100', ''], ['Pending Grade', '261', 'ожидает', '10', ''],
            ['Repeated Row', '261', '10', '10', '10'], ['Repeated Row', '261', '10', '10', '10'],
            ['', '', '10', '10', '10'], ['Unmapped Group', 'unknown', '10', '10', '10'],
            ['Zero Counts', '262', '0', '10', '0'],
        ]
        test, final = parse_grades(rows, SHEET, identity_key('Owner Demo'), '262-1')
        self.assertEqual(test.ranking, {'group': {'place': 2, 'count': 4, 'audience': '262'},
                                        'cohort': {'place': 3, 'count': 5, 'groups': 2}})
        self.assertEqual(final.ranking['group']['place'], 3)
        self.assertEqual(final.ranking['cohort']['count'], 5)

    def test_percent_and_numeric_maxima_in_final_rank(self):
        sheet = replace(SHEET, metrics=(Metric('f', 'Final', column='Final', max_column='Max', course_final=True),))
        rows = [HEADER, ['Owner Demo', '262', '', '100', '80%'], ['Equal Peer', '262', '', '10', '8'],
                ['Zero Peer', '261', '', '100%', '0%'], ['Bad Scale', '261', '', '10', '90%'],
                ['Zero Max', '262', '', '0', '0']]
        finals = []
        parse_grades(rows, sheet, identity_key('Owner Demo'), '262', finals=finals)
        final, = finals
        self.assertEqual(final.owner_score, 8)
        self.assertEqual(sorted(entry[1] for entry in final.peers.values() if entry), [0, 8])

    def test_implicit_scale_is_determined_for_each_student(self):
        rows = [HEADER, ['Owner Demo', '262', '', '', '80%'], ['Equal Peer', '262', '', '', '8'],
                ['Higher Peer', '261', '', '', '90%']]
        for owner in ('Owner Demo', 'Equal Peer'):
            with self.subTest(owner=owner):
                finals = []
                parse_grades(rows, SHEET, identity_key(owner), '262', finals=finals)
                final, = finals
                self.assertEqual(final.owner_score, 8)
                self.assertEqual(sorted(entry[1] for entry in final.peers.values() if entry), [8, 9])

    def test_subgroup_sheet_and_date_bands(self):
        sheet = replace(SHEET, audience='262-1', group_column=None, metrics=(),
                        bands=(MetricBand('tests', 'B', 1, r'\d+/\d+'),))
        rows = [['Student', '12/3'], ['Owner Demo', '90%'], ['Class Mate', '95 %'],
                ['Different Unit', '1'], ['', '100%']]
        grade, = parse_grades(rows, sheet, identity_key('Owner Demo'), '262-1')
        self.assertEqual(grade.ranking, {'group': {'place': 2, 'count': 2, 'audience': '262-1'}, 'cohort': None})
        self.assertIsNone(parse_grades(rows, replace(sheet, audience='*'), identity_key('Owner Demo'), '262-1')[0].ranking)

    def test_preset_course_finals_are_explicit(self):
        sources = load_sources(Path('autoparser/pad_sources.json'))
        finals = {sheet.course for sheet in sources.grade_sheets if any(metric.course_final for metric in sheet.metrics)}
        self.assertEqual(finals, {'linear', 'cpp', 'discrete', 'economics'})


class RankingApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_overall_rank_compares_the_same_finals_and_keeps_peers_private(self):
        database = Database(':memory:')
        self.addCleanup(database.close)
        database.set_group(OWNER, '262-1')
        database.set_sheet_preferences(OWNER, fio='Owner Demo')
        final = Metric('final', 'Итог', column='Final', course_final=True)
        subjects = (
            replace(SHEET, id='cpp', spreadsheet='cpp', metrics=(final,)),
            replace(SHEET, id='linear', spreadsheet='linear', course='linear',
                    metrics=(replace(final, maximum='100'),)),
            replace(SHEET, id='discrete', spreadsheet='discrete', course='discrete', audience='262',
                    metrics=(final,)),
        )
        rows = {
            'cpp': [['Owner Demo', '262-1', '6'], ['First Peer', '262-2', '7'], ['Tied Peer', '262-2', '7'],
                    ['Other Group', '261', '9'], ['Missing Final', '262', '10'],
                    ['Name Clash One', '262', '10']],
            'linear': [['Demo Owner', '262-1', '80'], ['Peer First', '262-2', '90'], ['Peer Tied', '262-2', '70'],
                       ['Group Other', '261', '10'], ['Name Clash Two', '262', '100']],
            'discrete': [['Owner Demo', '262-1', '8'], ['First Peer', '262-2', '8'], ['Tied Peer', '262-2', '8'],
                         ['Name Clash One', '262', '10']],
        }
        subjects = tuple(replace(sheet, student_name_variants=('given_surname',)) for sheet in subjects)
        sources = Sources(grade_sheets=subjects)

        def provider(request):
            book = request.url.path.split('/')[-2]
            return httpx.Response(200, json={'valueRanges': [{'values': [['Student', 'Group', 'Final'], *rows[book]]}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
            sync = Sync(database, sources, http, None, OWNER, 'public-key')
            await sync.sync_grades()
            app = make_miniapp(database, sources, TOKEN, OWNER, ORIGIN, OWNER)
            async with TestClient(TestServer(app)) as api:
                headers = {'Authorization': 'tma ' + signed_data(OWNER)}
                response = await api.get('/api/grades', headers=headers)
                ranking = (await response.json())['overall_ranking']
                self.assertEqual((ranking['group']['place'], ranking['group']['count']), (2, 3))
                self.assertEqual((ranking['cohort']['place'], ranking['cohort']['count']), (2, 4))
                self.assertEqual(ranking['cohort']['average'], '7.00')
                self.assertEqual(len(ranking['group']['subjects']), 3)
                self.assertEqual(len(ranking['cohort']['subjects']), 2)
                self.assertNotIn('First Peer', '\n'.join(database.connection.iterdump()))
                response = await api.get('/api/grades', headers={'Authorization': 'tma ' + signed_data(OTHER)})
                self.assertEqual(response.status, 403)
                response = await api.post('/api/assistant', headers=headers,
                                          json={'question': 'Какой у меня общий рейтинг?'})
                self.assertIn('2 из 4', (await response.json())['answer'])
                rows['linear'].pop(0)
                await sync.sync_grades()
                response = await api.get('/api/grades', headers=headers)
                ranking = (await response.json())['overall_ranking']
                self.assertEqual(len(ranking['group']['subjects']), 2)
                self.assertNotIn('cohort', ranking)
                database.set_group(OWNER, '261')
                response = await api.get('/api/grades', headers=headers)
                self.assertEqual((await response.json())['overall_ranking'], {})

    async def test_owner_snapshot_privacy_and_revocation(self):
        database = Database(':memory:')
        self.addCleanup(database.close)
        database.set_group(OWNER, '262-1')
        database.set_sheet_preferences(OWNER, fio='Owner Demo')
        sources = Sources(grade_sheets=(SHEET,))
        rows = [HEADER, ['Owner Demo', '262-1', '0', '10', '6'],
                ['Hidden Peer', '262-2', '8', '10', '4'], ['Other Peer', '261', '5', '10', '5']]
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={'valueRanges': [{'values': rows}]}))) as http:
            sync = Sync(database, sources, http, None, OWNER, 'public-key')
            await sync.sync_grades()
            app = make_miniapp(database, sources, TOKEN, OWNER, ORIGIN, OWNER)
            async with TestClient(TestServer(app)) as api:
                path = '/api/grades/' + grade_section_token(SHEET)
                headers = {'Authorization': 'tma ' + signed_data(OWNER)}
                response = await api.get(path, headers=headers)
                self.assertEqual(response.status, 200)
                test, final = (await response.json())['grades']
                self.assertNotIn('course_final', test)
                self.assertTrue(final['course_final'])
                self.assertEqual(test['ranking']['cohort']['place'], 3)
                self.assertEqual(final['ranking']['cohort']['place'], 1)
                response = await api.get(path, headers={'Authorization': 'tma ' + signed_data(OTHER)})
                self.assertEqual(response.status, 403)
                self.assertNotIn('Hidden Peer', '\n'.join(database.connection.iterdump()))
                rows[2][2] = '0'
                await sync.sync_grades()
                self.assertEqual(database.read_grades(SHEET.id, OWNER)[0].ranking['group']['place'], 1)
                self.assertEqual(database.pending(), [])
                rows.pop(1)
                await sync.sync_grades()
                self.assertEqual(database.read_grades(SHEET.id, OWNER), [])
