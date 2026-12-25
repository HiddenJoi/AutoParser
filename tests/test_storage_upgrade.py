import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage

from autoparser.academic import SCHEMA as ACADEMIC_SCHEMA, item_id, version
from autoparser.catalog import CATALOG
from autoparser.model import Assignment, PersonalTask, now_moscow
from autoparser.store import Database, SCHEMA
from autoparser.student_notices import SCHEMA as NOTICE_SCHEMA, enqueue, set_preferences
from autoparser.sync import deliver


class UpgradeTests(unittest.TestCase):
    def test_public_reread_does_not_reclassify_old_private_history(self):
        from autoparser.model import Grade
        uid = 101
        db = Database(':memory:')
        self.addCleanup(db.close)
        db.set_group(uid, '262')
        db.set_credential(uid, b'one', 'account')
        db.set_sheet_preferences(uid, mode='manual')
        db.add_manual_sheet(uid, 'book', 'assignments', {})
        user = db.user(uid)
        for due in ('2026-12-05', '2026-12-06'):
            db.save_personal_tasks(user, 'book', 'Курс', [PersonalTask('1', 'Закрытая работа', due, '')], access_owner=uid)
        for value in ('8', '9'):
            db.save_grades('scores', uid, 'sig', '', b'one', 'cpp', [Grade('1', 'Закрытая оценка', value)],
                           automatic=True, access_owner=uid, google_identity=False)
        self.assertEqual(len(db.academic.changes(uid)), 2)
        db.save_personal_tasks(user, 'book', 'Курс', [PersonalTask('2', 'Открытая работа', None, '')], access_owner=None)
        db.save_grades('scores', uid, 'sig', '', b'one', 'cpp', [Grade('2', 'Открытая оценка', '7')],
                       automatic=True, access_owner=None, google_identity=False)
        db.set_credential(uid, None)
        self.assertEqual(db.academic.items(uid)[0]['title'], 'Открытая работа')
        self.assertEqual(db.read_grades('scores', uid)[0].value, '7')
        self.assertEqual(db.academic.changes(uid), [])
        self.assertEqual(db.pending(), [])

    def test_upgrade_backup_revalidation_and_restart(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = directory / 'autoparser-v2.sqlite3'
        uid, audience = 101, '262-1'
        old_id = item_id(uid, audience, 'cpp', 'hw')
        snapshot = dict(title='Работа', deadline='2027-01-20', source='wiki:cpp', url='https://example.test/hw',
                        subject=CATALOG['cpp'][0])
        original = sqlite3.connect(path)
        original.executescript(SCHEMA + ACADEMIC_SCHEMA + NOTICE_SCHEMA)
        with original:
            original.execute('ALTER TABLE source_status ADD COLUMN access_owner INTEGER')
            original.execute('INSERT INTO users(id,audience) VALUES (?,?)', (uid, audience))
            original.execute("INSERT INTO source_status(source,user_id,last_success) VALUES ('wiki:cpp',0,'2026-11-28')")
            original.execute('INSERT INTO assignments VALUES (?,?,?,?,?,?,?)',
                             ('wiki:cpp', 'cpp', 'hw', '262', snapshot['title'], snapshot['deadline'], snapshot['url']))
            original.execute('INSERT INTO academic_progress VALUES (?,?,?,?,?)',
                             (uid, old_id, audience, 'wiki:cpp', '2026-11-28'))
            original.execute('INSERT INTO academic_entries VALUES (?,?,?,?,?,?,?,?)',
                             (uid, old_id, audience, 'wiki:cpp', '{"duration":20}', 'личное', version(snapshot), '2026-11-28'))
            original.execute('INSERT INTO academic_proposals VALUES (?,?,?,?,?,?,?,?,?,?)',
                             (uid, 'proposal', old_id, version({**snapshot, 'duration': 20}), audience,
                              'wiki:cpp', '{"duration":30}', 'цитата', None, '2026-11-28'))
            original.execute("INSERT INTO source_status(source,user_id,last_success) VALUES ('user-sheet',?,'2026-11-28')", (uid,))
            original.execute("INSERT INTO manual_sheets VALUES (?,'user-sheet','assignments','{}')", (uid,))
            original.execute("INSERT INTO personal_tasks VALUES (?,'user-sheet','k','Курс','Снимок',NULL,'')", (uid,))
            key = 'study:due:' + item_id(0, 'notice', old_id, snapshot['deadline'])
            original.execute('INSERT INTO academic_notice_sent VALUES (?,?,?)', (uid, key, '2026-11-28'))
            original.execute('INSERT INTO outbox(user_id,topic,body) VALUES (?,?,?)', (uid, key, 'напоминание'))
        original.close()
        db = Database(path)
        try:
            item, = db.academic.items(uid)
            self.assertNotEqual(item['id'], old_id)
            self.assertEqual((item['duration'], item['completed_at']), (20, '2026-11-28'))
            self.assertEqual(db.academic.proposal(uid, 'proposal')['target_version'], item['version'])
            self.assertEqual(db.pending()[0]['item_id'], item['id'])
            self.assertEqual(db.connection.execute('SELECT count(*) FROM academic_notice_sent').fetchone()[0], 0)
            self.assertFalse(db.personal_rows(uid))
            # The old fixture lacks a mode flag. Enable its existing manual configuration in the test.
            with db.connection:
                db.connection.execute("UPDATE users SET sheet_mode='manual' WHERE id=?", (uid,))
            db.save_personal_tasks(db.user(uid), 'user-sheet', 'Курс', [PersonalTask('k', 'Снимок', None, '')],
                                   access_owner=None)
            self.assertEqual(len(db.personal_rows(uid)), 1)
        finally:
            db.close()
        reopened = Database(path)
        try:
            self.assertEqual(reopened.connection.execute('PRAGMA user_version').fetchone()[0], 1)
            self.assertEqual(len(reopened.academic.items(uid)), 2)
        finally:
            reopened.close()
        backup, = directory.glob('*.before-access-v1')
        restored_path = directory / 'restored.sqlite3'
        source, target = sqlite3.connect(backup), sqlite3.connect(restored_path)
        try:
            source.backup(target)
            self.assertEqual(target.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertEqual(target.execute('PRAGMA user_version').fetchone()[0], 0)
            self.assertEqual(target.execute('SELECT item_id FROM academic_progress').fetchone()[0], old_id)
        finally:
            source.close()
            target.close()


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_workflow_across_oauth_subgroup_conflict_and_revocation(self):
        from dataclasses import replace
        from autoparser.model import Grade
        uid = 101
        db = Database(':memory:')
        self.addCleanup(db.close)
        db.set_group(uid, '262')
        db.set_sheet_preferences(uid, mode='manual', fio='Имя владельца')
        db.add_manual_sheet(uid, 'open-sheet', 'assignments', {})
        db.save_personal_tasks(db.user(uid), 'open-sheet', 'Курс', [PersonalTask('p', 'Личная', None, '')],
                               access_owner=None)
        db.save_grades('open-grades', uid, 'sig', '', None, 'cpp', [Grade('g', 'Итог', '7')],
                       automatic=True, google_identity=False, access_owner=None)
        date = now_moscow().date() + timedelta(days=3)
        shared = Assignment('cpp', 'hw', '262', 'Общее задание', date.isoformat(), '')
        db.save_assignments('wiki:cpp', [shared])
        item = next(i for i in db.academic.items(uid) if i['source'] == 'wiki:cpp')
        db.academic.set_done(uid, item['id'], True)
        with db.connection:
            db.academic.apply(uid, 'edit', {'deadline': (date + timedelta(days=2)).isoformat(), 'duration': 15},
                              'Моя правка', item)
        db.set_credential(uid, b'one', 'one')
        self.assertEqual(db.read_grades('open-grades', uid)[0].value, '7')
        db.set_group(uid, '262-1')
        shared = replace(shared, deadline=(date + timedelta(days=1)).isoformat())
        db.save_assignments('wiki:cpp', [shared])
        conflict = db.academic.get(uid, item['id'])
        self.assertTrue(conflict['completed_at'])
        self.assertTrue(conflict['deadline_conflict'])
        updated = db.academic.resolve_deadline(uid, item['id'], 'source', conflict['version'])
        self.assertEqual((updated['deadline'], updated['duration']), (shared.deadline, 15))
        db.save_assignments('private', [replace(shared, title='Вариант', audience='262-1')], access_owner=uid)
        variant = next(i for i in db.academic.items(uid) if i['source'] == 'private')
        self.assertNotEqual(variant['id'], item['id'])
        self.assertIsNone(variant['completed_at'])
        old_user = db.user(uid)
        db.set_credential(uid, None)
        db.save_assignments('private', [shared], access_owner=uid, reader_id=uid, reader=old_user)
        self.assertIsNone(db.source_status('private'))
        self.assertTrue(db.academic.get(uid, item['id'])['completed_at'])
        self.assertEqual(len(db.personal_rows(uid)), 1)
        bot = AsyncMock()
        await deliver(db, bot, uid, False)
        bot.send_message.assert_awaited_once()
        self.assertIn('Общее задание', bot.send_message.await_args.args[1])

    async def test_revoking_one_source_keeps_other_sources_and_retries_on_restart(self):
        uid = 101
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'data.sqlite3'
        db = Database(path)
        due = now_moscow() + timedelta(hours=4)
        prefs = dict(digest_hour=-1, quiet_start=0, quiet_end=0, reminders=True)
        try:
            db.set_group(uid, '262')
            db.set_credential(uid, b'private', 'account')
            set_preferences(db, uid, prefs)
            for source in ('public', 'private'):
                for hours in (0, 1):
                    task = Assignment('cpp', source, '262', source, (due + timedelta(hours=hours)).isoformat(), '')
                    db.save_assignments(source, [task], access_owner=uid if source == 'private' else None)
            enqueue(db, uid)
            self.assertEqual(len(db.pending()), 4)
            db.set_credential(uid, None)
            remaining = db.pending()
            self.assertEqual([e['source'] for e in remaining], ['public', 'public'])
            bot = AsyncMock()
            bot.send_message.side_effect = TelegramNetworkError(method=SendMessage(chat_id=uid, text='x'), message='offline')
            await deliver(db, bot, uid, False)
            self.assertEqual(len(db.pending()), 2)
        finally:
            db.close()
        db = Database(path)
        try:
            set_preferences(db, uid, prefs)
            bot = AsyncMock()
            await deliver(db, bot, uid, False)
            self.assertEqual(bot.send_message.await_count, 2)
            self.assertTrue(all('private' not in call.args[1] for call in bot.send_message.await_args_list))
            enqueue(db, uid)
            self.assertFalse(db.pending())
        finally:
            db.close()
