"""Tests for OCR-06 (layout reading order), OCR-08 (page quality gate), and OCR-09 (mixed pipeline)."""

from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path
from typing import List

import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFont

from app.contracts.document_ir import (
    PageClassification,
    PageQuality,
    TokenIR,
)
from app.contracts.geometry import VisualRect
from app.contracts.ml_service import DetectedSpanDTO
from app.ocr import (
    ALLOWED_PAGE_WARNING_CODES,
    detect_layout_blocks,
    evaluate_page_quality,
    fuse_mixed_tokens,
    is_garbled_text,
    map_entities_to_regions,
    normalize_tokens_to_page_text,
    process_page_to_ir,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
GOLD_PDF_DIR = REPO_ROOT / "evaluation" / "gold_suite" / "pdfs"


def _make_tok(
    idx: int,
    text: str,
    bbox: tuple[float, float, float, float],
    *,
    source: str = "native",
    conf: float | None = None,
) -> TokenIR:
    return TokenIR(
        token_id=idx,
        text=text,
        char_start=0,
        char_end=len(text),
        visual_bbox=list(bbox),
        source=source,
        ocr_confidence=conf,
    )


def test_lazy_import_isolation_keeps_fitz_and_cv2_unloaded() -> None:
    code = (
        "import sys, app.ocr, app.ocr.layout_order, app.ocr.quality; "
        "bad = [m for m in ('fitz', 'pymupdf', 'cv2') if m in sys.modules]; "
        "assert not bad, bad"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


class TestOcr06LayoutOrder:
    def test_two_column_page_with_header_and_footer_does_not_interleave_columns(self) -> None:
        # Interleaved Y order: header, col1 row1, col2 row1, col1 row2, col2 row2, col1 row3, col2 row3, footer
        raw_tokens = [
            _make_tok(0, "HOP", (180.0, 40.0, 220.0, 54.0)),
            _make_tok(1, "DONG", (226.0, 40.0, 276.0, 54.0)),
            _make_tok(2, "LAO", (282.0, 40.0, 320.0, 54.0)),
            _make_tok(3, "DONG", (326.0, 40.0, 380.0, 54.0)),
            # Row 1: Left column vs Right column at identical Y=110..122
            _make_tok(4, "BenA:", (60.0, 110.0, 105.0, 122.0)),
            _make_tok(5, "NguyenVanAn", (110.0, 110.0, 210.0, 122.0)),
            _make_tok(6, "BenB:", (330.0, 110.0, 375.0, 122.0)),
            _make_tok(7, "TranThiBinh", (380.0, 110.0, 480.0, 122.0)),
            # Row 2: Y=130..142
            _make_tok(8, "CCCD_A:", (60.0, 130.0, 115.0, 142.0)),
            _make_tok(9, "079095001234", (120.0, 130.0, 220.0, 142.0)),
            _make_tok(10, "CCCD_B:", (330.0, 130.0, 385.0, 142.0)),
            _make_tok(11, "001196005678", (390.0, 130.0, 490.0, 142.0)),
            # Row 3: Y=150..162
            _make_tok(12, "EmailA:", (60.0, 150.0, 110.0, 162.0)),
            _make_tok(13, "an@example.vn", (115.0, 150.0, 225.0, 162.0)),
            _make_tok(14, "EmailB:", (330.0, 150.0, 380.0, 162.0)),
            _make_tok(15, "binh@example.vn", (385.0, 150.0, 505.0, 162.0)),
            # Full-width footer bridging gutter
            _make_tok(16, "Trang", (240.0, 760.0, 285.0, 772.0)),
            _make_tok(17, "1/1", (290.0, 760.0, 320.0, 772.0)),
        ]

        norm = normalize_tokens_to_page_text(raw_tokens)
        for idx, tok in enumerate(norm.tokens):
            assert tok.token_id == idx
            assert norm.text[tok.char_start : tok.char_end] == tok.text

        # Left column tokens must all precede right column tokens
        pos_an = norm.text.index("NguyenVanAn")
        pos_email_a = norm.text.index("an@example.vn")
        pos_binh = norm.text.index("TranThiBinh")
        pos_footer = norm.text.index("Trang 1/1")
        assert 0 < pos_an < pos_email_a < pos_binh < pos_footer

        # ML-08 region mapping on right-column entity remains exact
        span_start = norm.text.index("001196005678")
        span_end = span_start + len("001196005678")
        mapped = map_entities_to_regions(
            [
                DetectedSpanDTO(
                    entity_id="ent-col2",
                    start=span_start,
                    end=span_end,
                    raw_label="NATIONAL_ID",
                    canonical_group="ID_NUMBER",
                    score=0.99,
                    source="rule",
                    model_version="1.0.0",
                )
            ],
            norm.tokens,
            visual_width=595.0,
            visual_height=842.0,
        )
        assert len(mapped.regions) == 1
        rx0, ry0, rx1, ry1 = mapped.regions[0].visual_rects[0]
        assert rx0 == pytest.approx(390.0, abs=2.0)
        assert ry0 == pytest.approx(130.0, abs=2.0)
        assert rx1 == pytest.approx(490.0, abs=2.0)
        assert ry1 == pytest.approx(142.0, abs=2.0)

    def test_four_column_table_grid_orders_row_major(self) -> None:
        rects: List[VisualRect] = []
        labels: List[str] = []
        xs = [(50.0, 110.0), (160.0, 230.0), (280.0, 350.0), (400.0, 480.0)]
        for row_i, y in enumerate((100.0, 125.0, 150.0)):
            for col_i, (x0, x1) in enumerate(xs):
                rects.append(VisualRect(x0, y, x1, y + 12.0))
                labels.append(f"R{row_i}C{col_i}")

        blocks = detect_layout_blocks(rects)
        ordered = [labels[i] for b in blocks for line in b.lines for i in line]
        assert ordered == [f"R{r}C{c}" for r in range(3) for c in range(4)]


class TestOcr08PageQuality:
    def test_low_confidence_garbled_and_pii_free_warning_sanitization(self) -> None:
        toks = [
            _make_tok(0, "Test", (10.0, 10.0, 40.0, 22.0), source="ocr", conf=0.35),
            _make_tok(1, "Scan", (45.0, 10.0, 80.0, 22.0), source="ocr", conf=0.42),
        ]
        qual, warns = evaluate_page_quality(
            toks,
            "Test \ufffd\ufffd Scan",
            warnings=[
                "LOW_OCR_CONFIDENCE: raw PII Nguyen Van An 0901234567",
                "UNLISTED_RAW_SECRET_alice@example.com",
            ],
            classification=PageClassification.SCANNED_FLATTENED,
            has_untrusted_ocr_layer=True,
        )
        assert qual == PageQuality.NEEDS_ATTENTION
        assert set(warns).issubset(ALLOWED_PAGE_WARNING_CODES)
        assert "LOW_OCR_CONFIDENCE" in warns
        assert "GARBLED_TEXT" in warns
        assert "UNTRUSTED_INVISIBLE_OCR_LAYER" in warns
        joined = " ".join(warns)
        assert "Nguyen" not in joined
        assert "0901234567" not in joined
        assert "alice@example.com" not in joined
        assert is_garbled_text("Valid clean Vietnamese text Nguyễn Văn An") is False

    def test_ocr_failure_escalates_on_scanned_but_degrades_gracefully_on_mixed(self) -> None:
        q_scan, w_scan = evaluate_page_quality(
            [],
            "",
            classification=PageClassification.SCANNED_FLATTENED,
            ocr_status="TIMEOUT",
        )
        assert q_scan == PageQuality.FAILED
        assert "OCR_TIMEOUT" in w_scan

        native_tok = [_make_tok(0, "NativeTextSurvives", (20.0, 20.0, 140.0, 34.0), source="native")]
        q_mix, w_mix = evaluate_page_quality(
            native_tok,
            "NativeTextSurvives",
            classification=PageClassification.MIXED,
            ocr_status="TIMEOUT",
        )
        assert q_mix == PageQuality.NEEDS_ATTENTION
        assert "OCR_TIMEOUT" in w_mix


class TestOcr09MixedPipeline:
    def test_fuse_mixed_tokens_drops_ocr_echoes_and_keeps_image_only_tokens(self) -> None:
        native = [
            _make_tok(0, "Email:", (72.0, 100.0, 112.0, 114.0), source="native"),
            _make_tok(1, "alice@example.vn", (118.0, 100.0, 230.0, 114.0), source="native"),
        ]
        ocr = [
            # 1:1 overlap echo
            _make_tok(0, "Email:", (71.5, 99.5, 112.5, 114.5), source="ocr", conf=0.91),
            # Split OCR sub-boxes covered by native token 1
            _make_tok(1, "alice@", (118.0, 100.0, 160.0, 114.0), source="ocr", conf=0.88),
            _make_tok(2, "example.vn", (161.0, 100.0, 230.0, 114.0), source="ocr", conf=0.89),
            # Distinct embedded scan token far below native text
            _make_tok(3, "SCANID079099001122", (72.0, 320.0, 240.0, 342.0), source="ocr", conf=0.94),
        ]
        fused = fuse_mixed_tokens(native, ocr)
        assert [(t.text, t.source) for t in fused] == [
            ("Email:", "native"),
            ("alice@example.vn", "native"),
            ("SCANID079099001122", "ocr"),
        ]

    def test_fuse_mixed_tokens_preserves_image_pii_near_short_native_prefix_and_replaces_garbled_native(
        self,
    ) -> None:
        native = [
            # Short native bullet slightly overlapping wide scanned ID
            _make_tok(0, "1.", (72.0, 200.0, 78.0, 212.0), source="native"),
            # Short native prefix merged by Tesseract with adjacent image-only value
            _make_tok(1, "CCCD:", (72.0, 240.0, 110.0, 252.0), source="native"),
            # Two adjacent clean native words merged into one OCR word (genuine echo -> must drop OCR)
            _make_tok(2, "Nguyen", (72.0, 280.0, 115.0, 292.0), source="native"),
            _make_tok(3, "VanAn", (118.0, 280.0, 160.0, 292.0), source="native"),
            # Corrupted ToUnicode native token must be replaced by overlapping clean OCR token
            _make_tok(4, "\ufffd\ufffd\ufffd\ufffd", (72.0, 320.0, 160.0, 332.0), source="native"),
        ]
        ocr = [
            _make_tok(0, "079095001234", (74.0, 199.0, 190.0, 213.0), source="ocr", conf=0.92),
            _make_tok(1, "CCCD:079095001234", (72.0, 239.0, 208.0, 253.0), source="ocr", conf=0.91),
            _make_tok(2, "NguyenVanAn", (72.0, 279.0, 160.0, 293.0), source="ocr", conf=0.90),
            _make_tok(3, "0912345678", (72.0, 320.0, 160.0, 332.0), source="ocr", conf=0.95),
        ]
        fused = fuse_mixed_tokens(native, ocr)
        texts_sources = [(t.text, t.source) for t in fused]
        assert ("079095001234", "ocr") in texts_sources
        assert ("CCCD:079095001234", "ocr") in texts_sources
        assert ("NguyenVanAn", "ocr") not in texts_sources
        assert ("\ufffd\ufffd\ufffd\ufffd", "native") not in texts_sources
        assert ("0912345678", "ocr") in texts_sources

    def test_native_page_garbled_or_failed_triggers_ocr_fallback(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.ocr.native_extractor import NativeExtractionResult

        doc = pymupdf.open()
        try:
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 120), "RECOVERED079099001234", fontsize=18)

            # Simulate broken ToUnicode returning garbled glyphs from extract_native_page
            monkeypatch.setattr(
                "app.ocr.pipeline.extract_native_page",
                lambda _pg: NativeExtractionResult(
                    tokens=[
                        _make_tok(
                            0,
                            "\ufffd\ufffd\ufffd\ufffd\ufffd",
                            (72.0, 105.0, 260.0, 125.0),
                            source="native",
                        )
                    ],
                    quality=PageQuality.NEEDS_ATTENTION,
                    unrot_width=595.0,
                    unrot_height=842.0,
                    visual_width=595.0,
                    visual_height=842.0,
                    rotation_deg=0,
                    filtered_invisible_chars=0,
                    warnings=[],
                ),
            )

            ir = process_page_to_ir(page, page_number=1)
        finally:
            doc.close()

        assert ir.classification == PageClassification.NATIVE
        assert ir.quality == PageQuality.NEEDS_ATTENTION
        assert "GARBLED_TEXT" in ir.warnings
        assert "RECOVERED079099001234" in ir.normalized_text
        assert any(t.source == "ocr" for t in ir.tokens)

    def test_process_page_to_ir_end_to_end_on_synthetic_mixed_pdf(self) -> None:
        img = Image.new("RGB", (900, 220), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        font_path = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
        font = ImageFont.truetype(str(font_path), size=44) if font_path.is_file() else ImageFont.load_default()
        draw.text((40, 80), "SCANTOKEN 0912345678", fill=(0, 0, 0), font=font)
        png_buf = io.BytesIO()
        img.save(png_buf, format="PNG")

        doc = pymupdf.open()
        try:
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 100), "Hop dong cua alice@example.vn", fontsize=14)
            # Invisible 3 Tr layer must be ignored and flagged UNTRUSTED_INVISIBLE_OCR_LAYER
            page.insert_text((72, 500), "HIDDEN3TRLEAK999", fontsize=14, render_mode=3)
            page.insert_image(pymupdf.Rect(72, 240, 460, 340), stream=png_buf.getvalue())

            ir = process_page_to_ir(page, page_number=1)
        finally:
            doc.close()

        assert ir.classification == PageClassification.MIXED
        assert ir.has_untrusted_ocr_layer is True
        assert "UNTRUSTED_INVISIBLE_OCR_LAYER" in ir.warnings
        assert ir.quality == PageQuality.NEEDS_ATTENTION
        assert "HIDDEN3TRLEAK999" not in ir.normalized_text
        assert ir.normalized_text.count("alice@example.vn") == 1
        assert "0912345678" in ir.normalized_text
        assert any(t.source == "native" for t in ir.tokens)
        assert any(t.source == "ocr" for t in ir.tokens)
        for idx, tok in enumerate(ir.tokens):
            assert tok.token_id == idx
            assert ir.normalized_text[tok.char_start : tok.char_end] == tok.text

    def test_process_page_to_ir_across_all_40_data04_gold_pdfs(self) -> None:
        pdf_files = sorted(GOLD_PDF_DIR.glob("*.pdf"))
        assert len(pdf_files) == 40

        qa02_expectations = {
            "GOLD-NATIVE-VN-01.pdf": PageClassification.NATIVE,
            "GOLD-SCAN-VN-01.pdf": PageClassification.SCANNED_FLATTENED,
            "GOLD-MIXED-VN-01.pdf": PageClassification.MIXED,
        }

        for pdf_path in pdf_files:
            with pymupdf.open(str(pdf_path)) as doc:
                assert len(doc) >= 1
                for p_idx in range(len(doc)):
                    ir = process_page_to_ir(doc[p_idx], page_number=p_idx + 1)
                    assert ir.quality in (PageQuality.OK, PageQuality.NEEDS_ATTENTION)
                    assert set(ir.warnings).issubset(ALLOWED_PAGE_WARNING_CODES)
                    for idx, tok in enumerate(ir.tokens):
                        assert tok.token_id == idx
                        assert ir.normalized_text[tok.char_start : tok.char_end] == tok.text
                    if p_idx == 0 and pdf_path.name in qa02_expectations:
                        assert ir.classification == qa02_expectations[pdf_path.name]
                        assert len(ir.tokens) > 0
                        assert len(ir.normalized_text.strip()) > 0
