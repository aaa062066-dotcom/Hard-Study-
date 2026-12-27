-- Short-lived per-admin prompt state for the inline administration panel.
CREATE TABLE IF NOT EXISTS hs_legacy_admin_sessions (
  user_id TEXT PRIMARY KEY,
  action TEXT NOT NULL,
  target_key TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expires_at TEXT NOT NULL
);
