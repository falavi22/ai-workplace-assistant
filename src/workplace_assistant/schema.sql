-- Single source of truth for the database schema. Timestamps are ISO-8601 local time (single time zone).
-- Executed in one transaction by db.init_db(); foreign keys are enabled per connection.

CREATE TABLE IF NOT EXISTS people (
    id    TEXT PRIMARY KEY,           -- short handle, e.g. "alex"
    name  TEXT NOT NULL,
    role  TEXT NOT NULL,
    team  TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS emails (
    id          TEXT PRIMARY KEY,
    sender      TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    recipients  TEXT NOT NULL,        -- JSON list of addresses
    subject     TEXT NOT NULL,
    body        TEXT NOT NULL,
    received_at TEXT NOT NULL,
    analyzed_at TEXT,
    analysis    TEXT                  -- JSON result of the last analysis
);

CREATE TABLE IF NOT EXISTS transcripts (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    meeting_date TEXT NOT NULL,
    attendees    TEXT NOT NULL,       -- JSON list of person ids
    content      TEXT NOT NULL,
    analyzed_at  TEXT,
    analysis     TEXT
);

CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    due_date    TEXT,
    priority    TEXT NOT NULL CHECK (priority IN ('high', 'medium', 'low')),
    status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_progress', 'done', 'cancelled')),
    owner       TEXT,
    source      TEXT NOT NULL DEFAULT 'manual',   -- manual | email:<id> | meeting:<id> | assistant
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT NOT NULL,
    start_at   TEXT NOT NULL,
    end_at     TEXT NOT NULL,
    attendees  TEXT NOT NULL,          -- JSON list of person ids
    location   TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'cancelled')),
    source     TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (end_at > start_at)
);
CREATE INDEX IF NOT EXISTS idx_events_start ON events(start_at);

-- Every proposed mutation of tasks/events. Only an explicit approval executes it.
CREATE TABLE IF NOT EXISTS pending_actions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL CHECK (kind IN ('create_task', 'update_task', 'create_event', 'update_event', 'cancel_event')),
    payload         TEXT NOT NULL,       -- JSON, validated against the kind's schema
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'executed', 'rejected', 'failed', 'expired')),
    validation      TEXT NOT NULL,       -- JSON {errors, warnings, suggestions}
    origin          TEXT NOT NULL CHECK (origin IN ('extraction', 'assistant', 'manual')),
    origin_ref      TEXT,                -- email/transcript/conversation id
    summary         TEXT NOT NULL,       -- human-readable description, generated deterministically
    agent_request   TEXT,                -- serialized framework approval request (assistant origin only)
    agent_notified  INTEGER NOT NULL DEFAULT 0,
    result          TEXT,                -- JSON outcome after execution/rejection
    created_at      TEXT NOT NULL,
    decided_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_actions_status ON pending_actions(status);

CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    event      TEXT NOT NULL,           -- proposed | executed | rejected | failed | expired | email_analyzed | ...
    action_id  INTEGER REFERENCES pending_actions(id),
    detail     TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS conversations (
    id         TEXT PRIMARY KEY,
    session    TEXT NOT NULL,           -- serialized AgentSession
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversation_messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content         TEXT NOT NULL,
    created_at      TEXT NOT NULL
);
