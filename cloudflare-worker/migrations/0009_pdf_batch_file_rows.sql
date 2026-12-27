-- Store batch PDF file references as append-only rows to avoid read-modify-write races
-- when Telegram delivers multiple album/document updates concurrently.
CREATE TABLE IF NOT EXISTS hs_legacy_pdf_batch_files (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL,
  file_id TEXT NOT NULL,
  file_name TEXT NOT NULL,
  mime_type TEXT NOT NULL,
  file_size INTEGER NOT NULL DEFAULT 0,
  message_id INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS hs_legacy_pdf_batch_files_user
  ON hs_legacy_pdf_batch_files(user_id, id);
