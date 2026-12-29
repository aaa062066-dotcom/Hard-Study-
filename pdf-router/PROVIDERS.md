# PDF Smart Router: Provider Matrix

This file describes the current experimental routing policy. Free quotas are limits, not promises of continuous availability; a provider failure or exhausted quota causes the router to try the next eligible provider.

| Operation | First choice | Fallbacks | Notes |
|---|---|---|---|
| Merge PDF | Local pypdf | None configured yet | Keeps source pages; no external quota used. |
| Split PDF | Local pypdf | None configured yet | Current endpoint returns one selected page range. |
| Compress PDF | Local PyMuPDF | PDFConversionAPI, PDFBEAR, then Stirling | PDFConversionAPI uses the configured preset (default: ebook); compression can soften images. |
| Images to PDF | Local Pillow | None configured yet | Multiple images become one PDF in upload order. |
| Text to PDF | ReportLab + Arabic shaping | None | Uses DejaVu font in the Docker image. |
| Text to Word | python-docx | None | Supports font/size settings and Markdown-style heading recognition. |
| Word to PDF | PDFConversionAPI | PDFBEAR, Gotenberg, then Stirling | PDFConversionAPI free quota: 250 conversions/month, up to 10 MB per request. |
| PDF to Word | PDFConversionAPI | PDFBEAR, then Stirling | PDFBEAR free quota: 100 jobs/month, up to 50 MB and 30 pages. DOCX results are not watermarked. |
| OCR | Self-hosted Stirling (Arabic/English packs) | PDFBEAR `scan-to-pdfa` | PDFBEAR's OCR is optimized for printed English and Chinese; Arabic recognition is not guaranteed. Use PDFBEAR only as a best-effort fallback for other languages. |
| Extract text | Local PyMuPDF | Stirling OCR if no text layer exists | Scanned documents use the OCR fallback only when Stirling is configured. |

## Free-tier controls

- PDFConversionAPI: 250 conversions/month, up to 10 MB per request. The free plan stops at its limit; no paid overage is configured.
- PDFBEAR: 100 jobs/month, up to 50 MB and 30 pages, no credit card. The router can use it for PDF-to-DOCX, Word-to-PDF, OCR, and compression. Free PDF outputs carry a small badge; DOCX outputs do not. Completed result files may remain available for up to 30 days.
- Render Free: 0.1 CPU, 512 MB RAM, 750 instance hours per workspace/month. Services sleep after 15 minutes idle and may take about one minute to wake. This is a test host, not a guaranteed always-on service.
- The router's own limits are 30 MB per file and 40 MB total for multi-file operations. One heavy job runs at a time by default.

## Fallback policy

1. Use a local engine where it is reliable and does not consume an external quota.
2. Use free API providers only when configured with the account owner's own API key.
3. Sort remote providers by observed response time.
4. Temporarily move failing providers behind healthy providers using an exponential cooldown.
5. Never enable a paid tier, enter payment details, or send files to a provider whose key is not configured.

## Known limitations

- PDFConversionAPI's OCR route is English-only, so it is deliberately not used for Arabic OCR.
- PDFBEAR is opt-in because its result files may remain available for up to 30 days. Its OCR model is optimized for printed English and Chinese, not Arabic; Arabic scans should use Stirling configured with Arabic language packs.
- PDF-to-Word layout fidelity depends on the source PDF and conversion engine; output must be checked before being returned.
- OCR quality depends on scan resolution, rotation, noise, and language packs.
- Render Free is not suitable for always-on low-latency service. The bot integration must show a clear processing state and tolerate a cold start.
