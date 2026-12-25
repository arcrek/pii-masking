"""Snapshot, bounds, and region validation + safe merge-before-pad (RED-01, RED-02)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.contracts.api import LockedRevisionDTO, ReviewPageDTO
from app.contracts.geometry import VisualRect, clamp_and_pad_rect

_ACTIVE_REDACT_STATUSES = frozenset({"ACCEPTED", "MANUAL"})
_IGNORED_REDACT_STATUSES = frozenset({"REJECTED"})
_ALL_KNOWN_REGION_STATUSES = frozenset({"PROPOSED", "ACCEPTED", "REJECTED", "MANUAL"})
_VALID_ROTATIONS = frozenset({0, 90, 180, 270})


class RedactionError(RuntimeError):
    """Structured exception raised by the destructive redaction pipeline."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        details: Optional[Dict[str, object]] = None,
    ) -> None:
        super().__init__(f"[{error_code}] {message}")
        self.error_code = error_code
        self.message = message
        self.details = dict(details or {})


class RedactionValidationError(RedactionError):
    """Raised when snapshot preconditions or redaction coordinates fail RED-01/02 checks."""


class UnsupportedPdfStructureError(RedactionError):
    """Raised fail-closed when unsupported PDF/OCG structures prevent safe redaction."""


class PageDimensionContract(BaseModel):
    """Expected visual CropBox dimensions and rotation for a 1-based page from DB metadata."""

    model_config = ConfigDict(extra="forbid")

    page_number: int = Field(..., ge=1)
    visual_width: float = Field(..., gt=0.0)
    visual_height: float = Field(..., gt=0.0)
    rotation_deg: Optional[int] = Field(default=None)

    @field_validator("rotation_deg")
    @classmethod
    def _validate_rotation(cls, value: Optional[int]) -> Optional[int]:
        if value is None:
            return None
        norm = int(value) % 360
        if norm not in _VALID_ROTATIONS:
            raise ValueError(f"Unsupported rotation_deg: {value!r}")
        return norm


class RedactionRegionInput(BaseModel):
    """Single reviewed region submitted to the redaction engine in visual CropBox space."""

    model_config = ConfigDict(extra="forbid")

    region_id: str = Field(..., min_length=1, max_length=128)
    page_number: int = Field(..., ge=1)
    visual_rects: List[List[float]] = Field(...)
    status: str = Field(...)
    provenance: str = Field(default="auto")
    canonical_group: str = Field(default="MANUAL")
    requires_touched_line_art: Optional[bool] = Field(default=None)

    @field_validator("status")
    @classmethod
    def _normalize_status(cls, value: str) -> str:
        upper = value.strip().upper()
        if upper not in _ALL_KNOWN_REGION_STATUSES:
            raise ValueError(f"Unsupported region status: {value!r}")
        return upper

    @field_validator("provenance")
    @classmethod
    def _normalize_provenance(cls, value: str) -> str:
        lower = value.strip().lower()
        if lower not in ("auto", "manual"):
            raise ValueError(f"Unsupported region provenance: {value!r}")
        return lower


class RedactionRequest(BaseModel):
    """Snapshot-bound redaction payload validated before mutating PDF bytes (RED-01)."""

    model_config = ConfigDict(extra="forbid")

    document_id: str = Field(..., min_length=1, max_length=64)
    revision_id: str = Field(..., min_length=1, max_length=64)
    revision_no: int = Field(..., ge=1)
    revision_status: str = Field(...)
    regions: List[RedactionRegionInput] = Field(...)
    page_contracts: Dict[int, PageDimensionContract] = Field(default_factory=dict)

    @field_validator("revision_status")
    @classmethod
    def _normalize_rev_status(cls, value: str) -> str:
        return value.strip().upper()


def from_locked_revision_dto(
    dto: LockedRevisionDTO,
    pages: Sequence[Union[ReviewPageDTO, PageDimensionContract]],
) -> RedactionRequest:
    """Adapt CORE-03 `LockedRevisionDTO` + page geometry metadata into `RedactionRequest`."""
    page_contracts: Dict[int, PageDimensionContract] = {}
    for page in pages:
        pno = int(page.page_number)
        if pno in page_contracts:
            raise RedactionValidationError(
                "DUPLICATE_PAGE_CONTRACT",
                f"Duplicate page geometry contract supplied for page {pno}.",
                details={"page_number": pno},
            )
        page_contracts[pno] = PageDimensionContract(
            page_number=pno,
            visual_width=float(page.visual_width),
            visual_height=float(page.visual_height),
            rotation_deg=page.rotation_deg,
        )

    regions = [
        RedactionRegionInput(
            region_id=reg.region_id,
            page_number=int(reg.page_number),
            visual_rects=[[float(c) for c in rect] for rect in reg.visual_rects],
            status=reg.status,
            provenance=reg.provenance,
            canonical_group=reg.canonical_group,
        )
        for reg in dto.regions
    ]

    return RedactionRequest(
        document_id=dto.document_id,
        revision_id=dto.revision_id,
        revision_no=int(dto.revision_no),
        revision_status=dto.status,
        regions=regions,
        page_contracts=page_contracts,
    )


@dataclass(frozen=True)
class RedactionSettings:
    """Configurable padding, merging, and security policy thresholds for RED-01..06."""

    pad_x_pt: float = 1.0
    pad_y_pt: float = 0.5
    same_line_vertical_overlap_ratio: float = 0.6
    same_line_horizontal_gap_pt: float = 2.0
    bounds_tolerance_pt: float = 0.5
    dimension_tolerance_pt: float = 1.5
    max_form_xobject_depth: int = 10
    max_cloned_xrefs: int = 2048
    max_pdf_object_depth: int = 64
    require_locked_revision: bool = True
    allow_zero_regions: bool = True
    fill_color: Tuple[float, float, float] = (0.0, 0.0, 0.0)


@dataclass(frozen=True)
class ValidatedRedactionBox:
    """Clamped, merged, and padded redaction box in visual top-left CropBox coords."""

    page_number: int
    visual_rect: VisualRect
    source_region_ids: Tuple[str, ...]
    provenance: str
    requires_touched_line_art: bool


@dataclass
class ValidatedRedactionPlan:
    """Validated per-page plan ready for unrotated projection & execution."""

    document_id: str
    revision_id: str
    revision_no: int
    boxes_by_page: Dict[int, List[ValidatedRedactionBox]] = field(default_factory=dict)
    raw_box_count: int = 0
    merged_box_count: int = 0
    rejected_region_count: int = 0


def _assert_finite_positive_rect(
    coords: Sequence[float],
    *,
    region_id: str,
    rect_idx: int,
    visual_width: float,
    visual_height: float,
    bounds_tolerance_pt: float,
) -> VisualRect:
    if len(coords) != 4:
        raise RedactionValidationError(
            "INVALID_RECT_SHAPE",
            f"Region {region_id} rect[{rect_idx}] must have 4 coordinates.",
            details={"region_id": region_id, "rect_index": rect_idx},
        )
    x0, y0, x1, y1 = (float(c) for c in coords)
    if not all(math.isfinite(c) for c in (x0, y0, x1, y1)):
        raise RedactionValidationError(
            "NON_FINITE_COORDINATES",
            f"Region {region_id} rect[{rect_idx}] contains non-finite coordinates.",
            details={"region_id": region_id, "rect_index": rect_idx},
        )
    if x1 <= x0 or y1 <= y0:
        raise RedactionValidationError(
            "DEGENERATE_RECT",
            f"Region {region_id} rect[{rect_idx}] must satisfy x1 > x0 and y1 > y0.",
            details={"region_id": region_id, "rect_index": rect_idx},
        )
    if (
        x0 < -bounds_tolerance_pt
        or y0 < -bounds_tolerance_pt
        or x1 > visual_width + bounds_tolerance_pt
        or y1 > visual_height + bounds_tolerance_pt
    ):
        raise RedactionValidationError(
            "REGION_OUT_OF_BOUNDS",
            f"Region {region_id} rect[{rect_idx}] exceeds page visual CropBox bounds "
            f"({visual_width}x{visual_height}).",
            details={
                "region_id": region_id,
                "rect_index": rect_idx,
                "visual_width": visual_width,
                "visual_height": visual_height,
            },
        )
    cx0 = max(0.0, min(x0, visual_width))
    cy0 = max(0.0, min(y0, visual_height))
    cx1 = max(cx0, min(x1, visual_width))
    cy1 = max(cy0, min(y1, visual_height))
    if cx1 <= cx0 or cy1 <= cy0:
        raise RedactionValidationError(
            "DEGENERATE_RECT",
            f"Region {region_id} rect[{rect_idx}] collapsed outside CropBox bounds.",
            details={"region_id": region_id, "rect_index": rect_idx},
        )
    return VisualRect(x0=cx0, y0=cy0, x1=cx1, y1=cy1)


def _pad_asym_and_clamp(
    rect: VisualRect,
    *,
    max_width: float,
    max_height: float,
    pad_x: float,
    pad_y: float,
) -> VisualRect:
    """Apply asymmetric X/Y safety padding while strictly clamping inside [0, W] x [0, H]."""
    if abs(pad_x - pad_y) <= 1e-9:
        return clamp_and_pad_rect(rect, max_width=max_width, max_height=max_height, padding=pad_x)
    x0 = max(0.0, min(rect.x0 - max(0.0, pad_x), max_width))
    y0 = max(0.0, min(rect.y0 - max(0.0, pad_y), max_height))
    x1 = max(x0, min(rect.x1 + max(0.0, pad_x), max_width))
    y1 = max(y0, min(rect.y1 + max(0.0, pad_y), max_height))
    return VisualRect(x0=x0, y0=y0, x1=x1, y1=y1)


def _should_merge_unpadded_boxes(
    a: VisualRect,
    b: VisualRect,
    *,
    vertical_overlap_ratio: float,
    horizontal_gap_pt: float,
) -> bool:
    """Merge only unpadded boxes that lie on the same visual line (never across lines)."""
    y_overlap = min(a.y1, b.y1) - max(a.y0, b.y0)
    min_h = min(a.height, b.height)
    if min_h <= 0.0 or y_overlap <= 0.0:
        return False
    if (y_overlap / min_h) < vertical_overlap_ratio:
        return False

    x_gap = max(a.x0, b.x0) - min(a.x1, b.x1)
    return x_gap <= horizontal_gap_pt


def merge_and_pad_page_boxes(
    boxes: Iterable[ValidatedRedactionBox],
    *,
    visual_width: float,
    visual_height: float,
    settings: RedactionSettings,
) -> List[ValidatedRedactionBox]:
    """Merge same-line unpadded boxes first, then apply clamped safety padding (RED-02)."""
    unpadded = sorted(
        (
            b
            for b in boxes
            if b.visual_rect.width > 0.0 and b.visual_rect.height > 0.0
        ),
        key=lambda b: (
            round(b.visual_rect.y0, 4),
            round(b.visual_rect.x0, 4),
            round(b.visual_rect.y1, 4),
            round(b.visual_rect.x1, 4),
        ),
    )

    merged_unpadded: List[ValidatedRedactionBox] = []
    used = [False] * len(unpadded)
    for idx, seed in enumerate(unpadded):
        if used[idx]:
            continue
        used[idx] = True
        cur_rect = seed.visual_rect
        region_ids = list(seed.source_region_ids)
        provenance_set = {seed.provenance}
        touched = seed.requires_touched_line_art

        changed = True
        while changed:
            changed = False
            for jdx in range(len(unpadded)):
                if used[jdx]:
                    continue
                cand = unpadded[jdx]
                if _should_merge_unpadded_boxes(
                    cur_rect,
                    cand.visual_rect,
                    vertical_overlap_ratio=settings.same_line_vertical_overlap_ratio,
                    horizontal_gap_pt=settings.same_line_horizontal_gap_pt,
                ):
                    used[jdx] = True
                    cur_rect = VisualRect(
                        x0=min(cur_rect.x0, cand.visual_rect.x0),
                        y0=min(cur_rect.y0, cand.visual_rect.y0),
                        x1=max(cur_rect.x1, cand.visual_rect.x1),
                        y1=max(cur_rect.y1, cand.visual_rect.y1),
                    )
                    for rid in cand.source_region_ids:
                        if rid not in region_ids:
                            region_ids.append(rid)
                    provenance_set.add(cand.provenance)
                    touched = touched or cand.requires_touched_line_art
                    changed = True

        padded_rect = _pad_asym_and_clamp(
            cur_rect,
            max_width=visual_width,
            max_height=visual_height,
            pad_x=settings.pad_x_pt,
            pad_y=settings.pad_y_pt,
        )
        if padded_rect.width <= 0.0 or padded_rect.height <= 0.0:
            continue
        merged_prov = "manual" if "manual" in provenance_set else "auto"
        merged_unpadded.append(
            ValidatedRedactionBox(
                page_number=seed.page_number,
                visual_rect=padded_rect,
                source_region_ids=tuple(region_ids),
                provenance=merged_prov,
                requires_touched_line_art=touched,
            )
        )

    return merged_unpadded


def validate_redaction_paths(
    input_pdf: Path,
    output_pdf: Path,
    *,
    report_path: Optional[Path] = None,
) -> None:
    """Validate input PDF readability and guarantee immutable source/report separation (RED-01)."""
    in_resolved = input_pdf.resolve()
    out_resolved = output_pdf.resolve()
    if in_resolved == out_resolved:
        raise RedactionValidationError(
            "IMMUTABLE_SOURCE_VIOLATION",
            "Output PDF path must not point to the immutable input PDF.",
        )
    if report_path is not None:
        rep_resolved = report_path.resolve()
        if rep_resolved == in_resolved:
            raise RedactionValidationError(
                "IMMUTABLE_SOURCE_VIOLATION",
                "Report path must not overwrite the immutable input PDF.",
            )
        if rep_resolved == out_resolved:
            raise RedactionValidationError(
                "REPORT_OUTPUT_CONFLICT",
                "Report path must not overwrite the redacted output PDF.",
            )
    if not in_resolved.is_file():
        raise RedactionValidationError(
            "INPUT_PDF_MISSING",
            f"Input PDF not found: {input_pdf.name}",
        )
    with in_resolved.open("rb") as fh:
        header = fh.read(5)
    if header != b"%PDF-":
        raise RedactionValidationError(
            "INVALID_PDF_HEADER",
            "Input file does not start with %PDF- signature.",
        )


def validate_redaction_plan(
    request: RedactionRequest,
    *,
    page_visual_dimensions: Dict[int, Tuple[float, float]],
    page_rotations: Optional[Dict[int, int]] = None,
    expected_document_id: Optional[str] = None,
    settings: Optional[RedactionSettings] = None,
) -> ValidatedRedactionPlan:
    """Validate snapshot lock, page geometry/rotation contracts, and build plan (RED-01, RED-02)."""
    cfg = settings or RedactionSettings()

    if expected_document_id is not None and request.document_id != expected_document_id:
        raise RedactionValidationError(
            "DOCUMENT_ID_MISMATCH",
            "Redaction request document_id does not match target document.",
            details={
                "expected_document_id": expected_document_id,
                "request_document_id": request.document_id,
            },
        )

    if cfg.require_locked_revision and request.revision_status != "LOCKED":
        raise RedactionValidationError(
            "REVISION_NOT_LOCKED",
            f"Redaction requires a LOCKED revision (got {request.revision_status!r}).",
            details={"revision_status": request.revision_status},
        )

    total_pages = len(page_visual_dimensions)
    if total_pages <= 0:
        raise RedactionValidationError(
            "EMPTY_PDF_DOCUMENT",
            "PDF contains zero pages.",
        )

    for page_no, contract in request.page_contracts.items():
        if contract.page_number != page_no:
            raise RedactionValidationError(
                "PAGE_CONTRACT_MISMATCH",
                f"Page contract key {page_no} does not match contract.page_number {contract.page_number}.",
                details={"key": page_no, "contract_page_number": contract.page_number},
            )
        if page_no not in page_visual_dimensions:
            raise RedactionValidationError(
                "PAGE_OUT_OF_RANGE",
                f"Page contract references non-existent page {page_no}.",
            )
        actual_w, actual_h = page_visual_dimensions[page_no]
        if (
            abs(actual_w - contract.visual_width) > cfg.dimension_tolerance_pt
            or abs(actual_h - contract.visual_height) > cfg.dimension_tolerance_pt
        ):
            raise RedactionValidationError(
                "PAGE_DIMENSION_MISMATCH",
                f"Page {page_no} dimensions ({actual_w}x{actual_h}) mismatch snapshot "
                f"({contract.visual_width}x{contract.visual_height}).",
            )
        if (
            contract.rotation_deg is not None
            and page_rotations is not None
            and page_no in page_rotations
        ):
            actual_rot = int(page_rotations[page_no]) % 360
            expected_rot = int(contract.rotation_deg) % 360
            if actual_rot != expected_rot:
                raise RedactionValidationError(
                    "PAGE_ROTATION_MISMATCH",
                    f"Page {page_no} rotation ({actual_rot} deg) mismatches snapshot ({expected_rot} deg).",
                    details={"page_number": page_no, "actual_rotation": actual_rot, "expected_rotation": expected_rot},
                )

    raw_by_page: Dict[int, List[ValidatedRedactionBox]] = {}
    raw_box_count = 0
    rejected_count = 0

    for region in request.regions:
        if region.status == "PROPOSED":
            raise RedactionValidationError(
                "UNRESOLVED_PROPOSED_REGIONS",
                f"Region {region.region_id} still has PROPOSED status.",
                details={"region_id": region.region_id},
            )
        if region.status in _IGNORED_REDACT_STATUSES:
            rejected_count += 1
            continue
        if region.status not in _ACTIVE_REDACT_STATUSES:
            raise RedactionValidationError(
                "UNSUPPORTED_REGION_STATUS",
                f"Unsupported region status {region.status!r} for {region.region_id}.",
            )
        if not region.visual_rects:
            raise RedactionValidationError(
                "INVALID_RECT_SHAPE",
                f"Active region {region.region_id} must specify at least one visual rect.",
                details={"region_id": region.region_id},
            )

        if region.page_number not in page_visual_dimensions:
            raise RedactionValidationError(
                "PAGE_OUT_OF_RANGE",
                f"Region {region.region_id} targets invalid page {region.page_number} "
                f"(document has {total_pages} pages).",
                details={"region_id": region.region_id, "page_number": region.page_number},
            )

        vis_w, vis_h = page_visual_dimensions[region.page_number]
        is_touched = (
            region.requires_touched_line_art
            if region.requires_touched_line_art is not None
            else (region.provenance == "manual" or region.status == "MANUAL")
        )

        for idx, coords in enumerate(region.visual_rects):
            rect = _assert_finite_positive_rect(
                coords,
                region_id=region.region_id,
                rect_idx=idx,
                visual_width=vis_w,
                visual_height=vis_h,
                bounds_tolerance_pt=cfg.bounds_tolerance_pt,
            )
            raw_by_page.setdefault(region.page_number, []).append(
                ValidatedRedactionBox(
                    page_number=region.page_number,
                    visual_rect=rect,
                    source_region_ids=(region.region_id,),
                    provenance=region.provenance,
                    requires_touched_line_art=is_touched,
                )
            )
            raw_box_count += 1

    if raw_box_count == 0 and not cfg.allow_zero_regions:
        raise RedactionValidationError(
            "NO_ACTIVE_REDACTION_REGIONS",
            "Redaction requires at least one ACCEPTED or MANUAL region.",
        )

    merged_by_page: Dict[int, List[ValidatedRedactionBox]] = {}
    merged_box_count = 0
    for page_no, page_boxes in sorted(raw_by_page.items()):
        vis_w, vis_h = page_visual_dimensions[page_no]
        merged = merge_and_pad_page_boxes(
            page_boxes,
            visual_width=vis_w,
            visual_height=vis_h,
            settings=cfg,
        )
        merged_by_page[page_no] = merged
        merged_box_count += len(merged)

    return ValidatedRedactionPlan(
        document_id=request.document_id,
        revision_id=request.revision_id,
        revision_no=request.revision_no,
        boxes_by_page=merged_by_page,
        raw_box_count=raw_box_count,
        merged_box_count=merged_box_count,
        rejected_region_count=rejected_count,
    )


__all__ = [
    "PageDimensionContract",
    "RedactionError",
    "RedactionRegionInput",
    "RedactionRequest",
    "RedactionSettings",
    "RedactionValidationError",
    "UnsupportedPdfStructureError",
    "ValidatedRedactionBox",
    "ValidatedRedactionPlan",
    "from_locked_revision_dto",
    "merge_and_pad_page_boxes",
    "validate_redaction_paths",
    "validate_redaction_plan",
]
