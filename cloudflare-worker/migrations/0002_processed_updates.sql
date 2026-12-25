CREATE TABLE IF NOT EXISTS hs_processed_updates (
  update_id INTEGER PRIMARY KEY,
  status TEXT NOT NULL CHECK (status IN ('processing', 'processed', 'failed')),
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  processed_at TEXT
);

CREATE INDEX IF NOT EXISTS hs_processed_updates_status_started
  ON hs_processed_updates (status, started_at);
