"""Free, local document structure analysis and Word generation for Hard Study."""
import re
from pathlib import Path

ARABIC_RE = re.compile(r"[\u0600-\u06ff]")
BULLET_RE = re.compile(r"^\s*([\-*•▪●])\s*")
NUMBER_RE = re.compile(r"^\s*(?:\d+|[٠-٩]+)[.)]\s+")
EXPLICIT_H1 = re.compile(r"^\s*(?:#\s|عنوان رئيسي\s*[:：])", re.I)
EXPLICIT_H2 = re.compile(r"^\s*(?:##\s|عنوان فرعي\s*[:：])", re.I)
SECTION_WORDS = re.compile(
    r"^(?:introduction|abstract|literature review|previous studies|"
    r"materials and methods|methodology|results|discussion|conclusion|"
    r"references|appendix|title page|signed paper|"
    r"المقدمة|الملخص|الدراسات السابقة|المواد وطرائق العمل|المواد والطرق|"
    r"المنهجية|النتائج|المناقشة|الاستنتاجات|الخاتمة|المراجع|"
    r"صفحة العنوان|ورقة التوقيع|الفصل|المبحث|المطلب)\b", re.I
)
END_PUNCT = re.compile(r"[.!؟،؛:]\s*$")


def _clean_line(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _is_rtl(value):
    return bool(ARABIC_RE.search(value))


def classify_lines(lines, font_sizes=None):
    """Classify source lines without rewriting their wording."""
    font_sizes = font_sizes or [0] * len(lines)
    positive = sorted(x for x in font_sizes if isinstance(x, (int, float)) and x > 0)
    median = positive[len(positive) // 2] if positive else 0
    items = []
    first_content_seen = False

    for index, raw in enumerate(lines):
        value = _clean_line(raw)
        if not value:
            continue
        kind, confidence, reason = "body", "high", "نص عادي"
        size = font_sizes[index] if index < len(font_sizes) else 0
        text = value

        if text.startswith("### "):
            kind, confidence, reason, text = "h2", "high", "علامة عنوان صريحة", text[4:].strip()
        elif EXPLICIT_H2.match(text):
            kind, confidence, reason = "h2", "high", "علامة عنوان فرعي صريحة", re.sub(r"^\s*(?:##\s|عنوان فرعي\s*[:：])", "", text, flags=re.I).strip()
        elif text.startswith("# ") or EXPLICIT_H1.match(text):
            kind, confidence, reason = "h1", "high", "علامة عنوان صريحة", re.sub(r"^\s*(?:#\s|عنوان رئيسي\s*[:：])", "", text, flags=re.I).strip()
        elif BULLET_RE.match(text):
            kind, confidence, reason = "bullet", "high", "علامة تعداد نقطي"
        elif text.count("|") >= 2:
            kind, confidence, reason = "table", "medium", "صف مفصول بعلامات جدول"
        elif NUMBER_RE.match(text):
            payload = NUMBER_RE.sub("", text, count=1).strip()
            if len(payload) <= 85 and not END_PUNCT.search(payload):
                kind, confidence, reason = "h1", "high", "ترقيم وعنوان قصير"
            else:
                kind, confidence, reason = "number", "high", "قائمة مرقمة"
        elif not first_content_seen and len(text) <= 120 and not END_PUNCT.search(text):
            kind, confidence, reason = "title", "high", "أول سطر صالح كعنوان للمستند"
        elif SECTION_WORDS.match(text) and len(text) <= 100 and not END_PUNCT.search(text):
            kind, confidence, reason = "h1", "high", "اسم قسم معروف"
        elif size and median and size >= median * 1.32 and len(text) <= 110 and not END_PUNCT.search(text):
            kind, confidence, reason = ("title" if not first_content_seen else "h1"), "high", "حجم الخط أكبر بوضوح في PDF"
        elif len(text) <= 75 and not END_PUNCT.search(text):
            words = text.split()
            title_case = bool(words) and sum(1 for w in words if w[:1].isupper()) >= max(1, len(words) - 1)
            if title_case or (size and median and size >= median * 1.12):
                kind, confidence, reason = "h2", "medium", "سطر قصير يشبه العنوان"
            elif len(words) <= 7:
                kind, confidence, reason = "body", "review", "سطر قصير قد يكون عنواناً أو نصاً عادياً"

        if text:
            first_content_seen = True
        items.append({
            "text": text,
            "kind": kind,
            "confidence": confidence,
            "reason": reason,
            "font_size": float(size or 0),
        })
    return items


def extract_pdf_lines(path, pdf_tools=None):
    """Extract ordered text lines and font-size hints from a text-based PDF."""
    try:
        import fitz
        document = fitz.open(str(path))
        lines, sizes = [], []
        try:
            if len(document) > 250:
                raise ValueError("تحويل PDF إلى Word يسمح بحد أقصى 250 صفحة في العملية الواحدة.")
            for page in document:
                blocks = page.get_text("dict").get("blocks", [])
                for block in blocks:
                    if block.get("type", 0) != 0:
                        continue
                    for line in block.get("lines", []):
                        spans = line.get("spans", [])
                        value = _clean_line("".join(span.get("text", "") for span in spans))
                        if value:
                            lines.append(value)
                            sizes.append(max((float(span.get("size", 0)) for span in spans), default=0))
        finally:
            document.close()
    except ImportError:
        lines, sizes = [], []

    if not any(line.strip() for line in lines):
        if pdf_tools is not None:
            try:
                extracted = pdf_tools._extract_pdf(path)
                lines = extracted.splitlines()
                sizes = [0] * len(lines)
            except Exception:
                lines = []
        if not lines:
            try:
                if pdf_tools is None:
                    raise RuntimeError("OCR unavailable")
                temp = Path(path).with_name(Path(path).stem + "_smart_ocr.txt")
                pdf_tools._ocr_pdf(path, temp)
                lines = temp.read_text(encoding="utf-8").splitlines()
                sizes = [0] * len(lines)
                temp.unlink(missing_ok=True)
            except Exception as exc:
                raise ValueError(
                    "لم أستطع استخراج نص من هذا PDF. يبدو أنه ممسوح ضوئياً، "
                    "ومحرك OCR العربي/الإنجليزي غير متاح حالياً على الخادم."
                ) from exc
    return lines, sizes


def _template_settings(template):
    templates = {
        "lab": {"name": "تقرير مختبر", "font": "Times New Roman", "body": 12, "title": 18, "h1": 15, "h2": 13},
        "research": {"name": "بحث جامعي", "font": "Times New Roman", "body": 12, "title": 18, "h1": 16, "h2": 13},
        "general": {"name": "مستند عام", "font": "Arial", "body": 12, "title": 18, "h1": 16, "h2": 13},
    }
    return templates.get(template, templates["general"])


def _category_label(kind):
    return {
        "title": "العنوان الرئيسي",
        "h1": "عنوان قسم",
        "h2": "عنوان فرعي",
        "body": "نص عادي",
        "bullet": "قائمة نقطية",
        "number": "قائمة مرقمة",
        "table": "صف جدول",
    }.get(kind, "نص عادي")


def _preview_keyboard(items, template):
    from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.row(
        InlineKeyboardButton("✅ اعتماد وإنشاء Word", callback_data="smart:approve"),
        InlineKeyboardButton("🎨 تغيير القالب", callback_data="smart:template"),
    )
    uncertain = [i for i, item in enumerate(items) if item["confidence"] == "review"]
    targets = uncertain[:8] if uncertain else list(range(min(8, len(items))))
    for i in targets:
        keyboard.add(InlineKeyboardButton(
            f"✏️ تعديل السطر {i + 1}",
            callback_data=f"smart:item:{i}",
        ))
    if len(items) > 8:
        keyboard.add(InlineKeyboardButton("📋 عرض بقية التصنيفات", callback_data="smart:all"))
    keyboard.add(InlineKeyboardButton("❌ إلغاء", callback_data="smart:cancel"))
    return keyboard


def _show_preview(pdf_tools, chat, uid):
    record = pdf_tools.UPLOADS.get(uid, {})
    items = record.get("smart_items", [])
    template = record.get("smart_template", "general")
    settings = _template_settings(template)
    counts = {}
    for item in items:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    uncertain = sum(1 for item in items if item["confidence"] == "review")
    lines = [
        "🧠 معاينة التنسيق الذكي إلى Word",
        f"القالب: {settings['name']}",
        f"العناصر: {len(items)} | تحتاج مراجعة: {uncertain}",
        "",
    ]
    for i, item in enumerate(items[:14]):
        excerpt = item["text"].replace("\n", " ")[:88]
        marker = " ⚠️" if item["confidence"] == "review" else ""
        lines.append(f"{i + 1}. [{_category_label(item['kind'])}]{marker} {excerpt}")
    if len(items) > 14:
        lines.append(f"... وبقية العناصر: {len(items) - 14}")
    lines.extend([
        "",
        "راجع التصنيفات، وعدّل أي سطر عند الحاجة، ثم اضغط «اعتماد وإنشاء Word».",
        "لن أغيّر صياغة النص الأصلي.",
    ])
    pdf_tools.SHOW(chat, "\n".join(lines), _preview_keyboard(items, template), uid)


def _choose_template(pdf_tools, chat, uid, purpose):
    from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
    keyboard = InlineKeyboardMarkup(row_width=1)
    keyboard.add(
        InlineKeyboardButton("🧪 تقرير مختبر", callback_data=f"smart:tpl:lab:{purpose}"),
        InlineKeyboardButton("🎓 بحث جامعي", callback_data=f"smart:tpl:research:{purpose}"),
        InlineKeyboardButton("📄 مستند عام", callback_data=f"smart:tpl:general:{purpose}"),
        InlineKeyboardButton("⬅️ رجوع", callback_data="pdf:menu"),
    )
    pdf_tools.SHOW(chat, "اختر القالب الذي تريد تطبيقه على ملف Word:", keyboard, uid)


def _start_review(pdf_tools, uid, chat, text, sizes=None, source_path=None, filename="document"):
    lines = text.splitlines()
    items = classify_lines(lines, sizes)
    if not items:
        raise ValueError("لم أجد نصاً كافياً لإنشاء ملف Word.")
    old = pdf_tools.UPLOADS.get(uid, {})
    old.update({
        "smart_items": items,
        "smart_template": old.get("smart_template", "general"),
        "smart_source": str(source_path) if source_path else "",
        "smart_filename": filename,
    })
    pdf_tools.UPLOADS[uid] = old
    pdf_tools.STATES[uid] = "pdf:smart:review"
    _show_preview(pdf_tools, chat, uid)


def _create_docx(pdf_tools, uid, chat):
    from docx import Document
    from docx.shared import Cm, Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    record = pdf_tools.UPLOADS.get(uid, {})
    items = record.get("smart_items", [])
    if not items:
        raise ValueError("انتهت جلسة المعاينة. أعد إرسال النص أو PDF.")
    settings = _template_settings(record.get("smart_template", "general"))
    font = settings["font"]
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.top_margin = section.bottom_margin = Cm(2)
    section.left_margin = section.right_margin = Cm(2)
    normal = doc.styles["Normal"]
    normal.font.name = font
    normal.font.size = Pt(settings["body"])
    for style_name, size in (("Title", settings["title"]), ("Heading 1", settings["h1"]), ("Heading 2", settings["h2"])):
        style = doc.styles[style_name]
        style.font.name = font
        style.font.size = Pt(size)
        style.font.bold = True

    def set_run(run, size=None, bold=None):
        run.font.name = font
        run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), font)
        if size:
            run.font.size = Pt(size)
        if bold is not None:
            run.bold = bold

    def set_direction(paragraph, rtl):
        paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT if rtl else WD_ALIGN_PARAGRAPH.LEFT
        ppr = paragraph._p.get_or_add_pPr()
        bidi = ppr.find(qn("w:bidi"))
        if bidi is None:
            bidi = OxmlElement("w:bidi")
            ppr.append(bidi)
        bidi.set(qn("w:val"), "1" if rtl else "0")

    index = 0
    while index < len(items):
        item = items[index]
        kind, value = item["kind"], item["text"]
        rtl = _is_rtl(value)
        if kind == "table":
            rows = []
            while index < len(items) and items[index]["kind"] == "table":
                cells = [cell.strip() for cell in items[index]["text"].strip("|").split("|")]
                rows.append(cells)
                index += 1
            width = max(len(row) for row in rows)
            table = doc.add_table(rows=len(rows), cols=width)
            table.style = "Table Grid"
            table.alignment = WD_TABLE_ALIGNMENT.CENTER
            for r, row in enumerate(rows):
                for c in range(width):
                    cell = table.cell(r, c)
                    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                    cell.text = row[c] if c < len(row) else ""
                    for paragraph in cell.paragraphs:
                        set_direction(paragraph, any(_is_rtl(x) for x in row))
                        for run in paragraph.runs:
                            set_run(run, bold=(r == 0))
            continue
        if kind == "title":
            paragraph = doc.add_paragraph(style="Title")
            paragraph.add_run(value)
            set_direction(paragraph, rtl)
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            for run in paragraph.runs:
                set_run(run, settings["title"], True)
        elif kind in {"h1", "h2"}:
            level = 1 if kind == "h1" else 2
            paragraph = doc.add_heading(value, level=level)
            set_direction(paragraph, rtl)
            for run in paragraph.runs:
                set_run(run, settings[kind], True)
        elif kind in {"bullet", "number"}:
            content = BULLET_RE.sub("", value, count=1) if kind == "bullet" else NUMBER_RE.sub("", value, count=1)
            paragraph = doc.add_paragraph(style="List Bullet" if kind == "bullet" else "List Number")
            paragraph.add_run(content)
            set_direction(paragraph, rtl)
            for run in paragraph.runs:
                set_run(run)
        else:
            paragraph = doc.add_paragraph(value)
            set_direction(paragraph, rtl)
            for run in paragraph.runs:
                set_run(run)
        index += 1

    doc.core_properties.title = record.get("smart_filename", "Hard Study document")
    output = pdf_tools._folder(uid) / (Path(record.get("smart_filename", "document")).stem[:65] + "_formatted.docx")
    doc.save(str(output))
    pdf_tools._send(uid, chat, output, f"📝 تم إنشاء ملف Word بالتنسيق الذكي.\nالقالب: {settings['name']}\nعدد العناصر المنسقة: {len(items)}")
    pdf_tools._clean(uid)


def install(pdf_tools):
    """Install handlers before assistant_app registers Telegram callbacks."""
    original_callback = pdf_tools.handle_callback
    original_upload = pdf_tools.handle_upload

    def callback(query):
        data = query.data or ""
        if not (data.startswith("smart:") or data in {"pdf:word:start", "pdf:text:finish"} or data == "pdf:op:pdf_docx"):
            return original_callback(query)
        uid, chat = query.from_user.id, query.message.chat.id
        try:
            if data == "pdf:word:start":
                pdf_tools._clean(uid)
                _choose_template(pdf_tools, chat, uid, "text")
            elif data == "pdf:op:pdf_docx":
                pdf_tools._clean(uid)
                pdf_tools.STATES[uid] = "pdf:upload:smart_pdf_docx"
                pdf_tools.SHOW(chat, "📎 أرسل ملف PDF الآن.\n\nسأستخرج النص، وأتعرف على العناوين والقوائم، ثم أعرض عليك معاينة قبل إنشاء Word.\nالتحويل محلي ومجاني، ولا يغيّر صياغة النص.", pdf_tools._back_kb(), uid)
            elif data == "pdf:text:finish":
                state = pdf_tools.STATES.get(uid, "")
                if state != "pdf:text:docx":
                    return original_callback(query)
                record = pdf_tools.UPLOADS.get(uid, {})
                text = "\n".join(record.get("text_parts", [])).strip()
                if not text:
                    pdf_tools.SHOW(chat, "أرسل النص أولاً ثم اضغط إنشاء ملف Word.", pdf_tools._back_kb(), uid)
                    return True
                _start_review(pdf_tools, uid, chat, text, filename="text_document")
            elif data == "smart:template":
                _choose_template(pdf_tools, chat, uid, "review")
            elif data.startswith("smart:tpl:"):
                _, _, template, purpose = data.split(":", 3)
                if purpose == "text":
                    pdf_tools.UPLOADS[uid] = {"smart_template": template, "text_parts": []}
                    pdf_tools.STATES[uid] = "pdf:text:docx"
                    pdf_tools.SHOW(chat, "✍️ أرسل النص على رسالة واحدة أو عدة رسائل.\n\nبعد الانتهاء اضغط «معاينة التنسيق». يمكنك إرسال النص على أجزاء. الحد الإجمالي 35,000 حرف.", pdf_tools._kb([
                        [("🧠 معاينة التنسيق", "pdf:text:finish")],
                        [("⬅️ رجوع", "pdf:menu")],
                    ]), uid)
                else:
                    pdf_tools.UPLOADS.setdefault(uid, {})["smart_template"] = template
                    _show_preview(pdf_tools, chat, uid)
            elif data == "smart:approve":
                _create_docx(pdf_tools, uid, chat)
            elif data == "smart:all" or data.startswith("smart:all:"):
                record = pdf_tools.UPLOADS.get(uid, {})
                items = record.get("smart_items", [])
                offset = int(data.rsplit(":", 1)[1]) if data.count(":") > 1 else 0
                offset = max(0, min(offset, max(0, len(items) - 1)))
                lines = ["📋 قائمة التصنيفات، اختر السطر الذي تريد تعديله:"]
                for i in range(offset, min(offset + 20, len(items))):
                    item = items[i]
                    marker = " ⚠️" if item["confidence"] == "review" else ""
                    lines.append(f"{i + 1}. [{_category_label(item['kind'])}]{marker} {item['text'][:75]}")
                from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
                keyboard = InlineKeyboardMarkup(row_width=2)
                for i in range(offset, min(offset + 20, len(items))):
                    keyboard.add(InlineKeyboardButton(f"✏️ السطر {i + 1}", callback_data=f"smart:item:{i}"))
                if offset > 0:
                    keyboard.add(InlineKeyboardButton("⬅️ السابق", callback_data=f"smart:all:{max(0, offset - 20)}"))
                if offset + 20 < len(items):
                    keyboard.add(InlineKeyboardButton("التالي ➡️", callback_data=f"smart:all:{offset + 20}"))
                keyboard.add(InlineKeyboardButton("رجوع للمعاينة", callback_data="smart:back"))
                pdf_tools.SHOW(chat, "\n".join(lines), keyboard, uid)
            elif data.startswith("smart:item:"):
                index = int(data.rsplit(":", 1)[1])
                items = pdf_tools.UPLOADS.get(uid, {}).get("smart_items", [])
                if index < 0 or index >= len(items):
                    raise ValueError("انتهت جلسة التصنيف.")
                from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
                keyboard = InlineKeyboardMarkup(row_width=2)
                keyboard.row(
                    InlineKeyboardButton("العنوان الرئيسي", callback_data=f"smart:set:{index}:title"),
                    InlineKeyboardButton("عنوان قسم", callback_data=f"smart:set:{index}:h1"),
                )
                keyboard.row(
                    InlineKeyboardButton("عنوان فرعي", callback_data=f"smart:set:{index}:h2"),
                    InlineKeyboardButton("نص عادي", callback_data=f"smart:set:{index}:body"),
                )
                keyboard.row(
                    InlineKeyboardButton("قائمة نقطية", callback_data=f"smart:set:{index}:bullet"),
                    InlineKeyboardButton("قائمة مرقمة", callback_data=f"smart:set:{index}:number"),
                )
                keyboard.add(InlineKeyboardButton("صف جدول", callback_data=f"smart:set:{index}:table"))
                keyboard.add(InlineKeyboardButton("⬅️ رجوع للمعاينة", callback_data="smart:back"))
                pdf_tools.SHOW(chat, f"اختر تصنيف السطر {index + 1}:\n\n{items[index]['text'][:500]}", keyboard, uid)
            elif data.startswith("smart:set:"):
                _, _, raw_index, kind = data.split(":", 3)
                index = int(raw_index)
                items = pdf_tools.UPLOADS.get(uid, {}).get("smart_items", [])
                if index < 0 or index >= len(items) or kind not in {"title", "h1", "h2", "body", "bullet", "number", "table"}:
                    raise ValueError("التصنيف المطلوب غير صالح.")
                items[index]["kind"] = kind
                items[index]["confidence"] = "high"
                items[index]["reason"] = "اختيار يدوي"
                _show_preview(pdf_tools, chat, uid)
            elif data == "smart:back":
                _show_preview(pdf_tools, chat, uid)
            elif data == "smart:cancel":
                pdf_tools._clean(uid)
                pdf_tools.SHOW(chat, "تم إلغاء عملية التحويل.", pdf_tools._back_kb(), uid)
            return True
        except Exception as exc:
            if pdf_tools.ERROR_LOG:
                pdf_tools.ERROR_LOG("smart_word", exc)
            pdf_tools.SHOW(chat, "تعذر إكمال التنسيق الذكي: " + str(exc)[:250], pdf_tools._back_kb(), uid)
            return True

    def upload(message):
        uid, chat = message.from_user.id, message.chat.id
        if pdf_tools.STATES.get(uid) != "pdf:upload:smart_pdf_docx":
            return original_upload(message)
        try:
            if message.content_type != "document" or Path(message.document.file_name or "").suffix.lower() != ".pdf":
                raise ValueError("أرسل ملف PDF بصيغة PDF.")
            path = pdf_tools._download(message, message.document.file_id, message.document.file_name)
            lines, sizes = extract_pdf_lines(path, pdf_tools)
            _start_review(pdf_tools, uid, chat, "\n".join(lines), sizes, path, Path(path).name)
        except Exception as exc:
            if pdf_tools.ERROR_LOG:
                pdf_tools.ERROR_LOG("smart_pdf_extract", exc)
            pdf_tools.SHOW(chat, "تعذر تجهيز PDF إلى Word: " + str(exc)[:300], pdf_tools._back_kb(), uid)
        return True

    pdf_tools.handle_callback = callback
    pdf_tools.handle_upload = upload
