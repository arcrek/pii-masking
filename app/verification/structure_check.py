"""VER-03: Independent PDF structural & hidden-data verification (pikepdf + qpdf)."""

from __future__ import annotations

import os
import re
import subprocess
import warnings
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

import pikepdf

from app.verification._logging import suppress_parser_logs
from app.verification.models import CheckResult, VerificationFinding

CHECK_CODE_VER03 = "VER-03"

# ISO 32000-1 Table 1: all 6 PDF whitespace bytes (NUL, HT, LF, FF, CR, SP).
_PDF_HWS_BYTES = b"\x00\x09\x0c\x20"
_PDF_ALL_WS_BYTES = b"\x00\x09\x0a\x0c\x0d\x20"
_PDF_HWS_BYTE_SET = frozenset(_PDF_HWS_BYTES)
_PDF_DELIMITER_BYTES = frozenset(b"\x00\x09\x0a\x0c\x0d\x20()<>[]{}/%")

_DIRECT_LENGTH_RE = re.compile(
    rb"/Length[\x00\x09\x0a\x0c\x0d\x20]+(\d{1,18})(?!\d)"
    rb"(?![\x00\x09\x0a\x0c\x0d\x20]+\d+[\x00\x09\x0a\x0c\x0d\x20]+R\b)"
)
_INDIRECT_LENGTH_RE = re.compile(
    rb"/Length[\x00\x09\x0a\x0c\x0d\x20]+(\d{1,18})(?!\d)"
    rb"[\x00\x09\x0a\x0c\x0d\x20]+(\d{1,18})(?!\d)[\x00\x09\x0a\x0c\x0d\x20]+R\b"
)
_OBJ_HEADER_RE = re.compile(
    rb"(?:^|[\x00\x09\x0a\x0c\x0d\x20])(\d{1,18})(?!\d)"
    rb"[\x00\x09\x0a\x0c\x0d\x20]+(\d{1,18})(?!\d)[\x00\x09\x0a\x0c\x0d\x20]+obj"
    rb"(?=[\x00\x09\x0a\x0c\x0d\x20<(\[/])"
)
_INDIRECT_INT_OBJ_RE = re.compile(
    rb"(?:^|[\x00\x09\x0a\x0c\x0d\x20])(\d{1,18})(?!\d)"
    rb"[\x00\x09\x0a\x0c\x0d\x20]+(\d{1,18})(?!\d)[\x00\x09\x0a\x0c\x0d\x20]+obj"
    rb"[\x00\x09\x0a\x0c\x0d\x20]+(\d{1,18})(?!\d)[\x00\x09\x0a\x0c\x0d\x20]+endobj"
    rb"(?=$|[\x00\x09\x0a\x0c\x0d\x20])"
)

_STANDARD_DOCINFO_KEYS = frozenset(
    {
        "Title",
        "Author",
        "Subject",
        "Keywords",
        "Creator",
        "Producer",
        "CreationDate",
        "ModDate",
        "Trapped",
    }
)

_STANDARD_PATH_KEYS = frozenset(
    {
        "A",
        "AA",
        "AcroForm",
        "ActualText",
        "AF",
        "Alt",
        "Annots",
        "AP",
        "BDC",
        "Catalog",
        "CharProcs",
        "ColorSpace",
        "Contents",
        "ContentStream",
        "D",
        "DP",
        "DSS",
        "E",
        "EF",
        "EmbeddedFile",
        "EmbeddedFiles",
        "ExtGState",
        "Fields",
        "Filespec",
        "First",
        "Font",
        "GoToE",
        "GoToR",
        "ID",
        "Info",
        "JavaScript",
        "JS",
        "Kids",
        "Lang",
        "Last",
        "Launch",
        "Metadata",
        "Names",
        "Next",
        "OCGs",
        "OCProperties",
        "OpenAction",
        "Outlines",
        "P",
        "Page",
        "Pages",
        "Parent",
        "Pattern",
        "PieceInfo",
        "Prev",
        "Properties",
        "Resources",
        "RichMedia",
        "Root",
        "S",
        "Shading",
        "Size",
        "StructTreeRoot",
        "SubmitForm",
        "Thumb",
        "Trailer",
        "URI",
        "XFA",
        "XObject",
    }
)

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

_ACTIVE_CONTENT_KEYS = frozenset(
    {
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
    }
)

_ACTIVE_ACTION_SUBTYPES = frozenset(
    {
        "/JavaScript",
        "/URI",
        "/Launch",
        "/GoToR",
        "/GoToE",
        "/SubmitForm",
    }
)

_MARKED_CONTENT_TEXT_KEYS = frozenset({"/ActualText", "/Alt", "/E", "/Lang"})
_EMBEDDED_FILE_KEYS = frozenset({"/EmbeddedFiles", "/EF", "/AF"})
_TRAILER_EXPLICIT_KEYS = frozenset({"/Info", "/Root", "/Prev", "/ID", "/Size"})
_MAX_ANNOT_FINDINGS_PER_ARRAY = 64


def _minimal_subprocess_env() -> Dict[str, str]:
    """Build a minimal environment for qpdf without exposing application secrets."""
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "LC_ALL": "C",
    }


def _sanitize_docinfo_key(raw_key: str) -> str:
    """Allowlist standard PDF /Info key names; redact custom keys to prevent PII leakage."""
    name = str(raw_key).lstrip("/")
    if name in _STANDARD_DOCINFO_KEYS:
        return name
    return "<CUSTOM_KEY>"


def _sanitize_path_key(raw_key: str) -> str:
    """Allowlist standard PDF-spec dictionary keys; replace all others with <CUSTOM_KEY>."""
    name = str(raw_key).lstrip("/")
    if name in _STANDARD_PATH_KEYS:
        return name
    return "<CUSTOM_KEY>"


_MAX_INT_DIGITS = 18


def _parse_bounded_int(raw: bytes) -> Optional[int]:
    """Safely parse a bounded ASCII integer token (<= 18 digits) without ValueError."""
    if not raw or len(raw) > _MAX_INT_DIGITS or not raw.isdigit():
        return None
    return int(raw)


def _index_indirect_int_objects(raw_bytes: bytes) -> Dict[Tuple[int, int], List[int]]:
    """Index simple indirect integer objects (``N G obj <int> endobj``) for /Length resolution."""
    index: Dict[Tuple[int, int], List[int]] = defaultdict(list)
    for match in _INDIRECT_INT_OBJ_RE.finditer(raw_bytes):
        obj_num = _parse_bounded_int(match.group(1))
        gen_num = _parse_bounded_int(match.group(2))
        int_val = _parse_bounded_int(match.group(3))
        if obj_num is not None and gen_num is not None and int_val is not None:
            index[(obj_num, gen_num)].append(int_val)
    return index


def _find_stream_end(
    raw_bytes: bytes,
    payload_start: int,
    candidate_lengths: Sequence[int],
) -> int:
    """Return byte index immediately after ``endstream``, or ``len(raw_bytes)`` if missing."""
    total = len(raw_bytes)
    for length_val in candidate_lengths:
        if length_val < 0:
            continue
        candidate = payload_start + length_val
        if candidate > total:
            continue
        probe = candidate
        # Skip optional PDF whitespace/EOL before endstream (ISO 32000-1 §7.3.8.1).
        while probe < total and raw_bytes[probe] in _PDF_ALL_WS_BYTES:
            probe += 1
        if raw_bytes[probe : probe + 9] == b"endstream":
            after = probe + 9
            if after == total or raw_bytes[after] in _PDF_DELIMITER_BYTES:
                return after

    search_pos = payload_start
    while search_pos < total:
        idx = raw_bytes.find(b"endstream", search_pos)
        if idx == -1:
            return total
        before_ok = idx == payload_start or raw_bytes[idx - 1] in _PDF_ALL_WS_BYTES
        after = idx + 9
        after_ok = after == total or raw_bytes[after] in _PDF_DELIMITER_BYTES
        if before_ok and after_ok:
            return after
        search_pos = idx + 9
    return total


def _scan_structural_eof_markers(
    raw_bytes: bytes,
    *,
    resolved_stream_lengths: Optional[Dict[Tuple[int, int], int]] = None,
) -> Tuple[int, bool]:
    """Scan PDF bytes outside stream payloads and literal strings for structural %%EOF markers.

    Supports both direct ``/Length N`` and indirect ``/Length N G R`` streams (via raw indirect
    integer indexing plus optional pikepdf resolved stream lengths) and uses the full ISO 32000-1
    6-byte PDF whitespace set (NUL, HT, LF, FF, CR, SP).

    Returns ``(eof_count, has_terminal_eof)``.
    """
    n = len(raw_bytes)
    pos = 0
    line_start = 0
    eof_spans: List[Tuple[int, int]] = []
    last_dict_end: Optional[int] = None
    indirect_ints = _index_indirect_int_objects(raw_bytes)

    while pos < n:
        byte = raw_bytes[pos]

        # Track line boundaries (CR, CRLF, LF).
        if byte == 13:  # \r
            pos += 2 if (pos + 1 < n and raw_bytes[pos + 1] == 10) else 1
            line_start = pos
            continue
        if byte == 10:  # \n
            pos += 1
            line_start = pos
            continue

        # Skip horizontal/non-EOL PDF whitespace (NUL, HT, FF, SP).
        if byte in _PDF_HWS_BYTE_SET:
            pos += 1
            continue

        # Comment line (% ... EOL).
        if byte == 37:  # %
            eol = pos
            while eol < n and raw_bytes[eol] not in (10, 13):
                eol += 1
            prefix = raw_bytes[line_start:pos]
            comment_body = raw_bytes[pos:eol]
            if (
                prefix.strip(_PDF_HWS_BYTES) == b""
                and comment_body.rstrip(_PDF_HWS_BYTES) == b"%%EOF"
            ):
                eof_spans.append((line_start, eol))
            pos = eol
            continue

        # Literal string (...), skipping escaped chars and nested parens.
        if byte == 40:  # (
            last_dict_end = None
            depth = 1
            pos += 1
            while pos < n and depth > 0:
                ch = raw_bytes[pos]
                if ch == 92:  # backslash escape
                    pos += 2
                    continue
                if ch == 40:
                    depth += 1
                elif ch == 41:
                    depth -= 1
                pos += 1
            continue

        # Dictionary end '>>' — candidate predecessor for a stream keyword.
        if byte == 62 and pos + 1 < n and raw_bytes[pos + 1] == 62:
            last_dict_end = pos
            pos += 2
            continue

        # Stream keyword immediately following a dictionary end '>>'.
        if (
            last_dict_end is not None
            and raw_bytes[pos : pos + 6] == b"stream"
            and pos + 6 < n
            and raw_bytes[pos + 6] in (10, 13)
        ):
            payload_start = pos + 6
            if raw_bytes[payload_start : payload_start + 2] == b"\r\n":
                payload_start += 2
            else:
                payload_start += 1

            slice_start = max(0, last_dict_end - 4096)
            dict_slice = raw_bytes[slice_start:last_dict_end]
            candidate_lengths: List[int] = []

            # 1) Prioritize exact stream length from pikepdf for the current stream object
            #    (handles direct, indirect, and compressed /ObjStm /Length references).
            if resolved_stream_lengths:
                obj_headers = list(_OBJ_HEADER_RE.finditer(dict_slice))
                if obj_headers:
                    s_num = _parse_bounded_int(obj_headers[-1].group(1))
                    s_gen = _parse_bounded_int(obj_headers[-1].group(2))
                    if s_num is not None and s_gen is not None:
                        pike_len = resolved_stream_lengths.get((s_num, s_gen))
                        if pike_len is not None:
                            candidate_lengths.append(pike_len)

            # 2) Direct integer /Length N (non-backtracking via (?!\d))
            direct_matches = list(_DIRECT_LENGTH_RE.finditer(dict_slice))
            if direct_matches:
                direct_val = _parse_bounded_int(direct_matches[-1].group(1))
                if direct_val is not None and direct_val not in candidate_lengths:
                    candidate_lengths.append(direct_val)

            # 3) Indirect /Length N G R resolved from raw integer objects
            indirect_matches = list(_INDIRECT_LENGTH_RE.finditer(dict_slice))
            if indirect_matches:
                r_num = _parse_bounded_int(indirect_matches[-1].group(1))
                r_gen = _parse_bounded_int(indirect_matches[-1].group(2))
                if r_num is not None and r_gen is not None:
                    for resolved_val in reversed(indirect_ints.get((r_num, r_gen), [])):
                        if resolved_val not in candidate_lengths:
                            candidate_lengths.append(resolved_val)

            pos = _find_stream_end(raw_bytes, payload_start, candidate_lengths)
            last_dict_end = None
            continue

        last_dict_end = None
        pos += 1

    eof_count = len(eof_spans)
    has_terminal_eof = (
        bool(eof_spans) and raw_bytes[eof_spans[-1][1] :].strip(_PDF_ALL_WS_BYTES) == b""
    )
    return (eof_count, has_terminal_eof)


def _run_qpdf_check(
    path: Path,
    *,
    qpdf_binary: str,
    timeout_seconds: float,
) -> Tuple[str, Optional[int], Optional[VerificationFinding]]:
    """Run ``qpdf --check`` and return (status, exit_code, optional_finding).

    Never captures raw qpdf stdout/stderr into findings to avoid echoing PDF strings.
    """
    try:
        proc = subprocess.run(
            [qpdf_binary, "--check", str(path)],
            env=_minimal_subprocess_env(),
            timeout=timeout_seconds,
            capture_output=True,
            check=False,
        )
    except (FileNotFoundError, PermissionError, OSError):
        return (
            "INCONCLUSIVE",
            None,
            VerificationFinding(
                check_code=CHECK_CODE_VER03,
                category="QPDF_UNAVAILABLE",
                object_path="ExternalTool/qpdf",
                detail="qpdf binary is unavailable; structural verification is inconclusive.",
            ),
        )
    except subprocess.TimeoutExpired:
        return (
            "INCONCLUSIVE",
            None,
            VerificationFinding(
                check_code=CHECK_CODE_VER03,
                category="QPDF_TIMEOUT",
                object_path="ExternalTool/qpdf",
                detail=f"qpdf --check timed out after {timeout_seconds}s.",
            ),
        )

    exit_code = int(proc.returncode)
    if exit_code != 0:
        return (
            "FAIL",
            exit_code,
            VerificationFinding(
                check_code=CHECK_CODE_VER03,
                category="QPDF_CHECK_FAILED",
                object_path="ExternalTool/qpdf",
                detail=f"qpdf --check reported non-zero exit code {exit_code}.",
            ),
        )
    return ("PASS", 0, None)


def _is_nonempty_outlines(value: Any) -> bool:
    """Return True if an /Outlines object contains bookmarks or non-empty outline entries."""
    if value is None:
        return False
    if isinstance(value, pikepdf.Dictionary):
        if "/First" in value or "/Last" in value:
            return True
        count_val = value.get("/Count")
        if count_val is not None:
            try:
                if int(count_val) != 0:
                    return True
            except (TypeError, ValueError):
                return True
        for key in value.keys():
            if str(key) not in ("/Type", "/Count"):
                return True
        return False
    return True


def _is_nonempty_annots(value: Any) -> bool:
    """Return True if a page /Annots entry is present and non-empty."""
    if value is None:
        return False
    if isinstance(value, pikepdf.Array):
        return len(value) > 0
    return True


def _extract_dict_view(obj: Any) -> Optional[pikepdf.Dictionary]:
    """Return the dictionary view for a pikepdf Dictionary or Stream, else None."""
    if isinstance(obj, pikepdf.Stream):
        return obj.stream_dict
    if isinstance(obj, pikepdf.Dictionary):
        return obj
    return None


def _safe_objgen(obj: Any) -> Tuple[int, int]:
    """Return indirect object (objnum, gen) tuple or (0, 0) for direct objects."""
    raw = getattr(obj, "objgen", (0, 0))
    if isinstance(raw, tuple) and len(raw) == 2:
        return (int(raw[0]), int(raw[1]))
    return (0, 0)


def _strip_pdf_comments_and_ws(data: bytes) -> bytes:
    """Strip PDF comment lines and whitespace to detect non-empty unparseable content streams."""
    cleaned_lines: List[bytes] = []
    for line in data.splitlines():
        stripped = line.strip(_PDF_ALL_WS_BYTES)
        if not stripped or stripped.startswith(b"%"):
            continue
        cleaned_lines.append(stripped)
    return b" ".join(cleaned_lines)


def _read_owner_content_bytes(stream_owner: Any) -> bytes:
    """Read decoded bytes from a pikepdf.Page or pikepdf.Stream content owner."""
    if isinstance(stream_owner, pikepdf.Stream):
        return bytes(stream_owner.read_bytes())
    contents = getattr(stream_owner, "Contents", None)
    if contents is None and hasattr(stream_owner, "obj"):
        contents = stream_owner.obj.get("/Contents")
    if isinstance(contents, pikepdf.Stream):
        return bytes(contents.read_bytes())
    if isinstance(contents, pikepdf.Array):
        chunks: List[bytes] = []
        for entry in contents:
            if isinstance(entry, pikepdf.Stream):
                chunks.append(bytes(entry.read_bytes()))
        return b"\n".join(chunks)
    return b""


def _is_content_bearing_stream(obj: Any) -> bool:
    """Return True if a pikepdf.Stream is a Form XObject or tiling Pattern content stream."""
    if not isinstance(obj, pikepdf.Stream):
        return False
    sdict = obj.stream_dict
    subtype = sdict.get("/Subtype")
    if isinstance(subtype, pikepdf.Name) and str(subtype) == "/Form":
        return True
    pattern_type = sdict.get("/PatternType")
    if pattern_type is not None:
        try:
            if int(pattern_type) == 1:
                return True
        except (TypeError, ValueError):
            pass
    return False


def _resolve_property_dict(
    prop_name: pikepdf.Name,
    resources_chain: Sequence[Optional[Any]],
) -> Optional[pikepdf.Dictionary]:
    """Resolve a named marked-content property from the effective /Resources/Properties chain."""
    for res in resources_chain:
        if not isinstance(res, pikepdf.Dictionary):
            continue
        props_map = res.get("/Properties")
        if not isinstance(props_map, pikepdf.Dictionary):
            continue
        if prop_name in props_map:
            candidate = props_map.get(prop_name)
            return candidate if isinstance(candidate, pikepdf.Dictionary) else None
    return None


def _resources_context_key(
    resources_chain: Sequence[Optional[Any]],
    page_number: Optional[int],
    owner_keys: Sequence[Any] = (),
) -> Tuple[Any, ...]:
    """Build a collision-free dedup key for an effective /Resources/Properties chain."""
    parts: List[Any] = []
    for idx, res in enumerate(resources_chain):
        owner_key = owner_keys[idx] if idx < len(owner_keys) else None
        if not isinstance(res, pikepdf.Dictionary):
            parts.append(("no_res", owner_key))
            continue
        props_map = res.get("/Properties")
        if not isinstance(props_map, pikepdf.Dictionary):
            parts.append(("no_props", owner_key, _safe_objgen(res)))
            continue
        p_gen = _safe_objgen(props_map)
        if p_gen != (0, 0):
            parts.append(("indirect", p_gen))
        else:
            r_gen = _safe_objgen(res)
            prop_entries = tuple(
                (
                    str(k),
                    _safe_objgen(v),
                    type(v).__name__,
                    tuple(sorted(str(dk) for dk in v.keys()))
                    if isinstance(v, pikepdf.Dictionary)
                    else None,
                )
                for k, v in sorted(props_map.items(), key=lambda kv: str(kv[0]))
            )
            parts.append(("direct", page_number, owner_key, r_gen, prop_entries))
    return tuple(parts)


def verify_pdf_structure(
    pdf_path: Union[str, Path],
    *,
    qpdf_binary: str = "qpdf",
    qpdf_timeout_seconds: float = 30.0,
    max_walk_depth: int = 32,
) -> CheckResult:
    """Verify PDF structural integrity and absence of hidden data via pikepdf + qpdf.

    Checks performed:
    1. Raw byte structural %%EOF marker count == 1 (excluding direct & indirect-length
       stream payloads) AND terminal %%EOF verification, plus trailer /Prev detection.
    2. External ``qpdf --check`` verification (fail-closed INCONCLUSIVE if unavailable/timeout).
    3. Role-aware cycle-safe deep ``pikepdf`` object graph walk across Trailer (including
       strict /ID validation), Catalog, Pages, and all indirect objects.
    4. Content-stream parsing on every Page, Form XObject, tiling Pattern, and Type3
       /CharProcs glyph stream to detect inline or referenced marked-content text
       (/ActualText, /Alt, /E, /Lang) and fail closed on invalid/unresolved BDC/DP operands.
    """
    if max_walk_depth < 1:
        raise ValueError("max_walk_depth must be >= 1.")
    if qpdf_timeout_seconds <= 0:
        raise ValueError("qpdf_timeout_seconds must be positive.")

    path = Path(pdf_path)
    if not path.is_file():
        return CheckResult(
            check_code=CHECK_CODE_VER03,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[
                VerificationFinding(
                    check_code=CHECK_CODE_VER03,
                    category="PDF_READ_ERROR",
                    object_path="Document",
                    detail="Target PDF file does not exist or is not a regular file.",
                )
            ],
            metadata={"error_type": "FileNotFoundError"},
        )

    hard_fail_findings: List[VerificationFinding] = []
    inconclusive_findings: List[VerificationFinding] = []
    seen_finding_keys: Set[Tuple[str, Optional[str], Optional[int]]] = set()

    def add_fail(
        category: str,
        *,
        object_path: str,
        page_number: Optional[int] = None,
        char_count: int = 0,
        detail: str,
    ) -> None:
        dedupe_key = (category, object_path, page_number)
        if dedupe_key in seen_finding_keys:
            return
        seen_finding_keys.add(dedupe_key)
        hard_fail_findings.append(
            VerificationFinding(
                check_code=CHECK_CODE_VER03,
                category=category,
                page_number=page_number,
                object_path=object_path,
                char_count=char_count,
                detail=detail,
            )
        )

    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        return CheckResult(
            check_code=CHECK_CODE_VER03,
            status="INCONCLUSIVE",
            leak_count=0,
            findings=[
                VerificationFinding(
                    check_code=CHECK_CODE_VER03,
                    category="PDF_READ_ERROR",
                    object_path="Document",
                    detail=f"Failed to read PDF bytes ({type(exc).__name__}).",
                )
            ],
            metadata={"error_type": type(exc).__name__},
        )

    # Check 2: qpdf --check subprocess
    qpdf_status, qpdf_exit_code, qpdf_finding = _run_qpdf_check(
        path,
        qpdf_binary=qpdf_binary,
        timeout_seconds=qpdf_timeout_seconds,
    )
    if qpdf_finding is not None:
        if qpdf_status == "FAIL":
            hard_fail_findings.append(qpdf_finding)
        else:
            inconclusive_findings.append(qpdf_finding)

    # Check 3 & 4: pikepdf deep recursive object walk + content stream inspection
    objects_walked = 0
    pages_checked = 0
    content_streams_checked = 0
    max_depth_reached = 0
    visited_roles: Set[Tuple[Any, ...]] = set()
    visited_any_objgens: Set[Tuple[int, int]] = set()
    parsed_stream_cache: Dict[Tuple[int, int], Tuple[Optional[List[Any]], bool]] = {}
    inspected_stream_contexts: Set[Tuple[Tuple[int, int], Tuple[Any, ...]]] = set()
    page_objgen_to_num: Dict[Tuple[int, int], int] = {}
    resolved_stream_lengths: Dict[Tuple[int, int], int] = {}
    active_pdf: Optional[pikepdf.Pdf] = None

    def inspect_marked_content_props(
        props: Any,
        *,
        props_path: str,
        page_number: Optional[int],
        depth: int,
    ) -> None:
        mapping = _extract_dict_view(props)
        if mapping is None:
            return
        for raw_key in list(mapping.keys()):
            key_str = str(raw_key)
            if key_str in _MARKED_CONTENT_TEXT_KEYS:
                sanitized = _sanitize_path_key(key_str)
                add_fail(
                    "FORBIDDEN_MARKED_CONTENT_TEXT",
                    object_path=f"{props_path}/{sanitized}",
                    page_number=page_number,
                    detail=f"Forbidden marked-content text key ({sanitized}) detected.",
                )
        # Walk remaining keys in inline/referenced properties for nested hazards.
        walk_object(
            mapping,
            object_path=props_path,
            page_number=page_number,
            depth=depth,
            skip_keys=_MARKED_CONTENT_TEXT_KEYS,
        )

    def inspect_content_stream(
        stream_owner: Any,
        *,
        stream_path: str,
        page_number: Optional[int],
        resources_chain: Sequence[Optional[Any]],
        depth: int,
        owner_keys: Sequence[Any] = (),
    ) -> None:
        nonlocal content_streams_checked

        s_objgen = _safe_objgen(stream_owner) if isinstance(stream_owner, pikepdf.Stream) else (0, 0)
        ctx_key = _resources_context_key(resources_chain, page_number, owner_keys=owner_keys)
        if s_objgen != (0, 0):
            if (s_objgen, ctx_key) in inspected_stream_contexts:
                return
            inspected_stream_contexts.add((s_objgen, ctx_key))

        instructions: Optional[List[Any]]
        if s_objgen != (0, 0) and s_objgen in parsed_stream_cache:
            instructions, _ = parsed_stream_cache[s_objgen]
        else:
            content_streams_checked += 1
            if active_pdf is not None:
                # Drain any pre-existing QPDF warnings before tokenizing this stream.
                active_pdf.get_warnings()
            had_parse_error = False
            try:
                with warnings.catch_warnings(record=True) as caught_py_warnings:
                    warnings.simplefilter("always")
                    raw_stream_bytes = _read_owner_content_bytes(stream_owner)
                    instructions = list(pikepdf.parse_content_stream(stream_owner))
            except Exception as exc:
                add_fail(
                    "UNPARSEABLE_CONTENT_STREAM",
                    object_path=stream_path,
                    page_number=page_number,
                    detail=f"Failed to parse PDF content stream ({type(exc).__name__}).",
                )
                if s_objgen != (0, 0):
                    parsed_stream_cache[s_objgen] = (None, True)
                return

            post_qpdf_warnings = active_pdf.get_warnings() if active_pdf is not None else []
            if post_qpdf_warnings or caught_py_warnings:
                had_parse_error = True
                add_fail(
                    "UNPARSEABLE_CONTENT_STREAM",
                    object_path=stream_path,
                    page_number=page_number,
                    detail="PDF content stream emitted parse warning(s) during tokenization.",
                )

            # Catch malformed streams that tokenizer silently discarded to zero instructions.
            if not instructions and _strip_pdf_comments_and_ws(raw_stream_bytes):
                had_parse_error = True
                add_fail(
                    "UNPARSEABLE_CONTENT_STREAM",
                    object_path=stream_path,
                    page_number=page_number,
                    detail="Non-empty PDF content stream yielded zero valid operators.",
                )

            if s_objgen != (0, 0):
                parsed_stream_cache[s_objgen] = (instructions, had_parse_error)

        if not instructions:
            return

        for item in instructions:
            op_name = str(item.operator)
            if op_name not in ("BDC", "DP"):
                continue
            operands = item.operands
            if len(operands) != 2 or not isinstance(operands[0], pikepdf.Name):
                add_fail(
                    "INVALID_MARKED_CONTENT_OPERANDS",
                    object_path=f"{stream_path}/{op_name}",
                    page_number=page_number,
                    detail=(
                        f"Invalid {op_name} marked-content operator operands "
                        f"(expected strictly 2 operands: Name, Dictionary|Name)."
                    ),
                )
                continue

            props_operand = operands[1]
            if isinstance(props_operand, pikepdf.Dictionary):
                inspect_marked_content_props(
                    props_operand,
                    props_path=f"{stream_path}/{op_name}",
                    page_number=page_number,
                    depth=depth + 1,
                )
            elif isinstance(props_operand, pikepdf.Name):
                resolved_props = _resolve_property_dict(props_operand, resources_chain)
                if resolved_props is None:
                    add_fail(
                        "UNRESOLVED_MARKED_CONTENT_PROPERTIES",
                        object_path=f"{stream_path}/{op_name}/Properties",
                        page_number=page_number,
                        detail=(
                            f"Unresolved or non-dictionary marked-content property name "
                            f"referenced by {op_name}."
                        ),
                    )
                else:
                    inspect_marked_content_props(
                        resolved_props,
                        props_path=f"{stream_path}/{op_name}/Properties",
                        page_number=page_number,
                        depth=depth + 1,
                    )
            else:
                add_fail(
                    "INVALID_MARKED_CONTENT_OPERANDS",
                    object_path=f"{stream_path}/{op_name}",
                    page_number=page_number,
                    detail=f"Invalid {op_name} marked-content property operand type.",
                )

    def walk_object(
        obj: Any,
        *,
        object_path: str,
        page_number: Optional[int],
        depth: int,
        skip_keys: frozenset[str] = frozenset(),
        is_resource_map: bool = False,
        is_properties_map: bool = False,
        is_charprocs_map: bool = False,
        parent_resources: Optional[Any] = None,
        parent_resources_owner: Any = None,
        active_ancestors: frozenset[Tuple[int, int]] = frozenset(),
    ) -> None:
        nonlocal objects_walked, max_depth_reached

        if depth > max_walk_depth:
            add_fail(
                "UNSUPPORTED_NESTED_STRUCTURE",
                object_path=object_path,
                page_number=page_number,
                detail=f"PDF object nesting exceeded maximum walk depth ({max_walk_depth}).",
            )
            return

        if depth > max_depth_reached:
            max_depth_reached = depth

        if is_charprocs_map:
            role = "charprocs_map"
        elif is_properties_map:
            role = "properties_map"
        elif is_resource_map:
            role = "resource_map"
        else:
            role = "generic"

        is_resources_dict = object_path.endswith("/Resources")
        objgen = _safe_objgen(obj)
        if objgen != (0, 0):
            if objgen in active_ancestors:
                return
            if is_resource_map or is_resources_dict or _is_content_bearing_stream(obj):
                parent_ctx = _resources_context_key(
                    (parent_resources,),
                    page_number,
                    owner_keys=(parent_resources_owner,),
                )
                visit_key: Tuple[Any, ...] = (objgen, role, parent_ctx)
            else:
                visit_key = (objgen, role)

            if visit_key in visited_roles:
                return

            visited_roles.add(visit_key)
            visited_any_objgens.add(objgen)
            if page_number is None and objgen in page_objgen_to_num:
                page_number = page_objgen_to_num[objgen]
                object_path = f"Page[{page_number}]"

        next_ancestors = active_ancestors | ({objgen} if objgen != (0, 0) else set())
        objects_walked += 1

        if isinstance(obj, pikepdf.Array):
            for idx, item in enumerate(obj):
                walk_object(
                    item,
                    object_path=f"{object_path}[{idx}]",
                    page_number=page_number,
                    depth=depth + 1,
                    parent_resources=parent_resources,
                    parent_resources_owner=parent_resources_owner,
                    active_ancestors=next_ancestors,
                )
            return

        mapping = _extract_dict_view(obj)
        if mapping is None:
            return

        # Resource-name mapping dicts (/Resources/Font, /Resources/XObject, /CharProcs, etc.)
        # hold arbitrary resource/glyph names as keys; do not treat those name keys as semantic
        # PDF action keys, but still thoroughly inspect every resource value & glyph stream.
        if is_resource_map:
            for raw_key in list(mapping.keys()):
                child = mapping.get(raw_key)
                child_path = f"{object_path}/<RESOURCE>"
                if is_properties_map and isinstance(child, (pikepdf.Dictionary, pikepdf.Stream)):
                    inspect_marked_content_props(
                        child,
                        props_path=child_path,
                        page_number=page_number,
                        depth=depth + 1,
                    )
                    continue
                if is_charprocs_map and isinstance(child, pikepdf.Stream):
                    inspect_content_stream(
                        child,
                        stream_path=f"{child_path}/ContentStream",
                        page_number=page_number,
                        resources_chain=(parent_resources,),
                        depth=depth + 1,
                        owner_keys=(parent_resources_owner,),
                    )
                if isinstance(child, (pikepdf.Dictionary, pikepdf.Stream, pikepdf.Array)):
                    walk_object(
                        child,
                        object_path=child_path,
                        page_number=page_number,
                        depth=depth + 1,
                        parent_resources=parent_resources,
                        parent_resources_owner=parent_resources_owner,
                        active_ancestors=next_ancestors,
                    )
            return

        local_resources = mapping.get("/Resources")
        local_owner = (objgen, object_path, page_number)
        if isinstance(local_resources, pikepdf.Dictionary):
            resources_chain: Tuple[Optional[Any], ...] = (local_resources, parent_resources)
            resources_owners: Tuple[Any, ...] = (local_owner, parent_resources_owner)
            effective_resources = local_resources
            effective_resources_owner: Any = local_owner
        else:
            resources_chain = (parent_resources,)
            resources_owners = (parent_resources_owner,)
            effective_resources = parent_resources
            effective_resources_owner = parent_resources_owner

        # Parse content-bearing streams (Form XObjects, tiling Patterns) for marked-content PII.
        if _is_content_bearing_stream(obj):
            inspect_content_stream(
                obj,
                stream_path=f"{object_path}/ContentStream",
                page_number=page_number,
                resources_chain=resources_chain,
                depth=depth + 1,
                owner_keys=resources_owners,
            )

        active_key_seen = False
        embedded_key_seen = False

        for raw_key in list(mapping.keys()):
            key_str = str(raw_key)
            if key_str in skip_keys:
                continue

            child = mapping.get(raw_key)
            sanitized_key = _sanitize_path_key(key_str)
            child_path = f"{object_path}/{sanitized_key}"

            if key_str == "/Metadata":
                add_fail(
                    "FORBIDDEN_XMP_METADATA",
                    object_path=child_path,
                    page_number=page_number,
                    detail="Forbidden XMP /Metadata stream detected.",
                )
            elif key_str == "/PieceInfo":
                add_fail(
                    "FORBIDDEN_PIECE_INFO",
                    object_path=child_path,
                    page_number=page_number,
                    detail="Forbidden /PieceInfo application-private dictionary detected.",
                )
            elif key_str == "/Annots":
                if _is_nonempty_annots(child):
                    if isinstance(child, pikepdf.Array):
                        limit = min(len(child), _MAX_ANNOT_FINDINGS_PER_ARRAY)
                        for annot_idx in range(limit):
                            add_fail(
                                "FORBIDDEN_ANNOTATIONS",
                                object_path=f"{child_path}[{annot_idx}]",
                                page_number=page_number,
                                detail="Forbidden page annotation detected.",
                            )
                    else:
                        add_fail(
                            "FORBIDDEN_ANNOTATIONS",
                            object_path=child_path,
                            page_number=page_number,
                            detail="Forbidden non-empty /Annots entry detected.",
                        )
            elif key_str == "/AcroForm":
                add_fail(
                    "FORBIDDEN_ACROFORM",
                    object_path=child_path,
                    page_number=page_number,
                    detail="Forbidden /AcroForm interactive form dictionary detected.",
                )
            elif key_str == "/XFA":
                add_fail(
                    "FORBIDDEN_XFA",
                    object_path=child_path,
                    page_number=page_number,
                    detail="Forbidden /XFA form stream detected.",
                )
            elif key_str in _EMBEDDED_FILE_KEYS:
                embedded_key_seen = True
                add_fail(
                    "FORBIDDEN_EMBEDDED_FILES",
                    object_path=child_path,
                    page_number=page_number,
                    detail=f"Forbidden embedded file structure ({sanitized_key}) detected.",
                )
            elif key_str in _ACTIVE_CONTENT_KEYS:
                active_key_seen = True
                add_fail(
                    "FORBIDDEN_ACTIVE_CONTENT",
                    object_path=child_path,
                    page_number=page_number,
                    detail=f"Forbidden active content key ({sanitized_key}) detected.",
                )
            elif key_str == "/Outlines":
                if _is_nonempty_outlines(child):
                    add_fail(
                        "FORBIDDEN_OUTLINES",
                        object_path=child_path,
                        page_number=page_number,
                        detail="Forbidden non-empty /Outlines bookmark tree detected.",
                    )
            elif key_str == "/StructTreeRoot":
                add_fail(
                    "FORBIDDEN_STRUCT_TREE",
                    object_path=child_path,
                    page_number=page_number,
                    detail="Forbidden /StructTreeRoot accessibility/structure tree detected.",
                )
            elif key_str in ("/ActualText", "/Alt"):
                add_fail(
                    "FORBIDDEN_HIDDEN_TEXT",
                    object_path=child_path,
                    page_number=page_number,
                    detail=f"Forbidden hidden replacement text key ({sanitized_key}) detected.",
                )
            elif key_str == "/DSS":
                add_fail(
                    "FORBIDDEN_DSS",
                    object_path=child_path,
                    page_number=page_number,
                    detail="Forbidden /DSS document security store detected.",
                )
            elif key_str == "/Thumb":
                add_fail(
                    "FORBIDDEN_THUMBNAIL",
                    object_path=child_path,
                    page_number=page_number,
                    detail="Forbidden page /Thumb thumbnail image detected.",
                )
            elif key_str == "/OCProperties":
                add_fail(
                    "FORBIDDEN_OCPROPERTIES",
                    object_path=child_path,
                    page_number=page_number,
                    detail="Forbidden /OCProperties optional content group dictionary detected.",
                )

        type_val = mapping.get("/Type")
        if (
            not embedded_key_seen
            and isinstance(type_val, pikepdf.Name)
            and str(type_val) in ("/Filespec", "/EmbeddedFile")
        ):
            type_label = _sanitize_path_key(str(type_val))
            add_fail(
                "FORBIDDEN_EMBEDDED_FILES",
                object_path=f"{object_path}/{type_label}",
                page_number=page_number,
                detail=f"Forbidden /{type_label} object detected.",
            )
        if (
            not object_path.endswith("/Metadata")
            and isinstance(type_val, pikepdf.Name)
            and str(type_val) == "/Metadata"
        ):
            add_fail(
                "FORBIDDEN_XMP_METADATA",
                object_path=f"{object_path}/Metadata",
                page_number=page_number,
                detail="Forbidden orphan XMP /Metadata stream detected.",
            )

        subtype_action = mapping.get("/S")
        if (
            not active_key_seen
            and isinstance(subtype_action, pikepdf.Name)
            and str(subtype_action) in _ACTIVE_ACTION_SUBTYPES
        ):
            action_name = _sanitize_path_key(str(subtype_action))
            add_fail(
                "FORBIDDEN_ACTIVE_CONTENT",
                object_path=f"{object_path}/S",
                page_number=page_number,
                detail=f"Forbidden active action subtype ({action_name}) detected.",
            )

        for raw_key in list(mapping.keys()):
            key_str = str(raw_key)
            if key_str in skip_keys:
                continue
            child = mapping.get(raw_key)
            if isinstance(child, (pikepdf.Dictionary, pikepdf.Stream, pikepdf.Array)):
                sanitized_key = _sanitize_path_key(key_str)
                child_is_res_map = (
                    (is_resources_dict and key_str in _RESOURCE_MAP_CATEGORIES)
                    or key_str == "/CharProcs"
                )
                walk_object(
                    child,
                    object_path=f"{object_path}/{sanitized_key}",
                    page_number=page_number,
                    depth=depth + 1,
                    is_resource_map=child_is_res_map,
                    is_properties_map=is_resources_dict and key_str == "/Properties",
                    is_charprocs_map=key_str == "/CharProcs",
                    parent_resources=effective_resources,
                    parent_resources_owner=effective_resources_owner,
                    active_ancestors=next_ancestors,
                )

    def prewalk_pages_tree(node: Any, *, node_path: str, depth: int) -> None:
        """Walk intermediate /Pages tree nodes before pages so legitimate /Parent refs are visited."""
        if depth > max_walk_depth:
            add_fail(
                "UNSUPPORTED_NESTED_STRUCTURE",
                object_path=node_path,
                detail=f"PDF /Pages tree nesting exceeded maximum walk depth ({max_walk_depth}).",
            )
            return
        if not isinstance(node, pikepdf.Dictionary):
            return
        node_gen = _safe_objgen(node)
        if node_gen in page_objgen_to_num:
            return
        if node_gen != (0, 0) and (node_gen, "generic") in visited_roles:
            return

        walk_object(
            node,
            object_path=node_path,
            page_number=None,
            depth=depth,
            skip_keys=frozenset({"/Kids"}),
        )

        kids = node.get("/Kids")
        if isinstance(kids, pikepdf.Array):
            for idx, kid in enumerate(kids):
                kid_gen = _safe_objgen(kid)
                if kid_gen in page_objgen_to_num:
                    continue
                if isinstance(kid, pikepdf.Dictionary):
                    kid_type = kid.get("/Type")
                    if isinstance(kid_type, pikepdf.Name) and str(kid_type) == "/Pages":
                        prewalk_pages_tree(
                            kid,
                            node_path=f"{node_path}/Kids[{idx}]",
                            depth=depth + 1,
                        )
                    else:
                        walk_object(
                            kid,
                            object_path=f"{node_path}/Kids[{idx}]",
                            page_number=None,
                            depth=depth + 1,
                        )

    try:
        with suppress_parser_logs():
            with pikepdf.open(str(path)) as pdf:
                active_pdf = pdf
                # Collect resolved encoded stream lengths for accurate raw %%EOF stream skipping.
                for obj in pdf.objects:
                    if isinstance(obj, pikepdf.Stream):
                        s_gen = _safe_objgen(obj)
                        if s_gen != (0, 0):
                            try:
                                resolved_stream_lengths[s_gen] = len(obj.read_raw_bytes())
                            except Exception:
                                pass

                # Independent incremental-update check via trailer /Prev.
                if "/Prev" in pdf.trailer:
                    add_fail(
                        "INCREMENTAL_UPDATE_EOF",
                        object_path="Trailer/Prev",
                        detail="Trailer contains /Prev entry indicating an incremental update.",
                    )

                # Validate trailer /ID strictly (must be 2-element Array of Strings).
                if "/ID" in pdf.trailer:
                    id_val = pdf.trailer.get("/ID")
                    is_valid_id = (
                        isinstance(id_val, pikepdf.Array)
                        and len(id_val) == 2
                        and all(isinstance(elem, pikepdf.String) for elem in id_val)
                    )
                    if not is_valid_id:
                        add_fail(
                            "MALFORMED_TRAILER_ID",
                            object_path="Trailer/ID",
                            detail="Trailer /ID must be an array of strictly two byte strings.",
                        )
                        if isinstance(id_val, (pikepdf.Dictionary, pikepdf.Stream, pikepdf.Array)):
                            walk_object(
                                id_val,
                                object_path="Trailer/ID",
                                page_number=None,
                                depth=1,
                            )

                # Validate trailer /Size is not a hidden container.
                if "/Size" in pdf.trailer:
                    size_val = pdf.trailer.get("/Size")
                    if isinstance(size_val, (pikepdf.Dictionary, pikepdf.Stream, pikepdf.Array)):
                        walk_object(
                            size_val,
                            object_path="Trailer/Size",
                            page_number=None,
                            depth=1,
                        )

                # Inspect /Info metadata entry in trailer and docinfo (fail closed if malformed).
                info_keys_raw: List[str] = []
                if "/Info" in pdf.trailer:
                    info_obj = pdf.trailer.get("/Info")
                    if isinstance(info_obj, pikepdf.Dictionary):
                        info_keys_raw.extend(str(k) for k in info_obj.keys())
                        info_gen = _safe_objgen(info_obj)
                        if info_gen != (0, 0):
                            visited_roles.add((info_gen, "generic"))
                            visited_any_objgens.add(info_gen)
                        # Also traverse any nested containers inside /Info for hidden hazards.
                        for info_key in list(info_obj.keys()):
                            nested_val = info_obj.get(info_key)
                            if isinstance(
                                nested_val, (pikepdf.Dictionary, pikepdf.Stream, pikepdf.Array)
                            ):
                                walk_object(
                                    nested_val,
                                    object_path=f"Trailer/Info/{_sanitize_docinfo_key(str(info_key))}",
                                    page_number=None,
                                    depth=1,
                                )
                    else:
                        add_fail(
                            "MALFORMED_TRAILER_INFO",
                            object_path="Trailer/Info",
                            detail="Trailer /Info entry must be a dictionary.",
                        )
                        if isinstance(info_obj, (pikepdf.Stream, pikepdf.Array)):
                            walk_object(
                                info_obj,
                                object_path="Trailer/Info",
                                page_number=None,
                                depth=1,
                            )
                elif len(pdf.docinfo) > 0:
                    info_keys_raw.extend(str(k) for k in pdf.docinfo.keys())

                if info_keys_raw:
                    sanitized_keys = sorted({_sanitize_docinfo_key(k) for k in info_keys_raw})
                    add_fail(
                        "FORBIDDEN_DOCINFO_METADATA",
                        object_path="Trailer/Info",
                        char_count=len(info_keys_raw),
                        detail=(
                            f"Residual /Info dictionary contains {len(info_keys_raw)} key(s): "
                            f"{', '.join(sanitized_keys)}."
                        ),
                    )

                # Index indirect page object numbers for page-attributed paths.
                pages_list = list(pdf.pages)
                pages_checked = len(pages_list)
                for idx, page in enumerate(pages_list, start=1):
                    p_gen = _safe_objgen(page.obj)
                    if p_gen != (0, 0):
                        page_objgen_to_num[p_gen] = idx

                # Walk Catalog (deferring /Pages for prewalk_pages_tree + per-page walks).
                walk_object(
                    pdf.Root,
                    object_path="Catalog",
                    page_number=None,
                    depth=0,
                    skip_keys=frozenset({"/Pages"}),
                )

                # Pre-walk intermediate /Pages tree nodes.
                if "/Pages" in pdf.Root:
                    prewalk_pages_tree(
                        pdf.Root["/Pages"],
                        node_path="Catalog/Pages",
                        depth=1,
                    )

                # Walk each page and parse its content stream for marked-content PII.
                for idx, page in enumerate(pages_list, start=1):
                    walk_object(
                        page.obj,
                        object_path=f"Page[{idx}]",
                        page_number=idx,
                        depth=0,
                    )
                    if "/Contents" in page.obj:
                        inspect_content_stream(
                            page,
                            stream_path=f"Page[{idx}]/ContentStream",
                            page_number=idx,
                            resources_chain=(page.obj.get("/Resources"),),
                            depth=1,
                        )

                # Walk ALL remaining trailer entries (including custom trailer keys).
                walk_object(
                    pdf.trailer,
                    object_path="Trailer",
                    page_number=None,
                    depth=0,
                    skip_keys=_TRAILER_EXPLICIT_KEYS,
                )

                # Independent sweep of all indirect objects:
                # 1) Walk any unvisited indirect container.
                # 2) Independently inspect ALL Type3 /CharProcs glyph streams and content-bearing
                #    streams (Form XObjects, tiling Patterns) regardless of prior generic visit order.
                for obj in pdf.objects:
                    objgen = _safe_objgen(obj)
                    if (
                        objgen != (0, 0)
                        and objgen not in visited_any_objgens
                        and isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream, pikepdf.Array))
                    ):
                        walk_object(
                            obj,
                            object_path=f"IndirectObj[{objgen[0]}]",
                            page_number=None,
                            depth=0,
                        )

                    mapping = _extract_dict_view(obj)
                    if mapping is not None and "/CharProcs" in mapping:
                        charprocs = mapping.get("/CharProcs")
                        if isinstance(charprocs, pikepdf.Dictionary):
                            font_res = mapping.get("/Resources")
                            walk_object(
                                charprocs,
                                object_path=f"IndirectObj[{objgen[0]}]/CharProcs",
                                page_number=None,
                                depth=1,
                                is_resource_map=True,
                                is_charprocs_map=True,
                                parent_resources=(
                                    font_res if isinstance(font_res, pikepdf.Dictionary) else None
                                ),
                            )

                    if _is_content_bearing_stream(obj) and (
                        objgen == (0, 0) or objgen not in parsed_stream_cache
                    ):
                        stream_res = obj.stream_dict.get("/Resources")
                        inspect_content_stream(
                            obj,
                            stream_path=f"IndirectObj[{objgen[0]}]/ContentStream",
                            page_number=None,
                            resources_chain=(
                                (stream_res,) if isinstance(stream_res, pikepdf.Dictionary) else ()
                            ),
                            depth=1,
                        )
    except Exception as exc:
        add_fail(
            "PIKEPDF_OPEN_FAILED",
            object_path="Document",
            detail=f"Failed to parse PDF structure with pikepdf ({type(exc).__name__}).",
        )
    finally:
        active_pdf = None

    # Check 1: Raw structural %%EOF count & terminal %%EOF verification (fail-closed on scan error).
    eof_count: Optional[int] = None
    has_terminal_eof = False
    try:
        eof_count, has_terminal_eof = _scan_structural_eof_markers(
            raw_bytes,
            resolved_stream_lengths=resolved_stream_lengths or None,
        )
    except Exception as exc:
        inconclusive_findings.append(
            VerificationFinding(
                check_code=CHECK_CODE_VER03,
                category="EOF_SCAN_ERROR",
                object_path="Trailer",
                detail=f"Failed to scan PDF %%EOF structure ({type(exc).__name__}).",
            )
        )
    else:
        if eof_count == 0:
            add_fail(
                "MISSING_EOF",
                object_path="Trailer",
                detail="Found 0 structural %%EOF markers in PDF bytes; expected exactly 1.",
            )
        else:
            if eof_count > 1:
                add_fail(
                    "INCREMENTAL_UPDATE_EOF",
                    object_path="Trailer",
                    detail=(
                        f"Found {eof_count} structural %%EOF markers; expected exactly 1 "
                        "(incremental updates are forbidden)."
                    ),
                )
            if not has_terminal_eof:
                add_fail(
                    "MISSING_TERMINAL_EOF",
                    object_path="Trailer",
                    detail="PDF does not terminate with a structural %%EOF marker.",
                )

    findings = hard_fail_findings + inconclusive_findings
    if hard_fail_findings:
        status = "FAIL"
        leak_count = len(hard_fail_findings)
    elif inconclusive_findings:
        status = "INCONCLUSIVE"
        leak_count = 0
    else:
        status = "PASS"
        leak_count = 0

    return CheckResult(
        check_code=CHECK_CODE_VER03,
        status=status,
        leak_count=leak_count,
        findings=findings,
        metadata={
            "eof_count": eof_count,
            "has_terminal_eof": has_terminal_eof,
            "qpdf_exit_code": qpdf_exit_code,
            "qpdf_status": qpdf_status,
            "objects_walked": objects_walked,
            "pages_checked": pages_checked,
            "content_streams_checked": content_streams_checked,
            "max_depth_reached": max_depth_reached,
            "max_walk_depth": max_walk_depth,
        },
    )


__all__ = ["CHECK_CODE_VER03", "verify_pdf_structure"]
