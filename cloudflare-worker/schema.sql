-- Initial schema for the isolated Cloudflare test deployment.
-- This is deliberately separate from the legacy FadeHost SQLite database.

CREATE TABLE IF NOT EXISTS hs_users (
  telegram_user_id TEXT PRIMARY KEY,
  username TEXT NOT NULL DEFAULT '',
  first_name TEXT NOT NULL DEFAULT '',
  first_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS hs_tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  telegram_user_id TEXT NOT NULL,
  title TEXT NOT NULL,
  due_text TEXT NOT NULL DEFAULT '',
  priority INTEGER NOT NULL DEFAULT 3 CHECK (priority BETWEEN 0 AND 5),
  is_done INTEGER NOT NULL DEFAULT 0 CHECK (is_done IN (0, 1)),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (telegram_user_id) REFERENCES hs_users(telegram_user_id)
);

CREATE INDEX IF NOT EXISTS hs_tasks_user_status
  ON hs_tasks (telegram_user_id, is_done, id DESC);

CREATE TABLE IF NOT EXISTS hs_processed_updates (
  update_id INTEGER PRIMARY KEY,
  status TEXT NOT NULL CHECK (status IN ('processing', 'processed', 'failed')),
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  processed_at TEXT
);

CREATE INDEX IF NOT EXISTS hs_processed_updates_status_started
  ON hs_processed_updates (status, started_at);
