"""Reading-order page text normalization and bbox projection helpers (OCR-05, OCR-06, OCR-07)."""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from app.contracts.document_ir import TokenIR
from app.contracts.geometry import (
    PageTransforms,
    VisualRect,
    axis_unrotate_bounds,
    clamp_and_pad_rect,
    cluster_rects_by_line,
    ocr_bbox_to_visual_rect,
)
from app.ocr.layout_order import order_rects_by_layout

_WHITESPACE_RE = re.compile(r"\s+")


@dataclass
class NormalizedPageText:
    """Normalized page text and token offset map preserving exact char spans."""

    text: str
    tokens: List[TokenIR]
    warnings: List[str] = field(default_factory=list)

    def tokens_for_span(self, char_start: int, char_end: int) -> List[TokenIR]:
        """Return tokens whose char span overlaps [char_start, char_end)."""
        if char_end <= char_start:
            return []
        return [
            tok
            for tok in self.tokens
            if tok.char_end > char_start and tok.char_start < char_end
        ]


@dataclass(frozen=True)
class _PreparedToken:
    tok: TokenIR
    norm_text: str
    visual_rect: VisualRect
    orig_index: int


def _normalize_token_text(raw_text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", raw_text).replace("\u00ad", "-")
    return _WHITESPACE_RE.sub(" ", nfkc).strip()


def _prepare_token(tok: TokenIR, orig_index: int) -> _PreparedToken | None:
    norm_text = _normalize_token_text(tok.text)
    if not norm_text:
        return None
    if len(tok.visual_bbox) != 4:
        raise ValueError(f"Expected 4-element visual_bbox, got {tok.visual_bbox!r}")
    rx0, ry0, rx1, ry1 = (float(v) for v in tok.visual_bbox)
    if not (math.isfinite(rx0) and math.isfinite(ry0) and math.isfinite(rx1) and math.isfinite(ry1)):
        raise ValueError(f"Non-finite visual_bbox values: {tok.visual_bbox!r}")
    rect = VisualRect(min(rx0, rx1), min(ry0, ry1), max(rx0, rx1), max(ry0, ry1))
    return _PreparedToken(
        tok=tok,
        norm_text=norm_text,
        visual_rect=rect,
        orig_index=orig_index,
    )


def _has_horizontal_native_lines(prepared: Sequence[_PreparedToken]) -> bool:
    """Return True when multi-char native visual tokens are predominantly horizontal."""
    vert = 0
    horiz = 0
    for item in prepared:
        if item.tok.source != "native" or len(item.norm_text) < 2:
            continue
        w = item.visual_rect.width
        h = item.visual_rect.height
        if h > 1.15 * w:
            vert += 1
        elif w > 1.15 * h:
            horiz += 1
    return horiz > 0 and horiz >= vert


def _infer_vertical_native_rotation(prepared: Sequence[_PreparedToken]) -> int:
    """Detect whether native tokens sit on vertically rotated lines (90 vs 270 deg)."""
    native_items = [item for item in prepared if item.tok.source == "native"]
    if not native_items:
        return 0
    vert = 0
    horiz = 0
    for item in native_items:
        if len(item.norm_text) < 2:
            continue
        w = item.visual_rect.width
        h = item.visual_rect.height
        if h > 1.15 * w:
            vert += 1
        elif w > 1.15 * h:
            horiz += 1
    if vert == 0 or vert <= horiz:
        return 0

    vote_90 = 0
    vote_270 = 0
    for prev_item, curr_item in zip(native_items, native_items[1:]):
        pr, cr = prev_item.visual_rect, curr_item.visual_rect
        min_w = min(pr.width, cr.width)
        overlap_x = min(pr.x1, cr.x1) - max(pr.x0, cr.x0)
        if overlap_x >= 0.35 * max(min_w, 1e-6):
            dy = 0.5 * (cr.y0 + cr.y1) - 0.5 * (pr.y0 + pr.y1)
            if dy > 0.5:
                vote_90 += 1
            elif dy < -0.5:
                vote_270 += 1
    return 270 if vote_270 > vote_90 else 90


def _reading_rect_for_token(
    item: _PreparedToken,
    explicit_rot: Optional[int],
    inferred_rot: int,
    transforms: Optional[PageTransforms],
    horiz_native: bool,
) -> VisualRect:
    # Scanned OCR tokens are rendered visually upright even when /Rotate != 0.
    if item.tok.source == "ocr":
        return item.visual_rect
    if transforms is not None and item.tok.source == "native":
        t_rot = int(transforms.rotation_deg) % 360
        # Gate visual_to_unrot on counter-rotated Landscape PDFs (/Rotate 90/270 + horizontal native stream).
        if explicit_rot == 0 or (t_rot in (90, 270) and (inferred_rot == 0 or horiz_native)):
            return item.visual_rect
        if explicit_rot is None or explicit_rot == t_rot:
            coords = transforms.visual_to_unrot.apply_rect(item.visual_rect.as_tuple())
            return VisualRect(
                min(coords[0], coords[2]),
                min(coords[1], coords[3]),
                max(coords[0], coords[2]),
                max(coords[1], coords[3]),
            )
    rot = explicit_rot if explicit_rot is not None else inferred_rot
    if rot == 0 or (rot in (90, 270) and horiz_native):
        return item.visual_rect
    coords = axis_unrotate_bounds(item.visual_rect.as_tuple(), rot)
    return VisualRect(coords[0], coords[1], coords[2], coords[3])


def normalize_tokens_to_page_text(
    tokens: Sequence[TokenIR],
    line_y_tolerance: float = 3.0,
    reading_rotation_deg: Optional[int] = None,
    transforms: Optional[PageTransforms] = None,
    *,
    preserve_layout: bool = True,
) -> NormalizedPageText:
    """Order tokens by layout/lines, normalize text, and assign exact char offsets."""
    explicit_rot: Optional[int] = None
    if reading_rotation_deg is not None:
        explicit_rot = int(reading_rotation_deg) % 360
        if explicit_rot not in (0, 90, 180, 270):
            raise ValueError(f"Unsupported reading_rotation_deg: {reading_rotation_deg}")
    if transforms is not None and (int(transforms.rotation_deg) % 360) not in (0, 90, 180, 270):
        raise ValueError(f"Unsupported transforms.rotation_deg: {transforms.rotation_deg}")

    prepared: List[_PreparedToken] = []
    for idx, tok in enumerate(tokens):
        item = _prepare_token(tok, idx)
        if item is not None:
            prepared.append(item)

    if not prepared:
        return NormalizedPageText(text="", tokens=[], warnings=[])

    inferred_rot = _infer_vertical_native_rotation(prepared)
    horiz_native = _has_horizontal_native_lines(prepared)
    reading_rects = [
        _reading_rect_for_token(item, explicit_rot, inferred_rot, transforms, horiz_native)
        for item in prepared
    ]
    clusters = (
        order_rects_by_layout(reading_rects, y_tolerance=line_y_tolerance)
        if preserve_layout
        else cluster_rects_by_line(reading_rects, y_tolerance=line_y_tolerance)
    )

    parts: List[str] = []
    out_tokens: List[TokenIR] = []
    cursor = 0
    token_id = 0

    for line_idx, cluster_indices in enumerate(clusters):
        if line_idx > 0:
            parts.append("\n")
            cursor += 1
        for col_idx, item_idx in enumerate(cluster_indices):
            item = prepared[item_idx]
            if col_idx > 0:
                parts.append(" ")
                cursor += 1
            char_start = cursor
            char_end = char_start + len(item.norm_text)
            parts.append(item.norm_text)
            cursor = char_end

            out_tokens.append(
                TokenIR(
                    token_id=token_id,
                    text=item.norm_text,
                    char_start=char_start,
                    char_end=char_end,
                    visual_bbox=list(item.visual_rect.as_tuple()),
                    source=item.tok.source,
                    ocr_confidence=item.tok.ocr_confidence,
                )
            )
            token_id += 1

    return NormalizedPageText(text="".join(parts), tokens=out_tokens, warnings=[])


def normalize_bbox_to_visual(
    bbox: Tuple[float, float, float, float],
    transforms: PageTransforms,
    source_space: str = "unrotated",
    clamp: bool = True,
) -> VisualRect:
    """Project a bounding box from unrotated, visual, or pixel space to VisualRect."""
    if len(bbox) != 4:
        raise ValueError(f"Expected 4-element bbox, got {bbox!r}")
    coords = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    if not all(math.isfinite(c) for c in coords):
        raise ValueError(f"Non-finite bbox bounds: {coords}")
    if coords[0] > coords[2] or coords[1] > coords[3]:
        raise ValueError(f"Invalid bbox bounds: {coords}")

    space = source_space.strip().lower()
    if space == "unrotated":
        vx0, vy0, vx1, vy1 = transforms.unrot_to_visual.apply_rect(coords)
        rect = VisualRect(vx0, vy0, vx1, vy1)
    elif space == "visual":
        rect = VisualRect(coords[0], coords[1], coords[2], coords[3])
    elif space == "pixel":
        return ocr_bbox_to_visual_rect(coords, transforms, clamp=clamp)
    else:
        raise ValueError(
            f"Unsupported source_space {source_space!r}; expected 'unrotated', 'visual', or 'pixel'."
        )

    if clamp:
        return clamp_and_pad_rect(
            rect,
            transforms.visual_width,
            transforms.visual_height,
            padding=0.0,
        )
    return rect
