"""One recoverable focus session per student. Durations use the server clock."""
import re
from collections import defaultdict
from datetime import datetime
from statistics import median
from uuid import uuid4

from aiohttp import web

from .academic import item_course
from .model import SourceError, now_moscow


def _seconds(session, now):
    since = session['active_since']
    return session['seconds'] + (max(0, int((now - datetime.fromisoformat(since)).total_seconds())) if since else 0)


def _matches(session, item):
    return item and item['scope'] == session['scope'] and item['source'] == session['source']


def _family(item):
    title = item['title'].casefold()
    for prefix in ('лаборатор', 'домашн', 'эссе', 'проект', 'семинар', 'контрольн', 'тест', 'курсов', 'доклад'):
        if prefix in title:
            return prefix
    return re.sub(r'[\W\d_]+', ' ', title).strip().split(' ')[0]


def estimates(db, owner, items):
    """Use whole completed assignments as samples. Never change a student's stated duration."""
    totals = defaultdict(int)
    for row in db.execute('SELECT item_id, scope, source, SUM(seconds) AS seconds FROM focus_sessions '
                          'WHERE user_id=? AND ended_at IS NOT NULL GROUP BY item_id,scope,source', (owner,)):
        if _matches(row, items.get(row['item_id'])):
            totals[row['item_id']] += row['seconds']
    if not totals:
        return {}
    subjects = {}
    by_kind, by_course = defaultdict(list), defaultdict(list)

    def course(item):
        if item.get('course'):
            return item['course']
        label = item['subject'].casefold()
        if label not in subjects:
            subjects[label] = item_course(item) or label
        return subjects[label]

    for identity, seconds in totals.items():
        other = items[identity]
        if not other['completed_at'] or seconds < 60:
            continue
        key = course(other)
        by_course[key].append(seconds)
        by_kind[key, _family(other)].append(seconds)
    result = {}
    for identity, item in items.items():
        if item['completed_at']:
            continue
        key = course(item)
        similar = by_kind.get((key, _family(item)))
        sample = similar or by_course.get(key)
        if sample:
            result[identity] = dict(minutes=max(1, round(median(sample) / 60)), count=len(sample), similar=bool(similar))
    return result


class Focus:
    def __init__(self, database, owner):
        self.database = database
        self.db = database.connection
        self.owner = owner

    def _active(self):
        return self.db.execute('SELECT * FROM focus_sessions WHERE user_id=? AND ended_at IS NULL',
                               (self.owner,)).fetchone()

    def visible_session(self, items, now=None):
        session = self._active()
        if session and _matches(session, items.get(session['item_id'])):
            return dict(id=session['id'], item_id=session['item_id'], version=session['version'],
                          started_at=session['started_at'], running=bool(session['active_since']),
                          seconds=_seconds(session, now or now_moscow()))

    def status(self, identity=None):
        items = {x['id']: x for x in self.database.academic.items(self.owner)}
        now = now_moscow()
        active = self.visible_session(items, now)
        if not identity and active:
            identity = active['item_id']
        if identity and identity not in items:
            raise web.HTTPNotFound(reason='Задание недоступно.')
        item = items.get(identity)
        total, history = 0, []
        for row in self.db.execute('SELECT * FROM focus_sessions WHERE user_id=? AND item_id=? AND ended_at IS NOT NULL '
                                   'ORDER BY ended_at DESC, rowid DESC', (self.owner, identity)):
            if not _matches(row, item):
                continue
            total += row['seconds']
            if len(history) < 20:
                history.append({k: row[k] for k in ('started_at', 'ended_at', 'seconds')})
        estimate = estimates(self.db, self.owner, items).get(identity) if item else None
        return dict(item=item, active=active, now=now.isoformat(), history=history,
                    seconds=total, estimate=estimate)

    def change(self, body):
        action, identity = body.get('action'), body.get('item_id')
        if action not in ('start', 'pause', 'resume', 'finish', 'discard') or not isinstance(identity, str) or not identity:
            raise SourceError('Проверь действие и задание.')
        with self.db as db:
            db.execute('BEGIN IMMEDIATE')
            items = {x['id']: x for x in self.database.academic.items(self.owner)}
            item = items.get(identity)
            if not item:
                raise web.HTTPNotFound(reason='Задание недоступно.')
            row = self._active()
            now = now_moscow().replace(microsecond=0)
            stamp = now.isoformat()
            if action == 'start':
                if row and not _matches(row, items.get(row['item_id'])):
                    # An inaccessible assignment must neither lock the timer nor leak information.
                    db.execute('DELETE FROM focus_sessions WHERE user_id=? AND id=?', (self.owner, row['id']))
                    row = None
                if row and row['item_id'] != identity:
                    raise web.HTTPConflict(reason='Сначала заверши таймер другого задания.')
                if not row:
                    db.execute('INSERT INTO focus_sessions VALUES (?,?,?,?,?,?,?,NULL,0,1)',
                               (self.owner, uuid4().hex, identity, item['scope'], item['source'], stamp, stamp))
            else:
                if (not row or row['item_id'] != identity or not _matches(row, item) or row['id'] != body.get('id')
                        or type(body.get('version')) is not int or row['version'] != body['version']):
                    raise web.HTTPConflict(reason='Таймер изменился. Обнови состояние.')
                if action == 'discard':
                    db.execute('DELETE FROM focus_sessions WHERE user_id=? AND id=?', (self.owner, row['id']))
                else:
                    if ((action == 'pause' and not row['active_since']) or
                            (action == 'resume' and row['active_since'])):
                        raise web.HTTPConflict(reason='Таймер уже переключён.')
                    seconds = _seconds(row, now)
                    if action == 'finish' and 'seconds' in body:
                        if type(body['seconds']) is not int or not 0 <= body['seconds'] <= seconds:
                            raise SourceError('Можно только уменьшить время сессии.')
                        seconds = body['seconds']
                    db.execute('UPDATE focus_sessions SET active_since=?,ended_at=?,seconds=?,version=version+1 '
                               'WHERE user_id=? AND id=?',
                               (stamp if action == 'resume' else None, stamp if action == 'finish' else None,
                                seconds, self.owner, row['id']))
        return self.status(identity)
