"""Re-check snapshots after a notification has already been selected for delivery."""
from dataclasses import replace
from datetime import datetime, timedelta
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from autoparser.model import Assignment, Grade, PersonalTask
from autoparser.store import Database, grade_label
from autoparser.sync import deliver


class NotificationStoreTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database(':memory:')
        self.addCleanup(self.db.close)
        self.uid = 42
        self.db.set_group(self.uid, '262-1')
        self.now = datetime.fromisoformat('2027-01-15T12:00:00+03:00')
        self.enterContext(patch('autoparser.store.now_moscow', side_effect=lambda: self.now))
        self.task = Assignment('cpp', 'a', '262', 'Старая тема', '2027-01-16', 'https://example.test/old')
        self.bot = AsyncMock()

    async def test_changed_title_and_url_replace_pending_deadline_without_duplicate_delivery(self):
        def save(task):
            self.db.save_assignments('wiki:cpp', [task])

        save(self.task)
        moved = replace(self.task, deadline='2027-01-17')
        save(moved)
        old, = self.db.pending()
        renamed = replace(moved, title='Новая тема')
        save(renamed)
        self.assertFalse(self.db.delivery_allowed(old))
        self.assertFalse(self.db.still_pending(old['id']))
        interim, = self.db.pending()
        self.assertTrue(self.db.delivery_allowed(interim))
        current = replace(renamed, url='https://example.test/new')
        save(current)
        self.assertFalse(self.db.delivery_allowed(interim))
        self.db.discard(interim['id'])
        save(current)
        latest, = self.db.pending()
        self.assertTrue(self.db.delivery_allowed(latest))
        await deliver(self.db, self.bot, self.uid, False)
        self.bot.send_message.assert_awaited_once()
        sent = self.bot.send_message.await_args.args[1]
        self.assertTrue(sent.startswith('Изменился дедлайн\n'))
        self.assertIn('Новая тема\n17.01.2027\nhttps://example.test/new', sent)
        save(replace(current, title='Ещё одна правка'))
        self.assertEqual(self.db.pending(), [])

    async def test_personal_rename_refreshes_pending_new_task_with_no_deadline(self):
        self.db.set_sheet_preferences(self.uid, mode='manual')
        self.db.add_manual_sheet(self.uid, 'user-book', 'assignments', {})
        user = self.db.user(self.uid)

        def save(tasks, label='Курс'):
            self.db.save_personal_tasks(user, 'user-book', label, tasks)

        save([])
        initial = PersonalTask('p', 'До правки', None, 'https://example.test/old')
        save([initial])
        old, = self.db.pending()
        save([replace(initial, title='После правки', url='https://example.test/new')], 'Семинары')
        self.assertFalse(self.db.delivery_allowed(old))
        latest, = self.db.pending()
        self.assertEqual(latest['body'], 'Новое задание\nСеминары · После правки\nсрок не указан\nhttps://example.test/new')
        self.assertTrue(self.db.delivery_allowed(latest))
        await deliver(self.db, self.bot, self.uid, False)
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(self.db.pending(), [])

    async def test_source_deadline_still_controls_delivery_with_private_edits_and_legacy_rows(self):
        self.db.save_assignments('wiki:cpp', [])
        self.db.save_assignments('wiki:cpp', [self.task])
        pending, = self.db.pending()
        legacy = dict(pending, source=None, item_id=None)
        task, = self.db.academic.items(self.uid)
        with self.db.connection:
            self.db.academic.apply(self.uid, task['id'], {'title': 'Личное название', 'deadline': '2027-02-01'},
                                   'my edit', task)
        self.assertTrue(self.db.delivery_allowed(pending))
        self.assertTrue(self.db.delivery_allowed(legacy))
        self.now += timedelta(days=2)
        self.assertFalse(self.db.delivery_allowed(pending))
        self.assertFalse(self.db.delivery_allowed(legacy))
        await deliver(self.db, self.bot, self.uid, False)
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(self.db.pending(), [])

    def test_grade_label_import_remains_available(self):
        self.assertEqual(grade_label(Grade('task', 'Контрольная', '9', '10', 'зачтено')), '9/10 · зачтено')
