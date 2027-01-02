"""Per-page PDF classification (OCR-01)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

import pymupdf

from app.contracts.document_ir import PageClassification, PageIR, PageQuality
from app.contracts.geometry import clip_cropbox_to_mediabox


@dataclass(frozen=True)
class ClassifierConfig:
    """Thresholds for per-page NATIVE / SCANNED_FLATTENED / MIXED classification."""

    min_visible_chars: int = 1
    min_image_pts: float = 24.0
    min_image_px: int = 32
    mixed_min_image_coverage: float = 0.005


@dataclass(frozen=True)
class PageClassificationMetrics:
    """Inspection counters captured when classifying a page."""

    visible_chars: int
    invisible_chars: int
    has_untrusted_ocr_layer: bool
    total_images: int
    qualifying_images: int
    image_coverage_ratio: float
    max_image_pixels: int
    vector_drawings: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PageClassificationResult:
    """Per-page classification result and page geometry metadata."""

    page_number: int
    classification: PageClassification
    quality: PageQuality
    unrot_width: float
    unrot_height: float
    visual_width: float
    visual_height: float
    rotation_deg: int
    mediabox: List[float]
    cropbox: List[float]
    has_untrusted_ocr_layer: bool
    metrics: PageClassificationMetrics
    warnings: List[str] = field(default_factory=list)

    def to_page_ir(self) -> PageIR:
        """Build an initial PageIR from classification metadata."""
        return PageIR(
            page_number=self.page_number,
            classification=self.classification,
            quality=self.quality,
            unrot_width=self.unrot_width,
            unrot_height=self.unrot_height,
            visual_width=self.visual_width,
            visual_height=self.visual_height,
            rotation_deg=self.rotation_deg,
            mediabox=list(self.mediabox),
            cropbox=list(self.cropbox),
            has_untrusted_ocr_layer=self.has_untrusted_ocr_layer,
            warnings=list(self.warnings),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "page_number": self.page_number,
            "classification": self.classification.value,
            "quality": self.quality.value,
            "unrot_width": self.unrot_width,
            "unrot_height": self.unrot_height,
            "visual_width": self.visual_width,
            "visual_height": self.visual_height,
            "rotation_deg": self.rotation_deg,
            "mediabox": self.mediabox,
            "cropbox": self.cropbox,
            "has_untrusted_ocr_layer": self.has_untrusted_ocr_layer,
            "metrics": self.metrics.to_dict(),
            "warnings": self.warnings,
        }


def _count_visible_glyphs(trace_entry: Dict[str, Any]) -> int:
    chars = trace_entry.get("chars") or ()
    return sum(
        1
        for ch in chars
        if isinstance(ch[0], int) and 0 <= ch[0] <= 0x10FFFF and not chr(ch[0]).isspace()
    )


def _clip_area(bbox: Sequence[float], width: float, height: float) -> float:
    x0 = max(0.0, min(float(bbox[0]), width))
    y0 = max(0.0, min(float(bbox[1]), height))
    x1 = max(x0, min(float(bbox[2]), width))
    y1 = max(y0, min(float(bbox[3]), height))
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


def classify_page(
    page: pymupdf.Page,
    page_number: Optional[int] = None,
    config: Optional[ClassifierConfig] = None,
) -> PageClassificationResult:
    """Classify a single PDF page as NATIVE, SCANNED_FLATTENED, or MIXED."""
    cfg = config or ClassifierConfig()
    resolved_page_number = page_number if page_number is not None else int(page.number) + 1

    visual_w = float(page.rect.width)
    visual_h = float(page.rect.height)
    rotation_deg = int(page.rotation) % 360
    if rotation_deg not in (0, 90, 180, 270):
        rotation_deg = 0
    unrot_w = visual_h if rotation_deg in (90, 270) else visual_w
    unrot_h = visual_w if rotation_deg in (90, 270) else visual_h

    crop = page.cropbox
    media = page.mediabox
    eff_crop, norm_media = clip_cropbox_to_mediabox(
        (float(crop.x0), float(crop.y0), float(crop.x1), float(crop.y1)),
        (float(media.x0), float(media.y0), float(media.x1), float(media.y1)),
    )

    visible_chars = 0
    invisible_chars = 0
    for trace in page.get_texttrace():
        char_count = _count_visible_glyphs(trace)
        if char_count == 0:
            continue
        # Treat render mode 3 or zero opacity as an untrusted scanner OCR layer.
        raw_opacity = trace.get("opacity", 1.0)
        opacity = 1.0 if raw_opacity is None else float(raw_opacity)
        if trace.get("type") == 3 or opacity <= 0.0:
            invisible_chars += char_count
        else:
            visible_chars += char_count

    has_untrusted_ocr_layer = invisible_chars > 0

    images = page.get_image_info(xrefs=True)
    page_area = max(unrot_w * unrot_h, 1.0)
    qualifying_images = 0
    qualifying_area = 0.0
    max_image_pixels = 0

    for img in images:
        bbox = img.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        bw = abs(float(bbox[2]) - float(bbox[0]))
        bh = abs(float(bbox[3]) - float(bbox[1]))
        iw = int(img.get("width", 0))
        ih = int(img.get("height", 0))
        # get_image_info() returns bboxes in unrotated CropBox space regardless of /Rotate.
        clipped = _clip_area(bbox, unrot_w, unrot_h)
        if (
            bw >= cfg.min_image_pts
            and bh >= cfg.min_image_pts
            and iw >= cfg.min_image_px
            and ih >= cfg.min_image_px
            and clipped > 0.0
        ):
            qualifying_images += 1
            qualifying_area += clipped
            max_image_pixels = max(max_image_pixels, iw * ih)

    image_coverage_ratio = min(1.0, qualifying_area / page_area)
    warnings: List[str] = []
    quality = PageQuality.OK
    vector_drawings = 0

    if visible_chars >= cfg.min_visible_chars:
        if qualifying_images > 0 and image_coverage_ratio >= cfg.mixed_min_image_coverage:
            classification = PageClassification.MIXED
        else:
            classification = PageClassification.NATIVE
    else:
        classification = PageClassification.SCANNED_FLATTENED
        if qualifying_images == 0:
            vector_drawings = len(page.get_drawings())
            quality = PageQuality.NEEDS_ATTENTION
            warnings.append(
                "VECTOR_ONLY_NO_SELECTABLE_TEXT" if vector_drawings > 0 else "EMPTY_PAGE_NO_TEXT_OR_IMAGE"
            )

    if has_untrusted_ocr_layer:
        warnings.append("UNTRUSTED_INVISIBLE_OCR_LAYER")

    metrics = PageClassificationMetrics(
        visible_chars=visible_chars,
        invisible_chars=invisible_chars,
        has_untrusted_ocr_layer=has_untrusted_ocr_layer,
        total_images=len(images),
        qualifying_images=qualifying_images,
        image_coverage_ratio=round(image_coverage_ratio, 6),
        max_image_pixels=max_image_pixels,
        vector_drawings=vector_drawings,
    )

    return PageClassificationResult(
        page_number=resolved_page_number,
        classification=classification,
        quality=quality,
        unrot_width=unrot_w,
        unrot_height=unrot_h,
        visual_width=visual_w,
        visual_height=visual_h,
        rotation_deg=rotation_deg,
        mediabox=list(norm_media),
        cropbox=list(eff_crop),
        has_untrusted_ocr_layer=has_untrusted_ocr_layer,
        metrics=metrics,
        warnings=warnings,
    )


def classify_document(
    doc_or_path: Union[pymupdf.Document, str, Path],
    config: Optional[ClassifierConfig] = None,
) -> List[PageClassificationResult]:
    """Classify every page in a PDF document."""
    if isinstance(doc_or_path, pymupdf.Document):
        return [classify_page(doc_or_path[idx], idx + 1, config) for idx in range(len(doc_or_path))]

    with pymupdf.open(str(doc_or_path)) as doc:
        return classify_document(doc, config=config)
