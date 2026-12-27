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

## Implemented in isolated preview branch

- Core task commands use the imported `hs_legacy_tasks` table rather than the prototype `hs_tasks` table: `/add`, `/tasks`, `/done`, and `/delete`.
- Task creation accepts Arabic or Western digits, an optional date, and optional priority 0-5. Priority 0 means no importance.
- Task list inline actions support completion/reopening and deletion. Reads and mutations are scoped to the Telegram user ID.
- Added `/filter` categories: all, open, done, overdue, today, upcoming, no_date, no_priority, and priority:1 through priority:5, plus inline shortcuts for common views and statistics.
- Added `/search` over task titles, `/stats` summary counts, `/edit ID | title | date-or-dash | priority`, and `/postpone ID | date-or-days`.
- Task edits and postponements synchronize the linked legacy calendar row. Postponement clears queued reminders so stale queue entries are not delivered.
- All these changes exist only on `cloudflare-legacy-readonly-bridge`. They have not been deployed and do not alter Production D1 or FadeHost.

## Task reminder port (preview branch)
- Added `/remind ID | duration | silent` and `/reminders ID`, with an inline reminder-management entry on each task.
- Supports Arabic and English minute/hour/day/week/month/year units, capped at one year; silent delivery is passed to Telegram's `disable_notification`.
- Added a scheduled Worker handler that runs every minute in `wrangler.preview.toml`, creates future queue entries from legacy reminder settings, and delivers due reminders.
- Queue delivery claims each row conditionally before sending, retries failed deliveries after ten minutes, and marks successful deliveries as sent. The production Wrangler config was not given a cron trigger.
- The scheduler uses Baghdad wall-clock time and the legacy default of 09:00 for tasks without an explicit time.
- This code is committed to the preview branch only. It is not active until the preview Worker is deployed with the preview config and its isolated D1 migrations/schema are verified.

## Additional preview feature ports
- Added a compact home panel with the exact greeting `هلا بيك في بوت مُساعد المهندس`, a task-list shortcut, and the existing calculator Mini App link.
- Ported user-scoped profile read/update, notes create/list/delete, and calendar event create/list/delete commands using the imported legacy D1 tables.
- Restored legacy user tracking in `hs_legacy_users`, blocked-user enforcement, and maintenance-mode enforcement. Worker traffic no longer writes new user records to the prototype `hs_users` table.
- Added owner/admin commands for settings, maintenance mode, user blocking, admin management, audit history, and error history. Admin mutations are written to the legacy audit table.
- Added short-lived D1-backed UASE upload sessions, Telegram document/photo/video/animation download, and forwarding to the existing UASE `/api/telegram-upload/complete` and `/finish` endpoints. This requires the `UASE_BRIDGE_SECRET` Preview secret and a live end-to-end test.
- Added persistent Worker error logging to `hs_legacy_errors` for webhook, reminder scheduler, and UASE upload failures.
- Added migration `0004_upload_sessions.sql`; it is not applied to either D1 database by these source changes.

## Remaining task-manager parity gaps

- The current Worker task list is a compact text list, not the legacy native Rich Message table.
- The task interface still lacks the old guided button-driven edit/postpone flows; the new command-based equivalents are available for preview.
- Date parsing is narrower than the full legacy parser (month names and verbal date phrases remain outstanding).
- Reminder scheduling and delivery code is now implemented for preview, but it remains inactive until the isolated preview Worker is deployed with the preview Wrangler config and tested end-to-end.
- The Worker JavaScript passed a syntax compilation check, and seven focused helper checks passed (Arabic date/priority parsing, no-date input, priority-filter SQL, unknown-filter rejection, valid/invalid calendar dates, and date-time validation). The GitHub Full Code Audit and Python syntax workflow both passed on the latest task implementation. The commands have not yet been exercised against isolated Preview D1 or live Telegram, so this slice is not production-ready.
