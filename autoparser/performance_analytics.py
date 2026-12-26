"""Local aggregates over the same visible items and grades as the Mini App."""

import json
from collections import defaultdict
from datetime import date, datetime, timedelta

from .catalog import CATALOG
from .course_rules import _fresh
from .grade_questions import grade_sections_for
from .model import MOSCOW, SourceError, now_moscow, upcoming
from .sheets import numeric_score
from .views import grade_setup_hint


def active_sections(database, sources, user, personal_owner_id):
    if grade_setup_hint(user, personal_owner_id):
        return {}
    return {sheet.id: (sheet, status, grades)
            for sheet, hint, status, grades in grade_sections_for(database, sources, user, personal_owner_id, [])
            if not hint and status and status['last_success'] and not status['error']
            and status['access_kind'] != 'unknown'}


def course_finals(sections):
    """Match sheets.final_scores' units, excluding duplicates and stale snapshots."""
    results = defaultdict(list)
    for sheet, status, grades in sections.values():
        if not _fresh(status['last_success']):
            continue
        finals = {m.id for m in sheet.metrics if m.course_final}
        for grade in grades:
            if grade.key not in finals or not (parsed := numeric_score(grade.value or '')):
                continue
            value, unit = parsed
            scale = numeric_score(grade.maximum) if grade.maximum else (100 if unit else 10, unit)
            if (scale and scale[0] > 0 and 0 <= value <= scale[0] and
                    (unit == scale[1] or unit == '%' and scale == (100, ''))):
                results[sheet.course].append(value * 10 / scale[0])
    return {key: values[0] for key, values in results.items() if len(values) == 1}


def period_dates(query, today):
    period = query.get('period', '90days')
    year = today.year if today.month >= 9 else today.year - 1
    presets = {
        '30days': (today - timedelta(days=29), today),
        '90days': (today - timedelta(days=89), today),
        'year': (date(year, 9, 1), date(year + 1, 8, 31)),
        'semester1': (date(year, 9, 1), date(year, 12, 31)),
        'semester2': (date(year + 1, 1, 1), date(year + 1, 6, 30)),
        'module1': (date(year, 9, 1), date(year, 10, 31)),
        'module2': (date(year, 11, 1), date(year, 12, 31)),
        'module3': (date(year + 1, 1, 1), date(year + 1, 3, 31)),
        'module4': (date(year + 1, 4, 1), date(year + 1, 6, 30)),
    }
    if period in presets:
        return period, *presets[period]
    if period == 'custom':
        try:
            start, end = (date.fromisoformat(query[k]) for k in ('start', 'end'))
            if (start.isoformat() == query['start'] and end.isoformat() == query['end']
                    and 2000 <= start.year <= end.year <= 2100 and 0 <= (end - start).days < 366):
                return period, start, end
        except (KeyError, ValueError, TypeError):
            pass
    raise SourceError('Укажи период от 1 до 366 дней в пределах 2000–2100 годов')


def _day(timestamp):
    return datetime.fromisoformat(timestamp).astimezone(MOSCOW).date().isoformat()


def _trends(db, owner_id, sections, start, end):
    series = {}
    for source, (sheet, status, grades) in sections.items():
        labels = {m.id: m.title for m in sheet.metrics}
        labels.update({g.key: g.title for g in grades})
        finals = {m.id for m in sheet.metrics if m.course_final}
        snapshots = db.execute(
            'SELECT day, marks FROM performance_marks WHERE user_id = ? AND source = ? '
            'AND signature = ? AND day BETWEEN ? AND ? ORDER BY day',
            (owner_id, source, status['signature'], start, end))
        history = {row['day']: json.loads(row['marks']) for row in snapshots}
        # Existing installations may have a last successful sync predating this feature.
        last = _day(status['last_success'])
        if start <= last <= end and last not in history:
            history[last] = {g.key: [g.value, g.maximum] for g in grades}
        for day, marks in sorted(history.items()):
            for key, (raw, maximum) in marks.items():
                if key not in labels or not (parsed := numeric_score(raw or '')):
                    continue
                value, unit = parsed
                if maximum:
                    scale = numeric_score(maximum)
                    if not scale or scale[0] <= 0 or (unit != scale[1] and not (unit and scale == (100, ''))):
                        continue
                    limit = float(scale[0])
                else:
                    limit = 100 if unit else 10 if key in finals else None
                if value < 0:
                    continue
                name = ' · '.join(filter(None, (sheet.section, labels[key])))
                chart = series.setdefault((source, key, limit, unit), {
                    'course': sheet.course, 'subject': CATALOG[sheet.course][0], 'name': name,
                    'final': key in finals, 'unit': unit, 'maximum': limit, 'points': [],
                })
                chart['points'].append({'day': day, 'value': float(value)})
    return sorted(series.values(), key=lambda s: (not s['final'], -len(s['points']), s['subject'], s['name']))


def _ranks(db, owner_id, sections, start, end):
    available = {source: sheet.course for source, (sheet, _, _) in sections.items()
                 if any(m.course_final for m in sheet.metrics)}
    ranks = {'group': [], 'cohort': []}
    for row in db.execute('SELECT * FROM performance_ranks WHERE user_id = ? AND day BETWEEN ? AND ? '
                          'ORDER BY day', (owner_id, start, end)):
        required = json.loads(row['sources'])
        if required and available.keys() >= set(required):
            ranks[row['scope']].append({
                'day': row['day'], 'value': row['place'], 'count': row['participants'],
                'subjects': [CATALOG[available[source]][0] for source in required]})
    return ranks


def _activity(database, owner_id, start, end, now):
    from .schedule_routes import study_blocks

    db = database.connection
    days = {}
    months = {}
    first = date.fromisoformat(start)
    subjects = defaultdict(lambda: {'planned': 0, 'seconds': 0})
    for i in range((date.fromisoformat(end) - first).days + 1):
        day = (first + timedelta(days=i)).isoformat()
        days[day] = dict(done=0, attempts=0, sessions=0, seconds=0, planned=0)
        months.setdefault(day[:7], dict(due=0, overdue=0, late=0))
    items = {item['id']: item for item in database.academic.items(owner_id)}
    for item in items.values():
        completed, deadline = item['completed_at'], item['deadline']
        if completed and (day := _day(completed)) in days:
            days[day]['done'] += 1
        if not deadline or deadline[:10] not in days:
            continue
        month = months[deadline[:7]]
        month['due'] += 1
        if completed:
            if not upcoming(deadline, datetime.fromisoformat(completed).astimezone(MOSCOW)):
                month['late'] += 1
        elif not upcoming(deadline, now):
            month['overdue'] += 1
    for attempt in db.execute('SELECT tried_at FROM academic_study_attempts WHERE user_id = ? '
                              'UNION ALL SELECT tried_at FROM learning_responses WHERE user_id = ? '
                              'AND result IS NOT NULL AND tried_at IS NOT NULL', (owner_id, owner_id)):
        if (day := _day(attempt['tried_at'])) in days:
            days[day]['attempts'] += 1
    for block in study_blocks(database, owner_id, start, end):
        key = block['item_id']
        if key in items and (day := _day(block['start'])) in days:
            days[day]['planned'] += block['minutes']
            subjects[items[key]['subject']]['planned'] += block['minutes']
    for row in db.execute('SELECT item_id, scope, source, started_at, seconds FROM focus_sessions '
                          'WHERE user_id = ? AND ended_at IS NOT NULL AND seconds > 0', (owner_id,)):
        key = row['item_id']
        if (key in items and items[key]['scope'] == row['scope'] and items[key]['source'] == row['source']
                and (day := _day(row['started_at'])) in days):
            days[day]['sessions'] += 1
            days[day]['seconds'] += row['seconds']
            subjects[items[key]['subject']]['seconds'] += row['seconds']
    return {
        'days': [{'day': day, **entry} for day, entry in days.items()],
        'months': [{'month': month, **entry} for month, entry in months.items()],
        'time': [{'subject': subject, **entry} for subject, entry in sorted(subjects.items())],
    }


def student_analytics(database, sources, owner_id, personal_owner_id, query):
    now = now_moscow()
    period, first, last = period_dates(query, now.date())
    start, end = first.isoformat(), last.isoformat()
    sections = active_sections(database, sources, database.user(owner_id), personal_owner_id)
    return {
        'period': period, 'start': start, 'end': end, 'today': now.date().isoformat(),
        'trends': _trends(database.connection, owner_id, sections, start, end),
        'ranks': _ranks(database.connection, owner_id, sections, start, end),
        **_activity(database, owner_id, start, end, now),
    }
