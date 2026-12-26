"""Local-only data shared by the study desk, timer and knowledge graph."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS workspace_notes (
    user_id INTEGER NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
    course TEXT NOT NULL, pinned INTEGER NOT NULL, updated_at TEXT NOT NULL, version INTEGER NOT NULL,
    PRIMARY KEY (user_id,id)
);
CREATE TABLE IF NOT EXISTS workspace_links (
    user_id INTEGER NOT NULL, note_id TEXT NOT NULL, kind TEXT NOT NULL, target_id TEXT NOT NULL,
    from_text INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id,note_id,kind,target_id)
);
CREATE INDEX IF NOT EXISTS workspace_incoming ON workspace_links (user_id,kind,target_id);
CREATE TABLE IF NOT EXISTS workspace_edges (
    user_id INTEGER NOT NULL, from_kind TEXT NOT NULL, from_id TEXT NOT NULL, kind TEXT NOT NULL, target_id TEXT NOT NULL,
    PRIMARY KEY (user_id,from_kind,from_id,kind,target_id)
);
CREATE TABLE IF NOT EXISTS workspace_pins (
    user_id INTEGER NOT NULL, kind TEXT NOT NULL, target_id TEXT NOT NULL,
    PRIMARY KEY (user_id,kind,target_id)
);
CREATE TABLE IF NOT EXISTS focus_sessions (
    user_id INTEGER NOT NULL, id TEXT NOT NULL, item_id TEXT NOT NULL, scope TEXT NOT NULL,
    source TEXT NOT NULL, started_at TEXT NOT NULL, active_since TEXT, ended_at TEXT,
    seconds INTEGER NOT NULL CHECK(seconds >= 0), version INTEGER NOT NULL,
    PRIMARY KEY (user_id,id)
);
CREATE UNIQUE INDEX IF NOT EXISTS focus_open ON focus_sessions(user_id) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS focus_task ON focus_sessions(user_id,item_id,ended_at);
CREATE TABLE IF NOT EXISTS graph_dismissals (
    user_id INTEGER NOT NULL, key TEXT NOT NULL, PRIMARY KEY (user_id,key)
);
-- Track first publication separately from repeated re-indexes. Do not copy document content.
CREATE TABLE IF NOT EXISTS workspace_publications (
    document TEXT PRIMARY KEY, published_at TEXT NOT NULL
);
INSERT OR IGNORE INTO workspace_publications SELECT id,checked FROM study_document WHERE checked IS NOT NULL;
CREATE TRIGGER IF NOT EXISTS workspace_first_index AFTER UPDATE OF checked ON study_document
    WHEN new.checked IS NOT NULL AND old.checked IS NULL
BEGIN
    INSERT OR IGNORE INTO workspace_publications VALUES (new.id,new.checked);
END;
CREATE TRIGGER IF NOT EXISTS workspace_unpublish AFTER UPDATE OF checked ON study_document
    WHEN new.checked IS NULL
BEGIN
    DELETE FROM workspace_publications WHERE document=new.id;
END;
CREATE TRIGGER IF NOT EXISTS workspace_remove_publication AFTER DELETE ON study_document
BEGIN
    DELETE FROM workspace_publications WHERE document=old.id;
    DELETE FROM workspace_pins WHERE kind='document' AND target_id=old.id;
    DELETE FROM workspace_links WHERE kind='document' AND target_id=old.id;
    DELETE FROM workspace_edges WHERE (kind='document' AND target_id=old.id)
                                    OR (from_kind='document' AND from_id=old.id);
    DELETE FROM learning_links WHERE kind='document' AND target_id=old.id;
END;
"""
