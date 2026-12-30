from __future__ import annotations

import asyncio
import base64
import io
import os
import time
from collections import defaultdict
from typing import Callable
from pathlib import Path
import re

import arabic_reshaper
from bidi.algorithm import get_display
from docx import Document
from docx.shared import Pt

import fitz
import httpx
from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import Response
from PIL import Image
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

APP_VERSION = "pdf-smart-router-experimental-0.1.0"
MAX_UPLOAD_MB = int(os.getenv("PDF_MAX_UPLOAD_MB", "40"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
MAX_BATCH_MB = int(os.getenv("PDF_MAX_BATCH_MB", "60"))
MAX_BATCH_BYTES = MAX_BATCH_MB * 1024 * 1024
REQUEST_TIMEOUT = float(os.getenv("PDF_PROVIDER_TIMEOUT", "45"))
MAX_CONCURRENT_JOBS = max(1, int(os.getenv("PDF_MAX_CONCURRENT_JOBS", "1")))
JOB_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_JOBS)

app = FastAPI(title="Hard Study PDF Smart Router", version=APP_VERSION)
provider_latency: dict[str, float] = {}
provider_failures: dict[str, int] = defaultdict(int)
provider_cooldown_until: dict[str, float] = {}


def _urls(name: str) -> list[str]:
    return [x.strip().rstrip("/") for x in os.getenv(name, "").split(",") if x.strip()]


def _auth(token: str | None) -> None:
    expected = os.getenv("PDF_ROUTER_TOKEN", "")
    if expected and token != expected:
        raise HTTPException(status_code=401, detail="Unauthorized")
    if not expected and os.getenv("REQUIRE_PDF_ROUTER_TOKEN", "true").lower() == "true":
        raise HTTPException(status_code=503, detail="PDF router token is not configured")


def _pdf_response(data: bytes, filename: str, media_type: str = "application/pdf") -> Response:
    safe_name = filename.replace('"', "").replace("\\", "_")
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"',
                 "X-PDF-Router-Version": APP_VERSION},
    )


async def _read_upload(file: UploadFile) -> bytes:
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise HTTPException(400, "الملف فارغ.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"الحد الأقصى للملف {MAX_UPLOAD_MB} MB.")
    return data


async def _read_uploads(files: list[UploadFile]) -> list[bytes]:
    payloads = []
    total = 0
    for file in files:
        data = await _read_upload(file)
        total += len(data)
        if total > MAX_BATCH_BYTES:
            raise HTTPException(413, f"الحد الأقصى لمجموع الملفات {MAX_BATCH_MB} MB.")
        payloads.append(data)
    return payloads


def _verify_pdf(data: bytes) -> None:
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if len(reader.pages) < 1:
            raise ValueError("empty PDF")
    except Exception as exc:
        raise HTTPException(422, "الملف ليس PDF صالحاً أو أنه تالف.") from exc


def _merge(files: list[bytes]) -> bytes:
    writer = PdfWriter()
    for data in files:
        _verify_pdf(data)
        reader = PdfReader(io.BytesIO(data), strict=False)
        for page in reader.pages:
            writer.add_page(page)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _split(data: bytes, start_page: int, end_page: int) -> bytes:
    reader = PdfReader(io.BytesIO(data), strict=False)
    total = len(reader.pages)
    start = max(1, start_page)
    end = min(total, end_page or total)
    if start > end:
        raise HTTPException(400, "نطاق الصفحات غير صحيح.")
    writer = PdfWriter()
    for index in range(start - 1, end):
        writer.add_page(reader.pages[index])
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _compress(data: bytes) -> bytes:
    _verify_pdf(data)
    try:
        source = fitz.open(stream=data, filetype="pdf")
        output = source.tobytes(garbage=4, deflate=True, deflate_images=True,
                                deflate_fonts=True, use_objstms=1)
        source.close()
        return output
    except Exception as exc:
        raise HTTPException(422, "تعذر ضغط هذا الملف محلياً.") from exc


def _images_to_pdf(files: list[tuple[str, bytes]]) -> bytes:
    images = []
    for name, data in files:
        try:
            image = Image.open(io.BytesIO(data)).convert("RGB")
            images.append(image)
        except Exception as exc:
            raise HTTPException(415, f"الصورة غير مدعومة: {name}") from exc
    if not images:
        raise HTTPException(400, "أرفق صورة واحدة على الأقل.")
    output = io.BytesIO()
    images[0].save(output, format="PDF", save_all=True, append_images=images[1:])
    for image in images:
        image.close()
    return output.getvalue()


ARABIC_FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
ARABIC_FONT_READY = False
try:
    if Path(ARABIC_FONT_PATH).exists():
        pdfmetrics.registerFont(TTFont("DejaVu", ARABIC_FONT_PATH))
        ARABIC_FONT_READY = True
except Exception:
    ARABIC_FONT_READY = False

def _shape_text(value: str) -> str:
    return get_display(arabic_reshaper.reshape(value))

def _text_to_pdf(text: str, font_size: int = 12) -> bytes:
    """Render logical text lines first, then shape each wrapped Arabic line.

    Wrapping already-shaped (visual-order) Arabic words reverses their logical
    sequence and can split mixed Arabic/English text incorrectly. Measure the
    logical candidate after shaping, but retain logical words until each line
    is complete.
    """
    output = io.BytesIO()
    page = canvas.Canvas(output, pagesize=A4)
    width, height = A4
    size = max(7, min(font_size, 28))
    font = "DejaVu" if ARABIC_FONT_READY else "Helvetica"
    left, right = 42, width - 42
    max_width = right - left
    y = height - 48
    line_gap = 1.55

    def new_page(line_size: int) -> None:
        nonlocal y
        page.showPage()
        y = height - 48
        page.setFont(font, line_size)

    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n") or [""]:
        logical = raw_line.strip()
        heading = logical.startswith("#")
        if heading:
            logical = logical.lstrip("#").strip()
        line_size = min(30, size + 2) if heading else size
        page.setFont(font, line_size)
        if not logical:
            y -= max(10, line_size)
            if y < 48:
                new_page(line_size)
            continue

        rtl = bool(re.search(r"[\u0600-\u06ff]", logical)) and ARABIC_FONT_READY
        words = logical.split()
        wrapped: list[str] = []
        current = ""
        for word in words:
            candidate = (current + " " + word).strip()
            measured = _shape_text(candidate) if rtl else candidate
            if current and pdfmetrics.stringWidth(measured, font, line_size) > max_width:
                wrapped.append(current)
                current = word
            else:
                current = candidate
        if current:
            wrapped.append(current)

        for logical_line in wrapped:
            if y < 48:
                new_page(line_size)
            rendered = _shape_text(logical_line) if rtl else logical_line
            if rtl:
                page.drawRightString(right, y, rendered)
            else:
                page.drawString(left, y, rendered)
            y -= max(14, line_size * line_gap)
    page.save()
    return output.getvalue()

def _text_to_docx(text: str, font_name: str = 'Arial', font_size: int = 12) -> bytes:
    """Create a compact, readable DOCX with correct paragraph direction."""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    document = Document()
    section = document.sections[0]
    section.page_width = Cm(21)
    section.page_height = Cm(29.7)
    section.top_margin = section.bottom_margin = Cm(1.8)
    section.left_margin = section.right_margin = Cm(2)

    chosen_font = (font_name or 'Arial')[:40]
    chosen_size = max(7, min(font_size, 28))
    normal = document.styles['Normal']
    normal.font.name = chosen_font
    normal.font.size = Pt(chosen_size)
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(3)
    normal.paragraph_format.line_spacing = 1.05

    for style_name, size in (('Title', chosen_size + 5), ('Heading 1', chosen_size + 2),
                             ('Heading 2', chosen_size + 1), ('Heading 3', chosen_size)):
        style = document.styles[style_name]
        style.font.name = chosen_font
        style.font.size = Pt(min(30, size))
        style.font.bold = True
        style.paragraph_format.space_before = Pt(6 if style_name != 'Title' else 0)
        style.paragraph_format.space_after = Pt(3)
        style.paragraph_format.line_spacing = 1.0
        style.paragraph_format.keep_with_next = True

    arabic_re = re.compile(r'[\u0600-\u06ff]')
    bullet_re = re.compile(r'^[-*•▪●]\s*')
    numbered_heading_re = re.compile(r'^(?:[0-9٠-٩]+[.)،]|[ا-ي][.)،])\s+.{1,90}$')

    def apply_direction(paragraph, value):
        rtl = bool(arabic_re.search(value))
        paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT if rtl else WD_ALIGN_PARAGRAPH.LEFT
        ppr = paragraph._p.get_or_add_pPr()
        bidi = ppr.find(qn('w:bidi'))
        if bidi is None:
            bidi = OxmlElement('w:bidi')
            ppr.append(bidi)
        bidi.set(qn('w:val'), '1' if rtl else '0')
        paragraph.paragraph_format.line_spacing = 1.05
        paragraph.paragraph_format.space_before = Pt(0)
        paragraph.paragraph_format.space_after = Pt(3)
        for run in paragraph.runs:
            run.font.name = chosen_font
            rpr = run._element.get_or_add_rPr()
            fonts = rpr.rFonts
            if fonts is None:
                fonts = OxmlElement('w:rFonts')
                rpr.insert(0, fonts)
            for key in ('ascii', 'hAnsi', 'eastAsia', 'cs'):
                fonts.set(qn('w:' + key), chosen_font)
            if rtl:
                rtl_el = rpr.find(qn('w:rtl'))
                if rtl_el is None:
                    rtl_el = OxmlElement('w:rtl')
                    rpr.append(rtl_el)
                rtl_el.set(qn('w:val'), '1')

    lines = [line.strip() for line in text.replace('\r\n', '\n').replace('\r', '\n').split('\n')]
    content_lines = [line for line in lines if line]
    first_content = True
    for line in content_lines:
        if line.startswith('### '):
            paragraph = document.add_heading(line[4:].strip(), level=2)
        elif line.startswith('## '):
            paragraph = document.add_heading(line[3:].strip(), level=1)
        elif line.startswith('# '):
            paragraph = document.add_heading(line[2:].strip(), level=1)
        elif first_content and len(line) <= 140:
            paragraph = document.add_paragraph(style='Title')
            paragraph.add_run(line)
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        elif numbered_heading_re.match(line) and len(line) <= 100:
            paragraph = document.add_heading(line, level=1)
        elif bullet_re.match(line):
            paragraph = document.add_paragraph(bullet_re.sub('', line, count=1), style='List Bullet')
        else:
            paragraph = document.add_paragraph(line)
        apply_direction(paragraph, line)
        if first_content and paragraph.style.name == 'Title':
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        first_content = False

    output = io.BytesIO()
    document.save(output)
    return output.getvalue()

def _extract_text(data: bytes) -> bytes:
    _verify_pdf(data)
    document = fitz.open(stream=data, filetype="pdf")
    text = "\n\n".join(page.get_text("text") for page in document)
    document.close()
    return text.encode("utf-8")


async def _post_provider(url: str, path: str, filename: str, data: bytes,
                         fields: dict[str, str] | list[tuple[str, str]], api_key: str = "") -> bytes:
    headers = {"X-API-KEY": api_key} if api_key else {}
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, follow_redirects=True) as client:
        response = await client.post(
            f"{url}{path}", headers=headers,
            files={"fileInput": (filename, data, "application/pdf")},
            data=fields,
        )
        response.raise_for_status()
        result = response.content
        if not result or result[:4] != b"%PDF" and not result.startswith(b"PK"):
            raise RuntimeError(f"Provider returned an unexpected file (HTTP {response.status_code})")
        return result


async def _gotenberg_convert(url: str, filename: str, data: bytes) -> bytes:
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, follow_redirects=True) as client:
        response = await client.post(
            f"{url}/forms/convert",
            files={"files": (filename, data, "application/octet-stream")},
        )
        response.raise_for_status()
        if not response.content.startswith(b"%PDF"):
            raise RuntimeError("Gotenberg returned a non-PDF response")
        return response.content


async def _pdfconversion_call(operation: str, filename: str, data: bytes) -> bytes:
    key = os.getenv('PDFCONVERSIONAPI_KEY', '')
    if not key:
        raise RuntimeError('PDFConversionAPI key is not configured')
    if len(data) > 10 * 1024 * 1024:
        raise RuntimeError('PDFConversionAPI free tier accepts files up to 10 MB')
    extension = filename.rsplit('.', 1)[-1].lower() if '.' in filename else 'pdf'
    if operation == 'pdf_to_word':
        source, target = 'pdf', 'docx'
    elif operation == 'word_to_pdf' and extension in {'doc', 'docx', 'odt', 'rtf'}:
        source, target = extension, 'pdf'
    elif operation == 'compress':
        source, target = 'pdf', 'compress'
    else:
        raise RuntimeError('Unsupported conversion for PDFConversionAPI')
    if target == 'compress':
        url = 'https://api.pdfconversionapi.com/v2/convert/pdf/to/compress'
        fields = {'Preset': os.getenv('PDF_COMPRESSION_PRESET', 'ebook')}
    else:
        url = 'https://api.pdfconversionapi.com/v2/convert/' + source + '/to/' + target
        fields = {}
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, follow_redirects=True) as client:
        response = await client.post(url, headers={'Authorization': 'Bearer ' + key},
                                     files=[('File', (filename, data, 'application/octet-stream'))], data=fields)
        response.raise_for_status()
        payload = response.json()
    files = payload.get('Files') or []
    if not files or not files[0].get('FileData'):
        raise RuntimeError('PDFConversionAPI returned no converted file')
    result = base64.b64decode(files[0]['FileData'], validate=True)
    if not result:
        raise RuntimeError('PDFConversionAPI returned an empty file')
    if target in {'pdf', 'compress'} and not result.startswith(b'%PDF'):
        raise RuntimeError('PDFConversionAPI returned a non-PDF file')
    if target == 'docx' and not result.startswith(b'PK'):
        raise RuntimeError('PDFConversionAPI returned a non-DOCX file')
    return result

async def _pdfbear_call(tool: str, filename: str, data: bytes) -> bytes:
    key = os.getenv('PDFBEAR_API_KEY', '')
    if not key:
        raise RuntimeError('PDFBEAR API key is not configured')
    if len(data) > 50 * 1024 * 1024:
        raise RuntimeError('PDFBEAR free tier accepts files up to 50 MB')
    if tool in {'pdf-to-word', 'scan-to-pdfa', 'compress-pdf'}:
        _verify_pdf(data)
        if len(PdfReader(io.BytesIO(data), strict=False).pages) > 30:
            raise RuntimeError('PDFBEAR free tier is limited to 30 pages')
    headers = {'Authorization': 'Bearer ' + key}
    base = 'https://pdfbear.com/api/v1'
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, follow_redirects=True) as client:
        started = await client.post(base + '/jobs', headers=headers,
                                    data={'tool': tool},
                                    files={'file': (filename, data, 'application/octet-stream')})
        started.raise_for_status()
        job = started.json()
        job_id = job.get('job_id')
        if not job_id:
            raise RuntimeError('PDFBEAR did not return a job id')
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            status_response = await client.get(base + '/jobs/' + str(job_id), headers=headers)
            status_response.raise_for_status()
            status = status_response.json()
            if status.get('status') == 'completed':
                downloaded = await client.get(base + '/jobs/' + str(job_id) + '/download', headers=headers)
                downloaded.raise_for_status()
                if not downloaded.content:
                    raise RuntimeError('PDFBEAR returned an empty result')
                if tool == 'pdf-to-word' and not downloaded.content.startswith(b'PK'):
                    raise RuntimeError('PDFBEAR returned a non-DOCX file')
                if tool in {'word-to-pdf', 'scan-to-pdfa', 'compress-pdf'} and not downloaded.content.startswith(b'%PDF'):
                    raise RuntimeError('PDFBEAR returned a non-PDF file')
                return downloaded.content
            if status.get('status') in {'failed', 'needs_action'}:
                message = (status.get('error') or {}).get('message', 'job failed')
                raise RuntimeError('PDFBEAR: ' + str(message)[:180])
            await asyncio.sleep(1.5)
    raise RuntimeError('PDFBEAR conversion timed out')

async def _run_remote(operation: str, filename: str, data: bytes) -> bytes:
    candidates: list[tuple[str, Callable[[], object]]] = []
    stirling_urls = _urls('STIRLING_URLS')
    gotenberg_urls = _urls('GOTENBERG_URLS')
    api_key = os.getenv('STIRLING_API_KEY', '')
    if operation in {'pdf_to_word', 'word_to_pdf'} and os.getenv('PDFCONVERSIONAPI_KEY'):
        candidates.append(('pdfconversionapi', lambda: _pdfconversion_call(operation, filename, data)))
    if operation == 'remote_compress' and os.getenv('PDFCONVERSIONAPI_KEY'):
        candidates.append(('pdfconversionapi', lambda: _pdfconversion_call('compress', filename, data)))
    if operation == 'pdf_to_word' and os.getenv('PDFBEAR_API_KEY'):
        candidates.append(('pdfbear', lambda: _pdfbear_call('pdf-to-word', filename, data)))
    if operation == 'word_to_pdf' and os.getenv('PDFBEAR_API_KEY'):
        candidates.append(('pdfbear', lambda: _pdfbear_call('word-to-pdf', filename, data)))
    if operation == 'remote_compress' and os.getenv('PDFBEAR_API_KEY'):
        candidates.append(('pdfbear', lambda: _pdfbear_call('compress-pdf', filename, data)))
    if operation == 'word_to_pdf':
        for url in gotenberg_urls:
            candidates.append(('gotenberg:' + url, lambda u=url: _gotenberg_convert(u, filename, data)))
        for url in stirling_urls:
            candidates.append(('stirling:' + url, lambda u=url: _post_provider(u, '/api/v1/convert/file/pdf', filename, data, {}, api_key)))
    elif operation == 'pdf_to_word':
        for url in stirling_urls:
            candidates.append(('stirling:' + url, lambda u=url: _post_provider(u, '/api/v1/convert/pdf/word', filename, data, {'outputFormat': 'docx'}, api_key)))
    elif operation == 'ocr':
        languages = os.getenv('PDF_OCR_LANGUAGES', 'ara,eng')
        for url in stirling_urls:
            fields = [('languages', language) for language in languages.split(',') if language] + [('ocrType', 'skip-text')]
            candidates.append(('stirling:' + url, lambda u=url, f=fields: _post_provider(u, '/api/v1/misc/ocr-pdf', filename, data, f, api_key)))
        if os.getenv('PDFBEAR_API_KEY'):
            candidates.append(('pdfbear', lambda: _pdfbear_call('scan-to-pdfa', filename, data)))
    elif operation == 'remote_compress':
        for url in stirling_urls:
            candidates.append(('stirling:' + url, lambda u=url: _post_provider(u, '/api/v1/misc/compress-pdf', filename, data, {'optimizeLevel': '5'}, api_key)))
    if not candidates:
        raise HTTPException(503, 'لا يوجد محرك مجاني مضبوط لهذه العملية.')
    now = time.monotonic()
    def _provider_order(item: tuple[str, Callable[[], object]]) -> tuple[bool, int, float]:
        name = item[0]
        cooling_down = provider_cooldown_until.get(name, 0) > now
        # Arabic OCR quality takes precedence over raw speed: prefer configured
        # Stirling instances (with Arabic language packs) before PDFBEAR OCR.
        priority = 0
        if operation == 'ocr' and name == 'pdfbear':
            priority = 1
        return (cooling_down, priority, provider_latency.get(name, 999999))
    candidates.sort(key=_provider_order)
    errors = []
    for name, call in candidates:
        started = time.perf_counter()
        try:
            result = await call()
            elapsed = time.perf_counter() - started
            provider_latency[name] = elapsed if name not in provider_latency else provider_latency[name] * 0.7 + elapsed * 0.3
            provider_failures[name] = 0
            provider_cooldown_until.pop(name, None)
            return result
        except Exception as exc:
            provider_failures[name] += 1
            delay = min(180, 10 * (2 ** min(provider_failures[name] - 1, 4)))
            provider_cooldown_until[name] = time.monotonic() + delay
            errors.append(name + ': ' + type(exc).__name__)
    raise HTTPException(502, 'تعذرت المعالجة عبر المحركات المتاحة: ' + '; '.join(errors))

@app.get("/")
async def root():
    return {"service": "Hard Study PDF Smart Router", "status": "online", "version": APP_VERSION}


@app.get("/health")
async def health():
    return {"status": "online", "version": APP_VERSION,
            "engines": {"local": "ready", "stirling_configured": bool(_urls("STIRLING_URLS")),
                        "gotenberg_configured": bool(_urls("GOTENBERG_URLS")),
                        "pdfconversionapi_configured": bool(os.getenv("PDFCONVERSIONAPI_KEY")),
                        "pdfbear_configured": bool(os.getenv("PDFBEAR_API_KEY"))},
            "limits": {"max_upload_mb": MAX_UPLOAD_MB, "max_batch_mb": MAX_BATCH_MB, "max_concurrent_jobs": MAX_CONCURRENT_JOBS}}


@app.get("/v1/capabilities")
async def capabilities():
    return {
        "local": ["merge", "split", "compress", "images_to_pdf", "text_to_pdf", "text_to_word", "extract_text"],
        "remote": ["word_to_pdf", "pdf_to_word", "ocr", "remote_compress"],
        "configured": {"stirling": len(_urls("STIRLING_URLS")), "gotenberg": len(_urls("GOTENBERG_URLS")),
                       "pdfconversionapi": bool(os.getenv("PDFCONVERSIONAPI_KEY")), "pdfbear": bool(os.getenv("PDFBEAR_API_KEY"))},
        "note": "Remote operations are enabled only when an optional provider URL or free-tier API key is configured."
    }


@app.post("/v1/merge")
async def merge(files: list[UploadFile] = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    if len(files) < 2:
        raise HTTPException(400, "أرفق ملفي PDF على الأقل.")
    async with JOB_SEMAPHORE:
        payloads = await _read_uploads(files)
        result = _merge(payloads)
    return _pdf_response(result, "merged.pdf")


@app.post("/v1/split")
async def split(file: UploadFile = File(...), start_page: int = Form(1), end_page: int = Form(0),
                x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    async with JOB_SEMAPHORE:
        result = _split(data, start_page, end_page)
    return _pdf_response(result, "split.pdf")


@app.post("/v1/compress")
async def compress(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    async with JOB_SEMAPHORE:
        result = _compress(data)
    if len(result) >= len(data) and (_urls("STIRLING_URLS") or os.getenv("PDFCONVERSIONAPI_KEY") or os.getenv("PDFBEAR_API_KEY")):
        try:
            result = await _run_remote("remote_compress", file.filename or "document.pdf", data)
        except HTTPException:
            result = data
    elif len(result) >= len(data):
        result = data
    return _pdf_response(result, "compressed.pdf")


@app.post("/v1/images-to-pdf")
async def images_to_pdf(files: list[UploadFile] = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    async with JOB_SEMAPHORE:
        raw_files = await _read_uploads(files)
        payloads = [(f.filename or "image", data) for f, data in zip(files, raw_files)]
        result = _images_to_pdf(payloads)
    return _pdf_response(result, "images.pdf")


@app.post("/v1/text-to-pdf")
async def text_to_pdf(text: str = Form(...), font_size: int = Form(12),
                      x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    if len(text) > 200_000:
        raise HTTPException(413, "النص طويل جداً.")
    async with JOB_SEMAPHORE:
        result = _text_to_pdf(text, font_size)
    return _pdf_response(result, "text.pdf")


@app.post("/v1/text-to-word")
async def text_to_word(text: str = Form(...), font_name: str = Form('Arial'), font_size: int = Form(12),
                       x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    if len(text) > 200_000:
        raise HTTPException(413, "النص طويل جداً.")
    async with JOB_SEMAPHORE:
        result = _text_to_docx(text, font_name, font_size)
    return _pdf_response(result, "text.docx",
                         "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

@app.post("/v1/extract-text")
async def extract_text(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    result = _extract_text(data)
    if not result.strip() and (_urls("STIRLING_URLS") or os.getenv("PDFBEAR_API_KEY")):
        async with JOB_SEMAPHORE:
            searchable_pdf = await _run_remote("ocr", file.filename or "scan.pdf", data)
        result = _extract_text(searchable_pdf)
    return Response(result, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="extracted.txt"'})


@app.post("/v1/word-to-pdf")
async def word_to_pdf(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    async with JOB_SEMAPHORE:
        result = await _run_remote("word_to_pdf", file.filename or "document.docx", data)
    return _pdf_response(result, "converted.pdf")


@app.post("/v1/pdf-to-word")
async def pdf_to_word(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    _verify_pdf(data)
    async with JOB_SEMAPHORE:
        result = await _run_remote("pdf_to_word", file.filename or "document.pdf", data)
    return _pdf_response(result, "converted.docx",
                         "application/vnd.openxmlformats-officedocument.wordprocessingml.document")


@app.post("/v1/ocr")
async def ocr(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    _verify_pdf(data)
    async with JOB_SEMAPHORE:
        result = await _run_remote("ocr", file.filename or "scan.pdf", data)
    return _pdf_response(result, "searchable.pdf")


@app.post("/v1/remote-compress")
async def remote_compress(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    _verify_pdf(data)
    async with JOB_SEMAPHORE:
        result = await _run_remote("remote_compress", file.filename or "document.pdf", data)
    return _pdf_response(result, "compressed.pdf")
)

    def apply_direction(paragraph, value):
        rtl = bool(arabic_re.search(value))
        paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT if rtl else WD_ALIGN_PARAGRAPH.LEFT
        ppr = paragraph._p.get_or_add_pPr()
        bidi = ppr.find(qn('w:bidi'))
        if bidi is None:
            bidi = OxmlElement('w:bidi')
            ppr.append(bidi)
        bidi.set(qn('w:val'), '1' if rtl else '0')
        paragraph.paragraph_format.line_spacing = 1.05
        paragraph.paragraph_format.space_before = Pt(0)
        paragraph.paragraph_format.space_after = Pt(3)
        for run in paragraph.runs:
            run.font.name = chosen_font
            rpr = run._element.get_or_add_rPr()
            fonts = rpr.rFonts
            if fonts is None:
                fonts = OxmlElement('w:rFonts')
                rpr.insert(0, fonts)
            for key in ('ascii', 'hAnsi', 'eastAsia', 'cs'):
                fonts.set(qn('w:' + key), chosen_font)
            if rtl:
                rtl_el = rpr.find(qn('w:rtl'))
                if rtl_el is None:
                    rtl_el = OxmlElement('w:rtl')
                    rpr.append(rtl_el)
                rtl_el.set(qn('w:val'), '1')

    lines = [line.strip() for line in text.replace('\\r\\n', '\\n').replace('\\r', '\\n').split('\\n')]
    content_lines = [line for line in lines if line]
    first_content = True
    for line in content_lines:
        if line.startswith('### '):
            paragraph = document.add_heading(line[4:].strip(), level=2)
        elif line.startswith('## '):
            paragraph = document.add_heading(line[3:].strip(), level=1)
        elif line.startswith('# '):
            paragraph = document.add_heading(line[2:].strip(), level=1)
        elif first_content and len(line) <= 140:
            paragraph = document.add_paragraph(style='Title')
            paragraph.add_run(line)
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        elif numbered_heading_re.match(line) and len(line) <= 100:
            paragraph = document.add_heading(line, level=1)
        elif bullet_re.match(line):
            paragraph = document.add_paragraph(bullet_re.sub('', line, count=1), style='List Bullet')
        else:
            paragraph = document.add_paragraph(line)
        apply_direction(paragraph, line)
        if first_content and paragraph.style.name == 'Title':
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        first_content = False

    output = io.BytesIO()
    document.save(output)
    return output.getvalue()

def _extract_text(data: bytes) -> bytes:
    _verify_pdf(data)
    document = fitz.open(stream=data, filetype="pdf")
    text = "\n\n".join(page.get_text("text") for page in document)
    document.close()
    return text.encode("utf-8")


async def _post_provider(url: str, path: str, filename: str, data: bytes,
                         fields: dict[str, str] | list[tuple[str, str]], api_key: str = "") -> bytes:
    headers = {"X-API-KEY": api_key} if api_key else {}
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, follow_redirects=True) as client:
        response = await client.post(
            f"{url}{path}", headers=headers,
            files={"fileInput": (filename, data, "application/pdf")},
            data=fields,
        )
        response.raise_for_status()
        result = response.content
        if not result or result[:4] != b"%PDF" and not result.startswith(b"PK"):
            raise RuntimeError(f"Provider returned an unexpected file (HTTP {response.status_code})")
        return result


async def _gotenberg_convert(url: str, filename: str, data: bytes) -> bytes:
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, follow_redirects=True) as client:
        response = await client.post(
            f"{url}/forms/convert",
            files={"files": (filename, data, "application/octet-stream")},
        )
        response.raise_for_status()
        if not response.content.startswith(b"%PDF"):
            raise RuntimeError("Gotenberg returned a non-PDF response")
        return response.content


async def _pdfconversion_call(operation: str, filename: str, data: bytes) -> bytes:
    key = os.getenv('PDFCONVERSIONAPI_KEY', '')
    if not key:
        raise RuntimeError('PDFConversionAPI key is not configured')
    if len(data) > 10 * 1024 * 1024:
        raise RuntimeError('PDFConversionAPI free tier accepts files up to 10 MB')
    extension = filename.rsplit('.', 1)[-1].lower() if '.' in filename else 'pdf'
    if operation == 'pdf_to_word':
        source, target = 'pdf', 'docx'
    elif operation == 'word_to_pdf' and extension in {'doc', 'docx', 'odt', 'rtf'}:
        source, target = extension, 'pdf'
    elif operation == 'compress':
        source, target = 'pdf', 'compress'
    else:
        raise RuntimeError('Unsupported conversion for PDFConversionAPI')
    if target == 'compress':
        url = 'https://api.pdfconversionapi.com/v2/convert/pdf/to/compress'
        fields = {'Preset': os.getenv('PDF_COMPRESSION_PRESET', 'ebook')}
    else:
        url = 'https://api.pdfconversionapi.com/v2/convert/' + source + '/to/' + target
        fields = {}
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, follow_redirects=True) as client:
        response = await client.post(url, headers={'Authorization': 'Bearer ' + key},
                                     files=[('File', (filename, data, 'application/octet-stream'))], data=fields)
        response.raise_for_status()
        payload = response.json()
    files = payload.get('Files') or []
    if not files or not files[0].get('FileData'):
        raise RuntimeError('PDFConversionAPI returned no converted file')
    result = base64.b64decode(files[0]['FileData'], validate=True)
    if not result:
        raise RuntimeError('PDFConversionAPI returned an empty file')
    if target in {'pdf', 'compress'} and not result.startswith(b'%PDF'):
        raise RuntimeError('PDFConversionAPI returned a non-PDF file')
    if target == 'docx' and not result.startswith(b'PK'):
        raise RuntimeError('PDFConversionAPI returned a non-DOCX file')
    return result

async def _pdfbear_call(tool: str, filename: str, data: bytes) -> bytes:
    key = os.getenv('PDFBEAR_API_KEY', '')
    if not key:
        raise RuntimeError('PDFBEAR API key is not configured')
    if len(data) > 50 * 1024 * 1024:
        raise RuntimeError('PDFBEAR free tier accepts files up to 50 MB')
    if tool in {'pdf-to-word', 'scan-to-pdfa', 'compress-pdf'}:
        _verify_pdf(data)
        if len(PdfReader(io.BytesIO(data), strict=False).pages) > 30:
            raise RuntimeError('PDFBEAR free tier is limited to 30 pages')
    headers = {'Authorization': 'Bearer ' + key}
    base = 'https://pdfbear.com/api/v1'
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, follow_redirects=True) as client:
        started = await client.post(base + '/jobs', headers=headers,
                                    data={'tool': tool},
                                    files={'file': (filename, data, 'application/octet-stream')})
        started.raise_for_status()
        job = started.json()
        job_id = job.get('job_id')
        if not job_id:
            raise RuntimeError('PDFBEAR did not return a job id')
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            status_response = await client.get(base + '/jobs/' + str(job_id), headers=headers)
            status_response.raise_for_status()
            status = status_response.json()
            if status.get('status') == 'completed':
                downloaded = await client.get(base + '/jobs/' + str(job_id) + '/download', headers=headers)
                downloaded.raise_for_status()
                if not downloaded.content:
                    raise RuntimeError('PDFBEAR returned an empty result')
                if tool == 'pdf-to-word' and not downloaded.content.startswith(b'PK'):
                    raise RuntimeError('PDFBEAR returned a non-DOCX file')
                if tool in {'word-to-pdf', 'scan-to-pdfa', 'compress-pdf'} and not downloaded.content.startswith(b'%PDF'):
                    raise RuntimeError('PDFBEAR returned a non-PDF file')
                return downloaded.content
            if status.get('status') in {'failed', 'needs_action'}:
                message = (status.get('error') or {}).get('message', 'job failed')
                raise RuntimeError('PDFBEAR: ' + str(message)[:180])
            await asyncio.sleep(1.5)
    raise RuntimeError('PDFBEAR conversion timed out')

async def _run_remote(operation: str, filename: str, data: bytes) -> bytes:
    candidates: list[tuple[str, Callable[[], object]]] = []
    stirling_urls = _urls('STIRLING_URLS')
    gotenberg_urls = _urls('GOTENBERG_URLS')
    api_key = os.getenv('STIRLING_API_KEY', '')
    if operation in {'pdf_to_word', 'word_to_pdf'} and os.getenv('PDFCONVERSIONAPI_KEY'):
        candidates.append(('pdfconversionapi', lambda: _pdfconversion_call(operation, filename, data)))
    if operation == 'remote_compress' and os.getenv('PDFCONVERSIONAPI_KEY'):
        candidates.append(('pdfconversionapi', lambda: _pdfconversion_call('compress', filename, data)))
    if operation == 'pdf_to_word' and os.getenv('PDFBEAR_API_KEY'):
        candidates.append(('pdfbear', lambda: _pdfbear_call('pdf-to-word', filename, data)))
    if operation == 'word_to_pdf' and os.getenv('PDFBEAR_API_KEY'):
        candidates.append(('pdfbear', lambda: _pdfbear_call('word-to-pdf', filename, data)))
    if operation == 'remote_compress' and os.getenv('PDFBEAR_API_KEY'):
        candidates.append(('pdfbear', lambda: _pdfbear_call('compress-pdf', filename, data)))
    if operation == 'word_to_pdf':
        for url in gotenberg_urls:
            candidates.append(('gotenberg:' + url, lambda u=url: _gotenberg_convert(u, filename, data)))
        for url in stirling_urls:
            candidates.append(('stirling:' + url, lambda u=url: _post_provider(u, '/api/v1/convert/file/pdf', filename, data, {}, api_key)))
    elif operation == 'pdf_to_word':
        for url in stirling_urls:
            candidates.append(('stirling:' + url, lambda u=url: _post_provider(u, '/api/v1/convert/pdf/word', filename, data, {'outputFormat': 'docx'}, api_key)))
    elif operation == 'ocr':
        languages = os.getenv('PDF_OCR_LANGUAGES', 'ara,eng')
        for url in stirling_urls:
            fields = [('languages', language) for language in languages.split(',') if language] + [('ocrType', 'skip-text')]
            candidates.append(('stirling:' + url, lambda u=url, f=fields: _post_provider(u, '/api/v1/misc/ocr-pdf', filename, data, f, api_key)))
        if os.getenv('PDFBEAR_API_KEY'):
            candidates.append(('pdfbear', lambda: _pdfbear_call('scan-to-pdfa', filename, data)))
    elif operation == 'remote_compress':
        for url in stirling_urls:
            candidates.append(('stirling:' + url, lambda u=url: _post_provider(u, '/api/v1/misc/compress-pdf', filename, data, {'optimizeLevel': '5'}, api_key)))
    if not candidates:
        raise HTTPException(503, 'لا يوجد محرك مجاني مضبوط لهذه العملية.')
    now = time.monotonic()
    def _provider_order(item: tuple[str, Callable[[], object]]) -> tuple[bool, int, float]:
        name = item[0]
        cooling_down = provider_cooldown_until.get(name, 0) > now
        # Arabic OCR quality takes precedence over raw speed: prefer configured
        # Stirling instances (with Arabic language packs) before PDFBEAR OCR.
        priority = 0
        if operation == 'ocr' and name == 'pdfbear':
            priority = 1
        return (cooling_down, priority, provider_latency.get(name, 999999))
    candidates.sort(key=_provider_order)
    errors = []
    for name, call in candidates:
        started = time.perf_counter()
        try:
            result = await call()
            elapsed = time.perf_counter() - started
            provider_latency[name] = elapsed if name not in provider_latency else provider_latency[name] * 0.7 + elapsed * 0.3
            provider_failures[name] = 0
            provider_cooldown_until.pop(name, None)
            return result
        except Exception as exc:
            provider_failures[name] += 1
            delay = min(180, 10 * (2 ** min(provider_failures[name] - 1, 4)))
            provider_cooldown_until[name] = time.monotonic() + delay
            errors.append(name + ': ' + type(exc).__name__)
    raise HTTPException(502, 'تعذرت المعالجة عبر المحركات المتاحة: ' + '; '.join(errors))

@app.get("/")
async def root():
    return {"service": "Hard Study PDF Smart Router", "status": "online", "version": APP_VERSION}


@app.get("/health")
async def health():
    return {"status": "online", "version": APP_VERSION,
            "engines": {"local": "ready", "stirling_configured": bool(_urls("STIRLING_URLS")),
                        "gotenberg_configured": bool(_urls("GOTENBERG_URLS")),
                        "pdfconversionapi_configured": bool(os.getenv("PDFCONVERSIONAPI_KEY")),
                        "pdfbear_configured": bool(os.getenv("PDFBEAR_API_KEY"))},
            "limits": {"max_upload_mb": MAX_UPLOAD_MB, "max_batch_mb": MAX_BATCH_MB, "max_concurrent_jobs": MAX_CONCURRENT_JOBS}}


@app.get("/v1/capabilities")
async def capabilities():
    return {
        "local": ["merge", "split", "compress", "images_to_pdf", "text_to_pdf", "text_to_word", "extract_text"],
        "remote": ["word_to_pdf", "pdf_to_word", "ocr", "remote_compress"],
        "configured": {"stirling": len(_urls("STIRLING_URLS")), "gotenberg": len(_urls("GOTENBERG_URLS")),
                       "pdfconversionapi": bool(os.getenv("PDFCONVERSIONAPI_KEY")), "pdfbear": bool(os.getenv("PDFBEAR_API_KEY"))},
        "note": "Remote operations are enabled only when an optional provider URL or free-tier API key is configured."
    }


@app.post("/v1/merge")
async def merge(files: list[UploadFile] = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    if len(files) < 2:
        raise HTTPException(400, "أرفق ملفي PDF على الأقل.")
    async with JOB_SEMAPHORE:
        payloads = await _read_uploads(files)
        result = _merge(payloads)
    return _pdf_response(result, "merged.pdf")


@app.post("/v1/split")
async def split(file: UploadFile = File(...), start_page: int = Form(1), end_page: int = Form(0),
                x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    async with JOB_SEMAPHORE:
        result = _split(data, start_page, end_page)
    return _pdf_response(result, "split.pdf")


@app.post("/v1/compress")
async def compress(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    async with JOB_SEMAPHORE:
        result = _compress(data)
    if len(result) >= len(data) and (_urls("STIRLING_URLS") or os.getenv("PDFCONVERSIONAPI_KEY") or os.getenv("PDFBEAR_API_KEY")):
        try:
            result = await _run_remote("remote_compress", file.filename or "document.pdf", data)
        except HTTPException:
            result = data
    elif len(result) >= len(data):
        result = data
    return _pdf_response(result, "compressed.pdf")


@app.post("/v1/images-to-pdf")
async def images_to_pdf(files: list[UploadFile] = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    async with JOB_SEMAPHORE:
        raw_files = await _read_uploads(files)
        payloads = [(f.filename or "image", data) for f, data in zip(files, raw_files)]
        result = _images_to_pdf(payloads)
    return _pdf_response(result, "images.pdf")


@app.post("/v1/text-to-pdf")
async def text_to_pdf(text: str = Form(...), font_size: int = Form(12),
                      x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    if len(text) > 200_000:
        raise HTTPException(413, "النص طويل جداً.")
    async with JOB_SEMAPHORE:
        result = _text_to_pdf(text, font_size)
    return _pdf_response(result, "text.pdf")


@app.post("/v1/text-to-word")
async def text_to_word(text: str = Form(...), font_name: str = Form('Arial'), font_size: int = Form(12),
                       x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    if len(text) > 200_000:
        raise HTTPException(413, "النص طويل جداً.")
    async with JOB_SEMAPHORE:
        result = _text_to_docx(text, font_name, font_size)
    return _pdf_response(result, "text.docx",
                         "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

@app.post("/v1/extract-text")
async def extract_text(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    result = _extract_text(data)
    if not result.strip() and (_urls("STIRLING_URLS") or os.getenv("PDFBEAR_API_KEY")):
        async with JOB_SEMAPHORE:
            searchable_pdf = await _run_remote("ocr", file.filename or "scan.pdf", data)
        result = _extract_text(searchable_pdf)
    return Response(result, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="extracted.txt"'})


@app.post("/v1/word-to-pdf")
async def word_to_pdf(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    async with JOB_SEMAPHORE:
        result = await _run_remote("word_to_pdf", file.filename or "document.docx", data)
    return _pdf_response(result, "converted.pdf")


@app.post("/v1/pdf-to-word")
async def pdf_to_word(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    _verify_pdf(data)
    async with JOB_SEMAPHORE:
        result = await _run_remote("pdf_to_word", file.filename or "document.pdf", data)
    return _pdf_response(result, "converted.docx",
                         "application/vnd.openxmlformats-officedocument.wordprocessingml.document")


@app.post("/v1/ocr")
async def ocr(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    _verify_pdf(data)
    async with JOB_SEMAPHORE:
        result = await _run_remote("ocr", file.filename or "scan.pdf", data)
    return _pdf_response(result, "searchable.pdf")


@app.post("/v1/remote-compress")
async def remote_compress(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    _verify_pdf(data)
    async with JOB_SEMAPHORE:
        result = await _run_remote("remote_compress", file.filename or "document.pdf", data)
    return _pdf_response(result, "compressed.pdf")
