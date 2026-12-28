import re
from datetime import datetime, timedelta

from .model import MOSCOW, SourceError, now_moscow


MINUTE = timedelta(minutes=1)


def cutoff(task):
    """Without a time of day, finish before the date starts in Moscow."""
    if not task.get('deadline'):
        return None
    value = datetime.fromisoformat(task['deadline'])
    return value.astimezone(MOSCOW) if value.tzinfo else value.replace(tzinfo=MOSCOW)


def _reason(task):
    for key, reason in [('focus_active', 'Открыт таймер'), ('deadline_conflict', 'Сверь дату'),
                        ('duplicate_conflict', 'Проверь дубликат'), ('missing_since', 'Сверь задание в Smart LMS'),
                        ('update_failed', 'Источник не обновился')]:
        if task.get(key):
            return reason
    if task['remaining_minutes'] is None:
        return 'Не указана длительность'


def _free_days(calendar, spans, now):
    """Intersect the supplied windows with the same constraints as buildSchedule."""
    prefs = calendar['prefs']
    lessons = (calendar['timetable'] or {}).get('lessons', [])
    exams = {cutoff(row).date() for row in [*calendar['items'], *calendar['exams']]
             if (row.get('exam_id') or row.get('origin') == 'personal') and row.get('deadline')
             and not row.get('completed_at')}
    days = []
    for offset in range(7):
        date = now.date() + timedelta(days=offset)
        if date in exams:
            continue

        def at(time):
            return datetime.fromisoformat(f'{date}T{time}').replace(tzinfo=MOSCOW)

        start, end = at(prefs['start']), at(prefs['end'])
        capacity = prefs['limit']
        busy, onsite = [], []
        for row in calendar['events']:
            if row['start'][:10] == str(date):
                busy.append((datetime.fromisoformat(row['start']), datetime.fromisoformat(row['end'])))
                if row['item_id']:
                    capacity -= row['minutes']
        for row in lessons:
            if row['date'] != str(date):
                continue
            busy.append((at(row['beginLesson']), at(row['endLesson'])))
            location = ' '.join(row.get(key) or '' for key in ('building', 'auditorium', 'kindOfWork'))
            if not re.search('онлайн|online|дистанц|дистант|zoom', location, re.I):
                onsite.append(busy[-1])
        if onsite and prefs['commute']:
            first = min(left for left, _ in onsite)
            last = max(right for _, right in onsite)
            travel = prefs['commute'] * MINUTE
            busy.extend([(first - travel, first), (last, last + travel)])
        slots = []
        busy.sort()
        for left, right in spans:
            cursor, until = max(left, start), min(right, end)
            for begin, finish in busy:
                if cursor >= until:
                    break
                if begin > cursor:
                    slots.append([cursor, min(until, begin)])
                cursor = max(cursor, finish)
            if cursor < until:
                slots.append([cursor, until])
        if slots and capacity > 0:
            days.append(dict(capacity=capacity, slots=slots))
    return days


def _calendar_plan(items, spans, focus, calendar, now):
    days = _free_days(calendar, spans, now)
    identities = {item['id'] for item in items}
    pending = [row for row in calendar['items'] if row['id'] in identities and not row['completed_at']]
    pending.sort(key=lambda row: (row['id'] != focus, cutoff(row) or datetime.max.replace(tzinfo=MOSCOW),
                                  -row.get('priority', 0)))
    blocks, unplanned = [], []
    for task in pending:
        remaining, due = task['remaining_minutes'], cutoff(task)
        reason = _reason(task)
        # Spread exam revision across days first, then fill any remaining capacity.
        spread = bool(task['exam_id'] and remaining and remaining > 45)
        for distribute in ([True, False] if spread else [False]):
            for day in days:
                if reason or not remaining or len(blocks) >= 64:
                    break
                slots = day['slots']
                whole = min(45, remaining, day['capacity'])
                if remaining <= 45:
                    match = next((slot for slot in slots if min(slot[1], due or slot[1]) - slot[0] >= whole * MINUTE), None)
                    if match:
                        slots = [match]
                quota = 45 if distribute else remaining
                for slot in slots:
                    while remaining and quota and len(blocks) < 64:
                        start, end = slot
                        minutes = min(45, quota, remaining, day['capacity'], (min(end, due or end) - start) // MINUTE)
                        if minutes < min(remaining, 15):
                            break
                        finish = start + minutes * MINUTE
                        label = 'Выбранная работа' if task['id'] == focus else 'Ближайший срок' if due else 'Без срока'
                        blocks.append(dict(id=task['id'], title=task['title'], start=start.isoformat(),
                                           end=finish.isoformat(), minutes=minutes, reason=label))
                        slot[0] = finish + 5 * MINUTE
                        day['capacity'] -= minutes
                        quota -= minutes
                        remaining -= minutes
        if remaining != 0:
            row = dict(id=task['id'], title=task['title'], remaining=remaining)
            if reason:
                row['reason'] = reason
            elif due and due <= now:
                row['reason'] = 'Сверь срок сдачи'
            unplanned.append(row)
    return dict(blocks=sorted(blocks, key=lambda row: row['start']), unplanned=unplanned)


def make_plan(items, windows, *, focus=None, now=None, calendar=None):
    now = now or (datetime.fromisoformat(calendar['as_of']) if calendar else now_moscow())
    earliest = now.replace(second=0, microsecond=0) + (-now.minute % 5) * MINUTE if calendar else now
    if not isinstance(windows, list) or not 1 <= len(windows) <= 21:
        raise SourceError('Укажи от 1 до 21 свободного окна')
    spans = []
    for window in windows:
        try:
            start, end = (datetime.strptime(window[key], '%Y-%m-%dT%H:%M').replace(tzinfo=MOSCOW)
                          for key in ('start', 'end'))
        except (KeyError, TypeError, ValueError) as exc:
            raise SourceError('Укажи дату и время каждого свободного окна') from exc
        if start.date() < now.date() or start >= end or end.date() > now.date() + timedelta(days=6):
            raise SourceError('Окна должны быть в пределах ближайших семи дней')
        if end > earliest:
            spans.append((max(start, earliest), end))
    spans.sort()
    if any(before[1] > after[0] for before, after in zip(spans, spans[1:])):
        raise SourceError('Свободные окна пересекаются. Укажи их отдельно.')

    if calendar:
        return _calendar_plan(items, spans, focus, calendar, now)

    # Standalone calculations have no preferences, saved reservations or source
    # state. Keep the original open-window policy for these callers.
    pending = [item for item in items if not item['completed_at']]
    pending.sort(key=lambda item: (item['id'] != focus, item['deadline'] is None, item['deadline'] or '', item['title']))
    remaining = {item['id']: item['duration'] for item in pending if item.get('duration')}
    blocks = []
    for cursor, end in spans:
        for task in pending:
            deadline = task['deadline']
            if not deadline or task['bucket'] == 'overdue':
                until = end
            elif len(deadline) == 10:
                until = min(end, datetime.fromisoformat(deadline).replace(tzinfo=MOSCOW) + timedelta(days=1))
            else:
                until = min(end, datetime.fromisoformat(deadline))
            while remaining.get(task['id']) and cursor < until:
                available_minutes = int((until - cursor).total_seconds() // 60)
                duration = min(available_minutes, remaining[task['id']], 45)
                if duration < min(10, remaining[task['id']]):
                    break
                finish = cursor + timedelta(minutes=duration)
                reason = 'Выбранная работа' if task['id'] == focus else 'Ближайший срок' if deadline else 'Без срока'
                blocks.append({'id': task['id'], 'title': task['title'], 'start': cursor.isoformat(),
                               'end': finish.isoformat(), 'minutes': duration, 'reason': reason})
                remaining[task['id']] -= duration
                cursor = finish + timedelta(minutes=5)
    unplanned = [{'id': item['id'], 'title': item['title'], 'remaining': remaining.get(item['id'])}
                 for item in pending if remaining.get(item['id']) != 0]
    return {'blocks': blocks, 'unplanned': unplanned}
