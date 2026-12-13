"""Recursive hidden-data sanitization and safe OCG stripping (RED-05)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

import pymupdf

from app.redaction._stream_tokens import (
    PdfArrayObj,
    PdfDictObj,
    PdfObjectParser,
    PdfRawAtom,
    find_do_invocations,
    read_subdict_keys,
    serialize_pdf_obj,
    tokenize_content_stream,
)
from app.redaction.validator import UnsupportedPdfStructureError

_XREF_REF_RE = re.compile(r"^\s*(\d+)\s+\d+\s+R\s*$")
_MARKED_CONTENT_TEXT_KEYS = frozenset({"/ActualText", "/Alt", "/E", "/Lang"})

_FORBIDDEN_DICT_KEYS = frozenset(
    {
        "/Metadata",
        "/PieceInfo",
        "/AcroForm",
        "/XFA",
        "/EmbeddedFiles",
        "/EmbeddedFile",
        "/Filespec",
        "/EF",
        "/AF",
        "/JavaScript",
        "/JS",
        "/OpenAction",
        "/AA",
        "/URI",
        "/Launch",
        "/GoToR",
        "/GoToE",
        "/SubmitForm",
        "/RichMedia",
        "/Outlines",
        "/StructTreeRoot",
        "/MarkInfo",
        "/ActualText",
        "/Alt",
        "/E",
        "/Lang",
        "/DSS",
        "/Thumb",
        "/OCProperties",
        "/OC",
        "/PageLabels",
        "/Collection",
        "/Perms",
        "/Requirements",
    }
)

_PAGE_FORBIDDEN_KEYS = frozenset({"/Annots", "/B", "/StructParents", "/Thumb"})

_FORBIDDEN_SUBTYPES = frozenset(
    {
        "/Filespec",
        "/EmbeddedFile",
        "/Metadata",
        "/JavaScript",
        "/URI",
        "/Launch",
        "/GoToR",
        "/GoToE",
        "/SubmitForm",
    }
)

_FORBIDDEN_NAMES_SUBKEYS = frozenset({"EmbeddedFiles", "JavaScript", "AP", "Dests", "URLS"})


@dataclass
class SanitizationStats:
    """PII-free counters summarizing RED-05 cleanup actions."""

    removed_annotations: int = 0
    stripped_hidden_ocg_blocks: int = 0
    stripped_marked_content_ops: int = 0
    sanitized_indirect_objects: int = 0
    sanitized_streams: int = 0


# Uses PdfObjectParser / PdfDictObj / PdfArrayObj / PdfRawAtom from _stream_tokens.py


def _parse_xref_ref_val(key_type: str, key_val: str) -> Optional[int]:
    if key_type != "xref":
        return None
    m = _XREF_REF_RE.match(key_val)
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------------------
# OCG hidden-layer analysis & safe removal prior to dropping /OCProperties
# ---------------------------------------------------------------------------


def _resolve_hidden_ocg_xrefs(doc: pymupdf.Document) -> Tuple[Set[int], Set[int]]:
    """Return `(all_ocg_xrefs, hidden_ocg_xrefs)`, failing closed on unsupported OCG features."""
    cat = doc.pdf_catalog()
    oc_type, _ = doc.xref_get_key(cat, "OCProperties")
    if oc_type == "null":
        return set(), set()

    # Reject dynamic Usage Application (/AS) rules on OCProperties that may toggle visibility dynamically
    as_type, as_val = doc.xref_get_key(cat, "OCProperties/D/AS")
    if as_type == "array" and as_val.strip() != "[]":
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_OCG_STRUCTURE",
            "PDF contains /OCProperties/D/AS dynamic usage rules that cannot be safely verified.",
        )

    ocgs_dict = doc.get_ocgs() or {}
    all_ocgs = {int(x) for x in ocgs_dict.keys()}
    layer_info = doc.get_layer() or {}
    hidden_ocgs = {int(x) for x in layer_info.get("off", [])}

    # Cross-check /OCProperties/D/BaseState & /OFF explicitly
    base_type, base_val = doc.xref_get_key(cat, "OCProperties/D/BaseState")
    if base_type == "name" and base_val.strip() == "/OFF":
        on_xrefs = {int(x) for x in layer_info.get("on", [])}
        hidden_ocgs |= (all_ocgs - on_xrefs)

    return all_ocgs, hidden_ocgs


def _classify_oc_target(
    doc: pymupdf.Document,
    target_xref: int,
    *,
    hidden_ocgs: Set[int],
) -> Optional[str]:
    """Return 'hidden', 'visible', or raise on unsupported OCMD expression."""
    t_type, t_val = doc.xref_get_key(target_xref, "Type")
    if t_type != "name":
        return None
    type_name = t_val.strip()
    if type_name == "/OCG":
        return "hidden" if target_xref in hidden_ocgs else "visible"
    if type_name == "/OCMD":
        ve_type, _ = doc.xref_get_key(target_xref, "VE")
        if ve_type != "null":
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_OCG_STRUCTURE",
                "PDF uses unsupported OCMD /VE visibility expression.",
            )
        p_type, p_val = doc.xref_get_key(target_xref, "P")
        policy = p_val.strip() if p_type == "name" else "/AnyOn"
        ocgs_type, ocgs_val = doc.xref_get_key(target_xref, "OCGs")
        referenced: List[int] = []
        if ocgs_type == "xref":
            ref = _parse_xref_ref_val(ocgs_type, ocgs_val)
            if ref is not None:
                referenced.append(ref)
        elif ocgs_type == "array":
            for m in re.finditer(r"(\d+)\s+\d+\s+R", ocgs_val):
                referenced.append(int(m.group(1)))
        if not referenced:
            return "visible"
        hidden_flags = [rx in hidden_ocgs for rx in referenced]
        if policy == "/AnyOn":
            return "hidden" if all(hidden_flags) else "visible"
        if policy == "/AllOn":
            return "hidden" if any(hidden_flags) else "visible"
        if policy == "/AllOff":
            return "hidden" if any(not h for h in hidden_flags) else "visible"
        if policy == "/AnyOff":
            return "hidden" if all(not h for h in hidden_flags) else "visible"
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_OCG_STRUCTURE",
            f"PDF uses unsupported OCMD /P policy {policy!r}.",
        )
    return None


def _strip_hidden_ocg_from_stream(
    raw_bytes: bytes,
    *,
    hidden_prop_names: Set[str],
    all_ocg_prop_names: Set[str],
    hidden_xobj_names: Set[str],
) -> Tuple[bytes, int, int]:
    """Remove `/OC /Prop BDC ... EMC` hidden blocks, strip OC wrappers, and drop hidden `Do` calls."""
    tokens = tokenize_content_stream(raw_bytes)
    if not tokens:
        return raw_bytes, 0, 0

    sig_indices = [i for i, t in enumerate(tokens) if t.kind not in ("ws", "comment")]
    delete_mask = [False] * len(tokens)
    mc_stack: List[Tuple[str, int, int]] = []  # (mode: 'hidden'|'oc_strip'|'keep', start_sig_tok_idx)
    hidden_blocks_removed = 0
    mc_ops_stripped = 0

    def _clear_token_range(tok_start: int, tok_end_incl: int) -> None:
        for k in range(tok_start, tok_end_incl + 1):
            delete_mask[k] = True

    for s_pos, tok_idx in enumerate(sig_indices):
        tok = tokens[tok_idx]
        if tok.kind != "word":
            continue

        if tok.raw == b"BDC" and s_pos >= 2:
            t_prop = tokens[sig_indices[s_pos - 1]]
            t_tag = tokens[sig_indices[s_pos - 2]]
            if t_tag.kind == "name" and t_tag.text == "/OC" and t_prop.kind == "name":
                prop_name = t_prop.text.lstrip("/")
                if prop_name in hidden_prop_names:
                    mc_stack.append(("hidden", sig_indices[s_pos - 2], tok_idx))
                    continue
                if prop_name in all_ocg_prop_names:
                    mc_stack.append(("oc_strip", sig_indices[s_pos - 2], tok_idx))
                    continue
            mc_stack.append(("keep", tok_idx, tok_idx))
        elif tok.raw == b"BMC":
            mc_stack.append(("keep", tok_idx, tok_idx))
        elif tok.raw == b"EMC":
            if mc_stack:
                mode, open_start, open_end = mc_stack.pop()
                if mode == "hidden":
                    _clear_token_range(open_start, tok_idx)
                    hidden_blocks_removed += 1
                elif mode == "oc_strip":
                    _clear_token_range(open_start, open_end)
                    delete_mask[tok_idx] = True
                    mc_ops_stripped += 1

    # Also drop `/HiddenXObj Do` invocations for XObjects attached to hidden OCGs
    if hidden_xobj_names:
        for tok_idx, res_name in find_do_invocations(tokens):
            if res_name in hidden_xobj_names:
                delete_mask[tok_idx] = True
                # Mark matching `Do` token after whitespace/comment
                for next_idx in range(tok_idx + 1, len(tokens)):
                    if tokens[next_idx].kind in ("ws", "comment"):
                        continue
                    if tokens[next_idx].kind == "word" and tokens[next_idx].raw == b"Do":
                        delete_mask[next_idx] = True
                    break

    if not any(delete_mask):
        return raw_bytes, 0, 0

    rebuilt = b"".join(tok.raw for i, tok in enumerate(tokens) if not delete_mask[i])
    return rebuilt, hidden_blocks_removed, mc_ops_stripped


def _strip_marked_content_text_keys_in_stream(raw_bytes: bytes) -> Tuple[bytes, int]:
    """Remove `/ActualText`, `/Alt`, `/E`, `/Lang` key-value pairs inside inline dicts in streams."""
    tokens = tokenize_content_stream(raw_bytes)
    if not tokens:
        return raw_bytes, 0

    sig_indices = [i for i, t in enumerate(tokens) if t.kind not in ("ws", "comment")]
    delete_mask = [False] * len(tokens)
    removed = 0
    dict_depth = 0
    s_pos = 0
    num_sig = len(sig_indices)

    while s_pos < num_sig:
        tok_idx = sig_indices[s_pos]
        tok = tokens[tok_idx]
        if tok.kind == "delim" and tok.raw == b"<<":
            dict_depth += 1
        elif tok.kind == "delim" and tok.raw == b">>":
            dict_depth = max(0, dict_depth - 1)
        elif dict_depth > 0 and tok.kind == "name" and tok.text in _MARKED_CONTENT_TEXT_KEYS:
            # Determine span of the value following this key
            val_start_pos = s_pos + 1
            if val_start_pos < num_sig:
                val_tok = tokens[sig_indices[val_start_pos]]
                end_pos = val_start_pos
                if val_tok.kind == "delim" and val_tok.raw in (b"[", b"<<"):
                    open_b = val_tok.raw
                    close_b = b"]" if open_b == b"[" else b">>"
                    nested = 1
                    end_pos += 1
                    while end_pos < num_sig and nested > 0:
                        nt = tokens[sig_indices[end_pos]]
                        if nt.kind == "delim" and nt.raw == open_b:
                            nested += 1
                        elif nt.kind == "delim" and nt.raw == close_b:
                            nested -= 1
                        end_pos += 1
                    end_pos -= 1
                start_raw_idx = tok_idx
                end_raw_idx = sig_indices[end_pos]
                for k in range(start_raw_idx, end_raw_idx + 1):
                    delete_mask[k] = True
                # Preserve whitespace separator only if needed; also remove intervening ws
                removed += 1
                s_pos = end_pos + 1
                continue
        s_pos += 1

    if removed == 0:
        return raw_bytes, 0

    rebuilt = b"".join(tok.raw for i, tok in enumerate(tokens) if not delete_mask[i])
    return rebuilt, removed


def _sanitize_ocgs_and_streams(doc: pymupdf.Document, stats: SanitizationStats) -> None:
    """Strip hidden OCG content before Catalog/OCProperties deletion and purge marked-content keys."""
    all_ocgs, hidden_ocgs = _resolve_hidden_ocg_xrefs(doc)

    # Identify any XObjects attached directly to hidden OCGs or OCMDs
    hidden_xobj_xrefs: Set[int] = set()
    for xref in range(1, doc.xref_length()):
        vt, vv = doc.xref_get_key(xref, "Subtype")
        if vt == "name" and vv.strip() in ("/Image", "/Form"):
            oc_t, oc_v = doc.xref_get_key(xref, "OC")
            oc_ref = _parse_xref_ref_val(oc_t, oc_v)
            if oc_ref is not None and _classify_oc_target(doc, oc_ref, hidden_ocgs=hidden_ocgs) == "hidden":
                hidden_xobj_xrefs.add(xref)

    # Collect owners (pages + Form XObjects)
    owners: List[Tuple[Optional[int], int]] = [(i, doc[i].xref) for i in range(doc.page_count)]
    for xref in range(1, doc.xref_length()):
        vt, vv = doc.xref_get_key(xref, "Subtype")
        if vt == "name" and vv.strip() == "/Form":
            owners.append((None, xref))

    for page_idx, owner_xref in owners:
        hidden_props: Set[str] = set()
        all_ocg_props: Set[str] = set()

        pt, _ = doc.xref_get_key(owner_xref, "Resources/Properties")
        if pt in ("dict", "xref"):
            for pname in read_subdict_keys(doc, owner_xref, "Resources/Properties"):
                vt, vv = doc.xref_get_key(owner_xref, f"Resources/Properties/{pname}")
                prop_ref = _parse_xref_ref_val(vt, vv)
                if prop_ref is not None:
                    status = _classify_oc_target(doc, prop_ref, hidden_ocgs=hidden_ocgs)
                    if status is not None:
                        all_ocg_props.add(pname)
                        if status == "hidden":
                            hidden_props.add(pname)
                elif all_ocgs and f"/OCG" in vv:
                    hidden_props.add(pname)
                    all_ocg_props.add(pname)

        hidden_xobj_names: Set[str] = set()
        xt, _ = doc.xref_get_key(owner_xref, "Resources/XObject")
        if xt in ("dict", "xref"):
            for xname in read_subdict_keys(doc, owner_xref, "Resources/XObject"):
                vt, vv = doc.xref_get_key(owner_xref, f"Resources/XObject/{xname}")
                xref_num = _parse_xref_ref_val(vt, vv)
                if xref_num in hidden_xobj_xrefs:
                    hidden_xobj_names.add(xname)

        stream_xrefs = (
            [int(x) for x in doc[page_idx].get_contents() if int(x) > 0]
            if page_idx is not None
            else ([owner_xref] if doc.xref_is_stream(owner_xref) else [])
        )
        for sx in stream_xrefs:
            raw_bytes = doc.xref_stream(sx)
            if not raw_bytes:
                continue
            updated, h_cnt, mc_cnt = _strip_hidden_ocg_from_stream(
                raw_bytes,
                hidden_prop_names=hidden_props,
                all_ocg_prop_names=all_ocg_props,
                hidden_xobj_names=hidden_xobj_names,
            )
            stats.stripped_hidden_ocg_blocks += h_cnt
            stats.stripped_marked_content_ops += mc_cnt

            updated2, key_cnt = _strip_marked_content_text_keys_in_stream(updated)
            stats.stripped_marked_content_ops += key_cnt
            if updated2 != raw_bytes:
                doc.update_stream(sx, updated2, new=False)
                stats.sanitized_streams += 1


# ---------------------------------------------------------------------------
# Recursive AST sanitizer across Catalog, Pages, Resources, XObjects, Fonts
# ---------------------------------------------------------------------------


def _scrub_ast_value(
    val: Any,
    *,
    extra_forbidden: frozenset[str] = frozenset(),
    ocg_xrefs: frozenset[int] = frozenset(),
) -> Tuple[Any, bool]:
    """Recursively strip forbidden keys from `PdfDictObj` and nested `PdfArrayObj`s."""
    if isinstance(val, PdfDictObj):
        changed = False
        new_entries: List[Tuple[str, Any]] = []
        for k, v in val.entries:
            if k in _FORBIDDEN_DICT_KEYS or k in extra_forbidden or k == "/Annots":
                changed = True
                continue
            if k == "/Properties" and isinstance(v, PdfDictObj) and ocg_xrefs:
                kept_props: List[Tuple[str, Any]] = []
                for pk, pv in v.entries:
                    ref_m = _XREF_REF_RE.match(pv.text) if isinstance(pv, PdfRawAtom) else None
                    if ref_m and int(ref_m.group(1)) in ocg_xrefs:
                        changed = True
                        continue
                    cleaned_pv, pv_changed = _scrub_ast_value(pv, ocg_xrefs=ocg_xrefs)
                    if pv_changed:
                        changed = True
                    kept_props.append((pk, cleaned_pv))
                if not kept_props:
                    changed = True
                    continue
                new_entries.append((k, PdfDictObj(kept_props)))
                continue

            cleaned_v, v_changed = _scrub_ast_value(v, ocg_xrefs=ocg_xrefs)
            if v_changed:
                changed = True
            if k == "/Names" and isinstance(cleaned_v, PdfDictObj):
                sub_entries = [
                    (sk, sv)
                    for sk, sv in cleaned_v.entries
                    if sk.lstrip("/") not in _FORBIDDEN_NAMES_SUBKEYS
                ]
                if len(sub_entries) != len(cleaned_v.entries):
                    changed = True
                cleaned_v = PdfDictObj(sub_entries)
                if not cleaned_v.entries:
                    changed = True
                    continue
            new_entries.append((k, cleaned_v))
        return PdfDictObj(new_entries), changed

    if isinstance(val, PdfArrayObj):
        changed = False
        new_items: List[Any] = []
        for item in val.items:
            cleaned_item, item_changed = _scrub_ast_value(item, ocg_xrefs=ocg_xrefs)
            if item_changed:
                changed = True
            new_items.append(cleaned_item)
        return PdfArrayObj(new_items), changed

    return val, False


def _sanitize_indirect_objects_ast(
    doc: pymupdf.Document,
    stats: SanitizationStats,
    *,
    ocg_xrefs: frozenset[int],
) -> None:
    """Walk every indirect PDF object and strip forbidden metadata/active/hidden keys."""
    for xref in range(1, doc.xref_length()):
        try:
            obj_src = doc.xref_object(xref, compressed=False)
        except Exception:
            continue
        stripped_src = obj_src.strip()
        if not stripped_src or stripped_src in ("null", "endobj"):
            continue
        if not stripped_src.startswith("<<"):
            continue

        try:
            parsed = PdfObjectParser(stripped_src).parse_value()
        except ValueError:
            continue
        if not isinstance(parsed, PdfDictObj):
            continue

        # Neutralize orphan forbidden objects (Filespec, EmbeddedFile, Metadata, active Action, OCG)
        type_val = next((v.text for k, v in parsed.entries if k == "/Type" and isinstance(v, PdfRawAtom)), "")
        sub_val = next((v.text for k, v in parsed.entries if k == "/Subtype" and isinstance(v, PdfRawAtom)), "")
        act_s_val = next((v.text for k, v in parsed.entries if k == "/S" and isinstance(v, PdfRawAtom)), "")

        if (
            type_val in ("/Filespec", "/EmbeddedFile", "/Metadata", "/StructTreeRoot", "/Outlines", "/OCG", "/OCMD")
            or sub_val in _FORBIDDEN_SUBTYPES
            or act_s_val in _FORBIDDEN_SUBTYPES
        ):
            if not doc.xref_is_stream(xref):
                doc.update_object(xref, "<< >>")
                stats.sanitized_indirect_objects += 1
                continue

        extra = _PAGE_FORBIDDEN_KEYS if type_val == "/Page" else frozenset()
        cleaned, changed = _scrub_ast_value(
            parsed,
            extra_forbidden=extra,
            ocg_xrefs=ocg_xrefs,
        )
        if isinstance(cleaned, PdfDictObj) and any(
            k.lstrip("/") in _FORBIDDEN_NAMES_SUBKEYS for k, _ in cleaned.entries
        ):
            filtered = [
                (k, v)
                for k, v in cleaned.entries
                if k.lstrip("/") not in _FORBIDDEN_NAMES_SUBKEYS
            ]
            if len(filtered) != len(cleaned.entries):
                cleaned = PdfDictObj(filtered)
                changed = True

        # Strip /Properties dictionary referenced directly if all entries pointed to OCGs
        if ocg_xrefs and isinstance(cleaned, PdfDictObj) and cleaned.entries and all(
            isinstance(v, PdfRawAtom)
            and bool(_XREF_REF_RE.match(v.text))
            and int(_XREF_REF_RE.match(v.text).group(1)) in ocg_xrefs  # type: ignore[union-attr]
            for _, v in cleaned.entries
        ):
            cleaned = PdfDictObj([])
            changed = True

        if changed:
            doc.update_object(xref, serialize_pdf_obj(cleaned))
            stats.sanitized_indirect_objects += 1


def sanitize_hidden_data(doc: pymupdf.Document) -> SanitizationStats:
    """Purge all hidden data, active content, metadata, annotations, and hidden OCGs (RED-05)."""
    stats = SanitizationStats()

    # Record all OCG/OCMD xrefs before stripping streams & properties
    ocg_xref_set: Set[int] = set(int(x) for x in (doc.get_ocgs() or {}).keys())
    for xref in range(1, doc.xref_length()):
        vt, vv = doc.xref_get_key(xref, "Type")
        if vt == "name" and vv.strip() in ("/OCG", "/OCMD"):
            ocg_xref_set.add(xref)

    # 1. Strip hidden OCG content streams and stream-inline marked-content text keys
    _sanitize_ocgs_and_streams(doc, stats)

    # 2. Delete every annotation and form widget across all pages before catalog scrubbing
    for page_idx in range(doc.page_count):
        page = doc[page_idx]
        annots = list(page.annots() or [])
        for annot in annots:
            page.delete_annot(annot)
            stats.removed_annotations += 1
        widgets = list(page.widgets() or [])
        for widget in widgets:
            page.delete_widget(widget)
            stats.removed_annotations += 1

    # 3. Run PyMuPDF's scrub with redactions=False and hidden_text=False so per-region
    # redaction handles overlapping 3 Tr OCR layers without destroying safe searchable text.
    doc.scrub(
        attached_files=True,
        clean_pages=False,
        embedded_files=True,
        hidden_text=False,
        javascript=True,
        metadata=True,
        redactions=False,
        redact_images=pymupdf.PDF_REDACT_IMAGE_NONE,
        remove_links=True,
        reset_fields=True,
        reset_responses=True,
        thumbnails=True,
        xml_metadata=True,
    )

    # 4. Clear document metadata, XML XMP, outline TOC, and trailer /Info reference
    doc.set_metadata({})
    try:
        doc.del_xml_metadata()
    except Exception:
        pass
    doc.set_toc([])
    doc.xref_set_key(-1, "Info", "null")

    # 5. Recursively purge remaining keys across Catalog, Pages, XObjects, and Fonts
    _sanitize_indirect_objects_ast(doc, stats, ocg_xrefs=frozenset(ocg_xref_set))
    return stats


__all__ = [
    "SanitizationStats",
    "sanitize_hidden_data",
]
