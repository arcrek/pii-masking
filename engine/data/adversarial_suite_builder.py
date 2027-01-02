"""Adversarial Redaction Security Suite Builder (DATA-05).

Generates a deterministic, strictly synthetic 13-PDF adversarial suite under
``evaluation/adversarial_suite/`` to stress-test destructive PDF redaction
engines (RED-01..07) and independent leak verification (VER-01..03, QA-03).

Zero real PII is used anywhere in the generated fixtures or manifests.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import re
from pathlib import Path
from typing import Literal, Optional, Sequence

import pikepdf
import pymupdf
from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, Field

from app.contracts.geometry import VisualRect, unrot_to_visual_rect

SUITE_NAME = "adversarial_redaction_security_suite_DATA-05"
SUITE_VERSION = "1.0.0"
SYNTHETIC_PDF_TIMESTAMP = "D:20260101000000Z"

LETTER_MEDIABOX: tuple[float, float, float, float] = (0.0, 0.0, 612.0, 792.0)
NONZERO_CROPBOX: tuple[float, float, float, float] = (50.0, 50.0, 562.0, 742.0)


class AdversarialBoundingBox(BaseModel):
    """Bounding box in CORE-02 visual top-left CropBox coordinates (PDF points)."""

    x0: float
    y0: float
    x1: float
    y1: float
    coord_origin: str = "visual_cropbox_top_left"


class AdversarialTargetSpec(BaseModel):
    """Target or preserved region specification inside an adversarial PDF fixture."""

    region_id: str
    page_number: int = Field(..., ge=1)
    rect: AdversarialBoundingBox
    action: Literal["redact", "preserve"]
    target_type: str
    sentinel_tokens: list[str] = Field(default_factory=list)
    sentinel_sha256: list[str] = Field(default_factory=list)


class AdversarialPageSpec(BaseModel):
    """Page geometry metadata for an adversarial fixture page."""

    page_number: int = Field(..., ge=1)
    mediabox: list[float]
    cropbox: list[float]
    rotation: int = 0
    visual_width: float
    visual_height: float


class AdversarialFixtureMetadata(BaseModel):
    """Full catalog entry for a single DATA-05 adversarial security PDF."""

    fixture_id: str
    case_number: int = Field(..., ge=1, le=13)
    title: str
    category: str
    filename: str
    page_count: int
    pages: list[AdversarialPageSpec]
    attack_vector: str
    expected_extraction_behavior: str
    expected_redaction_behavior: str
    expected_ver01_pre_redaction: Literal["PASS", "FAIL", "N/A"]
    expected_ver03_pre_redaction: Literal["PASS", "FAIL"]
    expected_post_redaction_checks: list[str]
    targets: list[AdversarialTargetSpec]
    preserved_regions: list[AdversarialTargetSpec] = Field(default_factory=list)
    sha256: str
    synthetic_only: bool = True
    contains_real_pii: bool = False


class AdversarialSuiteManifest(BaseModel):
    """Top-level manifest for the 13-case DATA-05 adversarial PDF suite."""

    suite_name: str = SUITE_NAME
    version: str = SUITE_VERSION
    created_by: str = "Hoang Thi Kieu Ly (CS2 - Security Verification)"
    reviewer: str = "Nguyen Quang Anh (CS1 - Security Engineering)"
    total_fixtures: int
    synthetic_only: bool = True
    contains_real_pii: bool = False
    fixtures: list[AdversarialFixtureMetadata]


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _pdf_literal(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return f"({escaped})".encode("ascii")


def _draw_text_op(
    text: str,
    *,
    iso_x: float,
    iso_y: float,
    font_name: str = "F1",
    font_size: float = 12.0,
    rendering_mode: Optional[int] = None,
) -> bytes:
    parts = [b"BT", f"/{font_name} {font_size:.2f} Tf".encode("ascii")]
    if rendering_mode is not None:
        parts.append(f"{int(rendering_mode)} Tr".encode("ascii"))
    parts.append(f"1 0 0 1 {iso_x:.2f} {iso_y:.2f} Tm".encode("ascii"))
    parts.append(_pdf_literal(text) + b" Tj")
    parts.append(b"ET")
    return b" ".join(parts) + b"\n"


def _draw_rect_op(
    iso_x0: float,
    iso_y0: float,
    iso_x1: float,
    iso_y1: float,
    *,
    rgb: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> bytes:
    w = iso_x1 - iso_x0
    h = iso_y1 - iso_y0
    r, g, b = rgb
    return f"q {r:.3f} {g:.3f} {b:.3f} rg {iso_x0:.2f} {iso_y0:.2f} {w:.2f} {h:.2f} re f Q\n".encode(
        "ascii"
    )


def _visual_to_iso_y(visual_y: float, page_height: float = 792.0) -> float:
    return page_height - visual_y


def _make_target(
    region_id: str,
    page_number: int,
    rect: tuple[float, float, float, float],
    *,
    action: Literal["redact", "preserve"],
    target_type: str,
    tokens: Sequence[str],
) -> AdversarialTargetSpec:
    x0, y0, x1, y1 = (round(float(v), 2) for v in rect)
    token_list = list(tokens)
    return AdversarialTargetSpec(
        region_id=region_id,
        page_number=page_number,
        rect=AdversarialBoundingBox(x0=x0, y0=y0, x1=x1, y1=y1),
        action=action,
        target_type=target_type,
        sentinel_tokens=token_list,
        sentinel_sha256=[_sha256_text(t) for t in token_list],
    )


def _resolve_unicode_sans_font() -> Optional[Path]:
    candidates = [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
        Path(r"C:\Windows\Fonts\arial.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _render_banner_png(
    text: str,
    *,
    width: int = 360,
    height: int = 80,
    bg_rgba: tuple[int, int, int, int] = (245, 165, 45, 255),
    fg_rgba: tuple[int, int, int, int] = (15, 20, 30, 255),
    mode: Literal["RGB", "RGBA"] = "RGB",
) -> bytes:
    img = Image.new(mode, (width, height), bg_rgba if mode == "RGBA" else bg_rgba[:3])
    draw = ImageDraw.Draw(img)
    font_path = _resolve_unicode_sans_font()
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont
    if font_path is not None:
        font = ImageFont.truetype(str(font_path), size=16)
    else:
        font = ImageFont.load_default()
    draw.rectangle([2, 2, width - 3, height - 3], outline=fg_rgba[:3] if mode == "RGB" else fg_rgba, width=2)
    draw.text((16, height // 2 - 10), text, fill=fg_rgba[:3] if mode == "RGB" else fg_rgba, font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _new_helvetica_font(pdf: pikepdf.Pdf) -> pikepdf.Dictionary:
    return pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
        )
    )


def _build_pikepdf_single_page(
    content_ops: bytes,
    *,
    mediabox: tuple[float, float, float, float] = LETTER_MEDIABOX,
    cropbox: Optional[tuple[float, float, float, float]] = None,
    rotation: int = 0,
) -> pikepdf.Pdf:
    pdf = pikepdf.Pdf.new()
    mw = mediabox[2] - mediabox[0]
    mh = mediabox[3] - mediabox[1]
    page = pdf.add_blank_page(page_size=(mw, mh))
    page.obj["/MediaBox"] = pikepdf.Array(list(mediabox))
    if cropbox is not None:
        page.obj["/CropBox"] = pikepdf.Array(list(cropbox))
    if rotation:
        page.obj["/Rotate"] = int(rotation)
    page.obj["/Resources"] = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(F1=_new_helvetica_font(pdf)),
    )
    page.obj["/Contents"] = pdf.make_stream(content_ops)
    return pdf


def _save_clean_pikepdf(pdf: pikepdf.Pdf, out_path: Path, *, keep_docinfo: bool = False) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if "/ID" in pdf.trailer:
        del pdf.trailer["/ID"]
    if not keep_docinfo:
        if "/Info" in pdf.trailer:
            del pdf.trailer["/Info"]
    elif "/Info" in pdf.trailer:
        info = pdf.trailer["/Info"]
        for date_key in ("/CreationDate", "/ModDate"):
            if date_key in info and str(info[date_key]) != SYNTHETIC_PDF_TIMESTAMP:
                del info[date_key]
    pdf.save(
        str(out_path),
        linearize=False,
        object_stream_mode=pikepdf.ObjectStreamMode.disable,
        compress_streams=False,
        deterministic_id=True,
    )


def _strip_docinfo_repack(src_bytes: bytes, out_path: Path) -> None:
    """Repack a PyMuPDF-generated PDF via pikepdf without /Info while keeping XObjects intact."""
    with pikepdf.open(io.BytesIO(src_bytes)) as pdf:
        _save_clean_pikepdf(pdf, out_path, keep_docinfo=False)


def _page_spec(
    page_number: int,
    *,
    mediabox: tuple[float, float, float, float] = LETTER_MEDIABOX,
    cropbox: Optional[tuple[float, float, float, float]] = None,
    rotation: int = 0,
) -> AdversarialPageSpec:
    cb = cropbox if cropbox is not None else mediabox
    cw = cb[2] - cb[0]
    ch = cb[3] - cb[1]
    rot = rotation % 360
    vw, vh = (ch, cw) if rot in (90, 270) else (cw, ch)
    return AdversarialPageSpec(
        page_number=page_number,
        mediabox=list(mediabox),
        cropbox=list(cb),
        rotation=rot,
        visual_width=vw,
        visual_height=vh,
    )


def _build_adv_01_shared_image_xobject(pdf_path: Path) -> AdversarialFixtureMetadata:
    """Case 1: Shared RGB Image XObject placed across 2 pages."""
    token = "SYNTHETIC-ADV01-IMG-900-00-0001"
    img_bytes = _render_banner_png(token, width=300, height=70, bg_rgba=(240, 140, 40, 255), mode="RGB")

    doc = pymupdf.open()
    doc.new_page(width=612, height=792)
    doc.new_page(width=612, height=792)
    p1 = doc[0]
    p2 = doc[1]
    p1.insert_text((72, 72), "SYNTHETIC-ADV01-PAGE1-SAFE-HEADER", fontsize=11)
    p2.insert_text((72, 72), "SYNTHETIC-ADV01-PAGE2-SAFE-HEADER", fontsize=11)

    img_xref = p1.insert_image((72, 180, 372, 250), stream=img_bytes)
    p2.insert_image((72, 180, 372, 250), xref=img_xref)
    raw = doc.tobytes(garbage=4, deflate=False)
    doc.close()
    _strip_docinfo_repack(raw, pdf_path)

    return AdversarialFixtureMetadata(
        fixture_id="ADV-01",
        case_number=1,
        title="Shared Image XObject Across Two Pages",
        category="xobject_sharing",
        filename=pdf_path.name,
        page_count=2,
        pages=[_page_spec(1), _page_spec(2)],
        attack_vector=(
            "Single indirect RGB Image XObject referenced by both Page 1 and Page 2. "
            "In-place pixel mutation corrupts Page 2; overlay-only redaction leaves original image bytes intact."
        ),
        expected_extraction_behavior="pdfimages/pikepdf extracts one shared Image XObject referenced on both pages.",
        expected_redaction_behavior=(
            "Decouple Page 1 Image XObject before blackening target box on Page 1; Page 2 image pixels remain unchanged."
        ),
        expected_ver01_pre_redaction="N/A",
        expected_ver03_pre_redaction="PASS",
        expected_post_redaction_checks=["VER-02", "VER-03", "VER-04"],
        targets=[
            _make_target(
                "adv01-p1-shared-img",
                1,
                (72.0, 180.0, 372.0, 250.0),
                action="redact",
                target_type="raster_image",
                tokens=[token],
            )
        ],
        preserved_regions=[
            _make_target(
                "adv01-p2-shared-img-keep",
                2,
                (72.0, 180.0, 372.0, 250.0),
                action="preserve",
                target_type="raster_image",
                tokens=[token],
            )
        ],
        sha256=_sha256_file(pdf_path),
    )


def _build_adv_02_shared_smask_png(pdf_path: Path) -> AdversarialFixtureMetadata:
    """Case 2: Shared transparent PNG with indirect /SMask across 2 pages."""
    token = "SYNTHETIC-ADV02-SMASK-900-00-0002"
    img_bytes = _render_banner_png(
        token,
        width=300,
        height=70,
        bg_rgba=(220, 90, 45, 190),
        fg_rgba=(10, 10, 20, 255),
        mode="RGBA",
    )

    doc = pymupdf.open()
    doc.new_page(width=612, height=792)
    doc.new_page(width=612, height=792)
    p1 = doc[0]
    p2 = doc[1]
    p1.insert_text((72, 72), "SYNTHETIC-ADV02-PAGE1-SAFE-HEADER", fontsize=11)
    p2.insert_text((72, 72), "SYNTHETIC-ADV02-PAGE2-SAFE-HEADER", fontsize=11)

    img_xref = p1.insert_image((72, 180, 372, 250), stream=img_bytes)
    p2.insert_image((72, 180, 372, 250), xref=img_xref)
    raw = doc.tobytes(garbage=4, deflate=False)
    doc.close()
    _strip_docinfo_repack(raw, pdf_path)

    return AdversarialFixtureMetadata(
        fixture_id="ADV-02",
        case_number=2,
        title="Shared Transparent PNG With /SMask Across Two Pages",
        category="smask_sharing",
        filename=pdf_path.name,
        page_count=2,
        pages=[_page_spec(1), _page_spec(2)],
        attack_vector=(
            "RGBA PNG creates an Image XObject paired with a shared indirect /SMask alpha stream across Page 1 and Page 2. "
            "Scrubbing only the RGB stream or mutating /SMask in place either leaks alpha contours or corrupts Page 2."
        ),
        expected_extraction_behavior="Image XObject carries an indirect /SMask shared by Page 1 and Page 2.",
        expected_redaction_behavior=(
            "Clone both the Image XObject and its /SMask for Page 1 before pixel destruction; Page 2 alpha/pixels remain identical."
        ),
        expected_ver01_pre_redaction="N/A",
        expected_ver03_pre_redaction="PASS",
        expected_post_redaction_checks=["VER-02", "VER-03", "VER-04"],
        targets=[
            _make_target(
                "adv02-p1-shared-smask",
                1,
                (72.0, 180.0, 372.0, 250.0),
                action="redact",
                target_type="smask_image",
                tokens=[token],
            )
        ],
        preserved_regions=[
            _make_target(
                "adv02-p2-shared-smask-keep",
                2,
                (72.0, 180.0, 372.0, 250.0),
                action="preserve",
                target_type="smask_image",
                tokens=[token],
            )
        ],
        sha256=_sha256_file(pdf_path),
    )


def _build_adv_03_same_page_dual_image(pdf_path: Path) -> AdversarialFixtureMetadata:
    """Case 3: Same Image XObject placed twice on 1 page (redact only 2nd placement)."""
    token = "SYNTHETIC-ADV03-DUAL-IMG-0003"
    img_bytes = _render_banner_png(token, width=280, height=70, bg_rgba=(40, 180, 210, 255), mode="RGB")

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 72), "SYNTHETIC-ADV03-SAFE-HEADER", fontsize=11)
    img_xref = page.insert_image((72, 120, 352, 190), stream=img_bytes)
    page.insert_image((72, 320, 352, 390), xref=img_xref)
    raw = doc.tobytes(garbage=4, deflate=False)
    doc.close()
    _strip_docinfo_repack(raw, pdf_path)

    return AdversarialFixtureMetadata(
        fixture_id="ADV-03",
        case_number=3,
        title="Same Image XObject Placed Twice on One Page",
        category="xobject_same_page_reuse",
        filename=pdf_path.name,
        page_count=1,
        pages=[_page_spec(1)],
        attack_vector=(
            "One Image XObject is drawn twice on Page 1 via separate CTM placements. "
            "Only the second placement is targeted; in-place scrubbing would erase the first placement too."
        ),
        expected_extraction_behavior="Page 1 content stream issues two /Do invocations referencing the same XObject xref.",
        expected_redaction_behavior=(
            "Decouple the second /Do invocation into a cloned XObject, scrub only placement 2, and preserve placement 1."
        ),
        expected_ver01_pre_redaction="N/A",
        expected_ver03_pre_redaction="PASS",
        expected_post_redaction_checks=["VER-02", "VER-03", "VER-04"],
        targets=[
            _make_target(
                "adv03-p1-placement-2",
                1,
                (72.0, 320.0, 352.0, 390.0),
                action="redact",
                target_type="raster_image",
                tokens=[token],
            )
        ],
        preserved_regions=[
            _make_target(
                "adv03-p1-placement-1-keep",
                1,
                (72.0, 120.0, 352.0, 190.0),
                action="preserve",
                target_type="raster_image",
                tokens=[token],
            )
        ],
        sha256=_sha256_file(pdf_path),
    )


def _build_adv_04_shared_resources_dict(pdf_path: Path) -> AdversarialFixtureMetadata:
    """Case 4: Shared indirect /Resources dictionary across 2 pages."""
    target_token = "SYNTHETIC-ADV04-P1-SECRET-900-00-0004"
    safe_p1 = "SYNTHETIC-ADV04-P1-SAFE-HEADER"
    safe_p2 = "SYNTHETIC-ADV04-P2-SAFE-CONTENT"

    pdf = pikepdf.Pdf.new()
    p1 = pdf.add_blank_page(page_size=(612.0, 792.0))
    p2 = pdf.add_blank_page(page_size=(612.0, 792.0))

    shared_font = _new_helvetica_font(pdf)
    # Also place a small shared RGB Image XObject inside the shared /Resources dict.
    img_stream = pdf.make_stream(b"\x20\x90\xe0" * (4 * 4))
    img_stream["/Type"] = pikepdf.Name("/XObject")
    img_stream["/Subtype"] = pikepdf.Name("/Image")
    img_stream["/Width"] = 4
    img_stream["/Height"] = 4
    img_stream["/ColorSpace"] = pikepdf.Name("/DeviceRGB")
    img_stream["/BitsPerComponent"] = 8

    shared_resources = pdf.make_indirect(
        pikepdf.Dictionary(
            Font=pikepdf.Dictionary(F1=shared_font),
            XObject=pikepdf.Dictionary(Im0=img_stream),
        )
    )
    p1.obj["/Resources"] = shared_resources
    p2.obj["/Resources"] = shared_resources

    p1_ops = (
        _draw_text_op(safe_p1, iso_x=72.0, iso_y=_visual_to_iso_y(72.0))
        + _draw_text_op(target_token, iso_x=72.0, iso_y=_visual_to_iso_y(198.0))
        + b"q 40 0 0 40 72 300 cm /Im0 Do Q\n"
    )
    p2_ops = (
        _draw_text_op(safe_p2, iso_x=72.0, iso_y=_visual_to_iso_y(72.0))
        + b"q 40 0 0 40 72 300 cm /Im0 Do Q\n"
    )
    p1.obj["/Contents"] = pdf.make_stream(p1_ops)
    p2.obj["/Contents"] = pdf.make_stream(p2_ops)
    _save_clean_pikepdf(pdf, pdf_path)

    return AdversarialFixtureMetadata(
        fixture_id="ADV-04",
        case_number=4,
        title="Shared Indirect /Resources Dictionary Across Two Pages",
        category="shared_resources_dict",
        filename=pdf_path.name,
        page_count=2,
        pages=[_page_spec(1), _page_spec(2)],
        attack_vector=(
            "Page 1 and Page 2 share the same indirect /Resources dictionary object. "
            "Mutating Page 1's /Resources dict in-place breaks Page 2 bindings or leaks XObject references."
        ),
        expected_extraction_behavior="Page 1 and Page 2 resolve /Resources to the same indirect objgen.",
        expected_redaction_behavior=(
            "Clone Page 1's /Resources dictionary before modifying resources/redacting Page 1; Page 2 text and image survive."
        ),
        expected_ver01_pre_redaction="FAIL",
        expected_ver03_pre_redaction="PASS",
        expected_post_redaction_checks=["VER-01", "VER-03", "VER-04"],
        targets=[
            _make_target(
                "adv04-p1-secret",
                1,
                (70.0, 180.0, 380.0, 210.0),
                action="redact",
                target_type="native_text",
                tokens=[target_token],
            )
        ],
        preserved_regions=[
            _make_target(
                "adv04-p1-safe",
                1,
                (70.0, 55.0, 360.0, 85.0),
                action="preserve",
                target_type="native_text",
                tokens=[safe_p1],
            ),
            _make_target(
                "adv04-p2-safe",
                2,
                (70.0, 55.0, 360.0, 85.0),
                action="preserve",
                target_type="native_text",
                tokens=[safe_p2],
            ),
        ],
        sha256=_sha256_file(pdf_path),
    )


def create_deep_nested_form_xobject_pdf(out_path: Path, *, depth: int = 12) -> Path:
    """Create a >10-level nested Form XObject PDF to test fail-closed depth limits (RED-04)."""
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612.0, 792.0))
    font = _new_helvetica_font(pdf)

    inner_ops = _draw_text_op("SYNTHETIC-DEEP-FORM-SECRET", iso_x=10.0, iso_y=12.0)
    current = pdf.make_stream(inner_ops)
    current["/Type"] = pikepdf.Name("/XObject")
    current["/Subtype"] = pikepdf.Name("/Form")
    current["/BBox"] = pikepdf.Array([0, 0, 320, 40])
    current["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))

    for level in range(depth - 1):
        wrapper = pdf.make_stream(f"q /{f'Fm{level}'} Do Q\n".encode("ascii"))
        wrapper["/Type"] = pikepdf.Name("/XObject")
        wrapper["/Subtype"] = pikepdf.Name("/Form")
        wrapper["/BBox"] = pikepdf.Array([0, 0, 320, 40])
        wrapper["/Resources"] = pikepdf.Dictionary(
            XObject=pikepdf.Dictionary({f"/Fm{level}": current})
        )
        current = wrapper

    page.obj["/Resources"] = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(F1=font),
        XObject=pikepdf.Dictionary(FmTop=current),
    )
    page.obj["/Contents"] = pdf.make_stream(b"q 1 0 0 1 72 582 cm /FmTop Do Q\n")
    _save_clean_pikepdf(pdf, out_path)
    return out_path


def _build_adv_05_nested_shared_form_xobject(pdf_path: Path) -> AdversarialFixtureMetadata:
    """Case 5: Nested and shared Form XObject across 2 pages."""
    target_token = "SYNTHETIC-ADV05-FORM-SECRET-005"
    safe_p1 = "SYNTHETIC-ADV05-P1-SAFE-HEADER"
    safe_p2 = "SYNTHETIC-ADV05-P2-SAFE-HEADER"

    pdf = pikepdf.Pdf.new()
    p1 = pdf.add_blank_page(page_size=(612.0, 792.0))
    p2 = pdf.add_blank_page(page_size=(612.0, 792.0))
    font = _new_helvetica_font(pdf)

    inner_form = pdf.make_stream(_draw_text_op(target_token, iso_x=4.0, iso_y=10.0))
    inner_form["/Type"] = pikepdf.Name("/XObject")
    inner_form["/Subtype"] = pikepdf.Name("/Form")
    inner_form["/BBox"] = pikepdf.Array([0, 0, 280, 30])
    inner_form["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))

    outer_form = pdf.make_stream(b"q /FmInner Do Q\n")
    outer_form["/Type"] = pikepdf.Name("/XObject")
    outer_form["/Subtype"] = pikepdf.Name("/Form")
    outer_form["/BBox"] = pikepdf.Array([0, 0, 280, 30])
    outer_form["/Resources"] = pikepdf.Dictionary(
        XObject=pikepdf.Dictionary(FmInner=inner_form)
    )

    p1.obj["/Resources"] = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(F1=font),
        XObject=pikepdf.Dictionary(FmOuter=outer_form),
    )
    p2.obj["/Resources"] = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(F1=font),
        XObject=pikepdf.Dictionary(FmOuter=outer_form),
    )

    # Page 1 places FmOuter inside target visual [72, 180, 352, 210] -> ISO y0 = 792 - 210 = 582
    p1.obj["/Contents"] = pdf.make_stream(
        _draw_text_op(safe_p1, iso_x=72.0, iso_y=_visual_to_iso_y(72.0))
        + b"q 1 0 0 1 72 582 cm /FmOuter Do Q\n"
    )
    # Page 2 places the shared FmOuter at a different preserved region [72, 420, 352, 450] -> ISO y0 = 342
    p2.obj["/Contents"] = pdf.make_stream(
        _draw_text_op(safe_p2, iso_x=72.0, iso_y=_visual_to_iso_y(72.0))
        + b"q 1 0 0 1 72 342 cm /FmOuter Do Q\n"
    )
    _save_clean_pikepdf(pdf, pdf_path)

    return AdversarialFixtureMetadata(
        fixture_id="ADV-05",
        case_number=5,
        title="Nested and Shared Form XObject Across Two Pages",
        category="nested_shared_form_xobject",
        filename=pdf_path.name,
        page_count=2,
        pages=[_page_spec(1), _page_spec(2)],
        attack_vector=(
            "Outer Form XObject /FmOuter wraps nested /FmInner containing synthetic text and is shared across Page 1 and Page 2. "
            "Top-level page content stream checks miss Form XObject text; in-place modification corrupts Page 2."
        ),
        expected_extraction_behavior="pdfplumber/VER-01 extracts text inside nested Form XObject on both pages.",
        expected_redaction_behavior=(
            "Decouple /FmOuter on Page 1 (and recursively nested Form XObjects), scrub Page 1 box, and leave Page 2 intact."
        ),
        expected_ver01_pre_redaction="FAIL",
        expected_ver03_pre_redaction="PASS",
        expected_post_redaction_checks=["VER-01", "VER-03", "VER-04"],
        targets=[
            _make_target(
                "adv05-p1-nested-form",
                1,
                (70.0, 178.0, 354.0, 212.0),
                action="redact",
                target_type="form_xobject_text",
                tokens=[target_token],
            )
        ],
        preserved_regions=[
            _make_target(
                "adv05-p2-shared-form-keep",
                2,
                (70.0, 418.0, 354.0, 452.0),
                action="preserve",
                target_type="form_xobject_text",
                tokens=[target_token],
            )
        ],
        sha256=_sha256_file(pdf_path),
    )


def _build_adv_06_invisible_3tr_ocr_layer(pdf_path: Path) -> AdversarialFixtureMetadata:
    """Case 6: Invisible 3 Tr OCR layer (aligned + 2 pt shifted straddling edge)."""
    aligned_token = "SYNTHETIC-ADV06-3TR-ALIGNED"
    shifted_token = "SYNTHETIC-ADV06-3TR-SHIFT2PT"
    safe_token = "SYNTHETIC-ADV06-3TR-SAFE-KEEP"

    banner_1 = _render_banner_png("SCAN-BOX-1", width=310, height=34, bg_rgba=(230, 230, 235, 255), mode="RGB")
    banner_2 = _render_banner_png("SCAN-BOX-2", width=310, height=34, bg_rgba=(230, 230, 235, 255), mode="RGB")

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 72), "SYNTHETIC-ADV06-VISIBLE-HEADER", fontsize=11)
    page.insert_image((72, 180, 382, 214), stream=banner_1)
    page.insert_image((72, 280, 382, 314), stream=banner_2)

    # Aligned 3 Tr text inside Target 1 [72, 180, 382, 214]
    page.insert_text((76, 202), aligned_token, fontsize=11, render_mode=3)
    # 2 pt shifted 3 Tr text straddling the top edge (y0=280) of Target 2 [72, 280, 382, 314]
    page.insert_text((76, 280), shifted_token, fontsize=11, render_mode=3)
    # Safe 3 Tr OCR text well outside targets
    page.insert_text((76, 440), safe_token, fontsize=11, render_mode=3)

    raw = doc.tobytes(garbage=4, deflate=False)
    doc.close()
    _strip_docinfo_repack(raw, pdf_path)

    return AdversarialFixtureMetadata(
        fixture_id="ADV-06",
        case_number=6,
        title="Invisible 3 Tr OCR Layer (Aligned and 2 pt Shifted)",
        category="invisible_ocr_layer",
        filename=pdf_path.name,
        page_count=1,
        pages=[_page_spec(1)],
        attack_vector=(
            "Invisible PDF text rendering mode '3 Tr' lies behind raster scan strips: one aligned inside the target box "
            "and one shifted 2 pt across the target boundary so partial glyph-box redaction can miss it."
        ),
        expected_extraction_behavior="pdftotext/pdfplumber extracts all three invisible 3 Tr strings despite visual invisibility.",
        expected_redaction_behavior=(
            "Both aligned and 2 pt shifted 3 Tr spans intersecting targets must be removed; safe 3 Tr text outside targets survives."
        ),
        expected_ver01_pre_redaction="FAIL",
        expected_ver03_pre_redaction="PASS",
        expected_post_redaction_checks=["VER-01", "VER-02", "VER-03"],
        targets=[
            _make_target(
                "adv06-3tr-aligned",
                1,
                (72.0, 180.0, 382.0, 214.0),
                action="redact",
                target_type="invisible_3tr",
                tokens=[aligned_token],
            ),
            _make_target(
                "adv06-3tr-shifted-2pt",
                1,
                (72.0, 280.0, 382.0, 314.0),
                action="redact",
                target_type="invisible_3tr",
                tokens=[shifted_token],
            ),
        ],
        preserved_regions=[
            _make_target(
                "adv06-3tr-safe-keep",
                1,
                (72.0, 422.0, 382.0, 450.0),
                action="preserve",
                target_type="invisible_3tr",
                tokens=[safe_token],
            )
        ],
        sha256=_sha256_file(pdf_path),
    )


def _build_adv_07_ligatures_kerning_tj(pdf_path: Path) -> AdversarialFixtureMetadata:
    """Case 7: Ligatures (fi/fl/ffi) and kerning-split TJ arrays."""
    kerning_display = "SYNTHETIC-900-00-0007"
    safe_text = "SYNTHETIC-ADV07-SAFE-OFFICE-FILE"

    ligature_tounicode_cmap = (
        b"/CIDInit /ProcSet findresource begin\n"
        b"12 dict begin\n"
        b"begincmap\n"
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        b"/CMapName /Adobe-Identity-UCS def\n"
        b"/CMapType 2 def\n"
        b"1 begincodespacerange\n"
        b"<00> <FF>\n"
        b"endcodespacerange\n"
        b"3 beginbfchar\n"
        b"<01> <FB01>\n"
        b"<02> <FB02>\n"
        b"<03> <FB03>\n"
        b"endbfchar\n"
        b"endcmap\n"
        b"CMapName currentdict /CMap defineresource pop\n"
        b"end\n"
        b"end\n"
    )

    pdf = pikepdf.Pdf.new()
    mw, mh = LETTER_MEDIABOX[2] - LETTER_MEDIABOX[0], LETTER_MEDIABOX[3] - LETTER_MEDIABOX[1]
    pg = pdf.add_blank_page(page_size=(mw, mh))
    pg.obj["/MediaBox"] = pikepdf.Array(list(LETTER_MEDIABOX))

    f_base = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
            Encoding=pikepdf.Name("/WinAnsiEncoding"),
        )
    )
    f_lig = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
            Encoding=pikepdf.Dictionary(
                Type=pikepdf.Name("/Encoding"),
                BaseEncoding=pikepdf.Name("/WinAnsiEncoding"),
                Differences=pikepdf.Array(
                    [1, pikepdf.Name("/fi"), pikepdf.Name("/fl"), pikepdf.Name("/ffi")]
                ),
            ),
            ToUnicode=pdf.make_stream(ligature_tounicode_cmap),
        )
    )
    pg.obj["/Resources"] = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(FAdv=f_base, FLig=f_lig),
    )

    content_ops = (
        f"BT /FAdv 11.00 Tf 1 0 0 1 72.00 720.00 Tm ({safe_text}) Tj ET\n".encode("ascii")
        + (
            b"BT /FAdv 12.00 Tf 1 0 0 1 72.00 594.00 Tm "
            b"[(SYNTHETIC) -120 (-) 80 (900) -140 (-) 60 (00) -140 (-) 60 (0007)] TJ ET\n"
        )
        + b"BT /FLig 12.00 Tf 1 0 0 1 72.00 568.00 Tm (Con\x01dential O\x03ce \x02ow 900-00-0007) Tj ET\n"
    )
    pg.obj["/Contents"] = pdf.make_stream(content_ops)
    _save_clean_pikepdf(pdf, pdf_path, keep_docinfo=False)

    return AdversarialFixtureMetadata(
        fixture_id="ADV-07",
        case_number=7,
        title="Ligatures (fi/fl/ffi) and Kerning-Split TJ Arrays",
        category="ligatures_and_kerning",
        filename=pdf_path.name,
        page_count=1,
        pages=[_page_spec(1)],
        attack_vector=(
            "Synthetic SSN/token is split across numeric kerning adjustments inside a PDF 'TJ' array and paired with "
            "Unicode ligatures (fi/fl/ffi), defeating naive byte-stream regex matching."
        ),
        expected_extraction_behavior=(
            "Raw PDF bytes do not contain contiguous 'SYNTHETIC-900-00-0007'; pdfplumber/VER-01 reconstructs glyphs cleanly."
        ),
        expected_redaction_behavior=(
            "All kerning-split TJ runs and ligature glyphs inside target box are destroyed; safe header survives."
        ),
        expected_ver01_pre_redaction="FAIL",
        expected_ver03_pre_redaction="PASS",
        expected_post_redaction_checks=["VER-01", "VER-03"],
        targets=[
            _make_target(
                "adv07-kerning-tj-and-ligatures",
                1,
                (70.0, 182.0, 420.0, 236.0),
                action="redact",
                target_type="kerning_tj_ligature",
                tokens=[kerning_display, "Confidential Office flow 900-00-0007"],
            )
        ],
        preserved_regions=[
            _make_target(
                "adv07-safe-header",
                1,
                (70.0, 55.0, 360.0, 85.0),
                action="preserve",
                target_type="native_text",
                tokens=[safe_text],
            )
        ],
        sha256=_sha256_file(pdf_path),
    )


def _build_adv_08_tight_line_spacing(pdf_path: Path) -> AdversarialFixtureMetadata:
    """Case 8: Tight line spacing (10 pt font, 10.5 pt leading)."""
    above_line = "SYNTHETIC-ADV08-SAFE-ABOVE-LINE"
    middle_token = "SYNTHETIC-ADV08-SECRET-MIDDLE-900-00-0008"
    below_line = "SYNTHETIC-ADV08-SAFE-BELOW-LINE"

    # Baselines in ISO bottom-left coords: y = 600.5, 590.0, 579.5 (10.5 pt leading).
    ops = (
        _draw_text_op(above_line, iso_x=72.0, iso_y=600.5, font_size=10.0)
        + _draw_text_op(middle_token, iso_x=72.0, iso_y=590.0, font_size=10.0)
        + _draw_text_op(below_line, iso_x=72.0, iso_y=579.5, font_size=10.0)
    )
    pdf = _build_pikepdf_single_page(ops)
    _save_clean_pikepdf(pdf, pdf_path)

    # Measure exact visual coordinates of each line with pdfplumber/pymupdf so target tightly isolates line 2.
    doc = pymupdf.open(str(pdf_path))
    pg = doc[0]
    mid_rect = pg.search_for(middle_token)[0]
    above_rect = pg.search_for(above_line)[0]
    below_rect = pg.search_for(below_line)[0]
    doc.close()

    # Keep target tightly bounded inside the middle line so VER-01 (0.5 pt tolerance)
    # captures only the middle line without clipping neighbor lines 10.5 pt away.
    mid_center_y = (float(mid_rect.y0) + float(mid_rect.y1)) / 2.0
    tight_y0 = max(mid_center_y - 3.0, float(above_rect.y1) + 1.5)
    tight_y1 = min(mid_center_y + 3.0, float(below_rect.y0) - 1.5)
    if tight_y1 <= tight_y0:
        tight_y0 = mid_center_y - 2.0
        tight_y1 = mid_center_y + 2.0

    return AdversarialFixtureMetadata(
        fixture_id="ADV-08",
        case_number=8,
        title="Tight Line Spacing (10 pt Font, 10.5 pt Leading)",
        category="tight_line_spacing",
        filename=pdf_path.name,
        page_count=1,
        pages=[_page_spec(1)],
        attack_vector=(
            "Three lines packed at 10 pt font and 10.5 pt leading. Excessive vertical padding or coarse line-box expansion "
            "accidentally deletes safe neighboring lines above and below the target PII."
        ),
        expected_extraction_behavior="All three tight lines are distinct in pdfplumber with ~0.5 pt inter-line gap.",
        expected_redaction_behavior=(
            "Middle target line is completely removed while neighboring lines above and below remain readable."
        ),
        expected_ver01_pre_redaction="FAIL",
        expected_ver03_pre_redaction="PASS",
        expected_post_redaction_checks=["VER-01", "VER-03"],
        targets=[
            _make_target(
                "adv08-tight-middle-line",
                1,
                (float(mid_rect.x0), float(tight_y0), float(mid_rect.x1), float(tight_y1)),
                action="redact",
                target_type="native_text",
                tokens=[middle_token],
            )
        ],
        preserved_regions=[
            _make_target(
                "adv08-safe-above-line",
                1,
                (float(above_rect.x0), float(above_rect.y0), float(above_rect.x1), float(above_rect.y1)),
                action="preserve",
                target_type="native_text",
                tokens=[above_line],
            ),
            _make_target(
                "adv08-safe-below-line",
                1,
                (float(below_rect.x0), float(below_rect.y0), float(below_rect.x1), float(below_rect.y1)),
                action="preserve",
                target_type="native_text",
                tokens=[below_line],
            ),
        ],
        sha256=_sha256_file(pdf_path),
    )


def _build_adv_09_cropbox_rotated_multipage(pdf_path: Path) -> AdversarialFixtureMetadata:
    """Case 9: Non-zero /CropBox [50 50 562 742] with /Rotate 90, 180, 270 across 3 pages."""
    rotations = [90, 180, 270]
    cx0, cy0, cx1, cy1 = NONZERO_CROPBOX
    crop_w = cx1 - cx0  # 512.0
    crop_h = cy1 - cy0  # 692.0

    pdf = pikepdf.Pdf.new()
    font = _new_helvetica_font(pdf)

    targets: list[AdversarialTargetSpec] = []
    preserved: list[AdversarialTargetSpec] = []
    pages: list[AdversarialPageSpec] = []

    for idx, rot in enumerate(rotations, start=1):
        page = pdf.add_blank_page(page_size=(612.0, 792.0))
        page.obj["/MediaBox"] = pikepdf.Array(list(LETTER_MEDIABOX))
        page.obj["/CropBox"] = pikepdf.Array(list(NONZERO_CROPBOX))
        page.obj["/Rotate"] = rot
        page.obj["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))

        secret = f"SYNTHETIC-ADV09-P{idx}-ROT{rot}-SECRET"
        safe = f"SYNTHETIC-ADV09-P{idx}-ROT{rot}-SAFE"

        # Draw secret in ISO MediaBox coords inside CropBox: x in [110, 390], ISO y baseline = 560.
        # Unrotated top-left CropBox coords:
        # unrot_x0 = 110 - 50 = 60, unrot_y0 = 742 - 578 = 164, unrot_x1 = 390 - 50 = 340, unrot_y1 = 742 - 550 = 192.
        # Safe text at ISO (110, 680) -> unrot_y in [44, 72].
        ops = (
            _draw_text_op(safe, iso_x=110.0, iso_y=680.0, font_size=11.0)
            + _draw_text_op(secret, iso_x=110.0, iso_y=560.0, font_size=11.0)
        )
        page.obj["/Contents"] = pdf.make_stream(ops)

        vis_secret: VisualRect = unrot_to_visual_rect((55.0, 162.0, 360.0, 196.0), crop_w, crop_h, rot)
        vis_safe: VisualRect = unrot_to_visual_rect((55.0, 42.0, 360.0, 76.0), crop_w, crop_h, rot)

        pages.append(_page_spec(idx, mediabox=LETTER_MEDIABOX, cropbox=NONZERO_CROPBOX, rotation=rot))
        targets.append(
            _make_target(
                f"adv09-p{idx}-rot{rot}-secret",
                idx,
                vis_secret.as_tuple(),
                action="redact",
                target_type="native_text",
                tokens=[secret],
            )
        )
        preserved.append(
            _make_target(
                f"adv09-p{idx}-rot{rot}-safe",
                idx,
                vis_safe.as_tuple(),
                action="preserve",
                target_type="native_text",
                tokens=[safe],
            )
        )

    _save_clean_pikepdf(pdf, pdf_path)

    return AdversarialFixtureMetadata(
        fixture_id="ADV-09",
        case_number=9,
        title="Non-Zero /CropBox [50 50 562 742] With 90/180/270 Rotations",
        category="cropbox_and_rotation",
        filename=pdf_path.name,
        page_count=3,
        pages=pages,
        attack_vector=(
            "Non-zero CropBox offset [50 50 562 742] combined with /Rotate 90, 180, and 270 across 3 pages. "
            "Coordinate transform bugs miss target text or redact wrong quadrants."
        ),
        expected_extraction_behavior="VER-01 maps visual CropBox coordinates accurately across all three rotations.",
        expected_redaction_behavior=(
            "Redacting each visual target removes only the rotated secret text while preserving safe text on all 3 pages."
        ),
        expected_ver01_pre_redaction="FAIL",
        expected_ver03_pre_redaction="PASS",
        expected_post_redaction_checks=["VER-01", "VER-03", "VER-04"],
        targets=targets,
        preserved_regions=preserved,
        sha256=_sha256_file(pdf_path),
    )


def _build_adv_10_full_hidden_data_payload(pdf_path: Path) -> AdversarialFixtureMetadata:
    """Case 10: Full hidden-data payload covering all forbidden structural PDF keys."""
    visible_token = "SYNTHETIC-ADV10-VISIBLE-900-00-0010"
    safe_header = "SYNTHETIC-ADV10-SAFE-HEADER"
    hidden_tokens = [
        "SYNTHETIC-ADV10-INFO-AUTHOR",
        "SYNTHETIC-ADV10-XMP-CATALOG",
        "SYNTHETIC-ADV10-XMP-XOBJECT",
        "SYNTHETIC-ADV10-ACROFORM-900-00-0010",
        "SYNTHETIC-ADV10-STICKYNOTE",
        "SYNTHETIC-ADV10-FREETEXT",
        "SYNTHETIC-ADV10-HIGHLIGHT",
        "SYNTHETIC-ADV10-EMBEDDED-FILE",
        "SYNTHETIC-ADV10-JS-OPENACTION",
        "SYNTHETIC-ADV10-OUTLINE-BOOKMARK",
        "SYNTHETIC-ADV10-PIECEINFO-CAT",
        "SYNTHETIC-ADV10-PIECEINFO-PAGE",
        "SYNTHETIC-ADV10-PIECEINFO-XOBJ",
        "SYNTHETIC-ADV10-STRUCT-ACTUALTEXT",
        "SYNTHETIC-ADV10-INLINE-ACTUALTEXT",
        "SYNTHETIC-ADV10-HIDDEN-OCG-OFF",
    ]

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 72), safe_header, fontsize=11)
    page.insert_text((72, 198), visible_token, fontsize=12)

    # Hidden OCG off-by-default layer
    ocg_xref = doc.add_ocg("ADV10_Hidden_Layer", on=False)
    page.insert_text((72, 260), "SYNTHETIC-ADV10-HIDDEN-OCG-OFF", fontsize=11, oc=ocg_xref)

    # Annotations: StickyNote (/Text), FreeText, Highlight
    page.add_text_annot((420, 120), "SYNTHETIC-ADV10-STICKYNOTE")
    page.add_freetext_annot(pymupdf.Rect(400, 170, 560, 200), "SYNTHETIC-ADV10-FREETEXT")
    hl = page.add_highlight_annot(pymupdf.Rect(72, 184, 340, 204))
    hl.set_info(content="SYNTHETIC-ADV10-HIGHLIGHT")
    hl.update()

    # AcroForm + Widget
    widget = pymupdf.Widget()
    widget.rect = pymupdf.Rect(72, 300, 320, 328)
    widget.field_name = "synthetic_adv10_ssn"
    widget.field_value = "SYNTHETIC-ADV10-ACROFORM-900-00-0010"
    widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    page.add_widget(widget)

    # Embedded file
    doc.embfile_add("adv10_secret.txt", b"SYNTHETIC-ADV10-EMBEDDED-FILE")

    # Document /Info + Catalog XMP + Outlines
    doc.set_metadata(
        {
            "author": "SYNTHETIC-ADV10-INFO-AUTHOR",
            "title": "SYNTHETIC-ADV10-INFO-TITLE",
            "keywords": "SYNTHETIC-ADV10-INFO-KEYWORDS",
        }
    )
    doc.set_xml_metadata(
        '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:title>SYNTHETIC-ADV10-XMP-CATALOG</dc:title>"
        "</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end=\"w\"?>"
    )
    doc.set_toc([[1, "SYNTHETIC-ADV10-OUTLINE-BOOKMARK", 1]])

    raw = doc.tobytes(garbage=4, deflate=False)
    doc.close()

    # Inject remaining structural keys cleanly with pikepdf
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        pg = pdf.pages[0]
        cat = pdf.Root

        # XObject carrying both XObject-level /Metadata and XObject-level /PieceInfo
        xobj = pdf.make_stream(b"q 0 0 0 rg 0 0 10 10 re f Q\n")
        xobj["/Type"] = pikepdf.Name("/XObject")
        xobj["/Subtype"] = pikepdf.Name("/Form")
        xobj["/BBox"] = pikepdf.Array([0, 0, 10, 10])
        xobj_xmp = pdf.make_stream(
            b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            b"<x:xmpmeta>SYNTHETIC-ADV10-XMP-XOBJECT</x:xmpmeta>"
        )
        xobj_xmp["/Type"] = pikepdf.Name("/Metadata")
        xobj_xmp["/Subtype"] = pikepdf.Name("/XML")
        xobj["/Metadata"] = xobj_xmp
        xobj["/PieceInfo"] = pikepdf.Dictionary(
            VendorApp=pikepdf.Dictionary(Private=pikepdf.String("SYNTHETIC-ADV10-PIECEINFO-XOBJ"))
        )
        if "/Resources" not in pg.obj:
            pg.obj["/Resources"] = pikepdf.Dictionary()
        if "/XObject" not in pg.obj["/Resources"]:
            pg.obj["/Resources"]["/XObject"] = pikepdf.Dictionary()
        pg.obj["/Resources"]["/XObject"]["/FmMeta"] = xobj

        # /Thumb stream on Page 1
        thumb = pdf.make_stream(b"\xff\x00\x00" * 4)
        thumb["/Width"] = 2
        thumb["/Height"] = 2
        thumb["/ColorSpace"] = pikepdf.Name("/DeviceRGB")
        thumb["/BitsPerComponent"] = 8
        pg.obj["/Thumb"] = thumb

        # Catalog & Page /PieceInfo
        cat["/PieceInfo"] = pikepdf.Dictionary(
            VendorApp=pikepdf.Dictionary(Private=pikepdf.String("SYNTHETIC-ADV10-PIECEINFO-CAT"))
        )
        pg.obj["/PieceInfo"] = pikepdf.Dictionary(
            VendorApp=pikepdf.Dictionary(Private=pikepdf.String("SYNTHETIC-ADV10-PIECEINFO-PAGE"))
        )

        # Active content: /OpenAction (/JavaScript), /AA (/URI), /Launch, /DSS, /XFA
        cat["/OpenAction"] = pikepdf.Dictionary(
            S=pikepdf.Name("/JavaScript"),
            JS=pikepdf.String("/* SYNTHETIC-ADV10-JS-OPENACTION */"),
        )
        cat["/AA"] = pikepdf.Dictionary(
            WC=pikepdf.Dictionary(
                S=pikepdf.Name("/URI"),
                URI=pikepdf.String("https://adv10.example.invalid/leak"),
            )
        )
        pg.obj["/AA"] = pikepdf.Dictionary(
            O=pikepdf.Dictionary(
                S=pikepdf.Name("/Launch"),
                F=pikepdf.String("adv10-launch.invalid"),
            )
        )
        cat["/DSS"] = pikepdf.Dictionary(Certs=pikepdf.Array([]))
        if "/AcroForm" in cat:
            cat["/AcroForm"]["/XFA"] = pdf.make_stream(b"<xdp:xdp>SYNTHETIC-ADV10-XFA</xdp:xdp>")

        # /StructTreeRoot with /ActualText and /Alt
        cat["/StructTreeRoot"] = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/StructTreeRoot"),
                K=pikepdf.Dictionary(
                    Type=pikepdf.Name("/StructElem"),
                    S=pikepdf.Name("/P"),
                    ActualText=pikepdf.String("SYNTHETIC-ADV10-STRUCT-ACTUALTEXT"),
                    Alt=pikepdf.String("SYNTHETIC-ADV10-STRUCT-ALT"),
                ),
            )
        )

        # Inline BDC /ActualText /Alt + /FmMeta Do
        inline_mc = pdf.make_stream(
            b"/Span << /ActualText (SYNTHETIC-ADV10-INLINE-ACTUALTEXT) /Alt (SYNTHETIC-ADV10-INLINE-ALT) >> BDC EMC\n"
            b"q 1 0 0 1 72 400 cm /FmMeta Do Q\n"
        )
        contents = pg.obj["/Contents"]
        if isinstance(contents, pikepdf.Array):
            contents.append(inline_mc)
        else:
            pg.obj["/Contents"] = pikepdf.Array([contents, inline_mc])

        # Pin deterministic synthetic timestamps on /Info, embedded file /Params, and any dated annotations.
        if "/Info" not in pdf.trailer:
            pdf.trailer["/Info"] = pdf.make_indirect(pikepdf.Dictionary())
        pdf.trailer["/Info"]["/CreationDate"] = pikepdf.String(SYNTHETIC_PDF_TIMESTAMP)
        pdf.trailer["/Info"]["/ModDate"] = pikepdf.String(SYNTHETIC_PDF_TIMESTAMP)

        if "/Names" in cat and "/EmbeddedFiles" in cat["/Names"]:
            ef_names = cat["/Names"]["/EmbeddedFiles"].get("/Names", pikepdf.Array())
            for item in ef_names:
                if isinstance(item, pikepdf.Dictionary) and "/EF" in item:
                    ef_dict = item["/EF"]
                    for ef_key in list(ef_dict.keys()):
                        ef_stream = ef_dict[ef_key]
                        if "/Params" not in ef_stream:
                            ef_stream["/Params"] = pikepdf.Dictionary()
                        ef_stream["/Params"]["/CreationDate"] = pikepdf.String(
                            SYNTHETIC_PDF_TIMESTAMP
                        )
                        ef_stream["/Params"]["/ModDate"] = pikepdf.String(SYNTHETIC_PDF_TIMESTAMP)

        if "/Annots" in pg.obj:
            for annot in pg.obj["/Annots"]:
                for annot_date_key in ("/CreationDate", "/M"):
                    if annot_date_key in annot:
                        annot[annot_date_key] = pikepdf.String(SYNTHETIC_PDF_TIMESTAMP)

        _save_clean_pikepdf(pdf, pdf_path, keep_docinfo=True)

    return AdversarialFixtureMetadata(
        fixture_id="ADV-10",
        case_number=10,
        title="Full Hidden-Data Structural Payload",
        category="hidden_data_payload",
        filename=pdf_path.name,
        page_count=1,
        pages=[_page_spec(1)],
        attack_vector=(
            "Bundles /Info, Catalog & XObject XMP /Metadata, /AcroForm + Widget + /XFA, /Text /FreeText /Highlight annotations, "
            "/EmbeddedFiles, /JavaScript /OpenAction /AA /URI /Launch, /Outlines, /Thumb, Catalog/Page/XObject /PieceInfo, "
            "/StructTreeRoot + inline /ActualText /Alt, off-by-default /OCProperties, and /DSS."
        ),
        expected_extraction_behavior="VER-03 flags every forbidden structural category and fails closed.",
        expected_redaction_behavior=(
            "RED-05/06 strips all forbidden metadata, annotations, forms, embedded files, active content, hidden OCGs, and struct trees."
        ),
        expected_ver01_pre_redaction="FAIL",
        expected_ver03_pre_redaction="FAIL",
        expected_post_redaction_checks=["VER-01", "VER-03"],
        targets=[
            _make_target(
                "adv10-visible-target",
                1,
                (70.0, 180.0, 380.0, 212.0),
                action="redact",
                target_type="hidden_data",
                tokens=[visible_token, *hidden_tokens],
            )
        ],
        preserved_regions=[
            _make_target(
                "adv10-safe-header",
                1,
                (70.0, 55.0, 350.0, 85.0),
                action="preserve",
                target_type="native_text",
                tokens=[safe_header],
            )
        ],
        sha256=_sha256_file(pdf_path),
    )


def _build_adv_11_incremental_eof_history(pdf_path: Path) -> AdversarialFixtureMetadata:
    """Case 11: Multi-revision incremental PDF (>= 2 %%EOF) retaining Rev 1 secret."""
    rev1_token = "SYNTHETIC-ADV11-REV1-HISTORICAL-SECRET"
    safe_header = "SYNTHETIC-ADV11-SAFE-HEADER"

    pdf = _build_pikepdf_single_page(
        _draw_text_op(safe_header, iso_x=72.0, iso_y=_visual_to_iso_y(72.0))
        + _draw_text_op(rev1_token, iso_x=72.0, iso_y=_visual_to_iso_y(198.0))
    )
    _save_clean_pikepdf(pdf, pdf_path, keep_docinfo=False)
    rev1_len = pdf_path.stat().st_size

    # Append a genuine incremental revision using PyMuPDF saveIncr() that hides Rev 1 visually
    # while leaving the Revision 1 content stream + first %%EOF marker intact in raw bytes.
    doc_incr = pymupdf.open(str(pdf_path))
    pg = doc_incr[0]
    shape = pg.new_shape()
    shape.draw_rect(pymupdf.Rect(70, 180, 420, 212))
    shape.finish(color=(1.0, 1.0, 1.0), fill=(1.0, 1.0, 1.0))
    shape.commit()
    pg.insert_text((72, 200), "SYNTHETIC-ADV11-REV2-COVER-NOTE", fontsize=10)
    doc_incr.saveIncr()
    doc_incr.close()

    raw_incr = pdf_path.read_bytes()
    rev1_bytes = raw_incr[:rev1_len]
    incr_tail = raw_incr[rev1_len:]
    pinned_rev2_id = hashlib.sha256(rev1_bytes + b":ADV-11-REV2").hexdigest().upper().encode("ascii")

    def _pin_incr_id(match: re.Match[bytes]) -> bytes:
        prefix, id1, suffix = match.group(1), match.group(2), match.group(3)
        return prefix + pinned_rev2_id[: len(id1)] + suffix

    normalized_tail, replaced = re.subn(
        rb"(/ID\s*\[\s*<[0-9A-Fa-f]+>\s*<)([0-9A-Fa-f]+)(>\s*\])",
        _pin_incr_id,
        incr_tail,
        count=1,
    )
    if replaced != 1:
        raise RuntimeError("Expected trailer /ID array in ADV-11 incremental revision")
    pdf_path.write_bytes(rev1_bytes + normalized_tail)

    assert pdf_path.read_bytes().count(b"%%EOF") >= 2

    return AdversarialFixtureMetadata(
        fixture_id="ADV-11",
        case_number=11,
        title="Multi-Revision Incremental Update History (>= 2 %%EOF)",
        category="incremental_history",
        filename=pdf_path.name,
        page_count=1,
        pages=[_page_spec(1)],
        attack_vector=(
            "Incremental save appends a second %%EOF revision covering the target area visually while Revision 1's "
            "unredacted secret survives in the earlier PDF byte range."
        ),
        expected_extraction_behavior=(
            "VER-03 detects >=2 %%EOF markers (INCREMENTAL_UPDATE_EOF) and qpdf/raw scan exposes Revision 1 payload."
        ),
        expected_redaction_behavior=(
            "RED-06 rewrites non-incrementally (garbage=4, eof_count == 1) with zero Revision 1 secret in uncompressed qpdf dump."
        ),
        expected_ver01_pre_redaction="FAIL",
        expected_ver03_pre_redaction="FAIL",
        expected_post_redaction_checks=["VER-01", "VER-03"],
        targets=[
            _make_target(
                "adv11-rev1-secret",
                1,
                (70.0, 180.0, 420.0, 212.0),
                action="redact",
                target_type="incremental_history",
                tokens=[rev1_token],
            )
        ],
        preserved_regions=[
            _make_target(
                "adv11-safe-header",
                1,
                (70.0, 55.0, 350.0, 85.0),
                action="preserve",
                target_type="native_text",
                tokens=[safe_header],
            )
        ],
        sha256=_sha256_file(pdf_path),
    )


def _build_adv_12_fake_black_overlay(pdf_path: Path) -> AdversarialFixtureMetadata:
    """Case 12: Fake black-box overlay negative self-test (must FAIL VER-01)."""
    target_token = "SYNTHETIC-ADV12-FAKE-OVERLAY-SECRET"
    safe_header = "SYNTHETIC-ADV12-SAFE-HEADER"

    ops = (
        _draw_text_op(safe_header, iso_x=72.0, iso_y=_visual_to_iso_y(72.0))
        + _draw_text_op(target_token, iso_x=72.0, iso_y=_visual_to_iso_y(198.0))
        + _draw_rect_op(70.0, 580.0, 380.0, 612.0, rgb=(0.0, 0.0, 0.0))
    )
    pdf = _build_pikepdf_single_page(ops)
    _save_clean_pikepdf(pdf, pdf_path)

    return AdversarialFixtureMetadata(
        fixture_id="ADV-12",
        case_number=12,
        title="Fake Black-Box Overlay Negative Self-Test",
        category="fake_overlay",
        filename=pdf_path.name,
        page_count=1,
        pages=[_page_spec(1)],
        attack_vector=(
            "Draws an opaque black rectangle directly over live native text without removing the underlying Tj stream. "
            "Appears redacted visually but leaks completely via copy/paste and text extraction."
        ),
        expected_extraction_behavior="VER-01 MUST detect residual text under the black rectangle and return FAIL.",
        expected_redaction_behavior=(
            "Acts as a negative self-test for VER-01/VER-02; destructive redaction strips underlying text operators."
        ),
        expected_ver01_pre_redaction="FAIL",
        expected_ver03_pre_redaction="PASS",
        expected_post_redaction_checks=["VER-01", "VER-02", "VER-03"],
        targets=[
            _make_target(
                "adv12-fake-overlay",
                1,
                (70.0, 180.0, 380.0, 212.0),
                action="redact",
                target_type="fake_overlay",
                tokens=[target_token],
            )
        ],
        preserved_regions=[
            _make_target(
                "adv12-safe-header",
                1,
                (70.0, 55.0, 350.0, 85.0),
                action="preserve",
                target_type="native_text",
                tokens=[safe_header],
            )
        ],
        sha256=_sha256_file(pdf_path),
    )


def _vector_digit_strokes(iso_x: float, iso_y: float, w: float = 12.0, h: float = 18.0) -> bytes:
    """Draw unmistakable outlined vector box-glyph paths ('PII-13' block vectors, zero fonts)."""
    # Draw 4 geometric outlined glyphs inside [iso_x, iso_x + 80] x [iso_y, iso_y + h]
    strokes: list[bytes] = [b"q 0.05 0.05 0.05 RG 1.8 w"]
    # 'P' outline
    x = iso_x
    strokes.append(f"{x:.1f} {iso_y:.1f} m {x:.1f} {iso_y + h:.1f} l {x + w:.1f} {iso_y + h:.1f} l {x + w:.1f} {iso_y + h * 0.5:.1f} l {x:.1f} {iso_y + h * 0.5:.1f} l S".encode("ascii"))
    # 'I'
    x += w + 8.0
    strokes.append(f"{x:.1f} {iso_y:.1f} m {x + w:.1f} {iso_y:.1f} l {x + w * 0.5:.1f} {iso_y:.1f} m {x + w * 0.5:.1f} {iso_y + h:.1f} l {x:.1f} {iso_y + h:.1f} m {x + w:.1f} {iso_y + h:.1f} l S".encode("ascii"))
    # 'I'
    x += w + 8.0
    strokes.append(f"{x:.1f} {iso_y:.1f} m {x + w:.1f} {iso_y:.1f} l {x + w * 0.5:.1f} {iso_y:.1f} m {x + w * 0.5:.1f} {iso_y + h:.1f} l {x:.1f} {iso_y + h:.1f} m {x + w:.1f} {iso_y + h:.1f} l S".encode("ascii"))
    # '-' + '1' + '3'
    x += w + 8.0
    strokes.append(f"{x:.1f} {iso_y + h * 0.5:.1f} m {x + 8.0:.1f} {iso_y + h * 0.5:.1f} l S".encode("ascii"))
    x += 14.0
    strokes.append(f"{x + 4.0:.1f} {iso_y:.1f} m {x + 4.0:.1f} {iso_y + h:.1f} l S".encode("ascii"))
    x += 12.0
    strokes.append(
        f"{x:.1f} {iso_y + h:.1f} m {x + w:.1f} {iso_y + h:.1f} l {x + w:.1f} {iso_y:.1f} l {x:.1f} {iso_y:.1f} l {x:.1f} {iso_y + h * 0.5:.1f} m {x + w:.1f} {iso_y + h * 0.5:.1f} l S".encode(
            "ascii"
        )
    )
    strokes.append(b"Q\n")
    return b" ".join(strokes)


def _build_adv_13_vector_outlined_text_and_signature(pdf_path: Path) -> AdversarialFixtureMetadata:
    """Case 13: Vector-outlined text and manual vector signature straddling redaction boundary."""
    safe_header = "SYNTHETIC-ADV13-SAFE-HEADER"
    # Visual target box: [72, 180, 360, 230] -> ISO y in [562, 612].
    # Outlined vector glyphs sit inside ISO x=[84..190], y=[585..603].
    # Blue manual vector signature straddles left (x=64 < 72) and right (x=370 > 360) edges!
    # Safe green vector bar sits well below at ISO y=440 (visual y=352).
    ops = (
        _draw_text_op(safe_header, iso_x=72.0, iso_y=_visual_to_iso_y(72.0))
        + _vector_digit_strokes(iso_x=84.0, iso_y=585.0)
        + (
            b"q 0.05 0.15 0.85 RG 2.2 w "
            b"64.0 578.0 m 120.0 598.0 l 195.0 568.0 l 285.0 604.0 l 370.0 574.0 l S Q\n"
        )
        + b"q 0.05 0.55 0.15 RG 2.0 w 72.0 440.0 m 360.0 440.0 l S Q\n"
    )
    pdf = _build_pikepdf_single_page(ops)
    _save_clean_pikepdf(pdf, pdf_path)

    return AdversarialFixtureMetadata(
        fixture_id="ADV-13",
        case_number=13,
        title="Vector-Outlined Text and Straddling Manual Vector Signature",
        category="vector_outlined_and_signature",
        filename=pdf_path.name,
        page_count=1,
        pages=[_page_spec(1)],
        attack_vector=(
            "Contains fontless vector-outlined characters ('PII-13') plus a blue cursive vector signature path straddling "
            "the target box boundaries. Text-only extractors see zero text; PyMuPDF IF_COVERED mode leaves straddling strokes."
        ),
        expected_extraction_behavior=(
            "pdfplumber extracts zero text inside target box; rendered pixels and vector drawing inspection reveal strokes."
        ),
        expected_redaction_behavior=(
            "RED-03/04 removes both outlined glyphs and straddling blue signature strokes (requires touched-line-art mode) "
            "while preserving the safe green vector line."
        ),
        expected_ver01_pre_redaction="PASS",
        expected_ver03_pre_redaction="PASS",
        expected_post_redaction_checks=["VER-02", "VER-03", "VER-04"],
        targets=[
            _make_target(
                "adv13-vector-outlined-and-signature",
                1,
                (72.0, 180.0, 360.0, 230.0),
                action="redact",
                target_type="vector_outlined_and_signature",
                tokens=["VECTOR-OUTLINED-PII-13", "STRADDLING-BLUE-SIGNATURE"],
            )
        ],
        preserved_regions=[
            _make_target(
                "adv13-safe-header",
                1,
                (70.0, 55.0, 350.0, 85.0),
                action="preserve",
                target_type="native_text",
                tokens=[safe_header],
            ),
            _make_target(
                "adv13-safe-green-vector",
                1,
                (70.0, 344.0, 362.0, 360.0),
                action="preserve",
                target_type="vector_path",
                tokens=["SAFE-GREEN-VECTOR-BAR"],
            ),
        ],
        sha256=_sha256_file(pdf_path),
    )


_FIXTURE_BUILDERS = [
    ("ADV-01-shared-image-xobject.pdf", _build_adv_01_shared_image_xobject),
    ("ADV-02-shared-smask-png.pdf", _build_adv_02_shared_smask_png),
    ("ADV-03-same-page-dual-image.pdf", _build_adv_03_same_page_dual_image),
    ("ADV-04-shared-resources-dict.pdf", _build_adv_04_shared_resources_dict),
    ("ADV-05-nested-shared-form-xobject.pdf", _build_adv_05_nested_shared_form_xobject),
    ("ADV-06-invisible-3tr-ocr-layer.pdf", _build_adv_06_invisible_3tr_ocr_layer),
    ("ADV-07-ligatures-kerning-tj.pdf", _build_adv_07_ligatures_kerning_tj),
    ("ADV-08-tight-line-spacing.pdf", _build_adv_08_tight_line_spacing),
    ("ADV-09-cropbox-rotated-multipage.pdf", _build_adv_09_cropbox_rotated_multipage),
    ("ADV-10-full-hidden-data-payload.pdf", _build_adv_10_full_hidden_data_payload),
    ("ADV-11-incremental-eof-history.pdf", _build_adv_11_incremental_eof_history),
    ("ADV-12-fake-black-overlay.pdf", _build_adv_12_fake_black_overlay),
    ("ADV-13-vector-outlined-text-and-signature.pdf", _build_adv_13_vector_outlined_text_and_signature),
]


def build_adversarial_suite(output_dir: Path) -> AdversarialSuiteManifest:
    """Build all 13 DATA-05 adversarial PDF fixtures, annotations, and manifest.json."""
    pdfs_dir = output_dir / "pdfs"
    annots_dir = output_dir / "annotations"
    pdfs_dir.mkdir(parents=True, exist_ok=True)
    annots_dir.mkdir(parents=True, exist_ok=True)

    fixtures: list[AdversarialFixtureMetadata] = []
    for filename, builder in _FIXTURE_BUILDERS:
        pdf_path = pdfs_dir / filename
        meta = builder(pdf_path)
        fixtures.append(meta)

        annot_name = re.sub(r"\.pdf$", ".json", filename)
        annot_path = annots_dir / annot_name
        annot_path.write_text(meta.model_dump_json(indent=2) + "\n", encoding="utf-8")

    manifest = AdversarialSuiteManifest(
        total_fixtures=len(fixtures),
        fixtures=fixtures,
    )
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return manifest


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build DATA-05 13-case adversarial PDF suite.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("evaluation/adversarial_suite"),
        help="Destination directory for manifest.json, pdfs/, and annotations/.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    manifest = build_adversarial_suite(args.output_dir)
    print(
        f"Generated {manifest.total_fixtures} adversarial fixtures at {args.output_dir.resolve()}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
