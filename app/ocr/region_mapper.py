"""Strict character-offset to visual CropBox region mapper (ML-08)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from app.contracts.document_ir import CanonicalEntity, RegionPayload, TokenIR
from app.contracts.geometry import VisualRect, clamp_and_pad_rect, merge_line_rects
from app.contracts.ml_service import DetectedSpanDTO


@dataclass
class RegionMappingResult:
    """Mapped visual redaction regions and unmapped-entity audit diagnostics."""

    regions: List[RegionPayload]
    unmapped_entity_ids: List[str]
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "regions": [region.to_dict() for region in self.regions],
            "unmapped_entity_ids": list(self.unmapped_entity_ids),
            "warnings": list(self.warnings),
        }


def _extract_entity_span(entity: Union[CanonicalEntity, DetectedSpanDTO]) -> Tuple[str, str, int, int]:
    if isinstance(entity, CanonicalEntity) or hasattr(entity, "char_start"):
        return (
            entity.entity_id,
            entity.canonical_group,
            int(entity.char_start),  # type: ignore[union-attr]
            int(entity.char_end),  # type: ignore[union-attr]
        )
    return (
        entity.entity_id,
        entity.canonical_group,
        int(entity.start),
        int(entity.end),
    )


def map_entities_to_regions(
    entities: Sequence[Union[CanonicalEntity, DetectedSpanDTO]],
    tokens: Sequence[TokenIR],
    page_number: int = 1,
    visual_width: Optional[float] = None,
    visual_height: Optional[float] = None,
    y_tolerance: float = 3.0,
    x_gap_tolerance: float = 12.0,
    padding: float = 0.0,
) -> RegionMappingResult:
    """Map PII entity character spans strictly onto overlapping visual TokenIR boxes.

    Never matches by raw text; repeated identical strings at distinct offsets resolve
    strictly to their respective token bounding boxes.
    """
    if visual_width is not None and visual_width <= 0.0:
        raise ValueError(f"visual_width must be positive when provided, got {visual_width}.")
    if visual_height is not None and visual_height <= 0.0:
        raise ValueError(f"visual_height must be positive when provided, got {visual_height}.")

    token_rects: List[Tuple[int, int, VisualRect]] = []
    for tok in tokens:
        if tok.char_end <= tok.char_start:
            continue
        if len(tok.visual_bbox) != 4:
            raise ValueError(f"Token {tok.token_id} has malformed visual_bbox: {tok.visual_bbox}")
        rect = VisualRect(
            x0=float(tok.visual_bbox[0]),
            y0=float(tok.visual_bbox[1]),
            x1=float(tok.visual_bbox[2]),
            y1=float(tok.visual_bbox[3]),
        )
        token_rects.append((int(tok.char_start), int(tok.char_end), rect))

    regions: List[RegionPayload] = []
    unmapped_entity_ids: List[str] = []
    warnings: List[str] = []
    has_bounds = visual_width is not None and visual_height is not None

    for idx, entity in enumerate(entities):
        entity_id, canonical_group, start, end = _extract_entity_span(entity)
        if start < 0 or end <= start:
            unmapped_entity_ids.append(entity_id)
            warnings.append(f"UNMAPPED_ENTITY_SPAN:{entity_id}")
            continue

        matched = [
            rect
            for tok_start, tok_end, rect in token_rects
            if tok_end > start and tok_start < end
        ]
        if not matched:
            unmapped_entity_ids.append(entity_id)
            warnings.append(f"UNMAPPED_ENTITY_SPAN:{entity_id}")
            continue

        merged = merge_line_rects(
            matched,
            y_tolerance=y_tolerance,
            x_gap_tolerance=x_gap_tolerance,
        )

        final_rects: List[VisualRect]
        if has_bounds:
            assert visual_width is not None and visual_height is not None
            final_rects = [
                clamp_and_pad_rect(r, visual_width, visual_height, padding=padding)
                for r in merged
            ]
        elif padding > 0.0:
            final_rects = [
                VisualRect(
                    x0=max(0.0, r.x0 - padding),
                    y0=max(0.0, r.y0 - padding),
                    x1=r.x1 + padding,
                    y1=r.y1 + padding,
                )
                for r in merged
            ]
        else:
            final_rects = merged

        regions.append(
            RegionPayload(
                region_id=f"reg-p{page_number}-{idx:04d}",
                entity_id=entity_id,
                canonical_group=canonical_group,
                visual_rects=[list(r.as_tuple()) for r in final_rects],
                status="PROPOSED",
                provenance="auto",
            )
        )

    return RegionMappingResult(
        regions=regions,
        unmapped_entity_ids=unmapped_entity_ids,
        warnings=warnings,
    )
