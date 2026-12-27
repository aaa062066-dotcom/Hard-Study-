-- Persist the current native Rich Message task panel so it can be edited in place
-- and removed before the next user message, matching the legacy single-panel UX.
CREATE TABLE IF NOT EXISTS hs_legacy_panel_messages (
  user_id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  message_id INTEGER NOT NULL,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
