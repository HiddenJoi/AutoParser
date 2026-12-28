"""Owner calendar. Imported deadlines and lessons are never mutated by the planner."""
import re
from datetime import date, datetime, timedelta

from aiohttp import web

from .academic import item_course, item_id
from .focus import estimates
from .model import MOSCOW, SourceError, now_moscow
from .student_planning import cutoff
from .study_data import recent


SCHEMA = '''
CREATE TABLE IF NOT EXISTS schedule_pref (
    user_id INTEGER PRIMARY KEY, start TEXT NOT NULL, end TEXT NOT NULL,
    commute INTEGER NOT NULL, max_minutes INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS schedule_event (
    user_id INTEGER NOT NULL, id TEXT NOT NULL, item_id TEXT, source TEXT, scope TEXT,
    title TEXT, start TEXT NOT NULL, end TEXT NOT NULL, version INTEGER NOT NULL,
    PRIMARY KEY (user_id, id),
    CHECK ((item_id IS NULL) != (title IS NULL))
);
CREATE INDEX IF NOT EXISTS schedule_event_window ON schedule_event(user_id, start);
'''

DEFAULTS = {'start': '09:00', 'end': '21:00', 'commute': 30, 'limit': 240}
TIME = re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]')
UUID = re.compile(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}')
FIELDS = ('item_id', 'source', 'scope', 'title', 'start', 'end')


def _preferences(db, uid):
    row = db.execute('SELECT * FROM schedule_pref WHERE user_id = ?', (uid,)).fetchone()
    if not row:
        return DEFAULTS.copy()
    return dict(start=row['start'], end=row['end'], commute=row['commute'], limit=row['max_minutes'])


def _set_preferences(db, uid, body):
    start, end = body.get('start'), body.get('end')
    commute, limit = body.get('commute'), body.get('limit')
    if not all(isinstance(t, str) and TIME.fullmatch(t) for t in (start, end)) or start >= end:
        raise SourceError('Укажи начало и конец дня в формате ЧЧ:ММ по Москве.')
    if type(commute) is not int or not 0 <= commute <= 360:
        raise SourceError('Укажи от 0 до 360 минут на дорогу в одну сторону.')
    if type(limit) is not int or not 1 <= limit <= 1440:
        raise SourceError('Укажи от 1 до 1440 минут самостоятельной работы в день.')
    with db:
        db.execute('INSERT OR REPLACE INTO schedule_pref VALUES (?,?,?,?,?)', (uid, start, end, commute, limit))


def _event_time(value):
    try:
        if not isinstance(value, str) or len(value) > 32:
            raise ValueError
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            raise ValueError
        dt = dt.astimezone(MOSCOW)
        if dt.second or dt.microsecond:
            raise ValueError
        return dt.isoformat(timespec='minutes')
    except (ValueError, OverflowError) as exc:
        raise SourceError('Укажи дату, время и часовой пояс с точностью до минуты.') from exc


def _event_values(change, items):
    start, end = _event_time(change.get('start')), _event_time(change.get('end'))
    if end <= start or start[:10] != end[:10]:
        raise SourceError('Окончание должно быть позже начала в тот же день по Москве.')
    identity = change.get('item_id')
    if identity is not None:
        item = items.get(identity) if isinstance(identity, str) else None
        if not item:
            raise web.HTTPNotFound(reason='Задание больше недоступно.')
        if item['completed_at']:
            raise web.HTTPConflict(reason='Задание уже выполнено. При необходимости открой его снова.')
        # Only store a reference. A revoked source must not leave the task's text in the planner.
        return identity, item['source'], item['scope'], None, start, end
    title = change.get('title')
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 160 or not title.strip().isprintable():
        raise SourceError('Введите название события до 160 символов без переносов строк.')
    return None, None, None, title.strip(), start, end


def _save_events(database, uid, body):
    saves, removals = body.get('save', []), body.get('remove', [])
    if not isinstance(saves, list) or not isinstance(removals, list) or not 1 <= len(saves) + len(removals) <= 64:
        raise SourceError('Выбери от 1 до 64 изменений расписания.')
    with database.connection as db:
        db.execute('BEGIN IMMEDIATE')
        items = {item['id']: item for item in database.academic.items(uid)}
        stale = False
        movable = {}
        if 'plan_version' in body:
            first = body.get('week_start')
            if not isinstance(first, str) or not first or removals:
                raise SourceError('Подбор времени добавляет новые блоки на выбранную неделю.')
            # Compare the same snapshot inside the write transaction. Another tab may
            # have saved this plan, finished a timer or moved an appointment meanwhile.
            snapshot = _week(database, uid, first, items=items)
            stale = snapshot['plan_version'] != body['plan_version']
            movable = {row['id']: row for row in snapshot['misplaced']}
        seen = set()
        for index, change in enumerate(saves + removals):
            if not isinstance(change, dict):
                raise SourceError('Некорректное изменение расписания.')
            key, version = change.get('id'), change.get('version')
            if not isinstance(key, str) or not UUID.fullmatch(key) or key in seen:
                raise SourceError('Для каждого события нужен уникальный идентификатор.')
            if type(version) is not int or version < 0:
                raise SourceError('Не указана версия события.')
            seen.add(key)
            previous = db.execute('SELECT * FROM schedule_event WHERE user_id=? AND id=?', (uid, key)).fetchone()
            if previous and previous['item_id'] and not _visible(previous, items):
                raise web.HTTPNotFound(reason='Событие больше недоступно.')
            if index >= len(saves):
                if not version:
                    raise SourceError('Событие ещё не сохранено.')
                if previous is None:
                    continue
                if previous['version'] != version:
                    raise web.HTTPConflict(reason='Событие изменилось. Обнови расписание.')
                db.execute('DELETE FROM schedule_event WHERE user_id=? AND id=?', (uid, key))
                continue
            fields = _event_values(change, items)
            if previous and previous['version'] == version + 1 and tuple(previous[name] for name in FIELDS) == fields:
                continue  # The same mutation may be retried after a network interruption.
            if 'plan_version' in body:
                # Only an explicitly selected late block may be moved in a preview.
                # Ordinary manual edits continue to use the event version alone.
                old = movable.get(key)
                due = cutoff(items[fields[0]]) if fields[0] else None
                start = datetime.fromisoformat(fields[-2])
                finish = datetime.fromisoformat(fields[-1])
                allowed_move = (change.get('move') is True and old and old['item_id'] == fields[0]
                                and min(fields[-2], old['start']) >= snapshot['as_of']
                                and finish - start == timedelta(minutes=old['minutes']))
                if (stale or not fields[0] or fields[-2] < snapshot['as_of'] or (due and finish > due)
                        or not 0 <= (start.date() - date.fromisoformat(first)).days < 7 or (version and not allowed_move)):
                    raise web.HTTPConflict(reason='Данные изменились. Обнови расписание и подбери время заново.')
            if version != (previous['version'] if previous else 0):
                raise web.HTTPConflict(reason='Событие изменилось. Обнови расписание.')
            db.execute('INSERT OR REPLACE INTO schedule_event VALUES (?,?,?,?,?,?,?,?,?)',
                       (uid, key, *fields, version + 1))


def _visible(event, items):
    if event['item_id'] is None:
        return True
    task = items.get(event['item_id'])
    return bool(task and task['scope'] == event['scope'] and task['source'] == event['source'])


def _events(database, uid, first, last, items):
    rows = database.connection.execute(
        'SELECT * FROM schedule_event WHERE user_id=? AND start>=? AND start<? ORDER BY start,id',
        (uid, str(first), str(last) + 'T23:59:59'))
    for row in rows:
        if not _visible(row, items):
            continue
        task = items.get(row['item_id'])
        minutes = (datetime.fromisoformat(row['end']) - datetime.fromisoformat(row['start'])) // timedelta(minutes=1)
        yield dict(id=row['id'], item_id=row['item_id'], version=row['version'], minutes=minutes,
                   start=row['start'], end=row['end'], title=task['title'] if task else row['title'],
                   subject=task['subject'] if task else '')


def study_blocks(database, user_id, start, end):
    """Planned study minutes for analytics, inclusive Moscow dates, no private appointments."""
    items = {item['id']: item for item in database.academic.items(user_id)}
    return [event for event in _events(database, user_id, start, end, items) if event['item_id']]


def _focus_progress(db, uid, items):
    """Only finished sessions count as work. A paused or running timer stays pending."""
    rows = db.execute(
        'SELECT item_id, scope, source, MAX(ended_at IS NULL) AS active, '
        'SUM(CASE WHEN ended_at IS NOT NULL THEN seconds ELSE 0 END) AS seconds '
        'FROM focus_sessions WHERE user_id=? GROUP BY item_id,scope,source', (uid,))
    return {row['item_id']: (row['seconds'] // 60, bool(row['active'])) for row in rows if _visible(row, items)}


def planning_week(database, uid, now=None):
    """Rolling seven-day snapshot for user-supplied windows and the assistant."""
    now = now or now_moscow()
    return _week(database, uid, now.date().isoformat(), now=now)


def _week(database, uid, first, *, items=None, now=None):
    from .learning import exam_dates

    now = (now or now_moscow()).replace(second=0, microsecond=0)
    try:
        if not first:
            today = now.date()
            first = (today - timedelta(days=today.weekday())).isoformat()
        start = date.fromisoformat(first)
        if start.isoformat() != first:
            raise ValueError
        last = (start + timedelta(days=6)).isoformat()
    except (ValueError, OverflowError) as exc:
        raise SourceError('Укажи начало недели в формате ГГГГ-ММ-ДД.') from exc

    user = database.user(uid)
    group = user['audience'] if user else None
    if items is None:
        items = {item['id']: item for item in database.academic.items(uid)}
    exams = exam_dates(database, uid, items=items.values())
    tasks = {exam['source_id']: exam['id'] for exam in exams if exam['origin'] == 'task'}
    scheduled = {(exam['subject'], exam['title'], exam['deadline'][:16]): exam['id']
                 for exam in exams if exam['origin'] == 'schedule'}
    snapshot = database.study.snapshot('schedule:' + group.split('-')[0]) if group else None
    timetable = None
    if snapshot and snapshot['body']:
        body = snapshot['body']
        lessons = []
        for row in body['lessons']:
            if first <= row['date'] <= last:
                key = (row['discipline'], row['kindOfWork'], row['date'] + 'T' + row['beginLesson'])
                lessons.append(dict(row, exam_id=scheduled.get(key)))
        timetable = dict(checked=snapshot['checked'], stale=bool(snapshot['error'] or not recent(snapshot['checked'], 24)),
                         start=body['start'], end=body['end'], lessons=lessons,
                         released=[span for span in body.get('released', []) if first <= span[0] <= last])
    events = list(_events(database, uid, first, last, items))
    # Do not plan the same work a second time when the student switches weeks.
    allocated, usable, past = {}, {}, {}
    misplaced = []
    reservations = []
    for row in database.connection.execute(
            'SELECT * FROM schedule_event WHERE user_id=? AND item_id IS NOT NULL ORDER BY start,id', (uid,)):
        if not _visible(row, items):
            continue
        key = row['item_id']
        begin, end = datetime.fromisoformat(row['start']), datetime.fromisoformat(row['end'])
        minutes = (end - begin) // timedelta(minutes=1)
        if end <= now:
            past[key] = past.get(key, 0) + minutes
            continue
        # Elapsed time in an ongoing block can already be in the focus total.
        cursor = max(now, begin)
        future = (end - cursor) // timedelta(minutes=1)
        deadline = cutoff(items[key])
        credited = max(0, (min(end, deadline or end) - cursor) // timedelta(minutes=1))
        allocated[key] = allocated.get(key, 0) + future
        usable[key] = usable.get(key, 0) + credited
        reservations.append((row['id'], row['version']))
        if future > credited and not items[key]['completed_at']:
            misplaced.append(dict(id=row['id'], item_id=key, version=row['version'], start=row['start'],
                                  end=row['end'], minutes=minutes, unusable_minutes=future - credited))
    keys = ('id', 'title', 'subject', 'deadline', 'deadline_conflict', 'duplicate_conflict', 'completed_at',
            'duration', 'update_failed', 'missing_since')
    expected = estimates(database.connection, uid, items)
    progress = _focus_progress(database.connection, uid, items)
    cards = []
    for identity, item in items.items():
        hint = expected.get(identity) if not item.get('duration') else None
        if hint and (not hint['similar'] or hint['count'] < 2):
            hint = None
        focused, active = progress.get(identity, (0, False))
        cards.append({key: item.get(key) for key in keys} | dict(
            course=item_course(item), exam_id=tasks.get(identity), estimate=hint,
            focused_minutes=focused, focus_active=active))
    result = dict(group=group, timetable=timetable, prefs=_preferences(database.connection, uid), events=events,
                  items=cards, exams=[exam for exam in exams if exam['origin'] == 'personal'])
    # Do not stale a preview merely because a minute of an ongoing reservation elapsed.
    result.update(plan_version=item_id(uid, 'schedule-plan', first, result, reservations, past), allocated=allocated,
                  usable=usable, misplaced=misplaced, as_of=now.isoformat(timespec='minutes'))
    for card in cards:
        key, worked = card['id'], card['focused_minutes']
        target = card['duration'] or (card['estimate'] or {}).get('minutes')
        left = max(0, target - worked - usable.get(key, 0)) if target else None
        card.update(remaining_minutes=0 if card['completed_at'] else left,
                    missed_minutes=min(left or 0, max(0, past.get(key, 0) - worked)) if not card['completed_at'] else 0,
                    overrun_minutes=max(0, worked - target) if target else 0)
    return result


def add_schedule_routes(app, database, sources, owner_id, personal_owner_id, json_object):
    async def week(request):
        from .agenda import prioritize_calendar
        snapshot = _week(database, owner_id, request.query.get('start'))
        return web.json_response(prioritize_calendar(snapshot, database, sources, owner_id, personal_owner_id))

    async def preferences(request):
        _set_preferences(database.connection, owner_id, await json_object(request))
        return web.json_response({})

    async def events(request):
        _save_events(database, owner_id, await json_object(request))
        return web.json_response({})

    app.router.add_get('/api/schedule', week, allow_head=False)
    app.router.add_post('/api/schedule/preferences', preferences)
    app.router.add_post('/api/schedule/events', events)
