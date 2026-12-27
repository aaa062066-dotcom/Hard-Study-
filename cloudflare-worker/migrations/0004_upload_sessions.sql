-- Persistent, user-scoped state for the Telegram-to-UASE upload bridge.
-- The table stores only short-lived upload session metadata, never uploaded file bytes.
CREATE TABLE IF NOT EXISTS hs_legacy_upload_sessions (
  user_id TEXT PRIMARY KEY,
  token TEXT NOT NULL,
  file_count INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS hs_legacy_upload_sessions_expiry
  ON hs_legacy_upload_sessions(expires_at);
