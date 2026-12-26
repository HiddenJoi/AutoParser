import json
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from autoparser import course_rules as rules, performance_history
from autoparser.catalog import CATALOG, WIKI_ORIGIN, wiki_url
from autoparser.config import load_sources
from autoparser.miniapp import make_miniapp
from autoparser.model import Assignment, Grade, MOSCOW, SourceError, now_moscow
from autoparser.performance import simulator
from autoparser.performance_analytics import period_dates, student_analytics
from autoparser.profiles import grade_signature
from autoparser.store import Database
from autoparser.student_grades import validate_policy
from test_miniapp import ORIGIN, OTHER, OWNER, TOKEN, signed_data


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.enterContext(patch.dict('os.environ', STUDENT_GRADING_POLICY=''))
        self.sql = self.db.connection
        self.sources = load_sources(Path('autoparser/pad_sources.json'))
        for user in (OWNER, OTHER):
            self.db.set_group(user, '262-1')
            self.db.set_sheet_preferences(user, fio=f'Owner {user}')

    def simulate(self, **body):
        return simulator(self.db, self.sources, OWNER, OWNER, body)

    def analytics(self, **query):
        return student_analytics(self.db, self.sources, OWNER, OWNER, query)

    def save(self, source, grades, user=OWNER):
        sheet = next(s for s in self.sources.grade_sheets if s.id == source)
        self.db.save_grades(source, user, grade_signature(sheet), '', None, sheet.course, grades, automatic=True)
        return grade_signature(sheet)

    def test_all_courses_return_serializable_states(self):
        for course in CATALOG:
            for term in self.simulate(course=course)['terms']:
                with self.subTest(course=course, term=term):
                    result = self.simulate(course=course, term=term)
                    json.dumps(result, allow_nan=False)
                    if course not in rules.TERMS or (course == 'economics' and term == rules.FINAL):
                        self.assertEqual(result['status'], 'unavailable')
                        self.assertNotIn('maximum', result)
                    elif course == 'calculus' and term == rules.SEM2:
                        self.assertEqual(result['status'], 'missing_inputs')
                        self.assertNotIn('maximum', result)
                    else:
                        self.assertEqual(result['minimum'], '0')
                        self.assertTrue(result['components'])

    def test_published_vs_scenario_and_normalized_average(self):
        self.save('cpp--general', [Grade('q', 'CW1', '0'), Grade('u', 'Final', '8')])
        self.save('cpp--general', [Grade('q', 'CW1', '10'), Grade('u', 'Final', '10')], OTHER)
        self.save('economics--final', [Grade('course-grade', 'Итог', '90%')])
        current = self.simulate()
        self.assertEqual((current['minimum'], current['maximum']), ('0', '9'))
        self.assertEqual(current['published'], '8')
        self.assertEqual(current['average']['value'], '8.5')
        scenario = self.simulate(scores=dict(exam=10, cw1=10, cw2=10, contest=10, lab=10, colloc=10))
        self.assertEqual(scenario['average']['scenario'], dict(count=2, minimum='9.5', maximum='9.5'))
        self.assertEqual(scenario['baseline'], dict(minimum='0', maximum='9'))
        self.assertEqual(scenario['published'], '8')
        self.assertEqual(self.simulate(), current)
        self.assertNotIn('scenario', self.simulate(course='economics', term=rules.M1)['average'])
        self.db.source_error('cpp--general', 'timeout', OWNER)
        self.assertEqual(self.simulate()['average']['value'], '9')
        self.assertNotIn('published', self.simulate())

    def test_supported_target_with_unknown_step_and_variable(self):
        scores = dict(contest=8, cw1=8, cw2=8, lab=8, colloc=8)
        result = self.simulate(scores={**scores, 'exam': 3}, variable='exam', target='8')
        self.assertEqual(result['goal']['sufficient'], {'component': 'exam', 'score': '8'})
        self.assertEqual(result['minimum'], '6.5')
        self.assertEqual(max(result['components'], key=lambda p: float(p['gain']))['id'], 'exam')
        self.assertEqual(self.simulate(scores=scores, target=10)['goal']['status'], 'unreachable')
        self.assertEqual(self.simulate(scores=scores, target=5)['goal']['status'], 'guaranteed')
        attendance = self.simulate(course='linear', term=rules.SEM1, target=7,
                                   scores=dict(hw=7, oral=7, written=7, quiz=7, exam=6))
        self.assertEqual(attendance['goal']['sufficient']['score'], '66')
        for example in self.simulate(target=7)['goal']['examples']:
            self.assertGreaterEqual(float(self.simulate(scores=example['scores'])['minimum']), 7)

    def test_operator_policy_minimum_rounding_and_step(self):
        policy = validate_policy({
            'course': 'history', 'term': 'Год', 'source': 'https://example.test/course', 'confirmed': True,
            'blocked_cap': 3, 'rounding': 'half_up', 'components': [
                {'id': 'a', 'weight': '0.5'}, {'id': 'b', 'weight': '0.5', 'step': 2, 'minimum': 4},
            ]})
        with patch.dict('os.environ', STUDENT_GRADING_POLICY='operator.json'), \
                patch.object(rules, 'load_policy', return_value=policy):
            data = self.simulate(course='history', scores={'a': 9, 'b': 2}, target=7, variable='b')
            self.assertEqual(data['blocked_by'], ['b'])
            self.assertEqual(data['minimum'], '3')
            self.assertEqual(data['goal']['required'], {'component': 'b', 'score': '4'})
            self.assertEqual(data['components'][1]['gain'], '7')
            with self.assertRaises(SourceError):
                self.simulate(course='history', scores={'b': 3})

    def test_operator_extra_period_and_course_survive_personal_switch(self):
        policy = validate_policy({
            'course': 'custom', 'term': 'Сессия 2', 'source': 'https://example.test/course', 'confirmed': True,
            'components': [{'id': 'project', 'weight': 1}]})
        with patch.dict('os.environ', STUDENT_GRADING_POLICY='operator.json'), \
                patch.object(rules, 'load_policy', return_value=policy):
            self.assertIn('custom', {c['id'] for c in self.simulate()['courses']})
            saved = self.simulate(course='custom')
            self.assertEqual(saved['term'], 'Сессия 2')
            local = self.simulate(course='custom', term=saved['term'], mode='personal')
            self.assertEqual(local['freshness'], 'personal')
            self.assertEqual(saved['terms'], local['terms'])
            self.assertNotIn('scenario', saved['average'])

    def test_unavailable_changed_and_personal_models_are_separate(self):
        self.save('economics--final', [Grade('course-grade', 'Итог', '9')])
        economics = self.simulate(course='economics')
        self.assertEqual(economics['published'], '9')
        self.assertNotIn('minimum', economics)
        self.assertEqual(self.simulate(course='calculus', term=rules.SEM2, scores={'g1': 8})['status'],
                         'missing_inputs')
        annual = self.simulate(course='calculus', term=rules.SEM2, scores={'g1': 8, 'g2': 9})
        self.assertEqual(annual['minimum'], '9')
        url = wiki_url('cpp', WIKI_ORIGIN)
        self.db.save_wiki_reference('cpp', [dict(title='Grading system / Formula', text='new', url=url)], url, None)
        self.assertEqual(self.simulate()['status'], 'rule_changed')
        personal = self.simulate(mode='personal', weights=[{'name': 'A', 'weight': 20}, {'name': 'B', 'weight': 80}],
                                 scores={'work1': 6}, target=8)
        self.assertEqual(personal['goal']['required']['score'], '8.5')
        self.assertNotIn('published', personal)
        self.assertEqual(personal['freshness'], 'personal')

    def test_invalid_input_never_creates_a_scenario(self):
        for body in [
            {'scores': {'exam': True}}, {'scores': {'exam': 'NaN'}}, {'scores': {'exam': 10.1}}, {'target': 11},
            {'weights': []}, {'course': []}, {'term': {}}, {'mode': ['official']}, {'variable': 'unknown'},
            {'mode': 'personal', 'weights': [{'name': 'X', 'weight': 99}]}, {'mode': 'personal', 'scores': []},
            {'mode': 'personal', 'weights': [{'name': 'A', 'weight': 50}, {'name': ' a ', 'weight': 50}]},
            {'mode': 'personal', 'scores': {'work2': '1.001'}}, {'user_id': OTHER}, {'policy_path': 'test'},
            {'course': 'calculus', 'term': rules.SEM2, 'scores': {'g1': 12}},
        ]:
            with self.subTest(body=body), self.assertRaises(SourceError):
                self.simulate(**body)

    def test_history_is_day_scoped_numeric_and_revocable(self):
        today = now_moscow().date()
        source = 'cpp--general'
        signature = self.save(source, [Grade('u', 'Final', '6')])
        self.save(source, [Grade('u', 'Final', '7'), Grade('q', 'secret-title', 'secret-token')])
        self.save(source, [Grade('u', 'Other', '2')], OTHER)
        self.save('economics--final', [Grade('course-grade', 'Итог', '8')])
        subjects = [source, 'economics--final']
        ranking = {'group': {'place': 3, 'count': 28, 'sources': subjects, 'courses': ['cpp', 'economics']},
                   'cohort': {'place': 30, 'count': 174, 'sources': subjects, 'courses': ['cpp', 'economics']}}
        self.db.save_overall_ranking(self.db.user(OWNER), ranking, set(subjects))
        with self.sql:
            performance_history.record_grades(self.sql, OWNER, source, signature, [Grade('u', 'Final', '5')],
                                              today - timedelta(days=1))
            performance_history.record_ranking(self.sql, OWNER, ranking, today - timedelta(days=1))
        data = self.analytics()
        points = next(t['points'] for t in data['trends'] if t['course'] == 'cpp')
        self.assertEqual([p['value'] for p in points], [5, 7])
        self.assertEqual(len(data['ranks']['cohort']), 2)
        self.assertEqual(data['ranks']['group'][0]['value'], 3)
        self.assertNotIn(source, json.dumps(data))
        marks = ''.join(row[0] for row in self.sql.execute('SELECT marks FROM performance_marks'))
        self.assertNotIn('secret', marks)
        self.db.grade_source_error(self.db.user(OWNER), source, 'revoked', True)
        after = self.analytics()
        self.assertEqual(after['ranks'], {'group': [], 'cohort': []})
        self.assertEqual([s['course'] for s in after['trends']], ['economics'])
        self.assertEqual(self.sql.execute('SELECT count(*) FROM performance_ranks').fetchone()[0], 0)
        self.db.set_sheet_preferences(OWNER, fio='Other Person')
        self.assertEqual(self.sql.execute('SELECT user_id FROM performance_marks').fetchall()[0][0], OTHER)
        self.assertFalse(self.analytics()['trends'])

    def test_snapshot_signature_changes_and_unknown_access(self):
        source = 'cpp--general'
        self.save(source, [Grade('q', 'CW1', '4')])
        with self.sql:
            performance_history.record_grades(self.sql, OWNER, source, 'another', [Grade('q', 'CW1', '9')],
                                              now_moscow().date() - timedelta(days=1))
        self.assertEqual(self.sql.execute('SELECT count(*) FROM performance_marks').fetchone()[0], 1)
        self.assertEqual(self.analytics()['trends'][0]['points'][0]['value'], 4)
        with self.sql:
            self.sql.execute("UPDATE source_status SET access_kind='unknown' WHERE source=?", (source,))
        self.assertEqual(self.analytics()['trends'], [])

    def test_analytics_date_bounds(self):
        today = date(2027, 1, 25)
        self.assertEqual(period_dates(dict(period='module2'), today)[1:], (date(2026, 11, 1), date(2026, 12, 31)))
        self.assertEqual(period_dates(dict(period='semester2'), today)[2], date(2027, 6, 30))
        self.assertEqual(len(self.analytics(period='custom', start='2024-01-01', end='2024-12-31')['days']), 366)
        for start, end in [('2024-01-02', '2024-01-01'), ('2024-01-01', '2025-01-01'), ('x', '2024-12-20')]:
            with self.assertRaises(SourceError):
                self.analytics(period='custom', start=start, end=end)

    def test_actual_plan_and_completion_use_moscow_days_and_visible_items(self):
        stamp = '2026-11-30T21:40:00+00:00'
        dates = ['2026-11-30', '2026-12-01', '2026-12-01T10:00:00+03:00', '2026-12-02', None]
        self.db.save_assignments('demo', [
            Assignment('cpp', str(i), '262', str(i), deadline, 'https://example.test')
            for i, deadline in enumerate(dates)])
        tasks = {item['title']: item['id'] for item in self.db.academic.items(OWNER)}
        with self.sql:
            for i in ('0', '1', '4'):
                self.sql.execute('INSERT INTO academic_progress VALUES (?,?,?,?,?)',
                                 (OWNER, tasks[i], '262', 'demo', stamp))
            self.sql.execute('INSERT INTO schedule_event VALUES(?,?,?,?,?,?,?,?,?)',
                             (OWNER, 'block', tasks['0'], 'demo', '262', None,
                              '2026-12-01T00:30:00+03:00', '2026-12-01T01:15:00+03:00', 1))
            for owner, key, task, source, end in [(OWNER, 'finished', tasks['0'], 'demo', stamp),
                                                  (OWNER, 'running', tasks['1'], 'demo', None),
                                                  (OTHER, 'foreign', tasks['0'], 'demo', stamp),
                                                  (OWNER, 'removed', 'old', 'demo', stamp),
                                                  (OWNER, 'other', tasks['0'], 'wrong', stamp)]:
                self.sql.execute('INSERT INTO focus_sessions VALUES (?,?,?,?,?,?,?,?,?,?)',
                                 (owner, key, task, '262', source, '2026-11-30T21:12:00+00:00', None, end, 1301, 1))
            for owner in (OWNER, OTHER):
                self.sql.execute('INSERT INTO academic_study_attempts VALUES(NULL,?,?,?,?,?,?,?)',
                                 (owner, 'secret', 'secret', 'ready', None, stamp, '2026-12-02'))
                self.sql.execute('INSERT INTO learning_responses '
                                 '(user_id, round_id, ticket_id, title, prompt, reference, result, tried_at) '
                                 'VALUES (?,?,?,?,?,?,?,?)',
                                 (owner, 'test', 'test', 'secret', 'secret', 'secret', 'practice', stamp))
        with patch('autoparser.performance_analytics.now_moscow', return_value=datetime(2026, 12, 1, 12, tzinfo=MOSCOW)):
            data = self.analytics(period='custom', start='2026-11-30', end='2026-12-02')
        self.assertEqual(data['months'], [dict(month='2026-11', due=1, late=1, overdue=0),
                                          dict(month='2026-12', due=3, late=0, overdue=1)])
        self.assertEqual(data['days'][1], dict(day='2026-12-01', done=3, attempts=2, planned=45,
                                               sessions=1, seconds=1301))
        self.assertEqual(data['time'], [dict(subject=CATALOG['cpp'][0], planned=45, seconds=1301)])
        self.assertNotIn('secret', json.dumps(data))


class PerformanceRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        db = Database(':memory:')
        self.addCleanup(db.close)
        db.set_group(OWNER, '262-1')
        app = make_miniapp(db, load_sources(Path('autoparser/pad_sources.json')), TOKEN, OWNER, ORIGIN, OWNER)
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()
        self.auth = {'Authorization': 'tma ' + signed_data(OWNER)}

    async def test_owner_only_no_store_and_method_restrictions(self):
        for name in ('simulator', 'analytics'):
            path = '/api/performance/' + name
            self.assertEqual((await self.client.get(path)).status, 401)
            self.assertEqual((await self.client.head(path, headers=self.auth)).status, 405)
            foreign = {'Authorization': 'tma ' + signed_data(OTHER)}
            self.assertEqual((await self.client.get(path, headers=foreign)).status, 403)
            response = await self.client.get(path, headers=self.auth)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            self.assertEqual((await self.client.get(path + '?user_id=102', headers=self.auth)).status, 422)
        path = '/api/performance/simulate'
        self.assertEqual((await self.client.post(path, json={})).status, 401)
        self.assertEqual((await self.client.post(path, json={'user_id': OTHER}, headers=self.auth)).status, 422)
        response = await self.client.post(path, json={'scores': {'exam': 8}}, headers=self.auth)
        self.assertEqual((await response.json())['minimum'], '2.4')
