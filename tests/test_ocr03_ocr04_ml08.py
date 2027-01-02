"""Comprehensive unit and integration tests for OCR-03, OCR-04, OCR-07, and ML-08."""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from unittest import mock

import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFont

try:
    import cv2  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional in minimal CI environments
    cv2 = None  # type: ignore[assignment]

from app.contracts.document_ir import CanonicalEntity, PageQuality, TokenIR
from app.contracts.geometry import (
    VisualRect,
    ocr_bbox_to_visual_rect,
    pdf_user_to_unrot_rect,
    unrot_to_pdf_user_rect,
    visual_to_unrot_rect,
)
from app.contracts.ml_service import DetectedSpanDTO
from app.ocr.region_mapper import map_entities_to_regions
from app.ocr.scanned_extractor import (
    deskew_image,
    estimate_skew_angle,
    extract_scanned_page,
)
from app.ocr.tesseract_engine import OcrEngineResult, OcrWord, TesseractOcrEngine

REPO_ROOT = Path(__file__).resolve().parents[1]
GOLD_SUITE_DIR = REPO_ROOT / "evaluation" / "gold_suite"


def _resolve_tessdata_dir(*, require_vie: bool = False) -> Optional[str]:
    candidates: List[Path] = []
    env_dir = os.environ.get("TESSDATA_PREFIX")
    if env_dir:
        candidates.append(Path(env_dir))
    for fixed in (
        Path(r"C:\Program Files\Tesseract-OCR\tessdata"),
        Path("/usr/share/tesseract-ocr/5/tessdata"),
        Path("/usr/share/tesseract-ocr/4.00/tessdata"),
        Path("/usr/share/tessdata"),
    ):
        candidates.append(fixed)
    for cand in candidates:
        if cand.is_dir():
            if not require_vie or (cand / "vie.traineddata").is_file():
                return str(cand)
    return None


def _has_tesseract_runtime(*, require_vie: bool = False) -> Tuple[bool, Optional[str]]:
    has_bin = bool(shutil.which("tesseract") or Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe").is_file())
    if not has_bin:
        return False, None
    tdir = _resolve_tessdata_dir(require_vie=require_vie)
    if require_vie and tdir is None:
        return False, None
    return True, tdir


def _load_unicode_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        Path(r"C:\Windows\Fonts\arial.ttf"),
        Path(r"C:\Windows\Fonts\segoeui.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
    ]
    for path in candidates:
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.replace("Đ", "D").replace("đ", "d"))
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _render_skewed_rotated_page(
    *,
    unrot_width: float,
    unrot_height: float,
    rotation_deg: int,
    skew_deg: float,
    lines: List[Tuple[float, float, str]],
    target_words: List[str],
    dpi: float = 300.0,
    cropbox: Optional[Tuple[float, float, float, float]] = None,
) -> Tuple[pymupdf.Document, pymupdf.Page, Dict[str, Tuple[float, float, float, float]]]:
    """Create a synthetic rotated+skewed scanned PDF and compute exact visual GT boxes."""
    vis_w = unrot_height if rotation_deg in (90, 270) else unrot_width
    vis_h = unrot_width if rotation_deg in (90, 270) else unrot_height
    scale = dpi / 72.0

    src_doc = pymupdf.open()
    src_page = src_doc.new_page(width=vis_w, height=vis_h)
    for x, y, text in lines:
        src_page.insert_text((x, y), text, fontsize=18)

    search_rects = {word: src_page.search_for(word)[0] for word in target_words}
    pix = src_page.get_pixmap(dpi=int(dpi), alpha=False)
    img_rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    img_bgr = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR)
    src_doc.close()

    h, w = img_bgr.shape[:2]
    m_apply = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), skew_deg, 1.0)
    skewed_vis_bgr = cv2.warpAffine(
        img_bgr,
        m_apply,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )

    gt_boxes: Dict[str, Tuple[float, float, float, float]] = {}
    for word, sr in search_rects.items():
        sx0 = max(0, int(sr.x0 * scale))
        sy0 = max(0, int(sr.y0 * scale))
        sx1 = min(w, int(sr.x1 * scale) + 1)
        sy1 = min(h, int(sr.y1 * scale) + 1)
        sub = cv2.cvtColor(img_bgr[sy0:sy1, sx0:sx1], cv2.COLOR_BGR2GRAY)
        ys, xs = np.where(sub < 128)
        ink_corners = [
            (sx0 + int(xs.min()), sy0 + int(ys.min())),
            (sx0 + int(xs.max()) + 1, sy0 + int(ys.min())),
            (sx0 + int(xs.max()) + 1, sy0 + int(ys.max()) + 1),
            (sx0 + int(xs.min()), sy0 + int(ys.max()) + 1),
        ]
        warped_pts_pt = [
            (
                (m_apply[0, 0] * px + m_apply[0, 1] * py + m_apply[0, 2]) / scale,
                (m_apply[1, 0] * px + m_apply[1, 1] * py + m_apply[1, 2]) / scale,
            )
            for px, py in ink_corners
        ]
        gt_boxes[word] = (
            min(pt[0] for pt in warped_pts_pt),
            min(pt[1] for pt in warped_pts_pt),
            max(pt[0] for pt in warped_pts_pt),
            max(pt[1] for pt in warped_pts_pt),
        )

    if rotation_deg == 0:
        unrot_bgr = skewed_vis_bgr
    elif rotation_deg == 90:
        unrot_bgr = cv2.rotate(skewed_vis_bgr, cv2.ROTATE_90_COUNTERCLOCKWISE)
    elif rotation_deg == 180:
        unrot_bgr = cv2.rotate(skewed_vis_bgr, cv2.ROTATE_180)
    elif rotation_deg == 270:
        unrot_bgr = cv2.rotate(skewed_vis_bgr, cv2.ROTATE_90_CLOCKWISE)
    else:
        raise ValueError(f"Unsupported rotation_deg={rotation_deg}")

    ok, png_buf = cv2.imencode(".png", unrot_bgr)
    if not ok:
        raise RuntimeError("Failed to encode synthetic scanned page PNG.")

    out_doc = pymupdf.open()
    if cropbox is None:
        out_page = out_doc.new_page(width=unrot_width, height=unrot_height)
        out_page.insert_image(out_page.rect, stream=png_buf.tobytes())
    else:
        out_page = out_doc.new_page(width=cropbox[2] + 50.0, height=cropbox[3] + 60.0)
        rect = pymupdf.Rect(*cropbox)
        out_page.insert_image(rect, stream=png_buf.tobytes())
        out_page.set_cropbox(rect)
    out_page.set_rotation(rotation_deg)
    return out_doc, out_page, gt_boxes


class TestOCR04TesseractEngine(unittest.TestCase):
    """Tests for TesseractOcrEngine isolation, multilingual OCR, and failure statuses."""

    def test_ast_and_runtime_free_of_pymupdf_and_fitz(self) -> None:
        engine_path = REPO_ROOT / "app" / "ocr" / "tesseract_engine.py"
        source = engine_path.read_text(encoding="utf-8")
        tree = ast.parse(source)

        forbidden: List[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if "pymupdf" in alias.name.lower() or "fitz" in alias.name.lower() or alias.name == "cv2":
                        forbidden.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if "pymupdf" in mod.lower() or "fitz" in mod.lower() or mod.split(".")[0] == "cv2":
                    forbidden.append(mod)
        self.assertEqual(forbidden, [])

        probe = (
            "import sys; "
            "import app.ocr.tesseract_engine; "
            "assert 'pymupdf' not in sys.modules and 'fitz' not in sys.modules and 'cv2' not in sys.modules"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_real_vietnamese_and_english_ocr_with_staged_tessdata(self) -> None:
        ready, tessdata_dir = _has_tesseract_runtime(require_vie=True)
        if not ready or tessdata_dir is None:
            self.skipTest("Tesseract binary or vie.traineddata not installed in environment.")

        font = _load_unicode_font(40)
        pil_img = Image.new("RGBA", (1800, 420), (255, 255, 255, 255))
        draw = ImageDraw.Draw(pil_img)
        draw.text((60, 50), "Họ và tên: Nguyễn Văn Hùng", fill=(0, 0, 0, 255), font=font)
        draw.text((60, 140), "Địa chỉ: 128 Nguyễn Thị Minh Khai, TP. Hồ Chí Minh", fill=(0, 0, 0, 255), font=font)
        draw.text((60, 230), "Email: john.doe@example.com | Date: January 15, 2026", fill=(0, 0, 0, 255), font=font)

        engine = TesseractOcrEngine(lang="vie+eng", tessdata_dir=tessdata_dir, timeout_sec=30.0)
        res_pil = engine.recognize_image(pil_img)
        self.assertEqual(res_pil.status, "OK", msg=res_pil.error_message)
        self.assertGreater(len(res_pil.words), 15)
        self.assertGreater(res_pil.mean_confidence, 0.75)
        self.assertEqual(res_pil.warnings, [])
        self.assertIsNone(res_pil.error_message)

        joined = " ".join(w.text for w in res_pil.words)
        for expected in ("Nguyễn", "Hùng", "Minh", "Chí", "john.doe@example.com", "January", "2026"):
            self.assertIn(expected, joined)

        for word in res_pil.words:
            x0, y0, x1, y1 = word.bbox
            self.assertGreaterEqual(x0, 0.0)
            self.assertGreaterEqual(y0, 0.0)
            self.assertLessEqual(x0, x1)
            self.assertLessEqual(y0, y1)
            self.assertGreaterEqual(word.confidence, 0.0)
            self.assertLessEqual(word.confidence, 1.0)

        # Verify numpy ndarray (including BGRA -> white compositing) and file-path inputs behave cleanly
        rgb_arr = np.array(pil_img.convert("RGB"))
        bgr = np.ascontiguousarray(rgb_arr[:, :, ::-1])
        res_arr = engine.recognize_image(bgr)
        self.assertEqual(res_arr.status, "OK")
        self.assertGreater(len(res_arr.words), 15)

        bgra = np.zeros((bgr.shape[0], bgr.shape[1], 4), dtype=np.uint8)
        bgra[:, :, :3] = bgr
        bgra[:, :, 3] = 255
        res_bgra = engine.recognize_image(bgra)
        self.assertEqual(res_bgra.status, "OK")
        self.assertGreater(len(res_bgra.words), 15)

        with tempfile.TemporaryDirectory() as tmpdir:
            png_path = Path(tmpdir) / "sample.png"
            pil_img.convert("RGB").save(png_path, format="PNG")
            res_path = engine.recognize_image(png_path)
            self.assertEqual(res_path.status, "OK")
            self.assertIn("john.doe@example.com", " ".join(w.text for w in res_path.words))

        serialized = res_pil.to_dict()
        self.assertEqual(serialized["status"], "OK")
        self.assertEqual(len(serialized["words"]), len(res_pil.words))

    def test_blank_image_returns_empty_status(self) -> None:
        ready, tessdata_dir = _has_tesseract_runtime(require_vie=True)
        if not ready:
            self.skipTest("Tesseract binary or vie.traineddata not installed in environment.")
        engine = TesseractOcrEngine(lang="vie+eng", tessdata_dir=tessdata_dir, timeout_sec=30.0)
        blank = np.full((600, 500, 3), 255, dtype=np.uint8)

        res = engine.recognize_image(blank)
        self.assertEqual(res.status, "EMPTY")
        self.assertEqual(res.words, [])
        self.assertEqual(res.mean_confidence, 0.0)
        self.assertIn("EMPTY_IMAGE_PAGE", res.warnings)

    def test_missing_binary_returns_error_status(self) -> None:
        blank = np.full((200, 200, 3), 255, dtype=np.uint8)
        missing_engine = TesseractOcrEngine(tesseract_cmd=r"C:\nonexistent\tesseract_missing.exe")
        res = missing_engine.recognize_image(blank)
        self.assertEqual(res.status, "ERROR")
        self.assertEqual(res.words, [])
        self.assertEqual(res.mean_confidence, 0.0)
        self.assertIn("OCR_ENGINE_ERROR", res.warnings)
        self.assertIsNotNone(res.error_message)

        with (
            mock.patch("app.ocr.tesseract_engine.shutil.which", return_value=None),
            mock.patch("app.ocr.tesseract_engine._find_windows_tesseract_candidates", return_value=[]),
        ):
            no_path_engine = TesseractOcrEngine()
            res_no_path = no_path_engine.recognize_image(blank)
            self.assertEqual(res_no_path.status, "ERROR")
            self.assertIn("OCR_ENGINE_ERROR", res_no_path.warnings)

    def test_timeout_returns_timeout_status(self) -> None:
        ready, tessdata_dir = _has_tesseract_runtime(require_vie=True)
        pil_probe = Image.new("RGB", (800, 800), (255, 255, 255))
        draw = ImageDraw.Draw(pil_probe)
        draw.text((50, 200), "TIMEOUT PROBE TEXT", fill=(0, 0, 0), font=_load_unicode_font(36))
        img = np.ascontiguousarray(np.array(pil_probe)[:, :, ::-1])

        engine = TesseractOcrEngine(lang="vie+eng", tessdata_dir=tessdata_dir, timeout_sec=10.0)
        with mock.patch("app.ocr.tesseract_engine._resolve_tesseract_cmd", return_value="tesseract"):
            engine.tesseract_cmd = engine.tesseract_cmd or "tesseract"
            with mock.patch(
                "app.ocr.tesseract_engine.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd=["tesseract"], timeout=0.01),
            ):
                res_mock = engine.recognize_image(img, timeout_sec=0.01)
        self.assertEqual(res_mock.status, "TIMEOUT")
        self.assertEqual(res_mock.words, [])
        self.assertEqual(res_mock.mean_confidence, 0.0)
        self.assertEqual(res_mock.warnings, ["OCR_TIMEOUT"])

        if ready:
            # Real subprocess timeout probe (1 ms is shorter than tesseract process startup)
            res_real = engine.recognize_image(img, timeout_sec=0.001)
            self.assertEqual(res_real.status, "TIMEOUT")
            self.assertEqual(res_real.warnings, ["OCR_TIMEOUT"])

    def test_timeout_validation_decompression_bomb_and_pii_safe_error_messages(self) -> None:
        sample = np.full((64, 64, 3), 255, dtype=np.uint8)

        # 1. Non-finite / non-positive / boolean timeout_sec rejected in both __init__ and recognize_image
        for bad_timeout in (0.0, -2.5, float("inf"), float("-inf"), float("nan"), False, True):
            with self.subTest(init_timeout=bad_timeout):
                with self.assertRaises(ValueError):
                    TesseractOcrEngine(timeout_sec=bad_timeout)  # type: ignore[arg-type]

        engine = TesseractOcrEngine(tesseract_cmd="tesseract", timeout_sec=10.0)
        engine.tesseract_cmd = "tesseract"
        for bad_timeout in (0.0, -1.0, float("inf"), float("-inf"), float("nan"), False, True):
            with self.subTest(call_timeout=bad_timeout):
                with self.assertRaises(ValueError):
                    engine.recognize_image(sample, timeout_sec=bad_timeout)  # type: ignore[arg-type]

        # 2. Image.DecompressionBombError caught cleanly and returns status="ERROR" without leaking details
        sensitive_name = "HopDong_NguyenVanAn_1992.png"
        with tempfile.TemporaryDirectory() as tmpdir:
            bomb_path = Path(tmpdir) / sensitive_name
            Image.new("RGB", (32, 32), (255, 255, 255)).save(bomb_path, format="PNG")
            old_max = Image.MAX_IMAGE_PIXELS
            Image.MAX_IMAGE_PIXELS = 100  # 32*32 = 1024 > 2 * 100 -> raises Image.DecompressionBombError
            try:
                bomb_res = engine.recognize_image(bomb_path)
            finally:
                Image.MAX_IMAGE_PIXELS = old_max

        self.assertEqual(bomb_res.status, "ERROR")
        self.assertEqual(bomb_res.words, [])
        self.assertEqual(bomb_res.warnings, ["OCR_ENGINE_ERROR"])
        self.assertEqual(
            bomb_res.error_message,
            "OCR image preparation or execution failed: DecompressionBombError",
        )
        self.assertNotIn("HopDong", json.dumps(bomb_res.to_dict()))
        self.assertNotIn("NguyenVanAn", json.dumps(bomb_res.to_dict()))

        # 3. Missing path with sensitive PII filename never leaks into error_message or to_dict()
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_pii_path = Path(tmpdir) / sensitive_name
            missing_res = engine.recognize_image(missing_pii_path)

        self.assertEqual(missing_res.status, "ERROR")
        self.assertEqual(missing_res.warnings, ["OCR_ENGINE_ERROR"])
        self.assertEqual(
            missing_res.error_message,
            "OCR image preparation or execution failed: FileNotFoundError",
        )
        serialized_missing = json.dumps(missing_res.to_dict())
        self.assertNotIn(sensitive_name, serialized_missing)
        self.assertNotIn("NguyenVanAn", serialized_missing)
        self.assertNotIn("1992", serialized_missing)

        # 4. TimeoutExpired and non-zero proc.returncode never echo argv, paths, or raw stderr PII
        with mock.patch(
            "app.ocr.tesseract_engine.subprocess.run",
            side_effect=subprocess.TimeoutExpired(
                cmd=["tesseract", f"/tmp/{sensitive_name}"],
                timeout=0.25,
            ),
        ):
            to_res = engine.recognize_image(sample, timeout_sec=0.25)
        self.assertEqual(to_res.status, "TIMEOUT")
        self.assertEqual(to_res.error_message, "Tesseract OCR timed out after 0.250s.")
        self.assertNotIn("NguyenVanAn", json.dumps(to_res.to_dict()))

        fake_proc = subprocess.CompletedProcess(
            args=["tesseract", f"/tmp/{sensitive_name}"],
            returncode=2,
            stdout=b"",
            stderr=f"Error reading {sensitive_name}: Nguyen Van An 079099001234".encode("utf-8"),
        )
        with mock.patch("app.ocr.tesseract_engine.subprocess.run", return_value=fake_proc):
            nz_res = engine.recognize_image(sample)
        self.assertEqual(nz_res.status, "ERROR")
        self.assertEqual(nz_res.error_message, "Tesseract exited with return code 2.")
        self.assertNotIn("Nguyen", json.dumps(nz_res.to_dict()))
        self.assertNotIn("079099001234", json.dumps(nz_res.to_dict()))


class TestOCR03OCR07ScannedExtractor(unittest.TestCase):
    """Tests for skew estimation, deskewing, coordinate round-trips, and gold scanned PDFs."""

    @unittest.skipIf(cv2 is None, "opencv-python-headless not installed in environment.")
    def test_estimate_skew_angle_and_deskew_sign_consistency(self) -> None:
        base = np.full((1200, 900), 255, dtype=np.uint8)
        for row in range(120, 1020, 65):
            cv2.putText(
                base,
                f"CONFIDENTIAL LINE {row} DOCUMENT RECORD",
                (80, row),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.85,
                0,
                2,
            )

        h, w = base.shape
        center = (w * 0.5, h * 0.5)
        anchor_px = (300.0, 400.0)

        for applied_skew in (3.5, -3.5):
            with self.subTest(applied_skew=applied_skew):
                m_apply = cv2.getRotationMatrix2D(center, applied_skew, 1.0)
                skewed = cv2.warpAffine(base, m_apply, (w, h), borderValue=255)

                est = estimate_skew_angle(skewed)
                self.assertAlmostEqual(est, applied_skew, delta=0.2)

                deskewed, m_cv = deskew_image(skewed, est)
                self.assertEqual(m_cv.shape, (2, 3))
                residual = estimate_skew_angle(deskewed)
                self.assertLessEqual(abs(residual), 0.25)

                # Verify forward matrix m_cv maps skewed pixel to horizontal deskewed pixel
                sx = m_apply[0, 0] * anchor_px[0] + m_apply[0, 1] * anchor_px[1] + m_apply[0, 2]
                sy = m_apply[1, 0] * anchor_px[0] + m_apply[1, 1] * anchor_px[1] + m_apply[1, 2]
                dx = m_cv[0, 0] * sx + m_cv[0, 1] * sy + m_cv[0, 2]
                dy = m_cv[1, 0] * sx + m_cv[1, 1] * sy + m_cv[1, 2]
                self.assertGreaterEqual(dx, 0.0)
                self.assertGreaterEqual(dy, 0.0)
                self.assertLess(dx, float(deskewed.shape[1]))
                self.assertLess(dy, float(deskewed.shape[0]))

        # Edge cases: blank, tiny, deadband identity
        self.assertEqual(estimate_skew_angle(np.full((200, 200), 255, dtype=np.uint8)), 0.0)
        self.assertEqual(estimate_skew_angle(np.full((5, 5), 128, dtype=np.uint8)), 0.0)
        copy_img, m_ident = deskew_image(base, 0.04)
        self.assertEqual(copy_img.shape, base.shape)
        np.testing.assert_allclose(m_ident, np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]))

    @unittest.skipIf(cv2 is None, "opencv-python-headless not installed in environment.")
    def test_synthetic_skewed_and_rotated_scanned_pages_roundtrip_accuracy(self) -> None:
        ready, tessdata_dir = _has_tesseract_runtime(require_vie=True)
        if not ready:
            self.skipTest("Tesseract binary or vie.traineddata not installed in environment.")
        engine = TesseractOcrEngine(lang="vie+eng", tessdata_dir=tessdata_dir, timeout_sec=30.0)
        lines = [
            (80.0, 120.0, "CONFIDENTIAL RECORD ALPHA"),
            (80.0, 170.0, "EMAIL alice.smith@example.com"),
            (80.0, 220.0, "ADDRESS 500 YALE AVENUE"),
            (80.0, 270.0, "ARCHIVED DOCUMENT NUMBER 90210"),
        ]
        target_words = ["CONFIDENTIAL", "RECORD", "ALPHA", "EMAIL", "ADDRESS", "YALE", "AVENUE"]

        for rot in (0, 90, 180, 270):
            for skew_deg in (3.5, -3.5):
                with self.subTest(rot=rot, skew=skew_deg):
                    doc, page, gt_boxes = _render_skewed_rotated_page(
                        unrot_width=595.0,
                        unrot_height=842.0,
                        rotation_deg=rot,
                        skew_deg=skew_deg,
                        lines=lines,
                        target_words=target_words,
                        dpi=300.0,
                    )
                    try:
                        res = extract_scanned_page(page, engine=engine, dpi=300.0)
                    finally:
                        doc.close()

                    self.assertEqual(res.ocr_status, "OK")
                    self.assertEqual(res.quality, PageQuality.OK)
                    self.assertAlmostEqual(res.skew_angle_deg, skew_deg, delta=0.25)
                    self.assertEqual(res.transforms.rotation_deg, rot)

                    token_by_text = {t.text: t for t in res.tokens}
                    for word in target_words:
                        self.assertIn(word, token_by_text, f"Missing OCR word {word} for rot={rot}, skew={skew_deg}")
                        got_box = token_by_text[word].visual_bbox
                        gt_box = gt_boxes[word]
                        for got_val, gt_val in zip(got_box, gt_box):
                            self.assertLessEqual(
                                abs(got_val - gt_val),
                                1.5,
                                f"Round-trip error > 1.5 pt for {word} (rot={rot}, skew={skew_deg}): {got_box} vs {gt_box}",
                            )

        # Also verify non-zero CropBox + rotation + max_image_dim downscaling
        doc, page, gt_boxes = _render_skewed_rotated_page(
            unrot_width=512.0,
            unrot_height=672.0,
            rotation_deg=270,
            skew_deg=3.5,
            lines=lines,
            target_words=["CONFIDENTIAL", "ADDRESS", "AVENUE"],
            dpi=300.0,
            cropbox=(50.0, 60.0, 562.0, 732.0),
        )
        try:
            res_cropped = extract_scanned_page(page, engine=engine, dpi=300.0, max_image_dim=2000)
        finally:
            doc.close()

        self.assertLess(res_cropped.effective_dpi, 300.0)
        self.assertLessEqual(max(res_cropped.rendered_width, res_cropped.rendered_height), 2000)
        token_by_text = {t.text: t for t in res_cropped.tokens}
        for word, gt_box in gt_boxes.items():
            got_box = token_by_text[word].visual_bbox
            for got_val, gt_val in zip(got_box, gt_box):
                self.assertLessEqual(abs(got_val - gt_val), 1.5)

    def test_extract_scanned_page_quality_and_failure_statuses(self) -> None:
        ready, tessdata_dir = _has_tesseract_runtime(require_vie=True)
        doc = pymupdf.open()
        blank_page = doc.new_page(width=595.0, height=842.0)

        if ready:
            engine = TesseractOcrEngine(lang="vie+eng", tessdata_dir=tessdata_dir, timeout_sec=30.0)
            res_empty = extract_scanned_page(blank_page, engine=engine, dpi=150.0)
            self.assertEqual(res_empty.ocr_status, "EMPTY")
            self.assertEqual(res_empty.quality, PageQuality.NEEDS_ATTENTION)
            self.assertIn("EMPTY_IMAGE_PAGE", res_empty.warnings)
            self.assertEqual(res_empty.tokens, [])

        # Mock EMPTY -> NEEDS_ATTENTION + EMPTY_IMAGE_PAGE (CI offline coverage)
        empty_engine = mock.Mock(spec=TesseractOcrEngine)
        empty_engine.recognize_image.return_value = OcrEngineResult(
            words=[],
            status="EMPTY",
            mean_confidence=0.0,
            warnings=["EMPTY_IMAGE_PAGE"],
        )
        res_empty_mock = extract_scanned_page(blank_page, engine=empty_engine, dpi=150.0)
        self.assertEqual(res_empty_mock.quality, PageQuality.NEEDS_ATTENTION)
        self.assertIn("EMPTY_IMAGE_PAGE", res_empty_mock.warnings)

        # Mock low confidence -> NEEDS_ATTENTION + LOW_OCR_CONFIDENCE
        low_conf_engine = mock.Mock(spec=TesseractOcrEngine)
        low_conf_engine.recognize_image.return_value = OcrEngineResult(
            words=[OcrWord(text="blurry", bbox=(100.0, 100.0, 220.0, 130.0), confidence=0.42)],
            status="OK",
            mean_confidence=0.42,
        )
        res_low = extract_scanned_page(blank_page, engine=low_conf_engine, dpi=150.0, low_conf_threshold=0.6)
        self.assertEqual(res_low.quality, PageQuality.NEEDS_ATTENTION)
        self.assertIn("LOW_OCR_CONFIDENCE", res_low.warnings)
        self.assertEqual(len(res_low.tokens), 1)
        expected_rect = ocr_bbox_to_visual_rect((100.0, 100.0, 220.0, 130.0), res_low.transforms, clamp=True)
        self.assertEqual(res_low.tokens[0].visual_bbox, list(expected_rect.as_tuple()))

        # Mock TIMEOUT -> FAILED
        timeout_engine = mock.Mock(spec=TesseractOcrEngine)
        timeout_engine.recognize_image.return_value = OcrEngineResult(
            words=[],
            status="TIMEOUT",
            mean_confidence=0.0,
            warnings=["OCR_TIMEOUT"],
        )
        res_timeout = extract_scanned_page(blank_page, engine=timeout_engine, dpi=150.0)
        self.assertEqual(res_timeout.quality, PageQuality.FAILED)
        self.assertIn("OCR_TIMEOUT", res_timeout.warnings)
        self.assertEqual(res_timeout.tokens, [])
        doc.close()

    def test_real_gold_suite_scanned_pages_vn_and_en(self) -> None:
        ready, tessdata_dir = _has_tesseract_runtime(require_vie=True)
        if not ready:
            self.skipTest("Tesseract binary or vie.traineddata not installed in environment.")
        engine = TesseractOcrEngine(lang="vie+eng", tessdata_dir=tessdata_dir, timeout_sec=30.0)

        doc_ids = [f"GOLD-SCAN-VN-0{i}" for i in range(1, 7)] + [f"GOLD-SCAN-EN-0{i}" for i in range(1, 7)]
        for doc_id in doc_ids:
            with self.subTest(doc_id=doc_id):
                pdf_path = GOLD_SUITE_DIR / "pdfs" / f"{doc_id}.pdf"
                annot_path = GOLD_SUITE_DIR / "annotations" / f"{doc_id}.json"
                annot = json.loads(annot_path.read_text(encoding="utf-8"))

                doc = pymupdf.open(str(pdf_path))
                try:
                    res = extract_scanned_page(doc[0], engine=engine, dpi=300.0)
                finally:
                    doc.close()

                self.assertEqual(res.ocr_status, "OK")
                self.assertEqual(res.quality, PageQuality.OK)
                self.assertGreaterEqual(res.mean_ocr_confidence, 0.85)
                self.assertGreater(len(res.tokens), 40)
                self.assertGreater(abs(res.skew_angle_deg), 0.3)

                vis_w = res.transforms.visual_width
                vis_h = res.transforms.visual_height
                for tok in res.tokens:
                    x0, y0, x1, y1 = tok.visual_bbox
                    self.assertGreaterEqual(x0, 0.0)
                    self.assertGreaterEqual(y0, 0.0)
                    self.assertLessEqual(x1, vis_w)
                    self.assertLessEqual(y1, vis_h)
                    self.assertLessEqual(x0, x1)
                    self.assertLessEqual(y0, y1)

                # Every ground-truth entity box must be intersected by extracted OCR token boxes
                coverages: List[float] = []
                for ent in annot["entities"]:
                    for gt_b in ent["bounding_boxes"]:
                        gt_rect = VisualRect(gt_b["x0"], gt_b["y0"], gt_b["x1"], gt_b["y1"])
                        overlapping = [
                            VisualRect(*t.visual_bbox)
                            for t in res.tokens
                            if VisualRect(*t.visual_bbox).intersects(gt_rect)
                        ]
                        self.assertGreater(
                            len(overlapping),
                            0,
                            f"No OCR token overlapped GT box in {doc_id} for {ent['entity_id']} ({ent['text']})",
                        )
                        ux0 = min(r.x0 for r in overlapping)
                        uy0 = min(r.y0 for r in overlapping)
                        ux1 = max(r.x1 for r in overlapping)
                        uy1 = max(r.y1 for r in overlapping)
                        inter = max(0.0, min(gt_rect.x1, ux1) - max(gt_rect.x0, ux0)) * max(
                            0.0, min(gt_rect.y1, uy1) - max(gt_rect.y0, uy0)
                        )
                        coverages.append(inter / (gt_rect.width * gt_rect.height))

                self.assertGreaterEqual(sum(coverages) / len(coverages), 0.65)

                ocr_ascii_norm = _strip_accents(" ".join(t.text for t in res.tokens)).lower()
                text_hits = sum(
                    1 for ent in annot["entities"] if _strip_accents(ent["text"]).lower() in ocr_ascii_norm
                )
                self.assertEqual(
                    text_hits,
                    len(annot["entities"]),
                    f"Accent-normalized OCR text missed an entity in {doc_id}",
                )


class TestML08RegionMapper(unittest.TestCase):
    """Tests for strict offset-only character-to-visual region mapping (ML-08)."""

    def test_canonical_entity_and_detected_span_dto_mapping(self) -> None:
        # Text: "Name: Nguyen Van An, Email: an@example.com"
        tokens = [
            TokenIR(0, "Name:", 0, 5, [50.0, 100.0, 82.0, 112.0], "native"),
            TokenIR(1, "Nguyen", 6, 12, [86.0, 100.0, 126.0, 112.0], "native"),
            TokenIR(2, "Van", 13, 16, [130.0, 100.0, 150.0, 112.0], "native"),
            TokenIR(3, "An,", 17, 20, [154.0, 100.0, 172.0, 112.0], "native"),
            TokenIR(4, "Email:", 21, 27, [178.0, 100.0, 210.0, 112.0], "native"),
            TokenIR(5, "an@example.com", 28, 42, [214.0, 100.0, 310.0, 112.0], "native"),
        ]
        entities = [
            CanonicalEntity(
                entity_id="ent-1",
                raw_label="PERSON",
                canonical_group="PERSON",
                text="Nguyen Van An",
                char_start=6,
                char_end=19,
                score=0.95,
                source="model",
                model_version="1.0.0",
            ),
            DetectedSpanDTO(
                entity_id="ent-2",
                start=28,
                end=42,
                raw_label="EMAIL",
                canonical_group="EMAIL",
                score=0.99,
                source="rule",
                model_version="1.0.0",
            ),
        ]

        res = map_entities_to_regions(
            entities=entities,
            tokens=tokens,
            page_number=1,
            visual_width=595.0,
            visual_height=842.0,
        )
        self.assertEqual(res.unmapped_entity_ids, [])
        self.assertEqual(res.warnings, [])
        self.assertEqual(len(res.regions), 2)

        r0, r1 = res.regions
        self.assertEqual(r0.region_id, "reg-p1-0000")
        self.assertEqual(r0.entity_id, "ent-1")
        self.assertEqual(r0.canonical_group, "PERSON")
        self.assertEqual(r0.status, "PROPOSED")
        self.assertEqual(r0.provenance, "auto")
        self.assertEqual(r0.visual_rects, [[86.0, 100.0, 172.0, 112.0]])

        self.assertEqual(r1.region_id, "reg-p1-0001")
        self.assertEqual(r1.entity_id, "ent-2")
        self.assertEqual(r1.canonical_group, "EMAIL")
        self.assertEqual(r1.visual_rects, [[214.0, 100.0, 310.0, 112.0]])

        as_dict = res.to_dict()
        self.assertEqual(len(as_dict["regions"]), 2)
        self.assertEqual(as_dict["unmapped_entity_ids"], [])

    def test_multiline_span_produces_distinct_line_rects(self) -> None:
        # Line 1: "128 Nguyen Thi" (offsets 9..23)
        # Line 2: "Minh Khai, Q1"  (offsets 24..37)
        tokens = [
            TokenIR(0, "Address:", 0, 8, [50.0, 100.0, 96.0, 112.0], "ocr", 0.96),
            TokenIR(1, "128", 9, 12, [102.0, 100.0, 124.0, 112.0], "ocr", 0.95),
            TokenIR(2, "Nguyen", 13, 19, [128.0, 100.0, 168.0, 112.0], "ocr", 0.94),
            TokenIR(3, "Thi", 20, 23, [172.0, 100.0, 192.0, 112.0], "ocr", 0.94),
            TokenIR(4, "Minh", 24, 28, [50.0, 118.0, 78.0, 130.0], "ocr", 0.93),
            TokenIR(5, "Khai,", 29, 34, [82.0, 118.0, 110.0, 130.0], "ocr", 0.93),
            TokenIR(6, "Q1", 35, 37, [114.0, 118.0, 130.0, 130.0], "ocr", 0.92),
        ]
        addr_span = DetectedSpanDTO(
            entity_id="ent-addr",
            start=9,
            end=37,
            raw_label="STREET",
            canonical_group="ADDRESS",
            score=0.91,
            source="hybrid",
            model_version="1.0.0",
        )

        res = map_entities_to_regions([addr_span], tokens, page_number=2)
        self.assertEqual(len(res.regions), 1)
        self.assertEqual(res.regions[0].region_id, "reg-p2-0000")
        self.assertEqual(
            res.regions[0].visual_rects,
            [
                [102.0, 100.0, 192.0, 112.0],
                [50.0, 118.0, 130.0, 130.0],
            ],
        )

    def test_repeated_identical_strings_at_distinct_offsets_map_independently(self) -> None:
        # "Applicant: Tran Minh. Witness: Tran Minh."
        tokens = [
            TokenIR(0, "Applicant:", 0, 10, [50.0, 100.0, 110.0, 112.0], "native"),
            TokenIR(1, "Tran", 11, 15, [114.0, 100.0, 140.0, 112.0], "native"),
            TokenIR(2, "Minh.", 16, 21, [144.0, 100.0, 174.0, 112.0], "native"),
            TokenIR(3, "Witness:", 22, 30, [50.0, 220.0, 104.0, 232.0], "native"),
            TokenIR(4, "Tran", 31, 35, [108.0, 220.0, 134.0, 232.0], "native"),
            TokenIR(5, "Minh.", 36, 41, [138.0, 220.0, 168.0, 232.0], "native"),
        ]
        ent_first = CanonicalEntity(
            entity_id="person-first",
            raw_label="PERSON",
            canonical_group="PERSON",
            text="Tran Minh",
            char_start=11,
            char_end=20,
            score=0.92,
            source="model",
            model_version="1.0.0",
        )
        ent_second = DetectedSpanDTO(
            entity_id="person-second",
            start=31,
            end=40,
            raw_label="PERSON",
            canonical_group="PERSON",
            score=0.93,
            source="model",
            model_version="1.0.0",
        )

        res = map_entities_to_regions([ent_first, ent_second], tokens)
        self.assertEqual(len(res.regions), 2)
        self.assertEqual(res.regions[0].entity_id, "person-first")
        self.assertEqual(res.regions[0].visual_rects, [[114.0, 100.0, 174.0, 112.0]])
        self.assertEqual(res.regions[1].entity_id, "person-second")
        self.assertEqual(res.regions[1].visual_rects, [[108.0, 220.0, 168.0, 232.0]])

    def test_unmapped_spans_emit_audit_warnings_and_ids(self) -> None:
        tokens = [
            TokenIR(0, "Alice", 0, 5, [50.0, 100.0, 80.0, 112.0], "native"),
            # Unaligned OCR token (char_end <= char_start) must be skipped
            TokenIR(1, "Unaligned", 0, 0, [90.0, 100.0, 140.0, 112.0], "ocr", 0.90),
        ]
        entities = [
            CanonicalEntity("e-gap", "PERSON", "PERSON", "Ghost", 10, 15, 0.8, "model", "1.0"),
            CanonicalEntity("e-empty", "PERSON", "PERSON", "", 2, 2, 0.8, "model", "1.0"),
            CanonicalEntity("e-neg", "PERSON", "PERSON", "Bad", -1, 3, 0.8, "model", "1.0"),
            DetectedSpanDTO(
                entity_id="e-ok",
                start=0,
                end=5,
                raw_label="PERSON",
                canonical_group="PERSON",
                score=0.9,
                source="model",
                model_version="1.0",
            ),
        ]

        res = map_entities_to_regions(entities, tokens)
        self.assertEqual(len(res.regions), 1)
        self.assertEqual(res.regions[0].entity_id, "e-ok")
        self.assertEqual(res.unmapped_entity_ids, ["e-gap", "e-empty", "e-neg"])
        self.assertEqual(
            res.warnings,
            [
                "UNMAPPED_ENTITY_SPAN:e-gap",
                "UNMAPPED_ENTITY_SPAN:e-empty",
                "UNMAPPED_ENTITY_SPAN:e-neg",
            ],
        )

    def test_bounds_clamping_padding_and_input_validation(self) -> None:
        tokens = [TokenIR(0, "Edge", 0, 4, [1.0, 1.0, 99.0, 49.0], "native")]
        span = DetectedSpanDTO(
            entity_id="e-edge",
            start=0,
            end=4,
            raw_label="PERSON",
            canonical_group="PERSON",
            score=0.9,
            source="model",
            model_version="1.0",
        )

        clamped = map_entities_to_regions(
            [span],
            tokens,
            visual_width=100.0,
            visual_height=50.0,
            padding=3.0,
        )
        self.assertEqual(clamped.regions[0].visual_rects, [[0.0, 0.0, 100.0, 50.0]])

        unclamped_pad = map_entities_to_regions([span], tokens, padding=2.0)
        self.assertEqual(unclamped_pad.regions[0].visual_rects, [[0.0, 0.0, 101.0, 51.0]])

        with self.assertRaises(ValueError):
            map_entities_to_regions([span], tokens, visual_width=0.0, visual_height=100.0)
        with self.assertRaises(ValueError):
            map_entities_to_regions([span], tokens, visual_width=100.0)
        with self.assertRaises(ValueError):
            map_entities_to_regions([span], tokens, padding=-1.0)
        with self.assertRaises(ValueError):
            map_entities_to_regions(
                [span],
                [TokenIR(0, "Bad", 0, 3, [1.0, 2.0, 3.0], "native")],
            )

        # Degenerate zero-width tokens are safely ignored instead of emitting x1 <= x0
        zero_area_res = map_entities_to_regions(
            [span],
            [TokenIR(0, "Flat", 0, 4, [10.0, 20.0, 10.0, 32.0], "ocr", 0.9)],
        )
        self.assertEqual(zero_area_res.regions, [])
        self.assertEqual(zero_area_res.unmapped_entity_ids, ["e-edge"])

    def test_engine_overrides_bgra_white_composite_and_pillow_fallback_and_corrupt_page(self) -> None:
        from app.ocr import scanned_extractor
        from app.ocr.tesseract_engine import _save_png_for_ocr

        engine = TesseractOcrEngine(tesseract_cmd=r"C:\nonexistent\tess.exe")
        with self.assertRaises(ValueError):
            engine.recognize_image(np.full((10, 10), 255, dtype=np.uint8), lang="   ")
        with self.assertRaises(ValueError):
            engine.recognize_image(np.full((10, 10), 255, dtype=np.uint8), timeout_sec=0.0)

        # Transparent BGRA pixels must composite onto white, never black
        bgra = np.zeros((20, 20, 4), dtype=np.uint8)
        bgra[5:15, 5:15] = [255, 0, 0, 255]
        with tempfile.TemporaryDirectory() as tmp:
            out_png = Path(tmp) / "bgra_test.png"
            _save_png_for_ocr(bgra, out_png)
            with Image.open(out_png) as saved:
                rgb_saved = np.array(saved.convert("RGB"))
        self.assertEqual(tuple(int(v) for v in rgb_saved[0, 0]), (255, 255, 255))

        # Verify scanned_extractor works cleanly without cv2 (CI Pillow/NumPy fallback)
        base_img = Image.new("RGB", (600, 300), (255, 255, 255))
        draw = ImageDraw.Draw(base_img)
        draw.rectangle([40, 120, 520, 140], fill=(0, 0, 0))
        skewed_pil = base_img.rotate(3.0, resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255))
        skewed_bgr = np.ascontiguousarray(np.array(skewed_pil)[:, :, ::-1])
        with mock.patch.object(scanned_extractor, "cv2", None):
            est_fallback = scanned_extractor.estimate_skew_angle(skewed_bgr)
            deskewed_fb, m_fb = scanned_extractor.deskew_image(skewed_bgr, est_fallback)
        self.assertAlmostEqual(est_fallback, 3.0, delta=0.4)
        self.assertEqual(m_fb.shape, (2, 3))
        self.assertGreater(deskewed_fb.shape[0], 0)

        # Corrupt / failing PyMuPDF page returns PageQuality.FAILED cleanly
        bad_page = mock.Mock()
        bad_page.cropbox = pymupdf.Rect(0, 0, 100, 100)
        bad_page.mediabox = pymupdf.Rect(0, 0, 100, 100)
        bad_page.rotation = 0
        bad_page.rect = pymupdf.Rect(0, 0, 100, 100)
        bad_page.get_pixmap.side_effect = RuntimeError("corrupt page stream")
        failed_res = extract_scanned_page(bad_page, engine=engine)
        self.assertEqual(failed_res.quality, PageQuality.FAILED)
        self.assertIn("SCANNED_EXTRACTION_FAILED", failed_res.warnings)

    @unittest.skipIf(cv2 is None, "opencv-python-headless not installed in environment.")
    def test_scanned_user_unit_and_oversized_cropbox_across_all_rotations(self) -> None:
        ready, tessdata_dir = _has_tesseract_runtime(require_vie=True)
        mock_only = not ready
        real_engine = (
            TesseractOcrEngine(lang="vie+eng", tessdata_dir=tessdata_dir, timeout_sec=30.0)
            if ready
            else None
        )

        cases = [
            # Non-zero subset CropBox in non-zero MediaBox -> eff unscaled 500 x 580
            ("[100 200 700 900]", "[150 260 650 840]", 500.0, 580.0, (150.0, 60.0, 650.0, 640.0)),
            # Oversized CropBox larger than MediaBox -> clipped to eff unscaled 600 x 700
            ("[100 200 700 900]", "[50 150 750 950]", 600.0, 700.0, (100.0, 0.0, 700.0, 700.0)),
        ]

        for user_unit in (0.5, 2.0):
            for mb_pdf, cb_pdf, base_w, base_h, exp_eff_crop in cases:
                for rot in (0, 90, 180, 270):
                    with self.subTest(user_unit=user_unit, crop=cb_pdf, rotation=rot):
                        exp_unrot_w = base_w * user_unit
                        exp_unrot_h = base_h * user_unit
                        exp_vis_w = exp_unrot_h if rot in (90, 270) else exp_unrot_w
                        exp_vis_h = exp_unrot_w if rot in (90, 270) else exp_unrot_h

                        # Render clean visual page image and measure exact dark-ink ground-truth bbox
                        src_doc = pymupdf.open()
                        src_p = src_doc.new_page(width=exp_vis_w, height=exp_vis_h)
                        fs = 18.0 * user_unit
                        src_p.insert_text((60.0 * user_unit, 110.0 * user_unit), "CONFIDENTIAL ALPHA", fontsize=fs)
                        raw_sr = src_p.search_for("CONFIDENTIAL")[0]
                        render_dpi = 200.0
                        px_scale = render_dpi / 72.0
                        src_pix = src_p.get_pixmap(dpi=int(render_dpi), alpha=False)
                        vis_rgb = np.frombuffer(src_pix.samples, dtype=np.uint8).reshape(
                            src_pix.height, src_pix.width, 3
                        )
                        vis_bgr = cv2.cvtColor(vis_rgb, cv2.COLOR_RGB2BGR)
                        src_doc.close()

                        sx0 = max(0, int(raw_sr.x0 * px_scale))
                        sy0 = max(0, int(raw_sr.y0 * px_scale))
                        sx1 = min(vis_bgr.shape[1], int(raw_sr.x1 * px_scale) + 1)
                        sy1 = min(vis_bgr.shape[0], int(raw_sr.y1 * px_scale) + 1)
                        sub_gray = cv2.cvtColor(vis_bgr[sy0:sy1, sx0:sx1], cv2.COLOR_BGR2GRAY)
                        ys, xs = np.where(sub_gray < 128)
                        gt_ink = (
                            (sx0 + float(xs.min())) / px_scale,
                            (sy0 + float(ys.min())) / px_scale,
                            (sx0 + float(xs.max()) + 1.0) / px_scale,
                            (sy0 + float(ys.max()) + 1.0) / px_scale,
                        )

                        if rot == 0:
                            unrot_bgr = vis_bgr
                        elif rot == 90:
                            unrot_bgr = cv2.rotate(vis_bgr, cv2.ROTATE_90_COUNTERCLOCKWISE)
                        elif rot == 180:
                            unrot_bgr = cv2.rotate(vis_bgr, cv2.ROTATE_180)
                        else:
                            unrot_bgr = cv2.rotate(vis_bgr, cv2.ROTATE_90_CLOCKWISE)

                        ok, png_buf = cv2.imencode(".png", unrot_bgr)
                        self.assertTrue(ok)

                        seed = pymupdf.open()
                        sp = seed.new_page(width=800.0, height=1000.0)
                        seed.xref_set_key(sp.xref, "MediaBox", mb_pdf)
                        seed.xref_set_key(sp.xref, "CropBox", cb_pdf)
                        seed.xref_set_key(sp.xref, "UserUnit", str(user_unit))
                        raw = seed.tobytes()
                        seed.close()

                        with pymupdf.open(stream=raw, filetype="pdf") as doc:
                            page = doc[0]
                            inv_t_rot0 = ~page.transformation_matrix
                            page.insert_image(
                                pymupdf.Rect(0.0, 0.0, exp_unrot_w, exp_unrot_h),
                                stream=png_buf.tobytes(),
                            )
                            page.set_rotation(rot)

                            if mock_only:
                                stub_engine = mock.Mock(spec=TesseractOcrEngine)
                                stub_engine.recognize_image.return_value = OcrEngineResult(
                                    words=[
                                        OcrWord(
                                            text="CONFIDENTIAL",
                                            bbox=(
                                                gt_ink[0] * px_scale,
                                                gt_ink[1] * px_scale,
                                                gt_ink[2] * px_scale,
                                                gt_ink[3] * px_scale,
                                            ),
                                            confidence=0.95,
                                        )
                                    ],
                                    status="OK",
                                    mean_confidence=0.95,
                                )
                                res = extract_scanned_page(page, engine=stub_engine, dpi=render_dpi)
                            else:
                                res = extract_scanned_page(page, engine=real_engine, dpi=render_dpi)

                        self.assertEqual(res.ocr_status, "OK")
                        self.assertEqual(res.quality, PageQuality.OK)
                        self.assertAlmostEqual(res.transforms.user_unit, user_unit, places=4)
                        self.assertEqual(res.transforms.cropbox, exp_eff_crop)
                        self.assertEqual(res.transforms.mediabox, (100.0, 200.0, 700.0, 900.0))
                        self.assertAlmostEqual(res.transforms.unrot_width, exp_unrot_w, places=3)
                        self.assertAlmostEqual(res.transforms.unrot_height, exp_unrot_h, places=3)
                        self.assertAlmostEqual(res.transforms.visual_width, exp_vis_w, places=3)
                        self.assertAlmostEqual(res.transforms.visual_height, exp_vis_h, places=3)

                        for got_m, exp_m in zip(
                            res.transforms.unrot_to_pdf_user.to_tuple(),
                            (inv_t_rot0.a, inv_t_rot0.b, inv_t_rot0.c, inv_t_rot0.d, inv_t_rot0.e, inv_t_rot0.f),
                        ):
                            self.assertAlmostEqual(got_m, exp_m, places=4)

                        by_text = {t.text: t for t in res.tokens}
                        self.assertIn("CONFIDENTIAL", by_text)
                        got_vis = by_text["CONFIDENTIAL"].visual_bbox
                        tol = 1.5 * max(1.0, user_unit)
                        for g_val, e_val in zip(got_vis, gt_ink):
                            self.assertLessEqual(abs(g_val - e_val), tol)

                        u_rect = visual_to_unrot_rect(tuple(got_vis), exp_unrot_w, exp_unrot_h, rot)  # type: ignore[arg-type]
                        pdf_user = unrot_to_pdf_user_rect(u_rect, res.transforms)
                        u_back = pdf_user_to_unrot_rect(pdf_user, res.transforms)
                        for a, b in zip(u_back.as_tuple(), u_rect.as_tuple()):
                            self.assertAlmostEqual(a, b, places=4)


if __name__ == "__main__":
    unittest.main()
