"""Shared Image XObject, /SMask, /Resources, and Form XObject decoupling (RED-04)."""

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
    find_do_invocations,
    read_subdict_keys,
    serialize_pdf_obj,
    tokenize_content_stream,
)
from app.redaction.validator import UnsupportedPdfStructureError

_XREF_REF_RE = re.compile(r"^\s*(\d+)\s+\d+\s+R\s*$")


@dataclass
class DecouplingStats:
    """Counts of cloned XObjects and resource dictionaries performed during RED-04."""

    cloned_resources_dicts: int = 0
    cloned_form_xobjects: int = 0
    cloned_image_xobjects: int = 0
    cloned_smasks: int = 0
    rewritten_do_invocations: int = 0


def _parse_xref_ref(key_type: str, key_val: str) -> Optional[int]:
    if key_type != "xref":
        return None
    match = _XREF_REF_RE.match(key_val)
    if not match:
        return None
    xref = int(match.group(1))
    return xref if xref > 0 else None


def _clone_xref(doc: pymupdf.Document, src_xref: int) -> int:
    """Allocate a fresh indirect object and copy dictionary/stream contents from src_xref."""
    dst_xref = doc.get_new_xref()
    doc.update_object(dst_xref, "<< >>")
    doc.xref_copy(src_xref, dst_xref)
    return dst_xref


def _set_resource_xobject_entry(
    doc: pymupdf.Document,
    owner_xref: int,
    res_name: str,
    target_xref: int,
) -> None:
    """Update `/Resources/XObject/<res_name>` without multi-hop indirect xref_set_key traps."""
    res_t, res_v = doc.xref_get_key(owner_xref, "Resources")
    container_xref = _parse_xref_ref(res_t, res_v) or owner_xref

    # Always operate directly on `container_xref` so `Resources` is not dereferenced twice
    sub_prefix = "Resources/XObject" if container_xref == owner_xref else "XObject"
    xobj_t, xobj_v = doc.xref_get_key(container_xref, sub_prefix)
    xobj_xref = _parse_xref_ref(xobj_t, xobj_v)
    if xobj_xref is not None:
        doc.xref_set_key(xobj_xref, res_name, f"{target_xref} 0 R")
        return

    # Inline XObject dictionary inside container_xref: rewrite cleanly via PdfObjectParser AST
    parsed = PdfObjectParser(doc.xref_object(container_xref, compressed=False)).parse_value()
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
        if ek == target_key:
            xobj_entry.entries[i] = (target_key, target_val)
            replaced = True
            break
    if not replaced:
        xobj_entry.entries.append((target_key, target_val))

    doc.update_object(container_xref, serialize_pdf_obj(parsed))


def _read_xobject_map(doc: pymupdf.Document, owner_xref: int) -> Dict[str, int]:
    """Return `{resource_name: xobj_xref}` for `/Resources/XObject` entries on owner_xref."""
    key_type, _ = doc.xref_get_key(owner_xref, "Resources/XObject")
    if key_type not in ("dict", "xref"):
        return {}
    keys = read_subdict_keys(doc, owner_xref, "Resources/XObject")
    mapping: Dict[str, int] = {}
    for name in keys:
        vt, vv = doc.xref_get_key(owner_xref, f"Resources/XObject/{name}")
        target = _parse_xref_ref(vt, vv)
        if target is not None:
            mapping[name] = target
    return mapping


def _get_xobject_subtype(doc: pymupdf.Document, xobj_xref: int) -> str:
    vt, vv = doc.xref_get_key(xobj_xref, "Subtype")
    if vt == "name":
        return vv.strip()
    return ""


def _owner_stream_xrefs(doc: pymupdf.Document, page: Optional[pymupdf.Page], owner_xref: int) -> List[int]:
    if page is not None:
        return [int(x) for x in page.get_contents() if int(x) > 0]
    if doc.xref_is_stream(owner_xref):
        return [owner_xref]
    return []


def _unique_resource_name(base_name: str, existing: Set[str]) -> str:
    idx = 1
    while True:
        candidate = f"{base_name}_decoupled_{idx}"
        if candidate not in existing:
            existing.add(candidate)
            return candidate
        idx += 1


def _ensure_unique_resources_for_owners(
    doc: pymupdf.Document,
    owner_xrefs: Sequence[int],
    stats: DecouplingStats,
) -> None:
    """Clone shared indirect `/Resources` and `/Resources/XObject` dicts so edits stay local."""
    seen_res: Set[int] = set()
    for owner in owner_xrefs:
        vt, vv = doc.xref_get_key(owner, "Resources")
        res_xref = _parse_xref_ref(vt, vv)
        if res_xref is None:
            continue
        if res_xref in seen_res:
            new_res = _clone_xref(doc, res_xref)
            doc.xref_set_key(owner, "Resources", f"{new_res} 0 R")
            stats.cloned_resources_dicts += 1
            seen_res.add(new_res)
        else:
            seen_res.add(res_xref)

    seen_xobj_dicts: Set[int] = set()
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
            new_dict = _clone_xref(doc, xobj_dict_xref)
            doc.xref_set_key(target_holder, sub_key, f"{new_dict} 0 R")
            stats.cloned_resources_dicts += 1
            seen_xobj_dicts.add(new_dict)
        else:
            seen_xobj_dicts.add(xobj_dict_xref)


def validate_form_xobject_depth(
    doc: pymupdf.Document,
    *,
    max_depth: int = 10,
) -> None:
    """Fail closed with UNSUPPORTED_PDF_STRUCTURE if Form XObject nesting exceeds max_depth."""

    def _walk(owner_xref: int, depth: int, active_stack: Set[int]) -> None:
        if depth > max_depth:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"Nested Form XObject depth exceeds maximum supported limit ({max_depth}).",
                details={"max_depth": max_depth, "depth": depth, "xref": owner_xref},
            )
        xobj_map = _read_xobject_map(doc, owner_xref)
        for child_xref in xobj_map.values():
            if _get_xobject_subtype(doc, child_xref) != "/Form":
                continue
            if child_xref in active_stack:
                raise UnsupportedPdfStructureError(
                    "UNSUPPORTED_PDF_STRUCTURE",
                    "Cyclic Form XObject reference detected.",
                    details={"xref": child_xref},
                )
            active_stack.add(child_xref)
            _walk(child_xref, depth + 1, active_stack)
            active_stack.remove(child_xref)

    for page_idx in range(doc.page_count):
        page_xref = doc[page_idx].xref
        _walk(page_xref, 0, set())


def _collect_all_owners_in_bfs(doc: pymupdf.Document) -> List[Tuple[Optional[int], int]]:
    """Return `(page_index_or_none, owner_xref)` ordered top-down from pages through Forms."""
    owners: List[Tuple[Optional[int], int]] = []
    queue: List[Tuple[Optional[int], int]] = []
    visited: Set[int] = set()

    for page_idx in range(doc.page_count):
        px = doc[page_idx].xref
        owners.append((page_idx, px))
        queue.append((page_idx, px))
        visited.add(px)

    idx = 0
    while idx < len(queue):
        _, owner_xref = queue[idx]
        idx += 1
        xobj_map = _read_xobject_map(doc, owner_xref)
        for child_xref in xobj_map.values():
            if _get_xobject_subtype(doc, child_xref) == "/Form" and child_xref not in visited:
                visited.add(child_xref)
                owners.append((None, child_xref))
                queue.append((None, child_xref))

    return owners


def _rewrite_duplicate_invocations_and_clone(
    doc: pymupdf.Document,
    *,
    owner_xref: int,
    page: Optional[pymupdf.Page],
    target_subtype: str,
    seen_xrefs: Set[int],
    stats: DecouplingStats,
) -> bool:
    """Decouple shared XObjects and multiple same-owner `Do` calls for target_subtype."""
    changed = False
    xobj_map = _read_xobject_map(doc, owner_xref)
    typed_names = {
        name: xobj_xref
        for name, xobj_xref in xobj_map.items()
        if _get_xobject_subtype(doc, xobj_xref) == target_subtype
    }
    if not typed_names:
        return False

    existing_names = set(xobj_map.keys())
    stream_xrefs = _owner_stream_xrefs(doc, page, owner_xref)
    used_names_in_stream: Set[str] = set()
    first_occurrence_consumed: Set[str] = set()

    # Pass 1: rewrite repeated `/Name Do` occurrences inside streams so each gets a unique name/xref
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
            used_names_in_stream.add(res_name)
            orig_xref = typed_names[res_name]

            if res_name not in first_occurrence_consumed:
                first_occurrence_consumed.add(res_name)
                if orig_xref in seen_xrefs:
                    new_xref = _clone_xref(doc, orig_xref)
                    _set_resource_xobject_entry(doc, owner_xref, res_name, new_xref)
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
                new_xref = _clone_xref(doc, orig_xref)
                new_name = _unique_resource_name(res_name, existing_names)
                _set_resource_xobject_entry(doc, owner_xref, new_name, new_xref)
                seen_xrefs.add(new_xref)
                typed_names[new_name] = new_xref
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

    # Pass 2: decouple unreferenced (alias) entries in /Resources/XObject so no shared xref lingers
    for res_name, orig_xref in list(typed_names.items()):
        if res_name in first_occurrence_consumed:
            continue
        if orig_xref in seen_xrefs:
            new_xref = _clone_xref(doc, orig_xref)
            _set_resource_xobject_entry(doc, owner_xref, res_name, new_xref)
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
    stats: DecouplingStats,
) -> None:
    """Clone any `/SMask` or `/Mask` image stream shared by multiple Image XObjects."""
    for mask_key in ("SMask", "Mask"):
        seen_masks: Set[int] = set()
        for img_xref in image_xrefs:
            vt, vv = doc.xref_get_key(img_xref, mask_key)
            mask_xref = _parse_xref_ref(vt, vv)
            if mask_xref is None:
                continue
            if mask_xref in seen_masks:
                new_mask = _clone_xref(doc, mask_xref)
                doc.xref_set_key(img_xref, mask_key, f"{new_mask} 0 R")
                seen_masks.add(new_mask)
                stats.cloned_smasks += 1
            else:
                seen_masks.add(mask_xref)


def decouple_shared_xobjects(
    doc: pymupdf.Document,
    *,
    max_form_xobject_depth: int = 10,
) -> DecouplingStats:
    """Ensure every page/placement owns independent Form XObjects, Image XObjects, /SMasks, and /Resources."""
    stats = DecouplingStats()
    validate_form_xobject_depth(doc, max_depth=max_form_xobject_depth)

    # 1. Decouple Form XObjects level-by-level top-down so nested hierarchies become tree-like
    seen_forms: Set[int] = set()
    processed_form_owners: Set[int] = set()
    max_rounds = max_form_xobject_depth + 2
    for _ in range(max_rounds):
        owners = _collect_all_owners_in_bfs(doc)
        _ensure_unique_resources_for_owners(doc, [ox for _, ox in owners], stats)
        any_new_owner = False
        for page_idx, owner_xref in owners:
            if owner_xref in processed_form_owners:
                continue
            processed_form_owners.add(owner_xref)
            any_new_owner = True
            page = doc[page_idx] if page_idx is not None else None
            _rewrite_duplicate_invocations_and_clone(
                doc,
                owner_xref=owner_xref,
                page=page,
                target_subtype="/Form",
                seen_xrefs=seen_forms,
                stats=stats,
            )
        if not any_new_owner:
            break

    # 2. Refresh owner graph after Form decoupling, isolate /Resources, then decouple Images
    owners = _collect_all_owners_in_bfs(doc)
    _ensure_unique_resources_for_owners(doc, [ox for _, ox in owners], stats)

    seen_images: Set[int] = set()
    for page_idx, owner_xref in owners:
        page = doc[page_idx] if page_idx is not None else None
        _rewrite_duplicate_invocations_and_clone(
            doc,
            owner_xref=owner_xref,
            page=page,
            target_subtype="/Image",
            seen_xrefs=seen_images,
            stats=stats,
        )

    # 3. Collect all distinct Image XObjects (both from /Resources and page.get_images) and decouple /SMask
    all_image_xrefs: List[int] = []
    seen_collected: Set[int] = set()
    for _, owner_xref in _collect_all_owners_in_bfs(doc):
        for child_xref in _read_xobject_map(doc, owner_xref).values():
            if _get_xobject_subtype(doc, child_xref) == "/Image" and child_xref not in seen_collected:
                seen_collected.add(child_xref)
                all_image_xrefs.append(child_xref)

    _decouple_image_masks(doc, all_image_xrefs, stats)
    return stats


__all__ = [
    "DecouplingStats",
    "decouple_shared_xobjects",
    "validate_form_xobject_depth",
]
