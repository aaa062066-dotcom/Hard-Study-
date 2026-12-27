-- Short-lived per-user state for guided task edit and postpone conversations.
CREATE TABLE IF NOT EXISTS hs_legacy_task_sessions (
  user_id TEXT PRIMARY KEY,
  task_id INTEGER NOT NULL,
  action TEXT NOT NULL CHECK (action IN ('add','edit','postpone')),
  step TEXT NOT NULL,
  draft_title TEXT NOT NULL DEFAULT '',
  draft_due TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS hs_legacy_task_sessions_expiry
  ON hs_legacy_task_sessions(expires_at);
