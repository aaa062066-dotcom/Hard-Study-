# Hard Study PDF Smart Router (Experimental)

This service is isolated from the Telegram Worker. It is not wired into the bot and does not change the production webhook, D1 database, or existing bot secrets.

## Current design

- Local lightweight operations: merge, split, compress, image-to-PDF, text-to-PDF, and text extraction.
- Optional PDFBEAR free API fallback: PDF-to-Word, Word-to-PDF, OCR, and stronger compression (100 jobs/month, no card; output links may remain available for 30 days). Its OCR is optimized for printed English and Chinese, not Arabic; use an Arabic-enabled Stirling instance for Arabic scans.
- Optional self-hosted Stirling PDF providers: PDF-to-Word, OCR, Word-to-PDF fallback, and stronger compression.
- Optional Gotenberg providers: Word/Office-to-PDF.
- Multiple provider URLs are comma-separated. The router tracks recent latency in memory, tries the fastest known provider first, and falls back to the next provider after an error.
- One heavy job at a time by default. Render is configured for 30 MB per file and 40 MB total per multi-file request. The router itself does not persist uploads; PDFBEAR's provider stores completed result files for up to 30 days.
- Optional no-card free API fallbacks: PDFConversionAPI (250 conversions/month, 10 MB per request; supports DOCX/PDF conversion and compression, then stops at the free limit) and PDFBEAR (100 jobs/month, provider limit 50 MB / 30 pages; this router currently caps uploads at 30 MB. Free PDF outputs carry a badge, while DOCX outputs do not). API keys are optional and must be added by the account owner. The router never enables a paid plan or sends payment details. PDFConversionAPI deletes inputs after each conversion unless storage is explicitly requested; this router does not request storage. PDFBEAR results may remain available for up to 30 days, so use it only for files you are comfortable sending to that provider.

## Provider matrix

See [`PROVIDERS.md`](./PROVIDERS.md) for each operation's preferred engine, free quotas, fallback order, and limitations.

## API

- `GET /health`
- `GET /v1/capabilities`
- `POST /v1/merge` with repeated `files`
- `POST /v1/split` with `file`, `start_page`, `end_page`
- `POST /v1/compress` with `file`
- `POST /v1/images-to-pdf` with repeated `files`
- `POST /v1/text-to-pdf` with `text`, optional `font_size`
- `POST /v1/text-to-word` with `text`, optional `font_name` and `font_size` (recognises Markdown-style headings)
- `POST /v1/extract-text` with `file`
- `POST /v1/word-to-pdf`, `/v1/pdf-to-word`, and `/v1/ocr` with `file`

Send `X-PDF-Router-Token` on every processing request. Health and capabilities are read-only.

## Environment

- `PDF_ROUTER_TOKEN`: required shared secret.
- `STIRLING_URLS`: comma-separated URLs for self-hosted Stirling PDF servers.
- `STIRLING_API_KEY`: optional API key for the self-hosted Stirling server.
- `GOTENBERG_URLS`: comma-separated Gotenberg server URLs.
- `PDFCONVERSIONAPI_KEY`: optional free API key, no card required.
- `PDFBEAR_API_KEY`: optional free API key, no card required; enables PDF-to-Word, Word-to-PDF, OCR, and remote compression fallbacks.
- `PDF_MAX_UPLOAD_MB`: default 40 per file in the app; Render overrides it to 30.
- `PDF_MAX_BATCH_MB`: default 60 across multi-file requests; Render overrides it to 40.
- `PDF_MAX_CONCURRENT_JOBS`: default 1.
- `PDF_PROVIDER_TIMEOUT`: default 45 seconds.
- `PDF_COMPRESSION_PRESET`: default `ebook` for balanced size reduction.
- `PDF_OCR_LANGUAGES`: default `ara,eng`.

## Free-hosting constraints

The Render Blueprint is configured for the free web-service plan and manual deployment only (`autoDeploy: false`). Render Free provides 0.1 CPU and 512 MB RAM, sleeps after 15 minutes without inbound traffic, and can take about a minute to wake. It has no persistent disk and is for testing rather than always-on production. A free container is not sufficient to host every heavy PDF engine reliably. The router therefore starts without embedded OCR/Office engines and uses optional providers only when their URLs or free-tier API keys are configured. Do not add paid providers or payment details.

## Safety and rollout

1. Deploy and test this service independently.
2. Do not connect it to either Telegram bot until the PDF tests pass.
3. Add a separate PDF service URL and token to the experimental bot only.
4. Verify every requested operation, failure fallback, file integrity, latency, and memory use.
5. Only after the user's explicit approval, prepare a separate production merge. Never alter production webhook settings as part of this work.
