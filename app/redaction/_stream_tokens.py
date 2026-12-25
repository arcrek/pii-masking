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


def read_subdict_keys(
    doc: pymupdf.Document,
    owner_xref: int,
    subpath: str,
    *,
    max_depth: int = 64,
) -> List[str]:
    """Return unprefixed entry keys under `subpath`, failing closed on malformed subdicts."""
    vt, vv = doc.xref_get_key(owner_xref, subpath)
    if vt == "null":
        return []
    if vt == "xref":
        m = _XREF_REF_RE.match(vv)
        if not m:
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"Malformed indirect reference at {subpath!r}.",
            )
        return list(doc.xref_get_keys(int(m.group(1))))
    if vt == "dict":
        parsed = PdfObjectParser(vv, max_depth=max_depth).parse_value()
        if not isinstance(parsed, PdfDictObj):
            raise UnsupportedPdfStructureError(
                "UNSUPPORTED_PDF_STRUCTURE",
                f"Expected PDF dict at {subpath!r}.",
            )
        return [decode_pdf_name(k).lstrip("/") for k, _ in parsed.entries]
    raise UnsupportedPdfStructureError(
        "UNSUPPORTED_PDF_STRUCTURE",
        f"Unexpected PDF type {vt!r} at {subpath!r}.",
    )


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
                hits.append((prev_sig_idx, prev_tok.decoded_name.lstrip("/")))
        prev_sig_idx = idx
    return hits


__all__ = [
    "PdfArrayObj",
    "PdfDictObj",
    "PdfObjectParser",
    "PdfRawAtom",
    "StreamToken",
    "decode_pdf_name",
    "find_do_invocations",
    "read_subdict_keys",
    "serialize_pdf_obj",
    "tokenize_content_stream",
]
