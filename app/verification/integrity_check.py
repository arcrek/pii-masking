"""VER-04: Independent PDF page geometry and integrity verification using pikepdf only."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import pikepdf

from app.verification._logging import suppress_parser_logs
from app.verification.models import (
    CheckResult,
    ExpectedPageSpec,
    VerificationFinding,
    VerificationStatus,
)

CHECK_CODE_VER04 = "VER-04"
_DEFAULT_DIMENSION_TOLERANCE_PT = 1.5
_USER_UNIT_TOLERANCE = 1e-4
_MAX_INHERIT_HOPS = 32


def _resolve_inherited_page_attr(page_obj: Any, key: str) -> Any:
    """Resolve an ISO 32000-1 inheritable page attribute up the /Pages tree."""
    current = page_obj
    seen_ids: set[Tuple[int, int]] = set()
    for _ in range(_MAX_INHERIT_HOPS):
        if current is None or not isinstance(current, pikepdf.Dictionary):
            return None
        objgen = getattr(current, "objgen", (0, 0))
        if objgen != (0, 0):
            if objgen in seen_ids:
                return None
            seen_ids.add(objgen)
        if key in current:
            return current[key]
        current = current.get("/Parent")
    return None


def _normalize_pikepdf_box(raw_box: Any) -> Tuple[float, float, float, float]:
    """Normalize a pikepdf 4-element PDF rectangle into sorted finite floats."""
    if raw_box is None or len(raw_box) != 4:
        raise ValueError("PDF page box must contain exactly 4 numeric coordinates.")
    coords = [float(item) for item in raw_box]
    if not all(math.isfinite(val) for val in coords):
        raise ValueError("PDF page box contains non-finite coordinates.")
    x0, x1 = sorted((coords[0], coords[2]))
    y0, y1 = sorted((coords[1], coords[3]))
    if x1 <= x0 or y1 <= y0:
        raise ValueError("PDF page box must have strictly positive width and height.")
    return (x0, y0, x1, y1)


def _resolve_page_rotation(page_obj: Any) -> int:
    """Resolve and validate page /Rotate in degrees normalized to {0, 90, 180, 270}."""
    raw_rot = _resolve_inherited_page_attr(page_obj, "/Rotate")
    if raw_rot is None:
        return 0
    if isinstance(raw_rot, bool):
        raise ValueError("PDF /Rotate must be an integer multiple of 90.")
    rot_float = float(raw_rot)
    if not math.isfinite(rot_float) or not rot_float.is_integer():
        raise ValueError("PDF /Rotate must be an exact integer multiple of 90.")
    rot_int = int(rot_float)
    if rot_int % 90 != 0:
        raise ValueError(f"Unsupported PDF /Rotate value: {rot_int}")
    return rot_int % 360


def _resolve_page_user_unit(page_obj: Any) -> float:
    """Resolve and validate ISO 32000-1 /UserUnit scaling factor (default 1.0)."""
    raw_uu = page_obj.get("/UserUnit")
    if raw_uu is None:
        return 1.0
    if isinstance(raw_uu, bool):
        raise ValueError("PDF /UserUnit must be a positive finite number.")
    user_unit = float(raw_uu)
    if not math.isfinite(user_unit) or user_unit <= 0.0:
        raise ValueError("PDF /UserUnit must be a positive finite number.")
    return user_unit


def _extract_single_page_spec(page: pikepdf.Page, page_number: int) -> ExpectedPageSpec:
    """Extract normalized geometry contract for a single pikepdf page."""
    page_obj = page.obj
    raw_mediabox = _resolve_inherited_page_attr(page_obj, "/MediaBox")
    if raw_mediabox is None:
        raise ValueError("PDF page is missing required /MediaBox.")
    mediabox = _normalize_pikepdf_box(raw_mediabox)

    raw_cropbox = _resolve_inherited_page_attr(page_obj, "/CropBox")
    cropbox = _normalize_pikepdf_box(raw_cropbox) if raw_cropbox is not None else mediabox

    # ISO 32000-1 §14.11.2.1: effective CropBox is clipped to MediaBox.
    mx0, my0, mx1, my1 = mediabox
    cx0, cy0, cx1, cy1 = cropbox
    eff_cx0 = max(mx0, min(cx0, mx1))
    eff_cy0 = max(my0, min(cy0, my1))
    eff_cx1 = max(eff_cx0, min(cx1, mx1))
    eff_cy1 = max(eff_cy0, min(cy1, my1))
    eff_w = eff_cx1 - eff_cx0
    eff_h = eff_cy1 - eff_cy0
    if eff_w <= 0.0 or eff_h <= 0.0:
        raise ValueError("Effective PDF CropBox has non-positive dimensions.")

    rotation = _resolve_page_rotation(page_obj)
    user_unit = _resolve_page_user_unit(page_obj)
    vis_w = (eff_h if rotation in (90, 270) else eff_w) * user_unit
    vis_h = (eff_w if rotation in (90, 270) else eff_h) * user_unit

    return ExpectedPageSpec(
        page_number=page_number,
        visual_width=vis_w,
        visual_height=vis_h,
        rotation=rotation,
        user_unit=user_unit,
        cropbox=(eff_cx0, eff_cy0, eff_cx1, eff_cy1),
        mediabox=mediabox,
    )


def extract_expected_page_specs(pdf_path: Union[str, Path]) -> List[ExpectedPageSpec]:
    """Extract expected per-page geometry specs from a PDF using pikepdf only."""
    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF file does not exist: {path}")
    specs: List[ExpectedPageSpec] = []
    with suppress_parser_logs():
        with pikepdf.open(str(path)) as pdf:
            for idx, page in enumerate(pdf.pages, start=1):
                specs.append(_extract_single_page_spec(page, idx))
    return specs


def _box_exceeds_tolerance(
    actual: Tuple[float, float, float, float],
    expected: Tuple[float, float, float, float],
    tolerance_pt: float,
) -> float:
    """Return max coordinate delta between two 4-element boxes."""
    return max(abs(a - e) for a, e in zip(actual, expected))


def verify_page_integrity(
    pdf_path: Union[str, Path],
    expected_pages: Sequence[ExpectedPageSpec],
    *,
    dimension_tolerance_pt: float = _DEFAULT_DIMENSION_TOLERANCE_PT,
    check_content_streams: bool = True,
) -> CheckResult:
    """Verify PDF page count, geometry, /Rotate, /UserUnit, and stream integrity via pikepdf.

    Fails closed (INCONCLUSIVE) on missing files, empty expected specs, or PDF open failures.
    Never logs or emits raw page content.
    """
    if not math.isfinite(dimension_tolerance_pt) or dimension_tolerance_pt < 0.0:
        raise ValueError("dimension_tolerance_pt must be a finite non-negative float.")

    path = Path(pdf_path)
    if not path.is_file():
        return CheckResult(
            check_code=CHECK_CODE_VER04,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[
                VerificationFinding(
                    check_code=CHECK_CODE_VER04,
                    category="PDF_READ_ERROR",
                    object_path="Document",
                    detail="Target PDF file does not exist or is not a regular file.",
                )
            ],
            metadata={
                "error_type": "FileNotFoundError",
                "expected_page_count": len(expected_pages),
                "dimension_tolerance_pt": float(dimension_tolerance_pt),
            },
        )

    if not expected_pages:
        return CheckResult(
            check_code=CHECK_CODE_VER04,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[
                VerificationFinding(
                    check_code=CHECK_CODE_VER04,
                    category="MISSING_EXPECTED_PAGES",
                    object_path="Document",
                    detail="Expected page geometry specs are required for VER-04 integrity checks.",
                )
            ],
            metadata={
                "expected_page_count": 0,
                "dimension_tolerance_pt": float(dimension_tolerance_pt),
            },
        )

    expected_by_page: Dict[int, ExpectedPageSpec] = {}
    for spec in expected_pages:
        if spec.page_number in expected_by_page:
            return CheckResult(
                check_code=CHECK_CODE_VER04,
                status="INCONCLUSIVE",
                leak_count=0,
                findings=[
                    VerificationFinding(
                        check_code=CHECK_CODE_VER04,
                        category="INVALID_EXPECTED_PAGE_SPEC",
                        page_number=spec.page_number,
                        object_path=f"Page[{spec.page_number}]",
                        detail=f"Duplicate expected page specification for page {spec.page_number}.",
                    )
                ],
                metadata={
                    "expected_page_count": len(expected_pages),
                    "dimension_tolerance_pt": float(dimension_tolerance_pt),
                },
            )
        expected_by_page[spec.page_number] = spec

    hard_findings: List[VerificationFinding] = []
    inconclusive_findings: List[VerificationFinding] = []
    actual_page_count = 0
    pages_checked = 0
    error_type: Optional[str] = None

    try:
        with suppress_parser_logs():
            with pikepdf.open(str(path)) as pdf:
                actual_page_count = len(pdf.pages)
                if actual_page_count == 0:
                    hard_findings.append(
                        VerificationFinding(
                            check_code=CHECK_CODE_VER04,
                            category="EMPTY_PDF",
                            object_path="Document",
                            detail="Output PDF contains zero pages.",
                        )
                    )
                if actual_page_count != len(expected_pages):
                    hard_findings.append(
                        VerificationFinding(
                            check_code=CHECK_CODE_VER04,
                            category="PAGE_COUNT_MISMATCH",
                            object_path="Document",
                            detail=(
                                f"Output page count ({actual_page_count}) does not match "
                                f"expected page count ({len(expected_pages)})."
                            ),
                        )
                    )

                for page_number in sorted(expected_by_page):
                    expected = expected_by_page[page_number]
                    if page_number < 1 or page_number > actual_page_count:
                        hard_findings.append(
                            VerificationFinding(
                                check_code=CHECK_CODE_VER04,
                                category="MISSING_PAGE",
                                page_number=page_number,
                                object_path=f"Page[{page_number}]",
                                detail=(
                                    f"Expected page {page_number} is missing from "
                                    f"{actual_page_count}-page output PDF."
                                ),
                            )
                        )
                        continue

                    page = pdf.pages[page_number - 1]
                    pages_checked += 1

                    try:
                        actual = _extract_single_page_spec(page, page_number)
                    except Exception as exc:
                        hard_findings.append(
                            VerificationFinding(
                                check_code=CHECK_CODE_VER04,
                                category="INVALID_PAGE_GEOMETRY",
                                page_number=page_number,
                                object_path=f"Page[{page_number}]",
                                detail=(
                                    f"Failed to resolve valid geometry on page {page_number} "
                                    f"({type(exc).__name__})."
                                ),
                            )
                        )
                        continue

                    if actual.rotation != expected.rotation:
                        hard_findings.append(
                            VerificationFinding(
                                check_code=CHECK_CODE_VER04,
                                category="PAGE_ROTATION_MISMATCH",
                                page_number=page_number,
                                object_path=f"Page[{page_number}]/Rotate",
                                detail=(
                                    f"Page {page_number} /Rotate changed from {expected.rotation} "
                                    f"to {actual.rotation}."
                                ),
                            )
                        )

                    if abs(actual.user_unit - expected.user_unit) > _USER_UNIT_TOLERANCE:
                        hard_findings.append(
                            VerificationFinding(
                                check_code=CHECK_CODE_VER04,
                                category="PAGE_USER_UNIT_MISMATCH",
                                page_number=page_number,
                                object_path=f"Page[{page_number}]/UserUnit",
                                detail=(
                                    f"Page {page_number} /UserUnit changed from "
                                    f"{expected.user_unit:.4f} to {actual.user_unit:.4f}."
                                ),
                            )
                        )

                    dw = abs(actual.visual_width - expected.visual_width)
                    dh = abs(actual.visual_height - expected.visual_height)
                    if dw > dimension_tolerance_pt or dh > dimension_tolerance_pt:
                        hard_findings.append(
                            VerificationFinding(
                                check_code=CHECK_CODE_VER04,
                                category="PAGE_DIMENSIONS_MISMATCH",
                                page_number=page_number,
                                object_path=f"Page[{page_number}]/CropBox",
                                detail=(
                                    f"Page {page_number} visual dimensions ({actual.visual_width:.2f}x"
                                    f"{actual.visual_height:.2f} pt) differ from expected "
                                    f"({expected.visual_width:.2f}x{expected.visual_height:.2f} pt) "
                                    f"beyond {dimension_tolerance_pt:.2f} pt tolerance."
                                ),
                            )
                        )

                    if expected.cropbox is not None and actual.cropbox is not None:
                        cb_delta = (
                            _box_exceeds_tolerance(
                                actual.cropbox, expected.cropbox, dimension_tolerance_pt
                            )
                            * actual.user_unit
                        )
                        if cb_delta > dimension_tolerance_pt:
                            hard_findings.append(
                                VerificationFinding(
                                    check_code=CHECK_CODE_VER04,
                                    category="PAGE_CROPBOX_MISMATCH",
                                    page_number=page_number,
                                    object_path=f"Page[{page_number}]/CropBox",
                                    detail=(
                                        f"Page {page_number} CropBox coordinates shifted by "
                                        f"{cb_delta:.2f} pt (tolerance {dimension_tolerance_pt:.2f} pt)."
                                    ),
                                )
                            )

                    if expected.mediabox is not None and actual.mediabox is not None:
                        mb_delta = (
                            _box_exceeds_tolerance(
                                actual.mediabox, expected.mediabox, dimension_tolerance_pt
                            )
                            * actual.user_unit
                        )
                        if mb_delta > dimension_tolerance_pt:
                            hard_findings.append(
                                VerificationFinding(
                                    check_code=CHECK_CODE_VER04,
                                    category="PAGE_MEDIABOX_MISMATCH",
                                    page_number=page_number,
                                    object_path=f"Page[{page_number}]/MediaBox",
                                    detail=(
                                        f"Page {page_number} MediaBox coordinates shifted by "
                                        f"{mb_delta:.2f} pt (tolerance {dimension_tolerance_pt:.2f} pt)."
                                    ),
                                )
                            )

                    if check_content_streams:
                        try:
                            pikepdf.parse_content_stream(page)
                        except Exception as exc:
                            hard_findings.append(
                                VerificationFinding(
                                    check_code=CHECK_CODE_VER04,
                                    category="CORRUPT_PAGE_CONTENT_STREAM",
                                    page_number=page_number,
                                    object_path=f"Page[{page_number}]/Contents",
                                    detail=(
                                        f"Page {page_number} content stream failed to parse "
                                        f"({type(exc).__name__})."
                                    ),
                                )
                            )
    except Exception as exc:
        error_type = type(exc).__name__
        inconclusive_findings.append(
            VerificationFinding(
                check_code=CHECK_CODE_VER04,
                category="PDF_PARSE_ERROR",
                object_path="Document",
                detail=f"Failed to inspect PDF integrity with pikepdf ({error_type}).",
            )
        )

    findings = hard_findings + inconclusive_findings
    status: VerificationStatus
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
        "expected_page_count": len(expected_pages),
        "actual_page_count": actual_page_count,
        "pages_checked": pages_checked,
        "dimension_tolerance_pt": float(dimension_tolerance_pt),
    }
    if error_type is not None:
        metadata["error_type"] = error_type

    return CheckResult(
        check_code=CHECK_CODE_VER04,
        status=status,
        leak_count=leak_count,
        findings=findings,
        metadata=metadata,
    )


__all__ = [
    "CHECK_CODE_VER04",
    "extract_expected_page_specs",
    "verify_page_integrity",
]
