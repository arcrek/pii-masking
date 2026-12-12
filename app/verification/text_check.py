"""VER-01: Independent text redaction verification using pdfplumber only."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple, Union

import pdfplumber

from app.contracts.geometry import VisualRect
from app.verification._logging import suppress_parser_logs
from app.verification.models import (
    CheckResult,
    RedactionTarget,
    VerificationFinding,
    sanitize_region_id,
    sha256_text,
)

CHECK_CODE_VER01 = "VER-01"
_BOUNDS_EPSILON_PT = 1e-3


@dataclass(frozen=True)
class _PageCoordinateFrame:
    """Resolved pdfplumber page coordinate frame in visual top-left CropBox points."""

    mediabox_origin: Tuple[float, float]
    cropbox_offset: Tuple[float, float]
    user_unit: float
    visual_width: float
    visual_height: float


def _resolve_pdf_value(value: Any) -> Any:
    """Safely dereference pdfminer indirect object references without deep loops."""
    hops = 0
    while hasattr(value, "resolve") and callable(value.resolve) and hops < 8:
        value = value.resolve()
        hops += 1
    return value


def _resolve_pdf_box(raw_box: Any) -> Tuple[float, float, float, float]:
    """Normalize an ISO PDF box array [x0, y0, x1, y1] into sorted floats."""
    resolved = _resolve_pdf_value(raw_box)
    if not isinstance(resolved, (list, tuple)) or len(resolved) != 4:
        raise ValueError("PDF page box must contain exactly 4 numeric coordinates.")
    coords = [float(_resolve_pdf_value(item)) for item in resolved]
    if not all(math.isfinite(val) for val in coords):
        raise ValueError("PDF page box contains non-finite coordinates.")
    x0, x1 = sorted((coords[0], coords[2]))
    y0, y1 = sorted((coords[1], coords[3]))
    return (x0, y0, x1, y1)


def _resolve_user_unit(page_obj: Any) -> float:
    """Read and validate ISO 32000-1 /UserUnit scaling factor (default 1.0)."""
    raw_uu = page_obj.attrs.get("UserUnit") if hasattr(page_obj, "attrs") else None
    if raw_uu is None:
        return 1.0
    resolved = _resolve_pdf_value(raw_uu)
    if isinstance(resolved, bool) or not isinstance(resolved, (int, float)):
        raise ValueError("PDF /UserUnit must be a positive finite number.")
    user_unit = float(resolved)
    if not math.isfinite(user_unit) or user_unit <= 0.0:
        raise ValueError("PDF /UserUnit must be a positive finite number.")
    return user_unit


def _cropbox_visual_geometry(
    raw_mediabox: Tuple[float, float, float, float],
    raw_cropbox: Tuple[float, float, float, float],
    rotation_deg: int,
) -> Tuple[Tuple[float, float], float, float]:
    """Return ((dx, dy), unscaled_visual_width, unscaled_visual_height) for effective CropBox."""
    mx0, my0, mx1, my1 = raw_mediabox
    cx0, cy0, cx1, cy1 = raw_cropbox

    # ISO 32000-1 §14.11.2.1: effective CropBox is clipped to MediaBox.
    eff_cx0 = max(mx0, min(cx0, mx1))
    eff_cy0 = max(my0, min(cy0, my1))
    eff_cx1 = max(eff_cx0, min(cx1, mx1))
    eff_cy1 = max(eff_cy0, min(cy1, my1))

    eff_cw = eff_cx1 - eff_cx0
    eff_ch = eff_cy1 - eff_cy0
    if eff_cw <= 0.0 or eff_ch <= 0.0:
        raise ValueError("Effective PDF CropBox has non-positive dimensions.")

    rot = rotation_deg % 360
    if rot == 0:
        return ((eff_cx0 - mx0, my1 - eff_cy1), eff_cw, eff_ch)
    if rot == 90:
        return ((eff_cy0 - my0, eff_cx0 - mx0), eff_ch, eff_cw)
    if rot == 180:
        return ((mx1 - eff_cx1, eff_cy0 - my0), eff_cw, eff_ch)
    if rot == 270:
        return ((my1 - eff_cy1, mx1 - eff_cx1), eff_ch, eff_cw)
    raise ValueError(f"Unsupported PDF page rotation: {rotation_deg}")


def _extract_page_coordinate_frame(page: Any) -> _PageCoordinateFrame:
    """Compute coordinate frame (including /UserUnit) for a pdfplumber Page."""
    page_obj = page.page_obj
    raw_mb_src = getattr(page_obj, "mediabox", None)
    if raw_mb_src is None and hasattr(page_obj, "attrs"):
        raw_mb_src = page_obj.attrs.get("MediaBox")
    raw_mediabox = _resolve_pdf_box(raw_mb_src)

    raw_cb_src = getattr(page_obj, "cropbox", None)
    if raw_cb_src is None and hasattr(page_obj, "attrs"):
        raw_cb_src = page_obj.attrs.get("CropBox")
    raw_cropbox = _resolve_pdf_box(raw_cb_src) if raw_cb_src is not None else raw_mediabox

    rotation_deg = int(getattr(page, "rotation", 0) or 0) % 360
    if rotation_deg not in (0, 90, 180, 270):
        raise ValueError(f"Unsupported PDF page rotation: {rotation_deg}")

    user_unit = _resolve_user_unit(page_obj)
    crop_offset, unscaled_vis_w, unscaled_vis_h = _cropbox_visual_geometry(
        raw_mediabox, raw_cropbox, rotation_deg
    )
    mb_x0 = float(page.mediabox[0])
    mb_top = float(page.mediabox[1])
    return _PageCoordinateFrame(
        mediabox_origin=(mb_x0, mb_top),
        cropbox_offset=crop_offset,
        user_unit=user_unit,
        visual_width=unscaled_vis_w * user_unit,
        visual_height=unscaled_vis_h * user_unit,
    )


def _char_to_visual_rect(
    char: Mapping[str, Any],
    *,
    frame: _PageCoordinateFrame,
) -> VisualRect:
    """Map a pdfplumber character bbox into scaled visual top-left CropBox coordinates."""
    mb_x0, mb_top = frame.mediabox_origin
    dx, dy = frame.cropbox_offset
    scale = frame.user_unit

    raw_x0 = (float(char["x0"]) - mb_x0 - dx) * scale
    raw_x1 = (float(char["x1"]) - mb_x0 - dx) * scale
    raw_y0 = (float(char["top"]) - mb_top - dy) * scale
    raw_y1 = (float(char["bottom"]) - mb_top - dy) * scale

    x0, x1 = (raw_x0, raw_x1) if raw_x0 <= raw_x1 else (raw_x1, raw_x0)
    y0, y1 = (raw_y0, raw_y1) if raw_y0 <= raw_y1 else (raw_y1, raw_y0)
    return VisualRect(x0=x0, y0=y0, x1=x1, y1=y1)


def _is_valid_target_for_page(
    rect: VisualRect,
    *,
    visual_width: float,
    visual_height: float,
) -> bool:
    """Validate target rect is finite, positive-area, intersects page, and lies within bounds."""
    coords = (rect.x0, rect.y0, rect.x1, rect.y1)
    if not all(math.isfinite(val) for val in coords):
        return False
    if rect.x1 <= rect.x0 or rect.y1 <= rect.y0:
        return False
    # Require strictly positive intersection with [0, visual_width] x [0, visual_height]
    # before allowing tiny floating-point bounds epsilon.
    if min(rect.x1, visual_width) <= max(rect.x0, 0.0):
        return False
    if min(rect.y1, visual_height) <= max(rect.y0, 0.0):
        return False
    if (
        rect.x0 < -_BOUNDS_EPSILON_PT
        or rect.y0 < -_BOUNDS_EPSILON_PT
        or rect.x1 > visual_width + _BOUNDS_EPSILON_PT
        or rect.y1 > visual_height + _BOUNDS_EPSILON_PT
    ):
        return False
    return True


def _rect_intersects_with_tolerance(
    char_rect: VisualRect,
    target_rect: VisualRect,
    tolerance_pt: float,
) -> bool:
    """Return True if char_rect overlaps target_rect expanded by tolerance_pt."""
    return not (
        char_rect.x1 <= (target_rect.x0 - tolerance_pt)
        or char_rect.x0 >= (target_rect.x1 + tolerance_pt)
        or char_rect.y1 <= (target_rect.y0 - tolerance_pt)
        or char_rect.y0 >= (target_rect.y1 + tolerance_pt)
    )


def verify_text_redaction(
    pdf_path: Union[str, Path],
    targets: Sequence[RedactionTarget],
    *,
    bbox_tolerance_pt: float = 0.5,
) -> CheckResult:
    """Verify via pdfplumber that zero non-whitespace text survives in redacted target rects.

    Coordinates in ``targets`` are visual (rotated) top-left CropBox points scaled by /UserUnit.
    Fails closed (returns INCONCLUSIVE) on any PDF open or parsing failure.
    Never retains or logs raw extracted text — only counts and SHA-256 digests.
    """
    if not math.isfinite(bbox_tolerance_pt) or bbox_tolerance_pt < 0.0:
        raise ValueError("bbox_tolerance_pt must be a finite non-negative float.")

    path = Path(pdf_path)
    if not path.is_file():
        return CheckResult(
            check_code=CHECK_CODE_VER01,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[
                VerificationFinding(
                    check_code=CHECK_CODE_VER01,
                    category="PDF_READ_ERROR",
                    object_path="Document",
                    detail="Target PDF file does not exist or is not a regular file.",
                )
            ],
            metadata={
                "error_type": "FileNotFoundError",
                "targets_checked": len(targets),
                "bbox_tolerance_pt": float(bbox_tolerance_pt),
            },
        )

    hard_findings: List[VerificationFinding] = []
    inconclusive_findings: List[VerificationFinding] = []
    total_pages = 0
    pages_checked = 0
    regions_checked = len({(t.page_number, t.region_id) for t in targets})
    total_leaked_chars = 0
    error_type: str | None = None

    try:
        with suppress_parser_logs():
            with pdfplumber.open(str(path)) as pdf:
                total_pages = len(pdf.pages)
                if total_pages == 0:
                    return CheckResult(
                        check_code=CHECK_CODE_VER01,
                        status="FAIL",
                        leak_count=1,
                        findings=[
                            VerificationFinding(
                                check_code=CHECK_CODE_VER01,
                                category="EMPTY_PDF",
                                object_path="Document",
                                detail="PDF contains zero pages.",
                            )
                        ],
                        metadata={
                            "pages_total": 0,
                            "pages_checked": 0,
                            "regions_checked": regions_checked,
                            "targets_checked": len(targets),
                            "total_leaked_chars": 0,
                            "bbox_tolerance_pt": float(bbox_tolerance_pt),
                        },
                    )

                targets_by_page: Dict[int, List[RedactionTarget]] = defaultdict(list)
                for target in targets:
                    targets_by_page[target.page_number].append(target)

                for page_number in sorted(targets_by_page):
                    page_targets = targets_by_page[page_number]
                    if page_number < 1 or page_number > total_pages:
                        for target in page_targets:
                            hard_findings.append(
                                VerificationFinding(
                                    check_code=CHECK_CODE_VER01,
                                    category="TARGET_PAGE_OUT_OF_RANGE",
                                    page_number=target.page_number,
                                    region_id=sanitize_region_id(target.region_id),
                                    object_path=f"Page[{target.page_number}]",
                                    char_count=0,
                                    detail=(
                                        f"Target page {target.page_number} is out of range "
                                        f"for {total_pages}-page PDF."
                                    ),
                                )
                            )
                        continue

                    try:
                        page = pdf.pages[page_number - 1]
                        frame = _extract_page_coordinate_frame(page)
                        page_chars = page.chars
                    except Exception as page_exc:
                        inconclusive_findings.append(
                            VerificationFinding(
                                check_code=CHECK_CODE_VER01,
                                category="PAGE_PARSE_ERROR",
                                page_number=page_number,
                                object_path=f"Page[{page_number}]",
                                char_count=0,
                                detail=(
                                    f"Failed to inspect page {page_number} with pdfplumber "
                                    f"({type(page_exc).__name__})."
                                ),
                            )
                        )
                        continue

                    pages_checked += 1

                    valid_targets: List[RedactionTarget] = []
                    for target in page_targets:
                        if not _is_valid_target_for_page(
                            target.rect,
                            visual_width=frame.visual_width,
                            visual_height=frame.visual_height,
                        ):
                            hard_findings.append(
                                VerificationFinding(
                                    check_code=CHECK_CODE_VER01,
                                    category="INVALID_TARGET_REGION",
                                    page_number=page_number,
                                    region_id=sanitize_region_id(target.region_id),
                                    object_path=f"Page[{page_number}]/Target",
                                    char_count=0,
                                    detail=(
                                        "Target redaction rectangle is zero-area, non-finite, "
                                        "or outside visual page bounds."
                                    ),
                                )
                            )
                        else:
                            valid_targets.append(target)

                    if not valid_targets:
                        continue

                    # Key leak accumulation by per-page target index so distinct targets
                    # never merge or collide even with adversarial hash-shaped region_ids.
                    leaks_by_target: Dict[int, Dict[int, str]] = defaultdict(dict)
                    for char_idx, char in enumerate(page_chars):
                        char_text = char.get("text", "")
                        if not isinstance(char_text, str) or not char_text or char_text.isspace():
                            continue
                        char_rect = _char_to_visual_rect(char, frame=frame)
                        for target_idx, target in enumerate(valid_targets):
                            if _rect_intersects_with_tolerance(
                                char_rect, target.rect, bbox_tolerance_pt
                            ):
                                leaks_by_target[target_idx][char_idx] = char_text

                    for target_idx in sorted(leaks_by_target):
                        target = valid_targets[target_idx]
                        char_map = leaks_by_target[target_idx]
                        leaked_text = "".join(char_map[idx] for idx in sorted(char_map))
                        char_count = len(leaked_text)
                        digest = sha256_text(leaked_text)
                        total_leaked_chars += char_count
                        hard_findings.append(
                            VerificationFinding(
                                check_code=CHECK_CODE_VER01,
                                category="TEXT_LEAK_IN_REDACTED_REGION",
                                page_number=page_number,
                                region_id=sanitize_region_id(target.region_id),
                                object_path=f"Page[{page_number}]/Chars",
                                char_count=char_count,
                                text_sha256=digest,
                                detail=(
                                    f"Detected {char_count} residual character(s) "
                                    "intersecting redacted region."
                                ),
                            )
                        )
    except Exception as exc:
        error_type = type(exc).__name__
        inconclusive_findings.append(
            VerificationFinding(
                check_code=CHECK_CODE_VER01,
                category="PDF_PARSE_ERROR",
                object_path="Document",
                detail=f"Failed to parse PDF with pdfplumber ({error_type}).",
            )
        )

    findings = hard_findings + inconclusive_findings
    if hard_findings:
        status = "FAIL"
        leak_count = len(hard_findings)
    elif inconclusive_findings:
        status = "INCONCLUSIVE"
        leak_count = 0
    else:
        status = "PASS"
        leak_count = 0

    metadata: Dict[str, Any] = {
        "pages_total": total_pages,
        "pages_checked": pages_checked,
        "regions_checked": regions_checked,
        "targets_checked": len(targets),
        "total_leaked_chars": total_leaked_chars,
        "bbox_tolerance_pt": float(bbox_tolerance_pt),
    }
    if error_type is not None:
        metadata["error_type"] = error_type

    return CheckResult(
        check_code=CHECK_CODE_VER01,
        status=status,
        leak_count=leak_count,
        findings=findings,
        metadata=metadata,
    )


__all__ = ["CHECK_CODE_VER01", "verify_text_redaction"]
