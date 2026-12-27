# Preview environment setup

This document applies only to the `cloudflare-legacy-readonly-bridge` branch and the isolated `hard-study-preview-db` database.

## Safety rules
- Keep FadeHost running and keep its existing Telegram webhook unchanged.
- Never import the production bot token or production webhook secrets into Preview.
- Never run `npm run d1:migrate:production` during preview testing.
- Do not add the production UASE bridge secret to Preview unless the UASE API is a dedicated test/staging environment.

## Preview D1
From `cloudflare-worker`, the preview migration command is:

```bash
npm run d1:migrate:preview
```

It uses `wrangler.preview.toml` and targets `hard-study-preview-db`. Migrations 0001 through 0011 create the preview schema, short-lived UASE/PDF/task/admin session tables, the unique reminder-queue key, concurrency-safe ordered batch PDF file rows, and the editable Rich Message panel reference. No migration is applied automatically by a Git commit.

## Preview secrets
Add secrets in the Preview environment only, using Cloudflare's secret controls:
- `TELEGRAM_BOT_TOKEN`: a dedicated test bot token created through BotFather, not the live FadeHost bot token.
- `TELEGRAM_WEBHOOK_SECRET`: a new random secret for Telegram webhook request validation.
- `WEBHOOK_SETUP_SECRET`: a separate random secret only if enabling the setup endpoint for the dedicated test bot.
- `ILOVEAPI_SECRET_KEY`: required for all iLoveAPI PDF conversion and processing tools.
- `UASE_BRIDGE_SECRET`: only when a staging UASE backend is available and explicitly approved for testing.
- `UASE_UPLOAD_API_URL`: required for UASE testing and must point to a separate staging backend. The production Railway endpoint is explicitly blocked in this preview branch; there is no production fallback.

Keep `WEBHOOK_SETUP_ENABLED` absent/false until the dedicated test bot is ready. After deploying the preview Worker with the dedicated test-bot token and webhook secret, set this variable to `true` on the preview Worker only, send a POST request to `/setup-webhook` with JSON body `{"key":"<WEBHOOK_SETUP_SECRET>"}`, then set the flag back to `false`. This registers only the dedicated test bot because its token is the Preview-only token. Never enable webhook setup for the live FadeHost bot.

## Preview Worker
The dedicated config is `wrangler.preview.toml`. It points to the preview D1 database and contains the one-minute reminder Cron trigger. Deploying this config is separate from committing source code:

```bash
npx wrangler deploy --config wrangler.preview.toml
```

Only deploy after Preview D1 migrations and Preview secrets are ready. From the cloudflare-worker directory, run `npm run d1:migrate:preview` to apply migrations to hard-study-preview-db, then `npm run deploy:preview` to deploy hard-study-bot-legacy-preview with wrangler.preview.toml. Never use `npm run deploy` during this phase because it uses the production wrangler.toml. The preview deploy does not change the production Worker.

## Implemented preview paths
- Task management with a native RTL Rich Message table, per-row actions, inline guided add/edit/postpone, filters, search, statistics, and one editable panel that moves below each new user message.
- Task reminders with Baghdad as the default timezone, a default 09:00 hour, configurable `timezone` and `default_reminder_hour`, silent delivery, retries, and a one-minute scheduled worker.
- Profile, notes, calendar, basic administration, feature toggles, audit and error logs.
- Calculator Mini App launch.
- UASE Telegram upload flow, blocked by default until a separate staging endpoint and secret are configured.
- Text-to-Word with selectable font/size and heading recognition, text-to-PDF through DOCX/iLoveAPI, Word-to-text for DOCX files, DOCX-to-PDF, compression, OCR, PDF-to-JPG, text extraction, split, repair, PDF/A, page numbering, PDF-to-Markdown, multi-PDF merge, multi-image-to-PDF, rotation, watermarking, page removal, page reordering by ordered ranges, and header/footer text; PDF-to-Word is an external iLovePDF handoff.

## Not yet accepted
No live Preview D1 migration, Preview Worker deployment, test-bot webhook, UASE staging upload, or iLoveAPI conversion has been run from this code branch. The Node helper tests and disposable-SQLite migration checks run through GitHub Actions. These require the separate Preview setup above. The PR must remain a draft until the acceptance checklist passes.
