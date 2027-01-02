"""Strict character-offset to visual CropBox region mapper (ML-08)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from app.contracts.document_ir import CanonicalEntity, RegionPayload, TokenIR
from app.contracts.geometry import PageTransforms, VisualRect, clamp_and_pad_rect, merge_line_rects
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


def _native_line_orientation(tokens: Sequence[Tuple[int, int, TokenIR, VisualRect]]) -> Tuple[bool, bool]:
    """Return ``(has_vertical, has_horizontal)`` for multi-char native token boxes."""
    vert = 0
    horiz = 0
    for _, _, tok, rect in tokens:
        if tok.source != "native" or len(tok.text.strip()) < 2:
            continue
        if rect.height > 1.15 * rect.width:
            vert += 1
        elif rect.width > 1.15 * rect.height:
            horiz += 1
    return (vert > 0 and vert > horiz, horiz > 0 and horiz >= vert)


def map_entities_to_regions(
    entities: Sequence[Union[CanonicalEntity, DetectedSpanDTO]],
    tokens: Sequence[TokenIR],
    page_number: int = 1,
    visual_width: Optional[float] = None,
    visual_height: Optional[float] = None,
    y_tolerance: float = 3.0,
    x_gap_tolerance: float = 12.0,
    padding: float = 0.0,
    reading_rotation_deg: Optional[int] = None,
    vertical_lines: Optional[bool] = None,
    transforms: Optional[PageTransforms] = None,
) -> RegionMappingResult:
    """Map PII entity character spans strictly onto overlapping visual TokenIR boxes.

    Never matches by raw text; repeated identical strings at distinct offsets resolve
    strictly to their respective token bounding boxes.
    """
    if (visual_width is None) != (visual_height is None):
        raise ValueError("visual_width and visual_height must both be provided or both be None.")
    if visual_width is not None and (not math.isfinite(visual_width) or visual_width <= 0.0):
        raise ValueError(f"visual_width must be positive and finite when provided, got {visual_width}.")
    if visual_height is not None and (not math.isfinite(visual_height) or visual_height <= 0.0):
        raise ValueError(f"visual_height must be positive and finite when provided, got {visual_height}.")
    if not math.isfinite(padding) or padding < 0.0:
        raise ValueError(f"padding must be finite and non-negative, got {padding}.")

    rot_hint: Optional[int] = None
    if reading_rotation_deg is not None:
        rot_hint = int(reading_rotation_deg) % 360
        if rot_hint not in (0, 90, 180, 270):
            raise ValueError(f"Unsupported reading_rotation_deg: {reading_rotation_deg}")
    elif transforms is not None:
        rot_hint = int(transforms.rotation_deg) % 360
        if rot_hint not in (0, 90, 180, 270):
            raise ValueError(f"Unsupported transforms.rotation_deg: {transforms.rotation_deg}")

    token_rects: List[Tuple[int, int, TokenIR, VisualRect]] = []
    for tok in tokens:
        if tok.char_end <= tok.char_start:
            continue
        if len(tok.visual_bbox) != 4:
            raise ValueError(f"Token {tok.token_id} has malformed visual_bbox: {tok.visual_bbox}")
        coords = tuple(float(v) for v in tok.visual_bbox)
        if not all(math.isfinite(c) for c in coords):
            raise ValueError(f"Token {tok.token_id} has non-finite visual_bbox: {tok.visual_bbox}")
        rect = VisualRect(x0=coords[0], y0=coords[1], x1=coords[2], y1=coords[3])
        if rect.width <= 0.0 or rect.height <= 0.0:
            continue
        token_rects.append((int(tok.char_start), int(tok.char_end), tok, rect))

    inferred_vertical, horiz_native = _native_line_orientation(token_rects)
    explicit_vertical: Optional[bool] = vertical_lines
    if explicit_vertical is None and rot_hint is not None:
        # Counter-rotated Landscape PDFs (/Rotate 90/270 + horizontal native stream) remain horizontal.
        explicit_vertical = (rot_hint in (90, 270)) and not horiz_native
        if transforms is not None and reading_rotation_deg is None and rot_hint in (90, 270):
            explicit_vertical = inferred_vertical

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

        matched_pairs = [
            (tok, rect)
            for tok_start, tok_end, tok, rect in token_rects
            if tok_end > start and tok_start < end
        ]
        if not matched_pairs:
            unmapped_entity_ids.append(entity_id)
            warnings.append(f"UNMAPPED_ENTITY_SPAN:{entity_id}")
            continue

        has_native_match = any(tok.source == "native" for tok, _ in matched_pairs)
        use_vertical = (
            explicit_vertical
            if (explicit_vertical is not None and (has_native_match or vertical_lines is not None))
            else (inferred_vertical and has_native_match)
        )
        merged = merge_line_rects(
            [rect for _, rect in matched_pairs],
            y_tolerance=y_tolerance,
            x_gap_tolerance=x_gap_tolerance,
            vertical_lines=bool(use_vertical),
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

        final_rects = [r for r in final_rects if r.width > 0.0 and r.height > 0.0]
        if not final_rects:
            unmapped_entity_ids.append(entity_id)
            warnings.append(f"UNMAPPED_ENTITY_SPAN:{entity_id}")
            continue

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
