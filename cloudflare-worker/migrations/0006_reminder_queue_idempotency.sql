-- Prevent duplicate scheduled reminder entries when cron executions overlap.
-- The imported legacy queue contained a single row at migration inventory time.
CREATE UNIQUE INDEX IF NOT EXISTS hs_legacy_reminder_queue_unique
  ON hs_legacy_task_reminder_queue(setting_id, task_id, user_id, remind_at);
