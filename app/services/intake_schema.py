"""Persistent, private story drafts. The runner handles all external side effects."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS story_drafts(
 id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 project_key TEXT NOT NULL REFERENCES projects(project_key), revision INTEGER NOT NULL DEFAULT 1,
 title TEXT NOT NULL, document TEXT NOT NULL DEFAULT '{}', messages TEXT NOT NULL DEFAULT '[]',
 pending TEXT NOT NULL DEFAULT '[]', sources TEXT NOT NULL DEFAULT '[]', review TEXT NOT NULL DEFAULT '{}',
 imported_id INTEGER, created_item INTEGER, item_url TEXT NOT NULL DEFAULT '',
 locked INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS story_owner ON story_drafts(owner_id,updated_at DESC);
CREATE TABLE IF NOT EXISTS story_jobs(
 id TEXT PRIMARY KEY, draft_id TEXT NOT NULL REFERENCES story_drafts(id) ON DELETE CASCADE,
 runner_id TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'queued', progress TEXT NOT NULL DEFAULT '', partial TEXT NOT NULL DEFAULT '',
 token TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS story_waiting ON story_jobs(runner_id,status,created_at);
CREATE UNIQUE INDEX IF NOT EXISTS story_busy ON story_jobs(draft_id) WHERE status IN ('queued','running');
CREATE TABLE IF NOT EXISTS story_assets(
 id TEXT PRIMARY KEY, draft_id TEXT NOT NULL REFERENCES story_drafts(id) ON DELETE CASCADE,
 job_id TEXT REFERENCES story_jobs(id), name TEXT NOT NULL, mime TEXT NOT NULL,
 preview TEXT NOT NULL, raw BLOB, note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS story_workers(
 runner_id TEXT PRIMARY KEY, seen_at TEXT NOT NULL, details TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS story_credentials(
 owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 runner_id TEXT NOT NULL, revision TEXT NOT NULL, key_id TEXT NOT NULL,
 envelope TEXT NOT NULL, updated_at TEXT NOT NULL, suffix TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(owner_id,runner_id)
);
"""
