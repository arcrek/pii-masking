"""Scanned page rendering, skew estimation/deskew, and OCR token extraction (OCR-03, OCR-07)."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
import pymupdf

from app.contracts.document_ir import PageQuality, TokenIR
from app.contracts.geometry import PageTransforms, build_page_transforms, ocr_bbox_to_visual_rect
from app.ocr.tesseract_engine import OcrEngineResult, TesseractOcrEngine


@dataclass
class ScannedExtractionResult:
    """Extracted OCR tokens, page quality, and coordinate transforms for a scanned page."""

    tokens: List[TokenIR]
    quality: PageQuality
    skew_angle_deg: float
    effective_dpi: float
    transforms: PageTransforms
    mean_ocr_confidence: float
    ocr_status: str
    warnings: List[str] = field(default_factory=list)
    rendered_width: int = 0
    rendered_height: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tokens": [tok.to_dict() for tok in self.tokens],
            "quality": self.quality.value,
            "skew_angle_deg": self.skew_angle_deg,
            "effective_dpi": self.effective_dpi,
            "mean_ocr_confidence": self.mean_ocr_confidence,
            "ocr_status": self.ocr_status,
            "warnings": list(self.warnings),
            "rendered_width": self.rendered_width,
            "rendered_height": self.rendered_height,
            "visual_width": self.transforms.visual_width,
            "visual_height": self.transforms.visual_height,
        }


def _to_uint8_gray(image: np.ndarray) -> np.ndarray:
    if image.ndim == 2:
        gray = image
    elif image.ndim == 3:
        channels = image.shape[2]
        if channels == 1:
            gray = image[:, :, 0]
        elif channels == 3:
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        elif channels == 4:
            gray = cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)
        else:
            raise ValueError(f"Unsupported channel count {channels} for grayscale conversion.")
    else:
        raise ValueError(f"Expected 2D or 3D image array, got shape {image.shape}.")

    if gray.dtype != np.uint8:
        gray = np.clip(gray, 0, 255).astype(np.uint8)
    return gray


def estimate_skew_angle(gray_image: np.ndarray, max_abs_angle: float = 10.0) -> float:
    """Estimate dominant page skew angle (degrees, OpenCV CCW-positive) via projection variance.

    Positive return values indicate text lines slope upward toward the right (requiring a
    rotation by ``-angle`` in ``cv2.getRotationMatrix2D`` to level the lines horizontally).
    """
    if gray_image is None or gray_image.size == 0 or max_abs_angle <= 0.0:
        return 0.0

    gray = _to_uint8_gray(gray_image)
    h, w = gray.shape[:2]
    if min(h, w) < 10:
        return 0.0

    scale = min(1.0, 1000.0 / float(max(h, w)))
    if scale < 1.0:
        small = cv2.resize(
            gray,
            (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        small = gray

    if int(small.max()) - int(small.min()) < 5:
        return 0.0

    _, bw = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    fg_pixels = int(np.count_nonzero(bw))
    if fg_pixels < 20 or fg_pixels > int(0.85 * bw.size):
        return 0.0

    sh, sw = bw.shape
    center = (sw * 0.5, sh * 0.5)
    # Pad onto a fixed diagonal canvas so rotated angles never clip foreground ink at borders.
    diag = int(math.ceil(math.hypot(sw, sh)))
    tx = (diag - sw) * 0.5
    ty = (diag - sh) * 0.5

    def _profile_variance(angle_deg: float) -> float:
        mat = cv2.getRotationMatrix2D(center, -float(angle_deg), 1.0)
        mat[0, 2] += tx
        mat[1, 2] += ty
        rotated = cv2.warpAffine(bw, mat, (diag, diag), flags=cv2.INTER_NEAREST, borderValue=0)
        proj = rotated.sum(axis=1, dtype=np.float64)
        return float(np.var(proj))

    coarse_angles = np.arange(-float(max_abs_angle), float(max_abs_angle) + 1e-9, 0.5)
    best_coarse = float(max(coarse_angles, key=_profile_variance))

    fine_lo = max(-float(max_abs_angle), best_coarse - 0.6)
    fine_hi = min(float(max_abs_angle), best_coarse + 0.6)
    fine_angles = np.arange(fine_lo, fine_hi + 1e-9, 0.05)
    best_fine = float(max(fine_angles, key=_profile_variance))

    return 0.0 if abs(best_fine) < 0.05 else round(best_fine, 4)


def deskew_image(image: np.ndarray, angle_deg: float) -> Tuple[np.ndarray, np.ndarray]:
    """Rotate image by ``-angle_deg`` on an expanded canvas with zero clipping.

    Returns ``(deskewed_image, m_cv)`` where ``m_cv`` is the 2x3 OpenCV affine matrix mapping
    pre-deskew pixel coordinates directly into the expanded deskewed pixel coordinates.
    """
    if image is None or image.size == 0:
        raise ValueError("Input image for deskew_image must not be empty.")

    if abs(float(angle_deg)) < 0.15:
        identity = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64)
        return image.copy(), identity

    h, w = image.shape[:2]
    cx, cy = w * 0.5, h * 0.5
    m_cv = cv2.getRotationMatrix2D((cx, cy), -float(angle_deg), 1.0)

    cos_a = abs(float(m_cv[0, 0]))
    sin_a = abs(float(m_cv[0, 1]))
    new_w = int(math.ceil(h * sin_a + w * cos_a))
    new_h = int(math.ceil(h * cos_a + w * sin_a))

    m_cv[0, 2] += (new_w * 0.5) - cx
    m_cv[1, 2] += (new_h * 0.5) - cy

    if image.ndim == 2:
        border_val: Any = 255
    else:
        border_val = tuple(255 for _ in range(image.shape[2]))

    deskewed = cv2.warpAffine(
        image,
        m_cv,
        (new_w, new_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=border_val,
    )
    return deskewed, m_cv


def _render_page_bgr_and_gray(
    page: pymupdf.Page,
    dpi: float,
    max_image_dim: int,
) -> Tuple[np.ndarray, np.ndarray, float, int, int]:
    vis_w = float(page.rect.width)
    vis_h = float(page.rect.height)
    max_vis_dim = max(vis_w, vis_h)
    if max_vis_dim <= 0.0:
        raise ValueError(f"Page visual dimensions must be positive, got ({vis_w}, {vis_h}).")

    effective_dpi = float(dpi)
    if max_vis_dim * (effective_dpi / 72.0) > float(max_image_dim):
        effective_dpi = (float(max_image_dim) * 72.0) / max_vis_dim

    scale = effective_dpi / 72.0
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)

    # Guard against MuPDF integer ceiling pushing the longest side 1 px past max_image_dim.
    if max(pix.width, pix.height) > max_image_dim:
        effective_dpi *= (float(max_image_dim) / float(max(pix.width, pix.height))) * 0.9999
        scale = effective_dpi / 72.0
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)

    buf = np.frombuffer(pix.samples, dtype=np.uint8)
    if pix.n == 1:
        gray = buf.reshape(pix.height, pix.width).copy()
        bgr = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    elif pix.n == 3:
        rgb = buf.reshape(pix.height, pix.width, 3).copy()
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    else:
        raw = buf.reshape(pix.height, pix.width, pix.n).copy()
        bgr = cv2.cvtColor(raw[:, :, :3], cv2.COLOR_RGB2BGR)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    return bgr, gray, effective_dpi, int(pix.width), int(pix.height)


def extract_scanned_page(
    page: pymupdf.Page,
    engine: Optional[TesseractOcrEngine] = None,
    dpi: float = 300.0,
    max_image_dim: int = 4096,
    low_conf_threshold: float = 0.6,
) -> ScannedExtractionResult:
    """Render a PDF page, deskew it, run Tesseract OCR, and map boxes to visual CropBox space."""
    if dpi <= 0.0:
        raise ValueError(f"dpi must be positive, got {dpi}.")
    if max_image_dim <= 0:
        raise ValueError(f"max_image_dim must be positive, got {max_image_dim}.")
    if not 0.0 <= low_conf_threshold <= 1.0:
        raise ValueError(f"low_conf_threshold must be within [0, 1], got {low_conf_threshold}.")

    crop = page.cropbox
    media = page.mediabox
    unrot_w = float(crop.width)
    unrot_h = float(crop.height)
    rotation_deg = int(page.rotation) % 360

    bgr, gray, effective_dpi, rendered_w, rendered_h = _render_page_bgr_and_gray(
        page=page,
        dpi=dpi,
        max_image_dim=max_image_dim,
    )

    skew_angle_deg = estimate_skew_angle(gray)
    deskewed_bgr, m_cv = deskew_image(bgr, skew_angle_deg)

    transforms = build_page_transforms(
        unrot_width=unrot_w,
        unrot_height=unrot_h,
        rotation_deg=rotation_deg,
        cropbox=[float(crop.x0), float(crop.y0), float(crop.x1), float(crop.y1)],
        mediabox=[float(media.x0), float(media.y0), float(media.x1), float(media.y1)],
        dpi=effective_dpi,
        deskew_cv2_matrix=m_cv,
    )

    active_engine = engine if engine is not None else TesseractOcrEngine()
    ocr_result: OcrEngineResult = active_engine.recognize_image(deskewed_bgr)
    warnings: List[str] = list(ocr_result.warnings)
    tokens: List[TokenIR] = []

    if ocr_result.status in ("TIMEOUT", "ERROR"):
        quality = PageQuality.FAILED
    elif ocr_result.status == "EMPTY" or not ocr_result.words:
        quality = PageQuality.NEEDS_ATTENTION
        if "EMPTY_IMAGE_PAGE" not in warnings:
            warnings.append("EMPTY_IMAGE_PAGE")
    else:
        for idx, word in enumerate(ocr_result.words):
            v_rect = ocr_bbox_to_visual_rect(word.bbox, transforms, clamp=True)
            tokens.append(
                TokenIR(
                    token_id=idx,
                    text=word.text,
                    char_start=0,
                    char_end=0,
                    visual_bbox=list(v_rect.as_tuple()),
                    source="ocr",
                    ocr_confidence=word.confidence,
                )
            )
        if ocr_result.mean_confidence < low_conf_threshold:
            quality = PageQuality.NEEDS_ATTENTION
            if "LOW_OCR_CONFIDENCE" not in warnings:
                warnings.append("LOW_OCR_CONFIDENCE")
        else:
            quality = PageQuality.OK

    return ScannedExtractionResult(
        tokens=tokens,
        quality=quality,
        skew_angle_deg=skew_angle_deg,
        effective_dpi=effective_dpi,
        transforms=transforms,
        mean_ocr_confidence=ocr_result.mean_confidence,
        ocr_status=ocr_result.status,
        warnings=warnings,
        rendered_width=rendered_w,
        rendered_height=rendered_h,
    )
