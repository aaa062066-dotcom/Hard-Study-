# Hard Study Cloudflare migration status

## Safety boundary

- FadeHost remains the live source of truth until full parity, recovery, and acceptance tests are complete.
- Do not change the Telegram webhook or disable the FadeHost process during migration.
- The imported production D1 database is preserved; preview work must use only `hard-study-preview-db`.
- The Preview Base binding was verified as `DB -> hard-study-preview-db`.
- Telegram secrets were not imported into Preview Base.
- The preview Worker must never register the production bot webhook. Its setup endpoint fails closed unless `WEBHOOK_SETUP_ENABLED=true`; only enable this flag for a separate test bot after its own token and webhook secrets are configured. Production remains untouched.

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

The Worker is now a partial port that uses the namespaced `hs_legacy_*` D1 tables for the migrated features. It still does not provide full feature parity. The old prototype `hs_tasks` and `hs_users` schema remains separate and is no longer written by the migrated user/task paths.

## Required migration sequence

1. Freeze and verify the full FadeHost backup (database, source files, and uploaded files); do not modify the source instance.
2. Design D1 repositories and migrations using namespaced tables or a deliberate schema migration. Never point prototype SQL at production D1.
3. Task commands, multilingual date parsing, task-linked calendar sync, and custom reminder scheduling are implemented in the preview branch; isolated D1 and Telegram acceptance tests remain.
4. Profile, notes, calendar, the inline admin dashboard, audit/error logs, and calculator Mini App launch have preview implementations. UASE upload remains staging-gated.
5. The remaining PDF/Word work is feature-by-feature acceptance testing and edge-case comparison; the legacy Python packages and local filesystem workflow cannot be run directly inside the Worker.
6. Compare the native Rich Message task UI and guided flows against legacy behavior, then test all handlers against isolated Preview D1.
7. Run feature-by-feature acceptance checks and compare data counts and representative records.
8. Only after approval, plan a controlled webhook cutover with a rollback path. Keep FadeHost and its backup intact until the new Worker is proven stable.

## D1 migration command safety
- Added explicit `d1:migrate:preview` and `d1:migrate:preview:local` scripts that use `wrangler.preview.toml` and target only `hard-study-preview-db`.
- The production migration command is separately named `d1:migrate:production`; do not run it during this preview phase.
- Migrations `0004_upload_sessions.sql`, `0005_pdf_sessions.sql`, and `0007_task_interaction_sessions.sql` add short-lived session tables. Migration `0006_reminder_queue_idempotency.sql` adds the unique reminder queue key; `0008_pdf_batch_files.sql` adds batch-session metadata; `0009_pdf_batch_file_rows.sql` stores each uploaded file in an append-only row ordered by Telegram message ID; `0010_rich_task_panels.sql` stores the active rich-panel message reference; `0011_admin_interaction_sessions.sql` stores expiring admin input state. No migration has been applied by the source commits.

## Current deployment decision

Do not switch production Telegram traffic. A dedicated test bot may be connected to the preview Worker after preview secrets and the isolated D1 schema are ready.

## Implemented in isolated preview branch

- Core task commands use the imported `hs_legacy_tasks` table rather than the prototype `hs_tasks` table: `/add`, `/tasks`, `/done`, and `/delete`.
- Task creation accepts Arabic or Western digits, an optional date, and optional priority 0-5. Priority 0 means no importance.
- Task list inline actions support completion/reopening and deletion. Reads and mutations are scoped to the Telegram user ID.
- Added `/filter` categories: all, open, done, overdue, today, upcoming, no_date, no_priority, and priority:1 through priority:5, plus inline shortcuts for common views and statistics.
- Added guided inline task edit and postpone flows with per-user 30-minute D1 sessions, `/cancel`, strict date validation, calendar synchronization, and reminder-queue refresh.
- Added `/search` over task titles, `/stats` summary counts, `/edit ID | title | date-or-dash | priority`, and `/postpone ID | date-or-days`.
- Task edits and postponements synchronize the linked legacy calendar row. Postponement clears queued reminders so stale queue entries are not delivered.
- All these changes exist only on `cloudflare-legacy-readonly-bridge`. They have not been deployed and do not alter Production D1 or FadeHost.

## Task reminder port (preview branch)
- Added `/remind ID | duration | silent` and `/reminders ID`, with an inline reminder-management entry on each task.
- Supports Arabic and English minute/hour/day/week/month/year units with safe-integer bounds; silent delivery is passed to Telegram's `disable_notification`.
- Added a scheduled Worker handler that runs every minute in `wrangler.preview.toml`, creates future queue entries from legacy reminder settings, and delivers due reminders.
- Queue delivery claims each row conditionally before sending, retries failed deliveries after ten minutes, and marks successful deliveries as sent. Migration `0006_reminder_queue_idempotency.sql` adds a unique queue key, and inserts use `OR IGNORE` to protect against overlapping cron executions. The production Wrangler config was not given a cron trigger.
- The scheduler defaults to Baghdad wall-clock time and 09:00, and now honors validated `timezone` and `default_reminder_hour` settings. The admin dashboard and `/setting` command can update these values.
- Added 30 automated Node.js tests across both Worker test files for digit normalization, multilingual task parsing, date validation, task filters, reminder offsets, default-hour arithmetic, midnight rollover, and timezone formatting. The Worker test workflow runs `npm test`; the latest run passed 30/30 tests. The Cloudflare validation workflow applies all migrations 0001-0011 to a disposable SQLite database, checks required tables/indexes, and performs Wrangler dry-runs for both production and isolated preview configs without deploying.
- This code is committed to the preview branch only. It is not active until the preview Worker is deployed with the preview config and its isolated D1 migrations/schema are verified.

## Additional preview feature ports
- Added a compact home panel with the exact greeting `هلا بيك في بوت مُساعد المهندس`, a task-list shortcut, and the existing calculator Mini App link.
- Ported user-scoped profile read/update, notes create/list/delete, and calendar event create/list/delete commands using the imported legacy D1 tables.
- Restored legacy user tracking in `hs_legacy_users`, blocked-user enforcement, and maintenance-mode enforcement. Worker traffic no longer writes new user records to the prototype `hs_users` table.
- Added an inline owner/admin dashboard for status, feature toggles, maintenance mode, user blocking/unblocking, admin management, UI labels/welcome text, timezone/default reminder hour, PDF size limit, iLovePDF URL, audit history, and error history. Admin mutations are written to the legacy audit table.
- Added short-lived D1-backed UASE upload sessions and Telegram document/photo/video/animation handling. The preview branch now requires a separate staging `UASE_UPLOAD_API_URL` and staging `UASE_BRIDGE_SECRET`; the known production Railway endpoint is explicitly blocked, and missing staging configuration fails closed without sending files.
- Added persistent Worker error logging to `hs_legacy_errors` for webhook, reminder scheduler, and UASE upload failures.
- Added migration `0004_upload_sessions.sql`; it is not applied to either D1 database by these source changes.

## PDF/Word preview bridge
- Added a PDF menu with text-to-Word (pure DOCX generation with selectable fonts/sizes and heading recognition), text-to-PDF via `officepdf`, DOCX-to-text (including deflate-raw DOCX ZIP extraction), DOCX-to-PDF, and iLoveAPI actions for compression, OCR, PDF-to-JPG, text extraction, split, repair, PDF/A, page numbering, PDF-to-Markdown, multi-PDF merge, multi-image-to-PDF, rotation, text watermarking, selected-page removal, page reordering, and header/footer text. These use `officepdf`, `compress`, `pdfocr`, `pdfjpg`, `extract`, `split`, `repair`, `pdfa`, `pagenumber`, `pdfmarkdown`, `merge`, `imagepdf`, `rotate`, and `watermark`; page reordering uses the `split` tool with ordered ranges and merge-after. Multi-file merge and multi-image-to-PDF sessions store Telegram file IDs in append-only D1 rows, ordered by Telegram message ID so concurrently delivered album updates do not overwrite or reorder one another.
- The user starts conversion with `/docxpdf`, then sends a DOCX file. The Worker downloads it through Telegram, uploads/processes it with iLoveAPI, validates the returned PDF signature, and sends the PDF back through Telegram.
- Added migrations `0005_pdf_sessions.sql`, `0008_pdf_batch_files.sql`, and `0009_pdf_batch_file_rows.sql` for short-lived conversion state and ordered multi-file session metadata. This is not applied to either D1 database by these source changes.
- These operations require the `ILOVEAPI_SECRET_KEY` Preview secret and end-to-end acceptance tests. PDF-to-Word remains an external iLovePDF website handoff because the legacy implementation explicitly reports that operation unavailable through iLoveAPI. Header/footer text and configurable watermark pages, position, opacity, font, color, and rotation are implemented through the watermark API. Remaining differences require acceptance comparison against the legacy PyMuPDF output.

## Remaining task-manager parity gaps

- The task list now uses Telegram's native Rich Message table with RTL layout, striped/bordered cells, per-row complete/reopen, edit, postpone, reminder, and delete buttons. The message is edited in place after callbacks and moved below the user's next message before processing a new text/media update.
- Guided inline add/edit/postpone flows use short-lived per-user D1 sessions with `/cancel`; adding a task and completing an edit/postpone refreshes the same rich panel.
- The task parser now supports Arabic and English month names, Iraqi month names, numeric dates, verbal day/month forms, Arabic digits, time, and priority labels. It still needs broader edge-case comparison against the Python parser.
- Reminder scheduling and delivery code is implemented for preview, but it remains inactive until the isolated preview Worker is deployed with the preview Wrangler config and tested end-to-end.
- The Worker JavaScript has passed repeated syntax compilation checks. Eight reminder parser/time tests and eight multilingual task-parser tests passed in earlier isolated helper checks. All 30 automated Worker Node.js tests passed in GitHub Actions after correcting a default-hour parameter regression and updating the existing helper harness for named exports. The latest Worker test workflow passed 30/30 tests, Full Code Audit, Python syntax checks, and Cloudflare migration/dry-run validation all passed after migration 0011. Live Preview D1 and Telegram acceptance tests remain outstanding. No end-to-end Preview D1 or live Telegram test has been performed, so this slice is not production-ready.
