"""Unit tests for per-page PDF classification (OCR-01)."""

from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pymupdf
from PIL import Image

from app.contracts.document_ir import PageClassification, PageQuality
from app.ocr.classifier import ClassifierConfig, classify_document, classify_page


def _make_png_bytes(width: int, height: int, color: tuple[int, int, int] = (230, 230, 230)) -> bytes:
    img = Image.new("RGB", (width, height), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestOCR01Classifier(unittest.TestCase):
    def test_multipage_native_scanned_untrusted_ocr_mixed_and_blank(self) -> None:
        doc = pymupdf.open()

        p1 = doc.new_page(width=595, height=842)
        p1.insert_text((72, 100), "Ho va ten: Nguyen Tuan Vinh\nEmail: vinh@example.com", fontsize=12)

        p2 = doc.new_page(width=595, height=842)
        p2.insert_image(p2.rect, stream=_make_png_bytes(800, 1100))

        p3 = doc.new_page(width=595, height=842)
        p3.insert_image(p3.rect, stream=_make_png_bytes(800, 1100))
        p3.insert_text((72, 100), "Broken OCR text layer 0123456789", fontsize=12, render_mode=3)

        p4 = doc.new_page(width=595, height=842)
        p4.insert_text((72, 100), "Don xin viec - Dinh kem anh CCCD ben duoi:", fontsize=12)
        p4.insert_image(pymupdf.Rect(72, 140, 320, 300), stream=_make_png_bytes(400, 250))

        doc.new_page(width=595, height=842)

        results = classify_document(doc)
        self.assertEqual(len(results), 5)

        self.assertEqual(results[0].classification, PageClassification.NATIVE)
        self.assertFalse(results[0].has_untrusted_ocr_layer)
        self.assertEqual(results[0].quality, PageQuality.OK)

        self.assertEqual(results[1].classification, PageClassification.SCANNED_FLATTENED)
        self.assertFalse(results[1].has_untrusted_ocr_layer)
        self.assertEqual(results[1].metrics.qualifying_images, 1)

        self.assertEqual(results[2].classification, PageClassification.SCANNED_FLATTENED)
        self.assertTrue(results[2].has_untrusted_ocr_layer)
        self.assertGreater(results[2].metrics.invisible_chars, 0)
        self.assertEqual(results[2].metrics.visible_chars, 0)
        self.assertIn("UNTRUSTED_INVISIBLE_OCR_LAYER", results[2].warnings)

        self.assertEqual(results[3].classification, PageClassification.MIXED)
        self.assertEqual(results[3].metrics.qualifying_images, 1)
        self.assertGreater(results[3].metrics.visible_chars, 0)

        self.assertEqual(results[4].classification, PageClassification.SCANNED_FLATTENED)
        self.assertEqual(results[4].quality, PageQuality.NEEDS_ATTENTION)
        self.assertIn("EMPTY_PAGE_NO_TEXT_OR_IMAGE", results[4].warnings)

    def test_zero_opacity_text_flagged_as_untrusted_ocr(self) -> None:
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=_make_png_bytes(600, 800))
        page.insert_text((72, 120), "Invisible opacity zero text", fontsize=12, fill_opacity=0.0)

        res = classify_page(page)
        self.assertEqual(res.classification, PageClassification.SCANNED_FLATTENED)
        self.assertTrue(res.has_untrusted_ocr_layer)
        self.assertEqual(res.metrics.visible_chars, 0)
        self.assertGreater(res.metrics.invisible_chars, 0)

    def test_tiny_decorative_image_does_not_force_mixed(self) -> None:
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 100), "Native contract document with small logo icon", fontsize=12)
        page.insert_image(pymupdf.Rect(72, 40, 88, 56), stream=_make_png_bytes(16, 16))

        res = classify_page(page)
        self.assertEqual(res.classification, PageClassification.NATIVE)
        self.assertEqual(res.metrics.total_images, 1)
        self.assertEqual(res.metrics.qualifying_images, 0)

    def test_rotated_and_cropped_page_metadata_and_to_page_ir(self) -> None:
        doc = pymupdf.open()
        page = doc.new_page(width=612, height=792)
        page.insert_text((100, 150), "Rotated native PII text", fontsize=12)
        page.set_cropbox(pymupdf.Rect(50, 60, 562, 732))
        page.set_rotation(90)

        res = classify_page(page, page_number=1)
        self.assertEqual(res.classification, PageClassification.NATIVE)
        self.assertEqual(res.rotation_deg, 90)
        self.assertEqual(res.unrot_width, 512.0)
        self.assertEqual(res.unrot_height, 672.0)
        self.assertEqual(res.visual_width, 672.0)
        self.assertEqual(res.visual_height, 512.0)
        self.assertEqual(res.cropbox, [50.0, 60.0, 562.0, 732.0])
        self.assertEqual(res.mediabox, [0.0, 0.0, 612.0, 792.0])

        ir = res.to_page_ir()
        self.assertEqual(ir.classification, PageClassification.NATIVE)
        self.assertEqual(ir.visual_rect, [0.0, 0.0, 672.0, 512.0])

    def test_classify_document_from_file_path_and_custom_config(self) -> None:
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 100), "Sample document", fontsize=12)

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_path = Path(tmpdir) / "sample.pdf"
            doc.save(str(pdf_path))
            doc.close()

            results = classify_document(pdf_path, config=ClassifierConfig(min_visible_chars=1))
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].classification, PageClassification.NATIVE)
            self.assertEqual(results[0].to_dict()["classification"], "NATIVE")

    def test_vector_only_page_distinguished_from_blank_page(self) -> None:
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.draw_rect(pymupdf.Rect(72, 100, 300, 180), color=(0, 0, 0), width=1.5)

        res = classify_page(page)
        self.assertEqual(res.classification, PageClassification.SCANNED_FLATTENED)
        self.assertEqual(res.quality, PageQuality.NEEDS_ATTENTION)
        self.assertEqual(res.metrics.vector_drawings, 1)
        self.assertIn("VECTOR_ONLY_NO_SELECTABLE_TEXT", res.warnings)
        self.assertNotIn("EMPTY_PAGE_NO_TEXT_OR_IMAGE", res.warnings)

    def test_rotated_90_and_270_images_clipped_in_unrotated_cropbox_frame(self) -> None:
        for rot in (90, 270):
            doc = pymupdf.open()
            mixed_page = doc.new_page(width=600, height=800)
            mixed_page.insert_text((80, 100), "Rotated mixed text", fontsize=12)
            # Placed in MediaBox y=580..720 -> unrotated CropBox y=520..660 (> visual_height=500).
            mixed_page.insert_image(pymupdf.Rect(350, 580, 530, 720), stream=_make_png_bytes(200, 200))
            mixed_page.set_cropbox(pymupdf.Rect(50, 60, 550, 740))
            mixed_page.set_rotation(rot)

            scan_page = doc.new_page(width=600, height=800)
            scan_page.insert_image(pymupdf.Rect(0, 0, 600, 800), stream=_make_png_bytes(600, 800))
            scan_page.set_rotation(rot)

            results = classify_document(doc)
            self.assertEqual(results[0].classification, PageClassification.MIXED)
            self.assertEqual(results[0].metrics.qualifying_images, 1)
            self.assertGreater(results[0].metrics.image_coverage_ratio, 0.05)

            self.assertEqual(results[1].classification, PageClassification.SCANNED_FLATTENED)
            self.assertEqual(results[1].metrics.qualifying_images, 1)
            self.assertAlmostEqual(results[1].metrics.image_coverage_ratio, 1.0, places=4)

    def test_app_ocr_package_lazy_import_keeps_pymupdf_out_of_sys_modules(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        probe = (
            "import ast, pathlib, sys; "
            "tree = ast.parse(pathlib.Path('app/ocr/__init__.py').read_text(encoding='utf-8')); "
            "imports = [ast.dump(n) for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) "
            "and ('pymupdf' in ast.dump(n) or 'fitz' in ast.dump(n))]; "
            "assert not imports, imports; "
            "import app.ocr; "
            "assert 'pymupdf' not in sys.modules and 'fitz' not in sys.modules; "
            "assert hasattr(app.ocr, 'classify_page')"
        )
        proc = subprocess.run([sys.executable, "-c", probe], cwd=str(repo_root), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
