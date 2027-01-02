"""Pre-redaction OCG/annot cleanup and role-aware recursive hidden-data sanitization (RED-05)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import pymupdf

from app.redaction._stream_tokens import (
    PdfArrayObj,
    PdfDictObj,
    PdfObjectParser,
    PdfRawAtom,
    StreamToken,
    decode_pdf_name,
    find_do_invocations,
    read_subdict_entries,
    serialize_pdf_obj,
    strip_pdf_name_slash,
    tokenize_content_stream,
    write_pdf_dict_object,
)
from app.redaction.validator import UnsupportedPdfStructureError

_XREF_REF_RE = re.compile(r"^\s*(\d+)\s+\d+\s+R\s*$")
_MARKED_CONTENT_TEXT_KEYS = frozenset({"/ActualText", "/Alt", "/E", "/Lang"})
_RESOURCE_MAP_CATEGORIES = frozenset(
    {
        "/ExtGState",
        "/ColorSpace",
        "/Pattern",
        "/Shading",
        "/XObject",
        "/Font",
        "/Properties",
    }
)

_FORBIDDEN_GENERIC_KEYS = frozenset(
    {
        "/Metadata",
        "/PieceInfo",
        "/Annots",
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
        "/StructParents",
        "/ActualText",
        "/Alt",
        "/E",
        "/Lang",
        "/DSS",
        "/Thumb",
        "/OCProperties",
        "/OC",
        "/Alternates",
        "/PageLabels",
        "/Collection",
        "/B",
        "/Perms",
        "/Requirements",
    }
)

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

_FORBIDDEN_NAMES_SUBKEYS = frozenset(
    {"/EmbeddedFiles", "/JavaScript", "/AP", "/Dests", "/URLS"}
)
_ALLOWED_TRAILER_KEYS = frozenset({"Root", "Size", "ID"})


@dataclass
class SanitizationStats:
    """PII-free counters summarizing RED-05 pre- and post-redaction cleanup actions."""

    removed_annotations: int = 0
    stripped_hidden_ocg_blocks: int = 0
    removed_hidden_xobjects: int = 0
    stripped_marked_content_ops: int = 0
    sanitized_indirect_objects: int = 0
    sanitized_streams: int = 0


def _parse_xref_ref_val(key_type: str, key_val: str) -> Optional[int]:
    if key_type != "xref":
        return None
    m = _XREF_REF_RE.match(key_val)
    if not m:
        return None
    xref = int(m.group(1))
    return xref if xref > 0 else None


def _extract_ocg_xrefs_from_array(arr: PdfArrayObj) -> List[int]:
    """Extract indirect OCG/Config references from a parsed PDF array, failing closed on inline dicts."""
    out: List[int] = []
    for item in arr.items:
        if isinstance(item, PdfRawAtom):
            m = _XREF_REF_RE.match(item.text)
            if m:
                out.append(int(m.group(1)))
                continue
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_OCG_STRUCTURE",
            "Inline dictionary or non-reference entry in OCG array is unsupported.",
        )
    return out


def _parse_xref_refs_from_container(
    doc: pymupdf.Document,
    val_type: str,
    val_str: str,
    *,
    max_pdf_object_depth: int,
) -> List[int]:
    """Extract indirect xrefs from an xref, inline array, or indirect array (failing closed)."""
    if val_type == "xref":
        ref = _parse_xref_ref_val(val_type, val_str)
        if ref is None:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_OCG_STRUCTURE",
                "Malformed indirect reference in OCG container.",
            )
        target_src = doc.xref_object(ref, compressed=False).strip()
        if target_src.startswith("["):
            parsed = PdfObjectParser(target_src, max_depth=max_pdf_object_depth).parse_value()
            if not isinstance(parsed, PdfArrayObj):
                raise UnsupportedPdfStructureError(
                    "UNSUPPORTED_OCG_STRUCTURE",
                    "Malformed indirect OCG array structure.",
                )
            return _extract_ocg_xrefs_from_array(parsed)
        return [ref]
    if val_type == "array":
        parsed = PdfObjectParser(val_str, max_depth=max_pdf_object_depth).parse_value()
        if not isinstance(parsed, PdfArrayObj):
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_OCG_STRUCTURE",
                "Malformed OCG array structure.",
            )
        return _extract_ocg_xrefs_from_array(parsed)
    raise UnsupportedPdfStructureError(
        "UNSUPPORTED_OCG_STRUCTURE",
        f"Unsupported OCG container type {val_type!r}.",
    )


# ---------------------------------------------------------------------------
# OCG hidden-layer analysis & multi-stream removal (runs BEFORE apply_redactions)
# ---------------------------------------------------------------------------


def _resolve_hidden_ocg_xrefs(
    doc: pymupdf.Document,
    *,
    max_pdf_object_depth: int,
) -> Tuple[Set[int], Set[int]]:
    """Return `(all_ocg_xrefs, hidden_ocg_xrefs)`, failing closed on dynamic/unsupported rules."""
    cat = doc.pdf_catalog()
    oc_type, oc_val = doc.xref_get_key(cat, "OCProperties")
    if oc_type == "null":
        ocg_fallback: Set[int] = set()
        for xref in range(1, doc.xref_length()):
            vt, vv = doc.xref_get_key(xref, "Type")
            if vt == "name" and decode_pdf_name(vv.strip()) in ("/OCG", "/OCMD"):
                ocg_fallback.add(xref)
        return ocg_fallback, set()

    # Reject dynamic /AS usage rules (inline OR indirect array!) and alternative /Configs
    as_type, as_val = doc.xref_get_key(cat, "OCProperties/D/AS")
    if as_type != "null":
        if as_type == "xref":
            as_xref = _parse_xref_ref_val(as_type, as_val)
            if as_xref is None:
                raise UnsupportedPdfStructureError(
                    "UNSUPPORTED_OCG_STRUCTURE",
                    "Malformed /OCProperties/D/AS reference.",
                )
            as_obj = PdfObjectParser(
                doc.xref_object(as_xref, compressed=False), max_depth=max_pdf_object_depth
            ).parse_value()
            if not isinstance(as_obj, PdfArrayObj) or len(as_obj.items) > 0:
                raise UnsupportedPdfStructureError(
                    "UNSUPPORTED_OCG_STRUCTURE",
                    "PDF contains indirect /OCProperties/D/AS dynamic usage rules.",
                )
        elif as_type == "array":
            as_obj = PdfObjectParser(as_val, max_depth=max_pdf_object_depth).parse_value()
            if not isinstance(as_obj, PdfArrayObj) or len(as_obj.items) > 0:
                raise UnsupportedPdfStructureError(
                    "UNSUPPORTED_OCG_STRUCTURE",
                    "PDF contains /OCProperties/D/AS dynamic usage rules.",
                )
        else:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_OCG_STRUCTURE",
                f"Unsupported /OCProperties/D/AS type {as_type!r}.",
            )

    cfg_type, cfg_val = doc.xref_get_key(cat, "OCProperties/Configs")
    if cfg_type != "null":
        cfg_refs = _parse_xref_refs_from_container(
            doc, cfg_type, cfg_val, max_pdf_object_depth=max_pdf_object_depth
        )
        if cfg_refs:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_OCG_STRUCTURE",
                "PDF contains /OCProperties/Configs alternative layer configurations.",
            )

    ocgs_dict = doc.get_ocgs() or {}
    all_ocgs: Set[int] = {int(x) for x in ocgs_dict.keys()}
    ocgs_arr_t, ocgs_arr_v = doc.xref_get_key(cat, "OCProperties/OCGs")
    if ocgs_arr_t in ("array", "xref"):
        all_ocgs.update(
            _parse_xref_refs_from_container(
                doc, ocgs_arr_t, ocgs_arr_v, max_pdf_object_depth=max_pdf_object_depth
            )
        )
    for xref in range(1, doc.xref_length()):
        vt, vv = doc.xref_get_key(xref, "Type")
        if vt == "name" and decode_pdf_name(vv.strip()) == "/OCG":
            all_ocgs.add(xref)

    layer_info = doc.get_layer() or {}
    hidden_ocgs = {int(x) for x in layer_info.get("off", [])}

    off_t, off_v = doc.xref_get_key(cat, "OCProperties/D/OFF")
    if off_t in ("array", "xref"):
        hidden_ocgs.update(
            _parse_xref_refs_from_container(
                doc, off_t, off_v, max_pdf_object_depth=max_pdf_object_depth
            )
        )

    on_explicit: Set[int] = {int(x) for x in layer_info.get("on", [])}
    on_t, on_v = doc.xref_get_key(cat, "OCProperties/D/ON")
    if on_t in ("array", "xref"):
        on_explicit.update(
            _parse_xref_refs_from_container(
                doc, on_t, on_v, max_pdf_object_depth=max_pdf_object_depth
            )
        )

    base_type, base_val = doc.xref_get_key(cat, "OCProperties/D/BaseState")
    if base_type == "name" and decode_pdf_name(base_val.strip()) == "/OFF":
        hidden_ocgs |= all_ocgs - on_explicit

    return all_ocgs, hidden_ocgs


def _classify_oc_dict(
    doc: pymupdf.Document,
    dict_obj: PdfDictObj,
    *,
    xref_if_indirect: Optional[int],
    hidden_ocgs: Set[int],
    max_pdf_object_depth: int,
) -> Optional[str]:
    """Classify parsed `/OCG` or `/OCMD` dict as `'hidden'`, `'visible'`, or None."""
    entries = {decode_pdf_name(k): v for k, v in dict_obj.entries}
    type_atom = entries.get("/Type")
    if not isinstance(type_atom, PdfRawAtom):
        return None
    type_name = decode_pdf_name(type_atom.text)

    if type_name == "/OCG":
        if xref_if_indirect is None:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_OCG_STRUCTURE",
                "Inline /OCG dictionary without indirect reference is unsupported.",
            )
        return "hidden" if xref_if_indirect in hidden_ocgs else "visible"

    if type_name == "/OCMD":
        if "/VE" in entries:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_OCG_STRUCTURE",
                "PDF uses unsupported OCMD /VE visibility expression.",
            )
        p_atom = entries.get("/P")
        policy = decode_pdf_name(p_atom.text) if isinstance(p_atom, PdfRawAtom) else "/AnyOn"
        ocgs_entry = entries.get("/OCGs")
        referenced: List[int] = []
        if isinstance(ocgs_entry, PdfRawAtom):
            m = _XREF_REF_RE.match(ocgs_entry.text)
            if m:
                ref_num = int(m.group(1))
                ref_src = doc.xref_object(ref_num, compressed=False).strip()
                if ref_src.startswith("["):
                    arr = PdfObjectParser(
                        ref_src, max_depth=max_pdf_object_depth
                    ).parse_value()
                    if not isinstance(arr, PdfArrayObj):
                        raise UnsupportedPdfStructureError(
                            "UNSUPPORTED_OCG_STRUCTURE",
                            "Invalid indirect /OCMD /OCGs array.",
                        )
                    for item in arr.items:
                        if isinstance(item, PdfRawAtom):
                            rm = _XREF_REF_RE.match(item.text)
                            if rm:
                                referenced.append(int(rm.group(1)))
                else:
                    referenced.append(ref_num)
        elif isinstance(ocgs_entry, PdfArrayObj):
            for item in ocgs_entry.items:
                if isinstance(item, PdfRawAtom):
                    rm = _XREF_REF_RE.match(item.text)
                    if rm:
                        referenced.append(int(rm.group(1)))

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


def _classify_oc_key_value(
    doc: pymupdf.Document,
    val_type: str,
    val_str: str,
    *,
    hidden_ocgs: Set[int],
    max_pdf_object_depth: int,
) -> Optional[str]:
    """Classify an indirect xref OR inline `/OCG`/`/OCMD` dictionary."""
    if val_type == "xref":
        ref = _parse_xref_ref_val(val_type, val_str)
        if ref is None:
            return None
        raw_obj = doc.xref_object(ref, compressed=False).strip()
        if not raw_obj.startswith("<<"):
            return None
        parsed = PdfObjectParser(raw_obj, max_depth=max_pdf_object_depth).parse_value()
        if not isinstance(parsed, PdfDictObj):
            return None
        return _classify_oc_dict(
            doc,
            parsed,
            xref_if_indirect=ref,
            hidden_ocgs=hidden_ocgs,
            max_pdf_object_depth=max_pdf_object_depth,
        )
    if val_type == "dict":
        parsed = PdfObjectParser(val_str, max_depth=max_pdf_object_depth).parse_value()
        if not isinstance(parsed, PdfDictObj):
            return None
        return _classify_oc_dict(
            doc,
            parsed,
            xref_if_indirect=None,
            hidden_ocgs=hidden_ocgs,
            max_pdf_object_depth=max_pdf_object_depth,
        )
    return None


def _delete_xobject_entry_from_owner(
    doc: pymupdf.Document,
    owner_xref: int,
    target_res_name: str,
    *,
    max_pdf_object_depth: int,
) -> None:
    """Remove an entry (matching decoded PDF name) from `/Resources/XObject` on owner_xref."""
    rt, rv = doc.xref_get_key(owner_xref, "Resources")
    res_xref = _parse_xref_ref_val(rt, rv)
    container = res_xref if res_xref is not None else owner_xref
    sub_prefix = "Resources/XObject" if res_xref is None else "XObject"
    xt, xv = doc.xref_get_key(container, sub_prefix)
    xobj_xref = _parse_xref_ref_val(xt, xv)

    target_owner = xobj_xref if xobj_xref is not None else container
    raw_src = doc.xref_object(target_owner, compressed=False).strip()
    if not raw_src.startswith("<<"):
        return
    old_parsed = PdfObjectParser(raw_src, max_depth=max_pdf_object_depth).parse_value()
    parsed = PdfObjectParser(raw_src, max_depth=max_pdf_object_depth).parse_value()
    if not isinstance(old_parsed, PdfDictObj) or not isinstance(parsed, PdfDictObj):
        return

    if xobj_xref is not None:
        dict_to_edit = parsed
    else:
        res_dict = parsed
        if res_xref is None:
            res_val = next(
                (v for k, v in parsed.entries if decode_pdf_name(k) == "/Resources"), None
            )
            if not isinstance(res_val, PdfDictObj):
                return
            res_dict = res_val
        xobj_val = next(
            (v for k, v in res_dict.entries if decode_pdf_name(k) == "/XObject"), None
        )
        if not isinstance(xobj_val, PdfDictObj):
            return
        dict_to_edit = xobj_val

    new_entries = [
        (k, v)
        for k, v in dict_to_edit.entries
        if strip_pdf_name_slash(decode_pdf_name(k)) != target_res_name
    ]
    if len(new_entries) != len(dict_to_edit.entries):
        dict_to_edit.entries = new_entries
        write_pdf_dict_object(doc, target_owner, old_parsed, parsed)


def _remove_ocg_props_from_owner(
    doc: pymupdf.Document,
    owner_xref: int,
    ocg_prop_names: Set[str],
    *,
    max_pdf_object_depth: int,
) -> None:
    """Remove only OCG/OCMD entries from `/Resources/Properties`, keeping mixed non-OCG props."""
    if not ocg_prop_names:
        return
    rt, rv = doc.xref_get_key(owner_xref, "Resources")
    res_xref = _parse_xref_ref_val(rt, rv)
    container = res_xref if res_xref is not None else owner_xref
    sub_prefix = "Resources/Properties" if res_xref is None else "Properties"
    pt, pv = doc.xref_get_key(container, sub_prefix)
    props_xref = _parse_xref_ref_val(pt, pv)

    target_owner = props_xref if props_xref is not None else container
    raw_src = doc.xref_object(target_owner, compressed=False).strip()
    if not raw_src.startswith("<<"):
        return
    old_parsed = PdfObjectParser(raw_src, max_depth=max_pdf_object_depth).parse_value()
    parsed = PdfObjectParser(raw_src, max_depth=max_pdf_object_depth).parse_value()
    if not isinstance(old_parsed, PdfDictObj) or not isinstance(parsed, PdfDictObj):
        return

    if props_xref is not None:
        dict_to_edit = parsed
    else:
        res_dict = parsed
        if res_xref is None:
            res_val = next(
                (v for k, v in parsed.entries if decode_pdf_name(k) == "/Resources"), None
            )
            if not isinstance(res_val, PdfDictObj):
                return
            res_dict = res_val
        p_val = next(
            (v for k, v in res_dict.entries if decode_pdf_name(k) == "/Properties"), None
        )
        if not isinstance(p_val, PdfDictObj):
            return
        dict_to_edit = p_val

    kept = [
        (k, v)
        for k, v in dict_to_edit.entries
        if strip_pdf_name_slash(decode_pdf_name(k)) not in ocg_prop_names
    ]
    if len(kept) != len(dict_to_edit.entries):
        dict_to_edit.entries = kept
        write_pdf_dict_object(doc, target_owner, old_parsed, parsed)


def _strip_ocg_across_stream_sequence(
    doc: pymupdf.Document,
    streams: Sequence[Tuple[int, bytes]],
    *,
    hidden_props: Set[str],
    all_ocg_props: Set[str],
    hidden_xobj_names: Set[str],
    hidden_ocgs: Set[int],
    max_pdf_object_depth: int,
) -> Tuple[List[bytes], int, int]:
    """Process all streams in an owner's `/Contents` sequence as ONE marked-content stream."""
    tokenized: List[List[StreamToken]] = [tokenize_content_stream(raw) for _, raw in streams]
    delete_masks: List[List[bool]] = [[False] * len(toks) for toks in tokenized]

    # Build linear stream of significant (non-ws, non-comment) tokens across streams
    flat_sig: List[Tuple[int, int, StreamToken]] = []
    for s_idx, toks in enumerate(tokenized):
        for t_idx, tok in enumerate(toks):
            if tok.kind not in ("ws", "comment"):
                flat_sig.append((s_idx, t_idx, tok))

    def _delete_range(
        start_s: int,
        start_t: int,
        end_s: int,
        end_t: int,
    ) -> None:
        if start_s == end_s:
            for ti in range(start_t, end_t + 1):
                delete_masks[start_s][ti] = True
            return
        for ti in range(start_t, len(tokenized[start_s])):
            delete_masks[start_s][ti] = True
        for si in range(start_s + 1, end_s):
            for ti in range(len(tokenized[si])):
                delete_masks[si][ti] = True
        for ti in range(0, end_t + 1):
            delete_masks[end_s][ti] = True

    mc_stack: List[Tuple[str, int, int, int, int]] = []
    hidden_blocks_removed = 0
    mc_ops_stripped = 0

    for f_pos, (s_idx, t_idx, tok) in enumerate(flat_sig):
        if tok.kind != "word":
            continue

        if tok.raw in (b"BDC", b"DP") and f_pos >= 2:
            op_is_dp = tok.raw == b"DP"
            prop_s, prop_t, prop_tok = flat_sig[f_pos - 1]
            # Handle inline dict `/OC << ... >> BDC|DP` OR named `/OC /Prop BDC|DP`
            tag_f_pos: Optional[int] = None
            inline_dict_src: Optional[str] = None
            prop_name: Optional[str] = None

            if prop_tok.kind == "name":
                prop_name = strip_pdf_name_slash(prop_tok.decoded_name)
                if flat_sig[f_pos - 2][2].kind == "name":
                    tag_f_pos = f_pos - 2
            elif prop_tok.kind == "delim" and prop_tok.raw == b">>":
                # Walk backwards inside flat_sig to matching << (even across consecutive streams)
                depth = 0
                scan = f_pos - 1
                while scan >= 0:
                    st_tok = flat_sig[scan][2]
                    if st_tok.kind == "delim" and st_tok.raw == b">>":
                        depth += 1
                    elif st_tok.kind == "delim" and st_tok.raw == b"<<":
                        depth -= 1
                        if depth == 0:
                            break
                    scan -= 1
                if depth == 0 and scan >= 1 and flat_sig[scan - 1][2].kind == "name":
                    tag_f_pos = scan - 1
                    d_start_s, d_start_t, _ = flat_sig[scan]
                    if d_start_s == prop_s:
                        inline_dict_src = b"".join(
                            tk.raw for tk in tokenized[d_start_s][d_start_t : prop_t + 1]
                        ).decode("latin-1")
                    elif d_start_s < prop_s:
                        dict_chunks = [
                            b"".join(tk.raw for tk in tokenized[d_start_s][d_start_t:])
                        ]
                        for mid_s in range(d_start_s + 1, prop_s):
                            dict_chunks.append(
                                b"".join(tk.raw for tk in tokenized[mid_s])
                            )
                        dict_chunks.append(
                            b"".join(tk.raw for tk in tokenized[prop_s][: prop_t + 1])
                        )
                        inline_dict_src = b" ".join(dict_chunks).decode("latin-1")
                elif depth != 0:
                    raise UnsupportedPdfStructureError(
                        "UNSUPPORTED_OCG_STRUCTURE",
                        "Malformed or unbalanced inline dictionary before BDC/DP operator.",
                    )
            else:
                if flat_sig[f_pos - 2][2].kind == "name" and flat_sig[f_pos - 2][2].decoded_name == "/OC":
                    raise UnsupportedPdfStructureError(
                        "UNSUPPORTED_OCG_STRUCTURE",
                        "Unsupported /OC marked-content property operand.",
                    )

            mode: Optional[str] = None
            if tag_f_pos is not None and flat_sig[tag_f_pos][2].decoded_name == "/OC":
                if prop_name is not None:
                    if prop_name in hidden_props:
                        mode = "hidden"
                    elif prop_name in all_ocg_props:
                        mode = "oc_strip"
                elif inline_dict_src is not None:
                    mode = _classify_oc_key_value(
                        doc,
                        "dict",
                        inline_dict_src,
                        hidden_ocgs=hidden_ocgs,
                        max_pdf_object_depth=max_pdf_object_depth,
                    )
                    if mode == "visible":
                        mode = "oc_strip"
                if mode is None:
                    raise UnsupportedPdfStructureError(
                        "UNSUPPORTED_OCG_STRUCTURE",
                        "Unresolved or unsupported /OC marked-content dictionary/property.",
                    )

            tag_s, tag_t, _ = flat_sig[tag_f_pos] if tag_f_pos is not None else (s_idx, t_idx, tok)
            if op_is_dp:
                if mode in ("hidden", "oc_strip"):
                    _delete_range(tag_s, tag_t, s_idx, t_idx)
                    mc_ops_stripped += 1
                continue

            if mode in ("hidden", "oc_strip"):
                mc_stack.append((mode, tag_s, tag_t, s_idx, t_idx))
            else:
                mc_stack.append(("keep", s_idx, t_idx, s_idx, t_idx))

        elif tok.raw == b"BMC":
            mc_stack.append(("keep", s_idx, t_idx, s_idx, t_idx))

        elif tok.raw == b"EMC":
            if mc_stack:
                mode, open_start_s, open_start_t, open_end_s, open_end_t = mc_stack.pop()
                if mode == "hidden":
                    _delete_range(open_start_s, open_start_t, s_idx, t_idx)
                    hidden_blocks_removed += 1
                elif mode == "oc_strip":
                    _delete_range(open_start_s, open_start_t, open_end_s, open_end_t)
                    delete_masks[s_idx][t_idx] = True
                    mc_ops_stripped += 1

    # Fail closed if any /OC /Hidden BDC (or stripped /OC wrapper) remained unclosed at EOF
    if any(mode in ("hidden", "oc_strip") for mode, *_ in mc_stack):
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_OCG_STRUCTURE",
            "Unclosed /OC marked-content BDC block at end of content stream.",
        )

    # Drop `/HiddenXObj Do` invocations
    if hidden_xobj_names:
        for s_idx, toks in enumerate(tokenized):
            for tok_idx, res_name in find_do_invocations(toks):
                if res_name not in hidden_xobj_names:
                    continue
                delete_masks[s_idx][tok_idx] = True
                for next_idx in range(tok_idx + 1, len(toks)):
                    if toks[next_idx].kind in ("ws", "comment"):
                        continue
                    if toks[next_idx].kind == "word" and toks[next_idx].raw == b"Do":
                        delete_masks[s_idx][next_idx] = True
                    break

    rebuilt_streams = [
        b"".join(tok.raw for ti, tok in enumerate(toks) if not delete_masks[si][ti])
        for si, toks in enumerate(tokenized)
    ]
    return rebuilt_streams, hidden_blocks_removed, mc_ops_stripped


def _is_tiling_pattern_xref(doc: pymupdf.Document, xref: int) -> bool:
    if not doc.xref_is_stream(xref):
        return False
    pt_t, pt_v = doc.xref_get_key(xref, "PatternType")
    return pt_t == "int" and pt_v.strip() == "1"


def _sanitize_ocgs_pre_redaction(
    doc: pymupdf.Document,
    stats: SanitizationStats,
    *,
    max_pdf_object_depth: int,
) -> None:
    """Strip hidden OCG streams & XObjects cleanly BEFORE deleting /OCProperties or redacting."""
    all_ocgs, hidden_ocgs = _resolve_hidden_ocg_xrefs(
        doc, max_pdf_object_depth=max_pdf_object_depth
    )

    hidden_xobj_xrefs: Set[int] = set()
    visible_xobj_xrefs: Set[int] = set()
    for xref in range(1, doc.xref_length()):
        vt, vv = doc.xref_get_key(xref, "Subtype")
        if vt == "name" and decode_pdf_name(vv.strip()) in ("/Image", "/Form"):
            oc_t, oc_v = doc.xref_get_key(xref, "OC")
            if oc_t != "null":
                status = _classify_oc_key_value(
                    doc,
                    oc_t,
                    oc_v,
                    hidden_ocgs=hidden_ocgs,
                    max_pdf_object_depth=max_pdf_object_depth,
                )
                if status == "hidden":
                    hidden_xobj_xrefs.add(xref)
                else:
                    visible_xobj_xrefs.add(xref)
                    doc.xref_set_key(xref, "OC", "null")

    # Traverse pages, Form XObjects, AND Tiling Pattern (/PatternType 1) streams
    # Format: (page_idx_or_none, owner_xref, inherited_props_maps, inherited_hidden_xobj_names)
    queue: List[Tuple[Optional[int], int, Dict[str, str], Set[str]]] = [
        (i, doc[i].xref, {}, set()) for i in range(doc.page_count)
    ]
    visited_owners: Set[Tuple[int, Tuple[Tuple[str, str], ...], Tuple[str, ...]]] = set()
    visited_owner_xrefs: Set[int] = set()

    def _drain_owner_queue() -> None:
        while queue:
            page_idx, owner_xref, inherited_props, inherited_hidden_xobjs = queue.pop(0)
            ctx_key = (
                owner_xref,
                tuple(sorted(inherited_props.items())),
                tuple(sorted(inherited_hidden_xobjs)),
            )
            if ctx_key in visited_owners:
                continue
            visited_owners.add(ctx_key)
            visited_owner_xrefs.add(owner_xref)

            local_all_ocg_props: Set[str] = set()
            local_prop_statuses: Dict[str, str] = {}

            pt, _ = doc.xref_get_key(owner_xref, "Resources/Properties")
            if pt in ("dict", "xref"):
                for pname, vt, vv in read_subdict_entries(
                    doc, owner_xref, "Resources/Properties", max_depth=max_pdf_object_depth
                ):
                    status = _classify_oc_key_value(
                        doc,
                        vt,
                        vv,
                        hidden_ocgs=hidden_ocgs,
                        max_pdf_object_depth=max_pdf_object_depth,
                    )
                    if status is not None:
                        local_all_ocg_props.add(pname)
                        local_prop_statuses[pname] = status

            # Merge inherited properties (local overrides parent)
            merged_statuses = dict(inherited_props)
            merged_statuses.update(local_prop_statuses)
            all_ocg_props = {k for k, v in merged_statuses.items() if v in ("hidden", "visible")}
            hidden_props = {k for k, v in merged_statuses.items() if v == "hidden"}

            local_hidden_xobj_names: Set[str] = set()
            child_content_owners: List[int] = []
            xt, _ = doc.xref_get_key(owner_xref, "Resources/XObject")
            if xt in ("dict", "xref"):
                for xname, vt, vv in read_subdict_entries(
                    doc, owner_xref, "Resources/XObject", max_depth=max_pdf_object_depth
                ):
                    xref_num = _parse_xref_ref_val(vt, vv)
                    if xref_num in hidden_xobj_xrefs:
                        local_hidden_xobj_names.add(xname)
                    elif xref_num is not None:
                        sub_t, sub_v = doc.xref_get_key(xref_num, "Subtype")
                        if sub_t == "name" and decode_pdf_name(sub_v.strip()) == "/Form":
                            child_content_owners.append(xref_num)

            pat_t, _ = doc.xref_get_key(owner_xref, "Resources/Pattern")
            if pat_t in ("dict", "xref"):
                for _, vt, vv in read_subdict_entries(
                    doc, owner_xref, "Resources/Pattern", max_depth=max_pdf_object_depth
                ):
                    pat_xref = _parse_xref_ref_val(vt, vv)
                    if pat_xref is not None and _is_tiling_pattern_xref(doc, pat_xref):
                        child_content_owners.append(pat_xref)

            effective_hidden_xobjs = inherited_hidden_xobjs | local_hidden_xobj_names
            for child_xref in child_content_owners:
                queue.append((None, child_xref, merged_statuses, effective_hidden_xobjs))

            stream_xrefs = (
                [int(x) for x in doc[page_idx].get_contents() if int(x) > 0]
                if page_idx is not None
                else ([owner_xref] if doc.xref_is_stream(owner_xref) else [])
            )
            stream_pairs: List[Tuple[int, bytes]] = []
            for sx in stream_xrefs:
                raw_bytes = doc.xref_stream(sx) or b""
                stream_pairs.append((sx, raw_bytes))

            if stream_pairs:
                rebuilt_list, h_cnt, mc_cnt = _strip_ocg_across_stream_sequence(
                    doc,
                    stream_pairs,
                    hidden_props=hidden_props,
                    all_ocg_props=all_ocg_props,
                    hidden_xobj_names=effective_hidden_xobjs,
                    hidden_ocgs=hidden_ocgs,
                    max_pdf_object_depth=max_pdf_object_depth,
                )
                stats.stripped_hidden_ocg_blocks += h_cnt
                stats.stripped_marked_content_ops += mc_cnt

                for (sx, orig_b), new_b in zip(stream_pairs, rebuilt_list):
                    if new_b != orig_b:
                        doc.update_stream(sx, new_b, new=False)
                        stats.sanitized_streams += 1

            for hname in local_hidden_xobj_names:
                _delete_xobject_entry_from_owner(
                    doc, owner_xref, hname, max_pdf_object_depth=max_pdf_object_depth
                )
                stats.removed_hidden_xobjects += 1

            if local_all_ocg_props:
                _remove_ocg_props_from_owner(
                    doc,
                    owner_xref,
                    local_all_ocg_props,
                    max_pdf_object_depth=max_pdf_object_depth,
                )

    _drain_owner_queue()

    # Also sanitize any unvisited Form XObjects or Tiling Pattern streams (e.g. indirect/orphan)
    for xref in range(1, doc.xref_length()):
        if xref in visited_owner_xrefs or (xref in hidden_xobj_xrefs and xref not in visible_xobj_xrefs):
            continue
        if not doc.xref_is_stream(xref):
            continue
        sub_t, sub_v = doc.xref_get_key(xref, "Subtype")
        is_form = sub_t == "name" and decode_pdf_name(sub_v.strip()) == "/Form"
        if is_form or _is_tiling_pattern_xref(doc, xref):
            queue.append((None, xref, {}, set()))
    if queue:
        _drain_owner_queue()

    # Clear stream & dict payload of removed hidden Image/Form XObjects
    for hx in hidden_xobj_xrefs:
        if hx not in visible_xobj_xrefs:
            if doc.xref_is_stream(hx):
                doc.update_stream(hx, b"", new=False)
            doc.update_object(hx, "<< >>")
            stats.sanitized_indirect_objects += 1

    # Also remove Catalog/OCProperties cleanly now that streams and Properties are sanitized
    cat = doc.pdf_catalog()
    ocp_t, _ = doc.xref_get_key(cat, "OCProperties")
    if ocp_t != "null":
        doc.xref_set_key(cat, "OCProperties", "null")
    for ocg_x in all_ocgs:
        if doc.xref_is_stream(ocg_x):
            doc.update_stream(ocg_x, b"", new=False)
        doc.update_object(ocg_x, "<< >>")


def sanitize_pre_redaction(
    doc: pymupdf.Document,
    *,
    max_pdf_object_depth: int = 64,
) -> SanitizationStats:
    """Strip all pre-existing annotations/widgets and hidden OCGs BEFORE apply_redactions()."""
    stats = SanitizationStats()

    for page_idx in range(doc.page_count):
        page = doc[page_idx]
        for annot in list(page.annots() or []):
            page.delete_annot(annot)
            stats.removed_annotations += 1
        for widget in list(page.widgets() or []):
            page.delete_widget(widget)
            stats.removed_annotations += 1
        ann_t, _ = doc.xref_get_key(page.xref, "Annots")
        if ann_t != "null":
            doc.xref_set_key(page.xref, "Annots", "null")

    _sanitize_ocgs_pre_redaction(
        doc, stats, max_pdf_object_depth=max_pdf_object_depth
    )
    return stats


# ---------------------------------------------------------------------------
# Marked-content stream scrubber with strict dict key/value parity + #XX decode
# ---------------------------------------------------------------------------


def _scan_value_end_sig_pos(sig_indices: Sequence[int], tokens: Sequence[StreamToken], start_pos: int) -> int:
    """Given `start_pos` in `sig_indices`, return inclusive ending position of one PDF value."""
    tok = tokens[sig_indices[start_pos]]
    if tok.kind == "delim" and tok.raw in (b"[", b"<<"):
        open_b = tok.raw
        close_b = b"]" if open_b == b"[" else b">>"
        nested = 1
        pos = start_pos + 1
        n = len(sig_indices)
        while pos < n and nested > 0:
            cur = tokens[sig_indices[pos]]
            if cur.kind == "delim" and cur.raw == open_b:
                nested += 1
            elif cur.kind == "delim" and cur.raw == close_b:
                nested -= 1
            pos += 1
        return max(start_pos, pos - 1)
    return start_pos


def _strip_marked_content_text_keys_in_stream(raw_bytes: bytes) -> Tuple[bytes, int]:
    """Remove `/ActualText`, `/Alt`, `/E`, `/Lang` (incl. `#XX` escapes) ONLY at dict keys."""
    tokens = tokenize_content_stream(raw_bytes)
    if not tokens:
        return raw_bytes, 0

    sig_indices = [i for i, t in enumerate(tokens) if t.kind not in ("ws", "comment")]
    delete_mask = [False] * len(tokens)
    removed = 0

    # Container stack entries: ("dict", expecting_key: bool) | ("array", False)
    container_stack: List[Tuple[str, bool]] = []
    s_pos = 0
    num_sig = len(sig_indices)

    while s_pos < num_sig:
        tok_idx = sig_indices[s_pos]
        tok = tokens[tok_idx]

        if not container_stack:
            if tok.kind == "delim" and tok.raw == b"<<":
                container_stack.append(("dict", True))
            elif tok.kind == "delim" and tok.raw == b"[":
                container_stack.append(("array", False))
            s_pos += 1
            continue

        top_kind, expecting_key = container_stack[-1]
        if top_kind == "array":
            if tok.kind == "delim" and tok.raw == b"]":
                container_stack.pop()
                if container_stack and container_stack[-1][0] == "dict":
                    container_stack[-1] = ("dict", True)
            elif tok.kind == "delim" and tok.raw == b"<<":
                container_stack.append(("dict", True))
            elif tok.kind == "delim" and tok.raw == b"[":
                container_stack.append(("array", False))
            s_pos += 1
            continue

        # Inside a dictionary
        if tok.kind == "delim" and tok.raw == b">>":
            container_stack.pop()
            if container_stack and container_stack[-1][0] == "dict":
                container_stack[-1] = ("dict", True)
            s_pos += 1
            continue

        if expecting_key:
            decoded = tok.decoded_name if tok.kind == "name" else ""
            if tok.kind == "name" and decoded in _MARKED_CONTENT_TEXT_KEYS:
                if s_pos + 1 < num_sig:
                    val_end_pos = _scan_value_end_sig_pos(sig_indices, tokens, s_pos + 1)
                    end_raw_idx = sig_indices[val_end_pos]
                    for k in range(tok_idx, end_raw_idx + 1):
                        delete_mask[k] = True
                    removed += 1
                    s_pos = val_end_pos + 1
                    continue
            container_stack[-1] = ("dict", False)
            s_pos += 1
        else:
            if tok.kind == "delim" and tok.raw == b"<<":
                container_stack.append(("dict", True))
                s_pos += 1
                continue
            if tok.kind == "delim" and tok.raw == b"[":
                container_stack.append(("array", False))
                s_pos += 1
                continue
            container_stack[-1] = ("dict", True)
            s_pos += 1

    if removed == 0:
        return raw_bytes, 0

    rebuilt = b"".join(tok.raw for i, tok in enumerate(tokens) if not delete_mask[i])
    return rebuilt, removed


# ---------------------------------------------------------------------------
# Role-aware recursive indirect-object / Pattern / CharProcs / Trailer purge
# ---------------------------------------------------------------------------


def _scrub_ast_value(
    val: Any,
    *,
    role: str = "generic",
    is_catalog_names: bool = False,
) -> Tuple[Any, bool]:
    """Role-aware recursive key stripping (`generic`, `resources_dict`, `resource_map`, `properties_map`, `charprocs_map`)."""
    if isinstance(val, PdfDictObj):
        changed = False
        new_entries: List[Tuple[str, Any]] = []

        if role in ("resource_map", "properties_map", "charprocs_map"):
            for raw_k, child_v in val.entries:
                cleaned_v, v_changed = _scrub_ast_value(child_v, role="generic")
                if v_changed:
                    changed = True
                new_entries.append((raw_k, cleaned_v))
            return PdfDictObj(new_entries), changed

        # `generic` or `resources_dict`: strip forbidden keys (with #XX decoding)
        type_atom = next(
            (v for k, v in val.entries if decode_pdf_name(k) == "/Type" and isinstance(v, PdfRawAtom)),
            None,
        )
        dict_type = decode_pdf_name(type_atom.text) if type_atom is not None else ""

        for raw_k, child_v in val.entries:
            dec_k = decode_pdf_name(raw_k)
            if is_catalog_names and dec_k in _FORBIDDEN_NAMES_SUBKEYS:
                changed = True
                continue
            if dec_k in _FORBIDDEN_GENERIC_KEYS:
                changed = True
                continue
            if dec_k == "/Resources":
                cleaned_v, v_changed = _scrub_ast_value(child_v, role="resources_dict")
            elif dec_k == "/CharProcs":
                cleaned_v, v_changed = _scrub_ast_value(child_v, role="charprocs_map")
            elif role == "resources_dict" and dec_k in _RESOURCE_MAP_CATEGORIES:
                child_role = "properties_map" if dec_k == "/Properties" else "resource_map"
                cleaned_v, v_changed = _scrub_ast_value(child_v, role=child_role)
            else:
                cleaned_v, v_changed = _scrub_ast_value(
                    child_v,
                    role="generic",
                    is_catalog_names=(dict_type == "/Catalog" and dec_k == "/Names"),
                )
            if v_changed:
                changed = True
            if dict_type == "/Catalog" and dec_k == "/Names" and isinstance(cleaned_v, PdfDictObj) and not cleaned_v.entries:
                changed = True
                continue
            new_entries.append((raw_k, cleaned_v))
        return PdfDictObj(new_entries), changed

    if isinstance(val, PdfArrayObj):
        changed = False
        new_items: List[Any] = []
        for item in val.items:
            cleaned_item, item_changed = _scrub_ast_value(item, role="generic")
            if item_changed:
                changed = True
            new_items.append(cleaned_item)
        return PdfArrayObj(new_items), changed

    return val, False


def _collect_special_indirect_roles(
    doc: pymupdf.Document,
    *,
    max_pdf_object_depth: int,
) -> Tuple[Optional[int], Set[int], Set[int], Set[int], Set[int]]:
    """Identify Catalog `/Names`, `resources_dict`, `resource_map`, `properties_map`, and `charprocs_map` xrefs."""
    cat = doc.pdf_catalog()
    nt, nv = doc.xref_get_key(cat, "Names")
    catalog_names_xref = _parse_xref_ref_val(nt, nv)

    resources_dict_xrefs: Set[int] = set()
    resource_map_xrefs: Set[int] = set()
    properties_map_xrefs: Set[int] = set()
    charprocs_map_xrefs: Set[int] = set()

    def _inspect_resources_holder(holder_xref: int) -> None:
        rt, rv = doc.xref_get_key(holder_xref, "Resources")
        if rt == "null":
            return
        res_xref = _parse_xref_ref_val(rt, rv)
        if res_xref is not None:
            resources_dict_xrefs.add(res_xref)
        res_target = res_xref if res_xref is not None else holder_xref
        prefix = "" if res_xref is not None else "Resources/"
        for cat_key in _RESOURCE_MAP_CATEGORIES:
            cat_name = strip_pdf_name_slash(cat_key)
            vt, vv = doc.xref_get_key(res_target, f"{prefix}{cat_name}")
            ref = _parse_xref_ref_val(vt, vv)
            if ref is not None:
                if cat_key == "/Properties":
                    properties_map_xrefs.add(ref)
                else:
                    resource_map_xrefs.add(ref)

    for i in range(doc.page_count):
        _inspect_resources_holder(doc[i].xref)

    for xref in range(1, doc.xref_length()):
        _inspect_resources_holder(xref)
        cpt, cpv = doc.xref_get_key(xref, "CharProcs")
        cp_ref = _parse_xref_ref_val(cpt, cpv)
        if cp_ref is not None:
            charprocs_map_xrefs.add(cp_ref)

    return (
        catalog_names_xref,
        resources_dict_xrefs,
        resource_map_xrefs,
        properties_map_xrefs,
        charprocs_map_xrefs,
    )


def _is_forbidden_indirect_object(parsed: PdfDictObj) -> bool:
    """Return True if an indirect dict/stream is a forbidden Metadata/EmbeddedFile/Action/OCG object."""
    type_atom = next(
        (v for k, v in parsed.entries if decode_pdf_name(k) == "/Type" and isinstance(v, PdfRawAtom)),
        None,
    )
    sub_atom = next(
        (v for k, v in parsed.entries if decode_pdf_name(k) == "/Subtype" and isinstance(v, PdfRawAtom)),
        None,
    )
    act_atom = next(
        (v for k, v in parsed.entries if decode_pdf_name(k) == "/S" and isinstance(v, PdfRawAtom)),
        None,
    )

    t_val = decode_pdf_name(type_atom.text) if type_atom is not None else ""
    s_val = decode_pdf_name(sub_atom.text) if sub_atom is not None else ""
    a_val = decode_pdf_name(act_atom.text) if act_atom is not None else ""

    return (
        t_val in ("/Filespec", "/EmbeddedFile", "/Metadata", "/StructTreeRoot", "/Outlines", "/OCG", "/OCMD")
        or s_val in _FORBIDDEN_SUBTYPES
        or a_val in _FORBIDDEN_SUBTYPES
    )


def _sanitize_all_content_bearing_streams(doc: pymupdf.Document, stats: SanitizationStats) -> None:
    """Strip `/ActualText`/`/Alt`/`/E`/`/Lang` across Pages, Forms, Tiling Patterns, and CharProcs."""
    seen_streams: Set[int] = set()

    # 1. Page content streams
    for page_idx in range(doc.page_count):
        for sx in doc[page_idx].get_contents():
            xref = int(sx)
            if xref > 0:
                seen_streams.add(xref)

    # 2. Form XObjects, Tiling Patterns (/PatternType 1), and Type 3 /CharProcs glyph streams
    for xref in range(1, doc.xref_length()):
        cpt, _ = doc.xref_get_key(xref, "CharProcs")
        if cpt in ("dict", "xref"):
            for _, gt, gv in read_subdict_entries(doc, xref, "CharProcs"):
                gref = _parse_xref_ref_val(gt, gv)
                if gref is not None and doc.xref_is_stream(gref):
                    seen_streams.add(gref)
        if not doc.xref_is_stream(xref):
            continue

        sub_t, sub_v = doc.xref_get_key(xref, "Subtype")
        pt_t, pt_v = doc.xref_get_key(xref, "PatternType")
        if (
            (sub_t == "name" and decode_pdf_name(sub_v.strip()) == "/Form")
            or (pt_t == "int" and pt_v.strip() == "1")
        ):
            seen_streams.add(xref)

    for sx in sorted(seen_streams):
        raw_bytes = doc.xref_stream(sx)
        if not raw_bytes:
            continue
        cleaned_bytes, removed_ops = _strip_marked_content_text_keys_in_stream(raw_bytes)
        if removed_ops > 0 and cleaned_bytes != raw_bytes:
            doc.update_stream(sx, cleaned_bytes, new=False)
            stats.stripped_marked_content_ops += removed_ops
            stats.sanitized_streams += 1


def sanitize_hidden_data(
    doc: pymupdf.Document,
    *,
    max_pdf_object_depth: int = 64,
) -> SanitizationStats:
    """Purge metadata, forbidden streams, active content, trailer extras, and marked text (RED-05)."""
    stats = SanitizationStats()

    # 1. Remove any remaining annotations/widgets cleanly
    for page_idx in range(doc.page_count):
        page = doc[page_idx]
        for annot in list(page.annots() or []):
            page.delete_annot(annot)
            stats.removed_annotations += 1
        for widget in list(page.widgets() or []):
            page.delete_widget(widget)
            stats.removed_annotations += 1

    # 2. Strip visible/non-OCG remaining /OCProperties or OCGs if any remain
    _sanitize_ocgs_pre_redaction(
        doc, stats, max_pdf_object_depth=max_pdf_object_depth
    )

    # 3. Run PyMuPDF's scrub (keeping applied redaction rects and non-redacted native text)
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

    # 4. Clear Document Info, XML XMP, Outlines TOC, and forbidden/custom Trailer keys
    doc.set_metadata({})
    try:
        doc.del_xml_metadata()
    except Exception:
        pass
    doc.set_toc([])
    for trailer_key in list(doc.xref_get_keys(-1)):
        if trailer_key not in _ALLOWED_TRAILER_KEYS:
            doc.xref_set_key(-1, trailer_key, "null")
    doc.xref_set_key(-1, "Info", "null")

    # 5. Scrub marked-content text keys across Page, Form, Pattern, and Type3 CharProcs streams
    _sanitize_all_content_bearing_streams(doc, stats)

    # 6. Collect role hints before role-aware indirect-object & array sweep
    (
        catalog_names_xref,
        resources_dict_xrefs,
        resource_map_xrefs,
        properties_map_xrefs,
        charprocs_map_xrefs,
    ) = _collect_special_indirect_roles(doc, max_pdf_object_depth=max_pdf_object_depth)

    for xref in range(1, doc.xref_length()):
        obj_src = doc.xref_object(xref, compressed=False)
        stripped_src = obj_src.strip()
        if not stripped_src or stripped_src in ("null", "endobj"):
            continue
        if not (stripped_src.startswith("<<") or stripped_src.startswith("[")):
            continue

        parsed = PdfObjectParser(
            stripped_src, max_depth=max_pdf_object_depth
        ).parse_value()
        if parsed is None:
            continue

        if isinstance(parsed, PdfArrayObj):
            cleaned_arr, arr_changed = _scrub_ast_value(parsed, role="generic")
            if arr_changed:
                doc.update_object(xref, serialize_pdf_obj(cleaned_arr))
                stats.sanitized_indirect_objects += 1
            continue

        if not isinstance(parsed, PdfDictObj):
            continue

        if _is_forbidden_indirect_object(parsed):
            if doc.xref_is_stream(xref):
                doc.update_stream(xref, b"", new=False)
                stats.sanitized_streams += 1
            doc.update_object(xref, "<< >>")
            stats.sanitized_indirect_objects += 1
            continue

        if xref in resources_dict_xrefs:
            role = "resources_dict"
        elif xref in charprocs_map_xrefs:
            role = "charprocs_map"
        elif xref in properties_map_xrefs:
            role = "properties_map"
        elif xref in resource_map_xrefs:
            role = "resource_map"
        else:
            role = "generic"

        cleaned, changed = _scrub_ast_value(
            parsed,
            role=role,
            is_catalog_names=(catalog_names_xref is not None and xref == catalog_names_xref),
        )
        if changed:
            write_pdf_dict_object(doc, xref, parsed, cleaned)
            stats.sanitized_indirect_objects += 1

    # If indirect /Catalog/Names became empty << >>, detach it cleanly from Catalog
    if catalog_names_xref is not None:
        names_obj = PdfObjectParser(
            doc.xref_object(catalog_names_xref, compressed=False).strip(),
            max_depth=max_pdf_object_depth,
        ).parse_value()
        if isinstance(names_obj, PdfDictObj) and not names_obj.entries:
            doc.xref_set_key(doc.pdf_catalog(), "Names", "null")

    return stats


__all__ = [
    "SanitizationStats",
    "sanitize_hidden_data",
    "sanitize_pre_redaction",
]
