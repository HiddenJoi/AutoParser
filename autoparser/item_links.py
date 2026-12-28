"""Explicit, reversible links. Only reference visible cards, never copy source content."""
import re
from collections import defaultdict
from difflib import SequenceMatcher

from aiohttp import web

from .model import now_moscow


def _normal(text):
    text = re.sub(r'\b(?:homework|hw|домашн\w*\s+(?:работ\w*|задани\w*)|дз)(?=\b|\d)', 'дз', text.casefold())
    text = re.sub(r'\b(?:лабораторн\w*(?:\s+работ\w*)?|lab|лаба)(?=\b|\d)', 'lab', text)
    return ' '.join(re.findall(r'[^\W\d_]+|\d+', text))


def suggestions(items):
    from .academic import item_course
    groups = defaultdict(list)
    candidates = []
    for item in items:
        if item['completed_at'] or item.get('missing_since'):
            continue
        course = item_course(item) or _normal(item['subject'])
        title = _normal(item['title'])[:200]
        if not course or not title:
            continue
        number = re.findall(r'\d+', title)
        group = groups[course]
        for other, label, digits in group[-50:]:
            if item['source'] == other['source'] or (number and digits and number != digits):
                continue
            same_day = item['deadline'] and item['deadline'][:10] == (other['deadline'] or '')[:10]
            if title == label or ((same_day or number and number == digits)
                                  and SequenceMatcher(None, title, label).ratio() >= .72):
                candidates.append([other['id'], item['id']])
                if len(candidates) >= 20:
                    return candidates
        group.append((item, title, number))
    return candidates


def combine(db, uid, items):
    from .academic import same_value
    index = {item['id']: item for item in items}
    hidden = set()
    for row in db.execute('SELECT * FROM item_links WHERE user_id=? ORDER BY child', (uid,)):
        root, other = index.get(row['main']), index.get(row['child'])
        if (not root or not other or root['source'] != row['main_source']
                or other['source'] != row['child_source']):
            continue
        # The primary card owns status while linked. Splitting restores the original.
        hidden.add(other['id'])
        root.setdefault('linked', []).append({key: other.get(key) for key in (
            'id', 'source', 'title', 'subject', 'deadline', 'deadline_label', 'url', 'version',
            'requirements', 'update_failed', 'missing_since', 'completed_at', 'source_deadline')})
        if (other.get('deadline_conflict') or (other['deadline'] and
                not same_value('deadline', root['deadline'], other['deadline']))):
            root['duplicate_conflict'] = True
    return [item for item in items if item['id'] not in hidden]


def change_link(database, uid, body):
    main, child = body.get('main'), body.get('child')
    if not all(isinstance(k, str) and k for k in (main, child)) or main == child:
        raise web.HTTPBadRequest(reason='Выбери два разных задания.')
    with database.connection as db:
        db.execute('BEGIN IMMEDIATE')
        raw = {item['id']: item for item in database.academic.items(uid, separate=True)}
        if not all(k in raw for k in (main, child)):
            raise web.HTTPNotFound(reason='Задание недоступно.')
        if [raw[k]['version'] for k in (main, child)] != body.get('versions'):
            raise web.HTTPConflict(reason='Задания изменились. Обнови список.')
        existing = db.execute('SELECT main FROM item_links WHERE user_id=? AND child=?', (uid, child)).fetchone()
        if body.get('action') == 'split':
            db.execute('DELETE FROM item_links WHERE user_id=? AND main=? AND child=?', (uid, main, child))
            return
        if body.get('action') != 'link':
            raise web.HTTPBadRequest(reason='Выбери действие со связью.')
        if existing and existing['main'] == main:
            return
        if existing or db.execute('SELECT 1 FROM item_links WHERE user_id=? AND (child=? OR main=?)',
                                  (uid, main, child)).fetchone():
            raise web.HTTPConflict(reason='Сначала раздели уже связанные задания.')
        if any(raw[k]['completed_at'] for k in (main, child)):
            raise web.HTTPConflict(reason='Для объединения открой оба задания снова.')
        if db.execute('SELECT 1 FROM focus_sessions WHERE user_id=? AND item_id=? AND ended_at IS NULL',
                      (uid, child)).fetchone() or db.execute(
                'SELECT 1 FROM schedule_event WHERE user_id=? AND item_id=? AND end>?',
                (uid, child, now_moscow().isoformat())).fetchone():
            raise web.HTTPConflict(reason='У второй работы есть таймер или план. Выбери её основной или заверши их.')
        db.execute('INSERT INTO item_links VALUES (?,?,?,?,?)',
                   (uid, main, child, raw[main]['source'], raw[child]['source']))
