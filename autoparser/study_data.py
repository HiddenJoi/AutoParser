"""Local snapshots and a searchable document library. Owner 0 is public data only."""
import json
import re
from datetime import datetime, timedelta, timezone

from .academic import item_course, item_id
from .model import SourceError, now_moscow, stamp, upcoming

SMART = 'hse:smartlms'
SCHEMA = '''
CREATE TABLE IF NOT EXISTS study_snapshot (
    owner INTEGER NOT NULL, source TEXT NOT NULL, account TEXT, checked TEXT, error TEXT, body TEXT,
    PRIMARY KEY(owner, source)
);
CREATE TABLE IF NOT EXISTS study_document (
    id TEXT PRIMARY KEY, owner INTEGER NOT NULL, origin TEXT NOT NULL, course TEXT NOT NULL,
    title TEXT NOT NULL, url TEXT NOT NULL, parent TEXT, checked TEXT, error TEXT, pages INTEGER NOT NULL DEFAULT 0,
    audiences TEXT NOT NULL DEFAULT '*'
);
CREATE INDEX IF NOT EXISTS study_document_scope ON study_document(owner, origin, course);
CREATE VIRTUAL TABLE IF NOT EXISTS study_passage USING fts5(
    document UNINDEXED, filename UNINDEXED, page UNINDEXED, text, tokenize='unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS study_vector (
    document TEXT NOT NULL, passage INTEGER NOT NULL, version TEXT NOT NULL, embedding BLOB NOT NULL,
    PRIMARY KEY(document, passage)
);
CREATE TRIGGER IF NOT EXISTS study_vector_cleanup AFTER DELETE ON study_document
BEGIN
    DELETE FROM study_vector WHERE document=old.id;
END;
'''


def recent(checked, hours):
    if not checked:
        return False
    try:
        dt = datetime.fromisoformat(checked)
        return -timedelta(minutes=2) <= datetime.now(timezone.utc) - dt < timedelta(hours=hours)
    except (TypeError, ValueError):
        return False


def released_lessons(previous, current):
    """Keep only former intervals inside the new snapshot, without copying lesson details."""
    def intervals(body):
        return {(r['date'], r['beginLesson'], r['endLesson']) for r in body.get('lessons', [])
                if all(r.get(k) for k in ('date', 'beginLesson', 'endLesson'))}

    before = intervals(previous) | {tuple(span) for span in previous.get('released', [])}
    return sorted(span for span in before - intervals(current)
                  if current['start'] <= span[0] <= current['end'])


class StudyData:
    def __init__(self, database):
        self.database = database
        self.db = database.connection

    def snapshot(self, key, owner=0):
        row = self.db.execute('SELECT * FROM study_snapshot WHERE source=? AND owner=?', (key, owner)).fetchone()
        if not row:
            return None
        return dict(row) | {'body': json.loads(row['body']) if row['body'] else None}

    def save(self, key, data, owner=0, *, account=None):
        with self.db:
            if key.startswith('schedule:') and data.get('start') and data.get('end'):
                old = self.snapshot(key, owner)
                if old and old['body'] and recent(old['checked'], 24):
                    spans = released_lessons(old['body'], data)
                    if spans:
                        data = {**data, 'released': spans}
            self._write(key, data, owner, account)

    def _write(self, key, data, owner, account, checked=None):
        self.db.execute('INSERT OR REPLACE INTO study_snapshot VALUES (?,?,?,?,NULL,?)',
                        (owner, key, account, checked or stamp(), json.dumps(data, ensure_ascii=False)))

    def fail(self, key, error, owner=0):
        with self.db:
            self.db.execute('INSERT INTO study_snapshot(owner, source, error) VALUES(?,?,?) '
                            'ON CONFLICT(owner, source) DO UPDATE SET error=excluded.error', (owner, key, error))
            if key == SMART:
                self.db.execute('UPDATE source_status SET error=? WHERE user_id=? AND source=?', (error, owner, key))

    def bind(self, owner, account):
        """Purge old SmartLMS data before switching owner/account or disconnecting."""
        with self.db:
            rows = self.db.execute('SELECT owner,account FROM study_snapshot WHERE source=?', (SMART,)).fetchall()
            for row in rows:
                uid = row['owner']
                if account and uid == owner and account == row['account']:
                    continue
                self.database._clear_personal_source(uid, SMART)
                self.db.execute('DELETE FROM study_snapshot WHERE source=? AND owner=?', (SMART, uid))
                self._drop_documents(uid, 'lms')

    def save_lms(self, owner, account, data):
        if not owner or not account:
            raise SourceError('Укажи владельца SmartLMS')
        self.bind(owner, account)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            old = self.snapshot(SMART, owner)
            self._write(SMART, data, owner, account, data.get('checked'))
            self.db.execute('INSERT OR IGNORE INTO users(id) VALUES (?)', (owner,))
            tasks = [e for e in data['events'] if e['due']]
            previous = {r['key']: r['deadline'] for r in self.db.execute(
                'SELECT key,deadline FROM personal_tasks WHERE user_id=? AND source=?', (owner, SMART))}
            # The upstream calendar is forward-only. Absence after the deadline
            # is not evidence that the student submitted the work.
            current = {str(event['id']) for event in tasks}
            if len(current) != len(tasks):
                raise SourceError('Повторяющийся идентификатор события SmartLMS')
            now = now_moscow()
            for key in previous.keys() - current:
                if upcoming(previous[key], now):
                    self.db.execute('DELETE FROM personal_tasks WHERE user_id=? AND source=? AND key=?',
                                    (owner, SMART, key))
                else:
                    self.db.execute('INSERT OR IGNORE INTO missing_lms VALUES (?,?,?)', (owner, key, stamp()))
            for e in tasks:
                key = str(e['id'])
                label = e['subject'] or 'SmartLMS'
                self.db.execute('DELETE FROM missing_lms WHERE user_id=? AND key=?', (owner, key))
                self.db.execute('INSERT OR REPLACE INTO personal_tasks VALUES (?,?,?,?,?,?,?)',
                                (owner, SMART, key, label, e['title'], e['time'], e['url']))
                if old and old['checked']:
                    field = 'deadline' if key in previous else 'assignment'
                    self.database.academic.record(owner, 'personal', SMART, item_id(owner, 'personal', SMART, key),
                                                  e['title'], field, previous.get(key),
                                                  e['time'] if key in previous else e['title'], e['url'],
                                                  course=item_course({'subject': label}))
            self.db.execute("INSERT INTO source_status(source,user_id,last_success,access_kind,google_identity) "
                            "VALUES(?,?,?,'smartlms',0) ON CONFLICT(source,user_id) DO UPDATE SET "
                            "last_success=excluded.last_success, error=NULL, access_kind='smartlms', google_identity=0",
                            (SMART, owner, data.get('checked') or stamp()))

    def status(self, owner, *, group=None):
        rows = [dict(r) for r in self.db.execute('SELECT source,checked,error FROM study_snapshot '
                                                'WHERE owner IN (0,?) ORDER BY source', (owner,))]
        wiki = [dict(r) for r in self.db.execute('SELECT course,checked,stale FROM wiki_reference ORDER BY course')]
        docs = [dict(r) for r in self.db.execute(
            'SELECT origin,COUNT(*) AS total,COUNT(checked) FILTER (WHERE error IS NULL) AS indexed,'
            'COUNT(error) AS failed,COALESCE(SUM(pages) FILTER (WHERE error IS NULL),0) AS pages '
            "FROM study_document WHERE owner IN (0,?) AND (? IS NULL OR audiences='*' OR "
            "instr(','||audiences||',', ','||?||',')>0) GROUP BY origin", (owner, group, group))]
        return dict(sources=rows, wiki=wiki, documents=docs)

    @staticmethod
    def doc_id(owner, origin, course, url):
        return item_id(owner, 'document', origin, course, url)

    def register(self, owner, origin, course, title, url, parent=None, audiences='*', *, digest=None):
        identity = self.doc_id(owner, origin, course, url or (f'{title}:{digest}' if digest else title))
        with self.db:
            self.db.execute('INSERT INTO study_document(id,owner,origin,course,title,url,parent,audiences) '
                            'VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,'
                            'parent=excluded.parent,audiences=excluded.audiences',
                            (identity, owner, origin, course, title, url, parent, audiences))
        return identity

    def document(self, owner, identity):
        row = self.db.execute('SELECT * FROM study_document WHERE id=? AND owner IN (0,?)', (identity, owner)).fetchone()
        return dict(row) if row else None

    def documents(self, owner, *, origin=None, course=None):
        args, conditions = [owner], ['owner IN (0,?)']
        for key, value in (('origin', origin), ('course', course)):
            if value:
                conditions.append(key + '=?')
                args.append(value)
        return [dict(r) for r in self.db.execute('SELECT * FROM study_document WHERE ' + ' AND '.join(conditions)
                                                  + ' ORDER BY course,title,id', args)]

    def _drop_documents(self, owner, origin, course=None, keep=()):
        ids = [r['id'] for r in self.documents(owner, origin=origin, course=course)
               if r['owner'] == owner and r['id'] not in keep]
        for doc_id in ids:
            self.db.execute('DELETE FROM study_passage WHERE document=?', (doc_id,))
            self.db.execute('DELETE FROM study_document WHERE id=?', (doc_id,))

    def reconcile(self, owner, origin, course, keep):
        with self.db:
            self._drop_documents(owner, origin, course, set(keep))

    def forget(self, owner, identity):
        with self.db:
            deleted = self.db.execute("DELETE FROM study_document WHERE owner=? AND id=? AND origin='user'",
                                      (owner, identity))
            if deleted.rowcount:
                self.db.execute('DELETE FROM study_passage WHERE document=?', (identity,))
                return True
            return False

    def index(self, identity, passages):
        """Swap a complete set of pages in one transaction. Never keep half a PDF."""
        if not passages:
            raise SourceError('Нет фрагментов для поиска')
        with self.db:
            updated = self.db.execute('UPDATE study_document SET checked=?, error=NULL, pages=? WHERE id=?',
                                      (stamp(), len({(name, page) for name, page, _ in passages}), identity))
            if not updated.rowcount:
                return
            self.db.execute('DELETE FROM study_vector WHERE document=?', (identity,))
            self.db.execute('DELETE FROM study_passage WHERE document=?', (identity,))
            self.db.executemany('INSERT INTO study_passage(document,filename,page,text) VALUES(?,?,?,?)',
                                ((identity, name, page, text) for name, page, text in passages))

    def file_error(self, identity, message, *, revoked=False):
        with self.db:
            if revoked:
                self.db.execute('DELETE FROM study_vector WHERE document=?', (identity,))
                self.db.execute('DELETE FROM study_passage WHERE document=?', (identity,))
                self.db.execute('UPDATE study_document SET checked=NULL,pages=0 WHERE id=?', (identity,))
            self.db.execute('UPDATE study_document SET error=? WHERE id=?', (message, identity))

    def members(self, owner, identity, group=None):
        """Return names from the authorized index. Archive paths are data, never filesystem paths."""
        doc = self.document(owner, identity)
        if (not doc or doc['error'] or not doc['checked'] or
                doc['audiences'] != '*' and (group or '').split('-')[0] not in doc['audiences'].split(',')):
            return []
        return [dict(row) for row in self.db.execute(
            'SELECT filename,COUNT(DISTINCT page) AS pages FROM study_passage '
            'WHERE document=? GROUP BY filename ORDER BY filename LIMIT 601', (identity,))]

    def search(self, owner, terms, *, courses=(), identities=(), page=None, limit=8, group=None, filename=None):
        """Use only literal prefixes, never pass user input to the FTS query parser."""
        where, args = ['d.owner IN (0,?)', 'd.checked IS NOT NULL', 'd.error IS NULL'], [owner]
        where.append("(d.audiences='*' OR instr(','||d.audiences||',', ','||?||',')>0)")
        args.append((group or '').split('-')[0])
        words = list(dict.fromkeys(t for t in terms if re.fullmatch(r'\w{2,50}', t)))[:24]
        if words:
            where.append('study_passage MATCH ?')
            args.append(' OR '.join(f'"{w}"*' for w in words))
        elif not identities:
            return []
        for column, values in (('d.course', courses), ('d.id', identities)):
            if values:
                where.append(f"{column} IN ({','.join('?' for _ in values)})")
                args.extend(values)
        if page is not None:
            where.append('p.page=?')
            args.append(page)
        if filename is not None:
            where.append('p.filename=?')
            args.append(filename)
        order = 'rank,p.rowid' if words else 'p.rowid'
        sql = ('SELECT d.*,p.filename,p.page,p.text FROM study_passage p JOIN study_document d ON d.id=p.document '
               'WHERE ' + ' AND '.join(where) + f' ORDER BY {order} LIMIT ?')
        return [dict(row) for row in self.db.execute(sql, (*args, limit))]
