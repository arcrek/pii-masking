"""Byte-preserving PDF content stream tokenizer for safe XObject/OCG rewriting."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, List, Optional, Sequence, Tuple

import pymupdf

_XREF_REF_RE = re.compile(r"^\s*(\d+)\s+\d+\s+R\s*$")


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
    """Lossless recursive parser for PyMuPDF dictionary/array object strings."""

    def __init__(self, src: str) -> None:
        self.src = src
        self.n = len(src)
        self.pos = 0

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

    def parse_value(self) -> Optional[Any]:
        self._skip_ws_and_comments()
        if self.pos >= self.n:
            return None
        ch = self.src[self.pos]
        if ch == "<":
            if self.pos + 1 < self.n and self.src[self.pos + 1] == "<":
                return self._parse_dict()
            return self._read_hex_string()
        if ch == "[":
            return self._parse_array()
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

    def _parse_dict(self) -> PdfDictObj:
        self.pos += 2
        entries: List[Tuple[str, Any]] = []
        while self.pos < self.n:
            self._skip_ws_and_comments()
            if self.pos >= self.n:
                break
            if self.src.startswith(">>", self.pos):
                self.pos += 2
                break
            if self.src[self.pos] != "/":
                raise ValueError("Malformed PDF dictionary key.")
            key = self._read_word_or_name()
            val = self.parse_value()
            if val is None:
                raise ValueError("Malformed PDF dictionary value.")
            entries.append((key, val))
        return PdfDictObj(entries)

    def _parse_array(self) -> PdfArrayObj:
        self.pos += 1
        items: List[Any] = []
        while self.pos < self.n:
            self._skip_ws_and_comments()
            if self.pos >= self.n:
                break
            if self.src[self.pos] == "]":
                self.pos += 1
                break
            val = self.parse_value()
            if val is None:
                break
            items.append(val)
        return PdfArrayObj(items)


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


def read_subdict_keys(doc: pymupdf.Document, owner_xref: int, subpath: str) -> List[str]:
    """Return unprefixed entry keys under `subpath` whether stored inline or via indirect xref."""
    vt, vv = doc.xref_get_key(owner_xref, subpath)
    if vt == "xref":
        m = _XREF_REF_RE.match(vv)
        if not m:
            return []
        return list(doc.xref_get_keys(int(m.group(1))))
    if vt == "dict":
        try:
            parsed = PdfObjectParser(vv).parse_value()
        except ValueError:
            return []
        if isinstance(parsed, PdfDictObj):
            return [k.lstrip("/") for k, _ in parsed.entries]
    return []

_WHITESPACE = frozenset(b"\x00\x09\x0a\x0c\x0d\x20")
_DELIMITERS = frozenset(b"()<>[]{}/%")
_STOP_BYTES = _WHITESPACE | _DELIMITERS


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
                # Skip single delimiter whitespace after ID per ISO 32000-1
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
    """Return `(token_index_of_name, resource_name)` pairs for every `/Name Do` invocation."""
    hits: List[Tuple[int, str]] = []
    prev_sig_idx: Optional[int] = None
    for idx, tok in enumerate(tokens):
        if tok.kind in ("ws", "comment"):
            continue
        if tok.kind == "word" and tok.raw == b"Do" and prev_sig_idx is not None:
            prev_tok = tokens[prev_sig_idx]
            if prev_tok.kind == "name":
                hits.append((prev_sig_idx, prev_tok.text.lstrip("/")))
        prev_sig_idx = idx
    return hits


__all__ = [
    "PdfArrayObj",
    "PdfDictObj",
    "PdfObjectParser",
    "PdfRawAtom",
    "StreamToken",
    "find_do_invocations",
    "read_subdict_keys",
    "serialize_pdf_obj",
    "tokenize_content_stream",
]
