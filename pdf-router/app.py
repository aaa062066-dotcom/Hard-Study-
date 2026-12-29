from __future__ import annotations

import asyncio
import io
import os
import time
import zipfile
from collections import defaultdict
from typing import Callable

import fitz
import httpx
from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import Response, StreamingResponse
from PIL import Image
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

APP_VERSION = "pdf-smart-router-experimental-0.1.0"
MAX_UPLOAD_MB = int(os.getenv("PDF_MAX_UPLOAD_MB", "40"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
REQUEST_TIMEOUT = float(os.getenv("PDF_PROVIDER_TIMEOUT", "45"))
MAX_CONCURRENT_JOBS = max(1, int(os.getenv("PDF_MAX_CONCURRENT_JOBS", "1")))
JOB_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_JOBS)

app = FastAPI(title="Hard Study PDF Smart Router", version=APP_VERSION)
provider_latency: dict[str, float] = {}
provider_failures: dict[str, int] = defaultdict(int)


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


def _verify_pdf(data: bytes) -> None:
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if len(reader.pages) < 1:
            raise ValueError("empty PDF")
    except Exception as exc:
        raise HTTPException(422, "الملف ليس PDF صالحاً أو أنه تالف.") from exc


def _local_merge(data: bytes) -> bytes:
    raise NotImplementedError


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


def _text_to_pdf(text: str, font_size: int = 12) -> bytes:
    output = io.BytesIO()
    page = canvas.Canvas(output, pagesize=A4)
    width, height = A4
    page.setFont("Helvetica", max(7, min(font_size, 28)))
    y = height - 48
    for line in text.splitlines() or [""]:
        if y < 48:
            page.showPage()
            page.setFont("Helvetica", max(7, min(font_size, 28)))
            y = height - 48
        page.drawString(42, y, line[:160])
        y -= max(14, font_size * 1.5)
    page.save()
    return output.getvalue()


def _extract_text(data: bytes) -> bytes:
    _verify_pdf(data)
    document = fitz.open(stream=data, filetype="pdf")
    text = "\n\n".join(page.get_text("text") for page in document)
    document.close()
    return text.encode("utf-8")


async def _post_provider(url: str, path: str, filename: str, data: bytes,
                         fields: dict[str, str], api_key: str = "") -> bytes:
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


async def _run_remote(operation: str, filename: str, data: bytes) -> bytes:
    candidates: list[tuple[str, Callable[[], object]]] = []
    stirling_urls = _urls("STIRLING_URLS")
    gotenberg_urls = _urls("GOTENBERG_URLS")
    api_key = os.getenv("STIRLING_API_KEY", "")

    if operation == "word_to_pdf":
        for url in gotenberg_urls:
            candidates.append((f"gotenberg:{url}", lambda u=url: _gotenberg_convert(u, filename, data)))
        for url in stirling_urls:
            candidates.append((f"stirling:{url}", lambda u=url: _post_provider(
                u, "/api/v1/convert/file/pdf", filename, data, {}, api_key)))
    elif operation == "pdf_to_word":
        for url in stirling_urls:
            candidates.append((f"stirling:{url}", lambda u=url: _post_provider(
                u, "/api/v1/convert/pdf/word", filename, data, {"outputFormat": "docx"}, api_key)))
    elif operation == "ocr":
        languages = os.getenv("PDF_OCR_LANGUAGES", "ara,eng")
        for url in stirling_urls:
            candidates.append((f"stirling:{url}", lambda u=url: _post_provider(
                u, "/api/v1/misc/ocr-pdf", filename, data,
                {"languages": languages, "ocrType": "skip-text"}, api_key)))
    elif operation == "remote_compress":
        for url in stirling_urls:
            candidates.append((f"stirling:{url}", lambda u=url: _post_provider(
                u, "/api/v1/misc/compress-pdf", filename, data, {"optimizeLevel": "5"}, api_key)))

    if not candidates:
        raise HTTPException(503, "لا يوجد محرك خارجي مجاني مضبوط لهذه العملية.")

    candidates.sort(key=lambda item: provider_latency.get(item[0], 999999))
    errors = []
    for name, call in candidates:
        started = time.perf_counter()
        try:
            result = await call()
            elapsed = time.perf_counter() - started
            provider_latency[name] = elapsed if name not in provider_latency else (
                provider_latency[name] * 0.7 + elapsed * 0.3
            )
            provider_failures[name] = 0
            return result
        except Exception as exc:
            provider_failures[name] += 1
            errors.append(f"{name}: {type(exc).__name__}")
    raise HTTPException(502, "تعذرت المعالجة عبر المحركات المتاحة: " + "; ".join(errors))


@app.get("/")
async def root():
    return {"service": "Hard Study PDF Smart Router", "status": "online", "version": APP_VERSION}


@app.get("/health")
async def health():
    return {"status": "online", "version": APP_VERSION,
            "engines": {"local": "ready", "stirling_configured": bool(_urls("STIRLING_URLS")),
                        "gotenberg_configured": bool(_urls("GOTENBERG_URLS"))},
            "limits": {"max_upload_mb": MAX_UPLOAD_MB, "max_concurrent_jobs": MAX_CONCURRENT_JOBS}}


@app.get("/v1/capabilities")
async def capabilities():
    return {
        "local": ["merge", "split", "compress", "images_to_pdf", "text_to_pdf", "extract_text"],
        "remote": ["word_to_pdf", "pdf_to_word", "ocr", "remote_compress"],
        "configured": {"stirling": len(_urls("STIRLING_URLS")), "gotenberg": len(_urls("GOTENBERG_URLS"))},
        "note": "Remote operations are enabled only when a self-hosted provider URL is configured."
    }


@app.post("/v1/merge")
async def merge(files: list[UploadFile] = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    if len(files) < 2:
        raise HTTPException(400, "أرفق ملفي PDF على الأقل.")
    async with JOB_SEMAPHORE:
        payloads = [await _read_upload(file) for file in files]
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
    if len(result) >= len(data):
        result = await _run_remote("remote_compress", file.filename or "document.pdf", data)
    return _pdf_response(result, "compressed.pdf")


@app.post("/v1/images-to-pdf")
async def images_to_pdf(files: list[UploadFile] = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    async with JOB_SEMAPHORE:
        payloads = [(f.filename or "image", await _read_upload(f)) for f in files]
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


@app.post("/v1/extract-text")
async def extract_text(file: UploadFile = File(...), x_pdf_router_token: str | None = Header(default=None)):
    _auth(x_pdf_router_token)
    data = await _read_upload(file)
    result = _extract_text(data)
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
