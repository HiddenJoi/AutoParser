"""Grade snapshots, verified row matches and rankings for the shared Database connection."""
import json
import sqlite3

from . import performance_history
from .catalog import CATALOG
from .model import Grade


def grade_label(grade: Grade) -> str:
    parts = []
    if grade.value is not None:
        parts.append(grade.value if grade.maximum is None else f'{grade.value}/{grade.maximum}')
    if grade.status is not None:
        parts.append(grade.status)
    return ' · '.join(parts)


class GradeStore:
    def _clear_grades(self, user_id: int) -> None:
        db = self.connection
        performance_history.clear(db, user_id)
        db.execute('DELETE FROM overall_rankings WHERE user_id = ?', (user_id,))
        db.execute('DELETE FROM grades WHERE user_id = ?', (user_id,))
        db.execute("DELETE FROM academic_changes WHERE user_id = ? AND scope = 'grade'", (user_id,))
        db.execute("DELETE FROM source_status WHERE user_id = ? AND access_kind!='smartlms' "
                   "AND source NOT IN (SELECT source FROM manual_sheets WHERE user_id = ? AND kind = 'assignments')",
                   (user_id, user_id))
        db.execute("DELETE FROM outbox WHERE user_id = ? AND (topic = 'grade' OR topic LIKE 'grade:%')", (user_id,))

    def grade_targets(self, source: str, signature: str) -> list[sqlite3.Row]:
        return self.connection.execute('''
            SELECT users.id, credential, verified_audience, row_key
            FROM users JOIN grade_matches ON users.id = grade_matches.user_id
            WHERE source = ? AND signature = ? AND credential IS NOT NULL
        ''', (source, signature)).fetchall()

    def has_grade_match(self, source: str, signature: str, user_id: int) -> bool:
        return self.grade_match(source, signature, user_id) is not None

    def grade_match(self, source: str, signature: str, user_id: int) -> str | None:
        row = self.connection.execute('SELECT row_key FROM grade_matches WHERE source = ? AND signature = ? AND user_id = ?',
                                      (source, signature, user_id)).fetchone()
        return row['row_key'] if row else None

    def save_grades(self, source: str, user_id: int, signature: str, row_key: str, credential: bytes | None,
                    course: str, grades: list[Grade], section: str | None = None, *, user: sqlite3.Row | None = None,
                    automatic: bool = False, access_owner: int | None = None, google_identity: bool = True) -> None:
        with self.connection as db:
            db.execute('BEGIN IMMEDIATE')
            current = self.user(user_id)
            match = db.execute('SELECT 1 FROM grade_matches WHERE source = ? AND user_id = ? '
                               'AND signature = ? AND row_key = ?', (source, user_id, signature, row_key)).fetchone()
            if not (match or automatic) or current is None or current['credential'] != credential:
                return
            if user is not None and not self.grade_source_current(user, source):
                return
            status = self.source_status(source, user_id)
            if status and status['access_kind'] == 'oauth' and access_owner is None:
                self._clear_grade_source(user_id, source)
                status = None
            previous = {grade.key: grade for grade in self.read_grades(source, user_id)}
            db.execute('DELETE FROM grades WHERE source = ? AND user_id = ?', (source, user_id))
            db.executemany('INSERT INTO grades (source, user_id, key, title, value, maximum, status, ranking) '
                           'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                           ((source, user_id, grade.key, grade.title, grade.value, grade.maximum, grade.status,
                             json.dumps(grade.ranking) if grade.ranking else None) for grade in grades))
            if status and status['last_success'] and status['access_kind'] != 'unknown':
                removed = previous.keys() - {grade.key for grade in grades}
                for key in sorted(removed):
                    old = previous[key]
                    context = ' · '.join(filter(None, (CATALOG[course][0], section, old.title)))
                    self.academic.record(user_id, 'grade', source, None, context, 'grade', grade_label(old), None, course=course)
                    if current['notified']:
                        self._queue(user_id, f'grade:{source}', f'Снята оценка\n{context}\n{grade_label(old)} → пусто', source)
                for grade in grades:
                    old = previous.get(grade.key)
                    if old and grade_label(old) == grade_label(grade):
                        continue
                    context = ' · '.join(part for part in (CATALOG[course][0], section, grade.title) if part)
                    self.academic.record(user_id, 'grade', source, None, context, 'grade',
                                         grade_label(old) if old else None, grade_label(grade), course=course)
                    if not current['notified']:
                        continue
                    if grade.value is None:
                        title = 'Запись обновилась'
                    else:
                        title = 'Новая оценка' if old is None or old.value is None else 'Оценка обновилась'
                    self._queue(user_id, f'grade:{source}', f'{title}\n{context}\n{grade_label(grade)}', source)
            self._mark_success(source, user_id, access_owner=access_owner)
            db.execute('UPDATE source_status SET signature=?, google_identity=? WHERE source=? AND user_id=?',
                       (signature, google_identity, source, user_id))
            performance_history.record_grades(db, user_id, source, signature, grades, self._now().date())

    def grade_source_current(self, user: sqlite3.Row, source: str) -> bool:
        current = self.user(user['id'])
        fields = ('credential', 'google_sub', 'google_email', 'google_scopes', 'audience', 'verified_audience', 'fio', 'sheet_mode')
        if not current or any(current[field] != user[field] for field in fields):
            return False
        return not source.startswith('user-') or any(s['source'] == source for s in self.manual_sheets(user['id']))

    def _clear_grade_source(self, user_id: int, source: str) -> None:
        db = self.connection
        performance_history.clear(db, user_id, source)
        db.execute('DELETE FROM overall_rankings WHERE user_id=?', (user_id,))
        self.academic.clear_source(user_id, source, 'grade')
        db.execute('DELETE FROM grades WHERE user_id = ? AND source = ?', (user_id, source))
        db.execute('DELETE FROM source_status WHERE user_id = ? AND source = ?', (user_id, source))
        db.execute('DELETE FROM outbox WHERE user_id = ? AND topic = ?', (user_id, f'grade:{source}'))

    def grade_source_error(self, user: sqlite3.Row, source: str, error: str, drop: bool) -> None:
        with self.connection as db:
            db.execute('BEGIN IMMEDIATE')
            if not self.grade_source_current(user, source):
                return
            if drop:
                self._clear_grade_source(user['id'], source)
            db.execute('INSERT INTO source_status(source, user_id, error) VALUES (?, ?, ?) '
                       'ON CONFLICT(source, user_id) DO UPDATE SET error = excluded.error', (source, user['id'], error))

    def read_grades(self, source: str, user_id: int) -> list[Grade]:
        status = self.source_status(source, user_id)
        if status and status['access_kind'] == 'unknown':
            return []
        rows = self.connection.execute('SELECT key, title, value, maximum, status, ranking FROM grades '
                                       'WHERE source = ? AND user_id = ? ORDER BY rowid', (source, user_id))
        return [Grade(row['key'], row['title'], row['value'], row['maximum'], row['status'],
                      json.loads(row['ranking']) if row['ranking'] else None) for row in rows]

    def save_overall_ranking(self, user, result: dict, sources: set[str]) -> None:
        with self.connection as db:
            db.execute('BEGIN IMMEDIATE')
            if not sources or not all(self.grade_source_current(user, source) for source in sources):
                return
            db.execute('INSERT OR REPLACE INTO overall_rankings VALUES (?, ?)',
                       (user['id'], json.dumps(result)))
            performance_history.record_ranking(db, user['id'], result, self._now().date())

    def read_overall_ranking(self, user_id: int) -> dict:
        row = self.connection.execute('SELECT result FROM overall_rankings WHERE user_id = ?', (user_id,)).fetchone()
        return json.loads(row['result']) if row else {}
