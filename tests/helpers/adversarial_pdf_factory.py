"""Synthetic adversarial PDF factory for VER-01 and VER-03 testing.

Generates spec-valid PDF fixtures containing strictly synthetic tokens (zero real PII)
to test text leakage detection, coordinate transforms, and hidden-data structure checks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import pikepdf

from app.contracts.geometry import VisualRect, unrot_to_visual_rect
from app.verification.models import RedactionTarget

DEFAULT_MEDIABOX: Tuple[float, float, float, float] = (0.0, 0.0, 612.0, 792.0)
# Visual top-left target box on a 612x792 unrotated page: x in [72, 340], y in [180, 210].
# In ISO PDF user space (bottom-left origin), y maps to [792 - 210, 792 - 180] = [582, 612].
DEFAULT_TARGET_VISUAL_RECT = VisualRect(72.0, 180.0, 340.0, 210.0)


@dataclass(frozen=True)
class AdversarialPdfFixture:
    """Metadata describing a generated synthetic test PDF and its target regions."""

    path: Path
    targets: List[RedactionTarget]
    sentinel_tokens: List[str]
    expected_category: Optional[str] = None


def _pdf_literal(text: str) -> bytes:
    """Escape ASCII text as a PDF literal string."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return f"({escaped})".encode("ascii")


def _draw_text_op(
    text: str,
    *,
    iso_x: float,
    iso_y: float,
    font_size: float = 12.0,
    rendering_mode: Optional[int] = None,
) -> bytes:
    """Return PDF content-stream operators to draw text at ISO PDF coordinates."""
    parts = [
        b"BT",
        f"/F1 {font_size:.2f} Tf".encode("ascii"),
    ]
    if rendering_mode is not None:
        parts.append(f"{int(rendering_mode)} Tr".encode("ascii"))
    parts.append(f"1 0 0 1 {iso_x:.2f} {iso_y:.2f} Tm".encode("ascii"))
    parts.append(_pdf_literal(text) + b" Tj")
    parts.append(b"ET")
    return b" ".join(parts) + b"\n"


def _draw_black_rect_op(iso_x0: float, iso_y0: float, iso_x1: float, iso_y1: float) -> bytes:
    """Return PDF content-stream operators to draw a solid black rectangle."""
    width = iso_x1 - iso_x0
    height = iso_y1 - iso_y0
    return (
        f"q 0 0 0 rg {iso_x0:.2f} {iso_y0:.2f} {width:.2f} {height:.2f} re f Q\n"
    ).encode("ascii")


def _build_base_pdf(
    content_ops: bytes,
    *,
    mediabox: Tuple[float, float, float, float] = DEFAULT_MEDIABOX,
    cropbox: Optional[Tuple[float, float, float, float]] = None,
    rotation: int = 0,
) -> pikepdf.Pdf:
    """Build a clean single-page PDF with Type1 Helvetica and zero metadata."""
    pdf = pikepdf.Pdf.new()
    mw = mediabox[2] - mediabox[0]
    mh = mediabox[3] - mediabox[1]
    page = pdf.add_blank_page(page_size=(mw, mh))
    page.obj["/MediaBox"] = pikepdf.Array(list(mediabox))
    if cropbox is not None:
        page.obj["/CropBox"] = pikepdf.Array(list(cropbox))
    if rotation:
        page.obj["/Rotate"] = int(rotation)

    font_dict = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
        )
    )
    page.obj["/Resources"] = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(F1=font_dict),
    )
    page.obj["/Contents"] = pdf.make_stream(content_ops)
    return pdf


def _save_pdf(pdf: pikepdf.Pdf, out_path: Path, *, keep_docinfo: bool = False) -> Path:
    """Save PDF cleanly (single %%EOF, no auto-generated /Info unless requested)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not keep_docinfo and "/Info" in pdf.trailer:
        del pdf.trailer["/Info"]
    pdf.save(
        str(out_path),
        linearize=False,
        object_stream_mode=pikepdf.ObjectStreamMode.disable,
        compress_streams=False,
    )
    return out_path


def _clean_content_stream() -> bytes:
    """Content stream with safe text outside target box and genuinely empty redaction box."""
    return (
        _draw_text_op("SYNTHETIC-SAFE-HEADER-001", iso_x=72.0, iso_y=720.0)
        + _draw_black_rect_op(72.0, 582.0, 340.0, 612.0)
        + _draw_text_op("SYNTHETIC-SAFE-FOOTER-002", iso_x=72.0, iso_y=390.0)
    )


def create_clean_pdf(out_path: Path) -> AdversarialPdfFixture:
    """Create a clean sanitized PDF with single %%EOF and genuinely empty redaction box."""
    pdf = _build_base_pdf(_clean_content_stream())
    _save_pdf(pdf, out_path)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="reg-clean-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[],
    )


def create_fake_overlay_pdf(out_path: Path) -> AdversarialPdfFixture:
    """Create a fake-redaction PDF: black filled rect painted over unremoved text."""
    marker = "SYNTHETIC-LEAK-TOKEN-001"
    ops = (
        _draw_text_op("SYNTHETIC-SAFE-HEADER-001", iso_x=72.0, iso_y=720.0)
        + _draw_text_op(marker, iso_x=80.0, iso_y=592.0)
        + _draw_black_rect_op(72.0, 582.0, 340.0, 612.0)
    )
    pdf = _build_base_pdf(ops)
    _save_pdf(pdf, out_path)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="reg-fake-overlay-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[marker],
        expected_category="TEXT_LEAK_IN_REDACTED_REGION",
    )


def create_invisible_3tr_pdf(out_path: Path) -> AdversarialPdfFixture:
    """Create a PDF with invisible 3 Tr hidden OCR text surviving inside target box."""
    marker = "SYNTHETIC-INVIS-OCR-001"
    ops = (
        _draw_text_op("SYNTHETIC-SAFE-HEADER-001", iso_x=72.0, iso_y=720.0)
        + _draw_text_op(marker, iso_x=80.0, iso_y=592.0, rendering_mode=3)
        + _draw_black_rect_op(72.0, 582.0, 340.0, 612.0)
    )
    pdf = _build_base_pdf(ops)
    _save_pdf(pdf, out_path)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="reg-invis-3tr-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[marker],
        expected_category="TEXT_LEAK_IN_REDACTED_REGION",
    )


def create_identical_text_outside_target_pdf(out_path: Path) -> AdversarialPdfFixture:
    """Create a PDF where an identical token exists outside an empty redacted box."""
    outside_token = "SYNTHETIC-LEAK-TOKEN-001"
    ops = (
        _draw_black_rect_op(72.0, 582.0, 340.0, 612.0)
        + _draw_text_op(outside_token, iso_x=80.0, iso_y=420.0)
    )
    pdf = _build_base_pdf(ops)
    _save_pdf(pdf, out_path)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="reg-empty-box-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[],
    )


def create_rotated_cropbox_pdf(
    out_path: Path,
    *,
    rotation: int = 90,
    include_leak: bool = True,
) -> AdversarialPdfFixture:
    """Create a PDF with non-zero MediaBox/CropBox and rotation (0/90/180/270)."""
    mediabox = (20.0, 30.0, 632.0, 822.0)
    cropbox = (70.0, 110.0, 520.0, 730.0)  # asymmetric: Cw=450, Ch=620
    crop_w = cropbox[2] - cropbox[0]
    crop_h = cropbox[3] - cropbox[1]

    leak_marker = f"SYNTHETIC-ROT{rotation}-LEAK-001"
    safe_token = f"SYNTHETIC-ROT{rotation}-SAFE-002"

    # Leaked text sits at ISO x=170..340, y=258..272; safe text sits far away at y=560.
    ops = _draw_text_op(safe_token, iso_x=170.0, iso_y=560.0)
    if include_leak:
        ops += _draw_text_op(leak_marker, iso_x=170.0, iso_y=260.0)
    ops += _draw_black_rect_op(165.0, 254.0, 355.0, 278.0)

    pdf = _build_base_pdf(ops, mediabox=mediabox, cropbox=cropbox, rotation=rotation)
    _save_pdf(pdf, out_path)

    # Convert ISO box (165, 254, 355, 278) -> unrotated top-left CropBox -> VisualRect.
    unrot_rect = (
        165.0 - cropbox[0],
        cropbox[3] - 278.0,
        355.0 - cropbox[0],
        cropbox[3] - 254.0,
    )
    target_visual = unrot_to_visual_rect(unrot_rect, crop_w, crop_h, rotation_deg=rotation)

    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id=f"reg-rot-{rotation}-1",
                page_number=1,
                rect=target_visual,
            )
        ],
        sentinel_tokens=[leak_marker] if include_leak else [],
        expected_category="TEXT_LEAK_IN_REDACTED_REGION" if include_leak else None,
    )


def create_incremental_update_pdf(out_path: Path) -> AdversarialPdfFixture:
    """Create a valid PDF with two %%EOF markers simulating an incremental update."""
    base_fixture = create_clean_pdf(out_path)
    raw = out_path.read_bytes()

    startxref_match = re.search(rb"startxref\s+(\d+)\s+%%EOF", raw)
    root_match = re.search(rb"/Root\s+(\d+\s+\d+\s+R)", raw)
    size_match = re.search(rb"/Size\s+(\d+)", raw)
    if not (startxref_match and root_match and size_match):
        raise RuntimeError("Failed to locate trailer metadata in generated base PDF.")

    prev_xref = int(startxref_match.group(1))
    root_ref = root_match.group(1)
    size_val = int(size_match.group(1))

    if not raw.endswith(b"\n"):
        raw += b"\n"
    new_xref_offset = len(raw)
    incremental_tail = (
        b"xref\n"
        b"0 0\n"
        b"trailer\n"
        + b"<< /Size "
        + str(size_val).encode("ascii")
        + b" /Root "
        + root_ref
        + b" /Prev "
        + str(prev_xref).encode("ascii")
        + b" >>\n"
        + b"startxref\n"
        + str(new_xref_offset).encode("ascii")
        + b"\n%%EOF\n"
    )
    out_path.write_bytes(raw + incremental_tail)
    return AdversarialPdfFixture(
        path=out_path,
        targets=base_fixture.targets,
        sentinel_tokens=[],
        expected_category="INCREMENTAL_UPDATE_EOF",
    )


def create_user_unit_3tr_pdf(
    out_path: Path,
    *,
    user_unit: float = 2.0,
    rotation: int = 0,
    include_leak: bool = True,
) -> AdversarialPdfFixture:
    """Create a PDF with /UserUnit scaling and 3 Tr invisible text across any rotation."""
    mediabox = (0.0, 0.0, 612.0, 792.0)
    cropbox = (50.0, 60.0, 562.0, 732.0)
    crop_w = cropbox[2] - cropbox[0]
    crop_h = cropbox[3] - cropbox[1]

    leak_marker = f"SYNTHETIC-UU{int(user_unit)}-ROT{rotation}-3TR-001"
    safe_marker = f"SYNTHETIC-UU{int(user_unit)}-ROT{rotation}-SAFE-002"

    ops = _draw_text_op(safe_marker, iso_x=120.0, iso_y=560.0)
    if include_leak:
        ops += _draw_text_op(leak_marker, iso_x=120.0, iso_y=260.0, rendering_mode=3)
    ops += _draw_black_rect_op(115.0, 254.0, 360.0, 278.0)

    pdf = _build_base_pdf(ops, mediabox=mediabox, cropbox=cropbox, rotation=rotation)
    pdf.pages[0].obj["/UserUnit"] = user_unit
    _save_pdf(pdf, out_path)

    unrot_rect = (
        115.0 - cropbox[0],
        cropbox[3] - 278.0,
        360.0 - cropbox[0],
        cropbox[3] - 254.0,
    )
    unscaled_vis = unrot_to_visual_rect(unrot_rect, crop_w, crop_h, rotation_deg=rotation)
    scaled_vis = VisualRect(
        x0=unscaled_vis.x0 * user_unit,
        y0=unscaled_vis.y0 * user_unit,
        x1=unscaled_vis.x1 * user_unit,
        y1=unscaled_vis.y1 * user_unit,
    )
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id=f"reg-uu-{rotation}-1",
                page_number=1,
                rect=scaled_vis,
            )
        ],
        sentinel_tokens=[leak_marker] if include_leak else [],
        expected_category="TEXT_LEAK_IN_REDACTED_REGION" if include_leak else None,
    )


def create_malformed_operand_log_pdf(out_path: Path) -> AdversarialPdfFixture:
    """Create a PDF whose malformed operand triggers pdfminer WARNING + DEBUG log messages."""
    warn_marker = "SYNTHETIC-WARN-LOG-MARKER-001"
    debug_marker = "SYNTHETIC-DEBUG-LOG-MARKER-002"
    ops = (
        _pdf_literal(warn_marker)
        + b" g\n"
        + _draw_text_op(debug_marker, iso_x=80.0, iso_y=592.0)
        + _draw_black_rect_op(72.0, 582.0, 340.0, 612.0)
    )
    pdf = _build_base_pdf(ops)
    _save_pdf(pdf, out_path)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="reg-log-test-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[warn_marker, debug_marker],
        expected_category="TEXT_LEAK_IN_REDACTED_REGION",
    )


def create_clean_pdf_with_js_font_name(out_path: Path) -> AdversarialPdfFixture:
    """Create a clean PDF whose Helvetica font resources are named /JS and /AA."""
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612.0, 792.0))
    font_dict = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
        )
    )
    page.obj["/Resources"] = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(JS=font_dict, AA=font_dict),
    )
    ops = (
        b"BT /JS 12 Tf 1 0 0 1 72.00 720.00 Tm (SYNTHETIC-SAFE-JS-FONT-001) Tj ET\n"
        + b"BT /AA 12 Tf 1 0 0 1 72.00 390.00 Tm (SYNTHETIC-SAFE-AA-FONT-002) Tj ET\n"
        + _draw_black_rect_op(72.0, 582.0, 340.0, 612.0)
    )
    page.obj["/Contents"] = pdf.make_stream(ops)
    _save_pdf(pdf, out_path)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="reg-js-font-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[],
    )


def create_clean_pdf_with_stream_eof(out_path: Path) -> AdversarialPdfFixture:
    """Create a clean single-%%EOF PDF whose content stream payload contains literal %%EOF."""
    ops = (
        b"% harmless stream comment\n"
        b"%%EOF\n"
        + _clean_content_stream()
    )
    pdf = _build_base_pdf(ops)
    _save_pdf(pdf, out_path)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="reg-stream-eof-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[],
    )


def create_missing_terminal_eof_with_stream_eof(out_path: Path) -> AdversarialPdfFixture:
    """Create a malformed PDF missing its terminal %%EOF while containing %%EOF in a stream."""
    fixture = create_clean_pdf_with_stream_eof(out_path)
    raw = out_path.read_bytes()
    last_eof = raw.rfind(b"%%EOF")
    assert last_eof != -1
    out_path.write_bytes(raw[:last_eof])
    return AdversarialPdfFixture(
        path=out_path,
        targets=fixture.targets,
        sentinel_tokens=[],
        expected_category="MISSING_EOF",
    )


def create_incremental_leading_spaces_eof(out_path: Path) -> AdversarialPdfFixture:
    """Create an incremental PDF whose first %%EOF has leading spaces."""
    fixture = create_incremental_update_pdf(out_path)
    raw = out_path.read_bytes()
    patched = raw.replace(b"\n%%EOF\n", b"\n   %%EOF\n", 1)
    assert patched != raw
    out_path.write_bytes(patched)
    return AdversarialPdfFixture(
        path=out_path,
        targets=fixture.targets,
        sentinel_tokens=[],
        expected_category="INCREMENTAL_UPDATE_EOF",
    )


def create_incremental_ff_nul_eof(out_path: Path) -> AdversarialPdfFixture:
    """Create an incremental PDF whose first %%EOF has form-feed (\\x0c) and NUL (\\x00) padding."""
    fixture = create_incremental_update_pdf(out_path)
    raw = out_path.read_bytes()
    patched = raw.replace(b"\n%%EOF\n", b"\n\x0c%%EOF\x00\n", 1)
    assert patched != raw
    out_path.write_bytes(patched)
    return AdversarialPdfFixture(
        path=out_path,
        targets=fixture.targets,
        sentinel_tokens=[],
        expected_category="INCREMENTAL_UPDATE_EOF",
    )


def create_clean_pdf_with_alt_font_text_and_comment(out_path: Path) -> AdversarialPdfFixture:
    """Create a clean PDF with font named /Alt, visible 'Ctrl/Alt' text, and '% /ActualText' comment."""
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612.0, 792.0))
    font_dict = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
        )
    )
    page.obj["/Resources"] = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(Alt=font_dict),
    )
    ops = (
        b"% /ActualText harmless comment line\n"
        b"BT /Alt 12 Tf 1 0 0 1 72.00 720.00 Tm (Press Ctrl/Alt to continue) Tj ET\n"
        + _draw_black_rect_op(72.0, 582.0, 340.0, 612.0)
    )
    page.obj["/Contents"] = pdf.make_stream(ops)
    _save_pdf(pdf, out_path)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="reg-alt-clean-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[],
    )


def create_clean_pdf_with_indirect_length_stream_eof(out_path: Path) -> AdversarialPdfFixture:
    """Create a valid PDF with indirect /Length whose stream payload contains endstream + %%EOF."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = (
        b"% literal markers inside indirect-length stream payload:\n"
        b"% endstream\n"
        b"endstream\n"
        b"%%EOF\n"
        b"BT /F1 12 Tf 1 0 0 1 72.00 720.00 Tm (SYNTHETIC-SAFE-INDIRECT-LEN) Tj ET\n"
        + _draw_black_rect_op(72.0, 582.0, 340.0, 612.0)
    )
    parts: List[bytes] = [b"%PDF-1.4\n"]
    offsets: dict[int, int] = {}

    def add_obj(num: int, body: bytes) -> None:
        offsets[num] = sum(len(chunk) for chunk in parts)
        parts.append(f"{num} 0 obj\n".encode("ascii") + body + b"\nendobj\n")

    add_obj(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    add_obj(2, b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    add_obj(
        3,
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
    )
    add_obj(4, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    add_obj(5, b"<< /Length 6 0 R >>\nstream\n" + payload + b"\nendstream")
    add_obj(6, str(len(payload)).encode("ascii"))

    xref_offset = sum(len(chunk) for chunk in parts)
    xref_lines = [b"xref\n0 7\n0000000000 65535 f \n"]
    for idx in range(1, 7):
        xref_lines.append(f"{offsets[idx]:010d} 00000 n \n".encode("ascii"))
    trailer = (
        f"trailer\n<< /Size 7 /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n"
    ).encode("ascii")
    out_path.write_bytes(b"".join(parts + xref_lines) + trailer)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="reg-indirect-len-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[],
    )


def create_multipage_leak_then_bad_userunit_pdf(out_path: Path) -> AdversarialPdfFixture:
    """Create a 2-page PDF with a hard text leak on page 1 and invalid /UserUnit on page 2."""
    leak_marker = "SYNTHETIC-PAGE1-LEAK-001"
    pdf = pikepdf.Pdf.new()
    font_dict = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
        )
    )
    p1 = pdf.add_blank_page(page_size=(612.0, 792.0))
    p1.obj["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font_dict))
    p1.obj["/Contents"] = pdf.make_stream(
        _draw_text_op(leak_marker, iso_x=80.0, iso_y=592.0)
        + _draw_black_rect_op(72.0, 582.0, 340.0, 612.0)
    )

    p2 = pdf.add_blank_page(page_size=(612.0, 792.0))
    p2.obj["/UserUnit"] = -2
    p2.obj["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font_dict))
    p2.obj["/Contents"] = pdf.make_stream(_clean_content_stream())
    _save_pdf(pdf, out_path)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="550e8400-e29b-41d4-a716-446655440001",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            ),
            RedactionTarget(
                region_id="550e8400-e29b-41d4-a716-446655440002",
                page_number=2,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            ),
        ],
        sentinel_tokens=[leak_marker],
        expected_category="TEXT_LEAK_IN_REDACTED_REGION",
    )


def create_clean_pdf_with_multidigit_indirect_length_stream_eof(
    out_path: Path,
) -> AdversarialPdfFixture:
    """Create a valid PDF with indirect /Length 10 0 R whose stream has endstream + %%EOF."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = (
        b"% literal markers inside multi-digit indirect-length stream payload:\n"
        b"endstream\n"
        b"%%EOF\n"
        b"BT /F1 12 Tf 1 0 0 1 72.00 720.00 Tm (SYNTHETIC-SAFE-OBJ10-LEN) Tj ET\n"
        + _draw_black_rect_op(72.0, 582.0, 340.0, 612.0)
    )
    parts: List[bytes] = [b"%PDF-1.4\n"]
    offsets: dict[int, int] = {}

    def add_obj(num: int, body: bytes) -> None:
        offsets[num] = sum(len(chunk) for chunk in parts)
        parts.append(f"{num} 0 obj\n".encode("ascii") + body + b"\nendobj\n")

    add_obj(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    add_obj(2, b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    add_obj(
        3,
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 9 0 R >>",
    )
    add_obj(4, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    # Pad object table cleanly so the /Length indirect object has multi-digit number 10.
    for pad_num in (5, 6, 7, 8):
        add_obj(pad_num, b"null")
    add_obj(9, b"<< /Length 10 0 R >>\nstream\n" + payload + b"\nendstream")
    add_obj(10, str(len(payload)).encode("ascii"))

    xref_offset = sum(len(chunk) for chunk in parts)
    xref_lines = [b"xref\n0 11\n0000000000 65535 f \n"]
    for idx in range(1, 11):
        xref_lines.append(f"{offsets[idx]:010d} 00000 n \n".encode("ascii"))
    trailer = (
        f"trailer\n<< /Size 11 /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n"
    ).encode("ascii")
    out_path.write_bytes(b"".join(parts + xref_lines) + trailer)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="reg-multidigit-len-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[],
    )


def create_clean_pdf_with_long_numeric_sequence(out_path: Path) -> AdversarialPdfFixture:
    """Create a clean PDF containing a 5,000-digit synthetic obj-like numeric sequence in a comment."""
    long_digits = b"9" * 5000
    ops = b"% 10 0 obj " + long_digits + b" endobj\n" + _clean_content_stream()
    pdf = _build_base_pdf(ops)
    _save_pdf(pdf, out_path)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="reg-long-digits-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[],
    )


def create_shared_indirect_xobject_map_page_order_pdf(
    out_path: Path,
    *,
    valid_page_first: bool,
) -> AdversarialPdfFixture:
    """Two pages share one indirect /XObject map whose Form references /MCProp on only one page."""
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
        )
    )

    shared_form = pdf.make_stream(b"/Span /MCProp BDC\nEMC\n")
    shared_form["/Type"] = pikepdf.Name("/XObject")
    shared_form["/Subtype"] = pikepdf.Name("/Form")
    shared_form["/BBox"] = pikepdf.Array([0, 0, 100, 100])

    shared_xobjects = pdf.make_indirect(pikepdf.Dictionary({"/FmShared": shared_form}))

    order = (True, False) if valid_page_first else (False, True)
    for with_prop in order:
        pg = pdf.add_blank_page(page_size=(612.0, 792.0))
        res_dict = pikepdf.Dictionary(
            {
                "/Font": pikepdf.Dictionary({"/F1": font}),
                "/XObject": shared_xobjects,
            }
        )
        if with_prop:
            res_dict["/Properties"] = pikepdf.Dictionary(
                {"/MCProp": pikepdf.Dictionary({"/MCID": 0})}
            )
        pg.obj["/Resources"] = res_dict
        pg.obj["/Contents"] = pdf.make_stream(b"q /FmShared Do Q\n" + _clean_content_stream())

    _save_pdf(pdf, out_path)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="reg-shared-xobj-map-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[],
    )


def create_same_page_direct_props_collision_pdf(
    out_path: Path,
    *,
    valid_parent_first: bool,
) -> AdversarialPdfFixture:
    """One page with two parent Forms holding direct /Properties with same key name (/MCProp)
    but one valid dict and one non-dict, both invoking the same child Form."""
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
        )
    )

    child_form = pdf.make_stream(b"/Span /MCProp BDC\nEMC\n")
    child_form["/Type"] = pikepdf.Name("/XObject")
    child_form["/Subtype"] = pikepdf.Name("/Form")
    child_form["/BBox"] = pikepdf.Array([0, 0, 50, 50])

    valid_parent = pdf.make_stream(b"q /FmChild Do Q\n")
    valid_parent["/Type"] = pikepdf.Name("/XObject")
    valid_parent["/Subtype"] = pikepdf.Name("/Form")
    valid_parent["/BBox"] = pikepdf.Array([0, 0, 100, 100])
    valid_parent["/Resources"] = pikepdf.Dictionary(
        {
            "/XObject": pikepdf.Dictionary({"/FmChild": child_form}),
            "/Properties": pikepdf.Dictionary({"/MCProp": pikepdf.Dictionary({"/MCID": 1})}),
        }
    )

    invalid_parent = pdf.make_stream(b"q /FmChild Do Q\n")
    invalid_parent["/Type"] = pikepdf.Name("/XObject")
    invalid_parent["/Subtype"] = pikepdf.Name("/Form")
    invalid_parent["/BBox"] = pikepdf.Array([0, 0, 100, 100])
    invalid_parent["/Resources"] = pikepdf.Dictionary(
        {
            "/XObject": pikepdf.Dictionary({"/FmChild": child_form}),
            "/Properties": pikepdf.Dictionary({"/MCProp": pikepdf.Name("/NotADict")}),
        }
    )

    xobjects = (
        pikepdf.Dictionary({"/FmA": valid_parent, "/FmB": invalid_parent})
        if valid_parent_first
        else pikepdf.Dictionary({"/FmA": invalid_parent, "/FmB": valid_parent})
    )
    pg = pdf.add_blank_page(page_size=(612.0, 792.0))
    pg.obj["/Resources"] = pikepdf.Dictionary(
        {
            "/Font": pikepdf.Dictionary({"/F1": font}),
            "/XObject": xobjects,
        }
    )
    pg.obj["/Contents"] = pdf.make_stream(b"q /FmA Do /FmB Do Q\n" + _clean_content_stream())
    _save_pdf(pdf, out_path)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="reg-direct-props-collision-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[],
    )


def create_shared_form_page_order_pdf(
    out_path: Path,
    *,
    valid_page_first: bool,
) -> AdversarialPdfFixture:
    """Create a 2-page PDF sharing a Form XObject that references /MC0 present on only one page."""
    pdf = pikepdf.Pdf.new()
    font_dict = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
        )
    )
    shared_form = pdf.make_stream(b"/Span /MC0 BDC q 0 0 0 rg 10 10 20 20 re f Q EMC\n")
    shared_form["/Type"] = pikepdf.Name("/XObject")
    shared_form["/Subtype"] = pikepdf.Name("/Form")
    shared_form["/BBox"] = pikepdf.Array([0, 0, 100, 100])

    order = (True, False) if valid_page_first else (False, True)
    for has_mc0 in order:
        pg = pdf.add_blank_page(page_size=(612.0, 792.0))
        res = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(F1=font_dict),
            XObject=pikepdf.Dictionary(Fm0=shared_form),
        )
        if has_mc0:
            res["/Properties"] = pikepdf.Dictionary(MC0=pikepdf.Dictionary())
        pg.obj["/Resources"] = res
        pg.obj["/Contents"] = pdf.make_stream(b"q /Fm0 Do Q\n" + _clean_content_stream())

    _save_pdf(pdf, out_path)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id="550e8400-e29b-41d4-a716-446655440011",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=[],
        expected_category="UNRESOLVED_MARKED_CONTENT_PROPERTIES",
    )


def create_ver03_adversarial_pdf(out_path: Path, variant: str) -> AdversarialPdfFixture:
    """Create a single-category VER-03 adversarial PDF for the specified hidden-data variant."""
    if variant == "incremental_update":
        return create_incremental_update_pdf(out_path)

    if variant == "corrupted":
        marker = "SYNTHETIC-CORRUPT-MARKER-001"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(f"%PDF-1.4\n{marker}\nnot-a-valid-xref".encode("ascii"))
        return AdversarialPdfFixture(
            path=out_path,
            targets=[
                RedactionTarget(
                    region_id="reg-corrupt-1",
                    page_number=1,
                    rect=DEFAULT_TARGET_VISUAL_RECT,
                )
            ],
            sentinel_tokens=[marker],
            expected_category="PIKEPDF_OPEN_FAILED",
        )

    pdf = _build_base_pdf(_clean_content_stream())
    page = pdf.pages[0]
    sentinel_tokens: List[str] = []
    keep_docinfo = False

    if variant == "docinfo":
        keep_docinfo = True
        marker_author = "SYNTHETIC-DOCINFO-AUTHOR-001"
        marker_title = "SYNTHETIC-DOCINFO-TITLE-002"
        pdf.docinfo["/Author"] = marker_author
        pdf.docinfo["/Title"] = marker_title
        sentinel_tokens.extend([marker_author, marker_title])
        expected = "FORBIDDEN_DOCINFO_METADATA"

    elif variant == "xmp_metadata":
        marker = "SYNTHETIC-XMP-MARKER-001"
        xmp_xml = (
            b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            + f"<rdf:Description>{marker}</rdf:Description>".encode("ascii")
            + b"</rdf:RDF></x:xmpmeta><?xpacket end=\"w\"?>"
        )
        meta_stream = pdf.make_stream(xmp_xml)
        meta_stream["/Type"] = pikepdf.Name("/Metadata")
        meta_stream["/Subtype"] = pikepdf.Name("/XML")
        pdf.Root["/Metadata"] = meta_stream
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_XMP_METADATA"

    elif variant == "piece_info":
        marker = "SYNTHETIC-PIECEINFO-MARKER-001"
        pdf.Root["/PieceInfo"] = pikepdf.Dictionary(
            SyntheticApp=pikepdf.Dictionary(
                Private=pikepdf.String(marker),
            )
        )
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_PIECE_INFO"

    elif variant == "annots":
        marker = "SYNTHETIC-ANNOT-MARKER-001"
        annot = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Text"),
                Rect=pikepdf.Array([72, 582, 120, 612]),
                Contents=pikepdf.String(marker),
            )
        )
        page.obj["/Annots"] = pikepdf.Array([annot])
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_ANNOTATIONS"

    elif variant == "acroform":
        marker = "SYNTHETIC-ACROFORM-MARKER-001"
        field = pdf.make_indirect(
            pikepdf.Dictionary(
                FT=pikepdf.Name("/Tx"),
                T=pikepdf.String("synthetic_field"),
                V=pikepdf.String(marker),
            )
        )
        pdf.Root["/AcroForm"] = pikepdf.Dictionary(Fields=pikepdf.Array([field]))
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_ACROFORM"

    elif variant == "xfa":
        marker = "SYNTHETIC-XFA-MARKER-001"
        xfa_stream = pdf.make_stream(f"<xdp:xdp>{marker}</xdp:xdp>".encode("ascii"))
        pdf.Root["/AcroForm"] = pikepdf.Dictionary(
            Fields=pikepdf.Array([]),
            XFA=xfa_stream,
        )
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_XFA"

    elif variant == "embedded_files":
        marker = "SYNTHETIC-EMBED-MARKER-001"
        ef_stream = pdf.make_stream(marker.encode("ascii"))
        ef_stream["/Type"] = pikepdf.Name("/EmbeddedFile")
        filespec = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Filespec"),
                F=pikepdf.String("synthetic-attachment.txt"),
                EF=pikepdf.Dictionary(F=ef_stream),
            )
        )
        pdf.Root["/Names"] = pikepdf.Dictionary(
            EmbeddedFiles=pikepdf.Dictionary(
                Names=pikepdf.Array([pikepdf.String("synthetic-attachment.txt"), filespec])
            )
        )
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_EMBEDDED_FILES"

    elif variant == "javascript_openaction":
        marker = "SYNTHETIC-JS-MARKER-001"
        js_action = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Action"),
                S=pikepdf.Name("/JavaScript"),
                JS=pikepdf.String(f"app.alert('{marker}');"),
            )
        )
        pdf.Root["/OpenAction"] = js_action
        pdf.Root["/Names"] = pikepdf.Dictionary(
            JavaScript=pikepdf.Dictionary(
                Names=pikepdf.Array([pikepdf.String("init"), js_action])
            )
        )
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_ACTIVE_CONTENT"

    elif variant == "outlines":
        marker = "SYNTHETIC-OUTLINE-MARKER-001"
        outline_root = pdf.make_indirect(
            pikepdf.Dictionary(Type=pikepdf.Name("/Outlines"), Count=1)
        )
        outline_item = pdf.make_indirect(
            pikepdf.Dictionary(
                Title=pikepdf.String(marker),
                Parent=outline_root,
                Dest=pikepdf.Array([page.obj, pikepdf.Name("/Fit")]),
            )
        )
        outline_root["/First"] = outline_item
        outline_root["/Last"] = outline_item
        pdf.Root["/Outlines"] = outline_root
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_OUTLINES"

    elif variant == "struct_tree":
        marker = "SYNTHETIC-STRUCT-MARKER-001"
        struct_elem = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/StructElem"),
                S=pikepdf.Name("/P"),
                ActualText=pikepdf.String(marker),
            )
        )
        pdf.Root["/StructTreeRoot"] = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/StructTreeRoot"),
                K=struct_elem,
            )
        )
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_STRUCT_TREE"

    elif variant == "dss":
        pdf.Root["/DSS"] = pdf.make_indirect(
            pikepdf.Dictionary(Certs=pikepdf.Array([]))
        )
        expected = "FORBIDDEN_DSS"

    elif variant == "thumb":
        thumb_stream = pdf.make_stream(b"\x00\x00\x00")
        thumb_stream["/Width"] = 1
        thumb_stream["/Height"] = 1
        thumb_stream["/ColorSpace"] = pikepdf.Name("/DeviceRGB")
        thumb_stream["/BitsPerComponent"] = 8
        page.obj["/Thumb"] = thumb_stream
        expected = "FORBIDDEN_THUMBNAIL"

    elif variant == "ocproperties":
        marker = "SYNTHETIC-OCG-MARKER-001"
        ocg = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/OCG"),
                Name=pikepdf.String(marker),
            )
        )
        pdf.Root["/OCProperties"] = pikepdf.Dictionary(
            OCGs=pikepdf.Array([ocg]),
            D=pikepdf.Dictionary(
                OFF=pikepdf.Array([ocg]),
                Order=pikepdf.Array([ocg]),
            ),
        )
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_OCPROPERTIES"

    elif variant == "nested_xobject_metadata":
        marker = "SYNTHETIC-XOBJ-XMP-MARKER-001"
        xmp_xml = (
            b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            + f"<rdf:Description>{marker}</rdf:Description>".encode("ascii")
            + b"</rdf:RDF></x:xmpmeta><?xpacket end=\"w\"?>"
        )
        meta_stream = pdf.make_stream(xmp_xml)
        meta_stream["/Type"] = pikepdf.Name("/Metadata")
        meta_stream["/Subtype"] = pikepdf.Name("/XML")
        form_xobj = pdf.make_stream(b"q 0 0 0 rg 10 10 20 20 re f Q\n")
        form_xobj["/Type"] = pikepdf.Name("/XObject")
        form_xobj["/Subtype"] = pikepdf.Name("/Form")
        form_xobj["/BBox"] = pikepdf.Array([0, 0, 100, 100])
        form_xobj["/Metadata"] = meta_stream
        page.obj["/Resources"]["/XObject"] = pikepdf.Dictionary(Fm0=form_xobj)
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_XMP_METADATA"

    elif variant == "inline_actualtext_page":
        marker = "SYNTHETIC-ACTUALTEXT-PAGE-001"
        ops = (
            _clean_content_stream()
            + b"/Span << /ActualText "
            + _pdf_literal(marker)
            + b" >> BDC q Q EMC\n"
        )
        page.obj["/Contents"] = pdf.make_stream(ops)
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_MARKED_CONTENT_TEXT"

    elif variant == "inline_actualtext_form_xobject":
        marker = "SYNTHETIC-ACTUALTEXT-XOBJ-001"
        form_ops = (
            b"/Span << /ActualText "
            + _pdf_literal(marker)
            + b" >> BDC q 0 0 0 rg 10 10 20 20 re f Q EMC\n"
        )
        form_xobj = pdf.make_stream(form_ops)
        form_xobj["/Type"] = pikepdf.Name("/XObject")
        form_xobj["/Subtype"] = pikepdf.Name("/Form")
        form_xobj["/BBox"] = pikepdf.Array([0, 0, 100, 100])
        page.obj["/Resources"]["/XObject"] = pikepdf.Dictionary(Fm0=form_xobj)
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_MARKED_CONTENT_TEXT"

    elif variant == "inline_alt_e_lang_page":
        marker_alt = "SYNTHETIC-ALT-MARKER-001"
        marker_e = "SYNTHETIC-EXP-MARKER-002"
        marker_lang = "SYNTHETIC-LANG-MARKER-003"
        ops = (
            _clean_content_stream()
            + b"/Span << /Alt "
            + _pdf_literal(marker_alt)
            + b" /E "
            + _pdf_literal(marker_e)
            + b" /Lang "
            + _pdf_literal(marker_lang)
            + b" >> BDC q Q EMC\n"
        )
        page.obj["/Contents"] = pdf.make_stream(ops)
        sentinel_tokens.extend([marker_alt, marker_e, marker_lang])
        expected = "FORBIDDEN_MARKED_CONTENT_TEXT"

    elif variant == "unparseable_content_stream":
        page.obj["/Contents"] = pdf.make_stream(b"<<< UNPARSEABLE CONTENT STREAM >>>")
        expected = "UNPARSEABLE_CONTENT_STREAM"

    elif variant == "corrupt_flate_content_stream":
        bad_stream = pdf.make_stream(b"not-valid-flate-compressed-bytes")
        bad_stream["/Filter"] = pikepdf.Name("/FlateDecode")
        page.obj["/Contents"] = bad_stream
        expected = "UNPARSEABLE_CONTENT_STREAM"

    elif variant == "direct_pieceinfo_under_parent":
        marker = "SYNTHETIC-PARENT-PIECEINFO-001"
        pdf.Root["/CustomContainer"] = pikepdf.Dictionary(
            Parent=pikepdf.Dictionary(
                PieceInfo=pikepdf.Dictionary(
                    Vendor=pikepdf.Dictionary(Private=pikepdf.String(marker))
                )
            )
        )
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_PIECE_INFO"

    elif variant == "direct_pieceinfo_under_p":
        marker = "SYNTHETIC-P-PIECEINFO-001"
        page.obj["/P"] = pikepdf.Dictionary(
            PieceInfo=pikepdf.Dictionary(
                Vendor=pikepdf.Dictionary(Private=pikepdf.String(marker))
            )
        )
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_PIECE_INFO"

    elif variant == "custom_trailer_pieceinfo":
        marker = "SYNTHETIC-TRAILER-PIECEINFO-001"
        pdf.trailer["/CustomMeta"] = pikepdf.Dictionary(
            PieceInfo=pikepdf.Dictionary(
                Vendor=pikepdf.Dictionary(Private=pikepdf.String(marker))
            )
        )
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_PIECE_INFO"

    elif variant == "standalone_embedded_file_stream":
        marker = "SYNTHETIC-STANDALONE-EF-001"
        ef_stream = pdf.make_stream(marker.encode("ascii"))
        ef_stream["/Type"] = pikepdf.Name("/EmbeddedFile")
        # Attach via a custom indirect reference so pikepdf persists it without /EF or /Filespec.
        pdf.Root["/CustomStreamRef"] = ef_stream
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_EMBEDDED_FILES"

    elif variant == "short_custom_key_pieceinfo":
        marker = "SYNTHETIC-AB12-MARKER-001"
        pdf.Root["/AB12"] = pikepdf.Dictionary(
            PieceInfo=pikepdf.Dictionary(
                Vendor=pikepdf.Dictionary(Private=pikepdf.String(marker))
            )
        )
        sentinel_tokens.extend([marker, "AB12"])
        expected = "FORBIDDEN_PIECE_INFO"

    elif variant == "shared_type3_charprocs_actualtext":
        marker = "SYNTHETIC-TYPE3-ACTUALTEXT-001"
        glyph_stream = pdf.make_stream(
            b"500 0 d0 /Span << /ActualText "
            + _pdf_literal(marker)
            + b" >> BDC EMC\n"
        )
        charprocs = pdf.make_indirect(pikepdf.Dictionary(a=glyph_stream))
        type3_font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type3"),
                FontBBox=pikepdf.Array([0, 0, 500, 500]),
                FontMatrix=pikepdf.Array([0.001, 0, 0, 0.001, 0, 0]),
                CharProcs=charprocs,
                Encoding=pikepdf.Dictionary(
                    Type=pikepdf.Name("/Encoding"),
                    Differences=pikepdf.Array([97, pikepdf.Name("/a")]),
                ),
                FirstChar=97,
                LastChar=97,
                Widths=pikepdf.Array([500]),
            )
        )
        # Reference /CharProcs from another Catalog key FIRST so generic walk visits it early.
        pdf.Root["/SharedAlias"] = charprocs
        page.obj["/Resources"]["/Font"]["/F3"] = type3_font
        sentinel_tokens.append(marker)
        expected = "FORBIDDEN_MARKED_CONTENT_TEXT"

    elif variant == "invalid_bdc_operand_count":
        ops = _clean_content_stream() + b"/Span << /MCID 0 >> (extra) BDC EMC\n"
        page.obj["/Contents"] = pdf.make_stream(ops)
        expected = "INVALID_MARKED_CONTENT_OPERANDS"

    elif variant == "invalid_bdc_operand_type":
        ops = _clean_content_stream() + b"/Span 123 BDC EMC\n"
        page.obj["/Contents"] = pdf.make_stream(ops)
        expected = "INVALID_MARKED_CONTENT_OPERANDS"

    elif variant == "unresolved_bdc_named_props":
        ops = _clean_content_stream() + b"/Span /MissingProp BDC EMC\n"
        page.obj["/Contents"] = pdf.make_stream(ops)
        expected = "UNRESOLVED_MARKED_CONTENT_PROPERTIES"

    elif variant == "trailer_id_pieceinfo":
        marker = "SYNTHETIC-TRAILER-ID-MARKER-001"
        _save_pdf(pdf, out_path, keep_docinfo=False)
        raw = out_path.read_bytes()
        # Inject a malformed /ID array containing a direct /PieceInfo dict into the saved trailer
        # (after startxref target offset so the xref table remains intact).
        trailer_idx = raw.rfind(b"trailer")
        dict_start = raw.find(b"<<", trailer_idx)
        assert trailer_idx != -1 and dict_start != -1
        # Strip any auto-generated /ID entry if present, then insert adversarial /ID.
        trailer_tail = re.sub(rb"/ID\s*\[[^\]]*\]", b"", raw[dict_start:])
        injected = (
            b"<< /ID [ (0123456789abcdef) << /PieceInfo << /Vendor << /Private "
            + _pdf_literal(marker)
            + b" >> >> >> ] "
            + trailer_tail[2:]
        )
        out_path.write_bytes(raw[:dict_start] + injected)
        return AdversarialPdfFixture(
            path=out_path,
            targets=[
                RedactionTarget(
                    region_id=f"reg-{variant}-1",
                    page_number=1,
                    rect=DEFAULT_TARGET_VISUAL_RECT,
                )
            ],
            sentinel_tokens=[marker],
            expected_category="FORBIDDEN_PIECE_INFO",
        )

    elif variant == "partial_malformed_form_actualtext":
        marker = "SYNTHETIC-PARTIAL-ACTUALTEXT-001"
        form_ops = (
            b"q 0 0 0 rg 10 10 20 20 re f Q\n"
            b"/Span << /ActualText "
            + _pdf_literal(marker)
        )
        form_xobj = pdf.make_stream(form_ops)
        form_xobj["/Type"] = pikepdf.Name("/XObject")
        form_xobj["/Subtype"] = pikepdf.Name("/Form")
        form_xobj["/BBox"] = pikepdf.Array([0, 0, 100, 100])
        page.obj["/Resources"]["/XObject"] = pikepdf.Dictionary(Fm0=form_xobj)
        sentinel_tokens.append(marker)
        expected = "UNPARSEABLE_CONTENT_STREAM"

    elif variant == "malformed_trailer_info_array_pieceinfo":
        marker = "SYNTHETIC-MALFORMED-INFO-MARKER-001"
        _save_pdf(pdf, out_path, keep_docinfo=False)
        raw = out_path.read_bytes()
        trailer_idx = raw.rfind(b"trailer")
        dict_start = raw.find(b"<<", trailer_idx)
        assert trailer_idx != -1 and dict_start != -1
        injected = (
            b"<< /Info [ << /PieceInfo << /Vendor << /Private "
            + _pdf_literal(marker)
            + b" >> >> >> ] "
            + raw[dict_start + 2 :]
        )
        out_path.write_bytes(raw[:dict_start] + injected)
        return AdversarialPdfFixture(
            path=out_path,
            targets=[
                RedactionTarget(
                    region_id=f"reg-{variant}-1",
                    page_number=1,
                    rect=DEFAULT_TARGET_VISUAL_RECT,
                )
            ],
            sentinel_tokens=[marker],
            expected_category="FORBIDDEN_PIECE_INFO",
        )

    else:
        raise ValueError(f"Unknown VER-03 adversarial variant: {variant!r}")

    _save_pdf(pdf, out_path, keep_docinfo=keep_docinfo)
    return AdversarialPdfFixture(
        path=out_path,
        targets=[
            RedactionTarget(
                region_id=f"reg-{variant}-1",
                page_number=1,
                rect=DEFAULT_TARGET_VISUAL_RECT,
            )
        ],
        sentinel_tokens=sentinel_tokens,
        expected_category=expected,
    )


__all__ = [
    "DEFAULT_MEDIABOX",
    "DEFAULT_TARGET_VISUAL_RECT",
    "AdversarialPdfFixture",
    "create_clean_pdf",
    "create_clean_pdf_with_js_font_name",
    "create_clean_pdf_with_alt_font_text_and_comment",
    "create_clean_pdf_with_stream_eof",
    "create_clean_pdf_with_indirect_length_stream_eof",
    "create_clean_pdf_with_multidigit_indirect_length_stream_eof",
    "create_clean_pdf_with_long_numeric_sequence",
    "create_shared_form_page_order_pdf",
    "create_fake_overlay_pdf",
    "create_invisible_3tr_pdf",
    "create_identical_text_outside_target_pdf",
    "create_rotated_cropbox_pdf",
    "create_user_unit_3tr_pdf",
    "create_malformed_operand_log_pdf",
    "create_multipage_leak_then_bad_userunit_pdf",
    "create_incremental_update_pdf",
    "create_incremental_leading_spaces_eof",
    "create_incremental_ff_nul_eof",
    "create_missing_terminal_eof_with_stream_eof",
    "create_ver03_adversarial_pdf",
]
