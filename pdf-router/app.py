from __future__ import annotations

import asyncio
import base64
import io
import json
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
from document_layout import Layout, render_docx, render_pdf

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


def _pdf_preview_images(data: bytes, scale: float = 1.5) -> dict:
    """Rasterize each PDF page server-side so Telegram Mini Apps display the exact PDF layout."""
    _verify_pdf(data)
    try:
        document = fitz.open(stream=data, filetype="pdf")
        pages = []
        matrix = fitz.Matrix(scale, scale)
        for index, page in enumerate(document):
            pixmap = page.get_pixmap(matrix=matrix, alpha=False, colorspace=fitz.csRGB)
            pages.append({
                "page": index + 1,
                "width": pixmap.width,
                "height": pixmap.height,
                "image": base64.b64encode(pixmap.tobytes("png")).decode("ascii"),
            })
        document.close()
        return {"pages": pages, "renderer": "mupdf"}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(422, "تعذر تجهيز صور معاينة PDF.") from exc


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

def _shape_text(value: str, base_dir: str = "R") -> str:
    # Keep mixed Arabic/Latin runs in their logical order while shaping Arabic.
    return get_display(arabic_reshaper.reshape(value), base_dir=base_dir)


def _line_is_rtl(value: str) -> bool:
    for char in value:
        if "\u0600" <= char <= "\u06ff":
            return True
        if char.isalpha():
            return False
    return False

def _layout_from_options(font_name="Arial", font_size=12, color_mode="multi", **options):
    return Layout.from_values(
        font_name=font_name, body_size=font_size, color_mode=color_mode,
        title_size=options.get("title_size", 18),
        h1_size=options.get("h1_size", 16),
        h2_size=options.get("h2_size", 14),
        page_size=options.get("page_size", "A4"),
        orientation=options.get("orientation", "auto"),
        margin_top=options.get("margin_top", 2),
        margin_bottom=options.get("margin_bottom", 2),
        margin_left=options.get("margin_left", 2),
        margin_right=options.get("margin_right", 2),
        line_spacing=options.get("line_spacing", 1.15),
        paragraph_spacing=options.get("paragraph_spacing", 4),
        border_style=options.get("border_style", "none"),
        border_width=options.get("border_width", 1),
        border_color=options.get("border_color", "#1F4E79"),
        page_number_position=options.get("page_number_position", "none"),
        alignment=options.get("alignment", "auto"),
        title_color=options.get("title_color", ""), h1_color=options.get("h1_color", ""),
        h2_color=options.get("h2_color", ""), body_color=options.get("body_color", ""),
        inline_styles=options.get("inline_styles", []),
    )


def _text_to_pdf(text: str, font_size: int = 12, color_mode: str = "multi", heading_overrides=None, **options) -> bytes:
    """Render PDF using the shared document structure and layout specification."""
    return render_pdf(text, _layout_from_options(font_size=font_size, color_mode=color_mode, **options), heading_overrides=heading_overrides)


def _text_to_docx(text: str, font_name: str = "Arial", font_size: int = 12,
                  color_mode: str = "multi", heading_overrides=None, **options) -> bytes:
    """Render DOCX using the same structure and layout specification as PDF."""
    return render_docx(text, _layout_from_options(
        font_name=font_name, font_size=font_size, color_mode=color_mode, **options
    ), heading_overrides=heading_overrides)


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




def _pdf_to_editable_docx(data: bytes) -> bytes:
    """Free, self-hosted PDF-to-DOCX conversion. No third-party API or paid quota."""
    from pdf2docx import Converter
    _verify_pdf(data)
    with fitz.open(stream=data, filetype="pdf") as source:
        if source.is_encrypted:
            raise HTTPException(400, "ملف PDF محمي بكلمة مرور.")
        if len(source) > 100:
            raise HTTPException(413, "الحد الأقصى للتحويل المجاني المحلي 100 صفحة.")
    with tempfile.TemporaryDirectory(prefix="hs-pdf2docx-") as temp_dir:
        input_path = Path(temp_dir) / "source.pdf"
        output_path = Path(temp_dir) / "converted.docx"
        input_path.write_bytes(data)
        converter = Converter(str(input_path))
        try:
            converter.convert(str(output_path), start=0, end=None, multi_processing=False)
        finally:
            converter.close()
        if not output_path.is_file() or output_path.stat().st_size < 500:
            raise RuntimeError("محرك التحويل لم ينتج ملف Word صالحاً.")
        result = output_path.read_bytes()
    if not result.startswith(b"PK"):
        raise RuntimeError("صيغة ملف Word الناتج غير صحيحة.")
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
        "local": ["merge", "split", "compress", "images_to_pdf", "text_to_pdf", "text_to_word", "extract_text", "pdf_to_word"],
        "remote": ["word_to_pdf", "ocr", "remote_compress"],
        "configured": {"stirling": len(_urls("STIRLING_URLS")), "gotenberg": len(_urls("GOTENBERG_URLS")),
                       "pdfconversionapi": bool(os.getenv("PDFCONVERSIONAPI_KEY")), "pdfbear": bool(os.getenv("PDFBEAR_API_KEY"))},
        "note": "Remote operations are enabled only when an optional provider URL or free-tier API key is configured."
    }




@app.post("/v1/pdf-to-word")
async def pdf_to_word(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    async with JOB_SEMAPHORE:
        try:
            result = await asyncio.to_thread(_pdf_to_editable_docx, data)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(502, "تعذر تحويل PDF إلى Word بالمحرك المحلي المجاني: " + str(exc)[:220]) from exc
    name = Path(file.filename or "document.pdf").stem[:100] + ".docx"
    return _pdf_response(result, name, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")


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
async def text_to_pdf(
    text: str = Form(...), font_name: str = Form("Arial"), font_size: int = Form(12),
    color_mode: str = Form("multi"), title_size: int = Form(18),
    h1_size: int = Form(16), h2_size: int = Form(14),
    page_size: str = Form("A4"), orientation: str = Form("auto"),
    margin_top: float = Form(2), margin_bottom: float = Form(2),
    margin_left: float = Form(2), margin_right: float = Form(2),
    line_spacing: float = Form(1.15), paragraph_spacing: float = Form(4),
    heading_overrides: str = Form("{}"),
    border_style: str = Form("none"), border_width: float = Form(1),
    border_color: str = Form("#1F4E79"), page_number_position: str = Form("none"),
    alignment: str = Form("auto"),
    title_color: str = Form(""), h1_color: str = Form(""), h2_color: str = Form(""), body_color: str = Form(""),
    inline_styles: str = Form("[]"),
    x_pdf_router_token: str | None = Header(default=None),
):
    _auth(x_pdf_router_token)
    if len(text) > 200_000:
        raise HTTPException(413, "النص طويل جداً.")
    try:
        selected_headings = json.loads(heading_overrides or "{}")
    except (TypeError, ValueError):
        raise HTTPException(400, "تصنيفات العناوين غير صالحة.")
    if not isinstance(selected_headings, dict) or len(selected_headings) > 100:
        raise HTTPException(400, "عدد تصنيفات العناوين غير صالح.")
    selected_headings = {str(k)[:500]: v for k, v in selected_headings.items()
                         if isinstance(v, str) and v in {"title", "h1", "h2", "body"}}
    try: selected_inline_styles = json.loads(inline_styles or "[]")
    except (TypeError, ValueError): raise HTTPException(400, "تنسيقات النص المحدد غير صالحة.")
    if not isinstance(selected_inline_styles, list) or len(selected_inline_styles) > 120:
        raise HTTPException(400, "عدد تنسيقات النص المحدد غير صالح.")
    options = dict(title_size=title_size, h1_size=h1_size, h2_size=h2_size,
                   page_size=page_size, orientation=orientation,
                   margin_top=margin_top, margin_bottom=margin_bottom,
                   margin_left=margin_left, margin_right=margin_right,
                   line_spacing=line_spacing, paragraph_spacing=paragraph_spacing,
                   font_name=font_name, heading_overrides=selected_headings,
                   border_style=border_style, border_width=border_width, border_color=border_color,
                   page_number_position=page_number_position, alignment=alignment, title_color=title_color,
                   h1_color=h1_color, h2_color=h2_color, body_color=body_color,
                   inline_styles=selected_inline_styles)
    async with JOB_SEMAPHORE:
        result = _text_to_pdf(text, font_size, color_mode, **options)
    return _pdf_response(result, "text.pdf")


@app.post("/v1/text-to-word")
async def text_to_word(
    text: str = Form(...), font_name: str = Form("Arial"), font_size: int = Form(12),
    color_mode: str = Form("multi"), title_size: int = Form(18),
    h1_size: int = Form(16), h2_size: int = Form(14),
    page_size: str = Form("A4"), orientation: str = Form("auto"),
    margin_top: float = Form(2), margin_bottom: float = Form(2),
    margin_left: float = Form(2), margin_right: float = Form(2),
    line_spacing: float = Form(1.15), paragraph_spacing: float = Form(4),
    heading_overrides: str = Form("{}"),
    border_style: str = Form("none"), border_width: float = Form(1),
    border_color: str = Form("#1F4E79"), page_number_position: str = Form("none"),
    alignment: str = Form("auto"),
    title_color: str = Form(""), h1_color: str = Form(""), h2_color: str = Form(""), body_color: str = Form(""),
    inline_styles: str = Form("[]"),
    x_pdf_router_token: str | None = Header(default=None),
):
    _auth(x_pdf_router_token)
    if len(text) > 200_000:
        raise HTTPException(413, "النص طويل جداً.")
    try:
        selected_headings = json.loads(heading_overrides or "{}")
    except (TypeError, ValueError):
        raise HTTPException(400, "تصنيفات العناوين غير صالحة.")
    if not isinstance(selected_headings, dict) or len(selected_headings) > 100:
        raise HTTPException(400, "عدد تصنيفات العناوين غير صالح.")
    selected_headings = {str(k)[:500]: v for k, v in selected_headings.items()
                         if isinstance(v, str) and v in {"title", "h1", "h2", "body"}}
    try: selected_inline_styles = json.loads(inline_styles or "[]")
    except (TypeError, ValueError): raise HTTPException(400, "تنسيقات النص المحدد غير صالحة.")
    if not isinstance(selected_inline_styles, list) or len(selected_inline_styles) > 120:
        raise HTTPException(400, "عدد تنسيقات النص المحدد غير صالح.")
    options = dict(title_size=title_size, h1_size=h1_size, h2_size=h2_size,
                   page_size=page_size, orientation=orientation,
                   margin_top=margin_top, margin_bottom=margin_bottom,
                   margin_left=margin_left, margin_right=margin_right,
                   line_spacing=line_spacing, paragraph_spacing=paragraph_spacing,
                   heading_overrides=selected_headings, border_style=border_style,
                   border_width=border_width, border_color=border_color,
                   page_number_position=page_number_position, alignment=alignment, title_color=title_color,
                   h1_color=h1_color, h2_color=h2_color, body_color=body_color,
                   inline_styles=selected_inline_styles)
    async with JOB_SEMAPHORE:
        result = _text_to_docx(text, font_name, font_size, color_mode, **options)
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


@app.post("/v1/pdf-preview-images")
async def pdf_preview_images(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    async with JOB_SEMAPHORE:
        result = _pdf_preview_images(data)
    return Response(json.dumps(result, ensure_ascii=False), media_type="application/json")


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
async def text_to_pdf(
    text: str = Form(...), font_name: str = Form("Arial"), font_size: int = Form(12), color_mode: str = Form("multi"),
    title_size: int = Form(18), h1_size: int = Form(16), h2_size: int = Form(14),
    page_size: str = Form("A4"), orientation: str = Form("auto"),
    margin_top: float = Form(2), margin_bottom: float = Form(2),
    margin_left: float = Form(2), margin_right: float = Form(2),
    line_spacing: float = Form(1.15), paragraph_spacing: float = Form(4),
    heading_overrides: str = Form("{}"), alignment: str = Form("auto"),
    inline_styles: str = Form("[]"),
    x_pdf_router_token: str | None = Header(default=None),
):
    _auth(x_pdf_router_token)
    if len(text) > 200_000:
        raise HTTPException(413, "النص طويل جداً.")
    try:
        selected_headings = json.loads(heading_overrides or "{}")
        selected_inline_styles = json.loads(inline_styles or "[]")
    except (TypeError, ValueError):
        raise HTTPException(400, "إعدادات تنسيق النص المحدد غير صالحة.")
    if not isinstance(selected_headings, dict) or not isinstance(selected_inline_styles, list) or len(selected_inline_styles) > 120:
        raise HTTPException(400, "إعدادات تنسيق النص المحدد غير صالحة.")
    options = dict(title_size=title_size, h1_size=h1_size, h2_size=h2_size,
                   page_size=page_size, orientation=orientation,
                   margin_top=margin_top, margin_bottom=margin_bottom,
                   margin_left=margin_left, margin_right=margin_right,
                   line_spacing=line_spacing, paragraph_spacing=paragraph_spacing,
                   alignment=alignment, inline_styles=selected_inline_styles,
                   heading_overrides=selected_headings)
    async with JOB_SEMAPHORE:
        result = _text_to_pdf(text, font_size, color_mode, font_name=font_name, **options)
    return _pdf_response(result, "text.pdf")


@app.post("/v1/text-to-word")
async def text_to_word(
    text: str = Form(...), font_name: str = Form("Arial"), font_size: int = Form(12),
    color_mode: str = Form("multi"), title_size: int = Form(18),
    h1_size: int = Form(16), h2_size: int = Form(14),
    page_size: str = Form("A4"), orientation: str = Form("portrait"),
    margin_top: float = Form(2), margin_bottom: float = Form(2),
    margin_left: float = Form(2), margin_right: float = Form(2),
    line_spacing: float = Form(1.15), paragraph_spacing: float = Form(4),
    heading_overrides: str = Form("{}"), alignment: str = Form("auto"),
    inline_styles: str = Form("[]"),
    x_pdf_router_token: str | None = Header(default=None),
):
    _auth(x_pdf_router_token)
    if len(text) > 200_000:
        raise HTTPException(413, "النص طويل جداً.")
    try:
        selected_headings = json.loads(heading_overrides or "{}")
        selected_inline_styles = json.loads(inline_styles or "[]")
    except (TypeError, ValueError):
        raise HTTPException(400, "إعدادات تنسيق النص المحدد غير صالحة.")
    if not isinstance(selected_headings, dict) or not isinstance(selected_inline_styles, list) or len(selected_inline_styles) > 120:
        raise HTTPException(400, "إعدادات تنسيق النص المحدد غير صالحة.")
    options = dict(title_size=title_size, h1_size=h1_size, h2_size=h2_size,
                   page_size=page_size, orientation=orientation,
                   margin_top=margin_top, margin_bottom=margin_bottom,
                   margin_left=margin_left, margin_right=margin_right,
                   line_spacing=line_spacing, paragraph_spacing=paragraph_spacing,
                   alignment=alignment, inline_styles=selected_inline_styles,
                   heading_overrides=selected_headings)
    async with JOB_SEMAPHORE:
        result = _text_to_docx(text, font_name, font_size, color_mode, **options)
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
