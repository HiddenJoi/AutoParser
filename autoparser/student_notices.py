from datetime import datetime, time, timedelta

from .academic import item_id
from .model import MOSCOW, now_moscow


SCHEMA = '''
CREATE TABLE IF NOT EXISTS academic_notice_preferences (
    user_id INTEGER PRIMARY KEY, digest_hour INTEGER NOT NULL, quiet_start INTEGER NOT NULL,
    quiet_end INTEGER NOT NULL, reminders INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS academic_notice_sent (
    user_id INTEGER NOT NULL, key TEXT NOT NULL, day TEXT NOT NULL, PRIMARY KEY(user_id, key)
);
'''


def preferences(database, user_id):
    row = database.connection.execute('SELECT * FROM academic_notice_preferences WHERE user_id = ?', (user_id,)).fetchone()
    fields = ('digest_hour', 'quiet_start', 'quiet_end', 'reminders')
    return {key: row[key] for key in fields} if row else dict(zip(fields, (-1, 22, 8, 0)))


def set_preferences(database, user_id, values):
    with database.connection as db:
        db.execute('INSERT OR REPLACE INTO academic_notice_preferences VALUES (?, ?, ?, ?, ?)',
                   (user_id, values['digest_hour'], values['quiet_start'], values['quiet_end'], values['reminders']))


def quiet(now, settings):
    start, end = settings['quiet_start'], settings['quiet_end']
    return start <= now.hour < end if start <= end else now.hour >= start or now.hour < end


def reminders(items, now):
    for item in items:
        deadline = item['deadline']
        if not deadline or item['completed_at'] or item.get('missing_since') or item.get('deadline_conflict') or item.get('duplicate_conflict'):
            continue
        if len(deadline) == 10:
            # A day-only deadline is never displayed as a deadline at midnight.
            due = datetime.combine(datetime.fromisoformat(deadline), time.max, tzinfo=MOSCOW)
        else:
            due = datetime.fromisoformat(deadline)
        if timedelta(0) < due - now <= timedelta(hours=24):
            key = item_id(0, 'notice', item['id'], deadline)
            yield f'study:due:{key}', item, f"Скоро сдача\n{item['subject']} · {item['title']}\n{item['deadline_label']}"


def enqueue(database, user_id, now=None):
    user = database.user(user_id)
    if user and not user['notified']:
        return
    now = now or now_moscow()
    settings = preferences(database, user_id)
    if (settings['digest_hour'] == -1 and not settings['reminders']) or quiet(now, settings):
        return
    items = database.academic.items(user_id)
    day = now.date().isoformat()
    candidates = list(reminders(items, now)) if settings['reminders'] else []
    if settings['digest_hour'] != -1 and settings['digest_hour'] <= now.hour < settings['digest_hour'] + 4:
        if digest_body(items):
            candidates.append((f'study:digest:{day}', None, ''))
    with database.connection as db:
        cutoff = (now.date() - timedelta(days=60)).isoformat()
        db.execute('DELETE FROM academic_notice_sent WHERE user_id = ? AND day < ?', (user_id, cutoff))
        for key, item, body in candidates:
            if not db.execute('SELECT 1 FROM academic_notice_sent WHERE user_id=? AND key=?', (user_id, key)).fetchone():
                database._queue(user_id, key, body, item['source'] if item else None, item['id'] if item else None)


def delivery(database, entry, now=None):
    now = now or now_moscow()
    settings = preferences(database, entry['user_id'])
    topic = entry['topic']
    if topic.startswith('study:digest:'):
        active = (settings['digest_hour'] != -1 and topic.endswith(now.date().isoformat())
                  and now.hour < settings['digest_hour'] + 4)
        if active and now.hour < settings['digest_hour']:
            return 'wait', ''
        body = digest_body(database.academic.items(entry['user_id'])) if active else ''
    else:
        body = next((message for key, _, message in reminders(database.academic.items(entry['user_id']), now)
                     if key == topic), '') if settings['reminders'] else ''
    if not body:
        return 'drop', ''
    return ('wait' if quiet(now, settings) else 'send'), body


def delivery_status(database, entry, now=None):
    return delivery(database, entry, now)[0]


def digest_body(items):
    groups = {key: [] for key in ('today', 'overdue', 'upcoming')}
    for item in items:
        if item['bucket'] in groups:
            groups[item['bucket']].append(item)
    today, debts, later = groups.values()
    debts.reverse()
    # Reserve room for the next deadline even when the backlog is large.
    debt_count = min(len(debts), max(0, 5 - len(today) - bool(later)))
    chosen = today[:5] + debts[:debt_count] + later[:max(0, 5 - len(today) - debt_count)]
    if not chosen:
        return ''
    labels = {'today': 'Сегодня', 'overdue': 'Долг', 'upcoming': 'Далее'}
    lines = ['Учебная сводка']
    for item in chosen:
        verify = any(item.get(k) for k in ('missing_since', 'deadline_conflict', 'duplicate_conflict', 'update_failed'))
        lines.append(f"• {labels[item['bucket']]} · {item['title'][:140]} · {item['deadline_label']}"
                     + (' · сверь с источником' if verify else ''))
    for key, rows in groups.items():
        extra = len(rows) - sum(item['bucket'] == key for item in chosen)
        if extra:
            lines.append(f'{labels[key]} · ещё {extra}')
    return '\n'.join(lines)
