"""VER-02: Independent raster/image, /SMask, and rendered-OCR verification."""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pikepdf
from PIL import Image

from app.contracts.geometry import AffineMatrix2D, VisualRect
from app.verification._logging import suppress_parser_logs
from app.verification.integrity_check import (
    _extract_single_page_spec,
    _resolve_inherited_page_attr,
)
from app.verification.models import (
    CheckResult,
    ExpectedPageSpec,
    RedactionTarget,
    VerificationFinding,
    VerificationStatus,
    sanitize_region_id,
    sha256_text,
)
from app.verification.text_check import _is_valid_target_for_page

CHECK_CODE_VER02 = "VER-02"
_DEFAULT_RENDER_DPI = 150
_DEFAULT_TOOL_TIMEOUT_SECONDS = 30.0
_DEFAULT_OCR_TIMEOUT_SECONDS = 15.0
_DEFAULT_TESSERACT_LANG = "vie+eng"
_MAX_CONTENT_WALK_DEPTH = 32
_MAX_GRAPHICS_STACK_DEPTH = 256
_MAX_FORM_INVOCATIONS_PER_PAGE = 1024
_MAX_IMAGE_PLACEMENTS_PER_PAGE = 4096
_MAX_DECODED_IMAGE_PIXELS_PER_PAGE = 64_000_000
_LOSSY_FILTERS = frozenset({"/DCTDecode", "/JPXDecode"})


@dataclass(frozen=True)
class _ImagePlacement:
    """Single Image XObject invocation with its composed ISO PDF placement CTM."""

    xobj: pikepdf.Stream
    object_path: str
    ctm: AffineMatrix2D


def _resolve_executable(binary: str) -> Optional[str]:
    """Resolve an executable binary name or explicit path without invoking a shell."""
    if not binary or not binary.strip():
        return None
    candidate = Path(binary)
    if candidate.parent != Path("."):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        return None
    return shutil.which(binary)


def _visual_to_iso_matrix(spec: ExpectedPageSpec) -> AffineMatrix2D:
    """Build affine transform from visual top-left CropBox points to ISO PDF user space."""
    if spec.cropbox is None:
        raise ValueError("Resolved page spec is missing effective CropBox.")
    eff_cx0, eff_cy0, eff_cx1, eff_cy1 = spec.cropbox
    inv_u = 1.0 / spec.user_unit
    rot = spec.rotation % 360
    if rot == 0:
        return AffineMatrix2D(inv_u, 0.0, 0.0, -inv_u, eff_cx0, eff_cy1)
    if rot == 90:
        return AffineMatrix2D(0.0, inv_u, inv_u, 0.0, eff_cx0, eff_cy0)
    if rot == 180:
        return AffineMatrix2D(-inv_u, 0.0, 0.0, inv_u, eff_cx1, eff_cy0)
    if rot == 270:
        return AffineMatrix2D(0.0, -inv_u, -inv_u, 0.0, eff_cx1, eff_cy1)
    raise ValueError(f"Unsupported PDF page rotation: {spec.rotation}")


def _is_lossy_image_stream(xobj: pikepdf.Stream) -> bool:
    """Return True if a pikepdf image stream uses a lossy compression filter."""
    raw_filter = xobj.get("/Filter")
    if raw_filter is None:
        return False
    if isinstance(raw_filter, pikepdf.Name):
        return str(raw_filter) in _LOSSY_FILTERS
    if isinstance(raw_filter, pikepdf.Array):
        return any(str(raw_filter[i]) in _LOSSY_FILTERS for i in range(len(raw_filter)))
    return False


def _parse_affine_operands(operands: Sequence[Any]) -> Optional[AffineMatrix2D]:
    """Parse 6 genuine numeric PDF matrix operands [a b c d e f] into AffineMatrix2D."""
    if len(operands) != 6:
        return None
    vals: List[float] = []
    for op in operands:
        if isinstance(op, bool) or not isinstance(op, (int, float, Decimal)):
            return None
        val = float(op)
        if not math.isfinite(val):
            return None
        vals.append(val)
    return AffineMatrix2D(*vals)


def _lookup_xobject(
    resource_chain: Sequence[pikepdf.Dictionary],
    xobj_key: str,
) -> Optional[Any]:
    """Resolve an XObject name across innermost-to-page inherited /Resources dicts."""
    for resources in resource_chain:
        xobjects = resources.get("/XObject")
        if isinstance(xobjects, pikepdf.Dictionary) and xobj_key in xobjects:
            return xobjects[xobj_key]
    return None


def _is_tiling_pattern_stream(obj: Any) -> bool:
    """Return True if a pikepdf stream is a Type 1 tiling /Pattern."""
    if not isinstance(obj, pikepdf.Stream):
        return False
    raw_pt = obj.get("/PatternType")
    if raw_pt is None or isinstance(raw_pt, bool):
        return False
    try:
        return int(raw_pt) == 1
    except (TypeError, ValueError):
        return False


def _stream_declared_pixel_count(xobj: pikepdf.Stream) -> Optional[int]:
    """Return declared Width * Height for a pikepdf image stream, or None if invalid."""
    raw_w: Any = xobj.get("/Width")
    raw_h: Any = xobj.get("/Height")
    if raw_w is None or raw_h is None or isinstance(raw_w, bool) or isinstance(raw_h, bool):
        return None
    try:
        width = int(raw_w)
        height = int(raw_h)
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    return width * height


def _collect_image_placements(
    page: pikepdf.Page,
    *,
    page_number: int,
    max_depth: int = _MAX_CONTENT_WALK_DEPTH,
    max_form_invocations: int = _MAX_FORM_INVOCATIONS_PER_PAGE,
    max_image_placements: int = _MAX_IMAGE_PLACEMENTS_PER_PAGE,
) -> Tuple[List[_ImagePlacement], List[VerificationFinding]]:
    """Trace page and nested Form XObject content streams to collect exact image CTMs.

    Uses strictly numeric/obj-id object paths (never raw PDF resource names) so
    document-controlled strings can never enter VerificationFinding reports.
    Enforces per-page complexity caps (preventing exponential Form DAG DoS) and
    fail-closed scans /Resources/Pattern (/PatternType 1) and /Resources/ExtGState/*/SMask/G
    for embedded raster images.
    """
    placements: List[_ImagePlacement] = []
    errors: List[VerificationFinding] = []
    image_counter = 0
    form_counter = 0
    complexity_exceeded = False
    parsed_stream_cache: Dict[Tuple[int, int], List[Any]] = {}
    scanned_resource_contexts: set[Tuple[Tuple[int, int], Tuple[Tuple[int, int], ...]]] = set()
    reported_indirect_hazards: set[Tuple[str, str]] = set()

    def _record_complexity_exceeded(prefix: str, detail: str) -> None:
        nonlocal complexity_exceeded
        if complexity_exceeded:
            return
        complexity_exceeded = True
        errors.append(
            VerificationFinding(
                check_code=CHECK_CODE_VER02,
                category="CONTENT_STREAM_COMPLEXITY_EXCEEDED",
                page_number=page_number,
                object_path=prefix,
                detail=detail,
            )
        )

    def _parse_stream_cached(stream_owner: Any) -> List[Any]:
        objgen = (
            getattr(stream_owner, "objgen", (0, 0))
            if isinstance(stream_owner, pikepdf.Stream)
            else (0, 0)
        )
        if objgen != (0, 0) and objgen in parsed_stream_cache:
            return parsed_stream_cache[objgen]
        instructions = list(pikepdf.parse_content_stream(stream_owner))
        if objgen != (0, 0):
            parsed_stream_cache[objgen] = instructions
        return instructions

    def _stream_contains_image_reference(
        stream_owner: pikepdf.Stream,
        resource_chain: Tuple[pikepdf.Dictionary, ...],
        *,
        prefix: str,
        hazard_category: str,
        hazard_detail: str,
        depth: int,
        active_streams: frozenset[Tuple[int, int]],
    ) -> bool:
        nonlocal form_counter
        if complexity_exceeded:
            return False
        if depth > max_depth:
            errors.append(
                VerificationFinding(
                    check_code=CHECK_CODE_VER02,
                    category="CONTENT_STREAM_DEPTH_EXCEEDED",
                    page_number=page_number,
                    object_path=prefix,
                    detail="Nested resource stream recursion depth exceeded safety limit.",
                )
            )
            return False

        own_resources = stream_owner.get("/Resources")
        next_chain = (
            (own_resources, *resource_chain)
            if isinstance(own_resources, pikepdf.Dictionary)
            else resource_chain
        )

        # Direct check: if the pattern/SMask group's own /Resources/XObject declares
        # any /Image XObject, fail closed immediately.
        if isinstance(own_resources, pikepdf.Dictionary):
            own_xobjs = own_resources.get("/XObject")
            if isinstance(own_xobjs, pikepdf.Dictionary):
                for xkey in own_xobjs.keys():
                    candidate = own_xobjs.get(xkey)
                    if (
                        isinstance(candidate, pikepdf.Stream)
                        and str(candidate.get("/Subtype") or "") == "/Image"
                    ):
                        dedup_key = (hazard_category, prefix)
                        if dedup_key not in reported_indirect_hazards:
                            reported_indirect_hazards.add(dedup_key)
                            errors.append(
                                VerificationFinding(
                                    check_code=CHECK_CODE_VER02,
                                    category=hazard_category,
                                    page_number=page_number,
                                    object_path=prefix,
                                    detail=hazard_detail,
                                )
                            )
                        return True

        try:
            instructions = _parse_stream_cached(stream_owner)
        except Exception as exc:
            errors.append(
                VerificationFinding(
                    check_code=CHECK_CODE_VER02,
                    category="CONTENT_STREAM_PARSE_ERROR",
                    page_number=page_number,
                    object_path=prefix,
                    detail=f"Failed to parse nested resource content stream ({type(exc).__name__}).",
                )
            )
            return False

        for inst in instructions:
            if complexity_exceeded:
                return False
            op = str(inst.operator)
            operands = inst.operands
            if op == "INLINE IMAGE":
                dedup_key = (hazard_category, prefix)
                if dedup_key not in reported_indirect_hazards:
                    reported_indirect_hazards.add(dedup_key)
                    errors.append(
                        VerificationFinding(
                            check_code=CHECK_CODE_VER02,
                            category=hazard_category,
                            page_number=page_number,
                            object_path=prefix,
                            detail=hazard_detail,
                        )
                    )
                return True
            if op == "Do":
                if len(operands) != 1 or not isinstance(operands[0], pikepdf.Name):
                    continue
                target_xobj = _lookup_xobject(next_chain, str(operands[0]))
                if not isinstance(target_xobj, pikepdf.Stream):
                    continue
                subtype = str(target_xobj.get("/Subtype") or "")
                if subtype == "/Image":
                    dedup_key = (hazard_category, prefix)
                    if dedup_key not in reported_indirect_hazards:
                        reported_indirect_hazards.add(dedup_key)
                        errors.append(
                            VerificationFinding(
                                check_code=CHECK_CODE_VER02,
                                category=hazard_category,
                                page_number=page_number,
                                object_path=prefix,
                                detail=hazard_detail,
                            )
                        )
                    return True
                if subtype == "/Form":
                    t_objgen = getattr(target_xobj, "objgen", (0, 0))
                    if t_objgen != (0, 0) and t_objgen in active_streams:
                        continue
                    form_counter += 1
                    if form_counter > max_form_invocations:
                        _record_complexity_exceeded(
                            prefix,
                            f"Form XObject invocation count exceeded per-page safety limit ({max_form_invocations}).",
                        )
                        return False
                    next_active = active_streams | ({t_objgen} if t_objgen != (0, 0) else set())
                    if _stream_contains_image_reference(
                        target_xobj,
                        next_chain,
                        prefix=prefix,
                        hazard_category=hazard_category,
                        hazard_detail=hazard_detail,
                        depth=depth + 1,
                        active_streams=next_active,
                    ):
                        return True

        if isinstance(own_resources, pikepdf.Dictionary):
            _scan_resources_for_indirect_images(
                own_resources,
                next_chain,
                prefix=prefix,
                depth=depth + 1,
                active_streams=active_streams,
            )
        return False

    def _scan_resources_for_indirect_images(
        resources: pikepdf.Dictionary,
        resource_chain: Tuple[pikepdf.Dictionary, ...],
        *,
        prefix: str,
        depth: int,
        active_streams: frozenset[Tuple[int, int]],
    ) -> None:
        nonlocal form_counter
        if complexity_exceeded:
            return
        res_objgen = getattr(resources, "objgen", (0, 0))
        if res_objgen != (0, 0):
            chain_key = tuple(getattr(res, "objgen", (0, 0)) for res in resource_chain)
            res_key = (res_objgen, chain_key)
            if res_key in scanned_resource_contexts:
                return
            scanned_resource_contexts.add(res_key)

        patterns = resources.get("/Pattern")
        if isinstance(patterns, pikepdf.Dictionary):
            for pat_idx, pat_key in enumerate(patterns.keys(), start=1):
                if complexity_exceeded:
                    return
                pat_obj = patterns.get(pat_key)
                if not isinstance(pat_obj, pikepdf.Stream) or not _is_tiling_pattern_stream(pat_obj):
                    continue
                p_objgen = getattr(pat_obj, "objgen", (0, 0))
                if p_objgen != (0, 0) and p_objgen in active_streams:
                    continue
                form_counter += 1
                if form_counter > max_form_invocations:
                    _record_complexity_exceeded(
                        f"{prefix}/Pattern[{pat_idx}]",
                        f"Resource stream invocation count exceeded per-page safety limit ({max_form_invocations}).",
                    )
                    return
                next_active = active_streams | ({p_objgen} if p_objgen != (0, 0) else set())
                _stream_contains_image_reference(
                    pat_obj,
                    resource_chain,
                    prefix=f"{prefix}/Pattern[{pat_idx}]",
                    hazard_category="UNSUPPORTED_PATTERN_IMAGE",
                    hazard_detail=(
                        "Tiling /Pattern stream references a raster image that cannot "
                        "be safely verified via direct XObject CTM projection."
                    ),
                    depth=depth + 1,
                    active_streams=next_active,
                )

        ext_gstates = resources.get("/ExtGState")
        if isinstance(ext_gstates, pikepdf.Dictionary):
            for gs_idx, gs_key in enumerate(ext_gstates.keys(), start=1):
                if complexity_exceeded:
                    return
                gs_obj = ext_gstates.get(gs_key)
                if not isinstance(gs_obj, pikepdf.Dictionary):
                    continue
                smask_obj = gs_obj.get("/SMask")
                if not isinstance(smask_obj, pikepdf.Dictionary):
                    continue
                group_stream = smask_obj.get("/G")
                if group_stream is None:
                    continue
                if not isinstance(group_stream, pikepdf.Stream):
                    errors.append(
                        VerificationFinding(
                            check_code=CHECK_CODE_VER02,
                            category="INVALID_EXTGSTATE_SMASK",
                            page_number=page_number,
                            object_path=f"{prefix}/ExtGState[{gs_idx}]/SMask/G",
                            detail="ExtGState /SMask /G entry is not a valid Form XObject stream.",
                        )
                    )
                    continue
                if str(group_stream.get("/Subtype") or "") == "/Image":
                    smask_path = f"{prefix}/ExtGState[{gs_idx}]/SMask/G"
                    dedup_key = ("UNSUPPORTED_EXTGSTATE_SMASK_IMAGE", smask_path)
                    if dedup_key not in reported_indirect_hazards:
                        reported_indirect_hazards.add(dedup_key)
                        errors.append(
                            VerificationFinding(
                                check_code=CHECK_CODE_VER02,
                                category="UNSUPPORTED_EXTGSTATE_SMASK_IMAGE",
                                page_number=page_number,
                                object_path=smask_path,
                                detail=(
                                    "ExtGState /SMask /G directly references a raster image "
                                    "that cannot be safely verified via XObject CTM projection."
                                ),
                            )
                        )
                    continue
                g_objgen = getattr(group_stream, "objgen", (0, 0))
                if g_objgen != (0, 0) and g_objgen in active_streams:
                    continue
                form_counter += 1
                if form_counter > max_form_invocations:
                    _record_complexity_exceeded(
                        f"{prefix}/ExtGState[{gs_idx}]/SMask/G",
                        f"Resource stream invocation count exceeded per-page safety limit ({max_form_invocations}).",
                    )
                    return
                next_active = active_streams | ({g_objgen} if g_objgen != (0, 0) else set())
                _stream_contains_image_reference(
                    group_stream,
                    resource_chain,
                    prefix=f"{prefix}/ExtGState[{gs_idx}]/SMask/G",
                    hazard_category="UNSUPPORTED_EXTGSTATE_SMASK_IMAGE",
                    hazard_detail=(
                        "ExtGState /SMask /G group references a raster image that cannot "
                        "be safely verified via direct XObject CTM projection."
                    ),
                    depth=depth + 1,
                    active_streams=next_active,
                )

    def _walk_stream(
        stream_owner: Any,
        resource_chain: Tuple[pikepdf.Dictionary, ...],
        initial_ctm: AffineMatrix2D,
        prefix: str,
        depth: int,
        active_forms: frozenset[Tuple[int, int]],
        *,
        scan_top_resources: bool = True,
    ) -> None:
        nonlocal image_counter, form_counter
        if complexity_exceeded:
            return
        if depth > max_depth:
            errors.append(
                VerificationFinding(
                    check_code=CHECK_CODE_VER02,
                    category="CONTENT_STREAM_DEPTH_EXCEEDED",
                    page_number=page_number,
                    object_path=prefix,
                    detail="Nested Form XObject recursion depth exceeded safety limit.",
                )
            )
            return

        if scan_top_resources and resource_chain:
            _scan_resources_for_indirect_images(
                resource_chain[0],
                resource_chain,
                prefix=prefix,
                depth=depth,
                active_streams=active_forms,
            )
            if complexity_exceeded:
                return

        try:
            instructions = _parse_stream_cached(stream_owner)
        except Exception as exc:
            errors.append(
                VerificationFinding(
                    check_code=CHECK_CODE_VER02,
                    category="CONTENT_STREAM_PARSE_ERROR",
                    page_number=page_number,
                    object_path=prefix,
                    detail=f"Failed to parse PDF content stream ({type(exc).__name__}).",
                )
            )
            return

        ctm = initial_ctm
        stack: List[AffineMatrix2D] = []

        for inst in instructions:
            if complexity_exceeded:
                return
            operands = inst.operands
            op = str(inst.operator)
            if op == "q":
                if len(stack) >= _MAX_GRAPHICS_STACK_DEPTH:
                    errors.append(
                        VerificationFinding(
                            check_code=CHECK_CODE_VER02,
                            category="GRAPHICS_STACK_OVERFLOW",
                            page_number=page_number,
                            object_path=prefix,
                            detail="PDF graphics state stack depth exceeded safety limit.",
                        )
                    )
                    return
                stack.append(ctm)
            elif op == "Q":
                if stack:
                    ctm = stack.pop()
            elif op == "cm":
                mat = _parse_affine_operands([operands[i] for i in range(len(operands))])
                if mat is None:
                    errors.append(
                        VerificationFinding(
                            check_code=CHECK_CODE_VER02,
                            category="INVALID_CTM_OPERANDS",
                            page_number=page_number,
                            object_path=prefix,
                            detail="Encountered malformed cm matrix operands in content stream.",
                        )
                    )
                    return
                # ISO 32000-1 §8.3.4: cm pre-multiplies the current CTM (row-vector convention).
                ctm = mat @ ctm
            elif op == "INLINE IMAGE":
                image_counter += 1
                errors.append(
                    VerificationFinding(
                        check_code=CHECK_CODE_VER02,
                        category="UNSUPPORTED_INLINE_IMAGE",
                        page_number=page_number,
                        object_path=f"{prefix}/InlineImage[{image_counter}]",
                        detail="Inline PDF image cannot be safely verified via XObject inspection.",
                    )
                )
            elif op == "Do":
                if len(operands) != 1 or not isinstance(operands[0], pikepdf.Name):
                    errors.append(
                        VerificationFinding(
                            check_code=CHECK_CODE_VER02,
                            category="INVALID_DO_OPERANDS",
                            page_number=page_number,
                            object_path=prefix,
                            detail="Encountered malformed Do operator operands in content stream.",
                        )
                    )
                    continue
                xobj_key = str(operands[0])
                xobj = _lookup_xobject(resource_chain, xobj_key)
                if not isinstance(xobj, pikepdf.Stream):
                    errors.append(
                        VerificationFinding(
                            check_code=CHECK_CODE_VER02,
                            category="UNRESOLVED_XOBJECT_REFERENCE",
                            page_number=page_number,
                            object_path=prefix,
                            detail="Do operator referenced an XObject that could not be resolved.",
                        )
                    )
                    continue
                subtype = str(xobj.get("/Subtype") or "")
                if subtype == "/Image":
                    if len(placements) >= max_image_placements:
                        _record_complexity_exceeded(
                            prefix,
                            f"Image XObject placement count exceeded per-page safety limit ({max_image_placements}).",
                        )
                        return
                    image_counter += 1
                    objgen = getattr(xobj, "objgen", (0, 0))
                    suffix = (
                        f"Image[{image_counter}:obj{objgen[0]}]"
                        if objgen[0] > 0
                        else f"Image[{image_counter}]"
                    )
                    placements.append(
                        _ImagePlacement(
                            xobj=xobj,
                            object_path=f"{prefix}/{suffix}",
                            ctm=ctm,
                        )
                    )
                elif subtype == "/Form":
                    objgen = getattr(xobj, "objgen", (0, 0))
                    if objgen != (0, 0) and objgen in active_forms:
                        continue
                    form_counter += 1
                    if form_counter > max_form_invocations:
                        _record_complexity_exceeded(
                            prefix,
                            f"Nested Form XObject invocation count exceeded per-page safety limit ({max_form_invocations}).",
                        )
                        return
                    form_ctm = ctm
                    raw_matrix = xobj.get("/Matrix")
                    if raw_matrix is not None:
                        if isinstance(raw_matrix, pikepdf.Array):
                            mat_items = [raw_matrix[i] for i in range(len(raw_matrix))]
                        else:
                            mat_items = []
                        form_mat = _parse_affine_operands(mat_items)
                        if form_mat is None:
                            errors.append(
                                VerificationFinding(
                                    check_code=CHECK_CODE_VER02,
                                    category="INVALID_FORM_MATRIX",
                                    page_number=page_number,
                                    object_path=f"{prefix}/Form[{form_counter}]",
                                    detail="Form XObject contains malformed /Matrix.",
                                )
                            )
                            continue
                        form_ctm = form_mat @ ctm
                    form_resources = xobj.get("/Resources")
                    if isinstance(form_resources, pikepdf.Dictionary):
                        next_chain: Tuple[pikepdf.Dictionary, ...] = (
                            form_resources,
                            *resource_chain,
                        )
                        has_own_resources = True
                    else:
                        next_chain = resource_chain
                        has_own_resources = False
                    next_active = active_forms | ({objgen} if objgen != (0, 0) else set())
                    _walk_stream(
                        xobj,
                        next_chain,
                        form_ctm,
                        f"{prefix}/Form[{form_counter}]",
                        depth + 1,
                        next_active,
                        scan_top_resources=has_own_resources,
                    )
                    if complexity_exceeded:
                        return

    page_resources = _resolve_inherited_page_attr(page.obj, "/Resources")
    initial_chain: Tuple[pikepdf.Dictionary, ...] = (
        (page_resources,) if isinstance(page_resources, pikepdf.Dictionary) else ()
    )
    _walk_stream(
        page,
        initial_chain,
        AffineMatrix2D.identity(),
        f"Page[{page_number}]",
        0,
        frozenset(),
    )
    return placements, errors


def _extract_projected_raw_pixels(
    pil_img: Image.Image,
    *,
    target_rect: VisualRect,
    vis_to_iso: AffineMatrix2D,
    ctm: AffineMatrix2D,
    inset_px: int,
) -> Optional[np.ndarray]:
    """Project target_rect through inverse placement CTM into raw image pixels.

    Handles arbitrary 2D affine CTMs (translation, scale, flips, 90/180/270 rotation,
    arbitrary-angle rotation, and shear). Returns a 2D array of shape (N, C) containing
    the selected raw pixel samples, or None if target does not overlap the image.
    Raises ValueError if the placement CTM is singular (fail-closed).
    """
    w, h = pil_img.size
    if w <= 0 or h <= 0:
        return None

    inv_ctm = ctm.inverse()
    vis_to_unit = vis_to_iso @ inv_ctm
    unit_to_vis = vis_to_unit.inverse()

    # Fast bounding-box reject in visual space.
    img_vis_x0, img_vis_y0, img_vis_x1, img_vis_y1 = unit_to_vis.apply_rect((0.0, 0.0, 1.0, 1.0))
    if (
        img_vis_x1 <= target_rect.x0
        or img_vis_x0 >= target_rect.x1
        or img_vis_y1 <= target_rect.y0
        or img_vis_y0 >= target_rect.y1
    ):
        return None

    # Map target corners into image unit space [0, 1]^2, then pixel space [0, w] x [0, h].
    corners_vis = [
        (target_rect.x0, target_rect.y0),
        (target_rect.x1, target_rect.y0),
        (target_rect.x1, target_rect.y1),
        (target_rect.x0, target_rect.y1),
    ]
    unit_pts = vis_to_unit.apply_quad(corners_vis)
    px_xs = [u * w for u, _ in unit_pts]
    px_ys = [(1.0 - v) * h for _, v in unit_pts]

    raw_x0 = max(0, int(math.floor(min(px_xs))))
    raw_x1 = min(w, int(math.ceil(max(px_xs))))
    raw_y0 = max(0, int(math.floor(min(px_ys))))
    raw_y1 = min(h, int(math.ceil(max(px_ys))))
    if raw_x1 <= raw_x0 or raw_y1 <= raw_y0:
        return None

    # Crop tight pixel bounding box and preserve alpha/grayscale/CMYK channels
    # so RGBA/LA alpha silhouettes and 1-bit /Mask images are fully inspected.
    cropped = pil_img.crop((raw_x0, raw_y0, raw_x1, raw_y1))
    if "transparency" in pil_img.info and "transparency" not in cropped.info:
        cropped.info["transparency"] = pil_img.info["transparency"]
    if cropped.mode in ("L", "LA", "RGB", "RGBA", "CMYK"):
        converted = cropped
    elif cropped.mode == "1":
        converted = cropped.convert("L")
    elif (
        "A" in cropped.mode
        or "a" in cropped.mode
        or "transparency" in cropped.info
    ):
        converted = cropped.convert("RGBA")
    else:
        converted = cropped.convert("RGB")
    try:
        arr = np.asarray(converted, dtype=np.uint8)
    finally:
        if converted is not cropped:
            converted.close()
        cropped.close()
    if arr.ndim == 2:
        arr = arr[:, :, np.newaxis]
    bh, bw, channels = arr.shape

    # Project every pixel center in the tight crop back to visual space so oblique
    # rotations and shear only sample pixels genuinely inside target_rect.
    xs = (np.arange(raw_x0, raw_x1, dtype=np.float64) + 0.5) / float(w)
    ys = 1.0 - ((np.arange(raw_y0, raw_y1, dtype=np.float64) + 0.5) / float(h))
    uu, vv = np.meshgrid(xs, ys)

    vx = unit_to_vis.a * uu + unit_to_vis.c * vv + unit_to_vis.e
    vy = unit_to_vis.b * uu + unit_to_vis.d * vv + unit_to_vis.f

    # Shrink target_rect slightly by inset_px mapped into visual points when large enough
    # to avoid sub-pixel resampling/JPEG edge ringing along the exact target perimeter.
    px_scale_x = math.hypot(unit_to_vis.a / float(w), unit_to_vis.b / float(w))
    px_scale_y = math.hypot(unit_to_vis.c / float(h), unit_to_vis.d / float(h))
    margin_pt = float(inset_px) * max(px_scale_x, px_scale_y)
    if (
        inset_px > 0
        and target_rect.width > 2.5 * margin_pt
        and target_rect.height > 2.5 * margin_pt
        and bw > 2 * inset_px + 1
        and bh > 2 * inset_px + 1
    ):
        tx0 = target_rect.x0 + margin_pt
        ty0 = target_rect.y0 + margin_pt
        tx1 = target_rect.x1 - margin_pt
        ty1 = target_rect.y1 - margin_pt
    else:
        tx0, ty0, tx1, ty1 = target_rect.x0, target_rect.y0, target_rect.x1, target_rect.y1

    mask = (vx >= tx0) & (vx <= tx1) & (vy >= ty0) & (vy <= ty1)
    if not np.any(mask):
        # Fallback to un-inset boundary if inset excluded every pixel center on a thin strip.
        mask = (
            (vx >= target_rect.x0)
            & (vx <= target_rect.x1)
            & (vy >= target_rect.y0)
            & (vy <= target_rect.y1)
        )
    if not np.any(mask):
        return None
    return arr[mask].reshape(-1, channels)


def _measure_samples_variation(samples: np.ndarray) -> Tuple[int, float]:
    """Return (max_channel_ptp, max_channel_std) over an (N, C) uint8 pixel array."""
    if samples.size == 0:
        return (0, 0.0)
    max_ptp = 0
    max_std = 0.0
    for ch in range(samples.shape[1]):
        col = samples[:, ch]
        ch_ptp = int(col.max()) - int(col.min())
        ch_std = float(np.std(col))
        if ch_ptp > max_ptp:
            max_ptp = ch_ptp
        if ch_std > max_std:
            max_std = ch_std
    return (max_ptp, max_std)


def _measure_patch_variation(
    patch: np.ndarray,
    *,
    inset_px: int = 0,
) -> Tuple[int, float]:
    """Return (max_channel_ptp, max_channel_std) over the interior of a 2D/3D uint8 patch."""
    if patch.size == 0:
        return (0, 0.0)
    h, w = patch.shape[:2]
    eff_inset = inset_px
    if eff_inset > 0 and (h <= 2 * eff_inset + 1 or w <= 2 * eff_inset + 1):
        eff_inset = 0
    region = patch[eff_inset : h - eff_inset, eff_inset : w - eff_inset] if eff_inset > 0 else patch
    if region.ndim == 2:
        return _measure_samples_variation(region.reshape(-1, 1))
    return _measure_samples_variation(region.reshape(-1, region.shape[2]))


def _is_raw_samples_non_uniform(samples: np.ndarray, *, lossy: bool) -> Tuple[bool, int, float]:
    """Check whether raw image samples inside a redacted target are non-uniform.

    - Lossless streams (/FlateDecode, raw): require strictly uniform interior pixels
      (ptp == 0) so low-contrast steganographic/recoverable text (e.g., 252 vs 255) fails.
    - Lossy streams (/DCTDecode, /JPXDecode): allow bounded 8x8 DCT ringing on a solid
      redaction fill (ptp <= 20 and std <= 6.0) while catching unredacted text/imagery.
    """
    ptp, std = _measure_samples_variation(samples)
    if not lossy:
        return (ptp > 0, ptp, std)
    return (ptp > 20 or std > 6.0, ptp, std)


def _decode_pikepdf_image(xobj: pikepdf.Stream) -> Image.Image:
    """Decode a pikepdf Image XObject stream into a PIL Image."""
    pdf_img = pikepdf.PdfImage(xobj)
    return pdf_img.as_pil_image()


def _render_page_png_with_pdftoppm(
    pdf_path: Path,
    *,
    page_number: int,
    out_dir: Path,
    pdftoppm_exec: str,
    dpi: int,
    timeout_seconds: float,
) -> Path:
    """Render a single PDF page CropBox to PNG via pdftoppm (-singlefile)."""
    prefix = out_dir / f"page_{page_number}"
    cmd = [
        pdftoppm_exec,
        "-png",
        "-r",
        str(dpi),
        "-f",
        str(page_number),
        "-l",
        str(page_number),
        "-cropbox",
        "-singlefile",
        str(pdf_path),
        str(prefix),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"pdftoppm exited with code {proc.returncode}")
    out_path = out_dir / f"page_{page_number}.png"
    if not out_path.is_file():
        raise RuntimeError("pdftoppm produced no PNG output file.")
    return out_path


def _run_tesseract_on_crop(
    crop_img: Image.Image,
    *,
    work_dir: Path,
    crop_name: str,
    tesseract_exec: str,
    tesseract_lang: str,
    timeout_seconds: float,
) -> str:
    """Run tesseract OCR on an upscaled, white-padded crop image."""
    gray = crop_img.convert("L")
    resized: Optional[Image.Image] = None
    canvas: Optional[Image.Image] = None
    crop_path = work_dir / f"{crop_name}.png"
    try:
        w, h = gray.size
        scale = 2 if min(w, h) < 120 else 1
        src = gray
        if scale > 1:
            resized = gray.resize((max(1, w * scale), max(1, h * scale)), Image.Resampling.BICUBIC)
            src = resized
        pad = 16
        canvas = Image.new("L", (src.width + 2 * pad, src.height + 2 * pad), color=255)
        canvas.paste(src, (pad, pad))
        canvas.save(crop_path, format="PNG")

        proc = subprocess.run(
            [
                tesseract_exec,
                str(crop_path),
                "stdout",
                "-l",
                tesseract_lang,
                "--psm",
                "6",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"tesseract exited with code {proc.returncode}")
        return proc.stdout or ""
    finally:
        if canvas is not None:
            canvas.close()
        if resized is not None:
            resized.close()
        gray.close()
        crop_path.unlink(missing_ok=True)


def verify_image_redaction(
    pdf_path: Union[str, Path],
    targets: Sequence[RedactionTarget],
    *,
    pdftoppm_binary: str = "pdftoppm",
    tesseract_binary: str = "tesseract",
    tesseract_lang: str = _DEFAULT_TESSERACT_LANG,
    render_dpi: int = _DEFAULT_RENDER_DPI,
    tool_timeout_seconds: float = _DEFAULT_TOOL_TIMEOUT_SECONDS,
    ocr_timeout_seconds: float = _DEFAULT_OCR_TIMEOUT_SECONDS,
    run_rendered_ocr: bool = True,
    max_form_invocations: int = _MAX_FORM_INVOCATIONS_PER_PAGE,
    max_image_placements: int = _MAX_IMAGE_PLACEMENTS_PER_PAGE,
    max_decoded_pixels_per_page: int = _MAX_DECODED_IMAGE_PIXELS_PER_PAGE,
) -> CheckResult:
    """Verify raster Image XObjects, /SMask, explicit /Mask, and rendered target crops (VER-02).

    Two-tier independent verification (pikepdf + Pillow/numpy + pdftoppm/tesseract):
    1. Traces exact PDF CTM placements (including nested Form XObjects, rotations, flips,
       and shear) and inverse-projects target boxes into raw Image XObject, /SMask, and
       explicit /Mask pixels (preserving RGBA/LA alpha channels) — defeats fake black
       overlays and low-contrast residual raster data.
    2. Renders pages with pdftoppm (-cropbox -singlefile) and runs tesseract OCR / visual
       residue checks on non-uniform target crops to catch vector-outlined or invisible-layer leaks.

    Fails closed (INCONCLUSIVE) on missing tools, singular CTM, inline images, tiling-pattern
    or ExtGState /SMask /G images, complexity/pixel budget overflow, or decode errors.
    Never logs or emits raw OCR text or PDF resource names (only hashes and counts).
    """
    if render_dpi <= 0:
        raise ValueError("render_dpi must be a positive integer.")
    if not math.isfinite(tool_timeout_seconds) or tool_timeout_seconds <= 0.0:
        raise ValueError("tool_timeout_seconds must be a positive finite float.")
    if not math.isfinite(ocr_timeout_seconds) or ocr_timeout_seconds <= 0.0:
        raise ValueError("ocr_timeout_seconds must be a positive finite float.")
    if max_form_invocations < 1:
        raise ValueError("max_form_invocations must be >= 1.")
    if max_image_placements < 1:
        raise ValueError("max_image_placements must be >= 1.")
    if max_decoded_pixels_per_page < 1:
        raise ValueError("max_decoded_pixels_per_page must be >= 1.")

    path = Path(pdf_path)
    if not path.is_file():
        return CheckResult(
            check_code=CHECK_CODE_VER02,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[
                VerificationFinding(
                    check_code=CHECK_CODE_VER02,
                    category="PDF_READ_ERROR",
                    object_path="Document",
                    detail="Target PDF file does not exist or is not a regular file.",
                )
            ],
            metadata={
                "error_type": "FileNotFoundError",
                "targets_checked": len(targets),
            },
        )

    pdftoppm_exec: Optional[str] = None
    tesseract_exec: Optional[str] = None
    if run_rendered_ocr and targets:
        pdftoppm_exec = _resolve_executable(pdftoppm_binary)
        tesseract_exec = _resolve_executable(tesseract_binary)
        missing_tools: List[str] = []
        if pdftoppm_exec is None:
            missing_tools.append("pdftoppm")
        if tesseract_exec is None:
            missing_tools.append("tesseract")
        if missing_tools:
            return CheckResult(
                check_code=CHECK_CODE_VER02,
                status="INCONCLUSIVE",
                leak_count=0,
                findings=[
                    VerificationFinding(
                        check_code=CHECK_CODE_VER02,
                        category="VER02_TOOL_UNAVAILABLE",
                        object_path="System",
                        detail=(
                            f"Required VER-02 verification tool(s) unavailable: "
                            f"{', '.join(missing_tools)}."
                        ),
                    )
                ],
                metadata={
                    "missing_tools": missing_tools,
                    "targets_checked": len(targets),
                },
            )

    hard_findings: List[VerificationFinding] = []
    inconclusive_findings: List[VerificationFinding] = []
    total_pages = 0
    pages_checked = 0
    raw_images_checked = 0
    smasks_checked = 0
    masks_checked = 0
    rendered_crops_checked = 0
    ocr_runs = 0
    error_type: Optional[str] = None

    try:
        with suppress_parser_logs():
            with (
                pikepdf.open(str(path)) as pike_pdf,
                tempfile.TemporaryDirectory(prefix="ver02_") as tmp_dir_str,
            ):
                tmp_dir = Path(tmp_dir_str)
                total_pages = len(pike_pdf.pages)
                if total_pages == 0:
                    return CheckResult(
                        check_code=CHECK_CODE_VER02,
                        status="FAIL",
                        leak_count=1,
                        findings=[
                            VerificationFinding(
                                check_code=CHECK_CODE_VER02,
                                category="EMPTY_PDF",
                                object_path="Document",
                                detail="PDF contains zero pages.",
                            )
                        ],
                        metadata={
                            "pages_total": 0,
                            "pages_checked": 0,
                            "targets_checked": len(targets),
                        },
                    )

                targets_by_page: Dict[int, List[RedactionTarget]] = defaultdict(list)
                for target in targets:
                    targets_by_page[target.page_number].append(target)

                for page_number in sorted(targets_by_page):
                    page_targets = targets_by_page[page_number]
                    if page_number < 1 or page_number > total_pages:
                        for target in page_targets:
                            hard_findings.append(
                                VerificationFinding(
                                    check_code=CHECK_CODE_VER02,
                                    category="TARGET_PAGE_OUT_OF_RANGE",
                                    page_number=target.page_number,
                                    region_id=sanitize_region_id(target.region_id),
                                    object_path=f"Page[{target.page_number}]",
                                    detail=(
                                        f"Target page {target.page_number} is out of range "
                                        f"for {total_pages}-page PDF."
                                    ),
                                )
                            )
                        continue

                    try:
                        pike_page = pike_pdf.pages[page_number - 1]
                        page_spec = _extract_single_page_spec(pike_page, page_number)
                        vis_to_iso = _visual_to_iso_matrix(page_spec)
                    except Exception as page_exc:
                        inconclusive_findings.append(
                            VerificationFinding(
                                check_code=CHECK_CODE_VER02,
                                category="PAGE_PARSE_ERROR",
                                page_number=page_number,
                                object_path=f"Page[{page_number}]",
                                detail=(
                                    f"Failed to resolve geometry for page {page_number} "
                                    f"({type(page_exc).__name__})."
                                ),
                            )
                        )
                        continue

                    pages_checked += 1

                    valid_targets: List[RedactionTarget] = []
                    for target in page_targets:
                        if not _is_valid_target_for_page(
                            target.rect,
                            visual_width=page_spec.visual_width,
                            visual_height=page_spec.visual_height,
                        ):
                            hard_findings.append(
                                VerificationFinding(
                                    check_code=CHECK_CODE_VER02,
                                    category="INVALID_TARGET_REGION",
                                    page_number=page_number,
                                    region_id=sanitize_region_id(target.region_id),
                                    object_path=f"Page[{page_number}]/Target",
                                    detail=(
                                        "Target redaction rectangle is zero-area, non-finite, "
                                        "or outside visual page bounds."
                                    ),
                                )
                            )
                        else:
                            valid_targets.append(target)

                    if not valid_targets:
                        continue

                    # Tier 1: Exact inverse-CTM raw Image XObject, /SMask & explicit /Mask inspection.
                    placements, stream_errors = _collect_image_placements(
                        pike_page,
                        page_number=page_number,
                        max_form_invocations=max_form_invocations,
                        max_image_placements=max_image_placements,
                    )
                    inconclusive_findings.extend(stream_errors)

                    decoded_cache: Dict[
                        Tuple[int, int],
                        Tuple[
                            Image.Image,
                            bool,
                            Optional[Image.Image],
                            Optional[bool],
                            Optional[Image.Image],
                            Optional[bool],
                        ],
                    ] = {}
                    decoded_pixels_page = 0

                    def _decode_stream_bounded(
                        stream: pikepdf.Stream,
                        *,
                        obj_path: str,
                    ) -> Optional[Image.Image]:
                        nonlocal decoded_pixels_page
                        declared_px = _stream_declared_pixel_count(stream)
                        if (
                            declared_px is not None
                            and decoded_pixels_page + declared_px > max_decoded_pixels_per_page
                        ):
                            inconclusive_findings.append(
                                VerificationFinding(
                                    check_code=CHECK_CODE_VER02,
                                    category="IMAGE_PIXEL_BUDGET_EXCEEDED",
                                    page_number=page_number,
                                    object_path=obj_path,
                                    detail=(
                                        "Decoded raster image pixel count exceeded per-page "
                                        "memory safety budget."
                                    ),
                                )
                            )
                            return None
                        decoded = _decode_pikepdf_image(stream)
                        actual_px = max(0, decoded.width) * max(0, decoded.height)
                        if decoded_pixels_page + actual_px > max_decoded_pixels_per_page:
                            decoded.close()
                            inconclusive_findings.append(
                                VerificationFinding(
                                    check_code=CHECK_CODE_VER02,
                                    category="IMAGE_PIXEL_BUDGET_EXCEEDED",
                                    page_number=page_number,
                                    object_path=obj_path,
                                    detail=(
                                        "Decoded raster image pixel count exceeded per-page "
                                        "memory safety budget."
                                    ),
                                )
                            )
                            return None
                        decoded_pixels_page += actual_px
                        return decoded

                    try:
                        for placement in placements:
                            try:
                                inv_ctm_check = placement.ctm.inverse()
                                _ = inv_ctm_check
                            except ValueError:
                                inconclusive_findings.append(
                                    VerificationFinding(
                                        check_code=CHECK_CODE_VER02,
                                        category="IMAGE_GEOMETRY_ERROR",
                                        page_number=page_number,
                                        object_path=placement.object_path,
                                        detail=(
                                            "Image placement CTM is singular and cannot be inverted."
                                        ),
                                    )
                                )
                                continue

                            xobj_objgen = getattr(placement.xobj, "objgen", (0, 0))
                            cache_key: Tuple[int, int] = (
                                xobj_objgen
                                if xobj_objgen != (0, 0)
                                else (0, id(placement.xobj))
                            )
                            if cache_key not in decoded_cache:
                                base_pil: Optional[Image.Image] = None
                                smask_pil: Optional[Image.Image] = None
                                mask_pil: Optional[Image.Image] = None
                                try:
                                    base_pil = _decode_stream_bounded(
                                        placement.xobj,
                                        obj_path=placement.object_path,
                                    )
                                    if base_pil is None:
                                        continue
                                    base_lossy = _is_lossy_image_stream(placement.xobj)

                                    smask_lossy: Optional[bool] = None
                                    raw_smask = placement.xobj.get("/SMask")
                                    if isinstance(raw_smask, pikepdf.Stream):
                                        smask_pil = _decode_stream_bounded(
                                            raw_smask,
                                            obj_path=f"{placement.object_path}/SMask",
                                        )
                                        if smask_pil is None:
                                            base_pil.close()
                                            continue
                                        smask_lossy = _is_lossy_image_stream(raw_smask)

                                    mask_lossy: Optional[bool] = None
                                    raw_mask = placement.xobj.get("/Mask")
                                    if isinstance(raw_mask, pikepdf.Stream):
                                        mask_pil = _decode_stream_bounded(
                                            raw_mask,
                                            obj_path=f"{placement.object_path}/Mask",
                                        )
                                        if mask_pil is None:
                                            if smask_pil is not None:
                                                smask_pil.close()
                                            base_pil.close()
                                            continue
                                        mask_lossy = _is_lossy_image_stream(raw_mask)

                                    decoded_cache[cache_key] = (
                                        base_pil,
                                        base_lossy,
                                        smask_pil,
                                        smask_lossy,
                                        mask_pil,
                                        mask_lossy,
                                    )
                                except Exception as dec_exc:
                                    for maybe_img in (mask_pil, smask_pil, base_pil):
                                        if maybe_img is not None:
                                            maybe_img.close()
                                    inconclusive_findings.append(
                                        VerificationFinding(
                                            check_code=CHECK_CODE_VER02,
                                            category="IMAGE_DECODE_ERROR",
                                            page_number=page_number,
                                            object_path=placement.object_path,
                                            detail=(
                                                f"Failed to decode raw Image XObject, /SMask, or /Mask "
                                                f"({type(dec_exc).__name__})."
                                            ),
                                        )
                                    )
                                    continue

                            (
                                base_pil,
                                base_lossy,
                                smask_pil,
                                smask_lossy,
                                mask_pil,
                                mask_lossy,
                            ) = decoded_cache[cache_key]
                            base_inset = 2 if base_lossy else 1

                            for target in valid_targets:
                                try:
                                    raw_samples = _extract_projected_raw_pixels(
                                        base_pil,
                                        target_rect=target.rect,
                                        vis_to_iso=vis_to_iso,
                                        ctm=placement.ctm,
                                        inset_px=base_inset,
                                    )
                                except Exception as proj_exc:
                                    inconclusive_findings.append(
                                        VerificationFinding(
                                            check_code=CHECK_CODE_VER02,
                                            category="IMAGE_GEOMETRY_ERROR",
                                            page_number=page_number,
                                            region_id=sanitize_region_id(target.region_id),
                                            object_path=placement.object_path,
                                            detail=(
                                                f"Failed to project target through image CTM "
                                                f"({type(proj_exc).__name__})."
                                            ),
                                        )
                                    )
                                    continue

                                if raw_samples is not None:
                                    raw_images_checked += 1
                                    non_unif, ptp, std = _is_raw_samples_non_uniform(
                                        raw_samples, lossy=base_lossy
                                    )
                                    if non_unif:
                                        hard_findings.append(
                                            VerificationFinding(
                                                check_code=CHECK_CODE_VER02,
                                                category="RASTER_UNREDACTED_PIXELS",
                                                page_number=page_number,
                                                region_id=sanitize_region_id(target.region_id),
                                                object_path=placement.object_path,
                                                detail=(
                                                    f"Raw Image XObject pixels inside redacted target "
                                                    f"are non-uniform (ptp={ptp}, std={std:.1f}); "
                                                    "possible unredacted raster or fake overlay."
                                                ),
                                            )
                                        )

                                if smask_pil is not None:
                                    smask_inset = 2 if bool(smask_lossy) else 1
                                    try:
                                        smask_samples = _extract_projected_raw_pixels(
                                            smask_pil,
                                            target_rect=target.rect,
                                            vis_to_iso=vis_to_iso,
                                            ctm=placement.ctm,
                                            inset_px=smask_inset,
                                        )
                                    except Exception as proj_exc:
                                        inconclusive_findings.append(
                                            VerificationFinding(
                                                check_code=CHECK_CODE_VER02,
                                                category="IMAGE_GEOMETRY_ERROR",
                                                page_number=page_number,
                                                region_id=sanitize_region_id(target.region_id),
                                                object_path=f"{placement.object_path}/SMask",
                                                detail=(
                                                    f"Failed to project target through /SMask CTM "
                                                    f"({type(proj_exc).__name__})."
                                                ),
                                            )
                                        )
                                        continue

                                    if smask_samples is not None:
                                        smasks_checked += 1
                                        sm_non_unif, sm_ptp, sm_std = _is_raw_samples_non_uniform(
                                            smask_samples, lossy=bool(smask_lossy)
                                        )
                                        if sm_non_unif:
                                            hard_findings.append(
                                                VerificationFinding(
                                                    check_code=CHECK_CODE_VER02,
                                                    category="SMASK_UNREDACTED_PIXELS",
                                                    page_number=page_number,
                                                    region_id=sanitize_region_id(target.region_id),
                                                    object_path=f"{placement.object_path}/SMask",
                                                    detail=(
                                                        f"Raw /SMask pixels inside redacted target "
                                                        f"are non-uniform (ptp={sm_ptp}, std={sm_std:.1f})."
                                                    ),
                                                )
                                            )

                                if mask_pil is not None:
                                    mask_inset = 2 if bool(mask_lossy) else 1
                                    try:
                                        mask_samples = _extract_projected_raw_pixels(
                                            mask_pil,
                                            target_rect=target.rect,
                                            vis_to_iso=vis_to_iso,
                                            ctm=placement.ctm,
                                            inset_px=mask_inset,
                                        )
                                    except Exception as proj_exc:
                                        inconclusive_findings.append(
                                            VerificationFinding(
                                                check_code=CHECK_CODE_VER02,
                                                category="IMAGE_GEOMETRY_ERROR",
                                                page_number=page_number,
                                                region_id=sanitize_region_id(target.region_id),
                                                object_path=f"{placement.object_path}/Mask",
                                                detail=(
                                                    f"Failed to project target through /Mask CTM "
                                                    f"({type(proj_exc).__name__})."
                                                ),
                                            )
                                        )
                                        continue

                                    if mask_samples is not None:
                                        masks_checked += 1
                                        m_non_unif, m_ptp, m_std = _is_raw_samples_non_uniform(
                                            mask_samples, lossy=bool(mask_lossy)
                                        )
                                        if m_non_unif:
                                            hard_findings.append(
                                                VerificationFinding(
                                                    check_code=CHECK_CODE_VER02,
                                                    category="MASK_UNREDACTED_PIXELS",
                                                    page_number=page_number,
                                                    region_id=sanitize_region_id(target.region_id),
                                                    object_path=f"{placement.object_path}/Mask",
                                                    detail=(
                                                        f"Raw explicit /Mask pixels inside redacted "
                                                        f"target are non-uniform (ptp={m_ptp}, std={m_std:.1f})."
                                                    ),
                                                )
                                            )
                    finally:
                        for (
                            cached_base,
                            _,
                            cached_smask,
                            _,
                            cached_mask,
                            _,
                        ) in decoded_cache.values():
                            cached_base.close()
                            if cached_smask is not None:
                                cached_smask.close()
                            if cached_mask is not None:
                                cached_mask.close()
                        decoded_cache.clear()

                    # Tier 2: Rendered page crop via pdftoppm + tesseract OCR / residue check.
                    if run_rendered_ocr and pdftoppm_exec and tesseract_exec:
                        try:
                            rendered_png = _render_page_png_with_pdftoppm(
                                path,
                                page_number=page_number,
                                out_dir=tmp_dir,
                                pdftoppm_exec=pdftoppm_exec,
                                dpi=render_dpi,
                                timeout_seconds=tool_timeout_seconds,
                            )
                        except Exception as render_exc:
                            inconclusive_findings.append(
                                VerificationFinding(
                                    check_code=CHECK_CODE_VER02,
                                    category="PDFTOPPM_RENDER_ERROR",
                                    page_number=page_number,
                                    object_path=f"Page[{page_number}]",
                                    detail=(
                                        f"Failed to render page {page_number} with pdftoppm "
                                        f"({type(render_exc).__name__})."
                                    ),
                                )
                            )
                            continue

                        try:
                            with Image.open(rendered_png) as rendered_img:
                                rendered_rgb = rendered_img.convert("RGB")
                                try:
                                    rw, rh = rendered_rgb.size
                                    scale_x = rw / page_spec.visual_width
                                    scale_y = rh / page_spec.visual_height

                                    for target_idx, target in enumerate(valid_targets):
                                        rendered_crops_checked += 1
                                        rx0 = max(
                                            0, min(rw - 1, int(math.floor(target.rect.x0 * scale_x)))
                                        )
                                        ry0 = max(
                                            0, min(rh - 1, int(math.floor(target.rect.y0 * scale_y)))
                                        )
                                        rx1 = max(
                                            rx0 + 1, min(rw, int(math.ceil(target.rect.x1 * scale_x)))
                                        )
                                        ry1 = max(
                                            ry0 + 1, min(rh, int(math.ceil(target.rect.y1 * scale_y)))
                                        )

                                        crop_pil = rendered_rgb.crop((rx0, ry0, rx1, ry1))
                                        try:
                                            crop_arr = np.asarray(crop_pil, dtype=np.uint8)
                                            inset = (
                                                2
                                                if min(crop_arr.shape[0], crop_arr.shape[1]) >= 8
                                                else 0
                                            )
                                            r_ptp, r_std = _measure_patch_variation(
                                                crop_arr, inset_px=inset
                                            )

                                            # Uniform solid fill (black box or blank page) cannot contain visible text.
                                            # Require BOTH low ptp AND low std so small high-contrast text in a large
                                            # target box (high ptp, low std) is never skipped.
                                            if r_ptp <= 8 and r_std <= 2.5:
                                                continue

                                            try:
                                                ocr_runs += 1
                                                ocr_raw = _run_tesseract_on_crop(
                                                    crop_pil,
                                                    work_dir=tmp_dir,
                                                    crop_name=f"p{page_number}_t{target_idx}",
                                                    tesseract_exec=tesseract_exec,
                                                    tesseract_lang=tesseract_lang,
                                                    timeout_seconds=ocr_timeout_seconds,
                                                )
                                            except Exception as ocr_exc:
                                                inconclusive_findings.append(
                                                    VerificationFinding(
                                                        check_code=CHECK_CODE_VER02,
                                                        category="OCR_EXECUTION_ERROR",
                                                        page_number=page_number,
                                                        region_id=sanitize_region_id(target.region_id),
                                                        object_path=f"Page[{page_number}]/RenderedCrop[{target_idx}]",
                                                        detail=(
                                                            f"Tesseract OCR check failed on page {page_number} "
                                                            f"({type(ocr_exc).__name__})."
                                                        ),
                                                    )
                                                )
                                                continue

                                            cleaned = "".join(ocr_raw.split())
                                            alnum_count = sum(1 for ch in cleaned if ch.isalnum())
                                            if alnum_count >= 2:
                                                hard_findings.append(
                                                    VerificationFinding(
                                                        check_code=CHECK_CODE_VER02,
                                                        category="RENDERED_OCR_TEXT_LEAK",
                                                        page_number=page_number,
                                                        region_id=sanitize_region_id(target.region_id),
                                                        object_path=f"Page[{page_number}]/RenderedCrop[{target_idx}]",
                                                        char_count=len(cleaned),
                                                        text_sha256=sha256_text(cleaned),
                                                        detail=(
                                                            f"Rendered crop OCR detected {alnum_count} "
                                                            "residual alphanumeric character(s) inside target."
                                                        ),
                                                    )
                                                )
                                            elif r_ptp >= 48 and r_std >= 12.0:
                                                hard_findings.append(
                                                    VerificationFinding(
                                                        check_code=CHECK_CODE_VER02,
                                                        category="RENDERED_VISUAL_RESIDUE",
                                                        page_number=page_number,
                                                        region_id=sanitize_region_id(target.region_id),
                                                        object_path=f"Page[{page_number}]/RenderedCrop[{target_idx}]",
                                                        detail=(
                                                            f"Rendered target interior retains high-contrast "
                                                            f"unredacted visual strokes (ptp={r_ptp}, std={r_std:.1f})."
                                                        ),
                                                    )
                                                )
                                        finally:
                                            crop_pil.close()
                                finally:
                                    rendered_rgb.close()
                        finally:
                            rendered_png.unlink(missing_ok=True)
    except Exception as exc:
        error_type = type(exc).__name__
        inconclusive_findings.append(
            VerificationFinding(
                check_code=CHECK_CODE_VER02,
                category="PDF_PARSE_ERROR",
                object_path="Document",
                detail=f"Failed to run VER-02 image inspection ({error_type}).",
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
        "pages_total": total_pages,
        "pages_checked": pages_checked,
        "targets_checked": len(targets),
        "raw_images_checked": raw_images_checked,
        "smasks_checked": smasks_checked,
        "masks_checked": masks_checked,
        "rendered_crops_checked": rendered_crops_checked,
        "ocr_runs": ocr_runs,
        "render_dpi": render_dpi,
        "run_rendered_ocr": run_rendered_ocr,
    }
    if error_type is not None:
        metadata["error_type"] = error_type

    return CheckResult(
        check_code=CHECK_CODE_VER02,
        status=status,
        leak_count=leak_count,
        findings=findings,
        metadata=metadata,
    )


__all__ = ["CHECK_CODE_VER02", "verify_image_redaction"]
