"""Shared Image XObject, /SMask, /Resources, /Contents, and Form XObject decoupling (RED-04)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple

import pymupdf

from app.redaction._stream_tokens import (
    PdfDictObj,
    PdfObjectParser,
    PdfRawAtom,
    StreamToken,
    decode_pdf_name,
    find_do_invocations,
    read_subdict_keys,
    serialize_pdf_obj,
    tokenize_content_stream,
)
from app.redaction.validator import UnsupportedPdfStructureError

_XREF_REF_RE = re.compile(r"^\s*(\d+)\s+\d+\s+R\s*$")


@dataclass
class DecouplingStats:
    """Counts of cloned XObjects, streams, and resource dictionaries performed during RED-04."""

    cloned_resources_dicts: int = 0
    cloned_content_streams: int = 0
    cloned_form_xobjects: int = 0
    cloned_image_xobjects: int = 0
    cloned_smasks: int = 0
    rewritten_do_invocations: int = 0


class _CloneBudget:
    """Tracks total cloned indirect objects and fails closed on adversarial expansion."""

    def __init__(self, max_cloned_xrefs: int) -> None:
        self.max_cloned_xrefs = max(1, int(max_cloned_xrefs))
        self.used = 0

    def clone_xref(self, doc: pymupdf.Document, src_xref: int) -> int:
        if self.used >= self.max_cloned_xrefs:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"XObject decoupling clone budget exceeded ({self.max_cloned_xrefs}).",
                details={"max_cloned_xrefs": self.max_cloned_xrefs},
            )
        dst_xref = doc.get_new_xref()
        doc.update_object(dst_xref, "<< >>")
        doc.xref_copy(src_xref, dst_xref)
        self.used += 1
        return dst_xref


def _parse_xref_ref(key_type: str, key_val: str) -> Optional[int]:
    if key_type != "xref":
        return None
    match = _XREF_REF_RE.match(key_val)
    if not match:
        return None
    xref = int(match.group(1))
    return xref if xref > 0 else None


def _parse_xref_refs_from_val(val: str) -> List[int]:
    return [int(m.group(1)) for m in re.finditer(r"(\d+)\s+\d+\s+R", val) if int(m.group(1)) > 0]


def _get_xobject_subtype(doc: pymupdf.Document, xobj_xref: int) -> str:
    vt, vv = doc.xref_get_key(xobj_xref, "Subtype")
    if vt == "name":
        return decode_pdf_name(vv.strip())
    return ""


def _read_xobject_map(
    doc: pymupdf.Document,
    owner_xref: int,
    *,
    max_pdf_object_depth: int = 64,
) -> Dict[str, int]:
    """Return `{decoded_resource_name: xobj_xref}` for `/Resources/XObject` on owner_xref."""
    key_type, _ = doc.xref_get_key(owner_xref, "Resources/XObject")
    if key_type not in ("dict", "xref"):
        return {}
    keys = read_subdict_keys(
        doc, owner_xref, "Resources/XObject", max_depth=max_pdf_object_depth
    )
    mapping: Dict[str, int] = {}
    for name in keys:
        vt, vv = doc.xref_get_key(owner_xref, f"Resources/XObject/{name}")
        target = _parse_xref_ref(vt, vv)
        if target is not None:
            mapping[decode_pdf_name(name).lstrip("/")] = target
    return mapping


def _set_resource_xobject_entry(
    doc: pymupdf.Document,
    owner_xref: int,
    res_name: str,
    target_xref: int,
    *,
    max_pdf_object_depth: int = 64,
) -> None:
    """Update `/Resources/XObject/<res_name>` without multi-hop indirect xref_set_key traps."""
    res_t, res_v = doc.xref_get_key(owner_xref, "Resources")
    container_xref = _parse_xref_ref(res_t, res_v) or owner_xref

    sub_prefix = "Resources/XObject" if container_xref == owner_xref else "XObject"
    xobj_t, xobj_v = doc.xref_get_key(container_xref, sub_prefix)
    xobj_xref = _parse_xref_ref(xobj_t, xobj_v)
    if xobj_xref is not None:
        doc.xref_set_key(xobj_xref, res_name, f"{target_xref} 0 R")
        return

    parsed = PdfObjectParser(
        doc.xref_object(container_xref, compressed=False),
        max_depth=max_pdf_object_depth,
    ).parse_value()
    if not isinstance(parsed, PdfDictObj):
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            f"Unexpected PDF /Resources structure on xref {container_xref}.",
        )
    res_dict = parsed
    if container_xref == owner_xref:
        res_entry = next((v for k, v in parsed.entries if k == "/Resources"), None)
        if not isinstance(res_entry, PdfDictObj):
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"Unexpected inline /Resources dict on xref {owner_xref}.",
            )
        res_dict = res_entry

    xobj_entry = next((v for k, v in res_dict.entries if k == "/XObject"), None)
    if not isinstance(xobj_entry, PdfDictObj):
        xobj_entry = PdfDictObj([])
        res_dict.entries.append(("/XObject", xobj_entry))

    target_key = f"/{res_name}"
    target_val = PdfRawAtom(f"{target_xref} 0 R")
    replaced = False
    for i, (ek, _) in enumerate(xobj_entry.entries):
        if decode_pdf_name(ek) == target_key:
            xobj_entry.entries[i] = (target_key, target_val)
            replaced = True
            break
    if not replaced:
        xobj_entry.entries.append((target_key, target_val))

    if container_xref == owner_xref:
        doc.xref_set_key(container_xref, "Resources", serialize_pdf_obj(res_dict))
    else:
        doc.update_object(container_xref, serialize_pdf_obj(parsed))


def materialize_inherited_page_resources(
    doc: pymupdf.Document,
    *,
    budget: Optional[_CloneBudget] = None,
    stats: Optional[DecouplingStats] = None,
    max_pdf_object_depth: int = 64,
) -> None:
    """Copy inherited `/Resources` from `/Pages` tree ancestors directly onto leaf pages."""
    cat_xref = doc.pdf_catalog()
    pt, pv = doc.xref_get_key(cat_xref, "Pages")
    pages_root = _parse_xref_ref(pt, pv)
    if pages_root is None:
        return

    local_budget = budget or _CloneBudget(4096)

    def _walk_pages_node(
        node_xref: int,
        inherited_res_type: str,
        inherited_res_val: str,
        visited: Set[int],
    ) -> None:
        if node_xref in visited:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                "Cyclic /Pages tree detected.",
            )
        visited.add(node_xref)
        try:
            nt, nv = doc.xref_get_key(node_xref, "Type")
            node_type = decode_pdf_name(nv.strip()) if nt == "name" else ""

            rt, rv = doc.xref_get_key(node_xref, "Resources")
            cur_res_t, cur_res_v = (
                (rt, rv) if rt in ("dict", "xref") else (inherited_res_type, inherited_res_val)
            )

            if node_type == "/Page":
                if rt == "null" and cur_res_t in ("dict", "xref"):
                    if cur_res_t == "xref":
                        src_res = _parse_xref_ref(cur_res_t, cur_res_v)
                        if src_res is not None:
                            cloned = local_budget.clone_xref(doc, src_res)
                            doc.xref_set_key(node_xref, "Resources", f"{cloned} 0 R")
                            if stats is not None:
                                stats.cloned_resources_dicts += 1
                    else:
                        # Clone inline dict safely so page mutation stays independent
                        PdfObjectParser(cur_res_v, max_depth=max_pdf_object_depth).parse_value()
                        doc.xref_set_key(node_xref, "Resources", cur_res_v)
                return

            kt, kv = doc.xref_get_key(node_xref, "Kids")
            kid_refs: List[int] = []
            if kt == "xref":
                arr_xref = _parse_xref_ref(kt, kv)
                if arr_xref is not None:
                    kid_refs = _parse_xref_refs_from_val(
                        doc.xref_object(arr_xref, compressed=False)
                    )
            elif kt == "array":
                kid_refs = _parse_xref_refs_from_val(kv)

            for child_xref in kid_refs:
                _walk_pages_node(child_xref, cur_res_t, cur_res_v, visited)
        finally:
            visited.remove(node_xref)

    _walk_pages_node(pages_root, "null", "null", set())


def validate_form_xobject_depth(
    doc: pymupdf.Document,
    *,
    max_depth: int = 10,
    max_pdf_object_depth: int = 64,
) -> None:
    """Memoized DFS failing closed (`UNSUPPORTED_PDF_STRUCTURE`) if Form depth > max_depth or cyclic."""
    subtree_depth_memo: Dict[int, int] = {}

    def _subtree_form_depth(form_xref: int, active_stack: Set[int]) -> int:
        if form_xref in active_stack:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                "Cyclic Form XObject reference detected.",
                details={"xref": form_xref},
            )
        if form_xref in subtree_depth_memo:
            return subtree_depth_memo[form_xref]

        active_stack.add(form_xref)
        try:
            xobj_map = _read_xobject_map(
                doc, form_xref, max_pdf_object_depth=max_pdf_object_depth
            )
            max_child = 0
            for child_xref in xobj_map.values():
                if _get_xobject_subtype(doc, child_xref) == "/Form":
                    d = _subtree_form_depth(child_xref, active_stack)
                    if d > max_child:
                        max_child = d
            depth_here = 1 + max_child
            subtree_depth_memo[form_xref] = depth_here
            if depth_here > max_depth:
                raise UnsupportedPdfStructureError(
                    "UNSUPPORTED_PDF_STRUCTURE",
                    f"Nested Form XObject depth exceeds maximum supported limit ({max_depth}).",
                    details={"max_depth": max_depth, "depth": depth_here, "xref": form_xref},
                )
            return depth_here
        finally:
            active_stack.remove(form_xref)

    for page_idx in range(doc.page_count):
        page_xref = doc[page_idx].xref
        xobj_map = _read_xobject_map(
            doc, page_xref, max_pdf_object_depth=max_pdf_object_depth
        )
        for child_xref in xobj_map.values():
            if _get_xobject_subtype(doc, child_xref) == "/Form":
                _subtree_form_depth(child_xref, set())


def decouple_shared_content_streams(
    doc: pymupdf.Document,
    *,
    redacted_pages: Optional[Set[int]] = None,
    budget: Optional[_CloneBudget] = None,
    stats: Optional[DecouplingStats] = None,
) -> None:
    """Clone shared page `/Contents` streams so stream mutations only affect the target page."""
    local_budget = budget or _CloneBudget(4096)
    seen_streams: Set[int] = set()

    # Visit unredacted pages first so their stream xrefs are marked seen without mutation
    unredacted_indices = [
        i for i in range(doc.page_count) if redacted_pages is not None and (i + 1) not in redacted_pages
    ]
    target_indices = [
        i for i in range(doc.page_count) if redacted_pages is None or (i + 1) in redacted_pages
    ]

    for i in unredacted_indices:
        for sx in doc[i].get_contents():
            if int(sx) > 0:
                seen_streams.add(int(sx))

    for i in target_indices:
        page = doc[i]
        orig_refs = [int(x) for x in page.get_contents() if int(x) > 0]
        if not orig_refs:
            continue
        updated_refs: List[int] = []
        changed = False
        for sx in orig_refs:
            if sx in seen_streams:
                new_sx = local_budget.clone_xref(doc, sx)
                seen_streams.add(new_sx)
                updated_refs.append(new_sx)
                changed = True
                if stats is not None:
                    stats.cloned_content_streams += 1
            else:
                seen_streams.add(sx)
                updated_refs.append(sx)

        if changed:
            if len(updated_refs) == 1:
                doc.xref_set_key(page.xref, "Contents", f"{updated_refs[0]} 0 R")
            else:
                doc.xref_set_key(
                    page.xref,
                    "Contents",
                    "[ " + " ".join(f"{x} 0 R" for x in updated_refs) + " ]",
                )


def _unique_resource_name(base_name: str, existing: Set[str]) -> str:
    idx = 1
    while True:
        candidate = f"{base_name}_decoupled_{idx}"
        if candidate not in existing:
            existing.add(candidate)
            return candidate
        idx += 1


def _collect_owner_subgraph_bfs(
    doc: pymupdf.Document,
    page_indices: Sequence[int],
    *,
    max_pdf_object_depth: int,
) -> List[Tuple[Optional[int], int]]:
    """Return `(page_index_or_none, owner_xref)` ordered top-down from pages through Forms."""
    owners: List[Tuple[Optional[int], int]] = []
    queue: List[Tuple[Optional[int], int]] = []
    visited: Set[int] = set()

    for page_idx in page_indices:
        px = doc[page_idx].xref
        if px not in visited:
            visited.add(px)
            owners.append((page_idx, px))
            queue.append((page_idx, px))

    idx = 0
    while idx < len(queue):
        _, owner_xref = queue[idx]
        idx += 1
        xobj_map = _read_xobject_map(
            doc, owner_xref, max_pdf_object_depth=max_pdf_object_depth
        )
        for child_xref in xobj_map.values():
            if _get_xobject_subtype(doc, child_xref) == "/Form" and child_xref not in visited:
                visited.add(child_xref)
                owners.append((None, child_xref))
                queue.append((None, child_xref))

    return owners


def _seed_seen_from_unredacted(
    doc: pymupdf.Document,
    unredacted_indices: Sequence[int],
    *,
    seen_res: Set[int],
    seen_xobj_dicts: Set[int],
    seen_forms: Set[int],
    seen_images: Set[int],
    seen_masks: Set[int],
    max_pdf_object_depth: int,
) -> None:
    """Record XObjects and resource dicts used by unredacted pages without modifying them."""
    if not unredacted_indices:
        return
    owners = _collect_owner_subgraph_bfs(
        doc, unredacted_indices, max_pdf_object_depth=max_pdf_object_depth
    )
    for _, owner_xref in owners:
        rt, rv = doc.xref_get_key(owner_xref, "Resources")
        res_xref = _parse_xref_ref(rt, rv)
        if res_xref is not None:
            seen_res.add(res_xref)
            xt, xv = doc.xref_get_key(res_xref, "XObject")
        else:
            xt, xv = doc.xref_get_key(owner_xref, "Resources/XObject")
        xd_xref = _parse_xref_ref(xt, xv)
        if xd_xref is not None:
            seen_xobj_dicts.add(xd_xref)

        for child_xref in _read_xobject_map(
            doc, owner_xref, max_pdf_object_depth=max_pdf_object_depth
        ).values():
            sub = _get_xobject_subtype(doc, child_xref)
            if sub == "/Form":
                seen_forms.add(child_xref)
            elif sub == "/Image":
                seen_images.add(child_xref)
                for mk in ("SMask", "Mask"):
                    mt, mv = doc.xref_get_key(child_xref, mk)
                    mx = _parse_xref_ref(mt, mv)
                    if mx is not None:
                        seen_masks.add(mx)


def _ensure_unique_resources_for_owners(
    doc: pymupdf.Document,
    owner_xrefs: Sequence[int],
    *,
    seen_res: Set[int],
    seen_xobj_dicts: Set[int],
    budget: _CloneBudget,
    stats: DecouplingStats,
) -> None:
    """Clone shared indirect `/Resources` and `/Resources/XObject` dicts for mutable owners."""
    for owner in owner_xrefs:
        vt, vv = doc.xref_get_key(owner, "Resources")
        res_xref = _parse_xref_ref(vt, vv)
        if res_xref is None:
            continue
        if res_xref in seen_res:
            new_res = budget.clone_xref(doc, res_xref)
            doc.xref_set_key(owner, "Resources", f"{new_res} 0 R")
            stats.cloned_resources_dicts += 1
            seen_res.add(new_res)
        else:
            seen_res.add(res_xref)

    for owner in owner_xrefs:
        vt, vv = doc.xref_get_key(owner, "Resources")
        res_xref = _parse_xref_ref(vt, vv)
        target_holder = res_xref if res_xref is not None else owner
        sub_key = "XObject" if res_xref is not None else "Resources/XObject"
        xt, xv = doc.xref_get_key(target_holder, sub_key)
        xobj_dict_xref = _parse_xref_ref(xt, xv)
        if xobj_dict_xref is None:
            continue
        if xobj_dict_xref in seen_xobj_dicts:
            new_dict = budget.clone_xref(doc, xobj_dict_xref)
            doc.xref_set_key(target_holder, sub_key, f"{new_dict} 0 R")
            stats.cloned_resources_dicts += 1
            seen_xobj_dicts.add(new_dict)
        else:
            seen_xobj_dicts.add(xobj_dict_xref)


def _owner_stream_xrefs(
    doc: pymupdf.Document, page: Optional[pymupdf.Page], owner_xref: int
) -> List[int]:
    if page is not None:
        return [int(x) for x in page.get_contents() if int(x) > 0]
    if doc.xref_is_stream(owner_xref):
        return [owner_xref]
    return []


def _rewrite_duplicate_invocations_and_clone(
    doc: pymupdf.Document,
    *,
    owner_xref: int,
    page: Optional[pymupdf.Page],
    target_subtype: str,
    seen_xrefs: Set[int],
    budget: _CloneBudget,
    stats: DecouplingStats,
    max_pdf_object_depth: int,
) -> bool:
    """Decouple shared XObjects and multiple same-owner `Do` calls without Pass 2 double-cloning."""
    changed = False
    xobj_map = _read_xobject_map(
        doc, owner_xref, max_pdf_object_depth=max_pdf_object_depth
    )
    typed_names = {
        name: xobj_xref
        for name, xobj_xref in xobj_map.items()
        if _get_xobject_subtype(doc, xobj_xref) == target_subtype
    }
    if not typed_names:
        return False

    existing_names = set(xobj_map.keys())
    stream_xrefs = _owner_stream_xrefs(doc, page, owner_xref)
    handled_names: Set[str] = set()

    # Pass 1: rewrite repeated `/Name Do` occurrences inside streams
    for stream_xref in stream_xrefs:
        raw_bytes = doc.xref_stream(stream_xref)
        if not raw_bytes:
            continue
        tokens: List[StreamToken] = tokenize_content_stream(raw_bytes)
        hits = find_do_invocations(tokens)
        if not hits:
            continue

        replacements: Dict[int, bytes] = {}
        for tok_idx, res_name in hits:
            if res_name not in typed_names:
                continue
            orig_xref = typed_names[res_name]

            if res_name not in handled_names:
                handled_names.add(res_name)
                if orig_xref in seen_xrefs:
                    new_xref = budget.clone_xref(doc, orig_xref)
                    _set_resource_xobject_entry(
                        doc,
                        owner_xref,
                        res_name,
                        new_xref,
                        max_pdf_object_depth=max_pdf_object_depth,
                    )
                    seen_xrefs.add(new_xref)
                    typed_names[res_name] = new_xref
                    if target_subtype == "/Form":
                        stats.cloned_form_xobjects += 1
                    else:
                        stats.cloned_image_xobjects += 1
                    changed = True
                else:
                    seen_xrefs.add(orig_xref)
            else:
                new_xref = budget.clone_xref(doc, orig_xref)
                new_name = _unique_resource_name(res_name, existing_names)
                _set_resource_xobject_entry(
                    doc,
                    owner_xref,
                    new_name,
                    new_xref,
                    max_pdf_object_depth=max_pdf_object_depth,
                )
                seen_xrefs.add(new_xref)
                typed_names[new_name] = new_xref
                handled_names.add(new_name)  # Prevent Pass 2 double-cloning of newly added name
                replacements[tok_idx] = f"/{new_name}".encode("latin-1")
                if target_subtype == "/Form":
                    stats.cloned_form_xobjects += 1
                else:
                    stats.cloned_image_xobjects += 1
                stats.rewritten_do_invocations += 1
                changed = True

        if replacements:
            updated_stream = b"".join(
                replacements.get(i, tok.raw) for i, tok in enumerate(tokens)
            )
            doc.update_stream(stream_xref, updated_stream, new=False)

    # Pass 2: decouple remaining alias entries in `/Resources/XObject` not handled above
    for res_name, orig_xref in list(typed_names.items()):
        if res_name in handled_names:
            continue
        if orig_xref in seen_xrefs:
            new_xref = budget.clone_xref(doc, orig_xref)
            _set_resource_xobject_entry(
                doc,
                owner_xref,
                res_name,
                new_xref,
                max_pdf_object_depth=max_pdf_object_depth,
            )
            seen_xrefs.add(new_xref)
            if target_subtype == "/Form":
                stats.cloned_form_xobjects += 1
            else:
                stats.cloned_image_xobjects += 1
            changed = True
        else:
            seen_xrefs.add(orig_xref)

    return changed


def _decouple_image_masks(
    doc: pymupdf.Document,
    image_xrefs: Sequence[int],
    *,
    seen_masks: Set[int],
    budget: _CloneBudget,
    stats: DecouplingStats,
) -> None:
    """Clone any `/SMask` or `/Mask` image stream shared across multiple Image XObjects."""
    for mask_key in ("SMask", "Mask"):
        seen_for_key: Set[int] = set(seen_masks)
        for img_xref in image_xrefs:
            vt, vv = doc.xref_get_key(img_xref, mask_key)
            mask_xref = _parse_xref_ref(vt, vv)
            if mask_xref is None:
                continue
            if mask_xref in seen_for_key:
                new_mask = budget.clone_xref(doc, mask_xref)
                doc.xref_set_key(img_xref, mask_key, f"{new_mask} 0 R")
                seen_for_key.add(new_mask)
                stats.cloned_smasks += 1
            else:
                seen_for_key.add(mask_xref)


def decouple_shared_xobjects(
    doc: pymupdf.Document,
    *,
    redacted_pages: Optional[Set[int]] = None,
    max_form_xobject_depth: int = 10,
    max_cloned_xrefs: int = 2048,
    max_pdf_object_depth: int = 64,
) -> DecouplingStats:
    """Isolate shared Forms, Images, /SMasks, /Resources, and /Contents for redacted pages (RED-04)."""
    stats = DecouplingStats()
    budget = _CloneBudget(max_cloned_xrefs=max_cloned_xrefs)

    validate_form_xobject_depth(
        doc, max_depth=max_form_xobject_depth, max_pdf_object_depth=max_pdf_object_depth
    )

    if redacted_pages is not None and not redacted_pages:
        return stats

    # Ensure inherited /Pages /Resources & shared /Contents are materialized/decoupled cleanly
    materialize_inherited_page_resources(
        doc, budget=budget, stats=stats, max_pdf_object_depth=max_pdf_object_depth
    )
    decouple_shared_content_streams(
        doc, redacted_pages=redacted_pages, budget=budget, stats=stats
    )

    unredacted_indices = [
        i for i in range(doc.page_count) if redacted_pages is not None and (i + 1) not in redacted_pages
    ]
    target_indices = [
        i for i in range(doc.page_count) if redacted_pages is None or (i + 1) in redacted_pages
    ]

    seen_res: Set[int] = set()
    seen_xobj_dicts: Set[int] = set()
    seen_forms: Set[int] = set()
    seen_images: Set[int] = set()
    seen_masks: Set[int] = set()

    _seed_seen_from_unredacted(
        doc,
        unredacted_indices,
        seen_res=seen_res,
        seen_xobj_dicts=seen_xobj_dicts,
        seen_forms=seen_forms,
        seen_images=seen_images,
        seen_masks=seen_masks,
        max_pdf_object_depth=max_pdf_object_depth,
    )

    # 1. Decouple Form XObjects top-down within redacted-page scope
    processed_form_owners: Set[int] = set()
    max_rounds = max_cloned_xrefs + len(target_indices) + max_form_xobject_depth + 2
    for _ in range(max_rounds):
        owners = _collect_owner_subgraph_bfs(
            doc, target_indices, max_pdf_object_depth=max_pdf_object_depth
        )
        _ensure_unique_resources_for_owners(
            doc,
            [ox for _, ox in owners],
            seen_res=seen_res,
            seen_xobj_dicts=seen_xobj_dicts,
            budget=budget,
            stats=stats,
        )
        any_new_owner = False
        for page_idx, owner_xref in owners:
            if owner_xref in processed_form_owners:
                continue
            processed_form_owners.add(owner_xref)
            any_new_owner = True
            page = doc[page_idx] if page_idx is not None else None
            changed = _rewrite_duplicate_invocations_and_clone(
                doc,
                owner_xref=owner_xref,
                page=page,
                target_subtype="/Form",
                seen_xrefs=seen_forms,
                budget=budget,
                stats=stats,
                max_pdf_object_depth=max_pdf_object_depth,
            )
            if changed:
                # Re-run BFS so we descend into newly cloned Form XObjects and never
                # mutate stale shared children still owned by unredacted pages.
                break
        if not any_new_owner:
            break

    # 2. Refresh owner graph after Form decoupling, isolate /Resources, then decouple Images
    owners = _collect_owner_subgraph_bfs(
        doc, target_indices, max_pdf_object_depth=max_pdf_object_depth
    )
    _ensure_unique_resources_for_owners(
        doc,
        [ox for _, ox in owners],
        seen_res=seen_res,
        seen_xobj_dicts=seen_xobj_dicts,
        budget=budget,
        stats=stats,
    )

    for page_idx, owner_xref in owners:
        page = doc[page_idx] if page_idx is not None else None
        _rewrite_duplicate_invocations_and_clone(
            doc,
            owner_xref=owner_xref,
            page=page,
            target_subtype="/Image",
            seen_xrefs=seen_images,
            budget=budget,
            stats=stats,
            max_pdf_object_depth=max_pdf_object_depth,
        )

    # 3. Decouple /SMask and /Mask on all target Image XObjects
    target_image_xrefs: List[int] = []
    seen_collected: Set[int] = set()
    for _, owner_xref in _collect_owner_subgraph_bfs(
        doc, target_indices, max_pdf_object_depth=max_pdf_object_depth
    ):
        for child_xref in _read_xobject_map(
            doc, owner_xref, max_pdf_object_depth=max_pdf_object_depth
        ).values():
            if _get_xobject_subtype(doc, child_xref) == "/Image" and child_xref not in seen_collected:
                seen_collected.add(child_xref)
                target_image_xrefs.append(child_xref)

    _decouple_image_masks(
        doc,
        target_image_xrefs,
        seen_masks=seen_masks,
        budget=budget,
        stats=stats,
    )
    return stats


__all__ = [
    "DecouplingStats",
    "decouple_shared_content_streams",
    "decouple_shared_xobjects",
    "materialize_inherited_page_resources",
    "validate_form_xobject_depth",
]
