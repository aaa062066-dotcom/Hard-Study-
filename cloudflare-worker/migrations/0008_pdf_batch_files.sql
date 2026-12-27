-- Persist Telegram file identifiers for multi-file PDF merge and image-to-PDF sessions.
ALTER TABLE hs_legacy_pdf_sessions ADD COLUMN files_json TEXT NOT NULL DEFAULT '[]';
