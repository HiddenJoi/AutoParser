"""Shared and personal assignment snapshots on the Database transaction."""
import sqlite3
from dataclasses import astuple

from .academic import item_course, item_id, shared_item_id, version
from .catalog import CATALOG
from .model import Assignment, PersonalTask, SourceError, upcoming

# Direct callers predating access tracking supplied only a credential.
_UNSPECIFIED_ACCESS = object()


class AssignmentStore:
    def _drop_shared_assignment(self, source: str) -> None:
        db = self.connection
        db.execute('DELETE FROM assignments WHERE source = ?', (source,))
        db.execute('DELETE FROM source_status WHERE source = ? AND user_id = 0', (source,))
        for table in ('academic_changes', 'academic_entries', 'academic_proposals', 'academic_progress',
                      'schedule_event', 'focus_sessions'):
            db.execute(f"DELETE FROM {table} WHERE source = ? AND scope NOT IN ('personal', 'grade', 'manual')", (source,))
        db.execute("DELETE FROM outbox WHERE source=? AND (topic='assignment' OR topic LIKE 'study:due:%')", (source,))

    def _same_reader(self, reader_id, expected):
        current = self.user(reader_id) if reader_id else None
        fields = ('credential', 'google_sub', 'google_scopes')
        return all((current[field] if current else None) == (expected[field] if expected else None) for field in fields)

    def shared_assignment_error(self, source: str, message: str, revoked: bool, *, reader_id=None, reader=None) -> None:
        with self.connection as db:
            db.execute('BEGIN IMMEDIATE')
            if reader_id is not None and not self._same_reader(reader_id, reader):
                return
            status = self.source_status(source)
            if revoked and status:
                self._drop_shared_assignment(source)
            db.execute('''INSERT INTO source_status(source, user_id, error) VALUES (?, 0, ?)
                          ON CONFLICT(source, user_id) DO UPDATE SET error = excluded.error''', (source, message))

    def _clear_personal_source(self, user_id: int, source: str) -> None:
        db = self.connection
        self.academic.clear_source(user_id, source, 'personal')
        for table in ('schedule_event', 'focus_sessions'):
            db.execute(f"DELETE FROM {table} WHERE user_id = ? AND scope = 'personal' AND source = ?", (user_id, source))
        db.execute('DELETE FROM personal_tasks WHERE user_id = ? AND source = ?', (user_id, source))
        db.execute('DELETE FROM source_status WHERE user_id = ? AND source = ?', (user_id, source))
        db.execute('DELETE FROM outbox WHERE user_id = ? AND topic = ?', (user_id, f'personal:{source}'))
        db.execute("DELETE FROM outbox WHERE user_id=? AND source=? AND topic LIKE 'study:due:%'", (user_id, source))

    def personal_rows(self, user_id):
        rows = self.connection.execute('''
            SELECT t.* FROM personal_tasks t JOIN source_status s USING(user_id, source)
            WHERE t.user_id = ? AND s.access_kind != 'unknown' ORDER BY deadline IS NULL, deadline, label, key
        ''', (user_id,)).fetchall()
        return rows

    def personal_homework(self, user_id: int) -> list[sqlite3.Row]:
        rows = self.personal_rows(user_id)
        now = self._now()
        return [task for task in rows if upcoming(task['deadline'], now)]

    def personal_source_current(self, user: sqlite3.Row, source: str) -> bool:
        current = self.user(user['id'])
        if not current or any(current[field] != user[field] for field in ('credential', 'google_sub', 'google_scopes')):
            return False
        return current['sheet_mode'] == 'manual' and any(sheet['source'] == source for sheet in self.manual_sheets(user['id']))

    def save_personal_tasks(self, user: sqlite3.Row, source: str, label: str, tasks: list[PersonalTask],
                            *, access_owner=_UNSPECIFIED_ACCESS) -> None:
        user_id = user['id']
        if access_owner is _UNSPECIFIED_ACCESS:
            access_owner = user_id if user['credential'] else None
        with self.connection as db:
            db.execute('BEGIN IMMEDIATE')
            if not self.personal_source_current(user, source):
                return
            status = self.source_status(source, user_id)
            if status and status['access_kind'] == 'oauth' and access_owner is None:
                # A public re-read confirms the current rows, not earlier private history.
                self._clear_personal_source(user_id, source)
                status = None
            previous = {row['key']: row for row in db.execute(
                'SELECT key,title,deadline,url,label FROM personal_tasks WHERE user_id=? AND source=?', (user_id, source))}
            db.execute('DELETE FROM personal_tasks WHERE user_id = ? AND source = ?', (user_id, source))
            db.executemany('INSERT INTO personal_tasks VALUES (?, ?, ?, ?, ?, ?, ?)',
                           ((user_id, source, task.key, label, task.title, task.deadline, task.url) for task in tasks))
            if status and status['last_success'] and status['access_kind'] != 'unknown':
                course = item_course({'subject': label})
                notified = self.user(user_id)['notified']
                now = self._now()
                for task in tasks:
                    identity = item_id(user_id, 'personal', source, task.key)
                    prior = previous.get(task.key)
                    for field in (('title', 'deadline') if prior else ('assignment',)):
                        self.academic.record(user_id, 'personal', source, identity, task.title, field,
                                             prior[field] if prior else None, task.deadline if field == 'deadline' else task.title,
                                             task.url, course=course)
                    if notified and upcoming(task.deadline, now):
                        self._assignment_notice(user_id, f'personal:{source}', source, identity, label, vars(task), prior)
            self._mark_success(source, user_id, access_owner=access_owner)
            if status and status['access_kind'] == 'unknown':
                for item in self.academic.items(user_id):
                    if item['source'] == source and item['scope'] == 'personal':
                        if item['deadline']:
                            key = 'study:due:' + item_id(0, 'notice', item['id'], item['deadline'])
                            db.execute('UPDATE outbox SET source=?, item_id=? WHERE user_id=? AND topic=?',
                                       (source, item['id'], user_id, key))
                        db.execute('UPDATE academic_proposals SET target_version=? WHERE user_id=? AND target_id=? '
                                   'AND target_version=? AND decision IS NULL',
                                   (item['version'], user_id, item['id'], version(item)))

    def personal_source_error(self, user: sqlite3.Row, source: str, error: str, remove_snapshot: bool) -> None:
        with self.connection as db:
            db.execute('BEGIN IMMEDIATE')
            if not self.personal_source_current(user, source):
                return
            if remove_snapshot:
                self._clear_personal_source(user['id'], source)
            db.execute('INSERT INTO source_status(source, user_id, error) VALUES (?, ?, ?) '
                       'ON CONFLICT(source, user_id) DO UPDATE SET error = excluded.error', (source, user['id'], error))

    def effective_assignment_rows(self, audience: str, user_id: int | None = None) -> dict[tuple[str, str], sqlite3.Row]:
        rows = self.connection.execute('''
            SELECT a.source, a.course, a.key, a.audience, a.title, a.deadline, a.url FROM assignments a
            LEFT JOIN source_status s ON s.source = a.source AND s.user_id = 0
            WHERE a.audience IN ('*', ?, ?) AND s.access_kind != 'unknown' AND (? IS NULL OR s.access_owner IS NULL OR s.access_owner = ?)
            ORDER BY length(a.audience) DESC, a.source LIKE 'wiki:%', a.source
        ''', (audience, audience.split('-')[0], user_id, user_id))
        effective = {}
        for row in rows:
            effective.setdefault((row['course'], row['key']), row)
        return effective

    def _effective_assignments(self, audience: str, user_id: int | None = None) -> dict[tuple[str, str], Assignment]:
        return {key: Assignment(*tuple(row)[1:]) for key, row in self.effective_assignment_rows(audience, user_id).items()}

    def homework(self, audience: str, user_id: int | None = None) -> list[Assignment]:
        now = self._now()
        return sorted(
            (task for task in self._effective_assignments(audience, user_id).values() if upcoming(task.deadline, now)),
            key=lambda task: (task.deadline is None, task.deadline or '', task.course, task.key),
        )

    def save_assignments(self, source: str, tasks: list[Assignment], revision: int | None = None,
                         *, access_owner: int | None = None, reader_id=None, reader=None) -> None:
        with self.connection as db:
            db.execute('BEGIN IMMEDIATE')
            if reader_id is not None and not self._same_reader(reader_id, reader):
                return
            status = self.source_status(source)
            if status and status['revision'] is not None and revision is not None and revision < status['revision']:
                raise SourceError('Wiki вернула более старую версию страницы')
            if status and status['access_kind'] == 'oauth' and status['access_owner'] != access_owner:
                self._drop_shared_assignment(source)
                status = None
            users = db.execute('SELECT id, audience, notified FROM users WHERE audience IS NOT NULL').fetchall()
            before = {user['id']: self.effective_assignment_rows(user['audience'], user['id']) for user in users}
            db.execute('DELETE FROM assignments WHERE source = ?', (source,))
            try:
                db.executemany('INSERT INTO assignments VALUES (?, ?, ?, ?, ?, ?, ?)',
                               ((source, *astuple(task)) for task in tasks))
            except sqlite3.IntegrityError as exc:
                raise SourceError('Источник вернул повторяющиеся задания') from exc
            self._mark_success(source, 0, revision, access_owner=access_owner)
            if access_owner is not None:
                for table in ('academic_changes', 'academic_entries', 'academic_proposals', 'academic_progress',
                              'schedule_event', 'focus_sessions'):
                    db.execute(f"DELETE FROM {table} WHERE source = ? AND user_id != ? AND scope NOT IN ('personal', 'grade', 'manual')",
                               (source, access_owner))
                db.execute('DELETE FROM grade_links WHERE source=? AND user_id!=?', (source, access_owner))
                db.execute('DELETE FROM item_links WHERE (main_source=? OR child_source=?) AND user_id!=?',
                           (source, source, access_owner))
                if status and status['access_owner'] != access_owner:
                    db.execute("DELETE FROM outbox WHERE source=? AND user_id != ?", (source, access_owner))
            now = self._now()
            for user in users:
                group = user['audience']
                for key, task in self.effective_assignment_rows(group, user['id']).items():
                    previous = before[user['id']].get(key)
                    if previous and previous['source'] == source and access_owner not in (None, user['id']):
                        continue
                    identity = shared_item_id(user['id'], task)
                    if previous:
                        self.academic.record(user['id'], task['audience'], task['source'], identity, task['title'],
                                             'title', previous['title'], task['title'], task['url'], course=task['course'])
                    if (previous and previous['deadline'] != task['deadline']) or (
                            not previous and status and status['last_success']):
                        self.academic.record(user['id'], task['audience'], task['source'], identity, task['title'],
                                             'deadline' if previous else 'assignment',
                                             previous['deadline'] if previous else None,
                                             task['deadline'] if previous else task['title'], task['url'], course=task['course'])
                    if not (status and status['last_success'] and user['notified'] and upcoming(task['deadline'], now)):
                        continue
                    subject = CATALOG[task['course']][0]
                    self._assignment_notice(user['id'], 'assignment', task['source'], identity, subject, task, previous)
