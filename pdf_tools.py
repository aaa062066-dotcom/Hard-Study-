"""PDF and Word utilities for the Hard Study Telegram assistant."""
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

BOT = STATES = SHOW = HOME = None
MAX_INPUT = 19 * 1024 * 1024
MAX_TEXT = 35000
UPLOADS = {}


def setup(bot, states, show, home_kb):
    global BOT, STATES, SHOW, HOME
    BOT, STATES, SHOW, HOME = bot, states, show, home_kb
    BOT.message_handler(content_types=["document", "photo"])(handle_upload)


def _kb(rows):
    k = InlineKeyboardMarkup(row_width=2)
    for row in rows:
        k.row(*[InlineKeyboardButton(label, callback_data=data) for label, data in row])
    return k


def _menu(chat, uid):
    k = _kb([
        [("📕 PDF إلى Word", "pdf:op:pdf_docx"), ("📘 Word إلى PDF", "pdf:op:docx_pdf")],
        [("📄 PDF إلى نص", "pdf:op:pdf_txt"), ("🧾 نص إلى PDF", "pdf:op:text_pdf")],
        [("📝 نص إلى Word", "pdf:word:start"), ("📃 Word إلى نص", "pdf:op:docx_txt")],
        [("🖼️ صور إلى PDF", "pdf:op:images_pdf"), ("📸 PDF إلى صور", "pdf:op:pdf_images")],
        [("🗜️ ضغط PDF", "pdf:op:compress"), ("⬅️ الرئيسية", "pdf:home")],
    ])
    SHOW(chat, "📄 أدوات PDF وWord\n\nاختر عملية التحويل المطلوبة:", k, uid)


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
    path = _folder(message.from_user.id) / _safe_name(filename, "input.bin")
    path.write_bytes(data)
    return path


def _send(uid, chat, path, caption):
    if path.stat().st_size > 45 * 1024 * 1024:
        raise ValueError("حجم الملف الناتج تجاوز 45 MB، لذلك لم أرسله. جرّب ملفاً أصغر أو صفحات أقل.")
    with open(path, "rb") as f:
        BOT.send_document(chat, f, caption=caption)
    SHOW(chat, "✅ اكتملت العملية بنجاح.\n\nيمكنك اختيار أداة أخرى:", _back_kb(), uid)


def _back_kb():
    return _kb([[("📄 أدوات PDF وWord", "pdf:menu"), ("🏠 الرئيسية", "pdf:home")]])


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


def _word_to_pdf(path, out):
    text = _docx_text(path)
    if not text:
        raise ValueError("ملف Word لا يحتوي على نص.")
    _pdf_from_text(text, out, title=Path(path).stem)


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


def _process_file(uid, chat, op, path):
    ext = path.suffix.lower()
    folder = _folder(uid)
    stem = path.stem[:70]
    if op == "pdf_docx":
        if ext != ".pdf": raise ValueError("أرسل ملف PDF.")
        text = _extract_pdf(path)
        out = folder / (stem + ".docx")
        _make_docx(text, out)
        _send(uid, chat, out, "📘 تم تحويل PDF إلى Word. قد يختلف تنسيق الصفحات والجداول عن الأصل.")
    elif op == "docx_pdf":
        if ext != ".docx": raise ValueError("أرسل ملف Word بصيغة DOCX.")
        out = folder / (stem + ".pdf")
        _word_to_pdf(path, out)
        _send(uid, chat, out, "📕 تم تحويل Word إلى PDF. تم الحفاظ على النص، وقد تختلف بعض تفاصيل التنسيق.")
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
    else:
        raise ValueError("عملية غير معروفة.")
    _clean(uid)


def _begin_upload(chat, uid, op):
    STATES[uid] = "pdf:upload:" + op
    UPLOADS.pop(uid, None)
    SHOW(chat, "📎 أرسل الملف المطلوب الآن.\n\nالحد الأقصى للملف الواحد 19 MB.\nلتحويل Word استخدم صيغة DOCX.", _back_kb(), uid)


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
            SHOW(chat, "🔤 اختر نوع الخط لملف Word:", _kb([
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
            SHOW(chat, "✍️ أرسل النص على رسالة واحدة أو عدة رسائل.\n\nبعد الانتهاء اضغط «إنشاء ملف Word».", _kb([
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
        SHOW(chat, "تعذر إنشاء الملف: " + str(exc)[:300], _back_kb(), uid)


def handle_text(m):
    uid, chat, txt = m.from_user.id, m.chat.id, (m.text or "").strip()
    state = STATES.get(uid, "")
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
    label = "Word" if fmt == "docx" else "PDF"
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
            if op != "images_pdf":
                raise ValueError("هذه الأداة تتطلب مستنداً. اختر تحويل الصور إلى PDF.")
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
        SHOW(chat, "تعذر معالجة الملف: " + str(exc)[:350], _back_kb(), uid)
        return True
