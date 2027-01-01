import io
import unittest
from unittest.mock import AsyncMock, patch
import os
import fitz

from docx import Document
from PIL import Image
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_JUSTIFY
from reportlab.platypus import Paragraph
from reportlab.pdfgen import canvas

import app as pdf_app

from app import (
    _compress, _extract_text, _images_to_pdf, _merge, _split,
    _text_to_docx, _text_to_pdf, _run_remote, _line_is_rtl, _pdf_preview_images,
)
from document_layout import Layout, parse_blocks, arabic_number_marker


def sample_pdf(text="sample"):
    output = io.BytesIO()
    page = canvas.Canvas(output, pagesize=A4)
    page.drawString(40, 780, text)
    page.save()
    return output.getvalue()


class PdfRouterUnitTests(unittest.TestCase):
    def test_merge_and_split_preserve_page_count(self):
        merged = _merge([sample_pdf("one"), sample_pdf("two")])
        self.assertEqual(len(PdfReader(io.BytesIO(merged)).pages), 2)
        split = _split(merged, 2, 2)
        self.assertEqual(len(PdfReader(io.BytesIO(split)).pages), 1)

    def test_split_ranges_archive_keeps_order_and_per_range_file_types(self):
        source = _merge([sample_pdf("one"), sample_pdf("two"), sample_pdf("three")])
        archive_bytes = pdf_app._split_ranges_archive(source, [
            {"start_page": 1, "end_page": 2, "file_type": "pdf"},
            {"start_page": 3, "end_page": 3, "file_type": "docx"},
        ])
        import zipfile
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            self.assertEqual(archive.namelist(), [
                "range_01_pages_1-2.pdf",
                "range_02_pages_3-3.docx",
            ])
            pdf = PdfReader(io.BytesIO(archive.read(archive.namelist()[0])))
            self.assertEqual(len(pdf.pages), 2)
            docx_bytes = archive.read(archive.namelist()[1])
            self.assertTrue(docx_bytes.startswith(b"PK"))
            self.assertGreater(len(Document(io.BytesIO(docx_bytes)).paragraphs), 0)

    def test_split_ranges_archive_rejects_out_of_bounds_ranges(self):
        source = sample_pdf("one")
        with self.assertRaises(Exception):
            pdf_app._split_ranges_archive(source, [
                {"start_page": 1, "end_page": 2, "file_type": "pdf"}
            ])

    def test_compress_returns_valid_pdf(self):
        result = _compress(sample_pdf())
        self.assertEqual(len(PdfReader(io.BytesIO(result)).pages), 1)

    def test_images_to_pdf_combines_images(self):
        image_a = io.BytesIO()
        Image.new("RGB", (80, 80), "white").save(image_a, format="PNG")
        image_b = io.BytesIO()
        Image.new("RGB", (80, 80), "black").save(image_b, format="PNG")
        result = _images_to_pdf([("a.png", image_a.getvalue()), ("b.png", image_b.getvalue())])
        self.assertEqual(len(PdfReader(io.BytesIO(result)).pages), 2)

    def test_text_to_pdf_creates_readable_document(self):
        result = _text_to_pdf("Hard Study PDF Router")
        self.assertEqual(len(PdfReader(io.BytesIO(result)).pages), 1)
        self.assertIn("Hard Study", _extract_text(result).decode("utf-8"))
    
    def test_inline_bold_and_italic_are_rendered_in_pdf_and_docx(self):
        source = "Heading\nRegular bold italic"
        styles = [
            {"start": 16, "end": 20, "bold": True},
            {"start": 21, "end": 27, "italic": True},
        ]
        pdf_bytes = _text_to_pdf(source, inline_styles=styles)
        with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
            spans = [
                span
                for block in pdf[0].get_text("dict")["blocks"] if "lines" in block
                for line in block["lines"] for span in line["spans"]
            ]
            bold_span = next(span for span in spans if "bold" in span["text"])
            italic_span = next(span for span in spans if "italic" in span["text"])
            self.assertTrue(bold_span["flags"] & 16, "PDF bold face was not selected")
            self.assertTrue(italic_span["flags"] & 2, "PDF italic face was not selected")

        docx = Document(io.BytesIO(_text_to_docx(source, inline_styles=styles)))
        runs = [run for paragraph in docx.paragraphs for run in paragraph.runs]
        bold_run = next(run for run in runs if "bold" in run.text)
        italic_run = next(run for run in runs if "italic" in run.text)
        self.assertTrue(bold_run.bold)
        self.assertTrue(italic_run.italic)

    def test_server_pdf_preview_images_preserve_each_page(self):
        source = _text_to_pdf("معاينة عربية مرتبة\nالنص العربي يجب أن يظهر متصلاً وبالاتجاه الصحيح")
        result = _pdf_preview_images(source)
        self.assertEqual(result["renderer"], "mupdf")
        self.assertEqual(len(result["pages"]), 1)
        page = result["pages"][0]
        self.assertEqual(page["page"], 1)
        self.assertGreater(page["width"], 500)
        self.assertTrue(page["image"].startswith("iVBOR"))


    def test_arabic_text_to_pdf_generates_a_valid_pdf(self):
        result = _text_to_pdf("اختبار تحويل النص العربي إلى PDF")
        self.assertEqual(len(PdfReader(io.BytesIO(result)).pages), 1)

    def test_user_heading_overrides_are_applied_to_word_output(self):
        source = "Document name\nA manually selected heading\nA paragraph with enough text to remain body content."
        result = _text_to_docx(source, heading_overrides={"A manually selected heading": "h1"})
        document = Document(io.BytesIO(result))
        self.assertEqual(document.paragraphs[0].style.name, "Title")
        self.assertEqual(document.paragraphs[1].style.name, "Heading 1")
        self.assertEqual(document.paragraphs[2].style.name, "Normal")

    def test_user_heading_overrides_are_applied_to_pdf_parser(self):
        blocks = parse_blocks("Document name\nSection picked by user\nBody paragraph", {"Section picked by user": "h2"})
        self.assertEqual(blocks[1]["kind"], "h2")

    def test_user_alignment_options_apply_to_word_paragraphs(self):
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        source = "English title\nArabic paragraph"
        expected = {
            "right": WD_ALIGN_PARAGRAPH.RIGHT,
            "left": WD_ALIGN_PARAGRAPH.LEFT,
            "center": WD_ALIGN_PARAGRAPH.CENTER,
            "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
        }
        for alignment, value in expected.items():
            with self.subTest(alignment=alignment):
                document = Document(io.BytesIO(_text_to_docx(source, alignment=alignment)))
                self.assertEqual(document.paragraphs[0].alignment, value)
                self.assertEqual(document.paragraphs[1].alignment, value)

    def test_selected_alignment_changes_only_paragraphs_touched_by_selection(self):
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        source = "First paragraph\nSecond paragraph with selected words\nThird paragraph"
        selected = "selected words"
        start = source.index(selected)
        styles = [{"start": start, "end": start + len(selected), "alignment": "center"}]
        document = Document(io.BytesIO(_text_to_docx(source, inline_styles=styles)))
        self.assertEqual(document.paragraphs[0].alignment, WD_ALIGN_PARAGRAPH.LEFT)
        self.assertEqual(document.paragraphs[1].alignment, WD_ALIGN_PARAGRAPH.CENTER)
        self.assertEqual(document.paragraphs[2].alignment, WD_ALIGN_PARAGRAPH.LEFT)
        pdf = _text_to_pdf(source, inline_styles=styles)
        self.assertEqual(len(PdfReader(io.BytesIO(pdf)).pages), 1)

    def test_alignment_defaults_to_language_direction_and_invalid_values_are_safe(self):
        self.assertEqual(Layout.from_values().alignment, "auto")
        self.assertEqual(Layout.from_values(alignment="invalid").alignment, "auto")
        document = Document(io.BytesIO(_text_to_docx("English title\nعنوان عربي")))
        self.assertEqual(document.paragraphs[0].alignment, 0)
        self.assertEqual(document.paragraphs[1].alignment, 2)

    def test_pdf_renders_all_supported_alignment_modes(self):
        for alignment in ("auto", "right", "left", "center", "justify"):
            with self.subTest(alignment=alignment):
                result = _text_to_pdf("English title\nArabic paragraph\nA longer paragraph for testing text alignment across the PDF renderer.", alignment=alignment)
                self.assertEqual(len(PdfReader(io.BytesIO(result)).pages), 1)

    def test_justify_renders_three_word_spacing_cases(self):
        # Three different word-gap profiles after line wrapping: compact, medium, wide.
        cases = [
            ("Compact spacing", "Compact spacing: these words nearly fill each line, leaving only a narrow amount of extra room between words. " * 3),
            ("Medium spacing", "Medium spacing appears when moderately short phrases leave a balanced amount of room between the words on each justified line. " * 3),
            ("Wide spacing", "Wide spacing: a few short words share the remaining line width, so each word gap becomes noticeably larger. " * 3),
        ]
        for index, (marker, paragraph) in enumerate(cases, start=1):
            with self.subTest(case=index):
                result = _text_to_pdf(paragraph, alignment="justify", font_size=12)
                reader = PdfReader(io.BytesIO(result))
                self.assertGreaterEqual(len(reader.pages), 1)
                extracted = " ".join((page.extract_text() or "") for page in reader.pages)
                self.assertIn(marker, extracted)

    def test_justify_distributes_three_distinct_inter_word_distances(self):
        cases = [
            "Compact spacing: these words nearly fill each line, leaving only a narrow amount of extra room between words. " * 3,
            "Medium spacing appears when moderately short phrases leave a balanced amount of room between the words on each justified line. " * 3,
            "Wide spacing: a few short words share the remaining line width, so each word gap becomes noticeably larger. " * 3,
        ]
        measured_distances = []
        for paragraph in cases:
            item = Paragraph(paragraph, ParagraphStyle(
                "JustifySpacing", fontName="Helvetica", fontSize=12,
                leading=16, alignment=TA_JUSTIFY,
            ))
            item.wrap(280, 800)
            measured_distances.append(item.blPara.lines[0][0])
        self.assertLess(measured_distances[0], measured_distances[1])
        self.assertLess(measured_distances[1], measured_distances[2])

    def test_justify_is_preserved_for_word_and_pdf_exports(self):
        source = "A justified paragraph with enough words to wrap across several lines and distribute spacing between words."
        docx = Document(io.BytesIO(_text_to_docx(source, alignment="justify")))
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        self.assertEqual(docx.paragraphs[0].alignment, WD_ALIGN_PARAGRAPH.JUSTIFY)
        pdf = _text_to_pdf(source * 4, alignment="justify")
        self.assertGreaterEqual(len(PdfReader(io.BytesIO(pdf)).pages), 1)

    def test_text_to_word_creates_docx_and_recognizes_headings(self):
        result = _text_to_docx("# Main heading\nBody text", "Arial", 12)
        document = Document(io.BytesIO(result))
        self.assertEqual(document.paragraphs[0].style.name, "Heading 1")
        self.assertEqual(document.paragraphs[1].text, "Body text")


    def test_arabic_word_is_right_aligned_and_compact(self):
        source = "خطوات كتابة تقرير مختبر مثالي\n\n1. صفحة العنوان\n- عنوان التجربة.\n- اسمك."
        result = _text_to_docx(source, "Arial", 12)
        document = Document(io.BytesIO(result))
        self.assertEqual(document.paragraphs[0].style.name, "Title")
        self.assertEqual(document.paragraphs[0].alignment, 2)
        self.assertEqual(document.paragraphs[1].alignment, 2)
        self.assertLessEqual(document.paragraphs[1].paragraph_format.space_after.pt, 4)
        self.assertAlmostEqual(document.sections[0].top_margin.cm, 2.0, places=1)
        self.assertTrue(document.paragraphs[2].text.startswith("• "))


    def test_english_title_remains_left_aligned(self):
        document = Document(io.BytesIO(_text_to_docx("English title\nArabic body")))
        self.assertEqual(document.paragraphs[0].alignment, 0)

    def test_arabic_title_headings_and_numbered_list_are_rtl_and_not_overbold(self):
        source = "عنوان عربي\n## عنوان القسم\n1. هذا بند مرقم عربي يحتوي على شرح طويل بما يكفي ليبقى عنصراً مرقماً وليس عنواناً تلقائياً مع توضيح إضافي لاختبار اتجاه الكتابة العربية بصورة مؤكدة"
        document = Document(io.BytesIO(_text_to_docx(source)))
        self.assertEqual(document.paragraphs[0].alignment, 2)
        self.assertEqual(document.paragraphs[1].alignment, 2)
        self.assertEqual(document.paragraphs[2].alignment, 2)
        self.assertTrue(document.paragraphs[0]._p.pPr.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}bidi") is not None)
        self.assertTrue(document.paragraphs[2].text.startswith("١."))
        self.assertFalse(document.paragraphs[0].runs[0].bold)
        self.assertFalse(document.paragraphs[1].runs[0].bold)
        self.assertEqual(arabic_number_marker("12.", True), "١٢.")
        self.assertEqual(arabic_number_marker("12.", False), "12.")

    def test_mixed_script_direction_uses_first_strong_character(self):
        self.assertTrue(_line_is_rtl("العربية English 123"))
        self.assertFalse(_line_is_rtl("English العربية 123"))

    def test_word_color_modes_are_distinct_and_monochrome_is_black(self):
        source = "عنوان التقرير\n1. القسم الأول\nنص عادي"
        mono = Document(io.BytesIO(_text_to_docx(source, color_mode="mono")))
        multi = Document(io.BytesIO(_text_to_docx(source, color_mode="multi")))
        self.assertEqual(str(mono.paragraphs[0].runs[0].font.color.rgb), "000000")
        self.assertNotEqual(str(multi.paragraphs[0].runs[0].font.color.rgb),
                            str(multi.paragraphs[-1].runs[0].font.color.rgb))

    def test_pdf_renderer_accepts_both_color_modes_and_mixed_script(self):
        source = "العربية English 123\nEnglish العربية 456"
        for mode in ("mono", "multi"):
            result = _text_to_pdf(source, color_mode=mode)
            self.assertEqual(len(PdfReader(io.BytesIO(result)).pages), 1)


    def test_shared_layout_parser_detects_headings_lists_and_tables(self):
        blocks = parse_blocks("# Main title\n## Section\n- bullet\n1) numbered paragraph that is intentionally long enough to be treated as a numbered list rather than a short section heading in the automatic structure detector\n| A | B |\n|---|---|\n| 1 | 2 |")
        self.assertEqual([b["kind"] for b in blocks], ["h1", "h1", "bullet", "number", "table"])
        self.assertEqual(blocks[-1]["rows"], [["A", "B"], ["1", "2"]])

    def test_page_borders_numbers_and_custom_colors_apply_to_both_outputs(self):
        source = "Document title\nA paragraph with a custom layout."
        options = dict(border_style="double", border_width=1.5, border_color="#AA2233",
                       page_number_position="bottom-center", title_color="#AA2233")
        word = Document(io.BytesIO(_text_to_docx(source, **options)))
        section_xml = word.sections[0]._sectPr.xml
        self.assertIn("pgBorders", section_xml)
        self.assertIn("AA2233", section_xml)
        self.assertIn("PAGE", word.sections[0].footer._element.xml)
        self.assertEqual(str(word.paragraphs[0].runs[0].font.color.rgb), "AA2233")
        pdf = _text_to_pdf(source, **options)
        reader = PdfReader(io.BytesIO(pdf))
        self.assertEqual(len(reader.pages), 1)
        self.assertIn("1", reader.pages[0].extract_text())

    def test_dash_dot_page_border_renders_in_pdf_and_word(self):
        source = "Document title\\nA paragraph with a dash-dot page frame."
        options = dict(border_style="dash-dot", border_width=1.5, border_color="#225588")
        pdf = _text_to_pdf(source, **options)
        self.assertEqual(len(PdfReader(io.BytesIO(pdf)).pages), 1)
        word = Document(io.BytesIO(_text_to_docx(source, **options)))
        self.assertIn("dotDash", word.sections[0]._sectPr.xml)

    def test_selected_text_styles_are_preserved_in_word_and_pdf(self):
        source = "Document title\nThis paragraph contains a selected phrase for formatting."
        start = source.index("selected phrase")
        end = start + len("selected phrase")
        styles = [{"start": start, "end": end, "color": "#CC1122",
                   "font_size": 18, "bold": True, "italic": True}]
        word = Document(io.BytesIO(_text_to_docx(source, inline_styles=styles)))
        runs = word.paragraphs[1].runs
        selected = next(run for run in runs if run.text == "selected phrase")
        self.assertEqual(str(selected.font.color.rgb), "CC1122")
        self.assertEqual(selected.font.size.pt, 18)
        self.assertTrue(selected.bold)
        self.assertTrue(selected.italic)
        pdf = _text_to_pdf(source, inline_styles=styles)
        self.assertIn("selected phrase", _extract_text(pdf).decode("utf-8"))

    def test_selected_text_formatting_is_applied_inside_bullet_and_later_paragraph(self):
        source = "Title\n- Bullet phrase with selected words\nAnother paragraph with a selected phrase."
        selected = "selected words"
        start = source.index(selected)
        styles = [{"start": start, "end": start + len(selected), "color": "#13579B", "bold": True}]
        word = Document(io.BytesIO(_text_to_docx(source, inline_styles=styles)))
        bullet_runs = word.paragraphs[1].runs
        selected_run = next(run for run in bullet_runs if run.text == selected)
        self.assertEqual(str(selected_run.font.color.rgb), "13579B")
        self.assertTrue(selected_run.bold)
        pdf = _text_to_pdf(source, inline_styles=styles)
        self.assertIn(selected, _extract_text(pdf).decode("utf-8"))

    def test_selected_text_formatting_is_applied_inside_tables(self):
        source = "Title\n| Name | Value |\n|---|---|\n| Selected phrase | 42 |"
        selected = "Selected phrase"
        start = source.index(selected)
        styles = [{"start": start, "end": start + len(selected), "color": "#2468AC", "font_size": 16}]
        word = Document(io.BytesIO(_text_to_docx(source, inline_styles=styles)))
        runs = word.tables[0].cell(1, 0).paragraphs[0].runs
        selected_run = next(run for run in runs if run.text == selected)
        self.assertEqual(str(selected_run.font.color.rgb), "2468AC")
        self.assertEqual(selected_run.font.size.pt, 16)
        pdf = _text_to_pdf(source, inline_styles=styles)
        self.assertIn(selected, _extract_text(pdf).decode("utf-8"))

    def test_selected_text_underline_and_strikethrough_apply_to_word_and_pdf(self):
        source = "Title\nA phrase with underline and strike formatting."
        styles = [
            {"start": source.index("underline"), "end": source.index("underline") + 9, "underline": True},
            {"start": source.index("strike"), "end": source.index("strike") + 6, "strike": True},
        ]
        word = Document(io.BytesIO(_text_to_docx(source, inline_styles=styles)))
        runs = word.paragraphs[1].runs
        underline_run = next(run for run in runs if run.text == "underline")
        strike_run = next(run for run in runs if run.text == "strike")
        self.assertTrue(underline_run.underline)
        self.assertTrue(strike_run.font.strike)
        pdf = _text_to_pdf(source, inline_styles=styles)
        self.assertIn("underline", _extract_text(pdf).decode("utf-8"))
        self.assertIn("strike", _extract_text(pdf).decode("utf-8"))

    def test_layout_options_are_clamped_and_normalized(self):
        layout = Layout.from_values(body_size=999, title_size=1, margin_top=99,
                                    line_spacing=0.2, color_mode="unexpected",
                                    page_size="legal", orientation="sideways")
        self.assertEqual(layout.body_size, 72)
        self.assertEqual(layout.title_size, 1)
        self.assertEqual(layout.margin_top, 4.0)
        self.assertEqual(layout.line_spacing, 1.0)
        self.assertEqual(layout.color_mode, "multi")
        self.assertEqual(layout.page_size, "A4")
        self.assertEqual(layout.orientation, "portrait")

    def test_word_and_pdf_share_layout_dimensions_and_typography(self):
        source = "# Engineering Report\n## Introduction\nفقرة عربية Arabic paragraph\n- First item\n- Second item"
        layout = Layout.from_values(font_name="Arial", body_size=11, title_size=20,
                                    h1_size=16, h2_size=14, margin_top=2.2,
                                    margin_bottom=2.1, margin_left=2.0,
                                    margin_right=2.0, line_spacing=1.2,
                                    paragraph_spacing=5, color_mode="mono")
        word = Document(io.BytesIO(_text_to_docx(
            source, layout.font_name, layout.body_size, layout.color_mode,
            title_size=layout.title_size, h1_size=layout.h1_size,
            h2_size=layout.h2_size, margin_top=layout.margin_top,
            margin_bottom=layout.margin_bottom, margin_left=layout.margin_left,
            margin_right=layout.margin_right, line_spacing=layout.line_spacing,
            paragraph_spacing=layout.paragraph_spacing)))
        pdf = _text_to_pdf(
            source, layout.body_size, layout.color_mode,
            title_size=layout.title_size, h1_size=layout.h1_size,
            h2_size=layout.h2_size, margin_top=layout.margin_top,
            margin_bottom=layout.margin_bottom, margin_left=layout.margin_left,
            margin_right=layout.margin_right, line_spacing=layout.line_spacing,
            paragraph_spacing=layout.paragraph_spacing)
        self.assertAlmostEqual(word.sections[0].top_margin.cm, 2.2, places=1)
        self.assertAlmostEqual(word.sections[0].bottom_margin.cm, 2.1, places=1)
        self.assertEqual(word.paragraphs[0].style.name, "Heading 1")
        self.assertEqual(word.paragraphs[1].style.name, "Heading 1")
        self.assertEqual(word.paragraphs[2].alignment, 2)
        self.assertEqual(word.paragraphs[3].alignment, 0)
        self.assertEqual(word.paragraphs[0].style.font.size.pt, 16)
        self.assertEqual(word.paragraphs[2].style.font.size.pt, 11)
        self.assertEqual(str(word.paragraphs[0].runs[0].font.color.rgb), "000000")
        pdf_reader = PdfReader(io.BytesIO(pdf))
        self.assertEqual(len(pdf_reader.pages), 1)
        self.assertAlmostEqual(float(pdf_reader.pages[0].mediabox.width), float(A4[0]), places=0)
        self.assertAlmostEqual(float(pdf_reader.pages[0].mediabox.height), float(A4[1]), places=0)
        self.assertIn("Engineering Report", _extract_text(pdf).decode("utf-8"))



    def test_wide_table_automatically_uses_landscape_in_both_formats(self):
        source = "Wide engineering table\n| A | B | C | D | E |\n| 1 | 2 | 3 | 4 | 5 |"
        word = Document(io.BytesIO(_text_to_docx(source)))
        pdf = PdfReader(io.BytesIO(_text_to_pdf(source)))
        self.assertGreater(word.sections[0].page_width, word.sections[0].page_height)
        self.assertGreater(float(pdf.pages[0].mediabox.width), float(pdf.pages[0].mediabox.height))



class PdfRouterAlignmentRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_text_to_pdf_route_passes_selected_alignment_to_renderer(self):
        with patch("app._auth"), patch("app._text_to_pdf", return_value=b"%PDF-test") as renderer, patch("app._pdf_response", return_value=object()):
            await pdf_app.text_to_pdf(
                text="English paragraph\nفقرة عربية",
                alignment="center",
                heading_overrides="{}",
                inline_styles="[]",
                x_pdf_router_token="test-token",
            )
        self.assertEqual(renderer.call_args.kwargs["alignment"], "center")

    async def test_text_to_word_route_passes_selected_alignment_to_renderer(self):
        with patch("app._auth"), patch("app._text_to_docx", return_value=b"PK-test") as renderer, patch("app._pdf_response", return_value=object()):
            await pdf_app.text_to_word(
                text="English paragraph\nفقرة عربية",
                alignment="left",
                heading_overrides="{}",
                inline_styles="[]",
                x_pdf_router_token="test-token",
            )
        self.assertEqual(renderer.call_args.kwargs["alignment"], "left")


class PdfRouterProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_pdfbear_is_used_as_ocr_fallback_when_configured(self):
        with patch.dict(os.environ, {"PDFBEAR_API_KEY": "test-key"}, clear=True):
            with patch("app._pdfbear_call", new=AsyncMock(return_value=b"%PDF-test")) as provider:
                source = sample_pdf()
                result = await _run_remote("ocr", "scan.pdf", source)
                self.assertEqual(result, b"%PDF-test")
                provider.assert_awaited_once_with("scan-to-pdfa", "scan.pdf", source)


    async def test_stirling_ocr_is_preferred_over_pdfbear(self):
        with patch.dict(os.environ, {"PDFBEAR_API_KEY": "test-key"}, clear=True):
            with patch("app._urls", return_value=["https://stirling.example"]):
                with patch("app._post_provider", new=AsyncMock(return_value=b"%PDF-stirling")) as stirling:
                    with patch("app._pdfbear_call", new=AsyncMock(return_value=b"%PDF-bear")) as pdfbear:
                        source = sample_pdf()
                        result = await _run_remote("ocr", "scan.pdf", source)
                        self.assertEqual(result, b"%PDF-stirling")
                        stirling.assert_awaited_once()
                        pdfbear.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
