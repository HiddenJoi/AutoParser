import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from autoparser.assistant_lookup import local_answer
from autoparser.assistant_tools import StudyTools
from autoparser.catalog import CATALOG
from autoparser.model import MOSCOW
from autoparser.store import Database


class PeriodTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_group(101, '262')
        # 00:30 Moscow on Monday is still Sunday in UTC.
        self.enterContext(patch('autoparser.assistant_lookup.now_moscow',
                                return_value=datetime(2026, 11, 30, 0, 30, tzinfo=MOSCOW)))

    def ask(self, question):
        return local_answer(self.db, None, 101, 101, question, None)

    def reader(self, question, detailed=False):
        return StudyTools(self.db, None, 101, 101, ['cpp'], detailed, None, question=question)

    def event(self, title, course, at, field='assignment'):
        with self.db.connection as conn:
            self.db.academic.record(101, 'grade' if field == 'grade' else 'manual', 'src',
                                    None, title, field, 'old', 'new', course=course)
            conn.execute('UPDATE academic_changes SET observed_at=? WHERE id=last_insert_rowid()', (at,))

    def test_history_filters_course_time_and_access_before_limit(self):
        question = 'Что изменилось по C++ сегодня?'
        self.event('Воскресный семинар', 'cpp', '2026-11-29T20:59:59+00:00')
        self.event('Ночная лабораторная', 'cpp', '2026-11-29T21:00:00+00:00')
        self.event('Практикум', 'cpp', '2026-11-29T21:01:00+00:00', 'grade')
        for _ in range(160):
            self.event('Матан', 'calculus', '2026-11-29T21:02:00+00:00')
        self.assertEqual(self.ask(question)[0].splitlines(),
                         ['Практикум · old → new', 'Ночная лабораторная · old → new'])
        self.assertEqual([r['title'] for r in self.reader(question).changes()], ['Ночная лабораторная'])
        self.assertEqual([r['title'] for r in self.reader(question, True).changes(days=7)],
                         ['Практикум', 'Ночная лабораторная'])
        self.assertIn('Воскресный семинар', self.ask('Что изменилось вчера по C++?')[0])
        self.assertNotIn('Воскресный семинар', self.ask('Что изменилось на этой неделе по C++?')[0])
        with self.db.connection as conn:
            self.db.academic.apply(101, 't', {'title': 'Вторник', 'subject': 'C++', 'deadline': '2026-12-01'}, '')
            conn.execute("UPDATE academic_changes SET observed_at='2026-11-29T21:04:00+00:00' WHERE item_id='t'")
        mixed = self.reader('Что изменилось вчера и какие задания сдавать завтра по C++?')
        self.assertEqual([r['title'] for r in mixed.changes()], ['Воскресный семинар'])
        self.assertEqual([r['title'] for r in mixed.assignments()], ['Вторник'])

    def test_deadlines_match_moscow_dates_and_calendar_week(self):
        with self.db.connection:
            for title, due in [('Вчерашнее', '2026-11-29'), ('Лабораторная', '2026-11-30'),
                               ('Воскресное', '2026-12-06'), ('Следующее', '2026-12-07'), ('Без срока', None)]:
                self.db.academic.apply(101, title, dict(title=title, subject='C++', deadline=due), 'Условие')
        self.assertEqual([r['title'] for r in self.ask('Дедлайны на сегодня по C++?')[1]], ['Лабораторная'])
        week = 'Какие задания по C++ на этой неделе?'
        self.assertEqual([r['title'] for r in self.ask(week)[1]], ['Лабораторная', 'Воскресное'])
        self.assertEqual([r['title'] for r in self.reader(week).assignments()], ['Лабораторная', 'Воскресное'])

    def test_materials_filter_subject_before_applying_the_result_limit(self):
        self.db.academic.save_material(101, 'Указатели', 'C++', 'Примеры указателей', None, '')
        for i in range(110):
            self.db.academic.save_material(101, f'Лекция {i}', 'Математический анализ', 'Указатели и интегралы', None, '')
        self.assertEqual([r['title'] for r in self.ask('Найди материал по указателям по C++')[1]], ['Указатели'])
        self.assertEqual([r['title'] for r in self.reader('').materials(query='указатели')], ['Указатели'])
        self.assertEqual(self.ask('Найди материал по интегралам по C++')[1], [])

    def test_old_database_maps_visible_cards_and_removed_grades(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = directory / 'data.sqlite'
        old = Database(path)
        try:
            old.set_group(101, '262')
            with old.connection as conn:
                old.academic.apply(101, 'id', {'title': 'Карточка', 'subject': 'C++'}, 'Историческая запись')
                old.academic.record(101, 'grade', 'sheet', None, CATALOG['cpp'][0] + ' · Практикум', 'grade', '5', None)
                old.academic.record(101, 'manual', 'src', 'gone', 'Архив', 'assignment', None, 'Архив')
                conn.execute('ALTER TABLE academic_changes DROP COLUMN course')
        finally:
            old.close()
        new = Database(path)
        self.addCleanup(new.close)
        self.assertEqual(len(new.academic.changes(101)), 3)
        self.assertEqual([r['title'] for r in new.academic.changes(101, courses=['cpp'])],
                         [CATALOG['cpp'][0] + ' · Практикум', 'Карточка'])
