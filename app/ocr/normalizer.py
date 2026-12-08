"""Reading-order page text normalization and bbox projection helpers (OCR-05, OCR-07)."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import List, Sequence, Tuple
import unicodedata

from app.contracts.document_ir import TokenIR
from app.contracts.geometry import (
    PageTransforms,
    VisualRect,
    clamp_and_pad_rect,
    ocr_bbox_to_visual_rect,
)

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
    x0: float
    y0: float
    x1: float
    y1: float
    cy: float
    h: float
    orig_index: int


def _normalize_token_text(raw_text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", raw_text)
    return _WHITESPACE_RE.sub(" ", nfkc).strip()


def _prepare_token(tok: TokenIR, orig_index: int) -> _PreparedToken | None:
    norm_text = _normalize_token_text(tok.text)
    if not norm_text:
        return None
    if len(tok.visual_bbox) != 4:
        raise ValueError(f"Expected 4-element visual_bbox, got {tok.visual_bbox!r}")
    rx0, ry0, rx1, ry1 = (float(v) for v in tok.visual_bbox)
    x0, x1 = min(rx0, rx1), max(rx0, rx1)
    y0, y1 = min(ry0, ry1), max(ry0, ry1)
    return _PreparedToken(
        tok=tok,
        norm_text=norm_text,
        x0=x0,
        y0=y0,
        x1=x1,
        y1=y1,
        cy=0.5 * (y0 + y1),
        h=y1 - y0,
        orig_index=orig_index,
    )


def normalize_tokens_to_page_text(
    tokens: Sequence[TokenIR],
    line_y_tolerance: float = 3.0,
) -> NormalizedPageText:
    """Cluster tokens into visual lines, normalize text, and assign exact char offsets."""
    prepared: List[_PreparedToken] = []
    for idx, tok in enumerate(tokens):
        item = _prepare_token(tok, idx)
        if item is not None:
            prepared.append(item)

    if not prepared:
        return NormalizedPageText(text="", tokens=[], warnings=[])

    by_y = sorted(prepared, key=lambda p: (p.cy, p.x0, p.orig_index))
    line_clusters: List[List[_PreparedToken]] = []

    for item in by_y:
        placed = False
        for cluster in line_clusters:
            n = float(len(cluster))
            cluster_cy = sum(c.cy for c in cluster) / n
            cluster_y0 = sum(c.y0 for c in cluster) / n
            cluster_y1 = sum(c.y1 for c in cluster) / n
            cluster_h = max(0.0, cluster_y1 - cluster_y0)
            min_h = min(cluster_h, item.h)
            y_band = max(line_y_tolerance, 0.45 * min_h)
            overlap_y = min(cluster_y1, item.y1) - max(cluster_y0, item.y0)
            if abs(cluster_cy - item.cy) <= y_band or (min_h > 0.0 and overlap_y >= 0.35 * min_h):
                cluster.append(item)
                placed = True
                break
        if not placed:
            line_clusters.append([item])

    line_clusters.sort(
        key=lambda cluster: (
            sum(c.cy for c in cluster) / len(cluster),
            min(c.x0 for c in cluster),
        )
    )
    for cluster in line_clusters:
        cluster.sort(key=lambda c: (c.x0, c.x1, c.orig_index))

    parts: List[str] = []
    out_tokens: List[TokenIR] = []
    cursor = 0
    token_id = 0

    for line_idx, cluster in enumerate(line_clusters):
        if line_idx > 0:
            parts.append("\n")
            cursor += 1
        for col_idx, item in enumerate(cluster):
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
                    visual_bbox=[item.x0, item.y0, item.x1, item.y1],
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
