import json
import tempfile
import unittest
from pathlib import Path

from autoparser.catalog import WIKI_ORIGIN, wiki_url
from autoparser.config import load_sources
from autoparser.course_rules import FINAL, M1, M2, MOD1, SEM1, SEM2, TERMS, forecast, rules
from autoparser.model import Grade, SourceError
from autoparser.profiles import grade_signature
from autoparser.store import Database
from autoparser.wiki_reference import reference_sections


class CourseRulesTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(101, '262-1')
        self.db.set_sheet_preferences(101, fio='Owner Demo')
        self.user = self.db.user(101)
        self.sources = load_sources(Path('autoparser/pad_sources.json'))

    def forecast(self, course, term=None, target=None, scores=None, **kwargs):
        return forecast(self.db, self.sources, self.user, 101, course, term, target, scores, **kwargs)

    def save(self, section_id, grades):
        sheet = next(s for s in self.sources.grade_sheets if s.id == section_id)
        self.db.save_grades(sheet.id, 101, grade_signature(sheet), '', None, sheet.course, grades, automatic=True)

    def test_all_six_courses_have_revision_links_and_period_selection(self):
        for course in TERMS:
            with self.subTest(course=course):
                result = rules(self.db, course, policy_path='')
                self.assertIn('oldid=', result['sources'][0]['url'])
                self.assertEqual(result['freshness'], 'archived')
                self.assertEqual(result['status'], 'ok' if len(TERMS[course]) == 1 else 'choose_term')

    def test_changed_rules_keep_current_reference_and_disable_stored_formula(self):
        url = wiki_url('cpp', WIKI_ORIGIN)
        self.db.save_wiki_reference('cpp', [dict(title='Grading system / Formula', text='new weights', url=url)], url, None)
        result = self.forecast('cpp', target=4)
        self.assertEqual(result['status'], 'rule_changed')
        self.assertEqual(result['rules'], ['new weights'])
        self.assertNotIn('maximum', result)

    def test_local_copies_match_compiled_rules_if_present(self):
        directory = Path('.test-data')
        if not all((directory / (c + '.html')).is_file() for c in TERMS):
            self.skipTest('Original Wiki snapshot set is not installed')
        for course in TERMS:
            with self.subTest(course=course):
                url = wiki_url(course, WIKI_ORIGIN)
                sections, copied = reference_sections((directory / (course + '.html')).read_text(encoding='utf-8'), url)
                self.db.save_wiki_reference(course, sections, url, copied)
                self.assertEqual(rules(self.db, course)['freshness'], 'matched')
                self.db.fail_wiki_reference(course)
                self.assertEqual(rules(self.db, course)['freshness'], 'stale')

    def test_cpp_uses_aggregate_only_when_available_and_keeps_what_if_separate(self):
        self.save('cpp--general', [Grade('q', 'CW1', '0'), Grade('r', 'CW2', '8'), Grade('k', 'Lab1', '9')])
        result = self.forecast('cpp', target='7.5', scores={'exam': '10'})
        self.assertEqual((result['minimum'], result['maximum']), ('3.8', '8.8'))
        self.assertEqual(result['target_status'], 'possible')
        self.assertIn('lab', result['missing'])
        self.assertEqual(result['comparisons'][0]['count'], 2)
        self.assertNotIn('probability', result)
        self.assertIn('exam', self.forecast('cpp')['missing'])
        self.db.source_error('cpp--general', 'HTTP 503', 101)
        self.assertEqual(self.forecast('cpp')['comparisons'], [])

    def test_attendance_boundary_and_real_valued_controls(self):
        args = dict(hw=7, oral=7, written=7, quiz=7, exam=6)
        self.assertEqual(self.forecast('linear', SEM1, scores={**args, 'attendance': 66})['maximum'], '7')
        self.assertEqual(self.forecast('linear', SEM1, scores={**args, 'attendance': 65})['minimum'], '6')
        result = self.forecast('linear', SEM1, target=7, scores=args)
        self.assertEqual((result['minimum'], result['maximum']), ('6', '7'))
        self.assertEqual(result['sufficient']['score'], '66')

    def test_discrete_rounds_only_at_final_and_exact_target_can_be_unproved(self):
        scores = dict(hw_a=0, exam1=1, hw_b=0, test_b=0, colloq=0, bonus=0, exam2=1)
        self.assertEqual(self.forecast('discrete', FINAL, scores=scores)['minimum'], '0')
        result = self.forecast('discrete', MOD1, 6, exact=True)
        self.assertIn(result['target_status'], ('undetermined', 'possible'))
        self.assertEqual(self.forecast('discrete', MOD1, 6, {'hw_a': 0, 'exam1': 0})['target_status'], 'unreachable')

    def test_multiple_unknowns_return_verified_alternatives_for_target_six(self):
        result = self.forecast('cpp', target=6, scores=dict(exam=8, cw1=6, cw2=6, colloc=7))
        self.assertEqual(len(result['examples']), 2)
        self.assertEqual(result['baseline'], {'minimum': '0', 'maximum': '10'})
        self.assertEqual(len(result['changes']), 4)
        for example in result['examples']:
            scores = {**example['scores'], 'exam': 8, 'cw1': 6, 'cw2': 6, 'colloc': 7}
            calculated = self.forecast('cpp', scores=scores)['minimum']
            self.assertEqual(calculated, example['result'])
            self.assertGreaterEqual(float(calculated), 6)

    def test_english_rounding_and_calculus_nonlinear_quiz(self):
        self.assertEqual(self.forecast('english', SEM2, scores=dict(classwork=7, hw=7, tests=7, exam=6))['minimum'], '6')
        self.assertEqual(self.forecast('english', FINAL, scores=dict(sem1=6, sem2=7))['minimum'], '7')
        self.assertEqual(self.forecast('calculus', SEM1, scores=dict(mid=10, colloq=9, quiz=8, hw=4,
                                                                  exam=8, bonus=0))['minimum'], '8')
        self.assertEqual(self.forecast('calculus', FINAL)['status'], 'missing_inputs')

    def test_economics_final_requires_published_thresholds_or_observed_grade(self):
        self.assertEqual(self.forecast('economics', FINAL, 6)['status'], 'unavailable')
        self.assertEqual(self.forecast('economics', M1)['scale'], '100')
        self.assertEqual(self.forecast('economics', M2, 90, dict(m1=86, bonus=4))['target_status'], 'guaranteed')
        self.save('economics--final', [Grade('course-grade', 'Итоговая оценка', '8')])
        answer = self.forecast('economics', FINAL, 6)
        self.assertEqual((answer['minimum'], answer['target_status']), ('8', 'guaranteed'))

    def test_operator_policy_blocking_rounding_exact_and_unknowns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'rules.json'
            path.write_text(json.dumps({'course': 'custom', 'term': 'Год', 'confirmed': True,
                                       'source': 'https://example.test/course', 'blocked_cap': 3, 'rounding': 'half_up',
                                       'components': [{'id': 'a', 'weight': '0.5'},
                                                      {'id': 'b', 'weight': '0.5', 'step': 2, 'minimum': 4}]}))
            def ask(target, scores, **kw):
                return self.forecast('custom', 'Год', target, scores, policy_path=path, **kw)
            self.assertEqual(ask(7, {'a': 9})['required'], {'component': 'b', 'score': '4'})
            self.assertEqual(ask('6.5', {'a': 9}, exact=True)['target_status'], 'unreachable')
            result = ask(4, {'a': 10, 'b': 2})
            self.assertEqual((result['maximum'], result['blocked_by']), ('3', ['b']))
            with self.assertRaises(SourceError):
                ask(4, {'b': 5})
