"""Durable delivery queue and source checks, sharing the snapshot transaction."""
import sqlite3

from .academic import item_id, shared_item_id
from .catalog import CATALOG
from .model import deadline_label, upcoming


NEW = 'Новое задание'
CHANGED = 'Изменился дедлайн'


def _body(event, topic, subject, task):
    due = deadline_label(task['deadline'])
    if topic.startswith('personal:') and not task['deadline']:
        due = 'срок не указан'
    return f"{event}\n{subject} · {task['title']}\n{due}\n{task['url']}"


class NotificationStore:
    def _assignment_notice(self, user_id, topic, source, identity, subject, task, previous):
        if not previous:
            event = NEW
        elif previous['deadline'] != task['deadline']:
            event = CHANGED
        else:
            # A rename alone is not a new event. Preserve any undelivered event and give
            # its replacement a fresh ID so a sender holding the old row skips it.
            if (previous['title'] == task['title'] and previous['url'] == task['url']
                    and (topic == 'assignment' or previous['label'] == subject)):
                return
            pending = self.connection.execute(
                'SELECT body FROM outbox WHERE user_id=? AND topic=? AND source=? AND item_id=? ORDER BY id DESC LIMIT 1',
                (user_id, topic, source, identity)).fetchone()
            if not pending:
                return
            event = pending['body'].partition('\n')[0]
            if event not in (NEW, CHANGED):
                return
        self._queue(user_id, topic, _body(event, topic, subject, task), source, identity)

    def _queue(self, user_id: int, topic: str, body: str, source=None, identity=None) -> None:
        if identity and (topic == 'assignment' or topic.startswith('personal:')):
            self.connection.execute('DELETE FROM outbox WHERE user_id=? AND topic=? AND item_id=?',
                                    (user_id, topic, identity))
        self.connection.execute('INSERT OR IGNORE INTO outbox(user_id, topic, body, source, item_id) VALUES (?, ?, ?, ?, ?)',
                                (user_id, topic, body, source, identity))

    def pending(self, limit: int = 100, *, after: int = 0) -> list[sqlite3.Row]:
        return self.connection.execute('SELECT * FROM outbox WHERE id>? ORDER BY id LIMIT ?', (after, limit)).fetchall()

    def delivered(self, entry):
        with self.connection as db:
            db.execute('DELETE FROM outbox WHERE id=?', (entry['id'],))
            if entry['topic'].startswith('study:'):
                db.execute('INSERT OR IGNORE INTO academic_notice_sent VALUES (?, ?, ?)',
                           (entry['user_id'], entry['topic'], self._now().date().isoformat()))

    def awaiting_verification(self, entry):
        source = entry['source']
        if not source:
            return False
        owner = 0 if entry['topic'] == 'assignment' else entry['user_id']
        status = self.source_status(source, owner)
        return bool(status and status['access_kind'] == 'unknown' and status['last_success'])

    def _assignment_rows(self, user, topic):
        uid = user['id']
        if topic == 'assignment':
            if user['audience']:
                for task in self.effective_assignment_rows(user['audience'], uid).values():
                    yield shared_item_id(uid, task), CATALOG[task['course']][0], task
        else:
            for task in self.personal_rows(uid):
                if topic == 'personal:' + task['source']:
                    yield item_id(uid, 'personal', task['source'], task['key']), task['label'], task

    def delivery_allowed(self, entry):
        user = self.user(entry['user_id'])
        if not user or not user['notified']:
            return False
        topic, source = entry['topic'], entry['source']
        if topic.startswith('study:'):
            return True
        if topic.startswith('grade:') and source:
            status = self.source_status(source, user['id'])
            return bool(status and status['last_success'] and status['access_kind'] != 'unknown')
        if topic == 'assignment' or topic.startswith('personal:'):
            # Keep visibility checks (including merged tasks) separate from the exact source
            # snapshot. A personal title or date override must not rewrite a source event.
            visible = {(item['id'], item['source']) for item in self.academic.items(user['id'])}
            event = entry['body'].partition('\n')[0]
            if event not in (NEW, CHANGED):
                return False
            now = self._now()
            matches = 0
            for identity, subject, task in self._assignment_rows(user, topic):
                if entry['item_id'] and (entry['item_id'] != identity or source != task['source']):
                    continue
                if source and task['source'] != source:
                    continue
                if (identity, task['source']) not in visible or not upcoming(task['deadline'], now):
                    continue
                if entry['body'] == _body(event, topic, subject, task):
                    matches += 1
            # Older rows have no item ID. Do not send an ambiguous match.
            return matches == 1
        return False

    def discard(self, entry_id: int) -> None:
        with self.connection as db:
            db.execute('DELETE FROM outbox WHERE id = ?', (entry_id,))

    def still_pending(self, entry_id: int) -> bool:
        return self.connection.execute('SELECT 1 FROM outbox WHERE id = ?', (entry_id,)).fetchone() is not None
