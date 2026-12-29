import io
import unittest

import fitz
from PIL import Image
from pypdf import PdfReader, PdfWriter

from app import _compress, _extract_text, _images_to_pdf, _merge, _split, _text_to_pdf


def sample_pdf(text="sample"):
    output = io.BytesIO()
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    page.extract_text = lambda: text
    writer.add_metadata({"/Title": text})
    writer.write(output)
    return output.getvalue()


class PdfRouterUnitTests(unittest.TestCase):
    def test_merge_and_split_preserve_page_count(self):
        merged = _merge([sample_pdf("one"), sample_pdf("two")])
        self.assertEqual(len(PdfReader(io.BytesIO(merged)).pages), 2)
        split = _split(merged, 2, 2)
        self.assertEqual(len(PdfReader(io.BytesIO(split)).pages), 1)

    def test_compress_returns_valid_pdf(self):
        result = _compress(sample_pdf())
        self.assertGreaterEqual(len(PdfReader(io.BytesIO(result)).pages), 1)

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


if __name__ == "__main__":
    unittest.main()
