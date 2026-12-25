SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_profiles(
 owner_id INTEGER PRIMARY KEY REFERENCES users(id), revision INTEGER NOT NULL,
 config TEXT NOT NULL, templates TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0,
 approval TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_entries(
 id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id), day TEXT NOT NULL,
 project_key TEXT NOT NULL REFERENCES projects(project_key), revision INTEGER NOT NULL DEFAULT 1,
 options TEXT NOT NULL, raw TEXT NOT NULL DEFAULT '', document TEXT NOT NULL DEFAULT '{}',
 review TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL DEFAULT 'draft', origin TEXT NOT NULL DEFAULT 'manual',
 item_id INTEGER, item_url TEXT NOT NULL DEFAULT '', message TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(owner_id,day,project_key)
);
CREATE TABLE IF NOT EXISTS daily_jobs(
 id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id),
 runner_id TEXT NOT NULL, project_key TEXT NOT NULL REFERENCES projects(project_key),
 entry_id TEXT REFERENCES daily_entries(id), kind TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'queued', token TEXT NOT NULL DEFAULT '', payload TEXT NOT NULL,
 message TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '{}',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS daily_job_queue ON daily_jobs(runner_id,status,created_at);
CREATE UNIQUE INDEX IF NOT EXISTS daily_entry_busy ON daily_jobs(entry_id)
 WHERE entry_id IS NOT NULL AND status IN ('queued','running');
CREATE TABLE IF NOT EXISTS daily_schedule(
 owner_id INTEGER NOT NULL REFERENCES users(id), day TEXT NOT NULL, entry_id TEXT REFERENCES daily_entries(id),
 reason TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(owner_id,day)
);
CREATE TABLE IF NOT EXISTS daily_emails(
 id TEXT PRIMARY KEY REFERENCES daily_jobs(id), owner_id INTEGER NOT NULL REFERENCES users(id),
 entry_id TEXT NOT NULL REFERENCES daily_entries(id), status TEXT NOT NULL DEFAULT 'queued',
 attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS daily_mail_pending ON daily_emails(status,next_attempt_at);
"""
