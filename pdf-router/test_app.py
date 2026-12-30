import io
import unittest
from unittest.mock import AsyncMock, patch
import os

from docx import Document
from PIL import Image
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from app import (
    _compress, _extract_text, _images_to_pdf, _merge, _split,
    _text_to_docx, _text_to_pdf, _run_remote, _line_is_rtl,
)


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

    def test_arabic_text_to_pdf_generates_a_valid_pdf(self):
        result = _text_to_pdf("اختبار تحويل النص العربي إلى PDF")
        self.assertEqual(len(PdfReader(io.BytesIO(result)).pages), 1)

    def test_text_to_word_creates_docx_and_recognizes_headings(self):
        result = _text_to_docx("# Main heading\nBody text", "Arial", 12)
        document = Document(io.BytesIO(result))
        self.assertEqual(document.paragraphs[0].style.name, "Heading 1")
        self.assertEqual(document.paragraphs[1].text, "Body text")


    def test_arabic_word_is_right_aligned_and_compact(self):
        source = "خطوات كتابة تقرير مختبر مثالي\\n\\n1. صفحة العنوان\\n- عنوان التجربة.\\n- اسمك."
        result = _text_to_docx(source, "Arial", 12)
        document = Document(io.BytesIO(result))
        self.assertEqual(document.paragraphs[0].style.name, "Title")
        self.assertEqual(document.paragraphs[0].alignment, 2)
        self.assertEqual(document.paragraphs[1].alignment, 2)
        self.assertLessEqual(document.paragraphs[1].paragraph_format.space_after.pt, 3)
        self.assertAlmostEqual(document.sections[0].top_margin.cm, 1.8, places=1)
        self.assertEqual(document.paragraphs[2].style.name, "List Bullet")


    def test_english_title_remains_left_aligned(self):
        document = Document(io.BytesIO(_text_to_docx("English title\nArabic body")))
        self.assertEqual(document.paragraphs[0].alignment, 0)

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
