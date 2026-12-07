"""Persistent, account-owned project conversations and their queued work."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS project_qa_groups (
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL COLLATE NOCASE,
    created_at TEXT NOT NULL,
    UNIQUE(owner_id,name)
);
CREATE TABLE IF NOT EXISTS project_qa_conversations (
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT '新对话',
    custom_title INTEGER NOT NULL DEFAULT 0,
    group_id TEXT REFERENCES project_qa_groups(id) ON DELETE SET NULL,
    project_key TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_project_qa_conversations_owner
    ON project_qa_conversations(owner_id,updated_at DESC,id);

CREATE TABLE IF NOT EXISTS project_qa_turns (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES project_qa_conversations(id) ON DELETE CASCADE,
    runner_id TEXT NOT NULL,
    project_key TEXT NOT NULL DEFAULT '',
    project_keys TEXT NOT NULL DEFAULT '[]',
    question TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('answer','image')),
    status TEXT NOT NULL CHECK(status IN ('queued','running','stopping','stopped','completed','failed')),
    progress TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    claim_token TEXT NOT NULL DEFAULT '',
    model_config TEXT NOT NULL,
    sources TEXT NOT NULL DEFAULT '[]',
    local_context INTEGER NOT NULL DEFAULT 0,
    attempt INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_project_qa_turns_conversation
    ON project_qa_turns(conversation_id,created_at,id);
CREATE INDEX IF NOT EXISTS ix_project_qa_turns_runner
    ON project_qa_turns(runner_id,status,created_at,id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_project_qa_active
    ON project_qa_turns(conversation_id) WHERE status IN ('queued','running','stopping');

CREATE TABLE IF NOT EXISTS project_qa_assets (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES project_qa_conversations(id) ON DELETE CASCADE,
    generated_by TEXT REFERENCES project_qa_turns(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    mime TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    preview TEXT NOT NULL DEFAULT '',
    preview_note TEXT NOT NULL DEFAULT '',
    content BLOB NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_project_qa_assets_conversation
    ON project_qa_assets(conversation_id,created_at,id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_project_qa_generated
    ON project_qa_assets(generated_by) WHERE generated_by IS NOT NULL;

CREATE TABLE IF NOT EXISTS project_qa_inputs (
    turn_id TEXT NOT NULL REFERENCES project_qa_turns(id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES project_qa_assets(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    inherited INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(turn_id,asset_id)
);
CREATE INDEX IF NOT EXISTS ix_project_qa_inputs_asset ON project_qa_inputs(asset_id);
"""
