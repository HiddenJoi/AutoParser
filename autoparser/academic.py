import json
from datetime import datetime, timedelta
from hashlib import sha256

from .catalog import CATALOG
from .item_links import combine
from .model import SourceError, deadline_label, now_moscow, stamp, upcoming


SCHEMA = '''
CREATE TABLE IF NOT EXISTS academic_progress (
    user_id INTEGER NOT NULL, item_id TEXT NOT NULL, scope TEXT NOT NULL,
    source TEXT NOT NULL, completed_at TEXT,
    PRIMARY KEY(user_id, item_id)
);
CREATE TABLE IF NOT EXISTS academic_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
    scope TEXT NOT NULL, source TEXT NOT NULL, item_id TEXT,
    title TEXT NOT NULL, field TEXT NOT NULL, previous TEXT, current TEXT,
    url TEXT, observed_at TEXT NOT NULL, evidence TEXT
);
CREATE INDEX IF NOT EXISTS academic_changes_owner ON academic_changes(user_id, id DESC);
CREATE TABLE IF NOT EXISTS academic_entries (
    user_id INTEGER NOT NULL, item_id TEXT NOT NULL, scope TEXT NOT NULL, source TEXT NOT NULL,
    fields TEXT NOT NULL, evidence TEXT NOT NULL, source_version TEXT, observed_at TEXT NOT NULL,
    PRIMARY KEY(user_id, item_id)
);
CREATE TABLE IF NOT EXISTS academic_proposals (
    user_id INTEGER NOT NULL, id TEXT NOT NULL, target_id TEXT, target_version TEXT,
    scope TEXT NOT NULL, source TEXT NOT NULL, fields TEXT NOT NULL, evidence TEXT NOT NULL,
    decision TEXT, created_at TEXT NOT NULL,
    PRIMARY KEY(user_id, id)
);
CREATE TABLE IF NOT EXISTS academic_materials (
    user_id INTEGER NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL, subject TEXT NOT NULL,
    body TEXT NOT NULL, page INTEGER, url TEXT, created_at TEXT NOT NULL,
    PRIMARY KEY(user_id, id)
);
CREATE TABLE IF NOT EXISTS academic_study_attempts (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, subject TEXT NOT NULL, topic TEXT NOT NULL,
    result TEXT NOT NULL, mistake TEXT, tried_at TEXT NOT NULL, review_on TEXT NOT NULL
);
'''


def item_id(user_id, scope, *keys):
    identity = json.dumps((user_id, scope, *keys), ensure_ascii=False)
    return sha256(identity.encode()).hexdigest()[:32]


def shared_item_id(user_id, row):
    return item_id(user_id, 'assignment', row['audience'], row['course'], row['key'])


def item_course(row):
    if row.get('course'):
        return row['course']
    from .wiki_reference import mentioned_courses
    courses = mentioned_courses(row['subject'])
    return courses[0] if len(courses) == 1 else None


def version(item):
    return item_id(0, 'version', *(item.get(field) for field in
                                   ('source', 'title', 'subject', 'deadline', 'url', 'requirements', 'duration')))


def same_value(key, left, right):
    if key == 'deadline' and left and right and len(left) > 10 and len(right) > 10:
        return datetime.fromisoformat(left) == datetime.fromisoformat(right)
    return left == right


def deadline_bucket(deadline, completed_at, now):
    if completed_at:
        return 'done'
    if not deadline:
        return 'undated'
    if not upcoming(deadline, now):
        return 'overdue'
    return 'today' if deadline[:10] == now.date().isoformat() else 'upcoming'


class AcademicState:
    def __init__(self, database):
        self.database = database
        self.connection = database.connection

    def items(self, user_id, *, separate=False):
        user = self.database.user(user_id)
        audience = user['audience'] if user else None
        progress = {row['item_id']: row['completed_at'] for row in self.connection.execute(
            'SELECT item_id, completed_at FROM academic_progress WHERE user_id = ?', (user_id,))}
        items = []
        if audience:
            for row in self.database.effective_assignment_rows(audience, user_id).values():
                identity = shared_item_id(user_id, row)
                items.append(self.describe(row, identity, row['audience'], CATALOG[row['course']][0],
                                           self.database.source_status(row['source']), progress))
                items[-1]['course'] = row['course']
        missing = {r['key']: r['since'] for r in self.connection.execute(
            'SELECT * FROM missing_lms WHERE user_id=?', (user_id,))}
        for row in self.database.personal_rows(user_id):
            identity = item_id(user_id, 'personal', row['source'], row['key'])
            items.append(self.describe(row, identity, 'personal', row['label'],
                                       self.database.source_status(row['source'], user_id), progress))
            if row['source'] == 'hse:smartlms' and row['key'] in missing:
                items[-1]['missing_since'] = missing[row['key']]
        for item in items:
            item['source_deadline'] = item['deadline']
            item['base_version'] = version(item)
        indexed = {item['id']: item for item in items}
        now = now_moscow()
        for row in self.connection.execute('SELECT * FROM academic_entries WHERE user_id = ?', (user_id,)):
            fields = json.loads(row['fields'])
            if row['scope'] == 'manual':
                item = self.describe({'url': None, **fields, 'source': row['source']}, row['item_id'], 'manual',
                                     fields['subject'], None, progress)
                items.append(item)
            else:
                item = indexed.get(row['item_id'])
                if item is None:
                    continue
                bases = json.loads(row['field_bases'])
                conflicts = [key for key in fields if key != 'duration' and not same_value(key, fields[key], item.get(key)) and
                             (not same_value(key, item.get(key), bases[key]) if key in bases else row['source_version'] != version(item))]
                item['deadline_conflict'] = 'deadline' in conflicts
                item['source_conflict'] = bool(conflicts)
                item['override_version'] = item_id(0, 'override', fields, bases)
            item.update(fields)
            item['evidence'] = row['evidence']
            item['deadline_label'] = deadline_label(item['deadline'])
            item['bucket'] = deadline_bucket(item['deadline'], item['completed_at'], now)
        for item in items:
            item['version'] = (item_id(0, 'card', item['base_version'], version(item), item.get('override_version'))
                               if 'base_version' in item else version(item))
        if not separate:
            items = combine(self.connection, user_id, items)
        return sorted(items, key=lambda item: (item['deadline'] is None, item['deadline'] or '', item['title']))

    @staticmethod
    def describe(row, identity, scope, subject, status, progress):
        deadline = row['deadline']
        completed_at = progress.get(identity)
        return {
            'id': identity, 'scope': scope, 'title': row['title'], 'subject': subject,
            'deadline': deadline, 'deadline_label': deadline_label(deadline),
            'source': row['source'], 'url': row['url'], 'completed_at': completed_at,
            'bucket': deadline_bucket(deadline, completed_at, now_moscow()),
            'last_success': status['last_success'] if status else None,
            'update_failed': bool(status and status['error']),
        }

    def set_done(self, user_id, identity, done):
        with self.connection as db:
            db.execute('BEGIN IMMEDIATE')
            item = next((item for item in self.items(user_id) if item['id'] == identity), None)
            if not item:
                return None
            if done and not item['completed_at']:
                db.execute('INSERT OR REPLACE INTO academic_progress VALUES (?, ?, ?, ?, ?)',
                           (user_id, identity, item['scope'], item['source'], stamp()))
            if not done:
                db.execute('DELETE FROM academic_progress WHERE user_id = ? AND item_id = ?', (user_id, identity))
            return next(item for item in self.items(user_id) if item['id'] == identity)

    def record(self, user_id, scope, source, identity, title, field, previous, current, url=None, evidence=None, *, course=None):
        if previous != current:
            if identity and field == 'deadline' and not evidence:
                # A confirmed personal date becomes the new base. A later rollback
                # by the source must surface as a new disagreement.
                entry = self.connection.execute('SELECT fields, field_bases FROM academic_entries '
                                                'WHERE user_id=? AND item_id=? AND scope!=?',
                                                (user_id, identity, 'manual')).fetchone()
                if entry:
                    fields = json.loads(entry['fields'])
                    if 'deadline' in fields and same_value('deadline', fields['deadline'], current):
                        bases = json.loads(entry['field_bases'])
                        bases['deadline'] = current
                        self.connection.execute('UPDATE academic_entries SET field_bases=? WHERE user_id=? AND item_id=?',
                                                (json.dumps(bases), user_id, identity))
            self.connection.execute('''
                INSERT INTO academic_changes(user_id, scope, source, item_id, title, field,
                                             previous, current, url, observed_at, evidence, course)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (user_id, scope, source, identity, title, field, previous, current, url, stamp(), evidence, course))

    def get(self, user_id, identity):
        return next((item for item in self.items(user_id) if item['id'] == identity), None)

    def proposal(self, user_id, identity):
        row = self.connection.execute('SELECT * FROM academic_proposals WHERE user_id = ? AND id = ?',
                                      (user_id, identity)).fetchone()
        if row:
            return {**dict(row), 'fields': json.loads(row['fields'])}
        return None

    def pending(self, user_id):
        visible = {item['id'] for item in self.items(user_id)}
        rows = self.connection.execute('''
            SELECT * FROM academic_proposals WHERE user_id = ? AND decision IS NULL ORDER BY rowid DESC
        ''', (user_id,))
        return [{**dict(row), 'fields': json.loads(row['fields'])} for row in rows
                if row['target_id'] is None or row['target_id'] in visible][:50]

    def propose(self, user_id, identity, fields, evidence, target):
        with self.connection as db:
            db.execute('''
                INSERT OR IGNORE INTO academic_proposals(user_id, id, target_id, target_version, scope, source,
                                                         fields, evidence, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (user_id, identity, target['id'] if target else None, target['version'] if target else None,
                  target['scope'] if target else 'manual', target['source'] if target else 'manual',
                  json.dumps(fields, ensure_ascii=False), evidence, stamp()))
        return self.proposal(user_id, identity)

    def decide(self, user_id, identity, decision, edits):
        with self.connection as db:
            db.execute('BEGIN IMMEDIATE')
            proposal = self.proposal(user_id, identity)
            if proposal is None:
                return None
            target = self.get(user_id, proposal['target_id']) if proposal['target_id'] else None
            if proposal['target_id'] and target is None:
                return None
            if proposal['decision']:
                return proposal
            if decision == 'accept':
                if target and target['version'] != proposal['target_version']:
                    raise SourceError('Задание изменилось. Открой его карточку и создай уточнение заново.')
                fields = {**proposal['fields'], **edits}
                self.apply(user_id, identity, fields, proposal['evidence'], target)
            db.execute('UPDATE academic_proposals SET decision = ? WHERE user_id = ? AND id = ?',
                       (decision, user_id, identity))
            return self.proposal(user_id, identity)

    def apply(self, user_id, identity, fields, evidence, target=None):
        db = self.connection
        if target:
            identity = target['id']
            fields = {field: value for field, value in fields.items() if value != target.get(field)}
            before, after = target['deadline'], fields.get('deadline')
            if before and after and len(before) > 10 and len(after) > 10:
                if datetime.fromisoformat(before) == datetime.fromisoformat(after):
                    fields.pop('deadline')
            if not fields:
                return identity
        scope = target['scope'] if target else 'manual'
        source = target['source'] if target else 'manual'
        entry = db.execute('SELECT fields, source_version, field_bases FROM academic_entries WHERE user_id = ? AND item_id = ?',
                           (user_id, identity)).fetchone()
        data = {**(json.loads(entry['fields']) if entry else {}), **fields}
        if not target and (not data.get('title') or not data.get('subject')):
            raise SourceError('Укажи название и предмет')
        if not target:
            data.setdefault('deadline', None)
        bases = json.loads(entry['field_bases']) if entry else {}
        if target and 'base_version' in target:
            existing = json.loads(entry['fields']) if entry else {}
            for key in fields.keys() - existing.keys() - {'duration'}:
                bases[key] = target.get(key)
        source_version = entry['source_version'] if entry else target.get('base_version') if target else None
        db.execute('INSERT OR REPLACE INTO academic_entries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                   (user_id, identity, scope, source, json.dumps(data, ensure_ascii=False),
                    evidence, source_version, stamp(), json.dumps(bases)))
        if target:
            for field in ('deadline', 'requirements', 'title'):
                if field in fields:
                    self.record(user_id, scope, source, identity, target['title'], field, target.get(field),
                                fields[field], fields.get('url') or target['url'], evidence, course=item_course(target))
        else:
            self.record(user_id, scope, source, identity, data['title'], 'assignment', None, data['title'],
                        data.get('url'), evidence, course=item_course(data))
        return identity

    def resolve_deadline(self, user_id, identity, choice, expected):
        with self.connection as db:
            db.execute('BEGIN IMMEDIATE')
            item = self.get(user_id, identity)
            if item is None:
                return None
            if item['version'] != expected or not item.get('deadline_conflict'):
                raise SourceError('Карточка обновилась. Открой её снова.')
            entry = db.execute('SELECT fields, field_bases FROM academic_entries WHERE user_id=? AND item_id=?',
                               (user_id, identity)).fetchone()
            fields, bases = json.loads(entry['fields']), json.loads(entry['field_bases'])
            if choice == 'source':
                fields.pop('deadline')
                bases.pop('deadline', None)
                self.record(user_id, item['scope'], item['source'], identity, item['title'], 'deadline',
                            item['deadline'], item['source_deadline'], item['url'], 'Принят срок источника',
                            course=item_course(item))
            else:
                bases['deadline'] = item['source_deadline']
            if fields:
                db.execute('UPDATE academic_entries SET fields=?, field_bases=? WHERE user_id=? AND item_id=?',
                           (json.dumps(fields, ensure_ascii=False), json.dumps(bases), user_id, identity))
            else:
                db.execute('DELETE FROM academic_entries WHERE user_id=? AND item_id=?', (user_id, identity))
            return self.get(user_id, identity)

    def changes(self, user_id, *, after=0, identity=None, limit=50, courses=(), since=None, until=None,
                include_grades=True, field=None):
        user = self.database.user(user_id)
        audience = user['audience'] if user and user['audience'] else ''
        filters = ['id > ?']
        params = [user_id, audience, audience.split('-')[0], after]
        if identity is not None:
            filters.append('item_id = ?')
            params.append(identity)
        if courses:
            filters.append('course IN (' + ','.join('?' for _ in courses) + ')')
            params.extend(courses)
        if since:
            filters.append('julianday(observed_at) >= julianday(?)')
            params.append(since.isoformat())
        if until:
            filters.append('julianday(observed_at) < julianday(?)')
            params.append(until.isoformat())
        if not include_grades:
            filters.append("field != 'grade'")
        if field:
            filters.append('field = ?')
            params.append(field)
        rows = self.connection.execute('''
            SELECT id, item_id, title, field, previous, current, source, url, observed_at, evidence, course
            FROM academic_changes AS c WHERE c.user_id = ? AND scope IN (?, ?, '*', 'personal', 'grade', 'manual')
              AND NOT EXISTS (
                  SELECT 1 FROM source_status s WHERE s.access_kind='unknown' AND s.source=c.source
                  AND s.user_id=CASE WHEN c.scope IN ('personal','grade','manual') THEN c.user_id ELSE 0 END
              )
              AND ''' + ' AND '.join(filters) + ' ORDER BY id DESC LIMIT ?', [*params, limit])
        return [dict(row) for row in rows]

    def clear_source(self, user_id, source, scope):
        for table in ('academic_changes', 'academic_progress', 'academic_entries', 'academic_proposals'):
            self.connection.execute(f'DELETE FROM {table} WHERE user_id = ? AND source = ? AND scope = ?',
                                    (user_id, source, scope))

    def save_material(self, user_id, title, subject, body, page, url):
        identity = item_id(user_id, 'material', title, subject, body, page, url)
        with self.connection as db:
            db.execute('INSERT OR IGNORE INTO academic_materials VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                       (user_id, identity, title, subject, body, page, url, stamp()))
        return identity

    def materials(self, user_id, terms=(), limit=10, *, courses=()):
        from .wiki_reference import mentioned_courses
        rows = self.connection.execute('SELECT * FROM academic_materials WHERE user_id = ? ORDER BY rowid DESC',
                                       (user_id,))
        matches = []
        for row in rows:
            if courses:
                # Manually saved notes can name their course only in the title.
                named = mentioned_courses(row['subject']) or mentioned_courses(row['title'])
                if not any(course in courses for course in named):
                    continue
            text = f"{row['title']} {row['subject']} {row['body']}".casefold().replace('ё', 'е')
            score = sum(term in text for term in terms)
            if score or not terms:
                matches.append((score, dict(row)))
        matches.sort(key=lambda item: item[0], reverse=True)
        return [row for _, row in matches[:limit]]

    def study_attempt(self, user_id, subject, topic, result, mistake):
        with self.connection as db:
            db.execute('BEGIN IMMEDIATE')
            last = db.execute('''
                SELECT result FROM academic_study_attempts WHERE user_id = ? AND subject = ? AND topic = ?
                ORDER BY id DESC LIMIT 2
            ''', (user_id, subject, topic)).fetchall()
            streak = 0
            for row in last:
                if row['result'] != 'ready':
                    break
                streak += 1
            delay = (1, 3, 7)[streak] if result == 'ready' else 1
            review_on = (now_moscow().date() + timedelta(days=delay)).isoformat()
            db.execute('''
                INSERT INTO academic_study_attempts(user_id, subject, topic, result, mistake, tried_at, review_on)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (user_id, subject, topic, result, mistake, stamp(), review_on))
        return review_on

    def study_topics(self, user_id):
        rows = self.connection.execute('''
            SELECT subject, topic, result, mistake, tried_at, review_on FROM academic_study_attempts
            WHERE user_id = ? AND id IN (
                 SELECT MAX(id) FROM academic_study_attempts WHERE user_id = ? GROUP BY subject, topic
            ) ORDER BY review_on, tried_at DESC LIMIT 40
        ''', (user_id, user_id))
        return [dict(row) for row in rows]
