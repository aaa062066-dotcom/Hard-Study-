"""PDF and Word utilities for the Hard Study Telegram assistant."""
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

BOT = STATES = SHOW = HOME = SETTING_GET = ERROR_LOG = None
MAX_INPUT = 19 * 1024 * 1024

def set_max_input_mb(value):
    global MAX_INPUT
    MAX_INPUT = max(1, min(19, int(value))) * 1024 * 1024


MAX_TEXT = 35000
UPLOADS = {}


def setup(bot, states, show, home_kb, setting_get=None, error_logger=None):
    global BOT, STATES, SHOW, HOME, SETTING_GET, ERROR_LOG
    BOT, STATES, SHOW, HOME, SETTING_GET, ERROR_LOG = bot, states, show, home_kb, setting_get, error_logger
    BOT.message_handler(content_types=["document", "photo"])(handle_upload)


def _rtl_label(label):
    """Keep Telegram button labels in a predictable reading direction."""
    return "\u2067" + str(label) + "\u2069"


def _kb(rows):
    k = InlineKeyboardMarkup(row_width=2)
    for row in rows:
        k.row(*[InlineKeyboardButton(_rtl_label(label), callback_data=data) for label, data in row])
    return k


def _menu(chat, uid):
    k = _kb([
        [("📕 تحويل ملف PDF إلى مستند وورد", "pdf:op:pdf_docx"), ("📘 تحويل مستند وورد إلى PDF", "pdf:op:docx_pdf")],
        [("📄 استخراج النص من PDF", "pdf:op:pdf_txt"), ("🧾 إنشاء PDF من نص", "pdf:op:text_pdf")],
        [("📝 إنشاء مستند وورد من نص", "pdf:word:start"), ("📃 استخراج النص من وورد", "pdf:op:docx_txt")],
        [("🖼️ إنشاء PDF من صور", "pdf:op:images_pdf"), ("📸 تحويل صفحات PDF إلى صور", "pdf:op:pdf_images")],
        [("🗜️ ضغط ملف PDF", "pdf:op:compress"), ("🔍 استخراج النص من PDF مصوّر (OCR)", "pdf:op:ocr")],
        [("📚 دمج PDF", "pdf:batch:merge"), ("✂️ تقسيم PDF", "pdf:op:split")],
        [("🧹 حذف صفحات", "pdf:op:delete"), ("🔄 تدوير صفحات", "pdf:op:rotate")],
        [("↕️ إعادة ترتيب الصفحات", "pdf:op:reorder"), ("🖋️ علامة مائية", "pdf:op:watermark")],
        [("🔢 أرقام الصفحات", "pdf:op:pagenum"), ("📑 رأس الصفحة", "pdf:op:header")],
        [("📌 تذييل الصفحة", "pdf:op:footer")],
        [("⬅️ الرئيسية", "pdf:home")],
    ])
    SHOW(chat, "📄 أدوات PDF\n\nاختر الأداة المطلوبة:", k, uid)


def _pdf_to_word_url():
    base = (SETTING_GET("ilovepdf_url", "https://www.ilovepdf.com/ar") if SETTING_GET else "https://www.ilovepdf.com/ar").rstrip("/")
    return base if base.endswith("/pdf_to_word") else base + "/pdf_to_word"


def _folder(uid):
    p = Path(tempfile.gettempdir()) / "hardstudy_pdf" / str(uid)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _clean(uid):
    shutil.rmtree(_folder(uid), ignore_errors=True)
    UPLOADS.pop(uid, None)
    STATES.pop(uid, None)


def _safe_name(name, fallback):
    name = Path(name or fallback).name
    name = re.sub(r"[^\w.\-\u0600-\u06ff ]+", "_", name).strip(" .")
    return (name or fallback)[:100]


def _download(message, file_id, filename):
    info = BOT.get_file(file_id)
    if getattr(info, "file_size", 0) and info.file_size > MAX_INPUT:
        raise ValueError("حجم الملف أكبر من 19 MB. أرسل نسخة أصغر.")
    data = BOT.download_file(info.file_path)
    if len(data) > MAX_INPUT:
        raise ValueError("حجم الملف أكبر من الحد المسموح به (19 MB).")
    folder = _folder(message.from_user.id)
    safe = _safe_name(filename, "input.bin")
    path = folder / safe
    stem, suffix = path.stem, path.suffix
    counter = 2
    while path.exists():
        path = folder / f"{stem}_{counter}{suffix}"
        counter += 1
    path.write_bytes(data)
    return path


def _send(uid, chat, path, caption):
    if path.stat().st_size > 45 * 1024 * 1024:
        raise ValueError("حجم الملف الناتج تجاوز 45 MB، لذلك لم أرسله. جرّب ملفاً أصغر أو صفحات أقل.")
    with open(path, "rb") as f:
        BOT.send_document(chat, f, caption=caption)
    SHOW(chat, "✅ اكتملت العملية بنجاح.\n\nيمكنك اختيار أداة أخرى:", _back_kb(), uid)


def _back_kb():
    return _kb([[("📄 أدوات PDF", "pdf:menu"), ("🏠 الرئيسية", "pdf:home")]])


def _extract_pdf(path):
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    pages = []
    for page in reader.pages:
        pages.append(page.extract_text() or "")
    text = "\n\n".join(pages).strip()
    if not text:
        raise ValueError("لم أجد نصاً قابلاً للاستخراج. قد يكون PDF ممسوحاً ضوئياً ويحتاج OCR.")
    return text


def _docx_text(path):
    from docx import Document
    doc = Document(str(path))
    return "\n".join(p.text for p in doc.paragraphs).strip()


def _arabic_line(text):
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        return get_display(arabic_reshaper.reshape(text))
    except Exception:
        return text


def _pdf_from_text(text, path, title=""):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    font_name = "Helvetica"
    for candidate in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    ):
        if os.path.exists(candidate):
            try:
                pdfmetrics.registerFont(TTFont("HSDejaVu", candidate))
                font_name = "HSDejaVu"
                break
            except Exception:
                pass
    doc = SimpleDocTemplate(str(path), pagesize=A4, rightMargin=20*mm,
                            leftMargin=20*mm, topMargin=18*mm, bottomMargin=18*mm)
    style = ParagraphStyle("HSBody", fontName=font_name, fontSize=11,
                           leading=17, alignment=TA_RIGHT, spaceAfter=7)
    story = []
    if title:
        story.append(Paragraph(_arabic_line(title), style))
        story.append(Spacer(1, 8))
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            story.append(Spacer(1, 5))
        else:
            safe = (line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
            story.append(Paragraph(_arabic_line(safe), style))
    doc.build(story)


def _make_docx(text, path, prefs=None):
    from docx import Document
    from docx.shared import Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    prefs = prefs or {}
    font = prefs.get("font", "Arial")
    size = int(prefs.get("size", 14))
    detect = prefs.get("headings", True)
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = font
    normal.font.size = Pt(size)
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            doc.add_paragraph("")
            continue
        if detect and (line.startswith("# ") or line.startswith("عنوان رئيسي:")):
            value = re.sub(r"^(# |عنوان رئيسي:)\s*", "", line)
            p = doc.add_heading(value, level=1)
        elif detect and (line.startswith("## ") or line.startswith("عنوان فرعي:")):
            value = re.sub(r"^(## |عنوان فرعي:)\s*", "", line)
            p = doc.add_heading(value, level=2)
        elif detect and len(line) <= 65 and not re.search(r"[.!؟،:]$", line) and (line.isupper() or re.match(r"^(الفصل|المبحث|المطلب|المقدمة|الخاتمة|Chapter|Section)\b", line, re.I)):
            p = doc.add_heading(line, level=1)
        else:
            p = doc.add_paragraph(line)
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        for run in p.runs:
            run.font.name = font
            if p.style.name == "Normal":
                run.font.size = Pt(size)
    doc.save(str(path))


def _iloveapi_office_to_pdf(path, out):
    """Convert Office documents with iLoveAPI, preserving the source layout."""
    import requests

    secret = os.getenv("ILOVEAPI_SECRET_KEY", "").strip()
    if not secret:
        raise ValueError("مفاتيح iLoveAPI غير مضبوطة في إعدادات الاستضافة (ILOVEAPI_SECRET_KEY).")

    headers = {"X-Api-Key": secret}
    timeout = (20, 180)

    try:
        start = requests.get(
            "https://api.ilovepdf.com/v1/start/officepdf",
            headers=headers,
            timeout=timeout,
        )
        start.raise_for_status()
        task_info = start.json()
        server = task_info.get("server")
        task_id = task_info.get("task")
        if not server or not task_id:
            raise ValueError("لم تُرجع iLoveAPI بيانات المهمة المطلوبة.")

        with open(path, "rb") as source:
            upload = requests.post(
                f"https://{server}/v1/upload",
                headers=headers,
                data={"task": task_id},
                files={"file": (Path(path).name, source, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
                timeout=timeout,
            )
        upload.raise_for_status()
        uploaded = upload.json()
        server_filename = uploaded.get("server_filename")
        if not server_filename:
            raise ValueError("لم يؤكد iLoveAPI استلام ملف Word.")

        process = requests.post(
            f"https://{server}/v1/process",
            headers={**headers, "Content-Type": "application/json"},
            json={
                "task": task_id,
                "tool": "officepdf",
                "files": [{
                    "server_filename": server_filename,
                    "filename": Path(path).name,
                }],
            },
            timeout=timeout,
        )
        process.raise_for_status()
        result = process.json()
        if result.get("status") not in {"TaskSuccess", "TaskSuccessWithWarnings"}:
            raise ValueError(result.get("status_message") or "فشلت عملية التحويل لدى iLoveAPI.")

        download = requests.get(
            f"https://{server}/v1/download/{task_id}",
            headers=headers,
            timeout=timeout,
        )
        download.raise_for_status()
        payload = download.content
        if not payload:
            raise ValueError("أعاد iLoveAPI ملفاً فارغاً.")

        if payload.startswith(b"%PDF-"):
            Path(out).write_bytes(payload)
        elif payload.startswith(b"PK\x03\x04"):
            import io
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                pdfs = [name for name in archive.namelist() if name.lower().endswith(".pdf")]
                if not pdfs:
                    raise ValueError("لم يتضمن الملف الناتج من iLoveAPI أي ملف PDF.")
                Path(out).write_bytes(archive.read(pdfs[0]))
        else:
            raise ValueError("صيغة الملف الناتج من iLoveAPI غير متوقعة.")
    except requests.RequestException as exc:
        detail = ""
        response = getattr(exc, "response", None)
        if response is not None:
            try:
                body = response.json()
                detail = body.get("message") or body.get("error") or ""
            except Exception:
                detail = ""
        raise ValueError("تعذر الاتصال بخدمة iLoveAPI" + (f": {detail}" if detail else ". حاول لاحقاً.")) from exc




def _pdf_to_editable_docx(source, output):
    """Convert PDF directly to editable DOCX through the free self-hosted router."""
    import requests

    source = Path(source)
    output = Path(output)
    if source.stat().st_size > MAX_INPUT:
        raise ValueError("حجم ملف PDF يتجاوز الحد المسموح.")

    router_url = os.getenv("PDF_ROUTER_URL", "").strip().rstrip("/")
    router_token = os.getenv("PDF_ROUTER_TOKEN", "").strip()
    if router_url:
        if not router_token:
            raise ValueError("خدمة التحويل المجانية مفعّلة لكن مفتاح PDF_ROUTER_TOKEN غير مضبوط.")
        try:
            with source.open("rb") as stream:
                response = requests.post(
                    router_url + "/v1/pdf-to-word",
                    headers={"X-PDF-Router-Token": router_token},
                    files={"file": (source.name, stream, "application/pdf")},
                    timeout=(20, 300),
                )
            response.raise_for_status()
            payload = response.content
            if not payload.startswith(b"PK"):
                raise ValueError("خدمة التحويل أعادت ملفاً ليس بصيغة Word.")
            output.write_bytes(payload)
        except requests.HTTPError as exc:
            status = getattr(exc.response, "status_code", None)
            detail = ""
            try:
                detail = exc.response.json().get("detail", "")
            except Exception:
                pass
            raise ValueError(f"تعذر التحويل عبر الخدمة المجانية (HTTP {status})" + (f": {detail}" if detail else ".")) from exc
        except requests.RequestException as exc:
            raise ValueError("تعذر الاتصال بخدمة التحويل المجانية. تحقق من إعداد PDF_ROUTER_URL.") from exc
    else:
        try:
            from pdf2docx import Converter
        except ImportError as exc:
            raise ValueError("محرك التحويل المجاني غير مثبت، ولم يتم ضبط PDF_ROUTER_URL.") from exc
        try:
            import fitz
            with fitz.open(str(source)) as pdf:
                if pdf.is_encrypted:
                    raise ValueError("ملف PDF محمي بكلمة مرور. أزل الحماية ثم أعد المحاولة.")
                page_count = len(pdf)
                if page_count < 1:
                    raise ValueError("ملف PDF لا يحتوي على صفحات.")
                if page_count > 100:
                    raise ValueError("الحد الأقصى للتحويل المجاني المحلي 100 صفحة.")
            converter = Converter(str(source))
            try:
                converter.convert(str(output), start=0, end=None, multi_processing=False)
            finally:
                converter.close()
        except ValueError:
            output.unlink(missing_ok=True)
            raise
        except Exception as exc:
            output.unlink(missing_ok=True)
            raise ValueError("تعذر تحويل هذا PDF بالمحرك المحلي المجاني: " + str(exc)[:220]) from exc

    try:
        if not output.exists() or output.stat().st_size < 500:
            raise ValueError("لم ينتج محرك التحويل ملف Word صالحاً.")
        with zipfile.ZipFile(output) as archive:
            if "word/document.xml" not in archive.namelist():
                raise ValueError("ملف Word الناتج غير مكتمل.")
            bad = archive.testzip()
            if bad:
                raise ValueError("ملف Word الناتج تالف.")
    except Exception:
        output.unlink(missing_ok=True)
        raise


def _word_to_pdf(path, out):
    if Path(path).suffix.lower() != ".docx":
        raise ValueError("أرسل مستند وورد بصيغة DOCX.")
    _iloveapi_office_to_pdf(path, out)


def _compress_pdf(path, out):
    try:
        import fitz
        doc = fitz.open(str(path))
        try:
            doc.save(str(out), garbage=4, deflate=True, deflate_images=True,
                     deflate_fonts=True, use_objstms=1)
        finally:
            doc.close()
    except Exception:
        from pypdf import PdfReader, PdfWriter
        reader = PdfReader(str(path))
        writer = PdfWriter()
        for page in reader.pages:
            try:
                page.compress_content_streams()
            except Exception:
                pass
            writer.add_page(page)
        try:
            writer.add_metadata(reader.metadata or {})
        except Exception:
            pass
        with open(out, "wb") as f:
            writer.write(f)


def _images_to_pdf(paths, out):
    from PIL import Image, ImageOps
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    from io import BytesIO
    if not paths:
        raise ValueError("لم تستلم أي صورة.")
    if len(paths) > 30:
        raise ValueError("الحد الأقصى 30 صورة في الملف الواحد.")
    total = sum(Path(p).stat().st_size for p in paths)
    if total > 45 * 1024 * 1024:
        raise ValueError("الحجم الإجمالي للصور تجاوز 45 MB.")
    page_w, page_h = A4
    pdf = canvas.Canvas(str(out), pagesize=A4, pageCompression=1)
    for p in paths:
        with Image.open(p) as source:
            im = ImageOps.exif_transpose(source)
            im.thumbnail((2400, 2400))
            im = im.convert("RGB")
            stream = BytesIO()
            im.save(stream, format="JPEG", quality=88, optimize=True)
            stream.seek(0)
            image = ImageReader(stream)
            iw, ih = im.size
            scale = min((page_w - 36) / iw, (page_h - 36) / ih)
            width, height = iw * scale, ih * scale
            pdf.drawImage(image, (page_w - width) / 2, (page_h - height) / 2,
                          width=width, height=height, preserveAspectRatio=True)
            pdf.showPage()
            im.close()
            stream.close()
    pdf.save()


def _pdf_to_images(path, outzip):
    import fitz
    zpath = _folder(path.parent.name) / outzip.name
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        doc = fitz.open(str(path))
        try:
            if len(doc) > 80:
                raise ValueError("الملف يحتوي على أكثر من 80 صفحة. قسّمه أولاً.")
            for i, page in enumerate(doc):
                pix = page.get_pixmap(matrix=fitz.Matrix(1.4, 1.4), alpha=False)
                z.writestr(f"page_{i+1:03d}.png", pix.tobytes("png"))
        finally:
            doc.close()
    return zpath


def _page_numbers(raw, total):
    pages = []
    for part in re.split(r"[,،\s]+", raw.strip()):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            start, end = int(a), int(b)
            if start > end:
                start, end = end, start
            pages.extend(range(start, end + 1))
        else:
            pages.append(int(part))
    pages = list(dict.fromkeys(pages))
    if not pages or any(n < 1 or n > total for n in pages):
        raise ValueError(f"أرقام الصفحات غير صحيحة. عدد صفحات الملف: {total}. مثال: 1,3-5")
    return pages


def _merge_pdfs(paths, out):
    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter()
    for path in paths:
        if Path(path).suffix.lower() != ".pdf":
            raise ValueError("دمج الملفات يقبل ملفات PDF فقط.")
        reader = PdfReader(str(path))
        for page in reader.pages:
            writer.add_page(page)
    with open(out, "wb") as f:
        writer.write(f)


def _edit_pages(path, out, op, raw=""):
    from pypdf import PdfReader, PdfWriter
    reader = PdfReader(str(path))
    total = len(reader.pages)
    if total > 500:
        raise ValueError("الملف كبير جداً لهذه العملية (الحد 500 صفحة).")
    writer = PdfWriter()
    if op == "split":
        selected = _page_numbers(raw, total)
        for n in selected:
            writer.add_page(reader.pages[n-1])
    elif op == "delete":
        removed = set(_page_numbers(raw, total))
        for i, page in enumerate(reader.pages, 1):
            if i not in removed:
                writer.add_page(page)
        if len(writer.pages) == 0:
            raise ValueError("لا يمكن حذف جميع صفحات الملف.")
    elif op == "rotate":
        match = re.search(r"(?:زاوية|angle)\s*[:=]?\s*(90|180|270)", raw, re.I)
        angle = int(match.group(1)) if match else 90
        raw = re.sub(r"(?:زاوية|angle)\s*[:=]?\s*(90|180|270)", "", raw, flags=re.I).strip()
        selected = set(_page_numbers(raw, total))
        for i, page in enumerate(reader.pages, 1):
            if i in selected:
                page.rotate(angle)
            writer.add_page(page)
    elif op == "reorder":
        order = _page_numbers(raw, total)
        if len(order) != total or set(order) != set(range(1, total+1)):
            raise ValueError(f"أدخل جميع الصفحات مرة واحدة وبالترتيب الجديد. عدد الصفحات: {total}.")
        for n in order:
            writer.add_page(reader.pages[n-1])
    else:
        raise ValueError("عملية صفحات غير معروفة.")
    with open(out, "wb") as f:
        writer.write(f)


def _ocr_image(path, out):
    try:
        import pytesseract
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise ValueError("ميزة OCR تحتاج تثبيت pytesseract وPillow.") from exc
    try:
        langs = set(pytesseract.get_languages(config=""))
    except Exception as exc:
        raise ValueError("محرك Tesseract OCR غير مثبت على الخادم. يلزم تثبيت Tesseract مع حزم ara وeng.") from exc
    if not {"ara", "eng"}.issubset(langs):
        raise ValueError("حزم اللغتين العربية والإنجليزية ara وeng غير مثبتة في محرك OCR.")
    with Image.open(path) as image:
        text = pytesseract.image_to_string(ImageOps.exif_transpose(image), lang="ara+eng")
    if not text.strip():
        raise ValueError("لم يتمكن OCR من التعرف على نص في الصورة.")
    Path(out).write_text(text, encoding="utf-8")


def _ocr_pdf(path, out):
    try:
        import fitz
        import pytesseract
        from PIL import Image
        from io import BytesIO
    except ImportError as exc:
        raise ValueError("ميزة OCR تحتاج تثبيت pytesseract وPyMuPDF وPillow.") from exc
    doc = fitz.open(str(path))
    try:
        if len(doc) > 35:
            raise ValueError("OCR يسمح بحد أقصى 35 صفحة في العملية الواحدة.")
        chunks = []
        needs_ocr = any(not page.get_text().strip() for page in doc)
        if needs_ocr:
            try:
                langs = set(pytesseract.get_languages(config=""))
            except Exception as exc:
                raise ValueError("الملف يحتوي صفحات مصورة. يلزم تثبيت Tesseract وحزم ara وeng على الاستضافة.") from exc
            if not {"ara", "eng"}.issubset(langs):
                raise ValueError("حزم اللغتين ara وeng غير مثبتة في محرك OCR.")
        for i, page in enumerate(doc):
            page_text = page.get_text().strip()
            if not page_text:
                pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                image = Image.open(BytesIO(pix.tobytes("png")))
                page_text = pytesseract.image_to_string(image, lang="ara+eng")
                image.close()
            chunks.append(f"--- الصفحة {i+1} ---\n" + page_text)
        text = "\n\n".join(chunks).strip()
        if not text:
            raise ValueError("لم يتمكن OCR من التعرف على نص في الملف.")
        Path(out).write_text(text, encoding="utf-8")
    finally:
        doc.close()


def _shape_decoration_text(value):
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        return get_display(arabic_reshaper.reshape(value))
    except Exception:
        return value


def _arabic_font_path():
    for candidate in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    ):
        if os.path.exists(candidate):
            return candidate
    return None


def _decorate_pdf(path, out, op, value):
    import fitz
    doc = fitz.open(str(path))
    font_path = _arabic_font_path()
    shaped_value = _shape_decoration_text(value) if value else value
    try:
        if len(doc) > 300:
            raise ValueError("الحد الأقصى 300 صفحة لهذه العملية.")
        for i, page in enumerate(doc):
            rect = page.rect
            if op == "watermark":
                page.insert_textbox(fitz.Rect(30, rect.height/2-35, rect.width-30, rect.height/2+35),
                                    shaped_value, fontsize=28, fontname="HSArabic" if font_path else "helv",
                                    fontfile=font_path, color=(0.55,0.55,0.55),
                                    align=1, rotate=0, overlay=True)
            elif op == "pagenum":
                page.insert_text((rect.width/2-12, rect.height-22), f"{i+1} / {len(doc)}",
                                 fontsize=10, fontname="helv", color=(0.25,0.25,0.25), overlay=True)
            elif op == "header":
                page.insert_text((30, 22), shaped_value, fontsize=9,
                                 fontname="HSArabic" if font_path else "helv", fontfile=font_path,
                                 color=(0.2,0.2,0.2), overlay=True)
                page.draw_line((30, 28), (rect.width-30, 28), color=(0.7,0.7,0.7), width=0.5)
            elif op == "footer":
                page.insert_text((30, rect.height-18), shaped_value, fontsize=9,
                                 fontname="HSArabic" if font_path else "helv", fontfile=font_path,
                                 color=(0.2,0.2,0.2), overlay=True)
                page.draw_line((30, rect.height-26), (rect.width-30, rect.height-26),
                               color=(0.7,0.7,0.7), width=0.5)
        doc.save(str(out), garbage=4, deflate=True)
    finally:
        doc.close()


def _process_file(uid, chat, op, path):
    ext = path.suffix.lower()
    folder = _folder(uid)
    stem = path.stem[:70]
    if op == "pdf_docx":
        if ext != ".pdf":
            raise ValueError("أرسل ملف PDF.")
        out = folder / (stem + ".docx")
        _pdf_to_editable_docx(path, out)
        _send(uid, chat, out, "📝 اكتمل تحويل ملف PDF إلى مستند وورد.")
    elif op == "docx_pdf":
        if ext != ".docx": raise ValueError("أرسل ملف Word بصيغة DOCX.")
        out = folder / (stem + ".pdf")
        _word_to_pdf(path, out)
        _send(uid, chat, out, "📕 اكتمل تحويل مستند وورد إلى PDF.")
    elif op == "pdf_txt":
        if ext != ".pdf": raise ValueError("أرسل ملف PDF.")
        out = folder / (stem + ".txt")
        out.write_text(_extract_pdf(path), encoding="utf-8")
        _send(uid, chat, out, "📄 تم استخراج النص من PDF.")
    elif op == "docx_txt":
        if ext != ".docx": raise ValueError("أرسل ملف Word بصيغة DOCX.")
        out = folder / (stem + ".txt")
        out.write_text(_docx_text(path), encoding="utf-8")
        _send(uid, chat, out, "📝 تم استخراج النص من Word.")
    elif op == "compress":
        if ext != ".pdf": raise ValueError("أرسل ملف PDF.")
        out = folder / (stem + "_compressed.pdf")
        _compress_pdf(path, out)
        before, after = path.stat().st_size, out.stat().st_size
        change = (1 - after / before) * 100 if before else 0
        _send(uid, chat, out, f"🗜️ اكتمل تحسين PDF.\nالحجم قبل: {before/1024:.1f} KB\nبعد: {after/1024:.1f} KB\nالتغيير: {change:.1f}%")
    elif op == "pdf_images":
        if ext != ".pdf": raise ValueError("أرسل ملف PDF.")
        out = _pdf_to_images(path, folder / (stem + "_pages.zip"))
        _send(uid, chat, out, "📸 صفحات PDF كصور PNG داخل ملف ZIP واحد.")
    elif op == "ocr":
        if ext != ".pdf": raise ValueError("أرسل ملف PDF.")
        out = folder / (stem + "_OCR.txt")
        _ocr_pdf(path, out)
        _send(uid, chat, out, "🔍 تم استخراج النص عبر OCR باللغتين العربية والإنجليزية.")
    elif op in {"split", "delete", "rotate", "reorder"}:
        if ext != ".pdf": raise ValueError("أرسل ملف PDF.")
        STATES[uid] = "pdf:pages:" + op
        UPLOADS[uid] = {"source": path}
        prompts = {
            "split": "أدخل مجموعات الصفحات التي تريد فصلها، وافصل بين كل مجموعة بعلامة ؛ مثال: 1-3 ؛ 4-6",
            "delete": "أدخل أرقام الصفحات التي تريد حذفها، مثال: 2,4-6",
            "rotate": "أدخل الصفحات ثم الزاوية، مثال: 1,3,5 زاوية 90. الزوايا: 90 أو 180 أو 270.",
            "reorder": "أدخل جميع أرقام الصفحات بالترتيب الجديد، مثال: 3,1,2. يجب ذكر كل صفحة مرة واحدة.",
        }
        SHOW(chat, prompts[op], _back_kb(), uid)
        return
    elif op in {"watermark", "pagenum", "header", "footer"}:
        if ext != ".pdf": raise ValueError("أرسل ملف PDF.")
        if op == "pagenum":
            out = folder / (stem + "_numbered.pdf")
            _decorate_pdf(path, out, op, "")
            _send(uid, chat, out, "🔢 تمت إضافة أرقام الصفحات.")
        else:
            STATES[uid] = "pdf:decorate:" + op
            UPLOADS[uid] = {"source": path}
            labels = {"watermark":"أرسل نص العلامة المائية (يفضل الإنجليزية حالياً).",
                      "header":"أرسل نص رأس الصفحة (يفضل الإنجليزية حالياً).",
                      "footer":"أرسل نص تذييل الصفحة (يفضل الإنجليزية حالياً)."}
            SHOW(chat, labels[op], _back_kb(), uid)
            return
    else:
        raise ValueError("عملية غير معروفة.")
    _clean(uid)


def _begin_upload(chat, uid, op):
    STATES[uid] = "pdf:upload:" + op
    UPLOADS.pop(uid, None)
    prompts = {
        "pdf_docx": "📎 أرسل ملف PDF لتحويله إلى مستند وورد.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "docx_pdf": "📎 أرسل مستند وورد بصيغة DOCX لتحويله إلى PDF.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "pdf_txt": "📎 أرسل ملف PDF لاستخراج النص منه.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "docx_txt": "📎 أرسل مستند وورد بصيغة DOCX لاستخراج النص منه.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "compress": "📎 أرسل ملف PDF لضغطه.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "pdf_images": "📎 أرسل ملف PDF لتحويل صفحاته إلى صور.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "ocr": "📎 أرسل ملف PDF أو صورة لاستخراج النص منها باستخدام OCR.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "split": "📎 أرسل ملف PDF الذي تريد تقسيمه.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "delete": "📎 أرسل ملف PDF الذي تريد حذف صفحات منه.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "rotate": "📎 أرسل ملف PDF الذي تريد تدوير صفحاته.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "reorder": "📎 أرسل ملف PDF الذي تريد إعادة ترتيب صفحاته.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "watermark": "📎 أرسل ملف PDF لإضافة علامة مائية إليه.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "pagenum": "📎 أرسل ملف PDF لإضافة أرقام الصفحات إليه.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "header": "📎 أرسل ملف PDF لإضافة رأس صفحة إليه.\n\nالحد الأقصى للملف الواحد 19 MB.",
        "footer": "📎 أرسل ملف PDF لإضافة تذييل صفحة إليه.\n\nالحد الأقصى للملف الواحد 19 MB.",
    }
    SHOW(chat, prompts.get(op, "📎 أرسل الملف المطلوب الآن.\n\nالحد الأقصى للملف الواحد 19 MB."), _back_kb(), uid)


def _begin_text(chat, uid, fmt):
    STATES[uid] = "pdf:text:" + fmt
    UPLOADS[uid] = {"text_parts": []}
    SHOW(chat, "✍️ أرسل النص على رسالة واحدة أو عدة رسائل.\n\nبعد الانتهاء اضغط «إنشاء الملف». الحد الإجمالي 35,000 حرف.", _kb([
        [("✅ إنشاء الملف", "pdf:text:finish")],
        [("⬅️ رجوع", "pdf:menu")],
    ]), uid)

def handle_callback(q):
    data = q.data or ""
    if not data.startswith("pdf:"):
        return False
    uid, chat = q.from_user.id, q.message.chat.id
    try:
        if data == "pdf:menu":
            _clean(uid)
            _menu(chat, uid)
        elif data == "pdf:home":
            _clean(uid)
            SHOW(chat, "هلا بيك في بوت مُساعد المهندس", HOME(), uid)
        elif data == "pdf:batch:merge":
            STATES[uid] = "pdf:upload:merge"
            UPLOADS[uid] = []
            SHOW(chat, "📚 أرسل ملفات PDF واحداً تلو الآخر. بعد إرسالها اضغط إنهاء الدمج. الحد الأقصى 10 ملفات.", _kb([
                [("✅ إنهاء الدمج", "pdf:merge:finish")],
                [("⬅️ رجوع", "pdf:menu")],
            ]), uid)
        elif data == "pdf:merge:finish":
            paths = UPLOADS.get(uid, [])
            if len(paths) < 2:
                SHOW(chat, "أرسل ملفي PDF على الأقل قبل الدمج.", _back_kb(), uid)
                return True
            out = _folder(uid) / "merged_documents.pdf"
            _merge_pdfs(paths, out)
            _send(uid, chat, out, f"📚 تم دمج {len(paths)} ملفات PDF في ملف واحد.")
            _clean(uid)
        elif data.startswith("pdf:op:"):
            op = data.split(":")[-1]
            if op == "text_pdf":
                _begin_text(chat, uid, "pdf")
            elif op == "images_pdf":
                STATES[uid] = "pdf:upload:images_pdf"
                UPLOADS[uid] = []
                SHOW(chat, "🖼️ أرسل الصور واحدة تلو الأخرى.\n\nسأجمعها كلها في ملف PDF واحد وبالترتيب الذي ترسلها به.", _kb([[("✅ إنهاء الصور وإنشاء PDF", "pdf:images:finish")],[("⬅️ رجوع", "pdf:menu")]]), uid)
            else:
                _begin_upload(chat, uid, op)
        elif data == "pdf:word:start":
            prefs = {"font": "Arial", "size": 14, "headings": True}
            UPLOADS[uid] = {"prefs": prefs}
            SHOW(chat, "🔤 اختر نوع الخط لمستند وورد:", _kb([
                [("Arial", "pdf:font:Arial"), ("Times New Roman", "pdf:font:Times New Roman")],
                [("Calibri", "pdf:font:Calibri"), ("Traditional Arabic", "pdf:font:Traditional Arabic")],
            ]), uid)
        elif data.startswith("pdf:font:"):
            UPLOADS.setdefault(uid, {"prefs": {}})["prefs"]["font"] = data.split(":", 2)[2]
            SHOW(chat, "📏 اختر حجم الخط:", _kb([
                [("12", "pdf:size:12"), ("14", "pdf:size:14"), ("16", "pdf:size:16")],
                [("18", "pdf:size:18"), ("20", "pdf:size:20")],
            ]), uid)
        elif data.startswith("pdf:size:"):
            UPLOADS.setdefault(uid, {"prefs": {}})["prefs"]["size"] = int(data.split(":")[-1])
            SHOW(chat, "هل يحتوي النص على عناوين رئيسية أو فرعية؟\n\nإذا اخترت نعم، سأحاول تمييز العناوين تلقائياً. ويمكنك أيضاً وضع # قبل العنوان الرئيسي و## قبل العنوان الفرعي.", _kb([
                [("نعم، تعرّف عليها", "pdf:headings:yes"), ("لا، نص عادي", "pdf:headings:no")],
            ]), uid)
        elif data.startswith("pdf:headings:"):
            prefs = UPLOADS.setdefault(uid, {"prefs": {}})["prefs"]
            prefs["headings"] = data.endswith("yes")
            STATES[uid] = "pdf:text:docx"
            UPLOADS.setdefault(uid, {"prefs": prefs})["text_parts"] = []
            SHOW(chat, "✍️ أرسل النص على رسالة واحدة أو عدة رسائل.\n\nبعد الانتهاء اضغط «إنشاء مستند وورد».", _kb([
                [("✅ إنشاء ملف Word", "pdf:text:finish")],
                [("⬅️ رجوع", "pdf:menu")],
            ]), uid)
        elif data == "pdf:text:finish":
            _finish_text(uid, chat)
        elif data == "pdf:images:finish":
            paths = UPLOADS.get(uid, [])
            if not paths:
                SHOW(chat, "لم تستلم أي صور بعد. أرسل صورة واحدة على الأقل.", _back_kb(), uid)
                return True
            out = _folder(uid) / "merged_images.pdf"
            _images_to_pdf(paths, out)
            _send(uid, chat, out, f"📚 تم دمج {len(paths)} صورة في ملف PDF واحد.")
            _clean(uid)
        return True
    except Exception as exc:
        if ERROR_LOG:
            ERROR_LOG("pdf_operation", exc)
        SHOW(chat, "تعذر تنفيذ العملية: " + str(exc)[:350], _back_kb(), uid)
        return True


def _finish_text(uid, chat):
    state = STATES.get(uid, "")
    if not state.startswith("pdf:text:"):
        return
    fmt = state.split(":")[-1]
    parts = UPLOADS.get(uid, {}).get("text_parts", [])
    txt = "\n".join(parts).strip()
    if not txt:
        SHOW(chat, "لم يصلني أي نص بعد. أرسل النص أولاً ثم اضغط إنشاء الملف.", _back_kb(), uid)
        return
    try:
        folder = _folder(uid)
        if fmt == "pdf":
            out = folder / "text_document.pdf"
            _pdf_from_text(txt, out, "مستند نصي")
            _send(uid, chat, out, "🧾 تم إنشاء PDF من النص.")
        else:
            prefs = UPLOADS.get(uid, {}).get("prefs", {})
            out = folder / "text_document.docx"
            _make_docx(txt, out, prefs)
            _send(uid, chat, out, "📝 تم إنشاء Word مع تطبيق إعدادات الخط والعناوين.")
        _clean(uid)
    except Exception as exc:
        if ERROR_LOG:
            ERROR_LOG("pdf_create", exc)
        SHOW(chat, "تعذر إنشاء الملف: " + str(exc)[:300], _back_kb(), uid)


def _finish_page_edit(uid, chat, raw):
    state = STATES.get(uid, "")
    op = state.split(":")[-1]
    path = UPLOADS.get(uid, {}).get("source")
    if not path or not Path(path).exists():
        raise ValueError("انتهت جلسة الملف. أعد إرسال PDF.")
    if op == "split":
        from pypdf import PdfReader, PdfWriter
        source = PdfReader(str(path))
        if len(source.pages) > 500:
            raise ValueError("الحد الأقصى 500 صفحة للتقسيم.")
        groups = [part.strip() for part in re.split(r"[;؛]", raw) if part.strip()]
        if len(groups) < 2:
            raise ValueError("أدخل مجموعتين على الأقل وافصل بينهما بعلامة ؛ مثال: 1-3 ؛ 4-6")
        out = _folder(uid) / (Path(path).stem + "_split.zip")
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            for index, group in enumerate(groups, 1):
                writer = PdfWriter()
                for number in _page_numbers(group, len(source.pages)):
                    writer.add_page(source.pages[number-1])
                buffer = tempfile.SpooledTemporaryFile()
                writer.write(buffer)
                buffer.seek(0)
                archive.writestr(f"part_{index}.pdf", buffer.read())
                buffer.close()
        _send(uid, chat, out, f"✂️ تم تقسيم الملف إلى {len(groups)} ملفات PDF داخل ZIP.")
    else:
        out = _folder(uid) / (Path(path).stem + "_" + op + ".pdf")
        _edit_pages(path, out, op, raw)
        _send(uid, chat, out, "✅ تمت معالجة الصفحات بنجاح.")
    _clean(uid)


def _finish_decoration(uid, chat, value):
    state = STATES.get(uid, "")
    op = state.split(":")[-1]
    path = UPLOADS.get(uid, {}).get("source")
    if not path or not Path(path).exists():
        raise ValueError("انتهت جلسة الملف. أعد إرسال PDF.")
    if not value or len(value) > 100:
        raise ValueError("النص مطلوب وبحد أقصى 100 حرف.")
    out = _folder(uid) / (Path(path).stem + "_" + op + ".pdf")
    _decorate_pdf(path, out, op, value)
    labels = {"watermark":"العلامة المائية","header":"رأس الصفحة","footer":"تذييل الصفحة"}
    _send(uid, chat, out, "✅ تمت إضافة " + labels[op] + ".")
    _clean(uid)


def handle_text(m):
    uid, chat, txt = m.from_user.id, m.chat.id, (m.text or "").strip()
    state = STATES.get(uid, "")
    if state.startswith("pdf:pages:"):
        try:
            _finish_page_edit(uid, chat, txt)
        except Exception as exc:
            if ERROR_LOG:
                ERROR_LOG("pdf_page_edit", exc)
            SHOW(chat, "تعذر تعديل الصفحات: " + str(exc)[:300], _back_kb(), uid)
        return True
    if state.startswith("pdf:decorate:"):
        try:
            _finish_decoration(uid, chat, txt)
        except Exception as exc:
            if ERROR_LOG:
                ERROR_LOG("pdf_decoration", exc)
            SHOW(chat, "تعذر إضافة التنسيق: " + str(exc)[:300], _back_kb(), uid)
        return True
    if not state.startswith("pdf:text:"):
        return False
    if not txt:
        SHOW(chat, "أرسل نصاً غير فارغ.", _back_kb(), uid)
        return True
    record = UPLOADS.setdefault(uid, {"text_parts": []})
    parts = record.setdefault("text_parts", [])
    if sum(len(x) for x in parts) + len(txt) > MAX_TEXT:
        SHOW(chat, "تجاوز النص الحد الإجمالي (35,000 حرف). أنشئ الملف أو ابدأ عملية جديدة.", _back_kb(), uid)
        return True
    parts.append(txt)
    fmt = state.split(":")[-1]
    label = "مستند وورد" if fmt == "docx" else "PDF"
    SHOW(chat, f"✅ استلمت الجزء رقم {len(parts)} ({sum(len(x) for x in parts)} حرفاً).\nأرسل جزءاً آخر أو اضغط إنشاء {label}.", _kb([
        [(f"✅ إنشاء {label}", "pdf:text:finish")],
        [("⬅️ رجوع", "pdf:menu")],
    ]), uid)
    return True


def handle_upload(m):
    uid, chat = m.from_user.id, m.chat.id
    state = STATES.get(uid, "")
    if not state.startswith("pdf:upload:"):
        return False
    op = state.split(":")[-1]
    try:
        if m.content_type == "photo":
            file_obj = m.photo[-1]
            name = "image_" + str(len(UPLOADS.get(uid, [])) + 1) + ".jpg"
            path = _download(m, file_obj.file_id, name)
            if op == "ocr":
                out = _folder(uid) / "image_OCR.txt"
                _ocr_image(path, out)
                _send(uid, chat, out, "🔍 تم استخراج النص من الصورة بالعربية والإنجليزية.")
                _clean(uid)
                return True
            if op != "images_pdf":
                raise ValueError("هذه الأداة تتطلب ملف PDF أو صورة بحسب العملية المختارة.")
            images = UPLOADS.setdefault(uid, [])
            if len(images) >= 30 or sum(Path(x).stat().st_size for x in images) + path.stat().st_size > 45 * 1024 * 1024:
                path.unlink(missing_ok=True)
                raise ValueError("الحد الأقصى 30 صورة أو 45 MB إجمالاً.")
            images.append(path)
            SHOW(chat, f"✅ تم استلام الصورة رقم {len(UPLOADS[uid])}. أرسل صورة أخرى أو اضغط إنهاء الصور.", _kb([
                [("✅ إنهاء الصور وإنشاء PDF", "pdf:images:finish")],
                [("⬅️ رجوع", "pdf:menu")],
            ]), uid)
            return True
        doc = m.document
        filename = doc.file_name or "document"
        ext = Path(filename).suffix.lower()
        path = _download(m, doc.file_id, filename)
        if op == "ocr" and ext in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
            out = _folder(uid) / (Path(filename).stem + "_OCR.txt")
            _ocr_image(path, out)
            _send(uid, chat, out, "🔍 تم استخراج النص من الصورة بالعربية والإنجليزية.")
            _clean(uid)
            return True
        if op == "merge":
            if ext != ".pdf":
                path.unlink(missing_ok=True)
                raise ValueError("أرسل ملفات PDF فقط لعملية الدمج.")
            files = UPLOADS.setdefault(uid, [])
            if len(files) >= 10 or sum(Path(x).stat().st_size for x in files) + path.stat().st_size > 45 * 1024 * 1024:
                path.unlink(missing_ok=True)
                raise ValueError("الحد الأقصى 10 ملفات PDF أو 45 MB إجمالاً.")
            files.append(path)
            SHOW(chat, f"✅ استلمت الملف رقم {len(files)}. أرسل ملفاً آخر أو اضغط إنهاء الدمج.", _kb([
                [("✅ إنهاء الدمج", "pdf:merge:finish")],
                [("⬅️ رجوع", "pdf:menu")],
            ]), uid)
            return True
        if op == "images_pdf":
            if ext not in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
                raise ValueError("أرسل صورة بصيغة JPG أو PNG أو WEBP أو BMP.")
            images = UPLOADS.setdefault(uid, [])
            if len(images) >= 30 or sum(Path(x).stat().st_size for x in images) + path.stat().st_size > 45 * 1024 * 1024:
                path.unlink(missing_ok=True)
                raise ValueError("الحد الأقصى 30 صورة أو 45 MB إجمالاً.")
            images.append(path)
            SHOW(chat, f"✅ تم استلام الصورة رقم {len(UPLOADS[uid])}. أرسل صوراً أخرى أو اضغط إنهاء الصور.", _kb([
                [("✅ إنهاء الصور وإنشاء PDF", "pdf:images:finish")],
                [("⬅️ رجوع", "pdf:menu")],
            ]), uid)
            return True
        _process_file(uid, chat, op, path)
        return True
    except Exception as exc:
        if ERROR_LOG:
            ERROR_LOG("pdf_file_processing", exc)
        SHOW(chat, "تعذر معالجة الملف: " + str(exc)[:350], _back_kb(), uid)
        return True
