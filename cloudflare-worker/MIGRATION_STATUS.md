# Hard Study Cloudflare migration status

## Safety boundary

- FadeHost remains the live source of truth until full parity, recovery, and acceptance tests are complete.
- Do not change the Telegram webhook or disable the FadeHost process during migration.
- The imported production D1 database is preserved; preview work must use only `hard-study-preview-db`.
- The Preview Base binding was verified as `DB -> hard-study-preview-db`.
- Telegram secrets were not imported into Preview Base.
- The preview Worker must never register a Telegram webhook. The Worker now requires the explicit runtime flag `WEBHOOK_SETUP_ENABLED=true` before its setup endpoint can call Telegram's `setWebhook` API. Keep this flag absent/false in previews.

## Legacy feature inventory

The legacy entry point is `assistant_app.py` and it delegates PDF functions to `pdf_tools.py` and administration functions to `admin_control.py`.

Required parity work:

1. Task manager: create/parse tasks, dates, priorities, list filters, search, edit fields, completion, deletion, postpone, and task views.
2. Reminders: timezone-aware Baghdad scheduling, default 09:00, custom offsets from minutes through years, silent reminders, retry queue, and duplicate prevention.
3. Calculator: safe expression parser and calculator Mini App integration.
4. Profiles, notes, and calendar: read/write/update flows and ownership checks.
5. Administration: settings, feature toggles, admin roles, blocked users, maintenance mode, audit log, and error log.
6. UASE uploads: documents, photos, videos, animations, upload state, and bridge authentication.
7. PDF/Word tools: file intake, text extraction/conversion, image/PDF operations, OCR, merge/split, compression, and output delivery.
8. Telegram UX: one editable home panel, callback routing, rich task table, and panel movement.

## Current Worker limitations

The current `cloudflare-worker/src/index.js` is a prototype, not a port of the legacy application. It currently implements a small command set and read-only views of a subset of imported legacy tables. It does not provide feature parity for the inventory above. Its `hs_tasks` and `hs_users` test schema is not interchangeable with the legacy SQLite schema.

## Required migration sequence

1. Freeze and verify the full FadeHost backup (database, source files, and uploaded files); do not modify the source instance.
2. Design D1 repositories and migrations using namespaced tables or a deliberate schema migration. Never point prototype SQL at production D1.
3. Port task CRUD and parsing, then verify all existing task records and filters against fixtures copied from the backup.
4. Port reminder scheduling using Cloudflare-supported scheduled execution and durable queue semantics; verify timezone, silent delivery, retries, and idempotency.
5. Port calculator, profiles, notes, calendar, admin controls, and audit/error logging.
6. Port UASE upload bridge and PDF/Word processing using compatible external services or a separate compute service. Cloudflare Workers cannot directly run the legacy Python packages or use its local filesystem workflow unchanged.
7. Build Telegram callback/message UX and test every handler against the isolated preview database.
8. Run a feature-by-feature acceptance checklist and compare data counts and representative records.
9. Only after approval, plan a controlled webhook cutover with a rollback path. Keep FadeHost and its backup intact until the new Worker is proven stable.

## Current deployment decision

Do not deploy a live webhook or switch Telegram traffic yet. Continue implementation and testing in the isolated preview environment only.
