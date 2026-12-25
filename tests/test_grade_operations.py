from dataclasses import replace
import unittest

from autoparser.config import GradeSheet, Metric, Sources
from autoparser.grade_questions import grade_operation
from autoparser.model import Grade
from autoparser.profiles import grade_signature
from autoparser.store import Database


class GradeOperationTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.owner = 101
        self.other = 102
        for uid in (self.owner, self.other):
            self.db.set_group(uid, '262')
            self.db.set_sheet_preferences(uid, fio='Fixture')
        self.cpp = GradeSheet('pr', 'course-book', 'Grades!A:B', course='cpp', student_full_name=True,
                              section='Семестр 1', metrics=(Metric('cw', 'Практикум', column='B'),))
        self.math = GradeSheet('qz', 'calculus-book', 'Grades!A:B', course='calculus', student_full_name=True,
                               section='Семестр 1', metrics=(Metric('q', 'Квиз', column='B'),))
        self.sources = Sources(grade_sheets=(self.cpp, self.math))

    def save(self, sheet, value, maximum='10', uid=None):
        metric, = sheet.metrics
        self.db.save_grades(sheet.id, self.owner if uid is None else uid, grade_signature(sheet), '', None,
                            sheet.course, [Grade(metric.id, metric.title, value, maximum)],
                            sheet.section, automatic=True)

    def ask(self, query, *courses):
        return grade_operation(self.db, self.sources, self.db.user(self.owner), self.owner, query, list(courses))

    def test_history_rereads_updates_and_respects_source_and_owner(self):
        self.save(self.cpp, '1')
        self.save(self.cpp, '4')
        self.save(self.cpp, 'PRIVATE_1', uid=self.other)
        self.save(self.cpp, 'PRIVATE_2', uid=self.other)
        query = 'как изменилась моя оценка за практикум по c++?'
        first, refs = self.ask(query, 'cpp')
        self.assertIn('было 1/10, стало 4/10', first)
        self.assertTrue(refs)
        self.assertNotIn('PRIVATE', first)
        self.save(self.cpp, '0')
        self.assertIn('было 4/10, стало 0/10', self.ask(query, 'cpp')[0])
        self.sources = Sources(grade_sheets=(replace(self.cpp, spreadsheet='reassigned'), self.math))
        self.assertNotIn('/10', self.ask(query, 'cpp')[0])
        self.sources = Sources(grade_sheets=(self.cpp,))
        with self.db.connection as db:
            db.execute("UPDATE source_status SET access_kind='unknown' WHERE user_id=? AND source=?",
                       (self.owner, self.cpp.id))
        self.assertNotIn('/10', self.ask(query, 'cpp')[0])

    def test_gap_uses_explicit_scale_and_zero_is_a_score(self):
        self.save(self.cpp, '0', '12')
        text, refs = self.ask('сколько баллов до максимума за практикум?', 'cpp')
        self.assertIn('не хватает 12', text)
        self.assertTrue(refs)
        self.save(self.cpp, '3,5', '12')
        self.assertIn('не хватает 8.5', self.ask('сколько баллов до максимума за практикум?', 'cpp')[0])
        self.save(self.cpp, '8', None)
        self.assertNotIn('не хватает', self.ask('сколько баллов до максимума за практикум?', 'cpp')[0])
        self.save(self.cpp, '12', '10')
        self.assertNotIn('не хватает -2', self.ask('сколько баллов до максимума за практикум?', 'cpp')[0])
        self.save(self.cpp, '40%', '100%')
        self.assertIn('60 п. п.', self.ask('сколько баллов до максимума за практикум?', 'cpp')[0])
        self.save(self.cpp, '50%', '10')
        self.assertNotIn('не хватает', self.ask('сколько баллов до максимума за практикум?', 'cpp')[0])

    def test_comparison_names_operands_criterion_and_missing_course(self):
        query = 'где ниже балл: в практикуме по c++ или в квизе по матану?'
        self.save(self.cpp, '2')
        text, refs = self.ask(query, 'cpp', 'calculus')
        self.assertIn('Calculus', text)
        self.assertNotIn('Ниже оценка', text)
        self.save(self.math, '7')
        text, refs = self.ask(query, 'cpp', 'calculus')
        self.assertIn('Ниже оценка у «C++', text)
        self.assertIn('2/10', text)
        self.assertIn('7/10', text)
        self.assertEqual(len(refs), 2)
        self.save(self.math, '2')
        self.assertIn('Одинаковый', self.ask(query, 'cpp', 'calculus')[0])
        self.db.grade_source_error(self.db.user(self.owner), self.math.id, 'sync unavailable', drop=False)
        stale, refs = self.ask(query, 'cpp', 'calculus')
        self.assertIn('Квиз', stale)
        self.assertNotIn('Ниже оценка', stale)

    def test_mixed_scales_are_not_ranked(self):
        self.save(self.cpp, '5', '10')
        self.save(self.math, '6', '20')
        text, refs = self.ask('какой балл ниже: практика по c++ или квиз по матану?', 'cpp', 'calculus')
        self.assertIn('Шкалы оценок различаются', text)
        self.assertNotIn('Ниже оценка', text)


if __name__ == '__main__':
    unittest.main()
