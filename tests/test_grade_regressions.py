"""Offline contracts for grade imports, identity selection, rankings and simulation."""

import unittest
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from unittest.mock import Mock, patch

import httpx

from autoparser.config import AssignmentSheet, GradeSheet, Metric, MetricBand, RosterEntry, Sources
from autoparser.model import SourceError
from autoparser.performance import simulator
from autoparser.profiles import automatic_grade_identity, grade_identity, grade_profiles, grade_signature
from autoparser.ranking import CourseFinals, overall_rank
from autoparser.sheets import (
    StudentRowError, column_letters, column_number, grade_ranking, identity_key,
    parse_assignments, parse_grades, range_origin, read_sheet, read_tabs,
)
from autoparser.student_grades import decimal, load_policy, simulate, validate_policy
from autoparser.store import Database


class SheetTransportTests(unittest.IsolatedAsyncioTestCase):
    sheet = AssignmentSheet('fixture', 'local-fixture', "'Данные'!AA2:AZ")

    async def test_empty_sheet_is_valid_and_hidden_tabs_are_excluded(self):
        def respond(request):
            self.assertEqual(request.method, 'GET')
            self.assertEqual(request.url.host, 'sheets.googleapis.com')
            if request.url.path.endswith('/values:batchGet'):
                self.assertEqual(request.headers['authorization'], 'Bearer fixture')
                self.assertNotIn('X-Goog-Api-Key', request.headers)
                self.assertEqual(dict(request.url.params), dict(
                    ranges=self.sheet.range, valueRenderOption='FORMATTED_VALUE', majorDimension='ROWS'))
                return httpx.Response(200, json={'valueRanges': [{}]})
            self.assertNotIn('Authorization', request.headers)
            self.assertEqual(request.headers['x-goog-api-key'], 'fixture')
            self.assertEqual(dict(request.url.params), {'fields': 'sheets(properties(title,hidden))'})
            return httpx.Response(200, json={'sheets': [
                {'properties': {'title': 'Данные'}}, {'properties': {'title': 'Резерв', 'hidden': True}},
                None, {}, {'properties': {'title': 1}}, {'properties': {'title': 'Март', 'hidden': False}},
            ]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            self.assertEqual(await read_sheet(client, self.sheet, 'fixture'), [])
            self.assertEqual(await read_tabs(client, self.sheet, api_key='fixture'), ['Данные', 'Март'])

    async def test_malformed_data_never_downgrades_to_empty_result(self):
        for reader, payload in (
            (read_tabs, []), (read_tabs, {'sheets': {}}), (read_sheet, {}),
            (read_sheet, {'valueRanges': [None]}), (read_sheet, {'valueRanges': [{}, {}]}),
            (read_sheet, {'valueRanges': [{'values': ['row']}]}),
            (read_sheet, {'valueRanges': [{'values': 'row'}]}),
        ):
            with self.subTest(payload=payload):
                transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
                async with httpx.AsyncClient(transport=transport) as client:
                    with self.assertRaises(SourceError):
                        await reader(client, self.sheet, 'fixture')

    async def test_permission_denied_is_not_an_empty_sheet(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(403))
        async with httpx.AsyncClient(transport=transport) as client:
            for reader in (read_tabs, read_sheet):
                with self.assertRaises(httpx.HTTPStatusError) as raised:
                    await reader(client, self.sheet, api_key='fixture')
                self.assertEqual(raised.exception.response.status_code, 403)


class WorkbookTests(unittest.TestCase):
    sheet = GradeSheet(
        'grades', 'demo', "'Тест'!$Z$7:$AF$70", header_row=2, course='calculus',
        student_column='@Z', group_column='@AA', email_column='@AB', student_full_name=True,
        anchors={'AC8': 'Итог'}, metrics=(Metric('total', 'Итог', '@AC', max_cell='AC7',
                                                status_column='@AD', course_final=True),),
        bands=(MetricBand('visit', 'AE', 8, r'С\d+', 7, as_status=True),
               MetricBand('quiz', 'AF', 8, r'К\d+', maximum_row=7)),
    )
    name = 'Пример Анна'
    email = 'a@example.test'

    def setUp(self):
        self.finals = []
        self.rows = [
            ['', '', '', '100', '', 'Вводное', '5'],
            ['Имя', 'Группа', 'Почта', 'ИТОГ', 'Статус', 'С1', 'К2'],
            [self.name, 'ДСБА 262.1', self.email.upper(), '75%', 'Сдано', '+', '0'],
            ['Другая Вера', '263', '', '90%', '', '', '5'],
            ['Среднее значение', '263', '', '99%', '', '', '4'],
            ['Повтор Иван', '262-2', '', '80%'],
            ['Повтор Иван', '262-2', '', '90%'],
        ]

    def parse(self, **kwargs):
        return parse_grades(self.rows, replace(self.sheet, **kwargs), identity_key(self.name),
                            '262-1', self.email, finals=self.finals)

    def test_absolute_coordinates_repeated_names_and_status_only_columns(self):
        total, attendance, quiz = self.parse()
        self.assertEqual((total.value, total.maximum, total.status), ('75%', '100', 'Сдано'))
        self.assertEqual(total.ranking['cohort'], {'place': 2, 'count': 2, 'groups': 2})
        self.assertIsNone(total.ranking['group'])
        self.assertEqual((attendance.key, attendance.title, attendance.status), ('visit-AE-С1', 'С1 · Вводное', '+'))
        self.assertEqual((quiz.key, quiz.value, quiz.maximum), ('quiz-AF-К2', '0', '5'))
        self.assertEqual(self.finals[0].owner_score, Fraction(15, 2))
        self.assertIsNone(self.finals[0].peers[('262', 'иван', 'повтор')])
        self.assertEqual(len(self.finals[0].peers), 2)

    def test_broken_coordinates_and_shifted_layout_are_rejected(self):
        for options in (
            dict(student_column='@B'), dict(anchors={'AA0': 'x'}), dict(anchors={'AA5': 'x'}),
            dict(anchors={'AB8': 'Группа'}), dict(anchors={'AB99': 'Группа'}),
            dict(bands=(MetricBand('x', 'AA', 6, '.*'),)),
            dict(bands=(MetricBand('x', 'G', 8, '.*'),)),
            dict(bands=(MetricBand('x', 'AA', 8, 'missing'),)),
        ):
            with self.subTest(options=options), self.assertRaises(SourceError):
                self.parse(**options)

    def test_unverified_or_duplicate_student_never_receives_any_grades(self):
        self.rows[2][2] = 'wrong@example.test'
        with self.assertRaises(StudentRowError):
            self.parse()
        self.rows[2][2] = self.email
        self.rows.append(self.rows[2].copy())
        with self.assertRaises(StudentRowError):
            self.parse()
        self.assertEqual(self.finals, [])

    def test_invalid_totals_do_not_contribute_to_aggregate_scores(self):
        for maximum, score in (('?', '7'), ('10', '20'), ('10', '5%'), ('0', '0'), ('', '8')):
            self.rows[0][3], self.rows[2][3] = maximum, score
            with self.subTest(maximum=maximum, score=score):
                self.assertEqual(self.parse()[0].value, score)
                self.assertEqual(self.finals, [])

    def test_formula_error_in_detail_or_own_row_stops_import(self):
        for row, col in ((2, 3), (2, 4), (0, 5), (0, 6), (2, 6)):
            previous = self.rows[row][col]
            self.rows[row][col] = '#REF!'
            with self.subTest(row=row, col=col), self.assertRaisesRegex(SourceError, 'формулы'):
                self.parse()
            self.rows[row][col] = previous

    def test_column_conversions_across_boundaries(self):
        for number, letters in [(1, 'A'), (26, 'Z'), (27, 'AA'), (702, 'ZZ'), (703, 'AAA'), (18278, 'ZZZ')]:
            self.assertEqual(column_letters(number), letters)
            self.assertEqual(column_number(letters), number)
        self.assertEqual(range_origin("'a!b'!$AA$4:ZZ"), (27, 4))
        self.assertEqual(range_origin('8:11'), (1, 8))
        self.assertEqual(range_origin('invalid!_'), (1, 1))
        for bad in ('', 'A0', 'AAAA', 'Д'):
            with self.assertRaises(SourceError):
                column_number(bad)

    def test_assignment_override_defaults_and_duplicate_normalization(self):
        sheet = AssignmentSheet('hw', 'sheet', 'A:D', course='cpp', audience='262-1')
        header = ['ID задания', 'Название', 'Дедлайн', 'Ссылка']
        row = ['ЛР_1', 'Стек', '2027-01-20', '']
        assignment, = parse_assignments([header, [], row], sheet)
        self.assertEqual((assignment.key, assignment.course, assignment.audience, assignment.url),
                         ('лр1', 'cpp', '262-1', sheet.url))
        for bad in (['лр 1', 'Дубль'], ['2', '#DIV/0!'], ['3', 'Текст', '', 'http://example.test'], ['4']):
            with self.subTest(bad=bad), self.assertRaises(SourceError):
                parse_assignments([header, row, bad], sheet)


class IdentityAndRankingTests(unittest.TestCase):
    sheet = GradeSheet('demo', 'book', 'A:Z', course='cpp', audience='262', student_column='ФИО',
                       student_name_variants=('given_surname', 'surname_given'), student_full_name=True)
    user = dict(id=17, audience='262-1', fio='Пример Анна Игоревна', google_sub='fixture',
                credential=None, google_email='a@example.test', verified_audience=None, sheet_mode='auto')
    student = RosterEntry('a@example.test', 'Пример Анна Игоревна', '262-1')

    def test_namesake_in_other_subgroup_requires_group_column_or_email(self):
        other = RosterEntry('other@example.test', 'Пример Анна Ивановна', '262-2')
        sources = Sources(roster=(self.student, other))
        self.assertIsNone(automatic_grade_identity(self.sheet, sources, self.user))
        keys, group, email = automatic_grade_identity(replace(self.sheet, group_column='Группа'), sources, self.user)
        self.assertEqual(keys, {identity_key(s) for s in (self.user['fio'], 'Анна Пример', 'Пример Анна')})
        self.assertEqual((group, email), ('262-1', None))
        with_email = replace(self.sheet, email_column='Почта')
        self.assertNotEqual(grade_signature(with_email), grade_signature(self.sheet))
        self.assertEqual(automatic_grade_identity(with_email, sources, self.user), (keys, group, self.student.email))
        self.assertIsNone(automatic_grade_identity(with_email, sources, dict(self.user, google_sub=None)))

    def test_manual_match_requires_verified_scope_and_current_signature(self):
        database = Mock()
        database.grade_match.return_value = 'verified-key'
        sources = Sources()
        self.assertIsNone(grade_identity(database, sources, self.sheet, self.user))
        user = dict(self.user, credential='fixture', verified_audience='263')
        self.assertIsNone(grade_identity(database, sources, self.sheet, user))
        database.grade_match.assert_not_called()
        user['verified_audience'] = '262'
        self.assertEqual(grade_identity(database, sources, self.sheet, user), ('verified-key', '262', None))
        database.grade_match.assert_called_once_with('demo', grade_signature(self.sheet), 17)
        keys, audience, email = grade_identity(database, sources, self.sheet, self.user, personal_owner_id=17)
        self.assertIn(identity_key(self.user['fio']), keys)
        self.assertEqual((audience, email), ('262-1', None))

    def test_only_enabled_grade_sections_are_exposed_in_manual_mode(self):
        database = Mock()
        database.manual_sheets.return_value = [
            dict(kind='assignments', profile='{"id":"hw","spreadsheet":"s","range":"B:C"}'),
            dict(kind='grades', profile='{"id":"g","spreadsheet":"s","range":"A:Z",'
                 '"sections":[{"id":"one"},{"id":"two","enabled":false}]}')]
        sources = Sources(grade_sheets=(self.sheet, replace(self.sheet, audience='263')))
        self.assertEqual(grade_profiles(database, sources, None), [])
        self.assertEqual(grade_profiles(database, sources, self.user), [self.sheet])
        manual = grade_profiles(database, sources, dict(self.user, sheet_mode='manual'))
        self.assertEqual([(s.id, s.profile) for s in manual], [('g--one', 'g')])

    def test_incomparable_maxima_or_missing_owner_do_not_create_rank(self):
        row = ['5', '10']
        self.assertIsNone(grade_ranking([('262', row.copy()), ('263', ['6', '10'])], row, '262', 0, 1))
        self.assertIsNone(grade_ranking([('262', row), ('263', ['6', '20'])], row, '262', 0, 1))
        row[1] = '0'
        self.assertIsNone(grade_ranking([('262', row), ('263', ['6', '0'])], row, '262', 0, 1))

    def test_conflicting_full_names_and_mismatched_owner_group_are_removed(self):
        ambiguous = ('263', 'a', 'b')
        shared = ('262', 'c', 'd')
        remote = ('264', 'e', 'f')
        finals = {
            course: CourseFinals(course + '-sheet', '262', Fraction(7), {
                ambiguous: (('a', 'b', course), Fraction(10)),
                shared: (('c', 'd'), Fraction(7)), remote: (('e', 'f'), Fraction(8)), ('265', 'x'): None,
            }) for course in ('cpp', 'calculus')
        }
        finals['unrelated'] = replace(finals['cpp'], owner_group='267')
        rank = overall_rank(finals, '262')
        self.assertEqual(rank['group']['place'], 1)
        self.assertEqual(rank['group']['count'], 2)
        self.assertEqual(rank['cohort'], dict(place=2, count=3, groups=2, audience='262',
                                              average='7.00', courses=('calculus', 'cpp'),
                                              sources=['calculus-sheet', 'cpp-sheet']))
        self.assertEqual(overall_rank(finals, '267'), {})


class PolicyRegressions(unittest.TestCase):
    def policy(self, **options):
        return dict(dict(course='cpp', term='winter', confirmed=True, source='https://example.test/rules',
                         components=[dict(id='paper', weight='0,5', maximum=20, step='0,5'),
                                     dict(id='exam', weight='0.5', minimum=4)], blocked_cap=3), **options)

    def test_invalid_or_unrepresentable_numbers(self):
        self.assertEqual(decimal(' 0,125 '), Decimal('0.125'))
        for value in (True, 'NaN', '-Infinity', '1e9', '1e-9', 'a' * 31, None):
            with self.subTest(value=value), self.assertRaises(SourceError):
                decimal(value)

    def test_bad_policy_rejected_before_calculation(self):
        for options in (
            dict(source='http://example.test'), dict(confirmed=False), dict(scale=0), dict(blocked_cap=11),
            dict(rounding='nearest'), dict(components=[]), dict(components=[dict(id='a', weight=.9)]),
            dict(components=[dict(id='a', weight=.5), dict(id='a', weight=.5)]),
            dict(components=[dict(id='a', weight=1, step=3)]),
            dict(components=[dict(id='a', weight=1, metric='total')]),
            dict(components=[dict(id=name, weight=.5, section='s', metric='m') for name in ('a', 'b')]),
        ):
            with self.subTest(options=options), self.assertRaises(SourceError):
                validate_policy(self.policy(**options))
        with patch('autoparser.student_grades.Path.read_text', return_value='{'):
            with self.assertRaises(SourceError):
                load_policy('fixture')

    def test_rounding_block_and_target_use_discrete_steps_without_mutating_actuals(self):
        actual = dict(paper=Decimal(14), exam=Decimal(4))
        for mode, expected, required in [('floor', '5', '16.0'), ('half_up', '6', '14.0'), ('none', '5.5', '16.0')]:
            policy = validate_policy(self.policy(rounding=mode))
            answer = simulate(policy, actual, {}, 6, 'paper')
            self.assertEqual((answer['result'], answer['required']), (expected, required))
            blocked = simulate(policy, actual, {'exam': 3}, 4, 'paper')
            self.assertEqual((blocked['result'], blocked['blocked_by'], blocked['target_status']),
                             ('3', ['exam'], 'unreachable'))
            missing = simulate(policy, actual, {'exam': None}, 4, 'paper')
            self.assertEqual((missing['result'], missing['missing'], missing['target_status']),
                             (None, ['exam'], 'missing'))
        self.assertEqual(actual, dict(paper=Decimal(14), exam=Decimal(4)))

    def test_invalid_scenario_cannot_silently_change_formula(self):
        policy = validate_policy(self.policy())
        for overrides, goal, variable in (([], None, None), ({'fake': 2}, None, None), ({'exam': 11}, None, None),
                                          ({'paper': -1}, None, None), ({}, 11, 'exam'), ({}, 5, 'fake')):
            with self.subTest(overrides=overrides, goal=goal, variable=variable), self.assertRaises(SourceError):
                simulate(policy, {}, overrides, goal, variable)


class PersonalScenarioTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(17, '262-1')
        self.enterContext(patch('autoparser.performance.getenv', return_value=''))

    def scenario(self, **params):
        return simulator(self.db, Sources(), 17, 17, dict(mode='personal', course='cpp', **params))

    def test_partial_scenario_cannot_inflate_observed_average_or_publish_scores(self):
        writes = self.db.connection.total_changes
        scenario = self.scenario(scores={'work1': 8}, target='8,5')
        self.assertEqual((scenario['minimum'], scenario['maximum']), ('4.8', '8.8'))
        self.assertEqual(scenario['baseline'], dict(minimum='0', maximum='10'))
        self.assertEqual(scenario['goal']['required'], dict(component='work2', score='9.25'))
        self.assertEqual([part['gain'] for part in scenario['components']], ['1.2', '4'])
        self.assertEqual(scenario['average']['count'], 0)
        self.assertIsNone(scenario['average']['value'])
        self.assertNotIn('published', scenario)
        self.assertEqual(self.db.connection.total_changes, writes)
        self.assertEqual(self.scenario()['minimum'], '0')

    def test_variable_replaces_only_one_score_at_exact_threshold(self):
        fixed = dict(scores={'work1': 5, 'work2': 9}, variable='work2')
        self.assertEqual(self.scenario(**fixed, target=3)['goal']['status'], 'guaranteed')
        self.assertEqual(self.scenario(**fixed, target='7.01')['goal']['status'], 'unreachable')
        possible = self.scenario(**fixed, target='3.001')
        self.assertEqual(possible['goal']['required'], dict(component='work2', score='0.01'))
        self.assertEqual((possible['minimum'], possible['maximum']), ('6.6', '6.6'))

    def test_custom_weight_precision_and_name_normalization(self):
        parts = [dict(name='  Мой    проект ', weight='33,33'), dict(name='Зачёт', weight='66.67')]
        scenario = self.scenario(weights=parts, scores={'work1': 10, 'work2': 0})
        self.assertEqual([part['weight'] for part in scenario['components']], ['33.33', '66.67'])
        self.assertEqual(scenario['components'][0]['name'], 'Мой проект')
        self.assertEqual(scenario['components'][1]['gain'], '6.667')
        self.assertEqual(scenario['minimum'], '3.333')

    def test_malformed_custom_scenarios_are_rejected(self):
        for params in (
            dict(weights=[dict(name='x', weight=100, extra=0)]), dict(weights=[dict(name='x', weight=101)]),
            dict(weights=[dict(name='x', weight=0)]), dict(weights=[{}] * 13), dict(weights=[None]),
            dict(scores={'unknown': 1}), dict(variable=1), dict(target='-1'),
        ):
            with self.subTest(params=params), self.assertRaises(SourceError):
                self.scenario(**params)
