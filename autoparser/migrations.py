"""Feature migrations, executed inside the startup transaction before access revalidation."""

STEPS = (
    (
        "ALTER TABLE chats ADD COLUMN archived INTEGER NOT NULL DEFAULT 0",
        "CREATE INDEX chat_listing ON chats(user_id, archived, updated_at DESC)",
        """CREATE TABLE chat_metrics (
            user_id INTEGER NOT NULL, chat_id TEXT NOT NULL, request_id TEXT NOT NULL,
            model TEXT NOT NULL, elapsed_ms INTEGER NOT NULL, usd REAL, rating INTEGER,
            PRIMARY KEY(user_id, request_id))""",
    ),
    (
        """CREATE TABLE item_links (
            user_id INTEGER NOT NULL, main TEXT NOT NULL, child TEXT NOT NULL,
            main_source TEXT NOT NULL, child_source TEXT NOT NULL,
            PRIMARY KEY(user_id, child))""",
        "CREATE INDEX item_roots ON item_links(user_id, main)",
        """CREATE TABLE missing_lms (
            user_id INTEGER NOT NULL, key TEXT NOT NULL, since TEXT NOT NULL,
            PRIMARY KEY(user_id, key))""",
        """CREATE TRIGGER lms_history_cleanup AFTER DELETE ON personal_tasks
            WHEN OLD.source='hse:smartlms' BEGIN
            DELETE FROM missing_lms WHERE user_id=OLD.user_id AND key=OLD.key;
            END""",
        """CREATE TRIGGER item_link_cleanup AFTER DELETE ON source_status BEGIN
            DELETE FROM item_links WHERE (OLD.user_id=0 OR user_id=OLD.user_id)
            AND (main_source=OLD.source OR child_source=OLD.source);
            END""",
    ),
    (
        """CREATE TABLE grade_links (
            user_id INTEGER NOT NULL, item_id TEXT NOT NULL, source TEXT NOT NULL,
            course TEXT NOT NULL, term TEXT NOT NULL, component TEXT NOT NULL,
            required INTEGER NOT NULL, PRIMARY KEY(user_id, item_id))""",
        """CREATE TRIGGER grade_link_cleanup AFTER DELETE ON source_status BEGIN
            DELETE FROM grade_links WHERE (OLD.user_id=0 OR user_id=OLD.user_id)
            AND source=OLD.source;
            END""",
    ),
)


def migrate(db):
    db.execute("CREATE TABLE IF NOT EXISTS feature_migrations (number INTEGER PRIMARY KEY)")
    done = [row[0] for row in db.execute("SELECT number FROM feature_migrations ORDER BY number")]
    if done != list(range(1, len(done) + 1)) or len(done) > len(STEPS):
        raise RuntimeError("Неподдерживаемая версия миграций AutoParser")
    for number, statements in enumerate(STEPS, 1):
        if number > len(done):
            for sql in statements:
                db.execute(sql)
            db.execute("INSERT INTO feature_migrations VALUES (?)", (number,))
