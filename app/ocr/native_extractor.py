"""Native PDF text and bounding-box extraction (OCR-02)."""

from __future__ import annotations

import logging
import math
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, DefaultDict, Dict, List, Optional, Tuple

import pymupdf

from app.contracts.document_ir import PageQuality, TokenIR
from app.contracts.geometry import clamp_and_pad_rect, unrot_to_visual_rect

_BBox = Tuple[float, float, float, float]
_LOGGER = logging.getLogger(__name__)
_GRID_CELL_PT = 16.0


def _norm_native_text(raw: str) -> str:
    return unicodedata.normalize("NFKC", raw).replace("\u00ad", "-")


@dataclass(frozen=True)
class _TraceGlyph:
    bbox: _BBox
    origin: Optional[Tuple[float, float]]
    norm_char: str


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


class _SpatialTraceIndex:
    """O(1)-amortized spatial hash grid over trace glyph and span bounding boxes."""

    def __init__(self, cell_size: float = _GRID_CELL_PT) -> None:
        self.cell_size = cell_size
        self.inv_glyph_cells: DefaultDict[Tuple[int, int], List[_TraceGlyph]] = defaultdict(list)
        self.inv_span_cells: DefaultDict[Tuple[int, int], List[_BBox]] = defaultdict(list)
        self.inv_origin_cells: DefaultDict[Tuple[int, int], List[Tuple[float, float]]] = defaultdict(list)
        self.vis_glyph_cells: DefaultDict[Tuple[int, int], List[_TraceGlyph]] = defaultdict(list)
        self.tied_visible_counts: Counter[Tuple[float, float, float, float, float, float, str]] = Counter()
        self.span_vis_entries: DefaultDict[Tuple[str, float, float], List[Tuple[float, float]]] = defaultdict(list)
        self.span_inv_entries: DefaultDict[Tuple[str, float, float], List[Tuple[float, float]]] = defaultdict(list)
        self.has_invisible = False

    def _cells_for_bbox(self, bbox: _BBox, pad: float = 1.0) -> List[Tuple[int, int]]:
        cs = self.cell_size
        gx0 = int(math.floor((bbox[0] - pad) / cs))
        gy0 = int(math.floor((bbox[1] - pad) / cs))
        gx1 = int(math.floor((bbox[2] + pad) / cs))
        gy1 = int(math.floor((bbox[3] + pad) / cs))
        return [(gx, gy) for gx in range(gx0, gx1 + 1) for gy in range(gy0, gy1 + 1)]

    def add_invisible_glyph(self, glyph: _TraceGlyph) -> None:
        self.has_invisible = True
        for cell in self._cells_for_bbox(glyph.bbox):
            self.inv_glyph_cells[cell].append(glyph)
        if glyph.origin is not None:
            ox, oy = glyph.origin
            self.add_invisible_origin(ox, oy)

    def add_invisible_origin(self, ox: float, oy: float) -> None:
        self.has_invisible = True
        cs = self.cell_size
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                self.inv_origin_cells[(int(math.floor(ox / cs)) + dx, int(math.floor(oy / cs)) + dy)].append(
                    (ox, oy)
                )

    def add_invisible_span(self, bbox: _BBox) -> None:
        self.has_invisible = True
        for cell in self._cells_for_bbox(bbox):
            self.inv_span_cells[cell].append(bbox)

    def add_visible_glyph(self, glyph: _TraceGlyph) -> None:
        for cell in self._cells_for_bbox(glyph.bbox):
            self.vis_glyph_cells[cell].append(glyph)
        if glyph.origin is not None:
            self.tied_visible_counts[
                (
                    round(glyph.bbox[0], 1),
                    round(glyph.bbox[1], 1),
                    round(glyph.bbox[2], 1),
                    round(glyph.bbox[3], 1),
                    round(glyph.origin[0], 1),
                    round(glyph.origin[1], 1),
                    glyph.norm_char,
                )
            ] += 1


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


def _collect_invisible_trace_data(page: pymupdf.Page) -> _SpatialTraceIndex:
    index = _SpatialTraceIndex()

    for trace in page.get_texttrace():
        chars = trace.get("chars") or ()
        is_inv = _is_invisible_trace(trace)
        trace_chars: List[str] = []
        first_origin: Optional[Tuple[float, float]] = None
        if is_inv:
            added_glyph = False
            for ch in chars:
                if not ch or not isinstance(ch[0], int):
                    continue
                codepoint = ch[0]
                if not (0 <= codepoint <= 0x10FFFF):
                    continue
                ch_norm = _norm_native_text(chr(codepoint))
                if not ch_norm or ch_norm.isspace():
                    continue
                trace_chars.append(ch_norm)
                origin: Optional[Tuple[float, float]] = None
                if len(ch) >= 3 and ch[2] and len(ch[2]) == 2:
                    origin = (float(ch[2][0]), float(ch[2][1]))
                    if first_origin is None:
                        first_origin = origin
                cb = _norm_bbox(ch[3]) if len(ch) >= 4 else None
                if cb is not None:
                    index.add_invisible_glyph(_TraceGlyph(bbox=cb, origin=origin, norm_char=ch_norm))
                    added_glyph = True
                elif origin is not None:
                    index.add_invisible_origin(origin[0], origin[1])
            if not added_glyph:
                sb = _norm_bbox(trace.get("bbox"))
                if sb is not None:
                    index.add_invisible_span(sb)
            if trace_chars and first_origin is not None:
                tb = _norm_bbox(trace.get("bbox"))
                tb_dims = (tb[2] - tb[0], tb[3] - tb[1]) if tb is not None else (0.0, 0.0)
                index.span_inv_entries[
                    ("".join(trace_chars), round(first_origin[0], 1), round(first_origin[1], 1))
                ].append(tb_dims)
        else:
            for ch in chars:
                if not ch or not isinstance(ch[0], int):
                    continue
                codepoint = ch[0]
                if not (0 <= codepoint <= 0x10FFFF):
                    continue
                ch_norm = _norm_native_text(chr(codepoint))
                if not ch_norm or ch_norm.isspace():
                    continue
                trace_chars.append(ch_norm)
                origin = (
                    (float(ch[2][0]), float(ch[2][1]))
                    if len(ch) >= 3 and ch[2] and len(ch[2]) == 2
                    else None
                )
                if origin is not None and first_origin is None:
                    first_origin = origin
                cb = _norm_bbox(ch[3]) if len(ch) >= 4 else None
                if cb is None and origin is not None:
                    ox, oy = origin
                    cb = (ox - 1.0, oy - 1.0, ox + 1.0, oy + 1.0)
                if cb is not None:
                    index.add_visible_glyph(_TraceGlyph(bbox=cb, origin=origin, norm_char=ch_norm))
            if trace_chars and first_origin is not None:
                tb = _norm_bbox(trace.get("bbox"))
                tb_dims = (tb[2] - tb[0], tb[3] - tb[1]) if tb is not None else (0.0, 0.0)
                index.span_vis_entries[
                    ("".join(trace_chars), round(first_origin[0], 1), round(first_origin[1], 1))
                ].append(tb_dims)

    return index


def _bbox_iou(a: _BBox, b: _BBox) -> float:
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max((a[2] - a[0]) * (a[3] - a[1]), 0.0)
    area_b = max((b[2] - b[0]) * (b[3] - b[1]), 0.0)
    union = area_a + area_b - inter
    return inter / union if union > 0.0 else 0.0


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


def _best_glyph_score(
    char_bbox: _BBox,
    ox: Optional[float],
    oy: Optional[float],
    norm_char: str,
    candidates: List[_TraceGlyph],
) -> Optional[Tuple[float, _TraceGlyph]]:
    best_iou = -1.0
    best_glyph: Optional[_TraceGlyph] = None
    for g in candidates:
        if g.norm_char != norm_char and not _char_overlaps_bbox(char_bbox, g.bbox):
            continue
        iou = _bbox_iou(char_bbox, g.bbox)
        origin_match = (
            ox is not None
            and oy is not None
            and g.origin is not None
            and abs(ox - g.origin[0]) <= 0.5
            and abs(oy - g.origin[1]) <= 0.5
        )
        overlap = _char_overlaps_bbox(char_bbox, g.bbox)
        if not overlap and not origin_match:
            continue
        if overlap and origin_match and g.norm_char == norm_char:
            score = iou + 1.0
        elif g.norm_char == norm_char:
            score = iou + (0.25 if origin_match else 0.0)
        else:
            score = iou
        if score > best_iou:
            best_iou = score
            best_glyph = g
    if best_glyph is None:
        return None
    return (best_iou, best_glyph)


def _is_invisible_raw_char(
    char_dict: Dict[str, Any],
    char_bbox: _BBox,
    norm_char: str,
    trace_data: _SpatialTraceIndex,
) -> bool:
    char_flags = char_dict.get("char_flags")
    if char_flags is not None and (int(char_flags) & 24) == 0:
        return True

    if not trace_data.has_invisible:
        return False

    raw_origin = char_dict.get("origin")
    ox: Optional[float] = None
    oy: Optional[float] = None
    if raw_origin and len(raw_origin) == 2:
        ox, oy = float(raw_origin[0]), float(raw_origin[1])

    query_cells = trace_data._cells_for_bbox(char_bbox)
    inv_glyphs: List[_TraceGlyph] = []
    inv_spans: List[_BBox] = []
    vis_glyphs: List[_TraceGlyph] = []
    for cell in query_cells:
        inv_glyphs.extend(trace_data.inv_glyph_cells.get(cell, ()))
        inv_spans.extend(trace_data.inv_span_cells.get(cell, ()))
        vis_glyphs.extend(trace_data.vis_glyph_cells.get(cell, ()))

    inv_match = _best_glyph_score(char_bbox, ox, oy, norm_char, inv_glyphs)
    inv_origin_hit = False
    if inv_match is None and ox is not None and oy is not None:
        cs = trace_data.cell_size
        oc = (int(math.floor(ox / cs)), int(math.floor(oy / cs)))
        inv_origin_hit = any(
            abs(ox - tox) <= 0.5 and abs(oy - toy) <= 0.5
            for tox, toy in trace_data.inv_origin_cells.get(oc, ())
        )
    inv_span_hit = inv_match is None and not inv_origin_hit and any(
        _char_overlaps_bbox(char_bbox, sb) for sb in inv_spans
    )

    if inv_match is None and not inv_origin_hit and not inv_span_hit:
        return False

    vis_match = _best_glyph_score(char_bbox, ox, oy, norm_char, vis_glyphs)
    if vis_match is None:
        return True

    vis_score, vis_g = vis_match
    if inv_match is not None:
        inv_score, inv_g = inv_match
        vis_iou = _bbox_iou(char_bbox, vis_g.bbox)
        inv_iou = _bbox_iou(char_bbox, inv_g.bbox)
        if vis_iou > inv_iou + 0.05:
            return False
        if inv_iou > vis_iou + 0.05:
            return True
        if vis_score > inv_score + 0.05:
            return False
        if inv_score > vis_score + 0.05:
            return True

    # Identical bbox & origin tie: use visible glyph's own bbox/origin key.
    if vis_g.origin is not None:
        tied_key = (
            round(vis_g.bbox[0], 1),
            round(vis_g.bbox[1], 1),
            round(vis_g.bbox[2], 1),
            round(vis_g.bbox[3], 1),
            round(vis_g.origin[0], 1),
            round(vis_g.origin[1], 1),
            norm_char,
        )
        if trace_data.tied_visible_counts.get(tied_key, 0) > 0:
            trace_data.tied_visible_counts[tied_key] -= 1
            return False
    elif inv_span_hit and _bbox_iou(char_bbox, vis_g.bbox) >= 0.7:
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

    text = _norm_native_text("".join(word_chars)).strip()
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
        visual_w = float(page.rect.width)
        visual_h = float(page.rect.height)
        rotation_deg = int(page.rotation) % 360
        if rotation_deg not in (0, 90, 180, 270):
            rotation_deg = 0
        unrot_w = visual_h if rotation_deg in (90, 270) else visual_w
        unrot_h = visual_w if rotation_deg in (90, 270) else visual_h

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

        prev_small_glyph = bool(pymupdf.TOOLS.set_small_glyph_heights(None))
        pymupdf.TOOLS.set_small_glyph_heights(True)
        try:
            flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
            raw_dict = page.get_text("rawdict", flags=flags)
        finally:
            pymupdf.TOOLS.set_small_glyph_heights(prev_small_glyph)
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
                    span_chars_list = span.get("chars", ())
                    span_forced_visible = False
                    if trace_data.has_invisible and span_chars_list:
                        s_norm_chars: List[str] = []
                        s_first_origin: Optional[Tuple[float, float]] = None
                        for ch_dict in span_chars_list:
                            nc = _norm_native_text(str(ch_dict.get("c", "")))
                            if not nc or nc.isspace():
                                continue
                            s_norm_chars.append(nc)
                            if s_first_origin is None:
                                ro = ch_dict.get("origin")
                                if ro and len(ro) == 2:
                                    s_first_origin = (float(ro[0]), float(ro[1]))
                        if s_norm_chars and s_first_origin is not None:
                            s_key = (
                                "".join(s_norm_chars),
                                round(s_first_origin[0], 1),
                                round(s_first_origin[1], 1),
                            )
                            raw_sb = _norm_bbox(span.get("bbox"))
                            raw_w = (raw_sb[2] - raw_sb[0]) if raw_sb is not None else 0.0
                            raw_h = (raw_sb[3] - raw_sb[1]) if raw_sb is not None else 0.0

                            def _dims_match(dims: Tuple[float, float]) -> bool:
                                return abs(dims[0] - raw_w) <= 2.5 and abs(dims[1] - raw_h) <= 6.0

                            vis_entries = trace_data.span_vis_entries.get(s_key, [])
                            inv_entries = trace_data.span_inv_entries.get(s_key, [])
                            vis_match_idx = next((i for i, d in enumerate(vis_entries) if _dims_match(d)), None)
                            has_inv_match = any(_dims_match(d) for d in inv_entries)
                            if has_inv_match and vis_match_idx is None:
                                filtered_invisible_chars += len(s_norm_chars)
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
                            if vis_match_idx is not None:
                                vis_entries.pop(vis_match_idx)
                                span_forced_visible = True

                    for ch_dict in span_chars_list:
                        raw_c = str(ch_dict.get("c", ""))
                        norm_c = _norm_native_text(raw_c)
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

                        if not span_forced_visible and _is_invisible_raw_char(ch_dict, cbbox, norm_c, trace_data):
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
                                0.22 * max(prev_span_size, span_size, 1.0)
                                if span_idx != prev_span_idx
                                else 0.28 * max(span_size, 1.0)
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
    except Exception as exc:
        _LOGGER.warning("Native extraction failed with %s", type(exc).__name__)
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
