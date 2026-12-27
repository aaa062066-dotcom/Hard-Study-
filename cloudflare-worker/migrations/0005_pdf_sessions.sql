-- Short-lived state for opt-in PDF/Word file processing in the preview Worker.
CREATE TABLE IF NOT EXISTS hs_legacy_pdf_sessions (
  user_id TEXT PRIMARY KEY,
  operation TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS hs_legacy_pdf_sessions_expiry
  ON hs_legacy_pdf_sessions(expires_at);
