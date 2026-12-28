"""Owner dashboard. Derive recommendations from visible records and the grade simulator."""
import re
from collections import defaultdict
from datetime import timedelta

from aiohttp import web

from .academic import item_course
from .assistant_lookup import available_minutes
from .catalog import CATALOG
from .item_links import change_link, suggestions
from .model import SourceError, now_moscow
from .performance import simulator
from .study_data import SMART, recent


def source_health(database, uid):
    user = database.user(uid)
    group = user['audience'].split('-')[0] if user and user['audience'] else None
    status = database.study.status(uid, group=group or '')
    rows = []

    def add(name, checked, error, hours, count=None):
        state = ('error' if error else 'unknown' if not checked else
                 'ok' if recent(checked, hours) else 'stale')
        rows.append(dict(name=name, checked=checked, state=state, count=count))

    snapshots = {r['source']: r for r in status['sources']}
    for source, label in [(SMART, 'SmartLMS'), ('schedule:' + (group or ''), 'Расписание ВШЭ')]:
        row = snapshots.get(source, {})
        data = database.study.snapshot(source, uid if source == SMART else 0)
        body = (data or {}).get('body') or {}
        count = (sum(bool(e.get('due')) for e in body.get('events', [])) if source == SMART
                 else len(body.get('lessons', [])))
        add(label, row.get('checked'), row.get('error'), 24, count if row.get('checked') else None)
    for source, row in snapshots.items():
        if source.startswith('pad:'):
            add('ПАД · ' + source[4:], row['checked'], row['error'], 168)
    for row in status['wiki']:
        add('Справочник · ' + CATALOG.get(row['course'], (row['course'],))[0],
            row['checked'], row['stale'], 168)
    for row in database.connection.execute(
            'SELECT * FROM source_status WHERE (user_id=? OR (user_id=0 AND '
            '(access_owner IS NULL OR access_owner=?))) AND source!=? ORDER BY source', (uid, uid, SMART)):
        name = row['source']
        if name.startswith('wiki:'):
            label = 'Wiki · ' + CATALOG.get(name[5:], (name[5:],))[0]
        elif row['signature']:
            label = 'Оценки · ' + name
        else:
            label = 'Задания · ' + name
        # Do not publish raw diagnostic strings, remote URLs, credentials or other groups' counts.
        add(label, row['last_success'], row['error'] or row['access_kind'] == 'unknown', 24)
    for document in status['documents']:
        label = {'wiki': 'Файлы Wiki', 'wiki-drive': 'Папки Google Drive', 'user': 'Личные файлы',
                 'lms': 'Файлы SmartLMS'}.get(document['origin'], document['origin'])
        rows.append(dict(name=label, checked=None, count=document['total'],
                         state='error' if document['failed'] else
                         'incomplete' if document['indexed'] < document['total'] else 'indexed',
                         indexed=document['indexed'], failed=document['failed']))
    return rows


def component_info(result, component):
    if result['status'] != 'ok' or result.get('published') is not None:
        return None
    row = next((r for r in result['components'] if r['id'] == component), None)
    if not row:
        return None
    return dict(name=row['name'], gain=row['gain'], scale=result['scale'], freshness=result['freshness'],
                threshold=row.get('minimum'), observed=row.get('observed'))


def attach_impacts(database, sources, uid, personal_owner, items):
    by_id = {i['id']: i for i in items if not i['completed_at']}
    cache = {}
    for link in database.connection.execute('SELECT * FROM grade_links WHERE user_id=?', (uid,)):
        item = by_id.get(link['item_id'])
        if (not item or item['source'] != link['source'] or
                item_course(item) not in (None, link['course'])):
            continue
        course, term = link['course'], link['term']
        key = course, term
        if key not in cache:
            try:
                cache[key] = simulator(database, sources, uid, personal_owner, dict(course=course, term=term))
            except (SourceError, OSError):
                cache[key] = {'status': 'unavailable'}
        item['impact'] = dict(course=course, term=term, component=link['component'], required=bool(link['required']),
                              estimate=component_info(cache[key], link['component']))


def impact_order(item):
    impact = item.get('impact') or {}
    estimate = impact.get('estimate') or {}
    points = float(estimate.get('gain', 0)) / max(1, float(estimate.get('scale', 1)))
    mandatory = impact.get('required') or float(estimate.get('threshold') or 0) > 0
    return (not mandatory, -points, item['title'])


def prioritize_calendar(calendar, database, sources, uid, personal_owner):
    # Expose only a tie-break order. Dates outrank grade estimates and
    # aggregate components are not attributed to individual assignments.
    if not database.connection.execute('SELECT 1 FROM grade_links WHERE user_id=? LIMIT 1', (uid,)).fetchone():
        return calendar
    tasks = database.academic.items(uid)
    attach_impacts(database, sources, uid, personal_owner, tasks)
    ranked = sorted((t for t in tasks if t.get('impact')), key=impact_order)
    priorities = {t['id']: len(ranked) - i for i, t in enumerate(ranked)
                  if not impact_order(t)[0] or impact_order(t)[1] < 0}
    for task in calendar['items']:
        task['priority'] = priorities.get(task['id'], 0)
    return calendar


def set_impact(database, sources, uid, personal_owner, body):
    with database.connection as db:
        db.execute('BEGIN IMMEDIATE')
        item = database.academic.get(uid, body.get('id'))
        if not item:
            raise web.HTTPNotFound(reason='Задание недоступно.')
        if item['version'] != body.get('version'):
            raise web.HTTPConflict(reason='Задание изменилось. Обнови список.')
        if body.get('remove') is True:
            db.execute('DELETE FROM grade_links WHERE user_id=? AND item_id=?', (uid, item['id']))
            return
        if item['completed_at']:
            raise web.HTTPConflict(reason='Задание уже выполнено. Обнови список.')
        course, term, component = (body.get(key) for key in ('course', 'term', 'component'))
        required = body.get('required', False)
        if (type(required) is not bool or not all(isinstance(s, str) and s for s in (course, term, component))
                or item_course(item) not in (None, course)):
            raise SourceError('Проверь предмет, период и работу.')
        result = simulator(database, sources, uid, personal_owner, dict(course=course, term=term))
        if not component_info(result, component):
            raise SourceError('Для этой работы сейчас нет доступного расчёта.')
        db.execute('INSERT OR REPLACE INTO grade_links VALUES (?,?,?,?,?,?,?)',
                   (uid, item['id'], item['source'], course, term, component, required))


def dashboard(database, sources, uid, personal_owner, items):
    attach_impacts(database, sources, uid, personal_owner, items)
    for item in items:
        item['course_hint'] = item_course(item)
    return dict(pairs=suggestions(items), health=source_health(database, uid),
                courses={k: v[0] for k, v in CATALOG.items()})


def add_agenda_routes(app, database, sources, uid, personal_owner, json_object):
    async def links(request):
        change_link(database, uid, await json_object(request))
        return web.json_response({'ok': True})

    async def impact(request):
        set_impact(database, sources, uid, personal_owner, await json_object(request))
        return web.json_response({'ok': True})

    app.router.add_post('/api/agenda/links', links)
    app.router.add_post('/api/agenda/impact', impact)


def study_materials(database, uid, focus, course):
    from .workspace import Desk

    desk = Desk(database, uid)
    refs = desk.resources()
    task = ('item', focus)
    if task not in refs:
        return None
    # Direct links and shared topics are evidence. Keep other course files separate.
    links = defaultdict(set)
    for left, right in desk.edges():
        if left in refs and right in refs:
            links[left].add(right)
            links[right].add(left)
    related = set(links[task])
    for key in links[task]:
        if key[0] == 'topic':
            related.update(links[key])
    rows = []
    for key, entry in refs.items():
        if key[0] not in ('note', 'material', 'document'):
            continue
        if key in related or (course and course == entry['course']):
            rows.append(dict(kind=key[0], id=key[1], title=entry['title'], linked=key in related))
    rows.sort(key=lambda r: (not r['linked'], r['title'].casefold()))
    return dict(kind='materials', course=course, title=refs[task]['title'], rows=rows[:5])


def study_actions(database, sources, uid, personal_owner, body, state, result):
    """Only trusted navigation hints. No model-produced operations or persistent changes."""
    query = body['question'].casefold()
    if body.get('document_id') or re.search(r'чуж|одногрупп|однокурс|парол|токен|ключ.{0,6}api', query):
        return result
    course = state.get('course')
    if course not in CATALOG:
        course = None
    actions = []
    focus = state.get('focus')
    if focus and re.search(r'материал|конспект|лекци|файл|что почитать', query):
        resources = study_materials(database, uid, focus, course)
        if resources:
            actions.append(resources)
    if re.search(r'разбер\w* ошиб|ошиб.{0,40}похож|почему я ошиб|мои ошиб', query):
        actions.append(dict(kind='errors', course=course))
    elif re.search(r'подготов|повтор|готовност', query):
        actions.append(dict(kind='recent' if 'лекци' in query else 'mastery', course=course))
    if re.search(r'повлия|влияни|важнее.{0,20}(?:оцен|балл)|приоритет', query):
        items = [i for i in database.academic.items(uid) if not i['completed_at']
                 and (not course or item_course(i) == course)]
        attach_impacts(database, sources, uid, personal_owner, items)
        ranked = sorted((i for i in items if i.get('impact', {}).get('estimate')), key=impact_order)
        actions.append(dict(kind='impact', course=course, rows=[
            dict(title=i['title'], **i['impact']) for i in ranked[:5]]))
    if re.search(r'что (?:можно )?сделать за|\bплан(?:а|ом|ир\w*)?\b|наверст|заняться|распредели|успею|'
                 r'пропустил|разбей по дням|подготов.{0,30}(?:экзамен|зач[её]т|сесси)', query):
        params = dict(kind='plan', minutes=available_minutes(query), course=course, focus=focus,
                      subject=CATALOG[course][0] if course else None)
        if re.search(r'пропустил|наверст', query):
            days = re.search(r'(\d{1,2}|два|три|четыре|пять|семь)\s+д(?:ня|ней)', query)
            number = days[1] if days else ''
            period = int(number) if number.isdigit() else {'два': 2, 'три': 3, 'четыре': 4, 'пять': 5}.get(number, 7)
            params['days'] = min(31, max(1, period))
            changes = database.academic.changes(uid, courses=[course] if course else (), limit=5,
                                                since=now_moscow() - timedelta(days=params['days']))
            params['changes'] = [dict(title=row['title'], field=row['field']) for row in changes]
        actions.append(params)
    return {**result, 'actions': actions} if actions else result
