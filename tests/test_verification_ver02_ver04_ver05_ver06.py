"""Tests for independent zero-PyMuPDF verification checks VER-02, VER-04, VER-05, VER-06, CLI & DATA-05."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pikepdf
import pytest
from PIL import Image, ImageDraw
from pydantic import ValidationError

from app.contracts.api import VerificationReportResponse
from app.contracts.geometry import VisualRect
from app.contracts.ml_service import (
    DetectBlockInput,
    DetectBlockResult,
    DetectedSpanDTO,
    DetectResponse,
)
from app.ml_service.client import MlServiceAuthError, MlServiceUnavailableError
from app.verification import (
    VERIFIER_VERSION,
    ExpectedPageSpec,
    ExtractedPageText,
    RedactionTarget,
    RejectedRegionSpec,
    compute_rejected_context_sha256,
    extract_expected_page_specs,
    extract_residual_page_texts,
    run_verification,
    sha256_text,
    verify_image_redaction,
    verify_page_integrity,
    verify_pdf_pii_rescan,
    verify_pii_rescan,
)
from tests.helpers.adversarial_pdf_factory import (
    DEFAULT_TARGET_VISUAL_RECT,
    create_clean_pdf,
    create_fake_overlay_pdf,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA05_MANIFEST = REPO_ROOT / "evaluation" / "adversarial_suite" / "manifest.json"
HAS_REDACTION_ENGINE = importlib.util.find_spec("app.redaction") is not None


class _FakeMlClient:
    """In-memory stub matching MlServiceClient.detect_blocks()."""

    def __init__(
        self,
        findings_by_substring: Optional[Dict[str, Tuple[str, str]]] = None,
        *,
        raise_exc: Optional[Exception] = None,
        degraded: bool = False,
        omit_last_block: bool = False,
    ) -> None:
        self.findings_by_substring = findings_by_substring or {}
        self.raise_exc = raise_exc
        self.degraded = degraded
        self.omit_last_block = omit_last_block
        self.calls: List[List[DetectBlockInput]] = []

    def detect_blocks(
        self,
        blocks: Sequence[DetectBlockInput | Dict[str, Any]],
        request_id: Optional[str] = None,
    ) -> DetectResponse:
        parsed = [
            b if isinstance(b, DetectBlockInput) else DetectBlockInput.model_validate(b)
            for b in blocks
        ]
        self.calls.append(parsed)
        if self.raise_exc is not None:
            raise self.raise_exc

        results: List[DetectBlockResult] = []
        selected = parsed[:-1] if (self.omit_last_block and parsed) else parsed
        for block in selected:
            spans: List[DetectedSpanDTO] = []
            for needle, (group, raw_label) in self.findings_by_substring.items():
                start = block.text.find(needle)
                while start != -1:
                    spans.append(
                        DetectedSpanDTO(
                            entity_id=f"ent-{block.block_id}-{start}",
                            start=start,
                            end=start + len(needle),
                            raw_label=raw_label,
                            canonical_group=group,
                            score=0.98,
                            source="test-ml",
                            model_version="test:1.0.0",
                        )
                    )
                    start = block.text.find(needle, start + len(needle))
            results.append(
                DetectBlockResult(
                    block_id=block.block_id,
                    detected_lang="vi",
                    spans=spans,
                )
            )
        return DetectResponse(
            request_id=request_id or "req-test",
            model_version="test:1.0.0",
            degraded=self.degraded,
            results=results,
        )


def _make_rgb_image_stream(
    pdf: pikepdf.Pdf,
    img: Image.Image,
    *,
    smask_img: Optional[Image.Image] = None,
) -> pikepdf.Stream:
    """Create a FlateDecode RGB Image XObject (with optional /SMask) using pikepdf."""
    rgb = img.convert("RGB")
    raw_bytes = rgb.tobytes()
    stream = pdf.make_stream(zlib.compress(raw_bytes))
    stream["/Type"] = pikepdf.Name("/XObject")
    stream["/Subtype"] = pikepdf.Name("/Image")
    stream["/Width"] = rgb.width
    stream["/Height"] = rgb.height
    stream["/ColorSpace"] = pikepdf.Name("/DeviceRGB")
    stream["/BitsPerComponent"] = 8
    stream["/Filter"] = pikepdf.Name("/FlateDecode")

    if smask_img is not None:
        gray = smask_img.convert("L")
        smask_stream = pdf.make_stream(zlib.compress(gray.tobytes()))
        smask_stream["/Type"] = pikepdf.Name("/XObject")
        smask_stream["/Subtype"] = pikepdf.Name("/Image")
        smask_stream["/Width"] = gray.width
        smask_stream["/Height"] = gray.height
        smask_stream["/ColorSpace"] = pikepdf.Name("/DeviceGray")
        smask_stream["/BitsPerComponent"] = 8
        smask_stream["/Filter"] = pikepdf.Name("/FlateDecode")
        stream["/SMask"] = pdf.make_indirect(smask_stream)

    return pdf.make_indirect(stream)


def _create_raster_pdf(
    out_path: Path,
    *,
    image: Image.Image,
    smask: Optional[Image.Image] = None,
    draw_fake_black_overlay: bool = False,
    overlay_iso_rect: Tuple[float, float, float, float] = (100.0, 500.0, 300.0, 580.0),
    rotation: int = 0,
    cropbox: Optional[Tuple[float, float, float, float]] = None,
    user_unit: Optional[float] = None,
) -> Path:
    """Create a single-page PDF placing `image` across [50, 450]x[450, 650] in ISO space."""
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612.0, 792.0))
    if cropbox is not None:
        page.obj["/CropBox"] = pikepdf.Array(list(cropbox))
    if rotation:
        page.obj["/Rotate"] = int(rotation)
    if user_unit is not None:
        page.obj["/UserUnit"] = float(user_unit)

    img_xobj = _make_rgb_image_stream(pdf, image, smask_img=smask)
    page.obj["/Resources"] = pikepdf.Dictionary(
        XObject=pikepdf.Dictionary(Im0=img_xobj),
    )

    ops = [b"q 400 0 0 200 50 450 cm /Im0 Do Q\n"]
    if draw_fake_black_overlay:
        ox0, oy0, ox1, oy1 = overlay_iso_rect
        ops.append(
            f"q 0 0 0 rg {ox0:.2f} {oy0:.2f} {ox1 - ox0:.2f} {oy1 - oy0:.2f} re f Q\n".encode(
                "ascii"
            )
        )
    page.obj["/Contents"] = pdf.make_stream(b"".join(ops))
    if "/Info" in pdf.trailer:
        del pdf.trailer["/Info"]
    pdf.save(
        str(out_path),
        linearize=False,
        object_stream_mode=pikepdf.ObjectStreamMode.disable,
        compress_streams=False,
    )
    return out_path


def _create_vector_stroke_pdf(
    out_path: Path,
    *,
    covered_by_black_box: bool = False,
) -> Path:
    """Create a PDF containing vector-outlined strokes (zero PDF text ops) inside target rect."""
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612.0, 792.0))
    # Target visual rect: x=[72, 340], y=[180, 210] => ISO y=[582, 612].
    ops = [
        b"q 0 0 0 RG 2 w "
        b"90 590 m 120 606 l 145 588 l 175 607 l 210 589 l 245 606 l 285 591 l S "
        b"95 604 m 130 589 l 165 605 l 200 590 l 240 604 l 275 592 l S Q\n"
    ]
    if covered_by_black_box:
        ops.append(b"q 0 0 0 rg 72 582 268 30 re f Q\n")
    page.obj["/Contents"] = pdf.make_stream(b"".join(ops))
    if "/Info" in pdf.trailer:
        del pdf.trailer["/Info"]
    pdf.save(
        str(out_path),
        linearize=False,
        object_stream_mode=pikepdf.ObjectStreamMode.disable,
        compress_streams=False,
    )
    return out_path


class TestVer02ImageAndOcrCheck:
    """VER-02 raw Image XObject, /SMask, CTM rotation, and rendered OCR checks."""

    def test_fake_black_overlay_over_unredacted_raster_fails(self, tmp_path: Path) -> None:
        """Fake black vector box over an unredacted raster image MUST fail raw-pixel inspection."""
        img = Image.new("RGB", (400, 200), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        # Draw high-contrast synthetic pattern inside the target sub-region AND outside it.
        for x in range(60, 240, 12):
            draw.line([(x, 80), (x + 6, 140)], fill=(10, 10, 10), width=3)
        draw.rectangle([10, 10, 40, 40], fill=(30, 80, 180))

        pdf_path = _create_raster_pdf(
            tmp_path / "fake_raster_overlay.pdf",
            image=img,
            draw_fake_black_overlay=True,
            overlay_iso_rect=(100.0, 500.0, 300.0, 580.0),
        )
        # ISO x=[100, 300], y=[500, 580] => visual y=[792-580, 792-500] = [212, 292].
        target = RedactionTarget(
            region_id="550e8400-e29b-41d4-a716-446655440101",
            page_number=1,
            rect=VisualRect(100.0, 212.0, 300.0, 292.0),
        )
        result = verify_image_redaction(pdf_path, [target])
        assert result.status == "FAIL"
        assert any(f.category == "RASTER_UNREDACTED_PIXELS" for f in result.findings)
        assert result.metadata["raw_images_checked"] >= 1

    def test_destructively_redacted_raster_passes_while_preserving_outside_image(
        self, tmp_path: Path
    ) -> None:
        """Overwriting target pixels with solid black passes while leaving non-target pixels intact."""
        img = Image.new("RGB", (400, 200), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        # Non-target region retains colorful content.
        draw.rectangle([10, 10, 45, 45], fill=(20, 120, 220))
        # Target corresponds to x in [50, 250] of the 400px image, y in [70, 150] of 200px image.
        draw.rectangle([48, 68, 252, 152], fill=(0, 0, 0))

        pdf_path = _create_raster_pdf(tmp_path / "clean_raster.pdf", image=img)
        target = RedactionTarget(
            region_id="550e8400-e29b-41d4-a716-446655440102",
            page_number=1,
            rect=VisualRect(100.0, 212.0, 300.0, 292.0),
        )
        result = verify_image_redaction(pdf_path, [target])
        assert result.status == "PASS", result
        assert result.leak_count == 0
        assert result.metadata["raw_images_checked"] == 1

    def test_unredacted_smask_pixels_fail_even_when_rgb_is_solid_black(
        self, tmp_path: Path
    ) -> None:
        """Solid black RGB image with unredacted /SMask silhouette MUST fail SMASK_UNREDACTED_PIXELS."""
        rgb = Image.new("RGB", (400, 200), color=(0, 0, 0))
        smask = Image.new("L", (400, 200), color=255)
        draw = ImageDraw.Draw(smask)
        # Leave unredacted alpha pattern inside target sub-region.
        for x in range(60, 240, 10):
            draw.line([(x, 80), (x, 140)], fill=0, width=3)

        pdf_path = _create_raster_pdf(
            tmp_path / "dirty_smask.pdf",
            image=rgb,
            smask=smask,
            draw_fake_black_overlay=True,
        )
        target = RedactionTarget(
            region_id="550e8400-e29b-41d4-a716-446655440103",
            page_number=1,
            rect=VisualRect(100.0, 212.0, 300.0, 292.0),
        )
        result = verify_image_redaction(pdf_path, [target])
        assert result.status == "FAIL"
        assert any(f.category == "SMASK_UNREDACTED_PIXELS" for f in result.findings)
        assert result.metadata["smasks_checked"] >= 1

    def test_rendered_ocr_detects_visible_text_without_leaking_raw_text(
        self, tmp_path: Path
    ) -> None:
        """Visible unredacted text inside target triggers RENDERED_OCR_TEXT_LEAK with 0 raw PII."""
        sentinel = "SYNTHETIC998877"
        pdf = pikepdf.Pdf.new()
        page = pdf.add_blank_page(page_size=(612.0, 792.0))
        font_dict = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type1"),
                BaseFont=pikepdf.Name("/Helvetica-Bold"),
            )
        )
        page.obj["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font_dict))
        page.obj["/Contents"] = pdf.make_stream(
            f"BT /F1 18 Tf 1 0 0 1 82 590 Tm ({sentinel}) Tj ET\n".encode("ascii")
        )
        pdf_path = tmp_path / "visible_ocr_leak.pdf"
        pdf.save(str(pdf_path))

        target = RedactionTarget(
            region_id="550e8400-e29b-41d4-a716-446655440104",
            page_number=1,
            rect=DEFAULT_TARGET_VISUAL_RECT,
        )
        result = verify_image_redaction(pdf_path, [target])
        assert result.status == "FAIL"
        assert any(f.category == "RENDERED_OCR_TEXT_LEAK" for f in result.findings)
        serialized = json.dumps(result.to_dict())
        assert sentinel not in serialized
        assert "SYNTHETIC" not in serialized

    def test_vector_outlined_signature_residue_caught_and_redacted_passes(
        self, tmp_path: Path
    ) -> None:
        """Unredacted vector strokes inside target fail; covered solid fill passes."""
        target = RedactionTarget(
            region_id="550e8400-e29b-41d4-a716-446655440105",
            page_number=1,
            rect=DEFAULT_TARGET_VISUAL_RECT,
        )
        unredacted = _create_vector_stroke_pdf(
            tmp_path / "vector_unredacted.pdf", covered_by_black_box=False
        )
        res_fail = verify_image_redaction(unredacted, [target])
        assert res_fail.status == "FAIL"
        assert any(
            f.category in ("RENDERED_VISUAL_RESIDUE", "RENDERED_OCR_TEXT_LEAK")
            for f in res_fail.findings
        )

        redacted = _create_vector_stroke_pdf(
            tmp_path / "vector_redacted.pdf", covered_by_black_box=True
        )
        res_pass = verify_image_redaction(redacted, [target])
        assert res_pass.status == "PASS", res_pass

    def test_rotated_page_raster_target_mapping(self, tmp_path: Path) -> None:
        """VER-02 aligns image orientation on /Rotate 90 pages without false positives."""
        # Image placed at ISO [50, 450]x[450, 650] on 612x792 page with /Rotate 90.
        # Visually on /Rotate 90 (visual size 792x612):
        # x_vis = y_iso in [450, 650], y_vis = x_iso in [50, 450].
        img = Image.new("RGB", (400, 200), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        # Put high-contrast stripes across the whole image, leave NO redacted box -> must FAIL.
        for x in range(20, 380, 15):
            draw.line([(x, 10), (x, 190)], fill=(0, 0, 0), width=4)

        pdf_dirty = _create_raster_pdf(
            tmp_path / "rot90_dirty.pdf",
            image=img,
            rotation=90,
            draw_fake_black_overlay=True,
            overlay_iso_rect=(150.0, 500.0, 300.0, 600.0),
        )
        # ISO [150, 300]x[500, 600] under /Rotate 90 => visual x=[500, 600], y=[150, 300].
        target = RedactionTarget(
            region_id="550e8400-e29b-41d4-a716-446655440106",
            page_number=1,
            rect=VisualRect(500.0, 150.0, 600.0, 300.0),
        )
        res_dirty = verify_image_redaction(pdf_dirty, [target])
        assert res_dirty.status == "FAIL"
        assert any(f.category == "RASTER_UNREDACTED_PIXELS" for f in res_dirty.findings)

    def test_missing_pdftoppm_or_tesseract_fails_closed_inconclusive(
        self, tmp_path: Path
    ) -> None:
        fixture = create_clean_pdf(tmp_path / "clean_tool_missing.pdf")
        res_no_pdftoppm = verify_image_redaction(
            fixture.path,
            fixture.targets,
            pdftoppm_binary="/nonexistent/pdftoppm-missing",
        )
        assert res_no_pdftoppm.status == "INCONCLUSIVE"
        assert any(f.category == "VER02_TOOL_UNAVAILABLE" for f in res_no_pdftoppm.findings)

        res_no_tess = verify_image_redaction(
            fixture.path,
            fixture.targets,
            tesseract_binary="/nonexistent/tesseract-missing",
        )
        assert res_no_tess.status == "INCONCLUSIVE"
        assert any(f.category == "VER02_TOOL_UNAVAILABLE" for f in res_no_tess.findings)

    def test_rotated_ctm_and_sheared_ctm_fake_overlays_caught_with_sanitized_xobj_path(
        self, tmp_path: Path
    ) -> None:
        """Inverse CTM catches fake overlays on 90°-rotated & sheared image placements without leaking XObject names."""
        # Source 200x100 image: ONLY top-left quadrant (px x in [0,100], y in [0,50], i.e. unit u in [0,0.5], v in [0.5,1.0])
        # has unredacted stripes; rest of image is solid black.
        img = Image.new("RGB", (200, 100), color=(0, 0, 0))
        draw = ImageDraw.Draw(img)
        for x in range(10, 90, 8):
            draw.line([(x, 8), (x, 42)], fill=(255, 255, 255), width=2)

        # Place image rotated 90° CCW via CTM: [0 200 -100 0 250 400]
        # Unit (u, v) -> ISO (250 - 100*v, 400 + 200*u).
        # Dirty quadrant u in [0, 0.5], v in [0.5, 1.0] -> ISO x in [150, 200], y in [400, 500]
        # -> visual x in [150, 200], y in [292, 392].
        # Use a PII-shaped PDF resource name to confirm object_path never echoes document names.
        pii_xobj_name = "0912345678_SecretName"
        pdf = pikepdf.Pdf.new()
        page = pdf.add_blank_page(page_size=(612.0, 792.0))
        img_xobj = _make_rgb_image_stream(pdf, img)
        xobj_dict = pikepdf.Dictionary()
        xobj_dict[f"/{pii_xobj_name}"] = img_xobj
        page.obj["/Resources"] = pikepdf.Dictionary(XObject=xobj_dict)
        ops = (
            f"q 0 200 -100 0 250 400 cm /{pii_xobj_name} Do Q\n"
            "q 0 0 0 rg 150 400 50 100 re f Q\n"
        ).encode("ascii")
        page.obj["/Contents"] = pdf.make_stream(ops)
        pdf_path = tmp_path / "rot90_ctm_dirty.pdf"
        pdf.save(str(pdf_path))

        dirty_target = RedactionTarget(
            region_id="550e8400-e29b-41d4-a716-446655440107",
            page_number=1,
            rect=VisualRect(150.0, 292.0, 200.0, 392.0),
        )
        res_dirty = verify_image_redaction(pdf_path, [dirty_target])
        assert res_dirty.status == "FAIL"
        assert any(f.category == "RASTER_UNREDACTED_PIXELS" for f in res_dirty.findings)
        serialized = json.dumps(res_dirty.to_dict())
        assert pii_xobj_name not in serialized
        assert "0912345678" not in serialized

        # Clean quadrant u in [0.5, 1.0], v in [0.0, 0.5] -> ISO x in [200, 250], y in [500, 600]
        # -> visual x in [200, 250], y in [192, 292] is solid black -> must PASS.
        clean_target = RedactionTarget(
            region_id="550e8400-e29b-41d4-a716-446655440108",
            page_number=1,
            rect=VisualRect(200.0, 192.0, 250.0, 292.0),
        )
        res_clean = verify_image_redaction(pdf_path, [clean_target])
        assert res_clean.status == "PASS", res_clean

        # Sheared CTM: [200 40 30 100 100 450] with fake black overlay over dirty top-left quadrant.
        # Unit (0.25, 0.75) -> ISO (100 + 50 + 22.5, 450 + 10 + 75) = (172.5, 535) -> visual (172.5, 257).
        shear_pdf = pikepdf.Pdf.new()
        s_page = shear_pdf.add_blank_page(page_size=(612.0, 792.0))
        s_page.obj["/Resources"] = pikepdf.Dictionary(
            XObject=pikepdf.Dictionary(ImS=_make_rgb_image_stream(shear_pdf, img))
        )
        s_page.obj["/Contents"] = shear_pdf.make_stream(
            b"q 200 40 30 100 100 450 cm /ImS Do Q\nq 0 0 0 rg 140 510 70 50 re f Q\n"
        )
        shear_path = tmp_path / "sheared_ctm_dirty.pdf"
        shear_pdf.save(str(shear_path))
        shear_target = RedactionTarget(
            region_id="550e8400-e29b-41d4-a716-446655440110",
            page_number=1,
            rect=VisualRect(140.0, 232.0, 210.0, 282.0),
        )
        res_shear = verify_image_redaction(shear_path, [shear_target])
        assert res_shear.status == "FAIL"
        assert any(f.category == "RASTER_UNREDACTED_PIXELS" for f in res_shear.findings)

    def test_low_contrast_lossless_raster_text_252_vs_255_fails(self, tmp_path: Path) -> None:
        """Low-contrast lossless pixels (252 vs 255) under fake overlay must FAIL (ptp > 0)."""
        img = Image.new("RGB", (400, 200), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle([100, 90, 200, 120], fill=(252, 252, 252))

        pdf_path = _create_raster_pdf(
            tmp_path / "low_contrast_lossless.pdf",
            image=img,
            draw_fake_black_overlay=True,
        )
        target = RedactionTarget(
            region_id="550e8400-e29b-41d4-a716-446655440109",
            page_number=1,
            rect=VisualRect(100.0, 212.0, 300.0, 292.0),
        )
        result = verify_image_redaction(pdf_path, [target])
        assert result.status == "FAIL"
        assert any(f.category == "RASTER_UNREDACTED_PIXELS" for f in result.findings)

    def test_smask_inspected_independently_of_1x1_base_and_lossy_high_ptp_fails(
        self, tmp_path: Path
    ) -> None:
        """1x1 base RGB + high-res dirty /SMask AND sparse high-contrast JPEG both FAIL."""
        # 1. 1x1 solid base image placed over [50, 450]x[450, 650], with a 300x300 /SMask
        # containing unredacted stripes inside a small target whose center misses the 1x1 base center.
        base_1x1 = Image.new("RGB", (1, 1), color=(0, 0, 0))
        smask_hires = Image.new("L", (300, 300), color=255)
        sdraw = ImageDraw.Draw(smask_hires)
        for x in range(15, 75, 6):
            sdraw.line([(x, 15), (x, 90)], fill=0, width=2)
        pdf_smask = _create_raster_pdf(
            tmp_path / "base1x1_dirty_smask.pdf",
            image=base_1x1,
            smask=smask_hires,
            draw_fake_black_overlay=True,
            overlay_iso_rect=(60.0, 580.0, 140.0, 640.0),
        )
        small_target = RedactionTarget(
            region_id="550e8400-e29b-41d4-a716-446655440111",
            page_number=1,
            rect=VisualRect(60.0, 152.0, 140.0, 212.0),
        )
        res_sm = verify_image_redaction(pdf_smask, [small_target])
        assert res_sm.status == "FAIL"
        assert any(f.category == "SMASK_UNREDACTED_PIXELS" for f in res_sm.findings)

        # 2. Lossy JPEG with sparse sharp black stroke on white background (ptp > 20, std < 6.0).
        jpeg_img = Image.new("RGB", (400, 200), color=(255, 255, 255))
        jdraw = ImageDraw.Draw(jpeg_img)
        jdraw.rectangle([140, 105, 141, 106], fill=(0, 0, 0))
        buf = io.BytesIO()
        jpeg_img.save(buf, format="JPEG", quality=95)
        jpeg_bytes = buf.getvalue()

        pdf_jpg = pikepdf.Pdf.new()
        page = pdf_jpg.add_blank_page(page_size=(612.0, 792.0))
        jstream = pdf_jpg.make_stream(jpeg_bytes)
        jstream["/Type"] = pikepdf.Name("/XObject")
        jstream["/Subtype"] = pikepdf.Name("/Image")
        jstream["/Width"] = 400
        jstream["/Height"] = 200
        jstream["/ColorSpace"] = pikepdf.Name("/DeviceRGB")
        jstream["/BitsPerComponent"] = 8
        jstream["/Filter"] = pikepdf.Name("/DCTDecode")
        page.obj["/Resources"] = pikepdf.Dictionary(
            XObject=pikepdf.Dictionary(ImJ=pdf_jpg.make_indirect(jstream))
        )
        page.obj["/Contents"] = pdf_jpg.make_stream(
            b"q 400 0 0 200 50 450 cm /ImJ Do Q\nq 0 0 0 rg 100 500 200 80 re f Q\n"
        )
        jpg_path = tmp_path / "sparse_jpeg_dirty.pdf"
        pdf_jpg.save(str(jpg_path))
        res_jpg = verify_image_redaction(
            jpg_path,
            [
                RedactionTarget(
                    region_id="550e8400-e29b-41d4-a716-446655440112",
                    page_number=1,
                    rect=VisualRect(100.0, 212.0, 300.0, 292.0),
                )
            ],
        )
        assert res_jpg.status == "FAIL"
        assert any(f.category == "RASTER_UNREDACTED_PIXELS" for f in res_jpg.findings)

    def test_nested_form_inherits_page_resources_and_bool_cm_fails_closed(
        self, tmp_path: Path
    ) -> None:
        """Form without /Resources resolves page XObjects; bool cm operand fails closed."""
        img = Image.new("RGB", (400, 200), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        for x in range(60, 240, 12):
            draw.line([(x, 80), (x + 6, 140)], fill=(0, 0, 0), width=3)

        pdf = pikepdf.Pdf.new()
        page = pdf.add_blank_page(page_size=(612.0, 792.0))
        img_xobj = _make_rgb_image_stream(pdf, img)
        # Nested Form XObject intentionally omits /Resources so it must inherit from page.
        form = pdf.make_stream(b"q 400 0 0 200 50 450 cm /Im0 Do Q\n")
        form["/Type"] = pikepdf.Name("/XObject")
        form["/Subtype"] = pikepdf.Name("/Form")
        form["/BBox"] = pikepdf.Array([0, 0, 612, 792])
        page.obj["/Resources"] = pikepdf.Dictionary(
            XObject=pikepdf.Dictionary(Im0=img_xobj, Fm0=pdf.make_indirect(form))
        )
        page.obj["/Contents"] = pdf.make_stream(
            b"q /Fm0 Do Q\nq 0 0 0 rg 100 500 200 80 re f Q\n"
        )
        form_path = tmp_path / "nested_form_no_res.pdf"
        pdf.save(str(form_path))
        target = RedactionTarget(
            region_id="550e8400-e29b-41d4-a716-446655440113",
            page_number=1,
            rect=VisualRect(100.0, 212.0, 300.0, 292.0),
        )
        res_form = verify_image_redaction(form_path, [target])
        assert res_form.status == "FAIL"
        assert any(f.category == "RASTER_UNREDACTED_PIXELS" for f in res_form.findings)

        # Boolean operand inside cm matrix must fail closed (INCONCLUSIVE).
        pdf_bool = pikepdf.Pdf.new()
        bp = pdf_bool.add_blank_page(page_size=(612.0, 792.0))
        bp.obj["/Contents"] = pdf_bool.make_stream(b"q true 0 0 1 0 0 cm Q\n")
        bool_path = tmp_path / "bool_cm.pdf"
        pdf_bool.save(str(bool_path))
        res_bool = verify_image_redaction(bool_path, [target])
        assert res_bool.status == "INCONCLUSIVE"
        assert any(f.category == "INVALID_CTM_OPERANDS" for f in res_bool.findings)


class TestVer04PageIntegrityCheck:
    """VER-04 pikepdf page count, CropBox, /Rotate, and /UserUnit verification."""

    def test_matching_multipage_rotated_cropbox_userunit_passes(self, tmp_path: Path) -> None:
        pdf_path = tmp_path / "multi_geom.pdf"
        pdf = pikepdf.Pdf.new()
        p1 = pdf.add_blank_page(page_size=(612.0, 792.0))
        p1.obj["/CropBox"] = pikepdf.Array([20.0, 30.0, 592.0, 762.0])
        p2 = pdf.add_blank_page(page_size=(595.0, 842.0))
        p2.obj["/Rotate"] = 90
        p2.obj["/UserUnit"] = 2.0
        pdf.save(str(pdf_path))

        expected = extract_expected_page_specs(pdf_path)
        assert len(expected) == 2
        assert expected[1].rotation == 90
        assert expected[1].user_unit == pytest.approx(2.0)
        assert expected[1].visual_width == pytest.approx(842.0 * 2.0)
        assert expected[1].visual_height == pytest.approx(595.0 * 2.0)

        result = verify_page_integrity(pdf_path, expected)
        assert result.status == "PASS"
        assert result.leak_count == 0
        assert result.metadata["pages_checked"] == 2

    def test_page_count_rotation_userunit_and_dimension_mismatches_fail(
        self, tmp_path: Path
    ) -> None:
        pdf_path = tmp_path / "single.pdf"
        pdf = pikepdf.Pdf.new()
        pdf.add_blank_page(page_size=(612.0, 792.0))
        pdf.save(str(pdf_path))

        # 1. Tolerance <= 1.5pt passes; > 1.5pt fails.
        within_tol = [ExpectedPageSpec(page_number=1, visual_width=613.2, visual_height=791.0)]
        assert verify_page_integrity(pdf_path, within_tol).status == "PASS"

        beyond_tol = [ExpectedPageSpec(page_number=1, visual_width=615.0, visual_height=792.0)]
        res_dim = verify_page_integrity(pdf_path, beyond_tol)
        assert res_dim.status == "FAIL"
        assert any(f.category == "PAGE_DIMENSIONS_MISMATCH" for f in res_dim.findings)

        # 2. Rotation mismatch fails.
        rot_mismatch = [
            ExpectedPageSpec(page_number=1, visual_width=612.0, visual_height=792.0, rotation=90)
        ]
        res_rot = verify_page_integrity(pdf_path, rot_mismatch)
        assert res_rot.status == "FAIL"
        assert any(f.category == "PAGE_ROTATION_MISMATCH" for f in res_rot.findings)

        # 3. UserUnit mismatch fails.
        uu_mismatch = [
            ExpectedPageSpec(page_number=1, visual_width=612.0, visual_height=792.0, user_unit=2.0)
        ]
        res_uu = verify_page_integrity(pdf_path, uu_mismatch)
        assert res_uu.status == "FAIL"
        assert any(f.category == "PAGE_USER_UNIT_MISMATCH" for f in res_uu.findings)

        # 4. Page count mismatch fails.
        count_mismatch = [
            ExpectedPageSpec(page_number=1, visual_width=612.0, visual_height=792.0),
            ExpectedPageSpec(page_number=2, visual_width=612.0, visual_height=792.0),
        ]
        res_cnt = verify_page_integrity(pdf_path, count_mismatch)
        assert res_cnt.status == "FAIL"
        assert any(f.category == "PAGE_COUNT_MISMATCH" for f in res_cnt.findings)

    def test_empty_expected_pages_fails_closed_inconclusive(self, tmp_path: Path) -> None:
        fixture = create_clean_pdf(tmp_path / "clean_ver04.pdf")
        result = verify_page_integrity(fixture.path, [])
        assert result.status == "INCONCLUSIVE"
        assert any(f.category == "MISSING_EXPECTED_PAGES" for f in result.findings)

    def test_fractional_rotate_and_user_unit_scaled_cropbox_shift_fail(
        self, tmp_path: Path
    ) -> None:
        frac_pdf = tmp_path / "frac_rotate.pdf"
        pdf = pikepdf.Pdf.new()
        p = pdf.add_blank_page(page_size=(612.0, 792.0))
        p.obj["/Rotate"] = 90.5
        pdf.save(str(frac_pdf))
        res_frac = verify_page_integrity(
            frac_pdf,
            [ExpectedPageSpec(page_number=1, visual_width=792.0, visual_height=612.0, rotation=90)],
        )
        assert res_frac.status == "FAIL"
        assert any(f.category == "INVALID_PAGE_GEOMETRY" for f in res_frac.findings)

        # With UserUnit=2.0, a 1.0 raw-unit CropBox shift equals 2.0 pt (> 1.5 pt tolerance).
        uu_pdf = tmp_path / "uu_shift.pdf"
        pdf2 = pikepdf.Pdf.new()
        p2 = pdf2.add_blank_page(page_size=(612.0, 792.0))
        p2.obj["/UserUnit"] = 2.0
        p2.obj["/CropBox"] = pikepdf.Array([1.0, 0.0, 611.0, 792.0])
        pdf2.save(str(uu_pdf))
        expected_uu = [
            ExpectedPageSpec(
                page_number=1,
                visual_width=1220.0,
                visual_height=1584.0,
                user_unit=2.0,
                cropbox=(0.0, 0.0, 610.0, 792.0),
            )
        ]
        res_uu = verify_page_integrity(uu_pdf, expected_uu)
        assert res_uu.status == "FAIL"
        assert any(f.category == "PAGE_CROPBOX_MISMATCH" for f in res_uu.findings)


class TestVer06PiiRescanCheck:
    """VER-06 outside-target PII rescan, REJECTED suppression, and fail-closed ML handling."""

    def test_clean_residual_text_passes(self) -> None:
        pages = [ExtractedPageText(page_number=1, text="General public summary with no PII.")]
        ml = _FakeMlClient(findings_by_substring={})
        result = verify_pii_rescan(pages, ml_client=ml)
        assert result.status == "PASS"
        assert result.leak_count == 0
        assert result.metadata["keep_review_locked"] is False
        assert result.metadata["ml_calls"] == 1

    def test_unapproved_pii_outside_targets_fails_with_zero_raw_text_and_keeps_locked(
        self,
    ) -> None:
        secret_phone = "0912345678"
        pages = [
            ExtractedPageText(
                page_number=1,
                text=f"Header info. Contact {secret_phone} for follow-up.",
            )
        ]
        ml = _FakeMlClient(findings_by_substring={secret_phone: ("CONTACT", "TELEPHONENUM")})
        result = verify_pii_rescan(pages, ml_client=ml)

        assert result.status == "FAIL"
        assert result.leak_count == 1
        assert result.metadata["keep_review_locked"] is True
        finding = result.findings[0]
        assert finding.category == "UNREDACTED_PII_OUTSIDE_TARGETS"
        assert finding.page_number == 1
        assert finding.text_sha256 == sha256_text(secret_phone)
        assert finding.char_count == len(secret_phone)
        # Strictly zero raw PII text in serialized report.
        assert secret_phone not in json.dumps(result.to_dict())

    def test_rejected_span_suppressed_only_when_content_unchanged(self) -> None:
        token = "0988776655"
        page_text = f"Customer hotline {token} is public support."
        start = page_text.index(token)
        end = start + len(token)

        rejected = RejectedRegionSpec(
            page_number=1,
            text_sha256=sha256_text(token),
            canonical_group="CONTACT",
            context_sha256=compute_rejected_context_sha256(page_text, start, end),
            page_content_sha256=sha256_text(page_text),
        )
        ml = _FakeMlClient(findings_by_substring={token: ("CONTACT", "TELEPHONENUM")})

        # Unchanged content => suppressed => PASS.
        res_pass = verify_pii_rescan(
            [ExtractedPageText(page_number=1, text=page_text)],
            ml_client=ml,
            rejected_regions=[rejected],
        )
        assert res_pass.status == "PASS"
        assert res_pass.metadata["suppressed_rejected_count"] == 1

        # Modified page content => suppression MUST NOT apply => FAIL.
        changed_text = f"Private director mobile {token} do not publish."
        res_fail = verify_pii_rescan(
            [ExtractedPageText(page_number=1, text=changed_text)],
            ml_client=ml,
            rejected_regions=[rejected],
        )
        assert res_fail.status == "FAIL"
        assert res_fail.metadata["suppressed_rejected_count"] == 0
        assert token not in json.dumps(res_fail.to_dict())

    def test_ml_outage_or_missing_client_fails_closed_inconclusive(self) -> None:
        pages = [ExtractedPageText(page_number=1, text="Some residual text 0912345678")]

        res_missing = verify_pii_rescan(pages, ml_client=None)
        assert res_missing.status == "INCONCLUSIVE"
        assert any(f.category == "ML_CLIENT_MISSING" for f in res_missing.findings)

        for exc in (
            MlServiceUnavailableError("connection refused"),
            MlServiceAuthError("invalid token", status_code=401),
        ):
            res_err = verify_pii_rescan(pages, ml_client=_FakeMlClient(raise_exc=exc))
            assert res_err.status == "INCONCLUSIVE"
            assert any(f.category == "ML_SERVICE_UNAVAILABLE" for f in res_err.findings)
            assert res_err.metadata["keep_review_locked"] is True

        # Omitted block in ML response also fails closed.
        res_incomplete = verify_pii_rescan(
            pages, ml_client=_FakeMlClient(omit_last_block=True)
        )
        assert res_incomplete.status == "INCONCLUSIVE"
        assert any(f.category == "ML_INCOMPLETE_RESPONSE" for f in res_incomplete.findings)

    def test_degraded_ml_fails_closed_and_partial_response_preserves_confirmed_fail(
        self,
    ) -> None:
        token = "0912345678"
        # Degraded ML with zero leaks must return INCONCLUSIVE (never PASS).
        res_deg_clean = verify_pii_rescan(
            [ExtractedPageText(page_number=1, text="General document text")],
            ml_client=_FakeMlClient(degraded=True),
        )
        assert res_deg_clean.status == "INCONCLUSIVE"
        assert any(f.category == "ML_SERVICE_DEGRADED" for f in res_deg_clean.findings)

        # Degraded ML with a confirmed leak must still return FAIL.
        res_deg_leak = verify_pii_rescan(
            [ExtractedPageText(page_number=1, text=f"Call {token} now.")],
            ml_client=_FakeMlClient({token: ("CONTACT", "TELEPHONENUM")}, degraded=True),
        )
        assert res_deg_leak.status == "FAIL"
        assert res_deg_leak.leak_count == 1

        # Incomplete batch response (2 pages submitted, page 2 omitted, page 1 has leak) => FAIL wins!
        res_partial_leak = verify_pii_rescan(
            [
                ExtractedPageText(page_number=1, text=f"Page 1 leak {token}"),
                ExtractedPageText(page_number=2, text="Page 2 text"),
            ],
            ml_client=_FakeMlClient({token: ("CONTACT", "TELEPHONENUM")}, omit_last_block=True),
            expected_page_count=2,
        )
        assert res_partial_leak.status == "FAIL"
        assert res_partial_leak.leak_count == 1
        assert any(f.category == "ML_INCOMPLETE_RESPONSE" for f in res_partial_leak.findings)

    def test_single_rejected_spec_is_one_to_one_and_requires_anchor(self) -> None:
        token = "0988776655"
        # RejectedRegionSpec without context_sha256 or page_content_sha256 must be rejected.
        with pytest.raises(ValidationError):
            RejectedRegionSpec(page_number=1, text_sha256=sha256_text(token))

        page_text = f"Hotline {token} and secondary copy {token} on same page."
        rejected_once = RejectedRegionSpec(
            page_number=1,
            text_sha256=sha256_text(token),
            canonical_group="CONTACT",
            page_content_sha256=sha256_text(page_text),
        )
        res = verify_pii_rescan(
            [ExtractedPageText(page_number=1, text=page_text)],
            ml_client=_FakeMlClient({token: ("CONTACT", "TELEPHONENUM")}),
            rejected_regions=[rejected_once],
        )
        assert res.status == "FAIL"
        assert res.metadata["suppressed_rejected_count"] == 1
        assert res.leak_count == 1

        # Repeating the same region_id twice must NOT suppress two occurrences.
        dup_id = "550e8400-e29b-41d4-a716-446655440201"
        rej_dup = RejectedRegionSpec(
            page_number=1,
            region_id=dup_id,
            text_sha256=sha256_text(token),
            canonical_group="CONTACT",
            page_content_sha256=sha256_text(page_text),
        )
        res_dup = verify_pii_rescan(
            [ExtractedPageText(page_number=1, text=page_text)],
            ml_client=_FakeMlClient({token: ("CONTACT", "TELEPHONENUM")}),
            rejected_regions=[rej_dup, rej_dup],
        )
        assert res_dup.status == "FAIL"
        assert res_dup.metadata["suppressed_rejected_count"] == 1
        assert res_dup.leak_count == 1

    def test_empty_or_incomplete_extracted_pages_and_raw_error_string_fail_closed(self) -> None:
        ml = _FakeMlClient()
        res_empty = verify_pii_rescan([], ml_client=ml)
        assert res_empty.status == "INCONCLUSIVE"
        assert any(f.category == "EMPTY_EXTRACTED_PAGES" for f in res_empty.findings)

        # Non-contiguous pages ([2] or [1, 3]) must fail closed even without expected_page_count.
        for bad_pages in (
            [ExtractedPageText(page_number=2, text="Skipped page 1")],
            [
                ExtractedPageText(page_number=1, text="Page 1"),
                ExtractedPageText(page_number=3, text="Skipped page 2"),
            ],
        ):
            res_gap = verify_pii_rescan(bad_pages, ml_client=ml)
            assert res_gap.status == "INCONCLUSIVE"
            assert any(f.category == "INCOMPLETE_EXTRACTED_PAGES" for f in res_gap.findings)

        res_partial = verify_pii_rescan(
            [ExtractedPageText(page_number=1, text="Only page 1")],
            ml_client=ml,
            expected_page_count=2,
        )
        assert res_partial.status == "INCONCLUSIVE"
        assert any(f.category == "INCOMPLETE_EXTRACTED_PAGES" for f in res_partial.findings)

        # Caller-supplied extraction_error (even identifier-shaped like Contact_0912345678)
        # must be normalized unless it is in the explicit allowlist.
        for raw_err in ("PDFError: secret 0912345678 failed", "Contact_0912345678"):
            res_err = verify_pii_rescan([], ml_client=ml, extraction_error=raw_err)
            assert res_err.status == "INCONCLUSIVE"
            serialized = json.dumps(res_err.to_dict())
            assert "0912345678" not in serialized
            assert res_err.metadata["error_type"] == "ExtractionError"

    def test_extract_and_rescan_pdf_wrapper(self, tmp_path: Path) -> None:
        fixture = create_clean_pdf(tmp_path / "clean_ver06.pdf")
        pages, err = extract_residual_page_texts(fixture.path)
        assert err is None
        assert len(pages) == 1
        assert "SYNTHETIC-SAFE-HEADER-001" in pages[0].text

        res_clean = verify_pdf_pii_rescan(fixture.path, ml_client=_FakeMlClient())
        assert res_clean.status == "PASS"

        res_leak = verify_pdf_pii_rescan(
            fixture.path,
            ml_client=_FakeMlClient({"SYNTHETIC-SAFE-FOOTER-002": ("ID", "SYNTHETIC_ID")}),
        )
        assert res_leak.status == "FAIL"
        assert "SYNTHETIC-SAFE-FOOTER-002" not in json.dumps(res_leak.to_dict())


class TestVer05RunnerAndSandboxCli:
    """VER-05 full suite orchestration, require_full_suite fail-closed, and CLI sandbox."""

    def test_full_suite_runner_ver01_to_ver06_passes_and_matches_api_schema(
        self, tmp_path: Path
    ) -> None:
        fixture = create_clean_pdf(tmp_path / "clean_full_suite.pdf")
        expected_pages = extract_expected_page_specs(fixture.path)
        ml = _FakeMlClient()

        summary = run_verification(
            fixture.path,
            fixture.targets,
            expected_page_boxes=expected_pages,
            ml_client=ml,
            require_full_suite=True,
        )
        assert summary.overall_status == "PASS"
        assert summary.verifier_version == VERIFIER_VERSION == "2.0.0"
        assert set(summary.checks.keys()) == {"VER-01", "VER-02", "VER-03", "VER-04", "VER-06"}
        assert all(c.status == "PASS" for c in summary.checks.values())

        details = summary.to_report_details()
        api_resp = VerificationReportResponse(
            report_id="rep-full-1",
            export_id="exp-full-1",
            document_id="doc-full-1",
            revision_no=1,
            overall_status=summary.overall_status,
            details=details,
            created_at="2026-12-19T00:00:00+00:00",
        )
        assert api_resp.overall_status == "PASS"
        assert api_resp.details["verifier_version"] == "2.0.0"

    def test_require_full_suite_fails_closed_when_expected_pages_or_ml_missing(
        self, tmp_path: Path
    ) -> None:
        fixture = create_clean_pdf(tmp_path / "clean_missing_full.pdf")
        summary = run_verification(
            fixture.path,
            fixture.targets,
            require_full_suite=True,
        )
        assert summary.overall_status == "INCONCLUSIVE"
        assert summary.checks["VER-04"].status == "INCONCLUSIVE"
        assert summary.checks["VER-06"].status == "INCONCLUSIVE"

    def test_cli_sandbox_entrypoint_supports_plan_and_be06_flags_with_zero_pymupdf(
        self, tmp_path: Path
    ) -> None:
        fixture = create_clean_pdf(tmp_path / "cli_clean.pdf")
        expected_pages = extract_expected_page_specs(fixture.path)

        targets_file = tmp_path / "targets.json"
        expected_file = tmp_path / "expected_pages.json"
        output_file = tmp_path / "report.json"
        extracted_file = tmp_path / "extracted_text.json"

        targets_file.write_text(
            json.dumps([t.model_dump(mode="json") for t in fixture.targets]),
            encoding="utf-8",
        )
        expected_file.write_text(
            json.dumps([p.model_dump(mode="json") for p in expected_pages]),
            encoding="utf-8",
        )

        # Invoke CLI using plan flags (--targets, --output, --extracted-text-out).
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "app.verification.cli",
                "--input",
                str(fixture.path),
                "--targets",
                str(targets_file),
                "--expected-pages",
                str(expected_file),
                "--output",
                str(output_file),
                "--extracted-text-out",
                str(extracted_file),
                "--require-sandbox-suite",
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"CLI failed:\n{proc.stderr}"
        report = json.loads(output_file.read_text(encoding="utf-8"))
        assert report["overall_status"] == "PASS"
        assert set(report["checks"].keys()) == {"VER-01", "VER-02", "VER-03", "VER-04"}

        extracted = json.loads(extracted_file.read_text(encoding="utf-8"))
        assert extracted["text_extraction_error"] is None
        assert len(extracted["pages"]) == 1
        assert "SYNTHETIC-SAFE-HEADER-001" in extracted["pages"][0]["text"]

        # Verify BE-06 compatible alias flags (--targets-json, --output-json, --extract-text-json).
        output_alias = tmp_path / "report_alias.json"
        extracted_alias = tmp_path / "extracted_alias.json"
        proc_alias = subprocess.run(
            [
                sys.executable,
                "-m",
                "app.verification.cli",
                "--input",
                str(fixture.path),
                "--targets-json",
                str(targets_file),
                "--output-json",
                str(output_alias),
                "--extract-text-json",
                str(extracted_alias),
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_alias.returncode == 0, f"CLI alias call failed:\n{proc_alias.stderr}"
        alias_report = json.loads(output_alias.read_text(encoding="utf-8"))
        assert alias_report["overall_status"] == "PASS"

        # Verify --require-sandbox-suite fails closed without --expected-pages.
        output_strict = tmp_path / "report_strict.json"
        proc_strict = subprocess.run(
            [
                sys.executable,
                "-m",
                "app.verification.cli",
                "--input",
                str(fixture.path),
                "--targets",
                str(targets_file),
                "--output",
                str(output_strict),
                "--require-sandbox-suite",
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_strict.returncode == 0
        strict_report = json.loads(output_strict.read_text(encoding="utf-8"))
        assert strict_report["overall_status"] == "INCONCLUSIVE"
        assert strict_report["checks"]["VER-04"]["status"] == "INCONCLUSIVE"

        # Aliased --output == --extracted-text-out must fail without overwriting report with plaintext.
        aliased_out = tmp_path / "aliased.json"
        proc_aliased = subprocess.run(
            [
                sys.executable,
                "-m",
                "app.verification.cli",
                "--input",
                str(fixture.path),
                "--targets",
                str(targets_file),
                "--output",
                str(aliased_out),
                "--extracted-text-out",
                str(aliased_out),
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_aliased.returncode == 2
        assert not aliased_out.exists()

        # Hard-linked output & extracted-text paths sharing the same inode must also be rejected.
        hardlink_a = tmp_path / "hardlink_a.json"
        hardlink_b = tmp_path / "hardlink_b.json"
        hardlink_a.write_text("{}", encoding="utf-8")
        os.link(hardlink_a, hardlink_b)
        proc_hardlink = subprocess.run(
            [
                sys.executable,
                "-m",
                "app.verification.cli",
                "--input",
                str(fixture.path),
                "--targets",
                str(targets_file),
                "--output",
                str(hardlink_a),
                "--extracted-text-out",
                str(hardlink_b),
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_hardlink.returncode == 2
        assert hardlink_a.read_text(encoding="utf-8") == "{}"

        # Invalid targets JSON with PII-shaped input must NOT reflect raw input to stderr.
        bad_targets = tmp_path / "bad_targets.json"
        pii_sentinel = "0912345678_LEAKED_ID"
        bad_targets.write_text(
            json.dumps(
                [
                    {
                        "region_id": f"{pii_sentinel}\nctrl",
                        "page_number": 1,
                        "rect": {"x0": 10, "y0": 10, "x1": 50, "y1": 50},
                    }
                ]
            ),
            encoding="utf-8",
        )
        proc_bad = subprocess.run(
            [
                sys.executable,
                "-m",
                "app.verification.cli",
                "--input",
                str(fixture.path),
                "--targets",
                str(bad_targets),
                "--output",
                str(tmp_path / "bad_out.json"),
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_bad.returncode == 2
        assert pii_sentinel not in proc_bad.stderr
        assert "0912345678" not in proc_bad.stderr

    def test_runtime_meta_path_blocker_covers_all_ver02_ver04_ver05_ver06_cli(
        self, tmp_path: Path
    ) -> None:
        fixture = create_clean_pdf(tmp_path / "clean_meta_all.pdf")
        fake_overlay = create_fake_overlay_pdf(tmp_path / "fake_meta_all.pdf")
        probe = f"""
import sys
from pathlib import Path

class _BlockPyMuPDF:
    def find_spec(self, fullname, path=None, target=None):
        low = fullname.lower()
        if low in ("fitz", "pymupdf") or low.startswith(("fitz.", "pymupdf.")):
            raise AssertionError(f"Forbidden import: {{fullname}}")
        return None

sys.meta_path.insert(0, _BlockPyMuPDF())

from app.contracts.geometry import VisualRect
from app.verification import (
    RedactionTarget,
    extract_expected_page_specs,
    extract_residual_page_texts,
    run_verification,
    verify_image_redaction,
    verify_page_integrity,
)
from app.verification import cli as ver_cli

clean_path = Path({str(fixture.path)!r})
fake_path = Path({str(fake_overlay.path)!r})
targets = [RedactionTarget(region_id="550e8400-e29b-41d4-a716-446655440099", page_number=1, rect=VisualRect(72.0, 180.0, 340.0, 210.0))]

expected = extract_expected_page_specs(clean_path)
assert verify_page_integrity(clean_path, expected).status == "PASS"
assert verify_image_redaction(clean_path, targets).status == "PASS"
pages, err = extract_residual_page_texts(clean_path)
assert err is None and len(pages) == 1
assert run_verification(clean_path, targets, expected_page_boxes=expected).overall_status == "PASS"
assert run_verification(fake_path, targets, expected_page_boxes=expected).overall_status == "FAIL"
assert hasattr(ver_cli, "run_cli_verification")
assert "fitz" not in sys.modules and "pymupdf" not in sys.modules
"""
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Meta-path isolation failed:\n{proc.stderr}"


class TestDependencyIsolationAndData05Integration:
    """Verify worker ML-dependency isolation, CI tooling, and auto-enabled 13/13 DATA-05 gate."""

    def test_requirements_and_ci_tooling_isolation(self) -> None:
        base_req = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
        ml_req = (REPO_ROOT / "requirements-ml.txt").read_text(encoding="utf-8").lower()
        ci_yml = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

        for ml_pkg in ("spacy", "pyvi", "huggingface-hub"):
            assert ml_pkg not in base_req, f"ML package {ml_pkg} must not be in requirements.txt"
            assert ml_pkg in ml_req, f"ML package {ml_pkg} must be declared in requirements-ml.txt"

        for img_pkg in ("pillow", "numpy", "opencv-python-headless"):
            assert img_pkg in base_req, f"Worker image package {img_pkg} missing from requirements.txt"

        for tool in ("qpdf", "poppler-utils", "tesseract-ocr", "tesseract-ocr-vie", "tesseract-ocr-eng"):
            assert tool in ci_yml, f"CI workflow must install {tool}"

    @pytest.mark.skipif(
        not DATA05_MANIFEST.is_file(),
        reason="DATA-05 adversarial suite (evaluation/adversarial_suite/manifest.json) not yet merged on main",
    )
    def test_data05_adv12_fake_overlay_fails_ver01_to_ver06(self) -> None:
        """ADV-12 fake black overlay must always FAIL independent verification."""
        manifest = json.loads(DATA05_MANIFEST.read_text(encoding="utf-8"))
        adv12 = next(
            item
            for item in manifest["fixtures"]
            if str(item.get("fixture_id") or item.get("id") or "").upper() == "ADV-12"
        )
        pdf_path = DATA05_MANIFEST.parent / "pdfs" / adv12["filename"]
        targets = _targets_from_data05_annotation(adv12)
        expected = extract_expected_page_specs(pdf_path)

        summary = run_verification(
            pdf_path,
            targets,
            expected_page_boxes=expected,
            ml_client=_FakeMlClient(),
            require_full_suite=True,
        )
        assert summary.overall_status == "FAIL", f"ADV-12 must FAIL verification: {summary}"

    @pytest.mark.skipif(
        not (DATA05_MANIFEST.is_file() and HAS_REDACTION_ENGINE),
        reason="Requires both DATA-05 fixtures and RED-01..07 (app.redaction) merged on main",
    )
    def test_data05_full_13_redaction_then_verification_pipeline(self, tmp_path: Path) -> None:
        """End-to-end RED-01..07 -> VER-01..06 across all 13/13 DATA-05 fixtures."""
        from app.redaction.engine import redact_pdf  # type: ignore[import-not-found]
        from app.redaction.validator import (  # type: ignore[import-not-found]
            RedactionRegionInput,
            RedactionRequest,
        )

        manifest = json.loads(DATA05_MANIFEST.read_text(encoding="utf-8"))
        fixtures = manifest["fixtures"]
        assert len(fixtures) == 13

        for item in fixtures:
            fixture_id = str(item.get("fixture_id") or item.get("id") or "").upper()
            pdf_path = DATA05_MANIFEST.parent / "pdfs" / item["filename"]
            targets = _targets_from_data05_annotation(item)
            expected_pages = extract_expected_page_specs(pdf_path)

            if fixture_id == "ADV-12":
                # ADV-12 is a pre-built fake-black-overlay PDF that must FAIL verification directly.
                summary = run_verification(
                    pdf_path,
                    targets,
                    expected_page_boxes=expected_pages,
                    ml_client=_FakeMlClient(),
                    require_full_suite=True,
                )
                assert summary.overall_status == "FAIL", f"{fixture_id} must FAIL: {summary}"
                continue

            out_pdf = tmp_path / f"{fixture_id}_redacted.pdf"
            req = RedactionRequest(
                document_id=f"doc-{fixture_id.lower()}",
                revision_id=f"rev-{fixture_id.lower()}",
                revision_no=1,
                revision_status="LOCKED",
                regions=[
                    RedactionRegionInput(
                        region_id=t.region_id,
                        page_number=t.page_number,
                        visual_rects=[[t.rect.x0, t.rect.y0, t.rect.x1, t.rect.y1]],
                        status="ACCEPTED",
                    )
                    for t in targets
                ],
            )
            redact_pdf(input_pdf=pdf_path, output_pdf=out_pdf, request=req)
            summary = run_verification(
                out_pdf,
                targets,
                expected_page_boxes=expected_pages,
                ml_client=_FakeMlClient(),
                require_full_suite=True,
            )
            assert summary.overall_status == "PASS", f"{fixture_id} failed VER-01..06: {summary}"


def _targets_from_data05_annotation(annotation: Dict[str, Any]) -> List[RedactionTarget]:
    """Parse RedactionTarget objects from a DATA-05 fixture annotation JSON."""
    targets: List[RedactionTarget] = []
    raw_regions = annotation.get("targets") or annotation.get("regions") or []
    for idx, entry in enumerate(raw_regions):
        region_id = str(entry.get("region_id") or f"data05-reg-{idx}")
        page_number = int(entry.get("page_number") or entry.get("page") or 1)
        raw_rects = entry.get("visual_rects")
        if raw_rects:
            for r_idx, rect in enumerate(raw_rects):
                targets.append(
                    RedactionTarget(
                        region_id=f"{region_id}-{r_idx}" if len(raw_rects) > 1 else region_id,
                        page_number=page_number,
                        rect=_parse_visual_rect(rect),
                    )
                )
        elif "rect" in entry or "visual_rect" in entry or "bbox" in entry:
            rect_val = entry.get("rect") or entry.get("visual_rect") or entry.get("bbox")
            targets.append(
                RedactionTarget(
                    region_id=region_id,
                    page_number=page_number,
                    rect=_parse_visual_rect(rect_val),
                )
            )
    return targets


def _parse_visual_rect(raw: Any) -> VisualRect:
    if isinstance(raw, dict):
        return VisualRect(
            x0=float(raw["x0"]),
            y0=float(raw["y0"]),
            x1=float(raw["x1"]),
            y1=float(raw["y1"]),
        )
    return VisualRect(
        x0=float(raw[0]),
        y0=float(raw[1]),
        x1=float(raw[2]),
        y1=float(raw[3]),
    )
