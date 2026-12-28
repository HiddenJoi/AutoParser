import sqlite3
import unittest
from unittest.mock import patch

from autoparser import migrations
from autoparser.chat_store import SCHEMA


class FeatureMigrations(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA + '''
            CREATE TABLE personal_tasks (user_id, source, key);
            CREATE TABLE source_status (user_id, source);
            INSERT INTO chats VALUES (1, 'thread', 'Мой чат', '2026-12-01', 9);
        ''')

    def upgrade(self):
        with self.db as db:
            db.execute('BEGIN IMMEDIATE')
            migrations.migrate(db)

    def test_existing_chat_and_revision_survive_incremental_upgrade_and_restart(self):
        with patch.object(migrations, 'STEPS', migrations.STEPS[:1]):
            self.upgrade()
        self.upgrade()
        self.upgrade()
        self.assertEqual(self.db.execute('SELECT title,revision,archived FROM chats').fetchone(), ('Мой чат', 9, 0))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM feature_migrations').fetchone()[0], len(migrations.STEPS))
        self.db.execute('DELETE FROM feature_migrations WHERE number=2')
        self.db.commit()
        with self.assertRaises(RuntimeError):
            self.upgrade()

    def test_failed_upgrade_rolls_back_ddl_and_journal_together(self):
        with patch.object(migrations, 'STEPS', migrations.STEPS + (('CREATE TABLE chats (id TEXT)',),)):
            with self.assertRaises(sqlite3.OperationalError):
                self.upgrade()
        self.assertNotIn('archived', [r[1] for r in self.db.execute('PRAGMA table_info(chats)')])
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='feature_migrations'").fetchall())
        self.upgrade()
