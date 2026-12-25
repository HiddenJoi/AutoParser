import unittest
from pathlib import Path

from autoparser.catalog import GROUPS
from autoparser.config import AssignmentSheet, GradeSheet, Metric, load_sources
from autoparser.model import SourceError, parse_deadline
from autoparser.sheets import identity_key, parse_assignments, parse_grades
from autoparser.wiki import parse_wiki

WIKI = 'https://wiki.cs.hse.ru/example'
GROUP_HEADERS = ''.join(f'<th>{group}</th>' for group in GROUPS)


class WikiTests(unittest.TestCase):
    def test_discrete_group_deadlines(self):
        html = f'''<h3><span class="mw-headline" id="Assignment_deadlines">Assignment deadlines</span></h3>
        <table><tr><th rowspan="2">Home problem set</th><th colspan="7">Deadline</th></tr>
        <tr>{GROUP_HEADERS}</tr>
        <tr><td><a href="https://example.org/hw">HW2b</a></td>
        <td></td><td>Nov 28</td><td>Dec 1</td><td></td><td></td><td></td><td></td></tr></table>
        <ul><li id="t-permalink"><a href="/index.php?title=DM&amp;oldid=123">Revision</a></li></ul>'''
        tasks, revision = parse_wiki('discrete', html, WIKI)
        self.assertEqual(revision, 123)
        by_group = {task.audience: task for task in tasks}
        self.assertIsNone(by_group['261'].deadline)
        self.assertEqual(by_group['262'].deadline, '2026-11-28')
        self.assertEqual(by_group['263'].deadline, '2026-12-01')
        self.assertEqual(by_group['262'].url, 'https://example.org/hw')

    def test_linear_skips_empty_layout_table_and_seminar_links(self):
        html = f'''<h2><span id="Homework">Homework</span></h2><table class="wikitable"></table>
        <table><tr>{GROUP_HEADERS}</tr><tr>
        <th><a href="/hw261">HW_10</a> (25.11.26)<br><a href="/notes">Seminar_10 Notes</a></th>
        <th><a href="/hw262">HW_10</a> (26.11.26)</th><th>[ HW_10] (??.11.26)</th>
        <th>[ HW_10]</th><th>[ HW_10]</th><th>[ HW_10]</th><th>[ HW_10]</th>
        </tr></table>'''
        tasks, _ = parse_wiki('linear', html, WIKI)
        self.assertEqual([task.deadline for task in tasks[:3]], ['2026-11-25', '2026-11-26', None])
        self.assertEqual(tasks[0].url, 'https://wiki.cs.hse.ru/hw261')

    def test_cpp_keeps_local_time_and_ignores_template_rows(self):
        html = '''<h2 id="Contests">Contests</h2><table>
        <tr><th>Contest</th><th>Deadline</th></tr>
        <tr><td><a href="https://example.org/contest/1">Contest 1</a></td><td>10.09.2026 23:59</td></tr>
        <tr><td>Contesta Nety</td><td>XX.XX.2026 23:59</td></tr></table>
        <h2 id="Labs">Labs</h2><table><tr><th>Lab</th><th>Deadline</th></tr>
        <tr><td><a href="/lab">Lab 3</a></td><td>02.11.2026 23:59</td></tr>
        <tr><td>[ Lab 666]</td><td>XX.XX.2026 23:59</td></tr></table>'''
        tasks, _ = parse_wiki('cpp', html, WIKI)
        self.assertEqual([task.key for task in tasks], ['contest1', 'lab3'])
        self.assertEqual(tasks[0].deadline, '2026-09-10T23:59+03:00')

    def test_bad_wiki_table_does_not_look_empty(self):
        with self.assertRaises(SourceError):
            parse_wiki('linear', '<h2>Homework</h2><table><tr><td>unexpected</td></tr></table>', WIKI)


class SheetTests(unittest.TestCase):
    def test_assignment_headers_and_dates(self):
        sheet = AssignmentSheet('dates', 'test-id', 'ДЗ!A1:F100')
        rows = [list(sheet.columns.values()), ['Sheet-HW 12', 'calculus', '262-1', 'Задание 12', '01.12.2026', '']]
        task, = parse_assignments(rows, sheet)
        self.assertEqual((task.key, task.audience, task.deadline), ('sheet-hw12', '262-1', '2026-12-01'))
        self.assertEqual(task.url, sheet.url)
        self.assertEqual(parse_deadline('Jan 17'), '2027-01-17')
        self.assertIsNone(parse_deadline('??.11.26'))
        with self.assertRaises(SourceError):
            parse_assignments(rows + rows[1:], sheet)

    def test_grades_allow_zero_and_reject_ambiguous_rows(self):
        sheet = GradeSheet('scores', 'test-id', 'Results!A1:F100', course='discrete',
                           student_column='Student', group_column='Group', metrics=(
                               Metric('hw1', 'HW1', column='Score', maximum='10', status_column='State'),
                               Metric('hw2', 'HW2', column='Empty'),
                           ))
        rows = [['Student', 'Group', 'Score', 'State', 'Empty'],
                ['demo-a', '262', '0', 'Проверено', ''], ['demo-a', '261', '8', '', '']]
        grade, = parse_grades(rows, sheet, identity_key('Demo-A'), '262-1')
        self.assertEqual((grade.value, grade.maximum, grade.status), ('0', '10', 'Проверено'))
        with self.assertRaisesRegex(SourceError, 'неоднозначна'):
            parse_grades(rows + [rows[1]], sheet, identity_key('demo-a'), '262-1')

    def test_observed_workbook_handles_separate_ranges_and_repeated_date_headers(self):
        sources = load_sources(Path('config/observed-262-1.example.json'))
        sheets = {sheet.id: sheet for sheet in sources.grade_sheets}
        self.assertEqual(set(sheets), {'english-262-1--tests', 'economics--attendance', 'economics--final'})
        self.assertEqual(sheets['economics--attendance'].spreadsheet, sheets['economics--final'].spreadsheet)
        self.assertNotEqual(sheets['economics--attendance'].range, sheets['economics--final'].range)
        tests = sheets['english-262-1--tests']
        self.assertEqual(tests.profile, 'english-262-1')
        # Anonymized values with the same header rows, footer and duplicated test dates as the real sheet.
        rows = [[] for _ in range(29)]
        rows[7] = ['', '', 'Date -->', '', '', 'Modules 1-2', '', '', '', '5/11/26', '5/11/26']
        rows[9] = ['№', 'Student', '', 'Group', '', 'points', '%', 'R(%)', 'Grade', '', 'points', 'Grade']
        rows[10] = ['1', 'demo-a', '', '262-1', '', '7', '', '', '4', '0', '7']
        rows[11] = ['2', 'demo-b', '', '262-1', '', '12', '', '', '6', '6', '6']
        rows[27] = ['', '', '', '', '', '20', '', '', '', '10', '10']
        rows[28] = ['', '', '', '', '', '', '', '', '', 'Vocabulary', 'Grammar']
        grades = parse_grades(rows, tests, identity_key('demo-a'), '262-1')
        self.assertEqual([(grade.value, grade.maximum) for grade in grades], [('7', '20'), ('4', None), ('0', '10'), ('7', '10')])
        self.assertEqual([grade.title for grade in grades[-2:]], ['5/11/26 · Vocabulary', '5/11/26 · Grammar'])
        self.assertNotEqual(grades[-2].key, grades[-1].key)
        rows[9][3] = 'Another header'
        with self.assertRaises(SourceError):
            parse_grades(rows, tests, identity_key('demo-a'), '262-1')

    def test_group_in_first_row_applies_to_whole_block_and_allows_row_override(self):
        sources = load_sources(Path('autoparser/pad_sources.json'))
        sheet = next(sheet for sheet in sources.grade_sheets if sheet.id == 'discrete--hw-2b')
        rows = [[], [], ['', 'Student', 'Effective Group', '', '', '', '', '', '', '', 'Score'],
                ['261', 'demo-first'], ['', 'demo-shared', '', '', '', '', '', '', '', '', '8'],
                ['262', 'demo-second'], ['', 'demo-shared', '', '', '', '', '', '', '', '', '0'],
                ['', 'demo-moved', '263', '', '', '', '', '', '', '', '9'],
                ['263', 'demo-third'], ['', 'demo-shared', '', '', '', '', '', '', '', '', '10']]
        self.assertEqual(parse_grades(rows, sheet, identity_key('demo-shared'), '262-1')[0].value, '0')
        with self.assertRaisesRegex(SourceError, 'неоднозначна'):
            parse_grades(rows, sheet, identity_key('demo-moved'), '262-1')
        self.assertEqual(parse_grades(rows, sheet, identity_key('demo-moved'), '263')[0].value, '9')
