import json
import secrets
import sqlite3
import tempfile
from dataclasses import astuple
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from . import performance_history
from .academic import AcademicState, SCHEMA as ACADEMIC_SCHEMA, item_course, item_id, shared_item_id, version
from .catalog import AUDIENCES, CATALOG
from .chat_store import SCHEMA as CHAT_SCHEMA
from .learning import SCHEMA as LEARNING_SCHEMA
from .model import Assignment, Grade, PersonalTask, SourceError, deadline_label, now_moscow, stamp, upcoming
from .schedule_routes import SCHEMA as SCHEDULE_SCHEMA
from .student_notices import SCHEMA as NOTICES_SCHEMA
from .study_data import StudyData, SCHEMA as STUDY_SCHEMA
from .workspace_store import SCHEMA as WORKSPACE_SCHEMA

# Direct callers predating access tracking supplied only a credential.
_UNSPECIFIED_ACCESS = object()

SCHEMA = '''
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, audience TEXT, verified_audience TEXT,
    notified INTEGER NOT NULL DEFAULT 1, credential BLOB
);
CREATE TABLE IF NOT EXISTS invites (
    digest TEXT PRIMARY KEY, user_id INTEGER NOT NULL, audience TEXT NOT NULL,
    matches TEXT NOT NULL, expires TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS grade_matches (
    user_id INTEGER NOT NULL, source TEXT NOT NULL, signature TEXT NOT NULL, row_key TEXT NOT NULL,
    PRIMARY KEY(user_id, source), UNIQUE(source, signature, row_key)
);
CREATE TABLE IF NOT EXISTS source_status (
    source TEXT NOT NULL, user_id INTEGER NOT NULL, last_success TEXT, error TEXT, revision INTEGER,
    PRIMARY KEY(source, user_id)
);
CREATE TABLE IF NOT EXISTS assignments (
    source TEXT NOT NULL, course TEXT NOT NULL, key TEXT NOT NULL, audience TEXT NOT NULL,
    title TEXT NOT NULL, deadline TEXT, url TEXT NOT NULL,
    PRIMARY KEY(source, course, key, audience)
);
CREATE TABLE IF NOT EXISTS grades (
    source TEXT NOT NULL, user_id INTEGER NOT NULL, key TEXT NOT NULL,
    title TEXT NOT NULL, value TEXT, maximum TEXT, status TEXT, ranking TEXT,
    PRIMARY KEY(source, user_id, key)
);
CREATE TABLE IF NOT EXISTS overall_rankings (
    user_id INTEGER PRIMARY KEY, result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wiki_reference (
    course TEXT PRIMARY KEY, sections TEXT NOT NULL, url TEXT NOT NULL,
    copied TEXT, checked TEXT NOT NULL, stale INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, topic TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS personal_tasks (
    user_id INTEGER NOT NULL, source TEXT NOT NULL, key TEXT NOT NULL, label TEXT NOT NULL,
    title TEXT NOT NULL, deadline TEXT, url TEXT NOT NULL, PRIMARY KEY(user_id, source, key)
);
CREATE TABLE IF NOT EXISTS manual_sheets (
    user_id INTEGER NOT NULL, source TEXT NOT NULL, kind TEXT NOT NULL, profile TEXT NOT NULL,
    PRIMARY KEY(user_id, source)
);
'''


def grade_label(grade: Grade) -> str:
    parts = []
    if grade.value is not None:
        parts.append(grade.value if grade.maximum is None else f'{grade.value}/{grade.maximum}')
    if grade.status is not None:
        parts.append(grade.status)
    return ' · '.join(parts)


class Database:
    def __init__(self, path: Path | str):
        if isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute('PRAGMA journal_mode=WAL')
        tables = {row[0] for row in self.connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        schema_version = self.connection.execute('PRAGMA user_version').fetchone()[0]
        if schema_version > 1:
            self.connection.close()
            raise SourceError('Для этой версии базы нужен более новый AutoParser')
        if str(path) != ':memory:' and 'users' in tables and not schema_version:
            suffix = '.before-access-v1' if 'academic_progress' in tables else '.before-student-agent'
            backup = Path(str(path) + suffix)
            if not backup.exists():
                with tempfile.NamedTemporaryFile(dir=backup.parent, delete=False) as tmp:
                    temporary = Path(tmp.name)
                try:
                    target = sqlite3.connect(temporary)
                    try:
                        self.connection.backup(target)
                    finally:
                        target.close()
                    temporary.replace(backup)
                finally:
                    temporary.unlink(missing_ok=True)
        self.academic = AcademicState(self)
        self.study = StudyData(self)
        with self.connection as db:
            db.executescript('BEGIN IMMEDIATE;\n' + SCHEMA + ACADEMIC_SCHEMA + NOTICES_SCHEMA + STUDY_SCHEMA
                             + performance_history.SCHEMA + SCHEDULE_SCHEMA + LEARNING_SCHEMA + WORKSPACE_SCHEMA
                             + CHAT_SCHEMA)
            columns = {row['name'] for row in db.execute('PRAGMA table_info(users)')}
            for name, spec in {
                'google_sub': 'TEXT', 'google_email': 'TEXT', 'google_scopes': 'TEXT',
                'fio': 'TEXT', 'sheet_mode': "TEXT NOT NULL DEFAULT 'auto'",
            }.items():
                if name not in columns:
                    db.execute(f'ALTER TABLE users ADD COLUMN {name} {spec}')
            if 'signature' not in {row['name'] for row in db.execute('PRAGMA table_info(source_status)')}:
                db.execute('ALTER TABLE source_status ADD COLUMN signature TEXT')
            shared_access_known = 'access_owner' in {row['name'] for row in db.execute('PRAGMA table_info(source_status)')}
            if not shared_access_known:
                db.execute('ALTER TABLE source_status ADD COLUMN access_owner INTEGER')
            if 'evidence' not in {row['name'] for row in db.execute('PRAGMA table_info(academic_changes)')}:
                db.execute('ALTER TABLE academic_changes ADD COLUMN evidence TEXT')
            if 'ranking' not in {row['name'] for row in db.execute('PRAGMA table_info(grades)')}:
                db.execute('ALTER TABLE grades ADD COLUMN ranking TEXT')
            if 'from_text' not in {row['name'] for row in db.execute('PRAGMA table_info(workspace_links)')}:
                db.execute('ALTER TABLE workspace_links ADD COLUMN from_text INTEGER NOT NULL DEFAULT 0')

            if db.execute('PRAGMA user_version').fetchone()[0] == 0:
                self._upgrade_access_schema(shared_access_known)
                db.execute('PRAGMA user_version=1')
            if 'course' not in {row['name'] for row in db.execute('PRAGMA table_info(academic_changes)')}:
                db.execute('ALTER TABLE academic_changes ADD COLUMN course TEXT')
                self._backfill_change_courses()

    def _backfill_change_courses(self):
        db = self.connection
        for course, (name, _, _) in CATALOG.items():
            db.execute("UPDATE academic_changes SET course=? WHERE field='grade' "
                       "AND substr(title,1,length(?))=?", (course, name + ' · ', name + ' · '))
        owners = db.execute('SELECT DISTINCT user_id FROM academic_changes WHERE item_id IS NOT NULL').fetchall()
        for owner in owners:
            uid = owner['user_id']
            for item in self.academic.items(uid):
                course = item_course(item)
                if course:
                    db.execute('UPDATE academic_changes SET course=? WHERE user_id=? AND item_id=? AND source=?',
                               (course, uid, item['id'], item['source']))

    def _upgrade_access_schema(self, shared_access_known):
        db = self.connection
        db.execute("ALTER TABLE source_status ADD COLUMN access_kind TEXT NOT NULL DEFAULT 'unknown'")
        db.execute("UPDATE source_status SET access_kind=CASE WHEN access_owner IS NULL THEN 'public' ELSE 'oauth' END "
                   "WHERE user_id=0 AND (? OR source LIKE 'wiki:%')", (shared_access_known,))
        db.execute("ALTER TABLE academic_entries ADD COLUMN field_bases TEXT NOT NULL DEFAULT '{}'")
        db.execute("ALTER TABLE source_status ADD COLUMN access_subject TEXT")
        db.execute('UPDATE source_status SET access_subject=(SELECT google_sub FROM users WHERE id=access_owner) '
                   "WHERE access_kind='oauth'")
        db.execute("ALTER TABLE source_status ADD COLUMN google_identity INTEGER NOT NULL DEFAULT 1")
        db.execute('ALTER TABLE outbox ADD COLUMN source TEXT')
        db.execute('ALTER TABLE outbox ADD COLUMN item_id TEXT')
        db.execute('CREATE TABLE manual_requests (user_id INTEGER, request_id TEXT, fingerprint TEXT NOT NULL, '
                   'item_id TEXT NOT NULL, PRIMARY KEY(user_id, request_id))')
        db.execute("CREATE UNIQUE INDEX pending_notice ON outbox(user_id,topic) WHERE topic LIKE 'study:%'")
        # Legacy markers were written at enqueue time. Pending rows have not been delivered.
        db.execute('DELETE FROM academic_notice_sent WHERE EXISTS (SELECT 1 FROM outbox o WHERE '
                   'o.user_id=academic_notice_sent.user_id AND o.topic=academic_notice_sent.key)')
        db.execute("UPDATE outbox SET source=substr(topic,instr(topic, ':')+1) WHERE topic LIKE 'personal:%' OR topic LIKE 'grade:%'")
        self._migrate_assignment_ids()

    def _migrate_assignment_ids(self):
        db = self.connection
        for user in self.users():
            uid = user['id']
            audiences = sorted(AUDIENCES[1:], key=lambda audience: audience != user['audience'])
            for audience in audiences:
                for (course, key), row in self.effective_assignment_rows(audience, uid).items():
                    old = item_id(uid, audience, course, key)
                    new = shared_item_id(uid, row)
                    variants = db.execute('SELECT count(*) FROM assignments WHERE source=? AND course=? AND key=? '
                                          "AND audience IN ('*', ?, ?)",
                                          (row['source'], course, key, audience.split('-')[0], audience)).fetchone()[0]
                    if variants != 1:
                        continue
                    override = db.execute('SELECT fields FROM academic_entries WHERE user_id=? AND item_id=? AND source=?',
                                          (uid, old, row['source'])).fetchone()
                    effective_deadline = (json.loads(override['fields']) if override else {}).get('deadline', row['deadline'])
                    for table, column in (('academic_changes', 'item_id'), ('academic_progress', 'item_id'),
                                          ('academic_entries', 'item_id'), ('academic_proposals', 'target_id')):
                        # Conflicting legacy edits retain their original IDs and evidence.
                        db.execute(f'UPDATE OR IGNORE {table} SET {column}=?, scope=? '
                                   f'WHERE user_id=? AND {column}=? AND source=? AND scope=?',
                                   (new, row['audience'], uid, old, row['source'], audience))
                    if effective_deadline:
                        old_key = 'study:due:' + item_id(0, 'notice', old, effective_deadline)
                        new_key = 'study:due:' + item_id(0, 'notice', new, effective_deadline)
                        db.execute('UPDATE OR IGNORE academic_notice_sent SET key=? WHERE user_id=? AND key=?',
                                   (new_key, uid, old_key))
                        db.execute('UPDATE OR IGNORE outbox SET topic=?, source=?, item_id=? WHERE user_id=? AND topic=?',
                                   (new_key, row['source'], new, uid, old_key))

            # Translate a pending proposal's optimistic lock only when its old version still matches.
            for item in self.academic.items(uid):
                if 'base_version' in item:
                    db.execute('UPDATE academic_proposals SET target_version=? WHERE user_id=? AND target_id=? '
                               'AND target_version=? AND decision IS NULL',
                               (item['version'], uid, item['id'], version(item)))

    def close(self) -> None:
        self.connection.close()

    def user(self, user_id: int) -> sqlite3.Row | None:
        return self.connection.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()

    def users(self) -> list[sqlite3.Row]:
        return self.connection.execute('SELECT * FROM users WHERE audience IS NOT NULL OR credential IS NOT NULL').fetchall()

    def set_group(self, user_id: int, audience: str) -> None:
        with self.connection as db:
            current = self.user(user_id)
            if current and current['audience'] != audience:
                self._clear_grades(user_id)
            db.execute('INSERT INTO users(id, audience) VALUES (?, ?) '
                       'ON CONFLICT(id) DO UPDATE SET audience = excluded.audience', (user_id, audience))

    def set_notifications(self, user_id: int, enabled: bool) -> None:
        with self.connection as db:
            db.execute('INSERT INTO users(id, notified) VALUES (?, ?) '
                       'ON CONFLICT(id) DO UPDATE SET notified = excluded.notified', (user_id, enabled))
            if not enabled:
                db.execute('DELETE FROM outbox WHERE user_id = ?', (user_id,))

    def set_credential(self, user_id: int, credential: bytes | None, subject: str | None = None,
                       email: str | None = None, scopes: str | None = None) -> None:
        with self.connection as db:
            db.execute('BEGIN IMMEDIATE')
            previous = self.user(user_id)
            same_account = bool(previous and subject and previous['google_sub'] == subject)
            db.execute('INSERT INTO users(id, credential, google_sub, google_email, google_scopes) VALUES (?, ?, ?, ?, ?) '
                       'ON CONFLICT(id) DO UPDATE SET credential = excluded.credential, google_sub = excluded.google_sub, '
                       'google_email = excluded.google_email, google_scopes = excluded.google_scopes',
                       (user_id, credential, subject, email, scopes))
            from .google import SCOPE, granted_scopes
            lost_sheets = bool(previous and previous['credential'] and (
                not credential or not same_account or
                SCOPE in granted_scopes(previous) and SCOPE not in granted_scopes(self.user(user_id))))
            identity_changed = not same_account or previous['google_email'] != email
            for status in db.execute('SELECT * FROM source_status WHERE user_id=?', (user_id,)).fetchall():
                source = status['source']
                if status['signature']:
                    if (lost_sheets and status['access_kind'] != 'public') or (identity_changed and status['google_identity']):
                        self._clear_grade_source(user_id, source)
                elif lost_sheets and status['access_kind'] not in ('public', 'smartlms'):
                    self._clear_personal_source(user_id, source)
            if lost_sheets:
                for entry in db.execute('SELECT source FROM source_status WHERE user_id=0 AND access_owner=?',
                                        (user_id,)).fetchall():
                    self._drop_shared_assignment(entry['source'])

    def set_sheet_preferences(self, user_id: int, *, mode: str | None = None, fio: str | None = None) -> None:
        with self.connection as db:
            db.execute('INSERT OR IGNORE INTO users(id) VALUES (?)', (user_id,))
            previous = self.user(user_id)
            if mode is not None and previous['sheet_mode'] != mode:
                db.execute('UPDATE users SET sheet_mode = ? WHERE id = ?', (mode, user_id))
                for source in self.manual_sheets(user_id):
                    self._clear_personal_source(user_id, source['source'])
            if fio is not None:
                db.execute('UPDATE users SET fio = ? WHERE id = ?', (fio, user_id))
            if ((mode is not None and previous['sheet_mode'] != mode)
                    or (fio is not None and previous['fio'] != fio)):
                self._clear_grades(user_id)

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

    def issue_invite(self, user_id: int, audience: str, matches: list[tuple[str, str, str]]) -> str:
        token = secrets.token_urlsafe(24)
        expires = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(timespec='seconds')
        with self.connection as db:
            db.execute('DELETE FROM invites WHERE user_id = ? OR expires <= ?', (user_id, stamp()))
            db.execute('INSERT INTO invites VALUES (?, ?, ?, ?, ?)',
                       (sha256(token.encode()).hexdigest(), user_id, audience, json.dumps(matches), expires))
        return token

    def redeem_invite(self, token: str, user_id: int) -> bool:
        digest = sha256(token.encode()).hexdigest()
        with self.connection as db:
            db.execute('BEGIN IMMEDIATE')
            invite = db.execute('SELECT * FROM invites WHERE digest = ? AND user_id = ? AND expires > ?',
                                (digest, user_id, stamp())).fetchone()
            if invite is None:
                return False
            current = self.user(user_id)
            if current and current['verified_audience'] != invite['audience']:
                db.execute('DELETE FROM grade_matches WHERE user_id = ?', (user_id,))
            for source, signature, row_key in json.loads(invite['matches']):
                try:
                    db.execute('INSERT INTO grade_matches VALUES (?, ?, ?, ?) ON CONFLICT(user_id, source) DO UPDATE SET '
                               'signature = excluded.signature, row_key = excluded.row_key', (user_id, source, signature, row_key))
                except sqlite3.IntegrityError as exc:
                    raise SourceError('Строка ведомости уже привязана к другому аккаунту') from exc
            db.execute('INSERT INTO users(id, audience, verified_audience) VALUES (?, ?, ?) '
                       'ON CONFLICT(id) DO UPDATE SET verified_audience = excluded.verified_audience, '
                       'audience = COALESCE(users.audience, excluded.audience)',
                       (user_id, invite['audience'], invite['audience']))
            self._clear_grades(user_id)
            db.execute('DELETE FROM invites WHERE digest = ?', (digest,))
        return True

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

    def reconcile_sources(self, assignments: set[str], grades: dict[str, str]) -> None:
        with self.connection as db:
            stale_assignments = {row['source'] for row in db.execute('SELECT source FROM source_status WHERE user_id = 0')}
            for source in stale_assignments - assignments:
                self._drop_shared_assignment(source)
            for match in db.execute('SELECT user_id, source, signature FROM grade_matches').fetchall():
                source, user_id = match['source'], match['user_id']
                known = grades.get(source)
                if source.startswith('user-'):
                    continue
                if match['signature'] != known:
                    db.execute('DELETE FROM grade_matches WHERE source = ? AND user_id = ?', (source, user_id))
                    self._clear_grade_source(user_id, source)
            for status in db.execute('SELECT user_id, source, signature FROM source_status WHERE signature IS NOT NULL').fetchall():
                source, user_id = status['source'], status['user_id']
                if not source.startswith('user-') and status['signature'] != grades.get(source):
                    self._clear_grade_source(user_id, source)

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

    def manual_sheets(self, user_id: int) -> list[sqlite3.Row]:
        return self.connection.execute('SELECT * FROM manual_sheets WHERE user_id = ? ORDER BY source',
                                       (user_id,)).fetchall()

    def add_manual_sheet(self, user_id: int, source: str, kind: str, profile: dict) -> None:
        with self.connection as db:
            db.execute('INSERT INTO manual_sheets VALUES (?, ?, ?, ?)',
                       (user_id, source, kind, json.dumps(profile, ensure_ascii=False)))

    def remove_manual_sheet(self, user_id: int, source: str) -> bool:
        with self.connection as db:
            if not db.execute('DELETE FROM manual_sheets WHERE user_id = ? AND source = ?', (user_id, source)).rowcount:
                return False
            self._clear_personal_source(user_id, source)
            db.execute('DELETE FROM grade_matches WHERE source = ? AND user_id = ?', (source, user_id))
            self._clear_grade_source(user_id, source)
            return True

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
        now = now_moscow()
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
                'SELECT key, title, deadline FROM personal_tasks WHERE user_id = ? AND source = ?', (user_id, source))}
            db.execute('DELETE FROM personal_tasks WHERE user_id = ? AND source = ?', (user_id, source))
            db.executemany('INSERT INTO personal_tasks VALUES (?, ?, ?, ?, ?, ?, ?)',
                           ((user_id, source, task.key, label, task.title, task.deadline, task.url) for task in tasks))
            if status and status['last_success'] and status['access_kind'] != 'unknown':
                course = item_course({'subject': label})
                for task in tasks:
                    identity = item_id(user_id, 'personal', source, task.key)
                    prior = previous.get(task.key)
                    for field in (('title', 'deadline') if prior else ('assignment',)):
                        self.academic.record(user_id, 'personal', source, identity, task.title, field,
                                             prior[field] if prior else None, task.deadline if field == 'deadline' else task.title,
                                             task.url, course=course)
            if status and status['last_success'] and status['access_kind'] != 'unknown' and self.user(user_id)['notified']:
                now = now_moscow()
                for task in tasks:
                    if upcoming(task.deadline, now) and (task.key not in previous or previous[task.key]['deadline'] != task.deadline):
                        event = 'Изменился дедлайн' if task.key in previous else 'Новое задание'
                        due = deadline_label(task.deadline) if task.deadline else 'срок не указан'
                        self._queue(user_id, f'personal:{source}', f'{event}\n{label} · {task.title}\n{due}\n{task.url}',
                                    source, item_id(user_id, 'personal', source, task.key))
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

    def source_status(self, source: str, user_id: int = 0) -> sqlite3.Row | None:
        return self.connection.execute('SELECT * FROM source_status WHERE source = ? AND user_id = ?',
                                       (source, user_id)).fetchone()

    def save_wiki_reference(self, course, sections, url, copied):
        with self.connection as db:
            db.execute('INSERT OR REPLACE INTO wiki_reference VALUES (?, ?, ?, ?, ?, 0)',
                       (course, json.dumps(sections, ensure_ascii=False), url, copied, stamp()))

    def fail_wiki_reference(self, course):
        with self.connection as db:
            db.execute('UPDATE wiki_reference SET stale = 1 WHERE course = ?', (course,))

    def wiki_references(self):
        return [{**dict(row), 'sections': json.loads(row['sections'])}
                for row in self.connection.execute('SELECT * FROM wiki_reference ORDER BY course')]

    def source_error(self, source: str, error: str, user_id: int = 0) -> None:
        with self.connection as db:
            db.execute('INSERT INTO source_status(source, user_id, error) VALUES (?, ?, ?) '
                       'ON CONFLICT(source, user_id) DO UPDATE SET error = excluded.error', (source, user_id, error))

    def _mark_success(self, source: str, user_id: int, revision: int | None = None, *, access_owner=None) -> None:
        account = self.user(access_owner) if access_owner is not None else None
        self.connection.execute('''
            INSERT INTO source_status(source, user_id, last_success, revision, access_kind, access_owner, access_subject)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, user_id) DO UPDATE SET last_success = excluded.last_success, error = NULL,
            access_kind=excluded.access_kind, access_owner=excluded.access_owner, access_subject=excluded.access_subject,
            revision = COALESCE(excluded.revision, source_status.revision)
        ''', (source, user_id, stamp(), revision, 'oauth' if access_owner is not None else 'public', access_owner,
              account['google_sub'] if account else None))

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
        now = now_moscow()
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
                if status and status['access_owner'] != access_owner:
                    db.execute("DELETE FROM outbox WHERE source=? AND user_id != ?", (source, access_owner))
            now = now_moscow()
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
                        if previous['deadline'] == task['deadline']:
                            continue
                    if previous or (status and status['last_success']):
                        self.academic.record(user['id'], task['audience'], task['source'], identity, task['title'],
                                             'deadline' if previous else 'assignment',
                                             previous['deadline'] if previous else None,
                                             task['deadline'] if previous else task['title'], task['url'], course=task['course'])
                    if not (status and status['last_success'] and user['notified'] and upcoming(task['deadline'], now)):
                        continue
                    title = 'Новое задание' if previous is None else 'Изменился дедлайн'
                    subject = CATALOG[task['course']][0]
                    body = f"{title}\n{subject} · {task['title']}\n{deadline_label(task['deadline'])}\n{task['url']}"
                    self._queue(user['id'], 'assignment', body, task['source'], identity)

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
            performance_history.record_grades(db, user_id, source, signature, grades, now_moscow().date())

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
            performance_history.record_ranking(db, user['id'], result, now_moscow().date())

    def read_overall_ranking(self, user_id: int) -> dict:
        row = self.connection.execute('SELECT result FROM overall_rankings WHERE user_id = ?', (user_id,)).fetchone()
        return json.loads(row['result']) if row else {}

    def _queue(self, user_id: int, topic: str, body: str, source=None, identity=None) -> None:
        self.connection.execute('INSERT OR IGNORE INTO outbox(user_id, topic, body, source, item_id) VALUES (?, ?, ?, ?, ?)',
                                (user_id, topic, body, source, identity))

    def pending(self, limit: int = 100, *, after: int = 0) -> list[sqlite3.Row]:
        return self.connection.execute('SELECT * FROM outbox WHERE id>? ORDER BY id LIMIT ?', (after, limit)).fetchall()

    def delivered(self, entry):
        with self.connection as db:
            db.execute('DELETE FROM outbox WHERE id=?', (entry['id'],))
            if entry['topic'].startswith('study:'):
                db.execute('INSERT OR IGNORE INTO academic_notice_sent VALUES (?, ?, ?)',
                           (entry['user_id'], entry['topic'], now_moscow().date().isoformat()))

    def awaiting_verification(self, entry):
        source = entry['source']
        if not source:
            return False
        owner = 0 if entry['topic'] == 'assignment' else entry['user_id']
        status = self.source_status(source, owner)
        return bool(status and status['access_kind'] == 'unknown' and status['last_success'])

    def delivery_allowed(self, entry):
        user = self.user(entry['user_id'])
        if not user or not user['notified']:
            return False
        topic, source = entry['topic'], entry['source']
        if topic.startswith('study:'):
            return True
        if topic.startswith('grade:') and source:
            status = self.source_status(source, user['id'])
            return bool(status and status['last_success'] and status['access_kind'] != 'unknown')
        if topic == 'assignment' or topic.startswith('personal:'):
            items = self.academic.items(user['id'])
            if entry['item_id']:
                return any(item['id'] == entry['item_id'] and item['source'] == source for item in items)
            # Legacy messages had no item ID. Verify the complete body before sending.
            matches = []
            for item in items:
                if source and item['source'] != source:
                    continue
                if topic == 'assignment' and item['scope'] in ('personal', 'manual'):
                    continue
                if topic.startswith('personal:') and item['scope'] != 'personal':
                    continue
                due = deadline_label(item['source_deadline'])
                body = f"{item['subject']} · {item['title']}\n{due}\n{item['url']}"
                if entry['body'] in (f'Новое задание\n{body}', f'Изменился дедлайн\n{body}'):
                    matches.append(item)
            return len(matches) == 1
        return False

    def discard(self, entry_id: int) -> None:
        with self.connection as db:
            db.execute('DELETE FROM outbox WHERE id = ?', (entry_id,))

    def still_pending(self, entry_id: int) -> bool:
        return self.connection.execute('SELECT 1 FROM outbox WHERE id = ?', (entry_id,)).fetchone() is not None
