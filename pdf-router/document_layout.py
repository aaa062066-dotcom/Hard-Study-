"""Shared deterministic layout engine for Hard Study DOCX and PDF output.

Both formats consume the same parsed block model and formatting specification.
The PDF renderer mirrors the DOCX layout rules using ReportLab; pagination can
still differ slightly between Office renderers because they use different layout engines.
"""
from __future__ import annotations

import io
import json
import math
import re
from pathlib import Path
from dataclasses import dataclass
from typing import Any

import arabic_reshaper
from bidi.algorithm import get_display
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt, RGBColor
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT, TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import A4, LETTER, landscape, portrait
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether

ARABIC_RE = re.compile(r"[\u0600-\u06ff]")
BULLET_RE = re.compile(r"^\s*[-*•▪●]\s*")
NUMBER_RE = re.compile(r"^\s*(?:\d+|[٠-٩]+)[.)،]\s*")
HEADING_RE = re.compile(r"^(?:#{1,3})\s*")
SECTION_NAMES = {
    "introduction", "abstract", "literature review", "previous studies",
    "materials and methods", "methodology", "results", "discussion",
    "conclusion", "references", "appendix", "المقدمة", "الملخص",
    "الدراسات السابقة", "المنهجية", "النتائج", "المناقشة", "الخاتمة",
    "الاستنتاجات", "المراجع", "المصادر",
}
def _register_first_font(name: str, candidates: tuple[str, ...]) -> bool:
    for candidate in candidates:
        matches = list(Path("/usr/share/fonts/truetype").rglob(candidate))
        if matches:
            try:
                pdfmetrics.registerFont(TTFont(name, str(matches[0])))
                return True
            except Exception:
                pass
    return False


FONT_READY = _register_first_font("HardStudyDejaVu", ("DejaVuSans.ttf",))
FONT_BOLD_READY = _register_first_font("HardStudyDejaVuBold", ("DejaVuSans-Bold.ttf",))
FONT_ITALIC_READY = _register_first_font("HardStudyDejaVuItalic", ("DejaVuSans-Oblique.ttf",))
FONT_BOLD_ITALIC_READY = _register_first_font("HardStudyDejaVuBoldItalic", ("DejaVuSans-BoldOblique.ttf",))
ARIAL_READY = _register_first_font("HardStudyArial", ("LiberationSans-Regular.ttf",))
ARIAL_BOLD_READY = _register_first_font("HardStudyArialBold", ("LiberationSans-Bold.ttf",))
ARIAL_ITALIC_READY = _register_first_font("HardStudyArialItalic", ("LiberationSans-Italic.ttf",))
ARIAL_BOLD_ITALIC_READY = _register_first_font("HardStudyArialBoldItalic", ("LiberationSans-BoldItalic.ttf",))
TIMES_READY = _register_first_font("HardStudyTimes", ("LiberationSerif-Regular.ttf",))
TIMES_BOLD_READY = _register_first_font("HardStudyTimesBold", ("LiberationSerif-Bold.ttf",))
TIMES_ITALIC_READY = _register_first_font("HardStudyTimesItalic", ("LiberationSerif-Italic.ttf",))
TIMES_BOLD_ITALIC_READY = _register_first_font("HardStudyTimesBoldItalic", ("LiberationSerif-BoldItalic.ttf",))

# ReportLab's <b>/<i> tags only work with an explicitly registered font family.
# Without these mappings the tags are accepted but rendered in the regular face.
from reportlab.pdfbase.pdfmetrics import registerFontFamily
registerFontFamily("HardStudyDejaVu",
    normal="HardStudyDejaVu" if FONT_READY else "Helvetica",
    bold="HardStudyDejaVuBold" if FONT_BOLD_READY else ("HardStudyDejaVu" if FONT_READY else "Helvetica"),
    italic="HardStudyDejaVuItalic" if FONT_ITALIC_READY else ("HardStudyDejaVu" if FONT_READY else "Helvetica"),
    boldItalic="HardStudyDejaVuBoldItalic" if FONT_BOLD_ITALIC_READY else ("HardStudyDejaVuBold" if FONT_BOLD_READY else "Helvetica-Bold"))
registerFontFamily("HardStudyArial",
    normal="HardStudyArial" if ARIAL_READY else "Helvetica",
    bold="HardStudyArialBold" if ARIAL_BOLD_READY else "Helvetica-Bold",
    italic="HardStudyArialItalic" if ARIAL_ITALIC_READY else "Helvetica-Oblique",
    boldItalic="HardStudyArialBoldItalic" if ARIAL_BOLD_ITALIC_READY else "Helvetica-BoldOblique")
registerFontFamily("HardStudyTimes",
    normal="HardStudyTimes" if TIMES_READY else "Times-Roman",
    bold="HardStudyTimesBold" if TIMES_BOLD_READY else "Times-Bold",
    italic="HardStudyTimesItalic" if TIMES_ITALIC_READY else "Times-Italic",
    boldItalic="HardStudyTimesBoldItalic" if TIMES_BOLD_ITALIC_READY else "Times-BoldItalic")

PALETTES = {
    "mono": {"title": "#000000", "h1": "#000000", "h2": "#000000", "body": "#000000", "table": "#000000"},
    "multi": {"title": "#1F4E79", "h1": "#1F4E79", "h2": "#007078", "body": "#000000", "table": "#000000"},
}

@dataclass(frozen=True)
class Layout:
    font_name: str = "Arial"
    body_size: int = 12
    title_size: int = 18
    h1_size: int = 16
    h2_size: int = 14
    page_size: str = "A4"
    orientation: str = "auto"
    margin_top: float = 2.0
    margin_bottom: float = 2.0
    margin_left: float = 2.0
    margin_right: float = 2.0
    line_spacing: float = 1.15
    paragraph_spacing: float = 4.0
    color_mode: str = "multi"
    border_style: str = "none"
    border_width: float = 1.0
    border_color: str = "#1F4E79"
    page_number_position: str = "none"
    alignment: str = "auto"
    title_color: str = ""
    h1_color: str = ""
    h2_color: str = ""
    body_color: str = ""
    inline_styles: tuple = ()

    @classmethod
    def from_values(cls, **values: Any) -> "Layout":
        defaults = cls()
        clean = {}
        for key in ("font_name",):
            value = str(values.get(key, getattr(defaults, key)) or getattr(defaults, key)).strip()
            clean[key] = value[:40]
        for key, low, high in (
            ("body_size", 1, 72), ("title_size", 1, 72),
            ("h1_size", 1, 72), ("h2_size", 1, 72),
        ):
            try: clean[key] = max(low, min(high, int(values.get(key, getattr(defaults, key)))))
            except (TypeError, ValueError): clean[key] = getattr(defaults, key)
        for key, low, high in (
            ("margin_top", 0.5, 4.0), ("margin_bottom", 0.5, 4.0),
            ("margin_left", 0.5, 4.0), ("margin_right", 0.5, 4.0),
            ("line_spacing", 1.0, 2.0), ("paragraph_spacing", 0.0, 18.0),
        ):
            try: clean[key] = max(low, min(high, float(values.get(key, getattr(defaults, key)))))
            except (TypeError, ValueError): clean[key] = getattr(defaults, key)
        clean["page_size"] = str(values.get("page_size", "A4")).upper()
        if clean["page_size"] not in {"A4", "LETTER"}: clean["page_size"] = "A4"
        raw_orientation = str(values.get("orientation", "auto")).lower()
        clean["orientation"] = raw_orientation if raw_orientation in {"auto", "landscape"} else "portrait"
        clean["color_mode"] = "mono" if str(values.get("color_mode", "multi")).lower() == "mono" else "multi"
        clean["border_style"] = str(values.get("border_style", "none")).lower()
        if clean["border_style"] not in {"none", "simple", "double", "triple", "dotted", "dashed", "dash-dot", "wave", "double-wave", "thin-thick", "thick-thin", "thin-thick-thin", "inset", "outset", "decorative", "shadow"}:
            clean["border_style"] = "none"
        try: clean["border_width"] = max(0.5, min(4.0, float(values.get("border_width", 1))))
        except (TypeError, ValueError): clean["border_width"] = 1.0
        def clean_color(value: Any, fallback: str) -> str:
            candidate = str(value or fallback).strip()
            return candidate.upper() if re.fullmatch(r"#[0-9A-Fa-f]{6}", candidate) else fallback
        clean["border_color"] = clean_color(values.get("border_color"), "#1F4E79")
        clean["page_number_position"] = str(values.get("page_number_position", "none")).lower()
        if clean["page_number_position"] not in {"none", "top-left", "top-center", "top-right", "bottom-left", "bottom-center", "bottom-right"}:
            clean["page_number_position"] = "none"
        clean["alignment"] = str(values.get("alignment", "auto")).lower()
        if clean["alignment"] not in {"auto", "right", "left", "center", "justify"}:
            clean["alignment"] = "auto"
        for key in ("title_color", "h1_color", "h2_color", "body_color"):
            clean[key] = clean_color(values.get(key), "")
        raw_styles = values.get("inline_styles", ())
        if isinstance(raw_styles, str):
            try: raw_styles = json.loads(raw_styles or "[]")
            except (TypeError, ValueError): raw_styles = []
        styles = []
        if isinstance(raw_styles, (list, tuple)):
            for item in raw_styles[:120]:
                if not isinstance(item, dict): continue
                try: start, end = int(item.get("start", -1)), int(item.get("end", -1))
                except (TypeError, ValueError): continue
                if start < 0 or end <= start: continue
                style = {"start": start, "end": min(end, start + 20000)}
                color = clean_color(item.get("color"), "")
                if color: style["color"] = color
                try:
                    if item.get("font_size") is not None: style["font_size"] = max(1, min(72, int(item["font_size"])))
                except (TypeError, ValueError): pass
                font = str(item.get("font_name") or "").strip()[:40]
                if font: style["font_name"] = font
                if isinstance(item.get("bold"), bool): style["bold"] = item["bold"]
                if isinstance(item.get("italic"), bool): style["italic"] = item["italic"]
                if isinstance(item.get("underline"), bool): style["underline"] = item["underline"]
                if isinstance(item.get("strike"), bool): style["strike"] = item["strike"]
                inline_alignment = str(item.get("alignment") or "").lower()
                if inline_alignment in {"right", "left", "center", "justify"}: style["alignment"] = inline_alignment
                styles.append(style)
        clean["inline_styles"] = tuple(styles)
        return cls(**clean)


def is_rtl(text: str) -> bool:
    """Use the first strong character, ignoring leading numbers and punctuation."""
    for char in text:
        if ARABIC_RE.match(char):
            return True
        if char.isalpha():
            return False
    return False


def arabic_number_marker(marker: str, rtl: bool) -> str:
    if not rtl:
        return marker
    return marker.translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩"))


def parse_blocks(text: str, heading_overrides: dict[str, str] | None = None) -> list[dict[str, str]]:
    """Classify text deterministically, then apply explicit per-line user choices."""
    source = str(text).replace("\r\n", "\n").replace("\r", "\n")
    lines, offsets = [], []
    cursor = 0
    for raw_line in source.split("\n"):
        value = raw_line.strip()
        if value:
            lines.append(value)
            offsets.append(cursor + len(raw_line) - len(raw_line.lstrip()))
        cursor += len(raw_line) + 1
    blocks: list[dict[str, str]] = []
    first = True
    index = 0
    while index < len(lines):
        raw = lines[index]
        if raw.startswith("|") and raw.count("|") >= 2:
            table_start = offsets[index]
            rows, cell_ranges = [], []
            while index < len(lines) and lines[index].startswith("|") and lines[index].count("|") >= 2:
                table_line = lines[index]
                raw_cells = table_line.strip("|").split("|")
                cells = [cell.strip() for cell in raw_cells]
                if not all(re.fullmatch(r":?-{2,}:?", c or "-") for c in cells):
                    ranges, cursor = [], offsets[index] + (1 if table_line.startswith("|") else 0)
                    for raw_cell, cell in zip(raw_cells, cells):
                        leading = len(raw_cell) - len(raw_cell.lstrip())
                        ranges.append(cursor + leading)
                        cursor += len(raw_cell) + 1
                    rows.append(cells)
                    cell_ranges.append(ranges)
                index += 1
            if rows: blocks.append({"kind": "table", "text": "", "rows": rows, "_cell_ranges": cell_ranges, "_start": table_start})
            continue
        heading = HEADING_RE.match(raw)
        if heading:
            level = len(raw) - len(raw.lstrip("#"))
            blocks.append({"kind": "h1" if level <= 2 else "h2", "text": raw[level:].strip()})
        elif BULLET_RE.match(raw):
            blocks.append({"kind": "bullet", "text": BULLET_RE.sub("", raw, count=1)})
        elif NUMBER_RE.match(raw):
            marker_match = NUMBER_RE.match(raw)
            marker = marker_match.group(0).strip()
            payload = NUMBER_RE.sub("", raw, count=1).strip()
            if payload.casefold().rstrip(":") in SECTION_NAMES:
                blocks.append({"kind": "h1", "text": raw})
            else:
                blocks.append({"kind": "number", "text": payload, "marker": marker})
        elif first and len(raw) <= 140:
            blocks.append({"kind": "title", "text": raw})
        elif raw.casefold().rstrip(":") in SECTION_NAMES and len(raw) <= 100:
            blocks.append({"kind": "h1", "text": raw})
        elif len(raw) <= 80 and len(raw.split()) <= 8 and not re.search(r"[.!؟،؛:]$", raw) and raw.casefold() not in SECTION_NAMES:
            # Conservative classification: short ambiguous lines remain body text.
            blocks.append({"kind": "body", "text": raw})
        else:
            blocks.append({"kind": "body", "text": raw})
        if blocks and "_start" not in blocks[-1]:
            block_text = blocks[-1].get("text", "")
            relative_start = raw.rfind(block_text) if block_text else 0
            blocks[-1]["_start"] = offsets[index] + max(0, relative_start)
        if blocks and isinstance(heading_overrides, dict):
            selected = heading_overrides.get(raw)
            if selected in {"title", "h1", "h2", "body"}:
                blocks[-1]["kind"] = selected
                blocks[-1]["text"] = re.sub(r"^#{1,6}\s*", "", raw).strip() if selected != "body" else raw
        first = False
        index += 1
    return blocks


def _shape(text: str) -> str:
    return get_display(arabic_reshaper.reshape(text), base_dir="R" if is_rtl(text) else "L")


def _inline_segments(value: str, source_start: int, styles: tuple) -> list[tuple[str, dict]]:
    if not styles: return [(value, {})]
    boundaries = {0, len(value)}
    relevant = []
    for item in styles:
        start = max(0, int(item.get("start", 0)) - source_start)
        end = min(len(value), int(item.get("end", 0)) - source_start)
        if end <= start: continue
        relevant.append((start, end, item)); boundaries.update((start, end))
    points = sorted(boundaries)
    result = []
    for left, right in zip(points, points[1:]):
        if right <= left: continue
        selected = next((item for start, end, item in reversed(relevant) if start <= left and end >= right), {})
        result.append((value[left:right], selected))
    return result


def _escape_xml(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")



def resolve_orientation(text: str, requested: str) -> str:
    if requested in {"portrait", "landscape"}:
        return requested
    for block in parse_blocks(text):
        if block["kind"] == "table":
            rows = block["rows"]
            if any(len(row) >= 5 or sum(len(cell) for cell in row) >= 90 for row in rows):
                return "landscape"
    return "portrait"


def render_docx(text: str, layout: Layout, heading_overrides: dict[str, str] | None = None) -> bytes:
    doc = Document()
    sec = doc.sections[0]
    orientation = resolve_orientation(text, layout.orientation)
    sec.page_width, sec.page_height = (Cm(21), Cm(29.7)) if layout.page_size == "A4" else (Cm(21.59), Cm(27.94))
    if orientation == "landscape":
        sec.orientation = 1
        sec.page_width, sec.page_height = sec.page_height, sec.page_width
    sec.top_margin, sec.bottom_margin = Cm(layout.margin_top), Cm(layout.margin_bottom)
    sec.left_margin, sec.right_margin = Cm(layout.margin_left), Cm(layout.margin_right)
    palette = dict(PALETTES[layout.color_mode])
    palette.update({key: value for key, value in {"title": layout.title_color, "h1": layout.h1_color, "h2": layout.h2_color, "body": layout.body_color}.items() if value})
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = layout.font_name, Pt(layout.body_size)
    normal.paragraph_format.line_spacing = layout.line_spacing
    normal.paragraph_format.space_after = Pt(layout.paragraph_spacing)
    normal.font.color.rgb = RGBColor.from_string(palette["body"].lstrip("#"))
    for name, size in (("Title", layout.title_size), ("Heading 1", layout.h1_size), ("Heading 2", layout.h2_size)):
        style = doc.styles[name]
        style.font.name, style.font.size, style.font.bold = layout.font_name, Pt(size), False
        style.font.color.rgb = RGBColor.from_string(palette["title" if name == "Title" else ("h1" if name == "Heading 1" else "h2")].lstrip("#"))
        style.paragraph_format.keep_with_next = True
        style.paragraph_format.space_after = Pt(layout.paragraph_spacing)
        style.paragraph_format.line_spacing = layout.line_spacing

    def alignment_for_range(source_start, source_length):
        source_end = source_start + max(0, source_length)
        for item in reversed(layout.inline_styles):
            if item.get("alignment") and item.get("start", 0) < source_end and item.get("end", 0) > source_start:
                return item["alignment"]
        return layout.alignment

    def style_paragraph(p, source, kind, source_start=0):
        rtl = is_rtl(source)
        paragraph_align = alignment_for_range(source_start, len(source))
        p.alignment = {
            "right": WD_ALIGN_PARAGRAPH.RIGHT,
            "left": WD_ALIGN_PARAGRAPH.LEFT,
            "center": WD_ALIGN_PARAGRAPH.CENTER,
            "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
        }.get(paragraph_align, WD_ALIGN_PARAGRAPH.RIGHT if rtl else WD_ALIGN_PARAGRAPH.LEFT)
        p.paragraph_format.line_spacing = layout.line_spacing
        p.paragraph_format.space_after = Pt(layout.paragraph_spacing)
        p.paragraph_format.widow_control = True
        ppr = p._p.get_or_add_pPr()
        bidi = ppr.find(qn("w:bidi"))
        if bidi is None:
            bidi = OxmlElement("w:bidi"); ppr.append(bidi)
        bidi.set(qn("w:val"), "1" if rtl else "0")
        jc = ppr.find(qn("w:jc"))
        if jc is None:
            jc = OxmlElement("w:jc"); ppr.append(jc)
        jc.set(qn("w:val"), {"right":"right","left":"left","center":"center","justify":"both"}.get(paragraph_align, "right" if rtl else "left"))
        for run in p.runs:
            run.font.name = layout.font_name
            rpr = run._element.get_or_add_rPr()
            fonts = rpr.rFonts
            if fonts is None:
                fonts = OxmlElement("w:rFonts"); rpr.insert(0, fonts)
            for attr in ("ascii", "hAnsi", "eastAsia", "cs"):
                fonts.set(qn("w:" + attr), layout.font_name)
            color_key = kind if kind in {"title", "h1", "h2"} else "body"
            run.font.color.rgb = RGBColor.from_string(palette[color_key].lstrip("#"))
            if rtl:
                rtl_el = rpr.find(qn("w:rtl"))
                if rtl_el is None:
                    rtl_el = OxmlElement("w:rtl"); rpr.append(rtl_el)
                rtl_el.set(qn("w:val"), "1")

    if layout.border_style != "none":
        sect_pr = sec._sectPr
        borders = sect_pr.find(qn("w:pgBorders"))
        if borders is None:
            borders = OxmlElement("w:pgBorders")
            sect_pr.append(borders)
        borders.set(qn("w:offsetFrom"), "page")
        word_style = {"simple": "single", "double": "double", "triple": "triple", "dotted": "dotted",
                      "dashed": "dashed", "dash-dot": "dotDash", "wave": "wave", "double-wave": "doubleWave",
                      "thin-thick": "thinThickSmallGap", "thick-thin": "thickThinSmallGap",
                      "thin-thick-thin": "thinThickThinSmallGap", "inset": "inset", "outset": "outset",
                      "decorative": "double", "shadow": "single"}.get(layout.border_style, "single")
        for edge in ("top", "left", "bottom", "right"):
            edge_el = OxmlElement("w:" + edge)
            edge_el.set(qn("w:val"), word_style)
            edge_el.set(qn("w:sz"), str(max(4, min(32, int(layout.border_width * 8)))))
            edge_el.set(qn("w:space"), "18" if layout.border_style == "decorative" else "12")
            edge_el.set(qn("w:color"), layout.border_color.lstrip("#"))
            if layout.border_style == "shadow": edge_el.set(qn("w:shadow"), "1")
            borders.append(edge_el)
    if layout.page_number_position != "none":
        position, side = layout.page_number_position.split("-")
        container = sec.header if position == "top" else sec.footer
        paragraph = container.paragraphs[0]
        paragraph.alignment = {"left": WD_ALIGN_PARAGRAPH.LEFT, "center": WD_ALIGN_PARAGRAPH.CENTER,
                               "right": WD_ALIGN_PARAGRAPH.RIGHT}[side]
        run = paragraph.add_run()
        field = OxmlElement("w:fldSimple"); field.set(qn("w:instr"), "PAGE")
        field_run = OxmlElement("w:r"); field_text = OxmlElement("w:t"); field_text.text = "1"
        field_run.append(field_text); field.append(field_run); run._r.addnext(field)
        run.font.name = layout.font_name; run.font.size = Pt(9)
    def set_inline_runs(paragraph, value, source_start, base_color, prefix="", default_bold=False):
        for old_run in list(paragraph.runs):
            old_run._element.getparent().remove(old_run._element)
        if prefix:
            marker_run = paragraph.add_run(prefix)
            marker_run.font.name = layout.font_name
            marker_run.font.color.rgb = RGBColor.from_string(base_color.lstrip("#"))
        for segment, style in _inline_segments(value, source_start, layout.inline_styles):
            run = paragraph.add_run(segment)
            selected_font = style.get("font_name", layout.font_name)
            run.font.name = selected_font
            rpr = run._element.get_or_add_rPr()
            fonts = rpr.rFonts
            if fonts is None:
                fonts = OxmlElement("w:rFonts"); rpr.insert(0, fonts)
            for attr in ("ascii", "hAnsi", "eastAsia", "cs"):
                fonts.set(qn("w:" + attr), selected_font)
            if style.get("font_size"): run.font.size = Pt(style["font_size"])
            run.font.color.rgb = RGBColor.from_string((style.get("color") or base_color).lstrip("#"))
            if "bold" in style: run.bold = style["bold"]
            elif default_bold: run.bold = True
            if "italic" in style: run.italic = style["italic"]
            if "underline" in style: run.underline = style["underline"]
            if "strike" in style: run.font.strike = style["strike"]

    blocks = parse_blocks(text, heading_overrides)
    for block in blocks:
        kind, value = block["kind"], block.get("text", "")
        if kind == "table":
            rows = block["rows"]
            width = max(len(row) for row in rows)
            table = doc.add_table(rows=len(rows), cols=width)
            table.style = "Table Grid"
            for ri, row in enumerate(rows):
                for ci in range(width):
                    cell = table.cell(ri, ci)
                    cell.text = row[ci] if ci < len(row) else ""
                    for p in cell.paragraphs:
                        cell_start = block.get("_cell_ranges", [[0]])[ri][ci] if ri < len(block.get("_cell_ranges", [])) and ci < len(block["_cell_ranges"][ri]) else int(block.get("_start", 0))
                        style_paragraph(p, cell.text, "body", cell_start)
                        for run in p.runs:
                            if ri == 0: run.bold = True
                        set_inline_runs(p, cell.text, cell_start, palette["body"], default_bold=(ri == 0))
            continue
        if kind == "title":
            p = doc.add_paragraph(style="Title"); p.add_run(value)
        elif kind in {"h1", "h2"}:
            p = doc.add_heading(value, level=1 if kind == "h1" else 2)
        elif kind == "bullet":
            p = doc.add_paragraph("• " + value)
        elif kind == "number":
            marker = arabic_number_marker(block.get("marker", "1."), is_rtl(value))
            p = doc.add_paragraph(marker + " " + value)
        else:
            p = doc.add_paragraph(value)
        style_paragraph(p, value, kind, int(block.get("_start", 0)))
        if kind in {"title", "h1", "h2"}:
            for run in p.runs: run.bold = False
        base_color = palette[kind if kind in {"title", "h1", "h2"} else "body"]
        prefix = "• " if kind == "bullet" else (arabic_number_marker(block.get("marker", "1."), is_rtl(value)) + " " if kind == "number" else "")
        set_inline_runs(p, value, int(block.get("_start", 0)), base_color, prefix)
    doc.core_properties.title = next((b.get("text", "") for b in blocks if b["kind"] == "title"), "Hard Study document")
    output = io.BytesIO(); doc.save(output); return output.getvalue()


def render_pdf(text: str, layout: Layout, heading_overrides: dict[str, str] | None = None) -> bytes:
    page = A4 if layout.page_size == "A4" else LETTER
    if resolve_orientation(text, layout.orientation) == "landscape": page = landscape(page)
    palette = dict(PALETTES[layout.color_mode])
    palette.update({key: value for key, value in {"title": layout.title_color, "h1": layout.h1_color, "h2": layout.h2_color, "body": layout.body_color}.items() if value})
    styles = getSampleStyleSheet()
    def font_for(value: str, bold: bool = False, family_name: str | None = None) -> str:
        if is_rtl(value):
            if bold and FONT_BOLD_READY: return "HardStudyDejaVuBold"
            if FONT_READY: return "HardStudyDejaVu"
        family = (family_name or layout.font_name).casefold()
        if family in {"times new roman", "georgia", "garamond", "liberation serif", "cambria", "book antiqua", "palatino linotype"}:
            if bold and TIMES_BOLD_READY: return "HardStudyTimesBold"
            if TIMES_READY: return "HardStudyTimes"
        if family == "courier new":
            return "Courier-Bold" if bold else "Courier"
        # Calibri, Arial, Tahoma, Verdana and decorative sans choices use the
        # installed Liberation Sans fallback in PDF; DOCX keeps the chosen name.
        if bold and ARIAL_BOLD_READY: return "HardStudyArialBold"
        if ARIAL_READY: return "HardStudyArial"
        if bold and FONT_BOLD_READY: return "HardStudyDejaVuBold"
        return "HardStudyDejaVu" if FONT_READY else "Helvetica"
    left, right = layout.margin_left * cm, layout.margin_right * cm
    width, height = page
    available_width = width - left - right
    def paragraph_alignment(value: str, source_start: int = 0):
        source_end = source_start + len(value)
        selected_alignment = next((item["alignment"] for item in reversed(layout.inline_styles)
            if item.get("alignment") and item.get("start", 0) < source_end and item.get("end", 0) > source_start), layout.alignment)
        return {"right": TA_RIGHT, "left": TA_LEFT, "center": TA_CENTER, "justify": TA_JUSTIFY}.get(
            selected_alignment, TA_RIGHT if is_rtl(value) else TA_LEFT)
    body = ParagraphStyle("HSBody", parent=styles["BodyText"], fontName=font_for(""), fontSize=layout.body_size,
        leading=layout.body_size * layout.line_spacing, textColor=colors.HexColor(palette["body"]),
        spaceAfter=layout.paragraph_spacing, alignment=paragraph_alignment(""))
    title = ParagraphStyle("HSTitle", parent=body, fontSize=layout.title_size, leading=layout.title_size*1.15,
        textColor=colors.HexColor(palette["title"]), alignment=paragraph_alignment(""), spaceAfter=layout.paragraph_spacing+4)
    h1 = ParagraphStyle("HSH1", parent=body, fontSize=layout.h1_size, leading=layout.h1_size*1.15,
        textColor=colors.HexColor(palette["h1"]), spaceBefore=6, keepWithNext=True)
    h2 = ParagraphStyle("HSH2", parent=body, fontSize=layout.h2_size, leading=layout.h2_size*1.15,
        textColor=colors.HexColor(palette["h2"]), spaceBefore=4, keepWithNext=True)
    bullet = ParagraphStyle("HSBullet", parent=body, leftIndent=14, firstLineIndent=-9)
    number = ParagraphStyle("HSNumber", parent=body, leftIndent=14, firstLineIndent=-9)
    story = []
    for block in parse_blocks(text, heading_overrides):
        kind, value = block["kind"], block.get("text", "")
        if kind == "table":
            rows = []
            for ri, row in enumerate(block["rows"]):
                rendered_row = []
                for ci, cell in enumerate(row):
                    cell_text = str(cell)
                    cell_start = block.get("_cell_ranges", [[0]])[ri][ci] if ri < len(block.get("_cell_ranges", [])) and ci < len(block["_cell_ranges"][ri]) else int(block.get("_start", 0))
                    cell_chunks = []
                    for segment, selected_style in _inline_segments(cell_text, cell_start, layout.inline_styles):
                        shaped = _shape(_escape_xml(segment))
                        attrs = []
                        if selected_style.get("color"): attrs.append('color="' + selected_style["color"] + '"')
                        if selected_style.get("font_size"): attrs.append('size="' + str(selected_style["font_size"]) + '"')
                        if selected_style.get("font_name"): attrs.append('name="' + font_for(segment, bool(selected_style.get("bold")), selected_style.get("font_name")) + '"')
                        if attrs: shaped = "<font " + " ".join(attrs) + ">" + shaped + "</font>"
                        if selected_style.get("bold"): shaped = "<b>" + shaped + "</b>"
                        if selected_style.get("italic"): shaped = "<i>" + shaped + "</i>"
                        if selected_style.get("underline"): shaped = "<u>" + shaped + "</u>"
                        if selected_style.get("strike"): shaped = "<strike>" + shaped + "</strike>"
                        cell_chunks.append(shaped)
                    rendered_row.append(Paragraph("".join(cell_chunks), ParagraphStyle("HSTableCell", parent=body, fontName=font_for(cell_text), alignment=paragraph_alignment(cell_text, cell_start))))
                rows.append(rendered_row)
            table = Table(rows, repeatRows=1, hAlign="CENTER")
            table.setStyle(TableStyle([
                ("GRID", (0,0), (-1,-1), 0.5, colors.HexColor("#8A929B")),
                ("BACKGROUND", (0,0), (-1,0), colors.HexColor("#E8EEF4") if layout.color_mode == "multi" else colors.white),
                ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
                ("LEFTPADDING", (0,0), (-1,-1), 5), ("RIGHTPADDING", (0,0), (-1,-1), 5),
                ("TOPPADDING", (0,0), (-1,-1), 4), ("BOTTOMPADDING", (0,0), (-1,-1), 4),
            ]))
            story.append(table); story.append(Spacer(1, layout.paragraph_spacing)); continue
        def render_inline():
            chunks = []
            for segment, style in _inline_segments(value, int(block.get("_start", 0)), layout.inline_styles):
                shaped = _shape(_escape_xml(segment))
                attrs = []
                if style.get("color"): attrs.append('color="' + style["color"] + '"')
                if style.get("font_size"): attrs.append('size="' + str(style["font_size"]) + '"')
                if style.get("font_name"): attrs.append('name="' + font_for(segment, bool(style.get("bold")), style.get("font_name")) + '"')
                if attrs: shaped = "<font " + " ".join(attrs) + ">" + shaped + "</font>"
                if style.get("bold"): shaped = "<b>" + shaped + "</b>"
                if style.get("italic"): shaped = "<i>" + shaped + "</i>"
                if style.get("underline"): shaped = "<u>" + shaped + "</u>"
                if style.get("strike"): shaped = "<strike>" + shaped + "</strike>"
                chunks.append(shaped)
            return "".join(chunks)
        rendered = render_inline()
        if kind == "title": story.append(Paragraph(rendered, ParagraphStyle("HSTitleLine", parent=title, fontName=font_for(value), alignment=paragraph_alignment(value, int(block.get("_start", 0))) )))
        elif kind == "h1":
            story.append(Paragraph(rendered, ParagraphStyle("HSH1Line", parent=h1, fontName=font_for(value), alignment=paragraph_alignment(value, int(block.get("_start", 0))) )))
        elif kind == "h2":
            story.append(Paragraph(rendered, ParagraphStyle("HSH2Line", parent=h2, fontName=font_for(value, True), alignment=paragraph_alignment(value, int(block.get("_start", 0))) )))
        elif kind == "bullet":
            bullet_text = _shape("• ") + rendered
            story.append(Paragraph(bullet_text, ParagraphStyle("HSBulletLine", parent=bullet, fontName=font_for(value), alignment=paragraph_alignment(value, int(block.get("_start", 0))) )))
        elif kind == "number":
            rtl = is_rtl(value)
            marker = arabic_number_marker(block.get("marker", "1."), rtl)
            # Arabic paragraphs are shaped into visual-order glyphs for ReportLab.
            # Append the marker after the shaped text so it sits at the right edge,
            # rather than appearing on the left of an Arabic sentence.
            visual_marker = _shape(_escape_xml(marker)) if rtl else _escape_xml(marker)
            line = rendered + " " + visual_marker if rtl else visual_marker + " " + rendered
            story.append(Paragraph(line, ParagraphStyle("HSNumberLine", parent=number, fontName=font_for(value), alignment=paragraph_alignment(value, int(block.get("_start", 0))) )))
        else:
            story.append(Paragraph(rendered, ParagraphStyle("HSBodyLine", parent=body, fontName=font_for(value), alignment=paragraph_alignment(value, int(block.get("_start", 0))) )))
    output = io.BytesIO()
    doc = SimpleDocTemplate(output, pagesize=page, rightMargin=right, leftMargin=left,
        topMargin=layout.margin_top*cm, bottomMargin=layout.margin_bottom*cm,
        title=next((b.get("text", "") for b in parse_blocks(text) if b["kind"] == "title"), "Hard Study document"))
    def decorate_page(pdf_canvas, document):
        pdf_canvas.saveState()
        if layout.border_style != "none":
            inset = 0.55 * cm
            pdf_canvas.setStrokeColor(colors.HexColor(layout.border_color))
            pdf_canvas.setLineWidth(layout.border_width)
            def draw_wave(x, y, w, h):
                amplitude, period = 0.035 * cm, 0.22 * cm
                path = pdf_canvas.beginPath()
                path.moveTo(x, y)
                steps = max(20, int(w / (period / 5)))
                for i in range(1, steps + 1):
                    px = x + w * i / steps
                    path.lineTo(px, y + amplitude * math.sin((px - x) * 2 * math.pi / period))
                steps = max(20, int(h / (period / 5)))
                for i in range(1, steps + 1):
                    py = y + h * i / steps
                    path.lineTo(x + w + amplitude * math.sin((py - y) * 2 * math.pi / period), py)
                steps = max(20, int(w / (period / 5)))
                for i in range(1, steps + 1):
                    px = x + w - w * i / steps
                    path.lineTo(px, y + h + amplitude * math.sin((px - x) * 2 * math.pi / period))
                steps = max(20, int(h / (period / 5)))
                for i in range(1, steps + 1):
                    py = y + h - h * i / steps
                    path.lineTo(x + amplitude * math.sin((py - y) * 2 * math.pi / period), py)
                path.close()
                pdf_canvas.drawPath(path, stroke=1, fill=0)
            if layout.border_style == "dotted": pdf_canvas.setDash(1, 2)
            elif layout.border_style == "dashed": pdf_canvas.setDash(5, 3)
            elif layout.border_style == "dash-dot": pdf_canvas.setDash([5, 2, 1, 2], 0)
            if layout.border_style in {"wave", "double-wave"}:
                draw_wave(inset, inset, width - 2 * inset, height - 2 * inset)
            else:
                pdf_canvas.rect(inset, inset, width - 2 * inset, height - 2 * inset, stroke=1, fill=0)
            pdf_canvas.setDash()
            if layout.border_style in {"double", "decorative", "double-wave", "thin-thick", "thick-thin", "thin-thick-thin", "inset", "outset", "triple"}:
                gap = 0.12 * cm
                pdf_canvas.setLineWidth(max(0.5, layout.border_width * (0.7 if layout.border_style in {"thin-thick", "thick-thin", "thin-thick-thin"} else 0.55)))
                if layout.border_style == "double-wave":
                    draw_wave(inset + gap, inset + gap, width - 2 * (inset + gap), height - 2 * (inset + gap))
                else:
                    pdf_canvas.rect(inset + gap, inset + gap, width - 2 * (inset + gap), height - 2 * (inset + gap), stroke=1, fill=0)
                if layout.border_style in {"triple", "thin-thick-thin"}:
                    gap2 = 0.24 * cm
                    pdf_canvas.setLineWidth(max(0.4, layout.border_width * 0.35))
                    pdf_canvas.rect(inset + gap2, inset + gap2, width - 2 * (inset + gap2), height - 2 * (inset + gap2), stroke=1, fill=0)
            elif layout.border_style == "shadow":
                pdf_canvas.setStrokeColor(colors.HexColor("#AAB3C2"))
                pdf_canvas.setLineWidth(1.2)
                pdf_canvas.rect(inset + 0.08 * cm, inset - 0.08 * cm, width - 2 * inset, height - 2 * inset, stroke=1, fill=0)
        if layout.page_number_position != "none":
            vertical, horizontal = layout.page_number_position.split("-")
            x = {"left": 1.25 * cm, "center": width / 2, "right": width - 1.25 * cm}[horizontal]
            y = height - 1.0 * cm if vertical == "top" else 0.75 * cm
            pdf_canvas.setFont(font_for(""), 9)
            pdf_canvas.setFillColor(colors.HexColor(palette["body"]))
            pdf_canvas.drawCentredString(x, y, str(document.page)) if horizontal == "center" else (
                pdf_canvas.drawString(x, y, str(document.page)) if horizontal == "left" else pdf_canvas.drawRightString(x, y, str(document.page)))
        pdf_canvas.restoreState()
    doc.build(story, onFirstPage=decorate_page, onLaterPages=decorate_page)
    return output.getvalue()
