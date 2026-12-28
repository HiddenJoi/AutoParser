"""Private Mini App conversations. Only completed exchanges enter history."""
import json
from datetime import datetime, timezone
from uuid import uuid4

from aiohttp import web

from .model import SourceError

SCHEMA = '''
CREATE TABLE IF NOT EXISTS chats (
    user_id INTEGER NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, id)
);
CREATE TABLE IF NOT EXISTS chat_turns (
    seq INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, chat_id TEXT NOT NULL,
    request_id TEXT NOT NULL, body TEXT NOT NULL, result TEXT NOT NULL, files TEXT NOT NULL,
    UNIQUE(user_id, request_id)
);
CREATE INDEX IF NOT EXISTS chat_history ON chat_turns(user_id, chat_id, seq);
CREATE TABLE IF NOT EXISTS chat_files (
    user_id INTEGER NOT NULL, chat_id TEXT NOT NULL, id TEXT NOT NULL,
    filename TEXT NOT NULL, size INTEGER NOT NULL, passages TEXT NOT NULL,
    PRIMARY KEY (user_id, chat_id, id)
);
'''

SUMMARY = '''
SELECT id, coalesce(nullif(title, ''), 'Новый чат') AS title, updated_at, revision, archived,
    (SELECT count(*) FROM chat_turns WHERE user_id=c.user_id AND chat_id=c.id) AS turn_count,
    (SELECT count(*) FROM chat_files WHERE user_id=c.user_id AND chat_id=c.id) AS file_count
FROM chats c WHERE user_id=?
'''


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def _dump(data):
    return json.dumps(data, ensure_ascii=False)


def _title(question):
    line = ' '.join(question.split())
    if len(line) <= 60:
        return line
    sentence, separator, _ = line[:61].partition('. ')
    if separator and len(sentence) >= 12:
        return sentence
    return (line[:60].rpartition(' ')[0] or line[:59]) + '…'


class ChatStore:
    def __init__(self, connection, owner):
        self.db = connection
        self.owner = owner
        self.db.create_function('chat_fold', 1, str.casefold, deterministic=True)

    def summaries(self, query, archived, before, limit):
        sql = SUMMARY + ' AND archived=?'
        args = [self.owner, archived]
        if before:
            sql += ''' AND (updated_at, id) < (SELECT updated_at, id FROM chats
                                               WHERE user_id=? AND id=?)'''
            args.extend((self.owner, before))
        if query:
            # SQLite LIKE ignores case for ASCII only. Treat % and _ literally.
            sql += """ AND (instr(chat_fold(coalesce(nullif(title, ''), 'Новый чат')), ?) OR EXISTS (
                SELECT 1 FROM chat_turns t WHERE t.user_id=c.user_id AND t.chat_id=c.id AND
                (instr(chat_fold(json_extract(t.body, '$.question')), ?) OR
                 instr(chat_fold(json_extract(t.result, '$.answer')), ?))))"""
            args.extend([query.casefold()] * 3)
        rows = [dict(row) for row in self.db.execute(
            sql + ' ORDER BY updated_at DESC, id DESC LIMIT ?', (*args, limit + 1))]
        return dict(chats=rows[:limit], before=rows[limit - 1]['id'] if len(rows) > limit else None)

    def _thread(self, chat_id, query='SELECT revision FROM chats WHERE user_id=?'):
        row = self.db.execute(query + ' AND id=?', (self.owner, chat_id)).fetchone()
        if not row:
            raise web.HTTPGone(reason='Чат удалён или недоступен.')
        return row

    def detail(self, chat_id, before=None, limit=20):
        summary = self._thread(chat_id, SUMMARY)
        args = self.owner, chat_id
        files = self.db.execute('SELECT id, filename, size FROM chat_files WHERE user_id=? AND chat_id=? '
                                'ORDER BY rowid', args)
        turns = self.db.execute('''SELECT seq, body, result, files, rating FROM chat_turns t
            LEFT JOIN chat_metrics m USING(user_id, chat_id, request_id)
            WHERE t.user_id=? AND t.chat_id=? AND seq < ? ORDER BY seq DESC LIMIT ?''',
            (*args, before or 2**63 - 1, limit + 1)).fetchall()
        return {**summary, 'files': [dict(row) for row in files],
                'before': turns[limit - 1]['seq'] if len(turns) > limit else None,
                'turns': [dict(body=json.loads(row['body']), result=json.loads(row['result']),
                               files=json.loads(row['files']), rating=row['rating'])
                          for row in reversed(turns[:limit])]}

    def metrics(self):
        return [dict(row) for row in self.db.execute('''
            SELECT model, count(*) AS replies, round(avg(elapsed_ms)) AS avg_ms,
                count(rating) AS rated, sum(rating=1) AS helpful,
                sum(usd) AS estimated_usd, count(*) - count(usd) AS unpriced
            FROM chat_metrics WHERE user_id=? GROUP BY model ORDER BY replies DESC, model''', (self.owner,))]

    def rate(self, chat_id, request_id, rating):
        with self.db:
            if not self.db.execute('UPDATE chat_metrics SET rating=? WHERE user_id=? AND chat_id=? AND request_id=?',
                                   (rating, self.owner, chat_id, request_id)).rowcount:
                raise web.HTTPGone(reason='Ответ недоступен.')

    def archive(self, chat_id, revision, archived):
        with self.db:
            self._touch(chat_id, revision)
            self.db.execute('UPDATE chats SET archived=? WHERE user_id=? AND id=?', (archived, self.owner, chat_id))
        return dict(archived=archived, revision=revision + 1)

    def _insert(self):
        chat_id = str(uuid4())
        self.db.execute('INSERT INTO chats(user_id, id, updated_at) VALUES (?, ?, ?)',
                        (self.owner, chat_id, _now()))
        return chat_id

    def create(self):
        with self.db:
            chat_id = self._insert()
        return self.detail(chat_id)

    def rename(self, chat_id, title):
        with self.db:
            if not self.db.execute('UPDATE chats SET title=?, updated_at=? WHERE user_id=? AND id=?',
                                   (title, _now(), self.owner, chat_id)).rowcount:
                raise web.HTTPGone(reason='Чат удалён или недоступен.')

    def delete(self, chat_id):
        args = self.owner, chat_id
        with self.db:
            self.db.execute('DELETE FROM chats WHERE user_id=? AND id=?', args)
            self.db.execute('DELETE FROM chat_files WHERE user_id=? AND chat_id=?', args)
            self.db.execute('DELETE FROM chat_turns WHERE user_id=? AND chat_id=?', args)
            self.db.execute('DELETE FROM chat_metrics WHERE user_id=? AND chat_id=?', args)

    def _touch(self, chat_id, revision):
        # Never keep SQLite locked during inference or extraction. A second window
        # may have deleted the chat or changed its context while we were waiting.
        if not self.db.execute('UPDATE chats SET revision=revision+1, updated_at=? '
                               'WHERE user_id=? AND id=? AND revision=?',
                               (_now(), self.owner, chat_id, revision)).rowcount:
            self._thread(chat_id)
            raise web.HTTPConflict(reason='Чат изменился. Открой его заново и повтори запрос.')

    def check_revision(self, chat_id, revision):
        row = self._thread(chat_id, 'SELECT revision, archived FROM chats WHERE user_id=?')
        if row['revision'] != revision or row['archived']:
            raise web.HTTPConflict(reason='Чат изменился. Обнови переписку и проверь вложения.')

    def check_upload(self, chat_id, revision):
        self.check_revision(chat_id, revision)
        if self.db.execute('SELECT count(*) FROM chat_files WHERE user_id=? AND chat_id=?',
                           (self.owner, chat_id)).fetchone()[0] >= 5:
            raise SourceError('В чате может быть до пяти файлов. Убери один из них.')

    def attach(self, chat_id, revision, filename, size, passages):
        file_id = str(uuid4())
        with self.db:
            self._touch(chat_id, revision)
            self.db.execute('INSERT INTO chat_files(user_id,chat_id,id,filename,size,passages) VALUES (?,?,?,?,?,?)',
                            (self.owner, chat_id, file_id, filename, size, _dump(passages)))
        return dict(id=file_id, filename=filename, size=size, revision=revision + 1)

    def remove_file(self, chat_id, file_id, revision):
        with self.db:
            self.check_revision(chat_id, revision)
            self._touch(chat_id, revision)
            if not self.db.execute('DELETE FROM chat_files WHERE user_id=? AND chat_id=? AND id=?',
                                   (self.owner, chat_id, file_id)).rowcount:
                raise web.HTTPNotFound(reason='Файл недоступен.')

    def context(self, chat_id, revision):
        if not chat_id:
            return [], []
        self.check_revision(chat_id, revision)
        args = self.owner, chat_id
        files = [dict(id=r['id'], filename=r['filename'], passages=json.loads(r['passages']))
                 for r in self.db.execute('SELECT id, filename, passages FROM chat_files '
                                          'WHERE user_id=? AND chat_id=? ORDER BY rowid', args)]
        active = {f['id'] for f in files}
        history = []
        for row in self.db.execute('SELECT body, result, files FROM chat_turns WHERE user_id=? AND chat_id=? '
                                   'ORDER BY seq DESC LIMIT 32', args):
            # Old replies can quote removed documents. Keep them visible in the
            # transcript, but never feed those exchanges back to the model.
            if all(f['id'] in active for f in json.loads(row['files'])):
                history.append((json.loads(row['body'])['question'], json.loads(row['result'])['answer']))
        # A separate SQLite connection could have committed an upload between
        # these reads. Never hand a mixed snapshot to a provider.
        self.check_revision(chat_id, revision)
        return history[::-1], files

    def replay(self, request_id, body=None):
        previous = self.db.execute('SELECT body, result FROM chat_turns WHERE user_id=? AND request_id=?',
                                   (self.owner, request_id)).fetchone()
        if previous:
            if body is not None and json.loads(previous['body']) != body:
                raise web.HTTPConflict(reason='Этот запрос уже использован для другого сообщения.')
            return json.loads(previous['result'])

    def append(self, body, revision, files, answer):
        with self.db:
            chat_id = body.get('conversation_id') or self._insert()
            self._touch(chat_id, revision)
            title = _title(body['question'])
            row = self.db.execute("UPDATE chats SET title=? WHERE user_id=? AND id=? AND title=''",
                                  (title, self.owner, chat_id))
            if not row.rowcount:
                title = self._thread(chat_id, 'SELECT title FROM chats WHERE user_id=?')['title']
            result = {**answer, 'conversation_id': chat_id, 'title': title, 'revision': revision + 1}
            attached = [{'id': f['id'], 'filename': f['filename']} for f in files]
            self.db.execute('INSERT INTO chat_turns(user_id,chat_id,request_id,body,result,files) VALUES (?,?,?,?,?,?)',
                            (self.owner, chat_id, body['request_id'], _dump(body), _dump(result), _dump(attached)))
            self.db.execute('''INSERT INTO chat_metrics(user_id,chat_id,request_id,model,elapsed_ms,usd)
                               VALUES (?,?,?,?,?,?)''', (self.owner, chat_id, body['request_id'],
                               answer.get('model') or 'search', answer['elapsed_ms'],
                               answer.get('estimated_cost_usd', answer.get('cost_usd'))))
        return result
