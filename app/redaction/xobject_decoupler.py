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
    encode_pdf_name,
    find_do_invocations,
    read_subdict_entries,
    serialize_pdf_obj,
    strip_pdf_name_slash,
    tokenize_content_stream,
    write_pdf_dict_object,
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


def _is_tiling_pattern_xref(doc: pymupdf.Document, pat_xref: int) -> bool:
    if not doc.xref_is_stream(pat_xref):
        return False
    pt_t, pt_v = doc.xref_get_key(pat_xref, "PatternType")
    return pt_t == "int" and pt_v.strip() == "1"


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
    mapping: Dict[str, int] = {}
    for name, vt, vv in read_subdict_entries(
        doc, owner_xref, "Resources/XObject", max_depth=max_pdf_object_depth
    ):
        target = _parse_xref_ref(vt, vv)
        if target is not None:
            mapping[name] = target
    return mapping


def _read_tiling_pattern_map(
    doc: pymupdf.Document,
    owner_xref: int,
    *,
    max_pdf_object_depth: int = 64,
) -> Dict[str, int]:
    """Return `{decoded_pattern_name: pat_xref}` for Type 1 Tiling Patterns in `/Resources/Pattern`."""
    key_type, _ = doc.xref_get_key(owner_xref, "Resources/Pattern")
    if key_type not in ("dict", "xref"):
        return {}
    mapping: Dict[str, int] = {}
    for name, vt, vv in read_subdict_entries(
        doc, owner_xref, "Resources/Pattern", max_depth=max_pdf_object_depth
    ):
        target = _parse_xref_ref(vt, vv)
        if target is not None and _is_tiling_pattern_xref(doc, target):
            mapping[name] = target
    return mapping


def _set_resource_subdict_entry(
    doc: pymupdf.Document,
    owner_xref: int,
    sub_category: str,
    res_name: str,
    target_val_src: str,
    *,
    max_pdf_object_depth: int = 64,
) -> None:
    """Update `/Resources/<sub_category>/<res_name>` safely with `#XX` escaping and stream preservation."""
    res_t, res_v = doc.xref_get_key(owner_xref, "Resources")
    container_xref = _parse_xref_ref(res_t, res_v) or owner_xref

    sub_prefix = f"Resources/{sub_category}" if container_xref == owner_xref else sub_category
    sub_t, sub_v = doc.xref_get_key(container_xref, sub_prefix)
    sub_xref = _parse_xref_ref(sub_t, sub_v)

    target_holder = sub_xref if sub_xref is not None else container_xref
    raw_holder_src = doc.xref_object(target_holder, compressed=False)
    old_parsed = PdfObjectParser(raw_holder_src, max_depth=max_pdf_object_depth).parse_value()
    parsed = PdfObjectParser(raw_holder_src, max_depth=max_pdf_object_depth).parse_value()
    if not isinstance(old_parsed, PdfDictObj) or not isinstance(parsed, PdfDictObj):
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            f"Unexpected PDF /Resources structure on xref {target_holder}.",
        )

    if sub_xref is not None:
        sub_dict = parsed
    else:
        res_dict = parsed
        if container_xref == owner_xref:
            res_entry = next(
                (v for k, v in parsed.entries if decode_pdf_name(k) == "/Resources"), None
            )
            if not isinstance(res_entry, PdfDictObj):
                res_entry = PdfDictObj([])
                parsed.entries.append(("/Resources", res_entry))
            res_dict = res_entry

        cat_key = f"/{sub_category}"
        sub_entry = next(
            (v for k, v in res_dict.entries if decode_pdf_name(k) == cat_key), None
        )
        if not isinstance(sub_entry, PdfDictObj):
            sub_entry = PdfDictObj([])
            res_dict.entries.append((cat_key, sub_entry))
        sub_dict = sub_entry

    encoded_key = encode_pdf_name(res_name)
    parsed_val = PdfObjectParser(target_val_src, max_depth=max_pdf_object_depth).parse_value()
    if parsed_val is None:
        parsed_val = PdfRawAtom(target_val_src)

    replaced = False
    for i, (ek, _) in enumerate(sub_dict.entries):
        if strip_pdf_name_slash(decode_pdf_name(ek)) == res_name:
            sub_dict.entries[i] = (encoded_key, parsed_val)
            replaced = True
            break
    if not replaced:
        sub_dict.entries.append((encoded_key, parsed_val))

    write_pdf_dict_object(doc, target_holder, old_parsed, parsed)


def _set_resource_xobject_entry(
    doc: pymupdf.Document,
    owner_xref: int,
    res_name: str,
    target_xref: int,
    *,
    max_pdf_object_depth: int = 64,
) -> None:
    """Update `/Resources/XObject/<res_name>` without multi-hop indirect or `#XX` path traps."""
    _set_resource_subdict_entry(
        doc,
        owner_xref,
        "XObject",
        res_name,
        f"{target_xref} 0 R",
        max_pdf_object_depth=max_pdf_object_depth,
    )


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
    priority_unredacted_pages: Optional[Set[int]] = None,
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
    if redacted_pages is None and priority_unredacted_pages:
        target_indices = [
            i for i in range(doc.page_count) if (i + 1) in priority_unredacted_pages
        ] + [
            i for i in range(doc.page_count) if (i + 1) not in priority_unredacted_pages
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
    seen_props_dicts: Optional[Set[int]] = None,
    seen_pattern_dicts: Optional[Set[int]] = None,
    budget: _CloneBudget,
    stats: DecouplingStats,
) -> None:
    """Clone shared indirect `/Resources` and `/Resources/{XObject,Properties,Pattern}` dicts."""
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

    subdict_trackers: List[Tuple[str, Set[int]]] = [("XObject", seen_xobj_dicts)]
    if seen_props_dicts is not None:
        subdict_trackers.append(("Properties", seen_props_dicts))
    if seen_pattern_dicts is not None:
        subdict_trackers.append(("Pattern", seen_pattern_dicts))

    for owner in owner_xrefs:
        vt, vv = doc.xref_get_key(owner, "Resources")
        res_xref = _parse_xref_ref(vt, vv)
        target_holder = res_xref if res_xref is not None else owner
        for cat_name, seen_set in subdict_trackers:
            sub_key = cat_name if res_xref is not None else f"Resources/{cat_name}"
            st, sv = doc.xref_get_key(target_holder, sub_key)
            sub_dict_xref = _parse_xref_ref(st, sv)
            if sub_dict_xref is None:
                continue
            if sub_dict_xref in seen_set:
                new_dict = budget.clone_xref(doc, sub_dict_xref)
                doc.xref_set_key(target_holder, sub_key, f"{new_dict} 0 R")
                stats.cloned_resources_dicts += 1
                seen_set.add(new_dict)
            else:
                seen_set.add(sub_dict_xref)


def _read_owner_resources_ast(
    doc: pymupdf.Document,
    owner_xref: int,
    *,
    max_pdf_object_depth: int,
) -> Optional[PdfDictObj]:
    rt, rv = doc.xref_get_key(owner_xref, "Resources")
    if rt == "null":
        return None
    if rt == "xref":
        res_xref = _parse_xref_ref(rt, rv)
        if res_xref is None:
            return None
        raw = doc.xref_object(res_xref, compressed=False).strip()
    elif rt == "dict":
        raw = rv.strip()
    else:
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            f"Unsupported /Resources type {rt!r} on xref {owner_xref}.",
        )
    parsed = PdfObjectParser(raw, max_depth=max_pdf_object_depth).parse_value()
    return parsed if isinstance(parsed, PdfDictObj) else None


_INHERITABLE_RESOURCE_SUBDICTS = (
    "Properties",
    "Pattern",
    "Font",
    "ExtGState",
    "ColorSpace",
    "Shading",
)


def _collect_chain_subdict_entries(
    doc: pymupdf.Document,
    parent_chain: Sequence[int],
    sub_category: str,
    *,
    max_pdf_object_depth: int,
) -> Dict[str, Tuple[str, str]]:
    """Merge `/Resources/<sub_category>` across `parent_chain` (innermost parent shadows outer)."""
    merged: Dict[str, Tuple[str, str]] = {}
    for anc_xref in parent_chain:
        kt, _ = doc.xref_get_key(anc_xref, f"Resources/{sub_category}")
        if kt not in ("dict", "xref"):
            continue
        for ename, evt, evv in read_subdict_entries(
            doc, anc_xref, f"Resources/{sub_category}", max_depth=max_pdf_object_depth
        ):
            if ename not in merged:
                merged[ename] = (evt, evv)
    return merged


def _materialize_owner_inherited_resources(
    doc: pymupdf.Document,
    *,
    owner_xref: int,
    parent_chain: Sequence[int],
    ancestors: frozenset[int],
    max_pdf_object_depth: int,
) -> None:
    """Materialize inherited `/Resources` entries from `parent_chain` onto Form/Pattern `owner_xref`."""
    if not parent_chain:
        return

    raw_stream = doc.xref_stream(owner_xref) or b""
    tokens = tokenize_content_stream(raw_stream)
    invoked_do_names = {name for _, name in find_do_invocations(tokens)}
    referenced_names = {
        strip_pdf_name_slash(tok.decoded_name) for tok in tokens if tok.kind == "name"
    }

    chain_xobjs = _collect_chain_subdict_entries(
        doc, parent_chain, "XObject", max_pdf_object_depth=max_pdf_object_depth
    )
    chain_subdicts: Dict[str, Dict[str, Tuple[str, str]]] = {
        cat: _collect_chain_subdict_entries(
            doc, parent_chain, cat, max_pdf_object_depth=max_pdf_object_depth
        )
        for cat in _INHERITABLE_RESOURCE_SUBDICTS
    }

    rt, _ = doc.xref_get_key(owner_xref, "Resources")
    if rt == "null":
        new_entries: List[Tuple[str, object]] = []
        if invoked_do_names and chain_xobjs:
            x_entries: List[Tuple[str, object]] = []
            for xname in sorted(invoked_do_names):
                if xname not in chain_xobjs:
                    continue
                xvt, xvv = chain_xobjs[xname]
                tx = _parse_xref_ref(xvt, xvv)
                if tx is not None and tx in ancestors:
                    raise UnsupportedPdfStructureError(
                        "UNSUPPORTED_PDF_STRUCTURE",
                        "Cyclic Form XObject reference detected via inherited /Resources.",
                        details={"xref": tx},
                    )
                val_obj = PdfObjectParser(xvv, max_depth=max_pdf_object_depth).parse_value()
                x_entries.append((encode_pdf_name(xname), val_obj or PdfRawAtom(xvv)))
            if x_entries:
                new_entries.append(("/XObject", PdfDictObj(x_entries)))

        for cat in _INHERITABLE_RESOURCE_SUBDICTS:
            cat_map = chain_subdicts[cat]
            if not cat_map:
                continue
            c_entries: List[Tuple[str, object]] = []
            for ename, (evt, evv) in cat_map.items():
                if cat in ("Properties", "Pattern") and ename not in referenced_names:
                    continue
                if cat == "Pattern":
                    px = _parse_xref_ref(evt, evv)
                    if px is not None and px in ancestors:
                        raise UnsupportedPdfStructureError(
                            "UNSUPPORTED_PDF_STRUCTURE",
                            "Cyclic Pattern reference detected via inherited /Resources.",
                            details={"xref": px},
                        )
                val_obj = PdfObjectParser(evv, max_depth=max_pdf_object_depth).parse_value()
                c_entries.append((encode_pdf_name(ename), val_obj or PdfRawAtom(evv)))
            if c_entries:
                new_entries.append((f"/{cat}", PdfDictObj(c_entries)))

        # Preserve any non-standard category (e.g. /ProcSet) from the closest ancestor that defines it
        seen_cats = {"/XObject", *(f"/{c}" for c in _INHERITABLE_RESOURCE_SUBDICTS)}
        for anc_xref in parent_chain:
            anc_res = _read_owner_resources_ast(
                doc, anc_xref, max_pdf_object_depth=max_pdf_object_depth
            )
            if anc_res is None:
                continue
            for rk, rv_ast in anc_res.entries:
                dec_cat = decode_pdf_name(rk)
                if dec_cat not in seen_cats:
                    seen_cats.add(dec_cat)
                    new_entries.append((rk, rv_ast))

        doc.xref_set_key(
            owner_xref, "Resources", serialize_pdf_obj(PdfDictObj(new_entries))
        )
        return

    # Owner already has /Resources; materialize any missing inherited XObject or referenced resource entries
    local_xobjs = {
        k
        for k, _, _ in read_subdict_entries(
            doc, owner_xref, "Resources/XObject", max_depth=max_pdf_object_depth
        )
    }
    for xname in sorted(invoked_do_names - local_xobjs):
        if xname not in chain_xobjs:
            continue
        xvt, xvv = chain_xobjs[xname]
        tx = _parse_xref_ref(xvt, xvv)
        if tx is not None and tx in ancestors:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                "Cyclic Form XObject reference detected via inherited /Resources.",
                details={"xref": tx},
            )
        _set_resource_subdict_entry(
            doc,
            owner_xref,
            "XObject",
            xname,
            xvv,
            max_pdf_object_depth=max_pdf_object_depth,
        )

    for cat in _INHERITABLE_RESOURCE_SUBDICTS:
        cat_map = chain_subdicts[cat]
        if not cat_map:
            continue
        local_keys = {
            k
            for k, _, _ in read_subdict_entries(
                doc, owner_xref, f"Resources/{cat}", max_depth=max_pdf_object_depth
            )
        }
        for ename in sorted(referenced_names - local_keys):
            if ename not in cat_map:
                continue
            evt, evv = cat_map[ename]
            if cat == "Pattern":
                px = _parse_xref_ref(evt, evv)
                if px is not None and px in ancestors:
                    raise UnsupportedPdfStructureError(
                        "UNSUPPORTED_PDF_STRUCTURE",
                        "Cyclic Pattern reference detected via inherited /Resources.",
                        details={"xref": px},
                    )
            _set_resource_subdict_entry(
                doc,
                owner_xref,
                cat,
                ename,
                evv,
                max_pdf_object_depth=max_pdf_object_depth,
            )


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
                replacements[tok_idx] = encode_pdf_name(new_name).encode("latin-1")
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


def _decouple_tiling_patterns_on_owner(
    doc: pymupdf.Document,
    owner_xref: int,
    *,
    seen_patterns: Set[int],
    budget: _CloneBudget,
    stats: DecouplingStats,
    max_pdf_object_depth: int,
) -> None:
    """Clone any `/PatternType 1` stream in `owner_xref`'s `/Resources/Pattern` shared across owners."""
    pat_map = _read_tiling_pattern_map(
        doc, owner_xref, max_pdf_object_depth=max_pdf_object_depth
    )
    for pat_name, pat_xref in pat_map.items():
        if pat_xref in seen_patterns:
            new_pat = budget.clone_xref(doc, pat_xref)
            _set_resource_subdict_entry(
                doc,
                owner_xref,
                "Pattern",
                pat_name,
                f"{new_pat} 0 R",
                max_pdf_object_depth=max_pdf_object_depth,
            )
            seen_patterns.add(new_pat)
            stats.cloned_form_xobjects += 1
        else:
            seen_patterns.add(pat_xref)


def prepare_pre_redaction_structure(
    doc: pymupdf.Document,
    *,
    redacted_pages: Optional[Set[int]] = None,
    budget: Optional[_CloneBudget] = None,
    stats: Optional[DecouplingStats] = None,
    max_form_xobject_depth: int = 10,
    max_cloned_xrefs: int = 2048,
    max_pdf_object_depth: int = 64,
) -> DecouplingStats:
    """Materialize inherited `/Resources` and decouple shared `/Contents`, `/Resources`, & Forms across all pages."""
    local_stats = stats if stats is not None else DecouplingStats()
    local_budget = budget if budget is not None else _CloneBudget(max_cloned_xrefs)

    materialize_inherited_page_resources(
        doc,
        budget=local_budget,
        stats=local_stats,
        max_pdf_object_depth=max_pdf_object_depth,
    )

    priority_unredacted = (
        {
            i + 1
            for i in range(doc.page_count)
            if redacted_pages is not None and (i + 1) not in redacted_pages
        }
        if redacted_pages is not None
        else set()
    )
    decouple_shared_content_streams(
        doc,
        redacted_pages=None,
        priority_unredacted_pages=priority_unredacted,
        budget=local_budget,
        stats=local_stats,
    )

    ordered_page_indices = [
        i for i in range(doc.page_count) if (i + 1) in priority_unredacted
    ] + [
        i for i in range(doc.page_count) if (i + 1) not in priority_unredacted
    ]

    seen_res: Set[int] = set()
    seen_xobj_dicts: Set[int] = set()
    seen_props_dicts: Set[int] = set()
    seen_pattern_dicts: Set[int] = set()
    seen_forms: Set[int] = set()
    seen_patterns: Set[int] = set()

    # Wavefront item: (page_idx_or_none, owner_xref, parent_chain, ancestors, form_depth)
    wavefront: List[Tuple[Optional[int], int, Tuple[int, ...], frozenset[int], int]] = [
        (p_idx, doc[p_idx].xref, (), frozenset(), 0) for p_idx in ordered_page_indices
    ]

    while wavefront:
        # Phase A: isolate /Resources (+ subdicts) and materialize inherited parent /Resources
        for _, owner_xref, parent_chain, ancestors, _ in wavefront:
            _ensure_unique_resources_for_owners(
                doc,
                [owner_xref],
                seen_res=seen_res,
                seen_xobj_dicts=seen_xobj_dicts,
                seen_props_dicts=seen_props_dicts,
                seen_pattern_dicts=seen_pattern_dicts,
                budget=local_budget,
                stats=local_stats,
            )
            if parent_chain:
                _materialize_owner_inherited_resources(
                    doc,
                    owner_xref=owner_xref,
                    parent_chain=parent_chain,
                    ancestors=ancestors,
                    max_pdf_object_depth=max_pdf_object_depth,
                )

        # Phase B: decouple immediate child Form XObjects & Tiling Patterns before descending
        next_wavefront: List[Tuple[Optional[int], int, Tuple[int, ...], frozenset[int], int]] = []
        for page_idx, owner_xref, parent_chain, ancestors, form_depth in wavefront:
            page = doc[page_idx] if page_idx is not None else None
            _rewrite_duplicate_invocations_and_clone(
                doc,
                owner_xref=owner_xref,
                page=page,
                target_subtype="/Form",
                seen_xrefs=seen_forms,
                budget=local_budget,
                stats=local_stats,
                max_pdf_object_depth=max_pdf_object_depth,
            )
            _decouple_tiling_patterns_on_owner(
                doc,
                owner_xref,
                seen_patterns=seen_patterns,
                budget=local_budget,
                stats=local_stats,
                max_pdf_object_depth=max_pdf_object_depth,
            )

            next_chain = (owner_xref, *parent_chain)
            seen_children_this_owner: Set[int] = set()
            for child_xref in _read_xobject_map(
                doc, owner_xref, max_pdf_object_depth=max_pdf_object_depth
            ).values():
                if _get_xobject_subtype(doc, child_xref) != "/Form":
                    continue
                if child_xref in ancestors:
                    raise UnsupportedPdfStructureError(
                        "UNSUPPORTED_PDF_STRUCTURE",
                        "Cyclic Form XObject reference detected.",
                        details={"xref": child_xref},
                    )
                next_depth = form_depth + 1
                if next_depth > max_form_xobject_depth:
                    raise UnsupportedPdfStructureError(
                        "UNSUPPORTED_PDF_STRUCTURE",
                        f"Nested Form XObject depth exceeds maximum supported limit ({max_form_xobject_depth}).",
                        details={
                            "max_depth": max_form_xobject_depth,
                            "depth": next_depth,
                            "xref": child_xref,
                        },
                    )
                if child_xref not in seen_children_this_owner:
                    seen_children_this_owner.add(child_xref)
                    next_wavefront.append(
                        (None, child_xref, next_chain, ancestors | {child_xref}, next_depth)
                    )

            for pat_xref in _read_tiling_pattern_map(
                doc, owner_xref, max_pdf_object_depth=max_pdf_object_depth
            ).values():
                if pat_xref in ancestors:
                    raise UnsupportedPdfStructureError(
                        "UNSUPPORTED_PDF_STRUCTURE",
                        "Cyclic Tiling Pattern reference detected.",
                        details={"xref": pat_xref},
                    )
                if len(ancestors) + 1 > max_pdf_object_depth:
                    raise UnsupportedPdfStructureError(
                        "UNSUPPORTED_PDF_STRUCTURE",
                        f"Nested Tiling Pattern depth exceeds maximum supported limit ({max_pdf_object_depth}).",
                    )
                if pat_xref not in seen_children_this_owner:
                    seen_children_this_owner.add(pat_xref)
                    next_wavefront.append(
                        (None, pat_xref, next_chain, ancestors | {pat_xref}, form_depth)
                    )

        wavefront = next_wavefront

    validate_form_xobject_depth(
        doc, max_depth=max_form_xobject_depth, max_pdf_object_depth=max_pdf_object_depth
    )
    return local_stats


def _decouple_image_masks(
    doc: pymupdf.Document,
    image_xrefs: Sequence[int],
    *,
    seen_masks: Set[int],
    budget: _CloneBudget,
    stats: DecouplingStats,
) -> None:
    """Clone any `/SMask` or `/Mask` image stream shared across multiple Image XObjects."""
    seen_all_masks: Set[int] = set(seen_masks)
    for mask_key in ("SMask", "Mask"):
        for img_xref in image_xrefs:
            vt, vv = doc.xref_get_key(img_xref, mask_key)
            mask_xref = _parse_xref_ref(vt, vv)
            if mask_xref is None:
                continue
            if mask_xref in seen_all_masks:
                new_mask = budget.clone_xref(doc, mask_xref)
                doc.xref_set_key(img_xref, mask_key, f"{new_mask} 0 R")
                seen_all_masks.add(new_mask)
                stats.cloned_smasks += 1
            else:
                seen_all_masks.add(mask_xref)


def decouple_shared_xobjects(
    doc: pymupdf.Document,
    *,
    redacted_pages: Optional[Set[int]] = None,
    budget: Optional[_CloneBudget] = None,
    stats: Optional[DecouplingStats] = None,
    pre_prepared: bool = False,
    max_form_xobject_depth: int = 10,
    max_cloned_xrefs: int = 2048,
    max_pdf_object_depth: int = 64,
) -> DecouplingStats:
    """Isolate shared Forms, Images, /SMasks, /Resources, and /Contents for redacted pages (RED-04)."""
    local_stats = stats if stats is not None else DecouplingStats()
    local_budget = budget if budget is not None else _CloneBudget(max_cloned_xrefs=max_cloned_xrefs)

    if not pre_prepared:
        validate_form_xobject_depth(
            doc, max_depth=max_form_xobject_depth, max_pdf_object_depth=max_pdf_object_depth
        )
        if redacted_pages is not None and not redacted_pages:
            return local_stats
        prepare_pre_redaction_structure(
            doc,
            redacted_pages=redacted_pages,
            budget=local_budget,
            stats=local_stats,
            max_form_xobject_depth=max_form_xobject_depth,
            max_cloned_xrefs=max_cloned_xrefs,
            max_pdf_object_depth=max_pdf_object_depth,
        )
    elif redacted_pages is not None and not redacted_pages:
        return local_stats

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

    # 1. Ensure Form XObjects are isolated if not already pre_prepared
    if not pre_prepared:
        processed_form_owners: Set[int] = set()
        max_rounds = local_budget.max_cloned_xrefs + len(target_indices) + max_form_xobject_depth + 2
        for _ in range(max_rounds):
            owners = _collect_owner_subgraph_bfs(
                doc, target_indices, max_pdf_object_depth=max_pdf_object_depth
            )
            _ensure_unique_resources_for_owners(
                doc,
                [ox for _, ox in owners],
                seen_res=seen_res,
                seen_xobj_dicts=seen_xobj_dicts,
                budget=local_budget,
                stats=local_stats,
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
                    budget=local_budget,
                    stats=local_stats,
                    max_pdf_object_depth=max_pdf_object_depth,
                )
                if changed:
                    break
            if not any_new_owner:
                break

    # 2. Refresh owner graph, isolate /Resources, then decouple Images
    owners = _collect_owner_subgraph_bfs(
        doc, target_indices, max_pdf_object_depth=max_pdf_object_depth
    )
    _ensure_unique_resources_for_owners(
        doc,
        [ox for _, ox in owners],
        seen_res=seen_res,
        seen_xobj_dicts=seen_xobj_dicts,
        budget=local_budget,
        stats=local_stats,
    )

    for page_idx, owner_xref in owners:
        page = doc[page_idx] if page_idx is not None else None
        _rewrite_duplicate_invocations_and_clone(
            doc,
            owner_xref=owner_xref,
            page=page,
            target_subtype="/Image",
            seen_xrefs=seen_images,
            budget=local_budget,
            stats=local_stats,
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
        budget=local_budget,
        stats=local_stats,
    )
    return local_stats


__all__ = [
    "DecouplingStats",
    "_CloneBudget",
    "decouple_shared_content_streams",
    "decouple_shared_xobjects",
    "materialize_inherited_page_resources",
    "prepare_pre_redaction_structure",
    "validate_form_xobject_depth",
]
