# Hard Study Cloudflare Worker

This is the isolated Cloudflare port of the Hard Study Telegram assistant. It is being developed on `cloudflare-legacy-readonly-bridge` and must not replace the live FadeHost bot until the full backup, feature parity, and acceptance checks are complete.

## Safety boundary

- FadeHost remains live and unchanged.
- The existing Telegram webhook must remain pointed at FadeHost.
- Preview work uses only `hard-study-preview-db` through `wrangler.preview.toml`.
- Never import the production bot token or production webhook secrets into Preview.
- Never run `npm run d1:migrate:production` during this phase.
- GitHub commits do not deploy the Worker or apply D1 migrations.

## Preview implementation

The Worker currently contains preview ports for:
- Task creation through guided inline steps or commands, parsing, filters, search, statistics, guided inline edit/postpone, completion, and deletion.
- Reminder settings, Baghdad-default scheduling, configurable timezone/default hour, silent delivery, retry queue, and duplicate prevention.
- User profiles, notes, calendar events, basic administration, feature toggles, blocked users, audit/error logs.
- Calculator Mini App launch.
- UASE upload flow with an explicit staging-only URL guard; uploads fail closed until a separate staging endpoint is configured.
- Text-to-Word with selectable font/size and heading recognition, text-to-PDF through DOCX/iLoveAPI, Word-to-text for DOCX files, DOCX-to-PDF, PDF compression, OCR, PDF-to-JPG, text extraction, split, repair, PDF/A, page numbering, PDF-to-Markdown, multi-PDF merge, multi-image-to-PDF, rotation, text watermarking, selected-page removal, page reordering by ordered ranges, and configurable header/footer text; PDF-to-Word remains an external iLovePDF handoff.

This is not yet full feature parity. The task UI now uses Telegram's native Rich Message table with per-row actions and an editable single-panel workflow. Remaining PDF work is limited to feature-by-feature acceptance testing and any edge cases found against the legacy behavior. Live end-to-end acceptance tests have not been completed.

## Preview D1 migrations

From this directory, run only:

```sh
npm run d1:migrate:preview
```

This uses `wrangler.preview.toml` and targets `hard-study-preview-db`. It applies migrations 0001 through 0011, including short-lived upload/PDF/task session tables, the reminder idempotency index, and batch PDF file-list storage with message-order preservation.

The production command is separate and must not be used during preview:

```sh
npm run d1:migrate:production
```

## Preview secrets and test bot

Use a dedicated Telegram test bot, never the live FadeHost bot token. Configure secrets in the Preview environment only:
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_WEBHOOK_SECRET`
- `ILOVEAPI_SECRET_KEY` for all iLoveAPI PDF tools
- `UASE_BRIDGE_SECRET` only when a staging UASE backend is approved
- `UASE_UPLOAD_API_URL` only if a separate staging endpoint is available; the production Railway endpoint is blocked in this preview branch

Keep `WEBHOOK_SETUP_ENABLED` absent/false. The webhook setup endpoint is disabled unless that flag is explicitly set to `true`; do not enable it for the live bot.

The isolated deployment command is `npm run deploy:preview` (uses `wrangler.preview.toml` and the `hard-study-preview-db` binding). Do not use `npm run deploy` during this phase because it uses the production config. Detailed steps are in [PREVIEW_SETUP.md](PREVIEW_SETUP.md).

## Tests

```sh
npm test
```

The Node test suite covers task parsing, dates, filters, reminder offsets, PDF tool mapping, multi-file upload sequencing, Rich Message table structure, DOCX generation/extraction, default reminder hour, midnight rollover, and timezone formatting. The current suite passes 30/30 tests. GitHub Actions also validates JavaScript syntax, applies every migration to a disposable SQLite database, checks the reminder unique index, and performs a Wrangler dry-run without deploying.

## Current deployment decision

Do not deploy a live webhook or switch Telegram traffic. Do not stop FadeHost, change its files/database, or remove its backup. The PR remains a draft until Preview D1 and Telegram acceptance checks pass and the remaining parity gaps are closed.
