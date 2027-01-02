"""Deterministic multi-column, header/footer, and table reading-order recovery (OCR-06).

Pure-Python geometric XY-block projection operating on reading-space VisualRect boxes
with zero fitz/pymupdf/cv2 dependencies (preserving R5.4 isolation).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Sequence, Tuple

from app.contracts.document_ir import TokenIR
from app.contracts.geometry import VisualRect, cluster_rects_by_line


@dataclass(frozen=True)
class LayoutBlock:
    """A contiguous layout region ordered deterministically on a page."""

    kind: str  # "single" | "header" | "footer" | "column" | "table_cell"
    bbox: VisualRect
    lines: List[List[int]]
    column_index: int = 0
    row_index: int = 0


@dataclass(frozen=True)
class _HorizRun:
    x0: float
    y0: float
    x1: float
    y1: float
    indices: Tuple[int, ...]

    @property
    def width(self) -> float:
        return self.x1 - self.x0


@dataclass(frozen=True)
class _GlobalRow:
    y0: float
    y1: float
    cy: float
    indices: Tuple[int, ...]
    runs: Tuple[_HorizRun, ...]


def _union_rects(rects: Sequence[VisualRect], indices: Sequence[int]) -> VisualRect:
    first = rects[indices[0]]
    x0, y0, x1, y1 = first.x0, first.y0, first.x1, first.y1
    for idx in indices[1:]:
        r = rects[idx]
        if r.x0 < x0:
            x0 = r.x0
        if r.y0 < y0:
            y0 = r.y0
        if r.x1 > x1:
            x1 = r.x1
        if r.y1 > y1:
            y1 = r.y1
    return VisualRect(x0, y0, x1, y1)


def _median(values: Sequence[float], default: float) -> float:
    if not values:
        return default
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


def _build_global_rows(
    rects: Sequence[VisualRect],
    global_lines: Sequence[Sequence[int]],
    min_gutter_width: float,
) -> List[_GlobalRow]:
    rows: List[_GlobalRow] = []
    for line_indices in global_lines:
        if not line_indices:
            continue
        runs: List[_HorizRun] = []
        first_idx = line_indices[0]
        fr = rects[first_idx]
        cur_x0, cur_y0, cur_x1, cur_y1 = fr.x0, fr.y0, fr.x1, fr.y1
        cur_ids: List[int] = [first_idx]

        for idx in line_indices[1:]:
            r = rects[idx]
            if r.x0 - cur_x1 > min_gutter_width:
                runs.append(_HorizRun(cur_x0, cur_y0, cur_x1, cur_y1, tuple(cur_ids)))
                cur_x0, cur_y0, cur_x1, cur_y1 = r.x0, r.y0, r.x1, r.y1
                cur_ids = [idx]
            else:
                cur_x0 = min(cur_x0, r.x0)
                cur_y0 = min(cur_y0, r.y0)
                cur_x1 = max(cur_x1, r.x1)
                cur_y1 = max(cur_y1, r.y1)
                cur_ids.append(idx)

        runs.append(_HorizRun(cur_x0, cur_y0, cur_x1, cur_y1, tuple(cur_ids)))
        ry0 = min(u.y0 for u in runs)
        ry1 = max(u.y1 for u in runs)
        rcy = sum(0.5 * (rects[i].y0 + rects[i].y1) for i in line_indices) / len(line_indices)
        rows.append(
            _GlobalRow(
                y0=ry0,
                y1=ry1,
                cy=rcy,
                indices=tuple(line_indices),
                runs=tuple(runs),
            )
        )
    return rows


def _merge_x_intervals(
    intervals: Sequence[Tuple[float, float]],
    min_gap: float,
) -> List[Tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda pair: (pair[0], pair[1]))
    merged: List[Tuple[float, float]] = [ordered[0]]
    for x0, x1 in ordered[1:]:
        px0, px1 = merged[-1]
        if x0 - px1 < min_gap:
            merged[-1] = (px0, max(px1, x1))
        else:
            merged.append((x0, x1))
    return merged


def _gutters_from_intervals(
    merged_cols: Sequence[Tuple[float, float]],
    min_col_width: float,
) -> List[Tuple[float, float]]:
    valid = [c for c in merged_cols if (c[1] - c[0]) >= min_col_width]
    if len(valid) < 2:
        return []
    return [(valid[i][1], valid[i + 1][0]) for i in range(len(valid) - 1)]


def _intersect_row_gap_clusters(
    band_rows: Sequence[_GlobalRow],
    min_gutter_width: float,
) -> List[Tuple[float, float]]:
    """Cluster overlapping intra-row gaps into tight shared gutter intervals."""
    raw_gaps: List[Tuple[float, float]] = []
    for row in band_rows:
        if len(row.runs) < 2:
            continue
        for left_run, right_run in zip(row.runs, row.runs[1:]):
            if right_run.x0 - left_run.x1 >= min_gutter_width:
                raw_gaps.append((left_run.x1, right_run.x0))

    clusters: List[Tuple[float, float]] = []
    for gx0, gx1 in sorted(raw_gaps, key=lambda g: (0.5 * (g[0] + g[1]), g[1] - g[0])):
        merged_idx = -1
        for idx, (cx0, cx1) in enumerate(clusters):
            ix0 = max(cx0, gx0)
            ix1 = min(cx1, gx1)
            if ix1 - ix0 >= min_gutter_width:
                clusters[idx] = (ix0, ix1)
                merged_idx = idx
                break
        if merged_idx < 0:
            clusters.append((gx0, gx1))
    return clusters


def _row_bridges_gutter(row: _GlobalRow, gutter: Tuple[float, float], tol: float = 0.5) -> bool:
    gx0, gx1 = gutter
    return any(u.x0 < gx1 - tol and u.x1 > gx0 + tol for u in row.runs)


def _split_by_vertical_section_gaps(
    rows: Sequence[_GlobalRow],
    med_h: float,
) -> List[List[_GlobalRow]]:
    if len(rows) <= 2:
        return [list(rows)] if rows else []
    gaps = [max(0.0, rows[i + 1].y0 - rows[i].y1) for i in range(len(rows) - 1)]
    med_gap = _median(gaps, default=0.4 * med_h)
    split_thresh = max(3.2 * med_h, 2.8 * (med_gap + med_h) - med_h)

    bands: List[List[_GlobalRow]] = [[rows[0]]]
    for prev_row, curr_row in zip(rows, rows[1:]):
        if curr_row.y0 - prev_row.y1 > split_thresh:
            bands.append([curr_row])
        else:
            bands[-1].append(curr_row)
    return bands


def _assign_run_to_col(
    run: _HorizRun,
    cols: Sequence[Tuple[float, float]],
) -> int:
    best_col = 0
    best_score = -float("inf")
    rcx = 0.5 * (run.x0 + run.x1)
    for c_idx, (cx0, cx1) in enumerate(cols):
        overlap = min(run.x1, cx1) - max(run.x0, cx0)
        dist = 0.0 if cx0 <= rcx <= cx1 else min(abs(rcx - cx0), abs(rcx - cx1))
        score = overlap - dist
        if score > best_score:
            best_score = score
            best_col = c_idx
    return best_col


def _validate_columns_on_band(
    band_rows: Sequence[_GlobalRow],
    min_gutter_width: float,
    min_col_width: float,
    y_tolerance: float,
) -> Tuple[List[_GlobalRow], List[_GlobalRow], List[Tuple[float, float]]] | None:
    """Validate whether ``band_rows`` forms a genuine multi-column or table block.

    Returns ``(leading_header_rows, active_body_rows, col_intervals)`` when valid,
    or ``None`` when the band is single-column.
    """
    if len(band_rows) < 2:
        return None

    all_intervals = [(u.x0, u.x1) for r in band_rows for u in r.runs]
    cols = [
        c
        for c in _merge_x_intervals(all_intervals, min_gutter_width)
        if (c[1] - c[0]) >= min_col_width
    ]
    if len(cols) < 2:
        return None

    # Determine per-column first row appearance to separate any leading pre-column header lines
    col_min_y: List[float] = [float("inf")] * len(cols)
    for r in band_rows:
        for u in r.runs:
            c_idx = _assign_run_to_col(u, cols)
            col_min_y[c_idx] = min(col_min_y[c_idx], r.y0)

    started_ys = sorted(y for y in col_min_y if math.isfinite(y))
    if len(started_ys) < 2:
        return None

    second_col_start_y = started_ys[1]
    leading_rows: List[_GlobalRow] = []
    body_start_idx = 0
    while (
        body_start_idx < len(band_rows)
        and len(band_rows[body_start_idx].runs) == 1
        and band_rows[body_start_idx].y1 < second_col_start_y - y_tolerance
    ):
        leading_rows.append(band_rows[body_start_idx])
        body_start_idx += 1

    body_rows = list(band_rows[body_start_idx:])
    if len(body_rows) < 2:
        return None

    # Recompute clean column bounds strictly over body_rows
    body_intervals = [(u.x0, u.x1) for r in body_rows for u in r.runs]
    cols = [
        c
        for c in _merge_x_intervals(body_intervals, min_gutter_width)
        if (c[1] - c[0]) >= min_col_width
    ]
    if len(cols) < 2:
        return None

    col_row_counts = [0] * len(cols)
    col_y0 = [float("inf")] * len(cols)
    col_y1 = [-float("inf")] * len(cols)

    for r in body_rows:
        seen_in_row: set[int] = set()
        for u in r.runs:
            c_idx = _assign_run_to_col(u, cols)
            seen_in_row.add(c_idx)
            col_y0[c_idx] = min(col_y0[c_idx], u.y0)
            col_y1[c_idx] = max(col_y1[c_idx], u.y1)
        for c_idx in seen_in_row:
            col_row_counts[c_idx] += 1

    populated_cols = [c_idx for c_idx, cnt in enumerate(col_row_counts) if cnt >= 2]
    if len(populated_cols) < 2:
        return None

    # Require genuine vertical Y-overlap across at least one pair of populated columns
    has_vertical_overlap = False
    for idx_a in range(len(populated_cols)):
        ca = populated_cols[idx_a]
        for idx_b in range(idx_a + 1, len(populated_cols)):
            cb = populated_cols[idx_b]
            overlap_y = min(col_y1[ca], col_y1[cb]) - max(col_y0[ca], col_y0[cb])
            if overlap_y > -y_tolerance:
                has_vertical_overlap = True
                break
        if has_vertical_overlap:
            break

    if not has_vertical_overlap:
        return None

    return leading_rows, body_rows, cols


def _is_aligned_table_grid(
    body_rows: Sequence[_GlobalRow],
    cols: Sequence[Tuple[float, float]],
) -> bool:
    """Distinguish compact 3+ column aligned tables from 2–3 column prose layouts."""
    num_cols = len(cols)
    if num_cols < 3:
        # 2-column layouts always read column-major so left and right columns never interleave.
        return False
    if num_cols >= 4:
        return True

    # For 3-column bands, treat as a table only when rows align across columns and cells are compact.
    multi_col_rows = 0
    cell_token_counts: List[int] = []
    col_token_Totals: List[List[int]] = [[] for _ in range(num_cols)]

    for r in body_rows:
        per_col_tokens = [0] * num_cols
        for u in r.runs:
            c_idx = _assign_run_to_col(u, cols)
            per_col_tokens[c_idx] += len(u.indices)
        occupied = sum(1 for c in per_col_tokens if c > 0)
        if occupied >= 2:
            multi_col_rows += 1
        for c_idx, tok_cnt in enumerate(per_col_tokens):
            if tok_cnt > 0:
                cell_token_counts.append(tok_cnt)
                col_token_Totals[c_idx].append(tok_cnt)

    if not cell_token_counts:
        return False
    row_alignment = multi_col_rows / len(body_rows)
    avg_cell_tokens = sum(cell_token_counts) / len(cell_token_counts)
    has_stub_col = any(
        counts and (sum(counts) / len(counts)) <= 1.35 for counts in col_token_Totals
    )
    return row_alignment >= 0.75 and (avg_cell_tokens <= 2.2 or has_stub_col)


def _emit_single_block(
    rects: Sequence[VisualRect],
    rows: Sequence[_GlobalRow],
    kind: str,
) -> List[LayoutBlock]:
    if not rows:
        return []
    lines = [list(r.indices) for r in rows]
    flat = [idx for line in lines for idx in line]
    return [LayoutBlock(kind=kind, bbox=_union_rects(rects, flat), lines=lines)]


def _emit_multicol_or_table_blocks(
    rects: Sequence[VisualRect],
    body_rows: Sequence[_GlobalRow],
    cols: Sequence[Tuple[float, float]],
    med_h: float,
    y_tolerance: float,
) -> List[LayoutBlock]:
    num_cols = len(cols)

    if _is_aligned_table_grid(body_rows, cols):
        # Group global y-lines into logical table rows (attaching wrapped continuation lines to their cell)
        logical_rows: List[Tuple[float, List[List[int]]]] = []
        for r in body_rows:
            row_cells: List[List[int]] = [[] for _ in range(num_cols)]
            for u in r.runs:
                c_idx = _assign_run_to_col(u, cols)
                row_cells[c_idx].extend(u.indices)
            occupied = [c_idx for c_idx, ids in enumerate(row_cells) if ids]
            if (
                logical_rows
                and len(occupied) == 1
                and occupied[0] != 0
                and bool(logical_rows[-1][1][0])
                and (r.y0 - logical_rows[-1][0]) <= 1.5 * med_h
            ):
                c_only = occupied[0]
                logical_rows[-1][1][c_only].extend(row_cells[c_only])
                logical_rows[-1] = (max(logical_rows[-1][0], r.y1), logical_rows[-1][1])
            else:
                logical_rows.append((r.y1, row_cells))

        table_blocks: List[LayoutBlock] = []
        for r_idx, (_, row_cells) in enumerate(logical_rows):
            for c_idx, cell_indices in enumerate(row_cells):
                if not cell_indices:
                    continue
                sub_rects = [rects[i] for i in cell_indices]
                sub_clusters = cluster_rects_by_line(sub_rects, y_tolerance=y_tolerance)
                cell_lines = [[cell_indices[k] for k in cl] for cl in sub_clusters]
                table_blocks.append(
                    LayoutBlock(
                        kind="table_cell",
                        bbox=_union_rects(rects, cell_indices),
                        lines=cell_lines,
                        column_index=c_idx,
                        row_index=r_idx,
                    )
                )
        return table_blocks

    # Column-major ordering for 2–3 column prose layouts
    col_indices: List[List[int]] = [[] for _ in range(num_cols)]
    for r in body_rows:
        for u in r.runs:
            c_idx = _assign_run_to_col(u, cols)
            col_indices[c_idx].extend(u.indices)

    col_blocks: List[LayoutBlock] = []
    for c_idx, indices in enumerate(col_indices):
        if not indices:
            continue
        sub_rects = [rects[i] for i in indices]
        sub_clusters = cluster_rects_by_line(sub_rects, y_tolerance=y_tolerance)
        col_lines = [[indices[k] for k in cl] for cl in sub_clusters]
        col_blocks.append(
            LayoutBlock(
                kind="column",
                bbox=_union_rects(rects, indices),
                lines=col_lines,
                column_index=c_idx,
                row_index=0,
            )
        )
    return col_blocks


def _decompose_band(
    rects: Sequence[VisualRect],
    band_rows: Sequence[_GlobalRow],
    min_gutter_width: float,
    min_col_width: float,
    med_h: float,
    y_tolerance: float,
    *,
    is_top: bool,
    is_bottom: bool,
    depth: int = 0,
) -> List[LayoutBlock]:
    if not band_rows:
        return []
    if len(band_rows) < 2 or depth > 6:
        kind = "header" if is_top and not is_bottom else ("footer" if is_bottom and not is_top else "single")
        return _emit_single_block(rects, band_rows, kind=kind)

    # 1. Direct check: does the entire band already have clean unbridged columns?
    direct = _validate_columns_on_band(band_rows, min_gutter_width, min_col_width, y_tolerance)
    if direct is not None:
        leading_rows, body_rows, cols = direct
        out: List[LayoutBlock] = []
        if leading_rows:
            out.extend(_emit_single_block(rects, leading_rows, kind="header" if is_top else "single"))
        out.extend(_emit_multicol_or_table_blocks(rects, body_rows, cols, med_h, y_tolerance))
        return out

    # 2. Discover candidate gutters from multi-run rows and narrow single-run rows
    band_x0 = min(u.x0 for r in band_rows for u in r.runs)
    band_x1 = max(u.x1 for r in band_rows for u in r.runs)
    band_w = max(band_x1 - band_x0, 1.0)

    multi_run_intervals = [(u.x0, u.x1) for r in band_rows if len(r.runs) >= 2 for u in r.runs]
    narrow_intervals = [(u.x0, u.x1) for r in band_rows for u in r.runs if u.width <= 0.52 * band_w]

    candidate_gutters: List[Tuple[float, float]] = []
    for seed_intervals in (multi_run_intervals, narrow_intervals):
        if not seed_intervals:
            continue
        merged = _merge_x_intervals(seed_intervals, min_gutter_width)
        for g in _gutters_from_intervals(merged, min_col_width):
            if not any(abs(g[0] - eg[0]) <= 2.0 and abs(g[1] - eg[1]) <= 2.0 for eg in candidate_gutters):
                candidate_gutters.append(g)

    for g in _intersect_row_gap_clusters(band_rows, min_gutter_width):
        if not any(abs(g[0] - eg[0]) <= 2.0 and abs(g[1] - eg[1]) <= 2.0 for eg in candidate_gutters):
            candidate_gutters.append(g)

    if not candidate_gutters:
        return _emit_single_block(rects, band_rows, kind="single")

    # Find the best contiguous multi-row sub-band where at least one candidate gutter is unbridged
    best_span: Tuple[int, int, List[_GlobalRow], List[_GlobalRow], List[Tuple[float, float]]] | None = None
    best_len = 0

    for g in candidate_gutters:
        idx = 0
        n_rows = len(band_rows)
        while idx < n_rows:
            if _row_bridges_gutter(band_rows[idx], g):
                idx += 1
                continue
            end_idx = idx + 1
            while end_idx < n_rows and not _row_bridges_gutter(band_rows[end_idx], g):
                end_idx += 1
            span_len = end_idx - idx
            if span_len >= 2 and span_len > best_len:
                validated = _validate_columns_on_band(
                    band_rows[idx:end_idx],
                    min_gutter_width,
                    min_col_width,
                    y_tolerance,
                )
                if validated is not None:
                    best_len = span_len
                    best_span = (idx, end_idx, validated[0], validated[1], validated[2])
            idx = end_idx

    if best_span is None:
        return _emit_single_block(rects, band_rows, kind="single")

    s_idx, e_idx, leading_rows, body_rows, cols = best_span
    blocks: List[LayoutBlock] = []

    if s_idx > 0:
        blocks.extend(
            _decompose_band(
                rects,
                band_rows[:s_idx],
                min_gutter_width,
                min_col_width,
                med_h,
                y_tolerance,
                is_top=is_top,
                is_bottom=False,
                depth=depth + 1,
            )
        )
    if leading_rows:
        blocks.extend(
            _emit_single_block(
                rects,
                leading_rows,
                kind="header" if (is_top and s_idx == 0) else "single",
            )
        )
    blocks.extend(_emit_multicol_or_table_blocks(rects, body_rows, cols, med_h, y_tolerance))
    if e_idx < len(band_rows):
        blocks.extend(
            _decompose_band(
                rects,
                band_rows[e_idx:],
                min_gutter_width,
                min_col_width,
                med_h,
                y_tolerance,
                is_top=False,
                is_bottom=is_bottom,
                depth=depth + 1,
            )
        )
    return blocks


def detect_layout_blocks(
    rects: Sequence[VisualRect],
    y_tolerance: float = 3.0,
) -> List[LayoutBlock]:
    """Segment reading-space token boxes into deterministic reading-order layout blocks.

    Separates full-width header/divider/footer bands from 2–3 column prose blocks
    (ordered column-major) and 3+ column aligned grids/tables (ordered row-major by cell),
    falling back cleanly to top-to-bottom, left-to-right line clustering on single-column pages.
    """
    if not rects:
        return []

    global_lines = cluster_rects_by_line(rects, y_tolerance=y_tolerance)
    if len(global_lines) <= 1:
        return [
            LayoutBlock(
                kind="single",
                bbox=_union_rects(rects, global_lines[0]),
                lines=[list(global_lines[0])],
            )
        ]

    heights = [r.height for r in rects if r.height > 0.0]
    med_h = max(4.0, _median(heights, default=10.0))
    page_x0 = min(r.x0 for r in rects)
    page_x1 = max(r.x1 for r in rects)
    page_w = max(page_x1 - page_x0, 1.0)

    min_gutter_width = max(2.0 * med_h, 18.0, 0.035 * page_w)
    min_col_width = max(1.2 * med_h, 14.0)

    rows = _build_global_rows(rects, global_lines, min_gutter_width)
    section_bands = _split_by_vertical_section_gaps(rows, med_h)

    blocks: List[LayoutBlock] = []
    num_bands = len(section_bands)
    for b_idx, band in enumerate(section_bands):
        blocks.extend(
            _decompose_band(
                rects,
                band,
                min_gutter_width,
                min_col_width,
                med_h,
                y_tolerance,
                is_top=(b_idx == 0),
                is_bottom=(b_idx == num_bands - 1),
            )
        )

    # Relabel top/bottom single blocks when the page contains at least one multi-column/table block
    has_structured_body = any(b.kind in ("column", "table_cell") for b in blocks)
    if has_structured_body and len(blocks) >= 2:
        if blocks[0].kind == "single":
            blocks[0] = LayoutBlock(
                kind="header",
                bbox=blocks[0].bbox,
                lines=blocks[0].lines,
                column_index=blocks[0].column_index,
                row_index=blocks[0].row_index,
            )
        if blocks[-1].kind == "single":
            blocks[-1] = LayoutBlock(
                kind="footer",
                bbox=blocks[-1].bbox,
                lines=blocks[-1].lines,
                column_index=blocks[-1].column_index,
                row_index=blocks[-1].row_index,
            )

    return blocks


def order_rects_by_layout(
    rects: Sequence[VisualRect],
    y_tolerance: float = 3.0,
) -> List[List[int]]:
    """Return reading-order line index groups accounting for multi-column and table blocks."""
    blocks = detect_layout_blocks(rects, y_tolerance=y_tolerance)
    return [line for block in blocks for line in block.lines if line]


def order_tokens_by_layout(
    tokens: Sequence[TokenIR],
    y_tolerance: float = 3.0,
) -> List[TokenIR]:
    """Return ``tokens`` ordered deterministically by their visual layout reading order."""
    if not tokens:
        return []
    rects: List[VisualRect] = []
    for tok in tokens:
        if len(tok.visual_bbox) != 4:
            raise ValueError(f"Expected 4-element visual_bbox, got {tok.visual_bbox!r}")
        x0, y0, x1, y1 = (float(v) for v in tok.visual_bbox)
        if not (math.isfinite(x0) and math.isfinite(y0) and math.isfinite(x1) and math.isfinite(y1)):
            raise ValueError(f"Non-finite visual_bbox values: {tok.visual_bbox!r}")
        rects.append(VisualRect(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
    line_groups = order_rects_by_layout(rects, y_tolerance=y_tolerance)
    return [tokens[idx] for line in line_groups for idx in line]
