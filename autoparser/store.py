import json
import secrets
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from . import migrations, performance_history
from .academic import AcademicState, SCHEMA as ACADEMIC_SCHEMA, item_course, item_id, shared_item_id, version
from .assignment_store import AssignmentStore
from .catalog import AUDIENCES, CATALOG
from .chat_store import SCHEMA as CHAT_SCHEMA
from .grade_store import GradeStore, grade_label as grade_label
from .learning import SCHEMA as LEARNING_SCHEMA
from .model import SourceError, now_moscow, stamp
from .notification_store import NotificationStore
from .schedule_routes import SCHEMA as SCHEDULE_SCHEMA
from .student_notices import SCHEMA as NOTICES_SCHEMA
from .study_data import StudyData, SCHEMA as STUDY_SCHEMA
from .workspace_store import SCHEMA as WORKSPACE_SCHEMA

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


class Database(GradeStore, AssignmentStore, NotificationStore):
    """Keep user state, schema upgrades and domain stores on a single SQLite connection."""

    @staticmethod
    def _now() -> datetime:
        return now_moscow()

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

            migrations.migrate(db)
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
