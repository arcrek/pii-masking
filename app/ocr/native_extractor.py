"""Native PDF text and bounding-box extraction (OCR-02)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple
import unicodedata

import pymupdf

from app.contracts.document_ir import PageQuality, TokenIR
from app.contracts.geometry import clamp_and_pad_rect, unrot_to_visual_rect

_BBox = Tuple[float, float, float, float]


@dataclass
class NativeExtractionResult:
    """Extraction output and page geometry/quality metadata for a native PDF page."""

    tokens: List[TokenIR]
    quality: PageQuality
    unrot_width: float
    unrot_height: float
    visual_width: float
    visual_height: float
    rotation_deg: int
    filtered_invisible_chars: int
    warnings: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class _InvisibleTraceData:
    glyph_bboxes: List[_BBox]
    span_bboxes: List[_BBox]
    origins: List[Tuple[float, float]]
    visible_origin_counts: Counter[Tuple[float, float, str]]

    @property
    def has_invisible(self) -> bool:
        return bool(self.glyph_bboxes or self.span_bboxes or self.origins)


def _norm_bbox(raw_bbox: Any) -> Optional[_BBox]:
    if not raw_bbox or len(raw_bbox) != 4:
        return None
    x0, y0, x1, y1 = (
        float(raw_bbox[0]),
        float(raw_bbox[1]),
        float(raw_bbox[2]),
        float(raw_bbox[3]),
    )
    if not (math.isfinite(x0) and math.isfinite(y0) and math.isfinite(x1) and math.isfinite(y1)):
        return None
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def _is_invisible_trace(trace: Dict[str, Any]) -> bool:
    raw_opacity = trace.get("opacity", 1.0)
    opacity = 1.0 if raw_opacity is None else float(raw_opacity)
    return trace.get("type") == 3 or opacity <= 0.0


def _collect_invisible_trace_data(page: pymupdf.Page) -> _InvisibleTraceData:
    glyph_bboxes: List[_BBox] = []
    span_bboxes: List[_BBox] = []
    origins: List[Tuple[float, float]] = []
    visible_origin_counts: Counter[Tuple[float, float, str]] = Counter()

    for trace in page.get_texttrace():
        chars = trace.get("chars") or ()
        if _is_invisible_trace(trace):
            added_glyph = False
            for ch in chars:
                if not ch or not isinstance(ch[0], int):
                    continue
                codepoint = ch[0]
                if not (0 <= codepoint <= 0x10FFFF):
                    continue
                ch_norm = unicodedata.normalize("NFKC", chr(codepoint))
                if not ch_norm or ch_norm.isspace():
                    continue
                if len(ch) >= 3 and ch[2] and len(ch[2]) == 2:
                    origins.append((float(ch[2][0]), float(ch[2][1])))
                if len(ch) >= 4:
                    cb = _norm_bbox(ch[3])
                    if cb is not None:
                        glyph_bboxes.append(cb)
                        added_glyph = True
            if not added_glyph:
                sb = _norm_bbox(trace.get("bbox"))
                if sb is not None:
                    span_bboxes.append(sb)
        else:
            for ch in chars:
                if not ch or not isinstance(ch[0], int):
                    continue
                codepoint = ch[0]
                if not (0 <= codepoint <= 0x10FFFF):
                    continue
                ch_norm = unicodedata.normalize("NFKC", chr(codepoint))
                if not ch_norm or ch_norm.isspace():
                    continue
                if len(ch) >= 3 and ch[2] and len(ch[2]) == 2:
                    key = (round(float(ch[2][0]), 1), round(float(ch[2][1]), 1), ch_norm)
                    visible_origin_counts[key] += 1

    return _InvisibleTraceData(
        glyph_bboxes=glyph_bboxes,
        span_bboxes=span_bboxes,
        origins=origins,
        visible_origin_counts=visible_origin_counts,
    )


def _char_overlaps_bbox(char_bbox: _BBox, target: _BBox, tol: float = 0.5) -> bool:
    cx0, cy0, cx1, cy1 = char_bbox
    tx0, ty0, tx1, ty1 = target
    mid_x = 0.5 * (cx0 + cx1)
    mid_y = 0.5 * (cy0 + cy1)
    if (tx0 - tol) <= mid_x <= (tx1 + tol) and (ty0 - tol) <= mid_y <= (ty1 + tol):
        return True

    ix0 = max(cx0, tx0)
    iy0 = max(cy0, ty0)
    ix1 = min(cx1, tx1)
    iy1 = min(cy1, ty1)
    if ix1 <= ix0 or iy1 <= iy0:
        return False
    inter_area = (ix1 - ix0) * (iy1 - iy0)
    char_area = max((cx1 - cx0) * (cy1 - cy0), 1e-9)
    return (inter_area / char_area) >= 0.35


def _is_invisible_raw_char(
    char_dict: Dict[str, Any],
    char_bbox: _BBox,
    norm_char: str,
    trace_data: _InvisibleTraceData,
) -> bool:
    char_flags = char_dict.get("char_flags")
    if char_flags is not None and (int(char_flags) & 24) == 0:
        return True

    if not trace_data.has_invisible:
        return False

    overlaps_invisible = any(_char_overlaps_bbox(char_bbox, gb) for gb in trace_data.glyph_bboxes)
    if not overlaps_invisible:
        overlaps_invisible = any(_char_overlaps_bbox(char_bbox, sb) for sb in trace_data.span_bboxes)

    raw_origin = char_dict.get("origin")
    ox: Optional[float] = None
    oy: Optional[float] = None
    if raw_origin and len(raw_origin) == 2:
        ox, oy = float(raw_origin[0]), float(raw_origin[1])
        if not overlaps_invisible:
            overlaps_invisible = any(
                abs(ox - tox) <= 0.5 and abs(oy - toy) <= 0.5
                for tox, toy in trace_data.origins
            )

    if not overlaps_invisible:
        return False

    # Preserve visible glyphs when an invisible OCR layer shares the exact same origin.
    if ox is not None and oy is not None:
        key = (round(ox, 1), round(oy, 1), norm_char)
        if trace_data.visible_origin_counts.get(key, 0) > 0:
            trace_data.visible_origin_counts[key] -= 1
            return False

    return True


def _proj_interval(bbox: _BBox, dx: float, dy: float) -> Tuple[float, float]:
    norm = math.hypot(dx, dy)
    if norm < 1e-9:
        return (bbox[0], bbox[2])
    ux, uy = dx / norm, dy / norm
    x0, y0, x1, y1 = bbox
    dots = (
        x0 * ux + y0 * uy,
        x1 * ux + y0 * uy,
        x1 * ux + y1 * uy,
        x0 * ux + y1 * uy,
    )
    return (min(dots), max(dots))


def _union_bbox(a: Optional[_BBox], b: _BBox) -> _BBox:
    if a is None:
        return b
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _flush_word(
    word_chars: List[str],
    word_bbox: Optional[_BBox],
    unrot_w: float,
    unrot_h: float,
    visual_w: float,
    visual_h: float,
    rotation_deg: int,
    line_tokens: List[Tuple[str, List[float]]],
) -> None:
    if not word_chars or word_bbox is None:
        word_chars.clear()
        return

    text = unicodedata.normalize("NFKC", "".join(word_chars)).strip()
    word_chars.clear()
    if not text:
        return

    ux0, uy0, ux1, uy1 = word_bbox
    if ux1 <= 0.0 or ux0 >= unrot_w or uy1 <= 0.0 or uy0 >= unrot_h:
        return

    vis_rect = unrot_to_visual_rect(word_bbox, unrot_w, unrot_h, rotation_deg)
    vis_rect = clamp_and_pad_rect(vis_rect, visual_w, visual_h, padding=0.0)
    if vis_rect.width <= 0.0 or vis_rect.height <= 0.0:
        return

    line_tokens.append((text, [vis_rect.x0, vis_rect.y0, vis_rect.x1, vis_rect.y1]))


def extract_native_page(page: pymupdf.Page) -> NativeExtractionResult:
    """Extract word-level TokenIR items from visible native PDF text on a single page."""
    unrot_w = 0.0
    unrot_h = 0.0
    visual_w = 0.0
    visual_h = 0.0
    rotation_deg = 0
    filtered_invisible_chars = 0

    try:
        crop = page.cropbox
        unrot_w = float(crop.width)
        unrot_h = float(crop.height)
        visual_w = float(page.rect.width)
        visual_h = float(page.rect.height)
        rotation_deg = int(page.rotation) % 360
        if rotation_deg not in (0, 90, 180, 270):
            rotation_deg = 0

        if unrot_w <= 0.0 or unrot_h <= 0.0 or visual_w <= 0.0 or visual_h <= 0.0:
            return NativeExtractionResult(
                tokens=[],
                quality=PageQuality.NEEDS_ATTENTION,
                unrot_width=unrot_w,
                unrot_height=unrot_h,
                visual_width=visual_w,
                visual_height=visual_h,
                rotation_deg=rotation_deg,
                filtered_invisible_chars=0,
                warnings=["EMPTY_NATIVE_TEXT"],
            )

        pymupdf.TOOLS.set_small_glyph_heights(True)
        flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
        raw_dict = page.get_text("rawdict", flags=flags)
        trace_data = _collect_invisible_trace_data(page)

        lines_tokens: List[List[Tuple[str, List[float]]]] = []

        for block in raw_dict.get("blocks", ()):
            if block.get("type", 0) != 0:
                continue
            for line in block.get("lines", ()):
                line_dir = line.get("dir", (1.0, 0.0))
                dx = float(line_dir[0]) if line_dir else 1.0
                dy = float(line_dir[1]) if line_dir else 0.0

                line_tokens: List[Tuple[str, List[float]]] = []
                word_chars: List[str] = []
                word_bbox: Optional[_BBox] = None
                prev_char_bbox: Optional[_BBox] = None
                prev_span_idx = -1
                prev_span_size = 0.0

                for span_idx, span in enumerate(line.get("spans", ())):
                    span_size = float(span.get("size", 12.0) or 12.0)
                    for ch_dict in span.get("chars", ()):
                        raw_c = str(ch_dict.get("c", ""))
                        norm_c = unicodedata.normalize("NFKC", raw_c)
                        if not norm_c or norm_c.isspace():
                            _flush_word(
                                word_chars,
                                word_bbox,
                                unrot_w,
                                unrot_h,
                                visual_w,
                                visual_h,
                                rotation_deg,
                                line_tokens,
                            )
                            word_bbox = None
                            prev_char_bbox = None
                            continue

                        cbbox = _norm_bbox(ch_dict.get("bbox"))
                        if cbbox is None:
                            continue

                        if _is_invisible_raw_char(ch_dict, cbbox, norm_c, trace_data):
                            filtered_invisible_chars += 1
                            _flush_word(
                                word_chars,
                                word_bbox,
                                unrot_w,
                                unrot_h,
                                visual_w,
                                visual_h,
                                rotation_deg,
                                line_tokens,
                            )
                            word_bbox = None
                            prev_char_bbox = None
                            continue

                        if word_chars and prev_char_bbox is not None:
                            _, prev_max = _proj_interval(prev_char_bbox, dx, dy)
                            curr_min, _ = _proj_interval(cbbox, dx, dy)
                            gap = curr_min - prev_max
                            gap_limit = (
                                0.5 * max(prev_span_size, span_size, 1.0)
                                if span_idx != prev_span_idx
                                else 1.5 * max(span_size, 1.0)
                            )
                            if gap > gap_limit:
                                _flush_word(
                                    word_chars,
                                    word_bbox,
                                    unrot_w,
                                    unrot_h,
                                    visual_w,
                                    visual_h,
                                    rotation_deg,
                                    line_tokens,
                                )
                                word_bbox = None

                        if any(part.isspace() for part in norm_c):
                            for sub_c in norm_c:
                                if sub_c.isspace():
                                    _flush_word(
                                        word_chars,
                                        word_bbox,
                                        unrot_w,
                                        unrot_h,
                                        visual_w,
                                        visual_h,
                                        rotation_deg,
                                        line_tokens,
                                    )
                                    word_bbox = None
                                    prev_char_bbox = None
                                else:
                                    word_chars.append(sub_c)
                                    word_bbox = _union_bbox(word_bbox, cbbox)
                                    prev_char_bbox = cbbox
                        else:
                            word_chars.append(norm_c)
                            word_bbox = _union_bbox(word_bbox, cbbox)
                            prev_char_bbox = cbbox

                        prev_span_idx = span_idx
                        prev_span_size = span_size

                _flush_word(
                    word_chars,
                    word_bbox,
                    unrot_w,
                    unrot_h,
                    visual_w,
                    visual_h,
                    rotation_deg,
                    line_tokens,
                )
                if line_tokens:
                    lines_tokens.append(line_tokens)

        tokens: List[TokenIR] = []
        cursor = 0
        token_id = 0
        for line_idx, line_tokens in enumerate(lines_tokens):
            if line_idx > 0:
                cursor += 1
            for tok_idx, (word_text, vis_bbox) in enumerate(line_tokens):
                if tok_idx > 0:
                    cursor += 1
                char_start = cursor
                char_end = char_start + len(word_text)
                tokens.append(
                    TokenIR(
                        token_id=token_id,
                        text=word_text,
                        char_start=char_start,
                        char_end=char_end,
                        visual_bbox=vis_bbox,
                        source="native",
                        ocr_confidence=None,
                    )
                )
                cursor = char_end
                token_id += 1

        if not tokens:
            return NativeExtractionResult(
                tokens=[],
                quality=PageQuality.NEEDS_ATTENTION,
                unrot_width=unrot_w,
                unrot_height=unrot_h,
                visual_width=visual_w,
                visual_height=visual_h,
                rotation_deg=rotation_deg,
                filtered_invisible_chars=filtered_invisible_chars,
                warnings=["EMPTY_NATIVE_TEXT"],
            )

        return NativeExtractionResult(
            tokens=tokens,
            quality=PageQuality.OK,
            unrot_width=unrot_w,
            unrot_height=unrot_h,
            visual_width=visual_w,
            visual_height=visual_h,
            rotation_deg=rotation_deg,
            filtered_invisible_chars=filtered_invisible_chars,
            warnings=[],
        )
    except Exception:
        return NativeExtractionResult(
            tokens=[],
            quality=PageQuality.FAILED,
            unrot_width=unrot_w,
            unrot_height=unrot_h,
            visual_width=visual_w,
            visual_height=visual_h,
            rotation_deg=rotation_deg,
            filtered_invisible_chars=filtered_invisible_chars,
            warnings=["NATIVE_EXTRACTION_FAILED"],
        )


def extract_native_tokens(page: pymupdf.Page) -> List[TokenIR]:
    """Return extracted visible native TokenIR items for a single page."""
    return extract_native_page(page).tokens
