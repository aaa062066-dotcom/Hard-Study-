# Hard Study Cloudflare Worker (isolated migration)

This directory is a **separate, incremental port** of the Telegram bot to Cloudflare Workers.
It does not replace or modify the existing FadeHost deployment.

## Current scope

Implemented in this first migration slice:

- Telegram webhook endpoint: `POST /telegram/webhook`
- Telegram webhook secret-header validation
- Worker health endpoint: `GET /`
- D1-backed user registration and task storage
- Basic test-bot commands: `/start`, `/help`, `/ping`, `/add`, `/tasks`, `/done`, `/delete`
- Per-user task ownership checks
- Telegram update deduplication with retryable failed-update state

Not ported yet: the full legacy task UI and filters, reminders/scheduler, calculator Mini App integration, PDF/OCR/conversion tools, admin control center, and all other legacy workflows. Do not treat this first slice as feature parity or switch the primary bot to it.

## Safety rules

1. Keep the FadeHost bot running and unchanged during development.
2. Use a separate Telegram test bot and its token for all initial tests.
3. Never commit bot tokens, webhook secrets, Cloudflare API tokens, or other credentials.
4. Do not import or copy the old SQLite database until a separate backup and migration plan is reviewed.
5. UASE course files remain in the UASE platform; this Worker does not own or migrate them.

## Cloudflare resources

The Worker uses the existing D1 database named `hard-study-db`, bound as `DB`.
Its database ID is already configured in `wrangler.toml`. Do not replace it with a placeholder.

Apply the migrations to the remote D1 database:

```sh
npx wrangler d1 migrations apply hard-study-db --remote
```

Configure secrets on the Worker (never in source control):

```sh
npx wrangler secret put TELEGRAM_BOT_TOKEN
npx wrangler secret put TELEGRAM_WEBHOOK_SECRET
```

Use a separate test-bot token for `TELEGRAM_BOT_TOKEN`. The webhook secret should be a random 1-256 character string using only Telegram-supported characters (A-Z, a-z, 0-9, underscore, hyphen).

## Local development

```sh
npm install
npx wrangler d1 migrations apply hard-study-db --local
npm run dev
```

For a remote deployment after D1 migrations and test-bot secrets are configured:

```sh
npm run deploy
```

The Worker URL is expected to be:
`https://hard-study-bot.aaa062066.workers.dev`

Set the Telegram webhook for the **test bot only** to:
`https://hard-study-bot.aaa062066.workers.dev/telegram/webhook`
and pass the same secret as Telegram's `secret_token` parameter. Do not set a webhook on the primary bot at this stage.

## Next migration work

1. Add automated tests and validate this webhook with the isolated test bot.
2. Port the full task manager and Baghdad-time reminder scheduling.
3. Port calculator integration and review the existing PDF/OCR toolchain for compatible external services.
4. Review data ownership and backup/restore procedures before any data migration.
5. Run a feature-by-feature acceptance test before planning a primary-bot cutover.

## Legacy assistant database import preparation

Migration 0003_legacy_import_staging.sql creates a separate hs_legacy_* namespace for the current assistant_app.py database: tasks, reminders, users, profiles, notes, calendar, admin settings and audit records. This is intentional: the test bot already owns hs_tasks and hs_users with incompatible columns. Never import the FadeHost SQLite database into those test tables.

This migration only prepares empty destination tables. It does not copy FadeHost data, change the primary bot, or enable the new bot's full feature set. A verified FadeHost backup, schema/integrity check, row-count reconciliation, and restore test are still required before importing data or switching the primary webhook.

The Worker remains a limited test-bot implementation. Full parity still requires porting reminder scheduling, rich task controls, calculator Mini App, admin controls, UASE upload session handling, and document/PDF processing to compatible Worker services.
