"""Unified PDF page extraction and mixed-page fusion pipeline (OCR-09).

Provides ``process_page_to_ir(page, ...) -> PageIR`` covering ``NATIVE``,
``SCANNED_FLATTENED``, and ``MIXED`` pages:
- ``NATIVE``: visible native extraction (filtering ``3 Tr`` / ``opacity <= 0``) ->
  multi-column/table layout ordering (OCR-06) -> quality evaluation (OCR-08).
- ``SCANNED_FLATTENED``: rendered deskewed Tesseract OCR -> layout ordering ->
  quality evaluation.
- ``MIXED``: visible native extraction + page OCR fused in visual ``CropBox``
  space with IoU and native-coverage deduplication (preferring ``source="native"``
  on rasterized echoes of native text while preserving image-only ``source="ocr"``
  tokens) -> layout ordering -> quality evaluation.
"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import List, Optional, Sequence, Tuple

import pymupdf

from app.contracts.document_ir import PageClassification, PageIR, TokenIR
from app.contracts.geometry import (
    PageTransforms,
    VisualRect,
    build_page_transforms,
    clip_cropbox_to_mediabox,
)
from app.ocr.classifier import ClassifierConfig, PageClassificationResult, classify_page
from app.ocr.native_extractor import extract_native_page
from app.ocr.normalizer import normalize_tokens_to_page_text
from app.ocr.quality import evaluate_page_quality
from app.ocr.scanned_extractor import extract_scanned_page
from app.ocr.tesseract_engine import TesseractOcrEngine

_ALNUM_RE = re.compile(r"[^\w]+", re.UNICODE)


def _alnum_key(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", text).replace("\u00ad", "-").casefold()
    return _ALNUM_RE.sub("", nfkc)


def _token_rect(tok: TokenIR) -> Optional[VisualRect]:
    if len(tok.visual_bbox) != 4:
        return None
    x0, y0, x1, y1 = (float(v) for v in tok.visual_bbox)
    if not (math.isfinite(x0) and math.isfinite(y0) and math.isfinite(x1) and math.isfinite(y1)):
        return None
    rx0, rx1 = min(x0, x1), max(x0, x1)
    ry0, ry1 = min(y0, y1), max(y0, y1)
    if rx1 <= rx0 or ry1 <= ry0:
        return None
    return VisualRect(rx0, ry0, rx1, ry1)


def _intersection_area(a: VisualRect, b: VisualRect) -> float:
    ix0 = max(a.x0, b.x0)
    iy0 = max(a.y0, b.y0)
    ix1 = min(a.x1, b.x1)
    iy1 = min(a.y1, b.y1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def _build_page_transforms_from_classification(
    page: pymupdf.Page,
    cls_res: PageClassificationResult,
) -> PageTransforms:
    crop = page.cropbox
    media = page.mediabox
    eff_crop, norm_media = clip_cropbox_to_mediabox(
        (float(crop.x0), float(crop.y0), float(crop.x1), float(crop.y1)),
        (float(media.x0), float(media.y0), float(media.x1), float(media.y1)),
    )
    eff_crop_w = eff_crop[2] - eff_crop[0]
    user_unit = (cls_res.unrot_width / eff_crop_w) if eff_crop_w > 0.0 else 1.0
    return build_page_transforms(
        unrot_width=max(cls_res.unrot_width, 1.0),
        unrot_height=max(cls_res.unrot_height, 1.0),
        rotation_deg=cls_res.rotation_deg,
        cropbox=eff_crop,
        mediabox=norm_media,
        user_unit=user_unit,
    )


def fuse_mixed_tokens(
    native_tokens: Sequence[TokenIR],
    ocr_tokens: Sequence[TokenIR],
    *,
    iou_threshold: float = 0.5,
    ocr_coverage_threshold: float = 0.55,
    native_coverage_threshold: float = 0.65,
) -> List[TokenIR]:
    """Fuse visible native tokens and OCR tokens, dropping rasterized echoes of native text.

    Native tokens always take precedence over overlapping OCR tokens:
    - Any OCR token whose IoU with a single native token is ``>= iou_threshold`` is dropped.
    - Any OCR token whose area is covered ``>= ocr_coverage_threshold`` by one or more native
      tokens (e.g., Tesseract splitting a native email/ID token into two boxes) is dropped.
    - Any OCR token that covers ``>= native_coverage_threshold`` of a native token AND shares
      an alphanumeric substring match (e.g., Tesseract merging two adjacent native words into
      one wider box) is dropped.
    """
    if not (0.0 < float(iou_threshold) <= 1.0):
        raise ValueError(f"iou_threshold must be in (0, 1], got {iou_threshold}")
    if not native_tokens:
        return list(ocr_tokens)
    if not ocr_tokens:
        return list(native_tokens)

    native_entries: List[Tuple[TokenIR, VisualRect, float, str]] = []
    fused: List[TokenIR] = []
    for n_tok in native_tokens:
        n_rect = _token_rect(n_tok)
        if n_rect is None:
            continue
        fused.append(n_tok)
        native_entries.append(
            (n_tok, n_rect, max(n_rect.width * n_rect.height, 1e-6), _alnum_key(n_tok.text))
        )

    if not native_entries:
        return list(ocr_tokens)

    for o_tok in ocr_tokens:
        o_rect = _token_rect(o_tok)
        if o_rect is None:
            continue
        o_area = max(o_rect.width * o_rect.height, 1e-6)
        o_key = _alnum_key(o_tok.text)

        is_duplicate = False
        cumulative_inter = 0.0

        for _, n_rect, n_area, n_key in native_entries:
            inter = _intersection_area(o_rect, n_rect)
            if inter <= 0.0:
                continue

            union = o_area + n_area - inter
            iou = (inter / union) if union > 0.0 else 0.0
            if iou >= iou_threshold:
                is_duplicate = True
                break

            cumulative_inter += inter
            if (cumulative_inter / o_area) >= ocr_coverage_threshold:
                is_duplicate = True
                break

            if (inter / n_area) >= native_coverage_threshold and o_key and n_key:
                if n_key in o_key or o_key in n_key:
                    is_duplicate = True
                    break

        if not is_duplicate:
            fused.append(o_tok)

    return fused


def process_page_to_ir(
    page: pymupdf.Page,
    *,
    page_number: Optional[int] = None,
    engine: Optional[TesseractOcrEngine] = None,
    dpi: float = 300.0,
    max_image_dim: int = 4096,
    low_conf_threshold: float = 0.60,
    iou_threshold: float = 0.50,
    line_y_tolerance: float = 3.0,
    classifier_config: Optional[ClassifierConfig] = None,
) -> PageIR:
    """Classify, extract, fuse, order, and quality-check a single PDF page into ``PageIR``."""
    resolved_page_no = (
        int(page_number)
        if page_number is not None
        else (int(getattr(page, "number", 0)) + 1)
    )
    if resolved_page_no < 1:
        raise ValueError(f"page_number must be >= 1, got {resolved_page_no}")

    cls_res = classify_page(
        page,
        page_number=resolved_page_no,
        config=classifier_config,
    )

    if cls_res.visual_width <= 0.0 or cls_res.visual_height <= 0.0:
        quality, warnings = evaluate_page_quality(
            tokens=[],
            normalized_text="",
            warnings=cls_res.warnings,
            classification=cls_res.classification,
            has_untrusted_ocr_layer=cls_res.has_untrusted_ocr_layer,
            low_ocr_confidence_threshold=low_conf_threshold,
        )
        page_ir = cls_res.to_page_ir()
        page_ir.quality = quality
        page_ir.warnings = warnings
        return page_ir

    if cls_res.classification == PageClassification.NATIVE:
        native_res = extract_native_page(page)
        transforms = _build_page_transforms_from_classification(page, cls_res)
        norm = normalize_tokens_to_page_text(
            native_res.tokens,
            line_y_tolerance=line_y_tolerance,
            transforms=transforms,
        )
        quality, warnings = evaluate_page_quality(
            norm.tokens,
            norm.text,
            warnings=[*cls_res.warnings, *native_res.warnings],
            classification=PageClassification.NATIVE,
            has_untrusted_ocr_layer=cls_res.has_untrusted_ocr_layer,
            low_ocr_confidence_threshold=low_conf_threshold,
        )
        return PageIR(
            page_number=resolved_page_no,
            classification=PageClassification.NATIVE,
            quality=quality,
            unrot_width=cls_res.unrot_width,
            unrot_height=cls_res.unrot_height,
            visual_width=cls_res.visual_width,
            visual_height=cls_res.visual_height,
            rotation_deg=cls_res.rotation_deg,
            mediabox=list(cls_res.mediabox),
            cropbox=list(cls_res.cropbox),
            has_untrusted_ocr_layer=cls_res.has_untrusted_ocr_layer,
            normalized_text=norm.text,
            tokens=norm.tokens,
            warnings=warnings,
        )

    if cls_res.classification == PageClassification.SCANNED_FLATTENED:
        scanned_res = extract_scanned_page(
            page,
            engine=engine,
            dpi=dpi,
            max_image_dim=max_image_dim,
            low_conf_threshold=low_conf_threshold,
        )
        norm = normalize_tokens_to_page_text(
            scanned_res.tokens,
            line_y_tolerance=line_y_tolerance,
            transforms=scanned_res.transforms,
        )
        quality, warnings = evaluate_page_quality(
            norm.tokens,
            norm.text,
            warnings=[*cls_res.warnings, *scanned_res.warnings],
            classification=PageClassification.SCANNED_FLATTENED,
            has_untrusted_ocr_layer=cls_res.has_untrusted_ocr_layer,
            mean_ocr_confidence=scanned_res.mean_ocr_confidence,
            ocr_status=scanned_res.ocr_status,
            low_ocr_confidence_threshold=low_conf_threshold,
        )
        return PageIR(
            page_number=resolved_page_no,
            classification=PageClassification.SCANNED_FLATTENED,
            quality=quality,
            unrot_width=cls_res.unrot_width,
            unrot_height=cls_res.unrot_height,
            visual_width=cls_res.visual_width,
            visual_height=cls_res.visual_height,
            rotation_deg=cls_res.rotation_deg,
            mediabox=list(cls_res.mediabox),
            cropbox=list(cls_res.cropbox),
            has_untrusted_ocr_layer=cls_res.has_untrusted_ocr_layer,
            normalized_text=norm.text,
            tokens=norm.tokens,
            warnings=warnings,
        )

    # MIXED: visible native extraction + full-page OCR deduplicated in visual CropBox space.
    native_res = extract_native_page(page)
    scanned_res = extract_scanned_page(
        page,
        engine=engine,
        dpi=dpi,
        max_image_dim=max_image_dim,
        low_conf_threshold=low_conf_threshold,
    )
    fused_raw = fuse_mixed_tokens(
        native_res.tokens,
        scanned_res.tokens,
        iou_threshold=iou_threshold,
    )
    transforms = _build_page_transforms_from_classification(page, cls_res)
    norm = normalize_tokens_to_page_text(
        fused_raw,
        line_y_tolerance=line_y_tolerance,
        transforms=transforms,
    )

    # On a MIXED page with valid native text, a non-text decorative image/logo should not
    # trigger EMPTY_IMAGE_PAGE or empty-OCR LOW_OCR_CONFIDENCE false alarms.
    scanned_warnings = [
        w
        for w in scanned_res.warnings
        if not (native_res.tokens and w == "EMPTY_IMAGE_PAGE")
    ]
    native_warnings = [
        w
        for w in native_res.warnings
        if not (scanned_res.tokens and w == "EMPTY_NATIVE_TEXT")
    ]
    has_surviving_ocr = any(t.source == "ocr" for t in norm.tokens)
    quality, warnings = evaluate_page_quality(
        norm.tokens,
        norm.text,
        warnings=[*cls_res.warnings, *native_warnings, *scanned_warnings],
        classification=PageClassification.MIXED,
        has_untrusted_ocr_layer=cls_res.has_untrusted_ocr_layer,
        mean_ocr_confidence=(scanned_res.mean_ocr_confidence if has_surviving_ocr else None),
        ocr_status=(None if (native_res.tokens and scanned_res.ocr_status == "EMPTY") else scanned_res.ocr_status),
        low_ocr_confidence_threshold=low_conf_threshold,
    )
    return PageIR(
        page_number=resolved_page_no,
        classification=PageClassification.MIXED,
        quality=quality,
        unrot_width=cls_res.unrot_width,
        unrot_height=cls_res.unrot_height,
        visual_width=cls_res.visual_width,
        visual_height=cls_res.visual_height,
        rotation_deg=cls_res.rotation_deg,
        mediabox=list(cls_res.mediabox),
        cropbox=list(cls_res.cropbox),
        has_untrusted_ocr_layer=cls_res.has_untrusted_ocr_layer,
        normalized_text=norm.text,
        tokens=norm.tokens,
        warnings=warnings,
    )
