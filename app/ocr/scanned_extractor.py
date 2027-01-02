"""Scanned page rendering, skew estimation/deskew, and OCR token extraction (OCR-03, OCR-07)."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pymupdf
from PIL import Image

try:
    import cv2  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional in minimal CI environments
    cv2 = None  # type: ignore[assignment]

from app.contracts.document_ir import PageQuality, TokenIR
from app.contracts.geometry import (
    PageTransforms,
    build_page_transforms,
    clip_cropbox_to_mediabox,
    ocr_bbox_to_visual_rect,
)
from app.ocr.tesseract_engine import OcrEngineResult, TesseractOcrEngine

_LOGGER = logging.getLogger(__name__)
_SKEW_DEADBAND_DEG = 0.05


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
        elif channels in (3, 4):
            if cv2 is not None:
                code = cv2.COLOR_BGR2GRAY if channels == 3 else cv2.COLOR_BGRA2GRAY
                gray = cv2.cvtColor(image, code)
            else:
                b = image[:, :, 0].astype(np.float32)
                g = image[:, :, 1].astype(np.float32)
                r = image[:, :, 2].astype(np.float32)
                gray = np.clip(0.114 * b + 0.587 * g + 0.299 * r, 0, 255).astype(np.uint8)
        else:
            raise ValueError(f"Unsupported channel count {channels} for grayscale conversion.")
    else:
        raise ValueError(f"Expected 2D or 3D image array, got shape {image.shape}.")

    if gray.dtype != np.uint8:
        gray = np.clip(gray, 0, 255).astype(np.uint8)
    return gray


def _otsu_binary_inv(gray_u8: np.ndarray) -> np.ndarray:
    if cv2 is not None:
        _, bw = cv2.threshold(gray_u8, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        return bw
    hist = np.bincount(gray_u8.ravel(), minlength=256).astype(np.float64)
    total = float(gray_u8.size)
    sum_total = float(np.dot(np.arange(256, dtype=np.float64), hist))
    best_thresh = 127
    max_var = -1.0
    w_b = 0.0
    sum_b = 0.0
    for t in range(256):
        w_b += hist[t]
        if w_b == 0.0:
            continue
        w_f = total - w_b
        if w_f == 0.0:
            break
        sum_b += float(t) * hist[t]
        m_diff = (sum_b / w_b) - ((sum_total - sum_b) / w_f)
        between = w_b * w_f * m_diff * m_diff
        if between > max_var:
            max_var = between
            best_thresh = t
    return np.where(gray_u8 <= best_thresh, np.uint8(255), np.uint8(0))


def _compute_rotation_matrix_2d(
    cx: float,
    cy: float,
    ccw_angle_deg: float,
    new_w: int,
    new_h: int,
) -> np.ndarray:
    if cv2 is not None:
        mat = cv2.getRotationMatrix2D((cx, cy), ccw_angle_deg, 1.0)
        mat[0, 2] += (new_w * 0.5) - cx
        mat[1, 2] += (new_h * 0.5) - cy
        return mat
    rad = math.radians(ccw_angle_deg)
    alpha = math.cos(rad)
    beta = math.sin(rad)
    tx = (new_w * 0.5) - alpha * cx - beta * cy
    ty = (new_h * 0.5) + beta * cx - alpha * cy
    return np.array([[alpha, beta, tx], [-beta, alpha, ty]], dtype=np.float64)


def _warp_bgr_or_gray(
    image: np.ndarray,
    m_cv: np.ndarray,
    dst_w: int,
    dst_h: int,
    *,
    nearest: bool = False,
    border_fill: int = 255,
) -> np.ndarray:
    if cv2 is not None:
        interp = cv2.INTER_NEAREST if nearest else cv2.INTER_CUBIC
        border_val: Any = (
            border_fill if image.ndim == 2 else tuple(border_fill for _ in range(image.shape[2]))
        )
        return cv2.warpAffine(
            image,
            m_cv,
            (dst_w, dst_h),
            flags=interp,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=border_val,
        )

    # Compute inverse 2x3 mapping (dst -> src) required by PIL Image.transform(..., AFFINE).
    a, b, tx = float(m_cv[0, 0]), float(m_cv[0, 1]), float(m_cv[0, 2])
    c, d, ty = float(m_cv[1, 0]), float(m_cv[1, 1]), float(m_cv[1, 2])
    det = a * d - b * c
    inv = (
        d / det,
        -b / det,
        (b * ty - d * tx) / det,
        -c / det,
        a / det,
        (c * tx - a * ty) / det,
    )
    resample = Image.Resampling.NEAREST if nearest else Image.Resampling.BICUBIC
    if image.ndim == 2:
        pil_in = Image.fromarray(image)
        pil_out = pil_in.transform((dst_w, dst_h), Image.Transform.AFFINE, inv, resample=resample, fillcolor=border_fill)
        return np.array(pil_out, dtype=np.uint8)
    channels = image.shape[2]
    fill_rgb = tuple(border_fill for _ in range(channels))
    pil_in = Image.fromarray(image)
    pil_out = pil_in.transform((dst_w, dst_h), Image.Transform.AFFINE, inv, resample=resample, fillcolor=fill_rgb)
    return np.array(pil_out, dtype=np.uint8)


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
        dst_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
        if cv2 is not None:
            small = cv2.resize(gray, dst_size, interpolation=cv2.INTER_AREA)
        else:
            small = np.array(Image.fromarray(gray).resize(dst_size, Image.Resampling.BILINEAR), dtype=np.uint8)
    else:
        small = gray

    if int(small.max()) - int(small.min()) < 5:
        return 0.0

    bw = _otsu_binary_inv(small)
    fg_pixels = int(np.count_nonzero(bw))
    if fg_pixels < 20 or fg_pixels > int(0.85 * bw.size):
        return 0.0

    sh, sw = bw.shape
    # Pad onto a fixed diagonal canvas so rotated angles never clip foreground ink at borders.
    diag = int(math.ceil(math.hypot(sw, sh)))

    def _profile_variance(angle_deg: float) -> float:
        mat = _compute_rotation_matrix_2d(sw * 0.5, sh * 0.5, -float(angle_deg), diag, diag)
        rotated = _warp_bgr_or_gray(bw, mat, diag, diag, nearest=True, border_fill=0)
        proj = rotated.sum(axis=1, dtype=np.float64)
        return float(np.var(proj))

    coarse_angles = np.arange(-float(max_abs_angle), float(max_abs_angle) + 1e-9, 0.5)
    best_coarse = float(max(coarse_angles, key=_profile_variance))

    fine_lo = max(-float(max_abs_angle), best_coarse - 0.6)
    fine_hi = min(float(max_abs_angle), best_coarse + 0.6)
    fine_angles = np.arange(fine_lo, fine_hi + 1e-9, 0.05)
    best_fine = float(max(fine_angles, key=_profile_variance))

    return 0.0 if abs(best_fine) < _SKEW_DEADBAND_DEG else round(best_fine, 4)


def deskew_image(image: np.ndarray, angle_deg: float) -> Tuple[np.ndarray, np.ndarray]:
    """Rotate image by ``-angle_deg`` on an expanded canvas with zero clipping.

    Returns ``(deskewed_image, m_cv)`` where ``m_cv`` is the 2x3 OpenCV affine matrix mapping
    pre-deskew pixel coordinates directly into the expanded deskewed pixel coordinates.
    """
    if image is None or image.size == 0:
        raise ValueError("Input image for deskew_image must not be empty.")
    angle = float(angle_deg)
    if not math.isfinite(angle):
        raise ValueError(f"angle_deg must be finite, got {angle_deg}.")

    if abs(angle) < _SKEW_DEADBAND_DEG:
        identity = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64)
        return image.copy(), identity

    h, w = image.shape[:2]
    cx, cy = w * 0.5, h * 0.5
    rad = math.radians(-angle)
    cos_a = abs(math.cos(rad))
    sin_a = abs(math.sin(rad))
    new_w = int(math.ceil(h * sin_a + w * cos_a))
    new_h = int(math.ceil(h * cos_a + w * sin_a))

    m_cv = _compute_rotation_matrix_2d(cx, cy, -angle, new_w, new_h)
    deskewed = _warp_bgr_or_gray(image, m_cv, new_w, new_h, nearest=False, border_fill=255)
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
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)

    # Guard against MuPDF integer ceiling pushing the longest side 1 px past max_image_dim.
    if max(pix.width, pix.height) > max_image_dim:
        effective_dpi *= (float(max_image_dim) / float(max(pix.width, pix.height))) * 0.9999
        scale = effective_dpi / 72.0
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)

    buf = np.frombuffer(pix.samples, dtype=np.uint8)
    rgb = buf.reshape(pix.height, pix.width, pix.n).copy()[:, :, :3]
    bgr = np.ascontiguousarray(rgb[:, :, ::-1])
    gray = _to_uint8_gray(bgr)

    return bgr, gray, effective_dpi, int(pix.width), int(pix.height)


def extract_scanned_page(
    page: pymupdf.Page,
    engine: Optional[TesseractOcrEngine] = None,
    dpi: float = 300.0,
    max_image_dim: int = 4096,
    low_conf_threshold: float = 0.6,
) -> ScannedExtractionResult:
    """Render a PDF page, deskew it, run Tesseract OCR, and map boxes to visual CropBox space."""
    if dpi <= 0.0 or not math.isfinite(float(dpi)):
        raise ValueError(f"dpi must be positive and finite, got {dpi}.")
    if max_image_dim <= 0:
        raise ValueError(f"max_image_dim must be positive, got {max_image_dim}.")
    if not 0.0 <= low_conf_threshold <= 1.0:
        raise ValueError(f"low_conf_threshold must be within [0, 1], got {low_conf_threshold}.")

    try:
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
        eff_crop_w = eff_crop[2] - eff_crop[0]
        user_unit = (unrot_w / eff_crop_w) if eff_crop_w > 0.0 else 1.0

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
            cropbox=eff_crop,
            mediabox=norm_media,
            dpi=effective_dpi,
            deskew_cv2_matrix=m_cv.tolist(),
            user_unit=user_unit,
        )

        active_engine = engine if engine is not None else TesseractOcrEngine()
        ocr_result: OcrEngineResult = active_engine.recognize_image(deskewed_bgr)
    except Exception as exc:
        _LOGGER.warning("Scanned extraction failed with %s", type(exc).__name__)
        fallback_transforms = build_page_transforms(1.0, 1.0, 0)
        return ScannedExtractionResult(
            tokens=[],
            quality=PageQuality.FAILED,
            skew_angle_deg=0.0,
            effective_dpi=float(dpi),
            transforms=fallback_transforms,
            mean_ocr_confidence=0.0,
            ocr_status="ERROR",
            warnings=["SCANNED_EXTRACTION_FAILED"],
            rendered_width=0,
            rendered_height=0,
        )

    warnings: List[str] = list(ocr_result.warnings)
    tokens: List[TokenIR] = []

    if ocr_result.status in ("TIMEOUT", "ERROR"):
        quality = PageQuality.FAILED
    elif ocr_result.status == "EMPTY" or not ocr_result.words:
        quality = PageQuality.NEEDS_ATTENTION
        if "EMPTY_IMAGE_PAGE" not in warnings:
            warnings.append("EMPTY_IMAGE_PAGE")
    else:
        for word in ocr_result.words:
            v_rect = ocr_bbox_to_visual_rect(word.bbox, transforms, clamp=True)
            if v_rect.width <= 0.0 or v_rect.height <= 0.0:
                continue
            tokens.append(
                TokenIR(
                    token_id=len(tokens),
                    text=word.text,
                    char_start=0,
                    char_end=0,
                    visual_bbox=list(v_rect.as_tuple()),
                    source="ocr",
                    ocr_confidence=word.confidence,
                )
            )
        if not tokens:
            quality = PageQuality.NEEDS_ATTENTION
            if "EMPTY_IMAGE_PAGE" not in warnings:
                warnings.append("EMPTY_IMAGE_PAGE")
        elif ocr_result.mean_confidence < low_conf_threshold:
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
