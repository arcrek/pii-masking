"""Byte-preserving PDF content stream tokenizer, #XX name decoder, and bounded object AST."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, List, Optional, Sequence, Tuple

import pymupdf

from app.redaction.validator import UnsupportedPdfStructureError

_WHITESPACE = frozenset(b"\x00\x09\x0a\x0c\x0d\x20")
_DELIMITERS = frozenset(b"()<>[]{}/%")
_STOP_BYTES = _WHITESPACE | _DELIMITERS
_XREF_REF_RE = re.compile(r"^\s*(\d+)\s+\d+\s+R\s*$")
_SAFE_XREF_SET_KEY_RE = re.compile(r"^[A-Za-z0-9_.:+-]+$")
_STREAM_FRAMING_KEYS = frozenset(
    {"Length", "Filter", "DecodeParms", "F", "FFilter", "FDecodeParms", "DL"}
)


def decode_pdf_name(raw_name: str) -> str:
    """Decode ISO 32000-1 `#XX` hex escapes in a PDF name (e.g. `/Actual#54ext` -> `/ActualText`)."""
    if "#" not in raw_name:
        return raw_name
    prefix = "/" if raw_name.startswith("/") else ""
    body = raw_name[1:] if prefix else raw_name
    decoded_bytes = bytearray()
    idx = 0
    n = len(body)
    while idx < n:
        if body[idx] == "#" and idx + 2 < n:
            hex_pair = body[idx + 1 : idx + 3]
            if all(c in "0123456789abcdefABCDEF" for c in hex_pair):
                decoded_bytes.append(int(hex_pair, 16))
                idx += 3
                continue
        decoded_bytes.extend(body[idx].encode("latin-1", "replace"))
        idx += 1
    return prefix + decoded_bytes.decode("latin-1")


def strip_pdf_name_slash(name: str) -> str:
    """Strip strictly one leading syntactic `/` without mangling `#2F`-decoded leading slashes."""
    return name[1:] if name.startswith("/") else name


def encode_pdf_name(name_body: str, *, has_leading_slash: bool = False) -> str:
    """Serialize a decoded PDF name into an ISO 32000-1 `#XX`-escaped `/Name` token."""
    body = strip_pdf_name_slash(name_body) if has_leading_slash else name_body
    out = ["/"]
    for b in body.encode("latin-1"):
        if b < 0x21 or b > 0x7E or b == 0x23 or b in _DELIMITERS:
            out.append(f"#{b:02X}")
        else:
            out.append(chr(b))
    return "".join(out)


@dataclass
class PdfDictObj:
    entries: List[Tuple[str, Any]]


@dataclass
class PdfArrayObj:
    items: List[Any]


@dataclass
class PdfRawAtom:
    text: str


_AST_WS = frozenset(" \t\r\n\x00\x0c")
_AST_STOP = _AST_WS | frozenset("()<>[]{}/%")


class PdfObjectParser:
    """Lossless depth-bounded recursive parser for PyMuPDF dictionary/array object strings."""

    def __init__(self, src: str, *, max_depth: int = 64) -> None:
        self.src = src
        self.n = len(src)
        self.pos = 0
        self.max_depth = max_depth

    def _skip_ws_and_comments(self) -> None:
        while self.pos < self.n:
            ch = self.src[self.pos]
            if ch in _AST_WS:
                self.pos += 1
            elif ch == "%":
                while self.pos < self.n and self.src[self.pos] not in "\r\n":
                    self.pos += 1
            else:
                break

    def _read_literal_string(self) -> PdfRawAtom:
        start = self.pos
        self.pos += 1
        depth = 1
        while self.pos < self.n and depth > 0:
            ch = self.src[self.pos]
            if ch == "\\":
                self.pos += 2
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            self.pos += 1
        return PdfRawAtom(self.src[start : self.pos])

    def _read_hex_string(self) -> PdfRawAtom:
        start = self.pos
        self.pos += 1
        while self.pos < self.n and self.src[self.pos] != ">":
            self.pos += 1
        if self.pos < self.n:
            self.pos += 1
        return PdfRawAtom(self.src[start : self.pos])

    def _read_word_or_name(self) -> str:
        start = self.pos
        if self.src[self.pos] == "/":
            self.pos += 1
        while self.pos < self.n and self.src[self.pos] not in _AST_STOP:
            self.pos += 1
        return self.src[start : self.pos]

    def parse_value(self, _depth: int = 0) -> Optional[Any]:
        if _depth > self.max_depth:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"PDF object container nesting exceeded maximum depth ({self.max_depth}).",
                details={"max_depth": self.max_depth},
            )
        self._skip_ws_and_comments()
        if self.pos >= self.n:
            return None
        ch = self.src[self.pos]
        if ch == "<":
            if self.pos + 1 < self.n and self.src[self.pos + 1] == "<":
                return self._parse_dict(_depth + 1)
            return self._read_hex_string()
        if ch == "[":
            return self._parse_array(_depth + 1)
        if ch == "(":
            return self._read_literal_string()
        if ch == "/":
            return PdfRawAtom(self._read_word_or_name())

        w1 = self._read_word_or_name()
        if not w1:
            return None
        if w1.isdigit():
            saved = self.pos
            self._skip_ws_and_comments()
            if self.pos < self.n and self.src[self.pos].isdigit():
                w2 = self._read_word_or_name()
                self._skip_ws_and_comments()
                if self.pos < self.n and self.src[self.pos] == "R":
                    w3 = self._read_word_or_name()
                    if w3 == "R":
                        return PdfRawAtom(f"{w1} {w2} R")
            self.pos = saved
        return PdfRawAtom(w1)

    def _parse_dict(self, depth: int) -> PdfDictObj:
        self.pos += 2
        entries: List[Tuple[str, Any]] = []
        while self.pos < self.n:
            self._skip_ws_and_comments()
            if self.pos >= self.n:
                raise UnsupportedPdfStructureError(
                    "UNSUPPORTED_PDF_STRUCTURE",
                    "Unterminated PDF dictionary.",
                )
            if self.src.startswith(">>", self.pos):
                self.pos += 2
                return PdfDictObj(entries)
            if self.src[self.pos] != "/":
                raise UnsupportedPdfStructureError(
                    "UNSUPPORTED_PDF_STRUCTURE",
                    "Malformed PDF dictionary key.",
                )
            key = self._read_word_or_name()
            val = self.parse_value(depth)
            if val is None:
                raise UnsupportedPdfStructureError(
                    "UNSUPPORTED_PDF_STRUCTURE",
                    "Malformed PDF dictionary value.",
                )
            entries.append((key, val))
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            "Unterminated PDF dictionary.",
        )

    def _parse_array(self, depth: int) -> PdfArrayObj:
        self.pos += 1
        items: List[Any] = []
        while self.pos < self.n:
            self._skip_ws_and_comments()
            if self.pos >= self.n:
                raise UnsupportedPdfStructureError(
                    "UNSUPPORTED_PDF_STRUCTURE",
                    "Unterminated PDF array.",
                )
            if self.src[self.pos] == "]":
                self.pos += 1
                return PdfArrayObj(items)
            val = self.parse_value(depth)
            if val is None:
                raise UnsupportedPdfStructureError(
                    "UNSUPPORTED_PDF_STRUCTURE",
                    "Malformed PDF array item.",
                )
            items.append(val)
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            "Unterminated PDF array.",
        )


def serialize_pdf_obj(obj: Any) -> str:
    if isinstance(obj, PdfDictObj):
        if not obj.entries:
            return "<< >>"
        return "<< " + " ".join(f"{k} {serialize_pdf_obj(v)}" for k, v in obj.entries) + " >>"
    if isinstance(obj, PdfArrayObj):
        return "[ " + " ".join(serialize_pdf_obj(item) for item in obj.items) + " ]"
    if isinstance(obj, PdfRawAtom):
        return obj.text
    return str(obj)


def _classify_ast_entry_value(val: Any) -> Tuple[str, str]:
    """Convert a parsed AST value into `(val_type, serialized_str)` matching `xref_get_key`."""
    if isinstance(val, PdfDictObj):
        return ("dict", serialize_pdf_obj(val))
    if isinstance(val, PdfArrayObj):
        return ("array", serialize_pdf_obj(val))
    if isinstance(val, PdfRawAtom):
        txt = val.text
        if txt == "null":
            return ("null", "null")
        if txt in ("true", "false"):
            return ("bool", txt)
        if _XREF_REF_RE.match(txt):
            return ("xref", txt)
        if txt.startswith("/"):
            return ("name", txt)
        if txt.startswith("(") or txt.startswith("<"):
            return ("string", txt)
        if re.fullmatch(r"[+-]?\d+", txt):
            return ("int", txt)
        if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)", txt):
            return ("real", txt)
        return ("raw", txt)
    return ("raw", str(val))


def read_subdict_entries(
    doc: pymupdf.Document,
    owner_xref: int,
    subpath: str,
    *,
    max_depth: int = 64,
) -> List[Tuple[str, str, str]]:
    """Return `(decoded_key_body, val_type, val_str)` entries under `subpath` without path-traversal traps."""
    vt, vv = doc.xref_get_key(owner_xref, subpath)
    if vt == "null":
        return []
    raw_dict_src: str
    if vt == "xref":
        m = _XREF_REF_RE.match(vv)
        if not m:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"Malformed indirect reference at {subpath!r}.",
            )
        raw_dict_src = doc.xref_object(int(m.group(1)), compressed=False).strip()
    elif vt == "dict":
        raw_dict_src = vv.strip()
    else:
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            f"Unexpected PDF type {vt!r} at {subpath!r}.",
        )

    parsed = PdfObjectParser(raw_dict_src, max_depth=max_depth).parse_value()
    if not isinstance(parsed, PdfDictObj):
        raise UnsupportedPdfStructureError(
            "UNSUPPORTED_PDF_STRUCTURE",
            f"Expected PDF dict at {subpath!r}.",
        )
    entries: List[Tuple[str, str, str]] = []
    for raw_k, raw_v in parsed.entries:
        dec_key = strip_pdf_name_slash(decode_pdf_name(raw_k))
        entry_t, entry_v = _classify_ast_entry_value(raw_v)
        entries.append((dec_key, entry_t, entry_v))
    return entries


def read_subdict_keys(
    doc: pymupdf.Document,
    owner_xref: int,
    subpath: str,
    *,
    max_depth: int = 64,
) -> List[str]:
    """Return unprefixed decoded entry keys under `subpath`, failing closed on malformed subdicts."""
    return [
        k for k, _, _ in read_subdict_entries(doc, owner_xref, subpath, max_depth=max_depth)
    ]


def write_pdf_dict_object(
    doc: pymupdf.Document,
    xref: int,
    old_dict: PdfDictObj,
    new_dict: PdfDictObj,
) -> None:
    """Update a PDF dictionary xref while strictly preserving attached stream bytes & filters."""
    if not doc.xref_is_stream(xref):
        doc.update_object(xref, serialize_pdf_obj(new_dict))
        return

    old_map = {
        strip_pdf_name_slash(decode_pdf_name(rk)): serialize_pdf_obj(rv)
        for rk, rv in old_dict.entries
    }
    new_map = {
        strip_pdf_name_slash(decode_pdf_name(rk)): serialize_pdf_obj(rv)
        for rk, rv in new_dict.entries
    }

    removed_keys = [
        k for k in old_map if k not in new_map and k not in _STREAM_FRAMING_KEYS
    ]
    updated_keys = [
        k
        for k, nv in new_map.items()
        if k not in _STREAM_FRAMING_KEYS and old_map.get(k) != nv
    ]

    if not removed_keys and not updated_keys:
        return

    if all(_SAFE_XREF_SET_KEY_RE.match(k) for k in (*removed_keys, *updated_keys)):
        for k in removed_keys:
            doc.xref_set_key(xref, k, "null")
        for k in updated_keys:
            doc.xref_set_key(xref, k, new_map[k])
        return

    # Fallback when a changed/removed top-level key contains `/` or special characters
    # that `xref_set_key` would misinterpret as a nested path separator.
    ft, fv = doc.xref_get_key(xref, "Filter")
    dpt, dpv = doc.xref_get_key(xref, "DecodeParms")
    raw_stream = doc.xref_stream_raw(xref)
    kept_entries = [
        (rk, rv)
        for rk, rv in new_dict.entries
        if strip_pdf_name_slash(decode_pdf_name(rk)) not in _STREAM_FRAMING_KEYS
    ]
    doc.update_object(xref, serialize_pdf_obj(PdfDictObj(kept_entries)))
    doc.update_stream(xref, raw_stream, new=True, compress=False)
    if ft != "null":
        doc.xref_set_key(xref, "Filter", fv)
    if dpt != "null":
        doc.xref_set_key(xref, "DecodeParms", dpv)


@dataclass(frozen=True)
class StreamToken:
    """Single lexical token with exact byte offsets inside a PDF content stream."""

    kind: str  # "ws" | "comment" | "name" | "string" | "hex" | "delim" | "word" | "inline_image"
    start: int
    end: int
    raw: bytes

    @property
    def text(self) -> str:
        return self.raw.decode("latin-1")

    @property
    def decoded_name(self) -> str:
        return decode_pdf_name(self.text)


def _scan_literal_string(data: bytes, idx: int) -> int:
    """Scan balanced PDF literal string (...) handling escapes and nested parentheses."""
    n = len(data)
    depth = 1
    i = idx + 1
    while i < n and depth > 0:
        b = data[i]
        if b == 0x5C:  # backslash escape
            i += 2
            continue
        if b == 0x28:  # '('
            depth += 1
        elif b == 0x29:  # ')'
            depth -= 1
        i += 1
    return i


def _scan_hex_string(data: bytes, idx: int) -> int:
    """Scan <...> hex string (distinct from << >> dictionary delimiters)."""
    n = len(data)
    i = idx + 1
    while i < n:
        if data[i] == 0x3E:  # '>'
            return i + 1
        i += 1
    return n


def _scan_inline_image(data: bytes, bi_start: int) -> int:
    """Advance past a PDF inline image block `BI ... ID <binary> EI`."""
    n = len(data)
    i = bi_start + 2
    while i < n:
        b = data[i]
        if b == 0x28:
            i = _scan_literal_string(data, i)
            continue
        if b == 0x25:
            while i < n and data[i] not in (0x0A, 0x0D):
                i += 1
            continue
        if b not in _STOP_BYTES:
            word_start = i
            while i < n and data[i] not in _STOP_BYTES:
                i += 1
            if data[word_start:i] == b"ID":
                if i < n and data[i] in _WHITESPACE:
                    i += 1
                while i + 2 <= n:
                    if (
                        i > 0
                        and data[i - 1] in _WHITESPACE
                        and data[i : i + 2] == b"EI"
                        and (i + 2 == n or data[i + 2] in _STOP_BYTES)
                    ):
                        return i + 2
                    i += 1
                return n
            continue
        i += 1
    return n


def tokenize_content_stream(data: bytes) -> List[StreamToken]:
    """Tokenize a PDF content stream so concatenating token.raw yields exact original bytes."""
    tokens: List[StreamToken] = []
    n = len(data)
    i = 0

    while i < n:
        b = data[i]
        if b in _WHITESPACE:
            start = i
            while i < n and data[i] in _WHITESPACE:
                i += 1
            tokens.append(StreamToken("ws", start, i, data[start:i]))
        elif b == 0x25:  # '%' comment
            start = i
            while i < n and data[i] not in (0x0A, 0x0D):
                i += 1
            tokens.append(StreamToken("comment", start, i, data[start:i]))
        elif b == 0x28:  # '(' literal string
            end = _scan_literal_string(data, i)
            tokens.append(StreamToken("string", i, end, data[i:end]))
            i = end
        elif b == 0x3C:  # '<' hex string or '<<' dict start
            if i + 1 < n and data[i + 1] == 0x3C:
                tokens.append(StreamToken("delim", i, i + 2, data[i : i + 2]))
                i += 2
            else:
                end = _scan_hex_string(data, i)
                tokens.append(StreamToken("hex", i, end, data[i:end]))
                i = end
        elif b == 0x3E:  # '>' or '>>'
            if i + 1 < n and data[i + 1] == 0x3E:
                tokens.append(StreamToken("delim", i, i + 2, data[i : i + 2]))
                i += 2
            else:
                tokens.append(StreamToken("delim", i, i + 1, data[i : i + 1]))
                i += 1
        elif b == 0x2F:  # '/' Name
            start = i
            i += 1
            while i < n and data[i] not in _STOP_BYTES:
                i += 1
            tokens.append(StreamToken("name", start, i, data[start:i]))
        elif b in _DELIMITERS:
            tokens.append(StreamToken("delim", i, i + 1, data[i : i + 1]))
            i += 1
        else:
            start = i
            while i < n and data[i] not in _STOP_BYTES:
                i += 1
            raw_word = data[start:i]
            if raw_word == b"BI":
                end = _scan_inline_image(data, start)
                tokens.append(StreamToken("inline_image", start, end, data[start:end]))
                i = end
            else:
                tokens.append(StreamToken("word", start, i, raw_word))

    return tokens


def find_do_invocations(tokens: Sequence[StreamToken]) -> List[Tuple[int, str]]:
    """Return `(token_index_of_name, decoded_resource_name)` pairs for every `/Name Do` invocation."""
    hits: List[Tuple[int, str]] = []
    prev_sig_idx: Optional[int] = None
    for idx, tok in enumerate(tokens):
        if tok.kind in ("ws", "comment"):
            continue
        if tok.kind == "word" and tok.raw == b"Do" and prev_sig_idx is not None:
            prev_tok = tokens[prev_sig_idx]
            if prev_tok.kind == "name":
                hits.append((prev_sig_idx, strip_pdf_name_slash(prev_tok.decoded_name)))
        prev_sig_idx = idx
    return hits


__all__ = [
    "PdfArrayObj",
    "PdfDictObj",
    "PdfObjectParser",
    "PdfRawAtom",
    "StreamToken",
    "decode_pdf_name",
    "encode_pdf_name",
    "find_do_invocations",
    "read_subdict_entries",
    "read_subdict_keys",
    "serialize_pdf_obj",
    "strip_pdf_name_slash",
    "tokenize_content_stream",
    "write_pdf_dict_object",
]
