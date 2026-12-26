from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from autoparser.config import GradeSheet, Sources
from autoparser.model import Assignment, Grade, PersonalTask, SourceError
from autoparser.profiles import grade_signature
from autoparser.store import Database
from autoparser.workspace import Desk


OWNER = 101
OTHER = 102
URL = 'https://example.test/private'
FIRST = '2026-10-10T13:00:00+00:00'
SECOND = '2026-10-11T13:00:00+00:00'
THIRD = '2026-10-12T13:00:00+00:00'


class ChangeLogTests(TestCase):
    def setUp(self):
        self.database = Database(':memory:')
        self.addCleanup(self.database.close)
        self.database.set_group(OWNER, '262-1')
        self.database.set_group(OTHER, '263-2')
        self.desk = Desk(self.database, OWNER)
        self.sheet = GradeSheet('scores', 'sample', 'Grades!A:D', course='cpp',
                                audience='262', student_full_name=True)
        self.sources = Sources(grade_sheets=(self.sheet,))

    def events(self, category='all', offset=0):
        return self.desk.changes(self.sources, OWNER, category, offset)['events']

    def check_renames(self, save):
        first, later = '2027-01-15', '2027-01-18T17:00+03:00'
        save('Исходное задание', first)
        self.assertEqual(self.events('task'), [])
        identity = self.database.academic.items(OWNER)[0]['id']
        save('Изменилось название', first)
        save('Изменилось название', first)
        title, = self.events('task')
        self.assertEqual(title['field'], 'title')
        self.assertEqual((title['previous'], title['current']), ('Исходное задание', 'Изменилось название'))
        self.assertEqual(title['title'], 'Изменилось название')
        self.assertEqual(title['item_id'], identity)
        self.assertNotIn('url', title)
        self.assertNotIn('source', title)
        self.assertEqual(self.events('grade'), [])
        save('Новое имя и срок', later)
        save('Новое имя и срок', later)
        due, rename, old = self.events('task')
        self.assertEqual(title, old)
        self.assertEqual((rename['field'], rename['previous'], rename['current']),
                         ('title', 'Изменилось название', 'Новое имя и срок'))
        self.assertEqual((due['field'], due['previous'], due['current']), ('deadline', first, later))
        self.assertEqual({e['item_id'] for e in (due, rename, old)}, {identity})
        self.assertEqual({e['title'] for e in (due, rename)}, {'Новое имя и срок'})
        save('Новое имя и срок', None)
        removed, *rest = self.events()
        self.assertEqual(rest, [due, rename, old])
        self.assertEqual((removed['field'], removed['previous'], removed['current']), ('deadline', later, None))

    def test_shared_title_and_deadline_updates_follow_audience_and_revocation(self):
        def save(title, deadline):
            self.database.save_assignments('wiki:cpp', [
                Assignment('cpp', 'a', '262', title, deadline, URL),
                Assignment('cpp', 'secret', '263', 'Другой поток ' + title, deadline, URL),
            ])
        self.check_renames(save)
        self.assertEqual({e['course'] for e in self.events()}, {'cpp'})
        self.assertNotIn('Другой поток', repr(self.events()))
        self.database.set_group(OWNER, '263-2')
        self.assertEqual(self.events(), [])
        self.database.set_group(OWNER, '262-2')
        self.assertEqual(len(self.events()), 4)
        self.database.shared_assignment_error('wiki:cpp', 'revoked', revoked=True)
        self.assertEqual(self.events(), [])

    def test_personal_title_and_deadline_updates_are_visible_only_to_owner(self):
        for uid in (OWNER, OTHER):
            self.database.set_sheet_preferences(uid, mode='manual')
            self.database.add_manual_sheet(uid, 'user-tasks', 'assignments',
                                           dict(id='user-tasks', spreadsheet='sample', range='Tasks!A:D'))
            self.database.set_notifications(uid, False)

        def save(title, deadline):
            for uid in (OWNER, OTHER):
                task = PersonalTask('same-key', title if uid == OWNER else 'Чужое ' + title, deadline, URL)
                self.database.save_personal_tasks(self.database.user(uid), 'user-tasks', 'C++', [task])
        self.check_renames(save)
        self.assertNotIn('Чужое', repr(self.events()))
        self.database.remove_manual_sheet(OWNER, 'user-tasks')
        self.assertEqual(self.events(), [])
        other = Desk(self.database, OTHER).changes(self.sources, OTHER, 'task', 0)
        self.assertEqual(len(other['events']), 4)

    def test_removed_task_is_no_longer_a_link_and_new_task_is_not_a_rename(self):
        self.database.save_assignments('wiki:cpp', [])
        task = Assignment('cpp', 'key', '*', 'Задача', None, URL)
        self.database.save_assignments('wiki:cpp', [task])
        new, = self.events()
        self.assertEqual((new['field'], new['previous'], new['current']), ('assignment', None, task.title))
        self.database.save_assignments('wiki:cpp', [])
        self.assertEqual(self.events(), [])

    def test_changes_include_both_requirements_without_raw_evidence_or_body(self):
        with self.database.connection:
            self.database.academic.apply(OWNER, 'item', dict(title='Отчёт', subject='C++',
                                         requirements='Версия 1'), 'Приватная переписка')
        item = self.database.academic.get(OWNER, 'item')
        with self.database.connection:
            self.database.academic.apply(OWNER, 'proposal', dict(requirements='Версия 2\nС примерами'),
                                         'Приватная переписка', item)
        changed, original = self.events('task')
        self.assertEqual((changed['field'], changed['previous'], changed['current']),
                         ('requirements', 'Версия 1', 'Версия 2\nС примерами'))
        self.assertEqual(changed['item_id'], original['item_id'])
        self.assertNotIn('Приватная переписка', repr(self.events()))

    def test_grade_history_is_rechecked_against_profile_identity_and_access(self):
        self.database.set_sheet_preferences(OWNER, fio='Student Demo')
        user = self.database.user(OWNER)

        def save(value):
            self.database.save_grades(self.sheet.id, OWNER, grade_signature(self.sheet), '', None, 'cpp',
                                      [Grade('q', 'CW1', value)], automatic=True)
        save('0')
        save('8')
        changed, = self.events('grade')
        self.assertEqual(changed['field'], 'grade')
        self.assertIn('0', changed['previous'])
        self.assertIn('8', changed['current'])
        self.assertEqual(self.events('task'), [])
        wrong = Sources(grade_sheets=(replace(self.sheet, range='Other!A:D'),))
        self.assertEqual(self.desk.changes(wrong, OWNER, 'all', 0)['events'], [])
        self.assertEqual(self.desk.changes(self.sources, None, 'all', 0)['events'], [])
        self.database.grade_source_error(user, self.sheet.id, 'temporary', drop=False)
        self.assertEqual(self.events(), [])
        save('8')
        self.assertEqual(self.events('grade'), [changed])
        self.database.grade_source_error(user, self.sheet.id, 'revoked', drop=True)
        self.assertEqual(self.events(), [])
        save('8')
        self.assertEqual(self.events(), [])
        save('9')
        self.assertEqual(len(self.events()), 1)
        self.database.set_group(OWNER, '263')
        self.assertEqual(self.events(), [])

    def test_material_appears_at_first_successful_index_only_and_rechecks_visibility(self):
        study = self.database.study
        key = study.register(0, 'wiki', 'cpp', 'Учебник', URL, audiences='262,264')
        other = study.register(OTHER, 'user', 'cpp', 'Чужой учебник', URL)
        self.assertEqual(self.events('material'), [])
        with patch('autoparser.study_data.stamp', return_value=FIRST):
            study.index(other, [('doc', 1, 'Чужая страница')])
            study.index(key, [('doc', 1, 'Конфиденциальная страница')])
        publication, = self.events('material')
        self.assertEqual(publication, dict(id=key, kind='document', field='material', title='Учебник',
                                           course='cpp', observed_at=FIRST))
        with patch('autoparser.study_data.stamp', return_value=SECOND):
            study.index(key, [('doc', 1, 'Вторая версия')])
        self.assertEqual(self.events(), [publication])
        self.assertEqual(study.document(OWNER, key)['checked'], SECOND)
        self.database.set_group(OWNER, '263')
        self.assertEqual(self.events(), [])
        self.database.set_group(OWNER, '264')
        self.assertEqual(self.events(), [publication])
        study.file_error(key, 'offline')
        self.assertEqual(self.events(), [])
        with patch('autoparser.study_data.stamp', return_value=SECOND):
            study.index(key, [('doc', 1, 'Повтор индексации')])
        self.assertEqual(self.events(), [publication])
        study.file_error(key, 'revoked', revoked=True)
        self.assertEqual(self.events(), [])
        with patch('autoparser.study_data.stamp', return_value=THIRD):
            study.index(key, [('doc', 1, 'После восстановления доступа')])
        self.assertEqual(self.events(), [{**publication, 'observed_at': THIRD}])
        study.reconcile(0, 'wiki', 'cpp', [])
        self.assertEqual(self.events(), [])

    def test_personal_materials_and_same_second_pagination(self):
        with patch('autoparser.academic.stamp', return_value=FIRST):
            material = self.database.academic.save_material(OWNER, 'Конспект', 'C++', 'Приватные заметки', 1, URL)
            self.database.academic.save_material(OWNER, 'Конспект', 'C++', 'Приватные заметки', 1, URL)
            self.database.academic.save_material(OTHER, 'Чужой', 'C++', 'Доступ закрыт', 1, URL)
            with self.database.connection:
                for i in range(43):
                    self.database.academic.apply(OWNER, str(i), dict(title=f'Задача {i}', subject='C++'), '')
        first = self.desk.changes(self.sources, OWNER, 'all', 0)
        self.assertEqual((len(first['events']), first['next']), (40, 40))
        last = self.desk.changes(self.sources, OWNER, 'all', first['next'])
        self.assertIsNone(last['next'])
        combined = first['events'] + last['events']
        self.assertEqual(len(combined), 44)
        self.assertEqual([e['title'] for e in combined[:-1]], [f'Задача {i}' for i in reversed(range(43))])
        self.assertEqual(combined[-1]['id'], material)
        self.assertEqual(self.events('material'), [combined[-1]])
        self.assertNotIn('Приватные заметки', repr(combined))
        self.assertEqual(self.events('task', 40), last['events'][:-1])
        with self.assertRaises(SourceError):
            self.events('private')
