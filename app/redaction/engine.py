"""Destructive format-preserving PDF redaction engine (RED-03, RED-04, RED-06, RED-07)."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

import numpy as np
import pymupdf
from pydantic import ValidationError

from app.contracts.geometry import AffineMatrix2D, VisualRect
from app.redaction._stream_tokens import (
    PdfArrayObj,
    PdfObjectParser,
    PdfRawAtom,
    strip_pdf_name_slash,
    tokenize_content_stream,
)
from app.redaction.sanitizer import (
    SanitizationStats,
    sanitize_hidden_data,
    sanitize_pre_redaction,
)
from app.redaction.validator import (
    RedactionError,
    RedactionRequest,
    RedactionSettings,
    RedactionValidationError,
    UnsupportedPdfStructureError,
    ValidatedRedactionBox,
    ValidatedRedactionPlan,
    validate_redaction_paths,
    validate_redaction_plan,
)
from app.redaction.xobject_decoupler import (
    DecouplingStats,
    _CloneBudget,
    _get_xobject_subtype,
    _read_xobject_map,
    decouple_shared_xobjects,
    prepare_pre_redaction_structure,
)

REDACTION_ENGINE_VERSION = "1.0.0"
_HASH_CHUNK_BYTES = 65536
_LINE_ART_BORDER_OPS = frozenset({"l", "re"})
_XREF_REF_RE = re.compile(r"^\s*(\d+)\s+\d+\s+R\s*$")
_PDF_HWS_BYTES = b"\x00\x09\x0c\x20"
_PDF_HWS_SET = frozenset(_PDF_HWS_BYTES)
_PDF_ALL_WS_SET = frozenset(b"\x00\x09\x0a\x0c\x0d\x20")
_PDF_DELIM_OR_WS_SET = frozenset(b"\x00\x09\x0a\x0c\x0d\x20()<>[]{}/%")
_DIRECT_STREAM_LENGTH_RE = re.compile(
    rb"/Length[\x00\x09\x0a\x0c\x0d\x20]+(\d{1,18})(?!\d)"
    rb"(?![\x00\x09\x0a\x0c\x0d\x20]+\d+[\x00\x09\x0a\x0c\x0d\x20]+R\b)"
)
_PDF_NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_MAX_GRAPHICS_STACK_DEPTH = 256
_MAX_INHERIT_HOPS = 32


@dataclass
class RedactionReport:
    """PII-free execution report emitted by the redaction engine."""

    document_id: str
    revision_id: str
    revision_no: int
    engine_version: str
    output_path: str
    output_sha256: str
    output_size_bytes: int
    eof_count: int
    page_count: int
    raw_box_count: int
    applied_box_count: int
    rejected_region_count: int
    per_page_box_counts: Dict[int, int] = field(default_factory=dict)
    decoupling: Dict[str, int] = field(default_factory=dict)
    sanitization: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


def _merge_stats(base: SanitizationStats, extra: SanitizationStats) -> SanitizationStats:
    return SanitizationStats(
        removed_annotations=base.removed_annotations + extra.removed_annotations,
        stripped_hidden_ocg_blocks=base.stripped_hidden_ocg_blocks + extra.stripped_hidden_ocg_blocks,
        removed_hidden_xobjects=base.removed_hidden_xobjects + extra.removed_hidden_xobjects,
        stripped_marked_content_ops=base.stripped_marked_content_ops + extra.stripped_marked_content_ops,
        sanitized_indirect_objects=base.sanitized_indirect_objects + extra.sanitized_indirect_objects,
        sanitized_streams=base.sanitized_streams + extra.sanitized_streams,
    )


def _resolve_page_user_unit(doc: pymupdf.Document, page: pymupdf.Page) -> float:
    """Read and validate ISO 32000-1 `/UserUnit` for a page, failing closed on invalid values."""
    vt, vv = doc.xref_get_key(page.xref, "UserUnit")
    if vt == "null":
        return 1.0
    if vt == "xref":
        m = _XREF_REF_RE.match(vv)
        if not m:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"Malformed indirect /UserUnit reference on page {page.number + 1}.",
            )
        vv = doc.xref_object(int(m.group(1)), compressed=False).strip()
        try:
            user_unit = float(vv)
        except ValueError as exc:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"Invalid indirect /UserUnit value on page {page.number + 1}.",
            ) from exc
    elif vt in ("int", "real"):
        try:
            user_unit = float(vv)
        except ValueError as exc:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"Invalid /UserUnit value on page {page.number + 1}.",
            ) from exc
    else:
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            f"Unsupported /UserUnit type {vt!r} on page {page.number + 1}.",
        )

    if not math.isfinite(user_unit) or user_unit <= 0.0:
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            f"PDF /UserUnit must be positive finite (got {user_unit!r}).",
        )
    return user_unit


def _is_large_gridline_or_border(
    drw: Dict[str, Any],
    drawing_rect: pymupdf.Rect,
    *,
    page_w: float,
    page_h: float,
    unrot_box: pymupdf.Rect,
) -> bool:
    """Allow IF_COVERED exemption strictly for simple unfilled stroke borders or gridlines."""
    # Never exempt filled shapes or stroke-less paths (outlined glyph fills must use IF_TOUCHED)
    if drw.get("fill") is not None or drw.get("color") is None:
        return False
    items = drw.get("items") or ()
    if not items or len(items) > 4:
        return False
    if not all(isinstance(it, (tuple, list)) and it and it[0] in _LINE_ART_BORDER_OPS for it in items):
        return False

    sw = float(drw.get("width") or 0.0)
    if sw > 4.0:
        return False

    dw = abs(drawing_rect.x1 - drawing_rect.x0)
    dh = abs(drawing_rect.y1 - drawing_rect.y0)
    if dh <= 4.0 and dw > max(page_w * 0.45, unrot_box.width * 2.5):
        return True
    if dw <= 4.0 and dh > max(page_h * 0.45, unrot_box.height * 2.5):
        return True
    margin = (0.5 * sw) + 4.0
    if (
        dw >= page_w * 0.6
        and dh >= page_h * 0.6
        and drawing_rect.x0 < unrot_box.x0 - margin
        and drawing_rect.x1 > unrot_box.x1 + margin
        and drawing_rect.y0 < unrot_box.y0 - margin
        and drawing_rect.y1 > unrot_box.y1 + margin
    ):
        return True
    return False


def _has_straddling_vector_glyph(
    drawings: Sequence[Dict[str, Any]],
    *,
    page_w: float,
    page_h: float,
    unrot_box: pymupdf.Rect,
) -> bool:
    """Return True if any non-border vector path intersects and extends outside `unrot_box`."""
    for drw in drawings:
        base_rect = drw.get("rect")
        if base_rect is None or base_rect.is_empty or base_rect.is_infinite:
            continue
        half_sw = 0.5 * max(0.0, float(drw.get("width") or 0.0))
        drect = pymupdf.Rect(
            base_rect.x0 - half_sw,
            base_rect.y0 - half_sw,
            base_rect.x1 + half_sw,
            base_rect.y1 + half_sw,
        )
        if not drect.intersects(unrot_box):
            continue
        if _is_large_gridline_or_border(
            drw, drect, page_w=page_w, page_h=page_h, unrot_box=unrot_box
        ):
            continue
        # Zero tolerance window: any extension past unrot_box triggers REMOVE_IF_TOUCHED
        if (
            drect.x0 < unrot_box.x0
            or drect.y0 < unrot_box.y0
            or drect.x1 > unrot_box.x1
            or drect.y1 > unrot_box.y1
        ):
            return True
    return False


def _collect_overlapping_invisible_chars(
    page: pymupdf.Page,
    unrot_boxes: Sequence[pymupdf.Rect],
    *,
    tolerance_pt: float = 0.5,
) -> List[pymupdf.Rect]:
    """Collect widened bboxes of `type == 3` or `opacity <= 0.0` glyphs overlapping any target box."""
    if not unrot_boxes:
        return []
    expanded_targets = [
        pymupdf.Rect(
            b.x0 - tolerance_pt,
            b.y0 - tolerance_pt,
            b.x1 + tolerance_pt,
            b.y1 + tolerance_pt,
        )
        for b in unrot_boxes
    ]
    char_rects: List[pymupdf.Rect] = []
    for span in page.get_texttrace():
        is_invisible = span.get("type") == 3 or float(span.get("opacity", 1.0)) <= 0.0
        if not is_invisible:
            continue
        for char_entry in span.get("chars", ()):
            cb = char_entry[3]
            crect = pymupdf.Rect(cb)
            if any(crect.intersects(target) for target in expanded_targets):
                char_rects.append(
                    pymupdf.Rect(
                        crect.x0 - 0.5,
                        crect.y0 - 0.5,
                        crect.x1 + 0.5,
                        crect.y1 + 0.5,
                    )
                )
    return char_rects


def _parse_xref_ref_int(val_type: str, val_str: str) -> Optional[int]:
    if val_type != "xref":
        return None
    m = _XREF_REF_RE.match(val_str)
    if not m:
        return None
    xref = int(m.group(1))
    return xref if xref > 0 else None


def _parse_pdf_float_array(
    doc: pymupdf.Document,
    val_type: str,
    val_str: str,
    *,
    expected_len: int,
    max_pdf_object_depth: int,
) -> Optional[List[float]]:
    raw_arr = val_str
    if val_type == "xref":
        ref = _parse_xref_ref_int(val_type, val_str)
        if ref is None:
            return None
        raw_arr = doc.xref_object(ref, compressed=False).strip()
    elif val_type != "array":
        return None

    parsed = PdfObjectParser(raw_arr, max_depth=max_pdf_object_depth).parse_value()
    if not isinstance(parsed, PdfArrayObj) or len(parsed.items) != expected_len:
        return None
    nums: List[float] = []
    for item in parsed.items:
        if not isinstance(item, PdfRawAtom):
            return None
        try:
            v = float(item.text)
        except ValueError:
            return None
        if not math.isfinite(v):
            return None
        nums.append(v)
    return nums


def _resolve_inherited_page_box(
    doc: pymupdf.Document,
    page_xref: int,
    box_key: str,
    *,
    max_pdf_object_depth: int,
) -> Optional[Tuple[float, float, float, float]]:
    cur: Optional[int] = page_xref
    seen: Set[int] = set()
    for _ in range(_MAX_INHERIT_HOPS):
        if cur is None or cur <= 0 or cur in seen:
            return None
        seen.add(cur)
        vt, vv = doc.xref_get_key(cur, box_key)
        if vt != "null":
            coords = _parse_pdf_float_array(
                doc, vt, vv, expected_len=4, max_pdf_object_depth=max_pdf_object_depth
            )
            if coords is None:
                raise UnsupportedPdfStructureError(
                    "UNSUPPORTED_PDF_STRUCTURE",
                    f"Malformed /{box_key} on page object {cur}.",
                )
            x0, x1 = sorted((coords[0], coords[2]))
            y0, y1 = sorted((coords[1], coords[3]))
            if x1 <= x0 or y1 <= y0:
                raise UnsupportedPdfStructureError(
                    "UNSUPPORTED_PDF_STRUCTURE",
                    f"Degenerate /{box_key} on page object {cur}.",
                )
            return (x0, y0, x1, y1)
        pt, pv = doc.xref_get_key(cur, "Parent")
        cur = _parse_xref_ref_int(pt, pv)
    return None


def _build_page_visual_to_iso_matrix(
    doc: pymupdf.Document,
    page_xref: int,
    *,
    rotation_deg: int,
    user_unit: float,
    max_pdf_object_depth: int,
) -> AffineMatrix2D:
    """Build affine transform from visual top-left CropBox points to ISO PDF user space (matching VER-02)."""
    mediabox = _resolve_inherited_page_box(
        doc, page_xref, "MediaBox", max_pdf_object_depth=max_pdf_object_depth
    )
    if mediabox is None:
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            f"Page xref {page_xref} is missing required /MediaBox.",
        )
    cropbox = (
        _resolve_inherited_page_box(
            doc, page_xref, "CropBox", max_pdf_object_depth=max_pdf_object_depth
        )
        or mediabox
    )
    mx0, my0, mx1, my1 = mediabox
    cx0, cy0, cx1, cy1 = cropbox
    eff_cx0 = max(mx0, min(cx0, mx1))
    eff_cy0 = max(my0, min(cy0, my1))
    eff_cx1 = max(eff_cx0, min(cx1, mx1))
    eff_cy1 = max(eff_cy0, min(cy1, my1))
    if eff_cx1 <= eff_cx0 or eff_cy1 <= eff_cy0:
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            f"Page xref {page_xref} effective /CropBox has non-positive area.",
        )

    inv_u = 1.0 / user_unit
    rot = rotation_deg % 360
    if rot == 0:
        return AffineMatrix2D(inv_u, 0.0, 0.0, -inv_u, eff_cx0, eff_cy1)
    if rot == 90:
        return AffineMatrix2D(0.0, inv_u, inv_u, 0.0, eff_cx0, eff_cy0)
    if rot == 180:
        return AffineMatrix2D(-inv_u, 0.0, 0.0, inv_u, eff_cx1, eff_cy0)
    if rot == 270:
        return AffineMatrix2D(0.0, -inv_u, -inv_u, 0.0, eff_cx1, eff_cy1)
    raise UnsupportedPdfStructureError(
        "UNSUPPORTED_PDF_STRUCTURE",
        f"Unsupported page rotation {rotation_deg}.",
    )


def _collect_page_image_placements(
    doc: pymupdf.Document,
    page: pymupdf.Page,
    *,
    max_form_depth: int,
    max_pdf_object_depth: int,
) -> List[Tuple[int, AffineMatrix2D]]:
    """Trace page and nested Form XObject content streams to collect `(img_xref, iso_ctm)` placements."""
    placements: List[Tuple[int, AffineMatrix2D]] = []

    def _lookup_xobj_in_chain(owner_chain: Sequence[int], xobj_name: str) -> Optional[int]:
        for ox in owner_chain:
            xmap = _read_xobject_map(doc, ox, max_pdf_object_depth=max_pdf_object_depth)
            if xobj_name in xmap:
                return xmap[xobj_name]
        return None

    def _walk_stream_bytes(
        raw_bytes: bytes,
        owner_chain: Tuple[int, ...],
        initial_ctm: AffineMatrix2D,
        depth: int,
        active_forms: frozenset[int],
    ) -> None:
        if depth > max_form_depth:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"Nested Form XObject depth exceeded limit ({max_form_depth}) during image CTM trace.",
            )
        tokens = tokenize_content_stream(raw_bytes)
        ctm = initial_ctm
        stack: List[AffineMatrix2D] = []
        operands: List[Any] = []
        container_depth = 0

        for tok in tokens:
            if tok.kind in ("ws", "comment"):
                continue
            if tok.kind == "delim":
                if tok.raw in (b"[", b"<<"):
                    if container_depth == 0:
                        operands.append(None)
                    container_depth += 1
                elif tok.raw in (b"]", b">>"):
                    container_depth = max(0, container_depth - 1)
                continue
            if container_depth > 0:
                continue

            if tok.kind != "word" or tok.raw in (b"true", b"false", b"null"):
                operands.append(tok)
                continue

            # Check if genuine ISO 32000-1 numeric token
            if _PDF_NUMBER_RE.match(tok.text):
                num_val = float(tok.text)
                if math.isfinite(num_val):
                    operands.append(num_val)
                    continue

            op = tok.raw
            if op == b"q":
                if len(stack) >= _MAX_GRAPHICS_STACK_DEPTH:
                    raise UnsupportedPdfStructureError(
                        "UNSUPPORTED_PDF_STRUCTURE",
                        "PDF graphics state stack depth exceeded safety limit.",
                    )
                stack.append(ctm)
            elif op == b"Q":
                if stack:
                    ctm = stack.pop()
            elif op == b"cm":
                if len(operands) >= 6 and all(
                    isinstance(v, float) for v in operands[-6:]
                ):
                    a, b, c, d, e, f = operands[-6:]
                    ctm = AffineMatrix2D(a, b, c, d, e, f) @ ctm
            elif op == b"Do":
                if operands and hasattr(operands[-1], "kind") and operands[-1].kind == "name":
                    xname = strip_pdf_name_slash(operands[-1].decoded_name)
                    target_xref = _lookup_xobj_in_chain(owner_chain, xname)
                    if target_xref is not None:
                        sub = _get_xobject_subtype(doc, target_xref)
                        if sub == "/Image":
                            placements.append((target_xref, ctm))
                        elif sub == "/Form" and target_xref not in active_forms:
                            form_ctm = ctm
                            mt, mv = doc.xref_get_key(target_xref, "Matrix")
                            if mt != "null":
                                mat_vals = _parse_pdf_float_array(
                                    doc,
                                    mt,
                                    mv,
                                    expected_len=6,
                                    max_pdf_object_depth=max_pdf_object_depth,
                                )
                                if mat_vals is None:
                                    raise UnsupportedPdfStructureError(
                                        "UNSUPPORTED_PDF_STRUCTURE",
                                        f"Malformed /Matrix on Form XObject {target_xref}.",
                                    )
                                form_ctm = AffineMatrix2D(*mat_vals) @ ctm
                            form_bytes = doc.xref_stream(target_xref) or b""
                            _walk_stream_bytes(
                                form_bytes,
                                (target_xref, *owner_chain),
                                form_ctm,
                                depth + 1,
                                active_forms | {target_xref},
                            )
            operands.clear()

    page_chunks = [
        doc.xref_stream(int(sx)) or b""
        for sx in page.get_contents()
        if int(sx) > 0
    ]
    if page_chunks:
        _walk_stream_bytes(
            b"\n".join(page_chunks),
            (page.xref,),
            AffineMatrix2D.identity(),
            0,
            frozenset(),
        )
    return placements


def _collect_protected_unredacted_mask_xrefs(
    doc: pymupdf.Document,
    unredacted_page_indices: Sequence[int],
    *,
    max_pdf_object_depth: int,
) -> Set[int]:
    """Collect `/SMask` and `/Mask` xrefs reachable from unredacted pages so they are never mutated."""
    protected: Set[int] = set()
    visited_owners: Set[int] = set()
    queue: List[int] = [doc[i].xref for i in unredacted_page_indices]
    while queue:
        ox = queue.pop(0)
        if ox in visited_owners:
            continue
        visited_owners.add(ox)
        for child_xref in _read_xobject_map(
            doc, ox, max_pdf_object_depth=max_pdf_object_depth
        ).values():
            sub = _get_xobject_subtype(doc, child_xref)
            if sub == "/Form":
                queue.append(child_xref)
            elif sub == "/Image":
                for mk in ("SMask", "Mask"):
                    mt, mv = doc.xref_get_key(child_xref, mk)
                    mx = _parse_xref_ref_int(mt, mv)
                    if mx is not None:
                        protected.add(mx)
    return protected


def _wipe_mask_stream_for_boxes(
    doc: pymupdf.Document,
    *,
    mask_xref: int,
    ctm: AffineMatrix2D,
    vis_to_iso: AffineMatrix2D,
    target_rects: Sequence[VisualRect],
) -> None:
    """Project `target_rects` through `vis_to_iso @ ctm.inverse()` and uniformly wipe `/SMask` or `/Mask` pixels."""
    try:
        inv_ctm = ctm.inverse()
        vis_to_unit = vis_to_iso @ inv_ctm
        unit_to_vis = vis_to_unit.inverse()
    except ValueError as exc:
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            f"Singular image placement CTM encountered while redacting mask xref {mask_xref}.",
        ) from exc

    img_vx0, img_vy0, img_vx1, img_vy1 = unit_to_vis.apply_rect((0.0, 0.0, 1.0, 1.0))
    overlapping = [
        r
        for r in target_rects
        if not (
            img_vx1 <= r.x0 or img_vx0 >= r.x1 or img_vy1 <= r.y0 or img_vy0 >= r.y1
        )
    ]
    if not overlapping:
        return

    im_t, im_v = doc.xref_get_key(mask_xref, "ImageMask")
    is_stencil_mask = im_t == "bool" and im_v.strip() == "true"

    pix = pymupdf.Pixmap(doc, mask_xref)
    w, h = pix.width, pix.height
    if w <= 0 or h <= 0:
        return

    if is_stencil_mask:
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(h, w, pix.n)
        if pix.alpha:
            plane = np.where(arr[:, :, 0] >= 128, 0, 255).astype(np.uint8)
        else:
            plane = np.where(arr[:, :, 0] >= 128, 255, 0).astype(np.uint8)
        wipe_val = 0
    else:
        if pix.n > 1:
            pix = pymupdf.Pixmap(pymupdf.csGRAY, pix)
        plane = np.frombuffer(pix.samples, dtype=np.uint8).reshape(h, w).copy()
        wipe_val = 255

    px_scale_x = math.hypot(unit_to_vis.a / float(w), unit_to_vis.b / float(w))
    px_scale_y = math.hypot(unit_to_vis.c / float(h), unit_to_vis.d / float(h))
    pad_pt = 0.75 * max(px_scale_x, px_scale_y)
    modified = False

    for rect in overlapping:
        corners_vis = [
            (rect.x0, rect.y0),
            (rect.x1, rect.y0),
            (rect.x1, rect.y1),
            (rect.x0, rect.y1),
        ]
        unit_pts = vis_to_unit.apply_quad(corners_vis)
        px_xs = [u * w for u, _ in unit_pts]
        px_ys = [(1.0 - v) * h for _, v in unit_pts]

        raw_x0 = max(0, int(math.floor(min(px_xs))) - 1)
        raw_x1 = min(w, int(math.ceil(max(px_xs))) + 1)
        raw_y0 = max(0, int(math.floor(min(px_ys))) - 1)
        raw_y1 = min(h, int(math.ceil(max(px_ys))) + 1)
        if raw_x1 <= raw_x0 or raw_y1 <= raw_y0:
            continue

        xs = (np.arange(raw_x0, raw_x1, dtype=np.float64) + 0.5) / float(w)
        ys = 1.0 - ((np.arange(raw_y0, raw_y1, dtype=np.float64) + 0.5) / float(h))
        uu, vv = np.meshgrid(xs, ys)

        vx = unit_to_vis.a * uu + unit_to_vis.c * vv + unit_to_vis.e
        vy = unit_to_vis.b * uu + unit_to_vis.d * vv + unit_to_vis.f

        hit = (
            (vx >= rect.x0 - pad_pt)
            & (vx <= rect.x1 + pad_pt)
            & (vy >= rect.y0 - pad_pt)
            & (vy <= rect.y1 + pad_pt)
        )
        if not np.any(hit):
            continue
        sub = plane[raw_y0:raw_y1, raw_x0:raw_x1]
        if not np.all(sub[hit] == wipe_val):
            sub[hit] = wipe_val
            modified = True

    if not modified:
        return

    if is_stencil_mask:
        packed = np.packbits((plane >= 128).astype(np.uint8), axis=1).tobytes()
        doc.update_stream(mask_xref, packed, new=True, compress=True)
        doc.xref_set_key(mask_xref, "ImageMask", "true")
        doc.xref_set_key(mask_xref, "BitsPerComponent", "1")
        doc.xref_set_key(mask_xref, "ColorSpace", "null")
        doc.xref_set_key(mask_xref, "Decode", "null")
    else:
        doc.update_stream(mask_xref, plane.tobytes(), new=True, compress=True)
        doc.xref_set_key(mask_xref, "BitsPerComponent", "8")
        doc.xref_set_key(mask_xref, "ColorSpace", "/DeviceGray")
        doc.xref_set_key(mask_xref, "Decode", "null")
        doc.xref_set_key(mask_xref, "SMaskInData", "null")


def _redact_page_image_masks(
    doc: pymupdf.Document,
    page: pymupdf.Page,
    *,
    boxes: Sequence[ValidatedRedactionBox],
    rotation_deg: int,
    user_unit: float,
    protected_masks: Set[int],
    claimed_mask_owners: Dict[int, Tuple[int, str]],
    budget: _CloneBudget,
    stats: DecouplingStats,
    max_form_depth: int,
    max_pdf_object_depth: int,
) -> None:
    """Ensure every attached `/SMask` and explicit `/Mask` on `page` has target pixels wiped (`VER-02`)."""
    if not boxes:
        return
    placements = _collect_page_image_placements(
        doc,
        page,
        max_form_depth=max_form_depth,
        max_pdf_object_depth=max_pdf_object_depth,
    )
    if not placements:
        return

    vis_to_iso = _build_page_visual_to_iso_matrix(
        doc,
        page.xref,
        rotation_deg=rotation_deg,
        user_unit=user_unit,
        max_pdf_object_depth=max_pdf_object_depth,
    )
    target_rects = [b.visual_rect for b in boxes]

    for img_xref, ctm in placements:
        for mask_key in ("SMask", "Mask"):
            mt, mv = doc.xref_get_key(img_xref, mask_key)
            mask_xref = _parse_xref_ref_int(mt, mv)
            if mask_xref is None or not doc.xref_is_stream(mask_xref):
                continue
            owner_slot = (img_xref, mask_key)
            if mask_xref in protected_masks or (
                mask_xref in claimed_mask_owners
                and claimed_mask_owners[mask_xref] != owner_slot
            ):
                mask_xref = budget.clone_xref(doc, mask_xref)
                doc.xref_set_key(img_xref, mask_key, f"{mask_xref} 0 R")
                stats.cloned_smasks += 1
            claimed_mask_owners[mask_xref] = owner_slot

            _wipe_mask_stream_for_boxes(
                doc,
                mask_xref=mask_xref,
                ctm=ctm,
                vis_to_iso=vis_to_iso,
                target_rects=target_rects,
            )


def _stream_hash_and_check_clean_eof(pdf_path: Path) -> Tuple[str, int, int]:
    """Compute SHA-256 and file size in 64 KiB chunks and verify non-incremental single `%%EOF`."""
    hasher = hashlib.sha256()
    size_bytes = 0
    eof_count = 0
    after_last_eof_only_ws = False

    buf = bytearray()
    skip_bytes = 0
    seek_endstream = False
    prev_stream_byte_is_ws = True
    string_depth = 0
    in_comment = False
    comment_line_only_hws = False
    comment_buf = bytearray()
    line_only_hws = True
    after_dict_close = False
    pending_stream_len: Optional[int] = None
    recent_dict_bytes = bytearray()
    prev_normal_byte = 0x20

    with pdf_path.open("rb") as fh:
        eof_reached = False
        while not eof_reached:
            chunk = fh.read(_HASH_CHUNK_BYTES)
            if chunk:
                hasher.update(chunk)
                size_bytes += len(chunk)
                if skip_bytes > 0:
                    if len(chunk) <= skip_bytes:
                        prev_stream_byte_is_ws = chunk[-1] in _PDF_ALL_WS_SET
                        skip_bytes -= len(chunk)
                        continue
                    prev_stream_byte_is_ws = chunk[skip_bytes - 1] in _PDF_ALL_WS_SET
                    buf.extend(chunk[skip_bytes:])
                    skip_bytes = 0
                else:
                    buf.extend(chunk)
            else:
                eof_reached = True

            pos = 0
            while True:
                n = len(buf)
                safe_limit = n if eof_reached else max(0, n - 64)

                if seek_endstream:
                    idx = buf.find(b"endstream", pos)
                    if idx == -1:
                        if not eof_reached and n > 16:
                            prev_stream_byte_is_ws = buf[n - 17] in _PDF_ALL_WS_SET
                            del buf[: n - 16]
                        else:
                            buf.clear()
                        pos = 0
                        break
                    if not eof_reached and idx + 10 > n:
                        if idx > 0:
                            prev_stream_byte_is_ws = buf[idx - 1] in _PDF_ALL_WS_SET
                            del buf[:idx]
                        pos = 0
                        break
                    before_ok = (idx == 0 and prev_stream_byte_is_ws) or (
                        idx > 0 and buf[idx - 1] in _PDF_ALL_WS_SET
                    )
                    after_pos = idx + 9
                    after_ok = (after_pos == n and eof_reached) or (
                        after_pos < n and buf[after_pos] in _PDF_DELIM_OR_WS_SET
                    )
                    if before_ok and after_ok:
                        seek_endstream = False
                        after_dict_close = False
                        line_only_hws = False
                        prev_normal_byte = ord("m")
                        pos = after_pos
                        continue
                    pos = after_pos
                    continue

                if string_depth > 0:
                    while pos < safe_limit and string_depth > 0:
                        b = buf[pos]
                        if b == 0x5C:
                            pos += 2
                            continue
                        if b == 0x28:
                            string_depth += 1
                        elif b == 0x29:
                            string_depth -= 1
                        pos += 1
                    if string_depth == 0:
                        prev_normal_byte = 0x29
                    if pos >= safe_limit:
                        break
                    continue

                if in_comment:
                    finished_comment = False
                    while pos < n:
                        b = buf[pos]
                        if b in (10, 13):
                            if b == 13 and pos + 1 >= n and not eof_reached:
                                break
                            if (
                                comment_line_only_hws
                                and bytes(comment_buf).rstrip(_PDF_HWS_BYTES) == b"%%EOF"
                            ):
                                eof_count += 1
                                after_last_eof_only_ws = True
                            pos += 2 if (b == 13 and pos + 1 < n and buf[pos + 1] == 10) else 1
                            in_comment = False
                            line_only_hws = True
                            prev_normal_byte = 10
                            finished_comment = True
                            break
                        if len(comment_buf) < 32:
                            comment_buf.append(b)
                        pos += 1
                    if in_comment and eof_reached and pos >= n:
                        if (
                            comment_line_only_hws
                            and bytes(comment_buf).rstrip(_PDF_HWS_BYTES) == b"%%EOF"
                        ):
                            eof_count += 1
                            after_last_eof_only_ws = True
                        in_comment = False
                        finished_comment = True
                    if not finished_comment:
                        break
                    continue

                if pos >= safe_limit:
                    break

                b = buf[pos]
                if b in (10, 13):
                    if b == 13 and pos + 1 >= n and not eof_reached:
                        break
                    recent_dict_bytes.append(10)
                    if len(recent_dict_bytes) > 1024:
                        del recent_dict_bytes[:-512]
                    pos += 2 if (b == 13 and pos + 1 < n and buf[pos + 1] == 10) else 1
                    line_only_hws = True
                    prev_normal_byte = 10
                    continue

                if b in _PDF_HWS_SET:
                    recent_dict_bytes.append(b)
                    if len(recent_dict_bytes) > 1024:
                        del recent_dict_bytes[:-512]
                    pos += 1
                    prev_normal_byte = b
                    continue

                if b == 0x25:  # '%' comment
                    in_comment = True
                    comment_line_only_hws = line_only_hws
                    comment_buf.clear()
                    comment_buf.append(0x25)
                    after_last_eof_only_ws = False
                    pos += 1
                    continue

                after_last_eof_only_ws = False
                line_only_hws = False

                if b == 0x28:  # '(' literal string
                    after_dict_close = False
                    recent_dict_bytes.clear()
                    string_depth = 1
                    pos += 1
                    continue

                if b == 0x3E and pos + 1 < n and buf[pos + 1] == 0x3E:
                    after_dict_close = True
                    matches = list(_DIRECT_STREAM_LENGTH_RE.finditer(bytes(recent_dict_bytes)))
                    pending_stream_len = int(matches[-1].group(1)) if matches else None
                    recent_dict_bytes.clear()
                    prev_normal_byte = 0x3E
                    pos += 2
                    continue

                if (
                    after_dict_close
                    and prev_normal_byte in _PDF_DELIM_OR_WS_SET
                    and pos + 6 < n
                    and buf[pos : pos + 6] == b"stream"
                    and (
                        buf[pos + 6] == 10
                        or (buf[pos + 6] == 13 and pos + 7 < n and buf[pos + 7] == 10)
                    )
                ):
                    eol_len = 2 if buf[pos + 6] == 13 else 1
                    payload_start = pos + 6 + eol_len
                    after_dict_close = False
                    recent_dict_bytes.clear()
                    seek_endstream = True
                    rem_in_buf = n - payload_start
                    if pending_stream_len is not None and pending_stream_len > 0:
                        if pending_stream_len <= rem_in_buf:
                            pos = payload_start + pending_stream_len
                            prev_stream_byte_is_ws = (
                                True if pending_stream_len == 0 else (buf[pos - 1] in _PDF_ALL_WS_SET)
                            )
                            pending_stream_len = None
                            continue
                        skip_bytes = pending_stream_len - rem_in_buf
                        prev_stream_byte_is_ws = (
                            True if rem_in_buf == 0 else (buf[-1] in _PDF_ALL_WS_SET)
                        )
                        pending_stream_len = None
                        buf.clear()
                        pos = 0
                        break
                    pos = payload_start
                    prev_stream_byte_is_ws = True
                    pending_stream_len = None
                    continue

                after_dict_close = False
                recent_dict_bytes.append(b)
                if len(recent_dict_bytes) > 1024:
                    del recent_dict_bytes[:-512]
                prev_normal_byte = b
                pos += 1

            if pos > 0:
                del buf[:pos]

    has_terminal_eof = eof_count > 0 and after_last_eof_only_ws and not seek_endstream
    if not has_terminal_eof:
        raise RedactionError(
            "INCREMENTAL_SAVE_LEAK",
            "Saved PDF does not terminate cleanly with %%EOF.",
            details={"eof_count": eof_count},
        )
    return hasher.hexdigest(), size_bytes, eof_count


class RedactionEngine:
    """Orchestrates RED-01..07 into a verified non-incremental PDF export artifact."""

    def __init__(self, settings: Optional[RedactionSettings] = None) -> None:
        self.settings = settings or RedactionSettings()

    def redact(
        self,
        *,
        input_pdf: Union[str, Path],
        output_pdf: Union[str, Path],
        request: RedactionRequest,
        expected_document_id: Optional[str] = None,
        report_path: Optional[Union[str, Path]] = None,
    ) -> RedactionReport:
        """Apply destructive vector/raster redaction + hidden-data purge atomically."""
        in_path = Path(input_pdf)
        out_path = Path(output_pdf)
        rep_path = Path(report_path) if report_path is not None else None
        validate_redaction_paths(in_path, out_path, report_path=rep_path)

        try:
            doc = pymupdf.open(str(in_path))
        except Exception as exc:
            raise RedactionValidationError(
                "PDF_OPEN_FAILED",
                f"Could not open input PDF: {in_path.name}",
            ) from exc

        temp_out: Optional[Path] = None
        prev_small_glyph = pymupdf.TOOLS.set_small_glyph_heights(True)
        try:
            if doc.needs_pass:
                raise RedactionValidationError(
                    "ENCRYPTED_PDF_UNSUPPORTED",
                    "Encrypted password-protected PDFs cannot be redacted without decryption.",
                )

            if doc.page_count <= 0:
                raise RedactionValidationError(
                    "EMPTY_PDF_DOCUMENT",
                    "PDF has no pages to redact.",
                )

            page_dims: Dict[int, Tuple[float, float]] = {}
            page_rotations: Dict[int, int] = {}
            page_user_units: Dict[int, float] = {}
            for idx in range(doc.page_count):
                pno = idx + 1
                pg = doc[idx]
                page_dims[pno] = (float(pg.rect.width), float(pg.rect.height))
                page_rotations[pno] = int(pg.rotation or 0) % 360
                page_user_units[pno] = _resolve_page_user_unit(doc, pg)

            plan: ValidatedRedactionPlan = validate_redaction_plan(
                request,
                page_visual_dimensions=page_dims,
                page_rotations=page_rotations,
                expected_document_id=expected_document_id,
                settings=self.settings,
            )

            redacted_page_set = set(plan.boxes_by_page.keys())
            clone_budget = _CloneBudget(self.settings.max_cloned_xrefs)
            decouple_stats = DecouplingStats()

            # Materialize inherited /Resources (Pages + Forms + Tiling Patterns),
            # validate Form XObject depth/cycles, and decouple shared /Contents,
            # /Resources (/Properties, /XObject, /Pattern), and Form XObjects BEFORE
            # stripping pre-existing annotations/widgets and hidden OCGs!
            prepare_pre_redaction_structure(
                doc,
                redacted_pages=redacted_page_set,
                budget=clone_budget,
                stats=decouple_stats,
                max_form_xobject_depth=self.settings.max_form_xobject_depth,
                max_cloned_xrefs=self.settings.max_cloned_xrefs,
                max_pdf_object_depth=self.settings.max_pdf_object_depth,
            )

            pre_san_stats = sanitize_pre_redaction(
                doc, max_pdf_object_depth=self.settings.max_pdf_object_depth
            )

            # RED-04: isolate shared Image XObjects, /SMask, and explicit /Mask using shared budget
            decouple_shared_xobjects(
                doc,
                redacted_pages=redacted_page_set,
                budget=clone_budget,
                stats=decouple_stats,
                pre_prepared=True,
                max_form_xobject_depth=self.settings.max_form_xobject_depth,
                max_cloned_xrefs=self.settings.max_cloned_xrefs,
                max_pdf_object_depth=self.settings.max_pdf_object_depth,
            )

            unredacted_page_indices = [
                i for i in range(doc.page_count) if (i + 1) not in redacted_page_set
            ]
            protected_masks = _collect_protected_unredacted_mask_xrefs(
                doc,
                unredacted_page_indices,
                max_pdf_object_depth=self.settings.max_pdf_object_depth,
            )
            claimed_mask_owners: Dict[int, Tuple[int, str]] = {}

            # RED-03 / RED-04: project visual CropBox rects into scaled unrotated space and redact
            per_page_counts: Dict[int, int] = {}
            invis_text_mode = getattr(
                pymupdf, "PDF_REDACT_TEXT_REMOVE_INVISIBLE", pymupdf.PDF_REDACT_TEXT_REMOVE
            )

            for page_idx in range(doc.page_count):
                page_no = page_idx + 1
                boxes = plan.boxes_by_page.get(page_no, [])
                if not boxes:
                    continue

                page = doc[page_idx]
                derot = page.derotation_matrix
                uu = page_user_units[page_no]
                drawings = page.get_drawings()
                page_unrot_w = float(page.cropbox.width) * uu if page.cropbox else float(page.rect.width)
                page_unrot_h = float(page.cropbox.height) * uu if page.cropbox else float(page.rect.height)

                covered_rects: List[pymupdf.Rect] = []
                touched_rects: List[pymupdf.Rect] = []
                all_unrot_rects: List[pymupdf.Rect] = []

                for box in boxes:
                    unscaled_vis = pymupdf.Rect(
                        box.visual_rect.x0 / uu,
                        box.visual_rect.y0 / uu,
                        box.visual_rect.x1 / uu,
                        box.visual_rect.y1 / uu,
                    )
                    unrot_rect = (unscaled_vis * derot) * uu
                    all_unrot_rects.append(unrot_rect)
                    if box.requires_touched_line_art or _has_straddling_vector_glyph(
                        drawings,
                        page_w=page_unrot_w,
                        page_h=page_unrot_h,
                        unrot_box=unrot_rect,
                    ):
                        touched_rects.append(unrot_rect)
                    else:
                        covered_rects.append(unrot_rect)

                invisible_char_rects = _collect_overlapping_invisible_chars(
                    page, all_unrot_rects
                )

                if covered_rects:
                    for rect in covered_rects:
                        page.add_redact_annot(
                            rect,
                            text=None,
                            fill=self.settings.fill_color,
                            cross_out=False,
                        )
                    page.apply_redactions(
                        images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                        graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
                    )

                if touched_rects:
                    for rect in touched_rects:
                        page.add_redact_annot(
                            rect,
                            text=None,
                            fill=self.settings.fill_color,
                            cross_out=False,
                        )
                    page.apply_redactions(
                        images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                        graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
                        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
                    )

                if invisible_char_rects:
                    for cr in invisible_char_rects:
                        page.add_redact_annot(cr, text=None, fill=None, cross_out=False)
                    page.apply_redactions(
                        images=pymupdf.PDF_REDACT_IMAGE_NONE,
                        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                        text=invis_text_mode,
                    )

                _redact_page_image_masks(
                    doc,
                    page,
                    boxes=boxes,
                    rotation_deg=page_rotations[page_no],
                    user_unit=uu,
                    protected_masks=protected_masks,
                    claimed_mask_owners=claimed_mask_owners,
                    budget=clone_budget,
                    stats=decouple_stats,
                    max_form_depth=self.settings.max_form_xobject_depth,
                    max_pdf_object_depth=self.settings.max_pdf_object_depth,
                )

                per_page_counts[page_no] = len(boxes)

            # RED-05: role-aware recursive purge of metadata, hidden keys, patterns, trailer
            post_san_stats = sanitize_hidden_data(
                doc, max_pdf_object_depth=self.settings.max_pdf_object_depth
            )
            sanitization_stats = _merge_stats(pre_san_stats, post_san_stats)

            # Check trailer /Prev is cleared before save
            prev_t, _ = doc.xref_get_key(-1, "Prev")
            if prev_t != "null":
                doc.xref_set_key(-1, "Prev", "null")

            # RED-06 / RED-07: write clean non-incremental temp PDF, stream-verify, swap atomically
            out_path.parent.mkdir(parents=True, exist_ok=True)
            temp_out = out_path.with_name(
                f".{out_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
            )
            doc.save(
                str(temp_out),
                garbage=4,
                deflate=True,
                clean=True,
                incremental=False,
            )
            page_count = doc.page_count
            doc.close()
            doc = None

            sha256_hex, size_bytes, eof_count = _stream_hash_and_check_clean_eof(temp_out)
            if eof_count != 1:
                raise RedactionError(
                    "INCREMENTAL_SAVE_LEAK",
                    f"Clean non-incremental PDF save expected 1 structural %%EOF marker, found {eof_count}.",
                    details={"eof_count": eof_count},
                )

            os.replace(temp_out, out_path)
            temp_out = None

            return RedactionReport(
                document_id=plan.document_id,
                revision_id=plan.revision_id,
                revision_no=plan.revision_no,
                engine_version=REDACTION_ENGINE_VERSION,
                output_path=str(out_path),
                output_sha256=sha256_hex,
                output_size_bytes=size_bytes,
                eof_count=eof_count,
                page_count=page_count,
                raw_box_count=plan.raw_box_count,
                applied_box_count=plan.merged_box_count,
                rejected_region_count=plan.rejected_region_count,
                per_page_box_counts=per_page_counts,
                decoupling=asdict(decouple_stats),
                sanitization=asdict(sanitization_stats),
            )
        finally:
            pymupdf.TOOLS.set_small_glyph_heights(prev_small_glyph)
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass
            if temp_out is not None and temp_out.exists():
                temp_out.unlink(missing_ok=True)


def redact_pdf(
    *,
    input_pdf: Union[str, Path],
    output_pdf: Union[str, Path],
    request: RedactionRequest,
    expected_document_id: Optional[str] = None,
    settings: Optional[RedactionSettings] = None,
    report_path: Optional[Union[str, Path]] = None,
) -> RedactionReport:
    """Convenience functional entrypoint wrapping `RedactionEngine.redact`."""
    return RedactionEngine(settings=settings).redact(
        input_pdf=input_pdf,
        output_pdf=output_pdf,
        request=request,
        expected_document_id=expected_document_id,
        report_path=report_path,
    )


def _write_json_atomic(target: Path, payload: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Execute destructive format-preserving PDF redaction (RED-01..07)."
    )
    parser.add_argument("--input", required=True, help="Path to immutable source PDF.")
    parser.add_argument("--output", required=True, help="Path for clean redacted PDF output.")
    parser.add_argument("--plan", required=True, help="Path to RedactionRequest JSON file.")
    parser.add_argument("--report", required=False, help="Optional output path for RedactionReport JSON.")
    parser.add_argument("--expected-document-id", required=False, default=None)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_cli_parser()
    args = parser.parse_args(argv)
    try:
        in_path = Path(args.input)
        out_path = Path(args.output)
        rep_path = Path(args.report) if args.report else None
        validate_redaction_paths(in_path, out_path, report_path=rep_path)

        plan_raw = Path(args.plan).read_text(encoding="utf-8")
        plan_payload = json.loads(plan_raw)
        request = RedactionRequest.model_validate(plan_payload)
        report = redact_pdf(
            input_pdf=in_path,
            output_pdf=out_path,
            request=request,
            expected_document_id=args.expected_document_id,
            report_path=rep_path,
        )
        serialized = json.dumps(report.to_dict(), indent=2)
        if rep_path is not None:
            _write_json_atomic(rep_path, serialized)
        print(serialized)
        return 0
    except RedactionError as exc:
        err_payload = {
            "status": "FAILED",
            "error_code": exc.error_code,
            "message": exc.message,
            "details": exc.details,
        }
        print(json.dumps(err_payload), file=sys.stderr)
        return 2
    except (FileNotFoundError, OSError, json.JSONDecodeError, ValidationError, ValueError) as exc:
        err_payload = {
            "status": "FAILED",
            "error_code": "INVALID_REDACTION_INPUT",
            "message": type(exc).__name__,
        }
        print(json.dumps(err_payload), file=sys.stderr)
        return 2
    except Exception as exc:
        err_payload = {
            "status": "FAILED",
            "error_code": "REDACTION_INTERNAL_ERROR",
            "message": type(exc).__name__,
        }
        print(json.dumps(err_payload), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "REDACTION_ENGINE_VERSION",
    "RedactionEngine",
    "RedactionReport",
    "redact_pdf",
]
