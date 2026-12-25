-- Safe, namespaced landing schema for importing the legacy assistant_app.py database.
-- Deliberately does NOT reuse hs_tasks or hs_users: those names belong to the isolated
-- test bot and have incompatible columns. No existing test or legacy data is modified.

CREATE TABLE IF NOT EXISTS hs_legacy_import_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_name TEXT NOT NULL,
  source_fingerprint TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('started','validated','completed','failed')),
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  completed_at TEXT,
  details TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS hs_legacy_users (
  user_id TEXT PRIMARY KEY,
  username TEXT NOT NULL DEFAULT '',
  first_name TEXT NOT NULL DEFAULT '',
  first_seen TEXT NOT NULL DEFAULT '',
  last_seen TEXT NOT NULL DEFAULT '',
  is_blocked INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS hs_legacy_admins (
  user_id TEXT PRIMARY KEY,
  role TEXT NOT NULL DEFAULT 'admin',
  added_by TEXT NOT NULL DEFAULT '0',
  added_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS hs_legacy_settings (
  setting_key TEXT PRIMARY KEY,
  setting_value TEXT NOT NULL,
  updated_by TEXT NOT NULL DEFAULT '0',
  updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS hs_legacy_tasks (
  id INTEGER PRIMARY KEY,
  user_id TEXT NOT NULL,
  title TEXT NOT NULL,
  due_text TEXT NOT NULL DEFAULT '',
  priority INTEGER NOT NULL DEFAULT 3,
  is_done INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS hs_legacy_tasks_user_status
  ON hs_legacy_tasks(user_id, is_done, due_text, id);

CREATE TABLE IF NOT EXISTS hs_legacy_profiles (
  user_id TEXT PRIMARY KEY,
  full_name TEXT NOT NULL DEFAULT '',
  university TEXT NOT NULL DEFAULT '',
  department TEXT NOT NULL DEFAULT '',
  stage TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS hs_legacy_notes (
  id INTEGER PRIMARY KEY,
  user_id TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT 'ملاحظة',
  body TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS hs_legacy_notes_user
  ON hs_legacy_notes(user_id, id);

CREATE TABLE IF NOT EXISTS hs_legacy_calendar (
  id INTEGER PRIMARY KEY,
  user_id TEXT NOT NULL,
  task_id INTEGER,
  title TEXT NOT NULL,
  event_date TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS hs_legacy_calendar_user_date
  ON hs_legacy_calendar(user_id, event_date);

CREATE TABLE IF NOT EXISTS hs_legacy_task_reminder_settings (
  id INTEGER PRIMARY KEY,
  task_id INTEGER NOT NULL,
  user_id TEXT NOT NULL,
  offset_minutes INTEGER NOT NULL,
  disable_notification INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS hs_legacy_reminder_settings_task
  ON hs_legacy_task_reminder_settings(task_id, user_id);

CREATE TABLE IF NOT EXISTS hs_legacy_task_reminder_queue (
  id INTEGER PRIMARY KEY,
  setting_id INTEGER NOT NULL,
  task_id INTEGER NOT NULL,
  user_id TEXT NOT NULL,
  remind_at TEXT NOT NULL,
  sent_at TEXT NOT NULL DEFAULT '',
  last_attempt_at TEXT NOT NULL DEFAULT '',
  attempts INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS hs_legacy_reminder_queue_due
  ON hs_legacy_task_reminder_queue(sent_at, remind_at, last_attempt_at);

CREATE TABLE IF NOT EXISTS hs_legacy_task_reminders (
  id INTEGER PRIMARY KEY,
  task_id INTEGER NOT NULL,
  user_id TEXT NOT NULL,
  reminder_type TEXT NOT NULL,
  remind_at TEXT NOT NULL,
  sent_at TEXT NOT NULL DEFAULT '',
  last_attempt_at TEXT NOT NULL DEFAULT '',
  attempts INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS hs_legacy_task_reminders_due
  ON hs_legacy_task_reminders(sent_at, remind_at, last_attempt_at);

CREATE TABLE IF NOT EXISTS hs_legacy_audit (
  id INTEGER PRIMARY KEY,
  actor_id TEXT NOT NULL,
  action TEXT NOT NULL,
  details TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS hs_legacy_errors (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  message TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT ''
);
