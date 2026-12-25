from datetime import datetime, timedelta

from .model import MOSCOW, SourceError, now_moscow


def make_plan(items, windows, *, focus=None, now=None):
    now = now or now_moscow()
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
        if end > now:
            spans.append((max(start, now), end))
    spans.sort()
    if any(before[1] > after[0] for before, after in zip(spans, spans[1:])):
        raise SourceError('Свободные окна пересекаются. Укажи их отдельно.')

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
