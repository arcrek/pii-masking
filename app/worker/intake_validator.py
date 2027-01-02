"""Isolated deep PDF-bomb & integrity validator subprocess (OPS-03*).

Always invoked inside a scrubbed, RSS-capped, timeout-bounded worker subprocess via:
    python -m app.worker.intake_validator --input <pdf> --output <json> [limits...]

Outputs strictly PII-free JSON telemetry and structured rejection codes:
- PDF_CORRUPTED
- PDF_ENCRYPTED
- PDF_LIMIT_EXCEEDED
- PDF_BOMB_DETECTED
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import re
import sys
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import fitz  # PyMuPDF — ONLY imported inside isolated worker subprocesses

_PDF_MAGIC = b"%PDF-"
_EXACT_FILTER_NAME_RE = re.compile(r"^/([A-Za-z0-9]+)$")
_EXACT_FILTER_ARRAY_RE = re.compile(r"^\[\s*((?:/[A-Za-z0-9]+\s*)+)\]$")
_FILTER_TOKEN_RE = re.compile(r"/([A-Za-z0-9]+)")

_IMAGE_CODEC_FILTERS = frozenset(
    {"DCTDecode", "DCT", "JPXDecode", "JBIG2Decode", "CCITTFaxDecode", "CCF"}
)
_FLATE_FILTERS = frozenset({"FlateDecode", "Fl"})
_CONTRACTING_ASCII_FILTERS = frozenset({"ASCIIHexDecode", "AHx", "ASCII85Decode", "A85"})
_ASCII85_FILTERS = frozenset({"ASCII85Decode", "A85"})
_ASCIIHEX_FILTERS = frozenset({"ASCIIHexDecode", "AHx"})
_PDF_WHITESPACE_BYTES = b" \t\n\r\x0c\x00"
_UNSUPPORTED_COMPRESSION_FILTERS = frozenset({"LZWDecode", "LZW", "RunLengthDecode", "RL"})
_ZLIB_STEP_BYTES = 1024 * 1024  # 1 MiB bounded streaming decompression slice

DEFAULT_MAX_PAGES = 100
DEFAULT_MAX_XREF_OBJECTS = 50_000
DEFAULT_MAX_UNCOMPRESSED_MB = 256
DEFAULT_MAX_STREAM_INFLATION_MB = 10
DEFAULT_MAX_INFLATION_RATIO = 100.0
DEFAULT_MAX_IMAGE_PIXELS = 50_000_000
DEFAULT_MAX_TOTAL_IMAGE_PIXELS = 200_000_000


def _result_payload(
    *,
    ok: bool,
    error_code: Optional[str] = None,
    reason: Optional[str] = None,
    page_count: int = 0,
    xref_count: int = 0,
    total_uncompressed_bytes: int = 0,
    total_image_pixels: int = 0,
) -> Dict[str, Any]:
    return {
        "ok": ok,
        "error_code": error_code,
        "reason": reason,
        "page_count": int(page_count),
        "xref_count": int(xref_count),
        "total_uncompressed_bytes": int(total_uncompressed_bytes),
        "total_image_pixels": int(total_image_pixels),
    }


def _parse_int_xref_key(doc: fitz.Document, xref: int, key: str) -> Optional[int]:
    kind, val = doc.xref_get_key(xref, key)
    if kind == "null":
        return None
    if kind == "int":
        return int(val)
    if kind == "float":
        return int(float(val))
    raise ValueError(f"Non-numeric xref value for /{key}: kind={kind}")


def _has_trailer_encrypt(doc: fitz.Document) -> bool:
    """Inspect trailer /Encrypt key; propagates parser errors so caller fails closed."""
    kind, val = doc.xref_get_key(-1, "Encrypt")
    return kind != "null" and val != "null"


def _parse_stream_filters_strict(
    doc: fitz.Document, xref: int
) -> Tuple[Optional[List[str]], Optional[str]]:
    """Strictly parse `/Filter` without accepting indirect refs, prefixes, or malformed tokens.

    Returns `(filter_names, None)` on valid parse, or `(None, error_code)` on rejection.
    """
    try:
        kind, raw_val = doc.xref_get_key(xref, "Filter")
    except Exception:
        return None, "PDF_CORRUPTED"

    if kind == "null":
        return [], None

    val = str(raw_val).strip()
    if kind == "name":
        match = _EXACT_FILTER_NAME_RE.fullmatch(val)
        if not match:
            return None, "PDF_CORRUPTED"
        return [match.group(1)], None

    if kind == "array":
        arr_match = _EXACT_FILTER_ARRAY_RE.fullmatch(val)
        if not arr_match:
            return None, "PDF_CORRUPTED"
        names = _FILTER_TOKEN_RE.findall(arr_match.group(1))
        if not names:
            return None, "PDF_CORRUPTED"
        return names, None

    # Indirect references (kind == "xref") or unexpected types fail closed
    return None, "PDF_CORRUPTED"


def _decode_ascii_filter_bounded(
    filter_name: str,
    raw_bytes: Optional[bytes],
    *,
    remaining_total_budget: int,
    max_stream_inflation_bytes: int,
    max_inflation_ratio: float,
) -> Tuple[Optional[bytes], Optional[str]]:
    """Decode an ISO 32000-1 ASCII85Decode or ASCIIHexDecode stream with pre-allocation bounds."""
    if raw_bytes is None or len(raw_bytes) == 0:
        return None, "PDF_CORRUPTED"

    raw_len = len(raw_bytes)
    if filter_name in _ASCII85_FILTERS:
        eod_idx = raw_bytes.find(b"~>")
        if eod_idx == -1:
            return None, "PDF_CORRUPTED"
        if raw_bytes[eod_idx + 2 :].translate(None, _PDF_WHITESPACE_BYTES):
            return None, "PDF_CORRUPTED"
        payload = raw_bytes[:eod_idx]
        z_count = payload.count(b"z")
        ws_count = sum(
            payload.count(bytes([b])) for b in _PDF_WHITESPACE_BYTES
        )
        b85_digits = len(payload) - z_count - ws_count
        if b85_digits < 0:
            return None, "PDF_CORRUPTED"
        estimated_max_bytes = (z_count * 4) + ((b85_digits * 4 + 4) // 5)
        if estimated_max_bytes > remaining_total_budget:
            return None, "PDF_BOMB_DETECTED"
        if estimated_max_bytes > max_stream_inflation_bytes and (
            (estimated_max_bytes / raw_len) > max_inflation_ratio
        ):
            return None, "PDF_BOMB_DETECTED"
        try:
            decoded = base64.a85decode(
                payload,
                foldspaces=False,
                adobe=False,
                ignorechars=_PDF_WHITESPACE_BYTES,
            )
        except ValueError:
            return None, "PDF_CORRUPTED"
        return decoded, None

    if filter_name in _ASCIIHEX_FILTERS:
        eod_idx = raw_bytes.find(b">")
        if eod_idx == -1:
            return None, "PDF_CORRUPTED"
        if raw_bytes[eod_idx + 1 :].translate(None, _PDF_WHITESPACE_BYTES):
            return None, "PDF_CORRUPTED"
        hex_body = raw_bytes[:eod_idx].translate(None, _PDF_WHITESPACE_BYTES)
        estimated_bytes = (len(hex_body) + 1) // 2
        if estimated_bytes > remaining_total_budget:
            return None, "PDF_BOMB_DETECTED"
        if len(hex_body) % 2 == 1:
            hex_body = hex_body + b"0"
        try:
            decoded = binascii.unhexlify(hex_body)
        except (binascii.Error, ValueError):
            return None, "PDF_CORRUPTED"
        return decoded, None

    return None, "PDF_CORRUPTED"


def _bounded_flate_uncompressed_len(
    raw_bytes: bytes,
    *,
    remaining_total_budget: int,
    max_stream_inflation_bytes: int,
    max_inflation_ratio: float,
    ratio_denominator: Optional[int] = None,
) -> tuple[Optional[int], Optional[str]]:
    """Decompress a FlateDecode stream in bounded 1 MiB steps and verify complete EOF.

    Rejects empty payloads and truncated/incomplete streams as `PDF_CORRUPTED`.
    """
    raw_len = len(raw_bytes)
    if raw_len == 0:
        return 0, "PDF_CORRUPTED"
    denom = max(1, min(raw_len, int(ratio_denominator))) if ratio_denominator is not None else raw_len

    # First try standard zlib wrapper; fall back to raw deflate if headerless
    for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
        decomp = zlib.decompressobj(wbits)
        observed = 0
        pending = raw_bytes
        try:
            while pending:
                chunk = decomp.decompress(pending, _ZLIB_STEP_BYTES)
                observed += len(chunk)
                if observed > remaining_total_budget:
                    return observed, "PDF_BOMB_DETECTED"
                if observed > max_stream_inflation_bytes and (
                    (observed / denom) > max_inflation_ratio
                ):
                    return observed, "PDF_BOMB_DETECTED"
                pending = decomp.unconsumed_tail
                if not chunk and pending:
                    return observed, "PDF_CORRUPTED"
            tail = decomp.flush(_ZLIB_STEP_BYTES)
            observed += len(tail)
            if observed > remaining_total_budget:
                return observed, "PDF_BOMB_DETECTED"
            if observed > max_stream_inflation_bytes and (
                (observed / denom) > max_inflation_ratio
            ):
                return observed, "PDF_BOMB_DETECTED"
            if not decomp.eof:
                return observed, "PDF_CORRUPTED"
            return observed, None
        except zlib.error:
            if wbits == zlib.MAX_WBITS:
                continue
            return observed, "PDF_CORRUPTED"
    return None, "PDF_CORRUPTED"


def _inspect_image_xref_dims(
    doc: fitz.Document,
    xref: int,
    *,
    max_image_pixels: int,
) -> Tuple[Optional[int], Optional[str]]:
    """Read /Width and /Height directly from an image XObject xref without decoding a Pixmap."""
    try:
        img_w = _parse_int_xref_key(doc, xref, "Width")
        img_h = _parse_int_xref_key(doc, xref, "Height")
    except Exception:
        return None, "PDF_CORRUPTED"

    if img_w is None or img_h is None or img_w <= 0 or img_h <= 0:
        return None, "PDF_CORRUPTED"

    pixels = img_w * img_h
    if pixels > max_image_pixels:
        return pixels, "PDF_BOMB_DETECTED"
    return pixels, None


def validate_pdf_file(
    input_path: Path,
    *,
    max_pages: int = DEFAULT_MAX_PAGES,
    max_xref_objects: int = DEFAULT_MAX_XREF_OBJECTS,
    max_uncompressed_mb: float = DEFAULT_MAX_UNCOMPRESSED_MB,
    max_stream_inflation_mb: float = DEFAULT_MAX_STREAM_INFLATION_MB,
    max_inflation_ratio: float = DEFAULT_MAX_INFLATION_RATIO,
    max_image_pixels: int = DEFAULT_MAX_IMAGE_PIXELS,
    max_total_image_pixels: int = DEFAULT_MAX_TOTAL_IMAGE_PIXELS,
) -> Dict[str, Any]:
    """Perform deep structural, encryption, and PDF-bomb validation using PyMuPDF."""
    path = Path(input_path)
    if path.is_symlink() or not path.is_file():
        return _result_payload(
            ok=False,
            error_code="PDF_CORRUPTED",
            reason="Input PDF file is missing or not a regular file.",
        )

    try:
        with open(path, "rb") as fh:
            header = fh.read(len(_PDF_MAGIC))
    except OSError:
        return _result_payload(
            ok=False,
            error_code="PDF_CORRUPTED",
            reason="Input PDF file could not be read.",
        )

    if header != _PDF_MAGIC:
        return _result_payload(
            ok=False,
            error_code="PDF_CORRUPTED",
            reason="Input file does not start with valid %PDF- signature.",
        )

    # Silence MuPDF stderr noise so no raw PDF object snippets leak into stderr
    try:
        fitz.TOOLS.mupdf_display_errors(False)
        fitz.TOOLS.mupdf_display_warnings(False)
    except Exception:
        pass

    try:
        doc = fitz.open(str(path), filetype="pdf")
    except Exception:
        return _result_payload(
            ok=False,
            error_code="PDF_CORRUPTED",
            reason="PDF parser failed to open document.",
        )

    max_uncompressed_bytes = int(max_uncompressed_mb * 1024 * 1024)
    max_stream_inflation_bytes = int(max_stream_inflation_mb * 1024 * 1024)
    page_count = 0
    xref_count = 0
    total_uncompressed_bytes = 0
    total_image_pixels = 0

    try:
        try:
            trailer_encrypted = _has_trailer_encrypt(doc)
        except Exception:
            return _result_payload(
                ok=False,
                error_code="PDF_CORRUPTED",
                reason="Failed to inspect PDF trailer encryption metadata.",
            )

        if (
            bool(getattr(doc, "is_encrypted", False))
            or bool(getattr(doc, "needs_pass", False))
            or trailer_encrypted
        ):
            return _result_payload(
                ok=False,
                error_code="PDF_ENCRYPTED",
                reason="Encrypted or password-protected PDFs are rejected.",
            )

        if bool(getattr(doc, "is_repaired", False)):
            return _result_payload(
                ok=False,
                error_code="PDF_CORRUPTED",
                reason="PDF required parser repair and is rejected.",
            )

        page_count = int(doc.page_count)
        if page_count <= 0:
            return _result_payload(
                ok=False,
                error_code="PDF_CORRUPTED",
                reason="PDF document contains zero pages.",
                page_count=page_count,
            )

        if page_count > max_pages:
            return _result_payload(
                ok=False,
                error_code="PDF_LIMIT_EXCEEDED",
                reason=f"PDF page count ({page_count}) exceeds limit ({max_pages}).",
                page_count=page_count,
            )

        xref_count = int(doc.xref_length())
        if xref_count > max_xref_objects:
            return _result_payload(
                ok=False,
                error_code="PDF_BOMB_DETECTED",
                reason=f"PDF xref object count ({xref_count}) exceeds limit ({max_xref_objects}).",
                page_count=page_count,
                xref_count=xref_count,
            )

        # Inspect xref objects & streams (fail CLOSED on inspection errors; zero Pixmap decoding)
        has_xref_is_image = hasattr(doc, "xref_is_image")
        validated_image_xref_pixels: Dict[int, int] = {}

        for xref in range(1, xref_count):
            is_img = False
            if has_xref_is_image:
                try:
                    is_img = bool(doc.xref_is_image(xref))
                except Exception:
                    return _result_payload(
                        ok=False,
                        error_code="PDF_CORRUPTED",
                        reason="Failed to inspect PDF image XObject metadata.",
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes,
                    )
                if is_img:
                    img_pixels, img_err = _inspect_image_xref_dims(
                        doc, xref, max_image_pixels=max_image_pixels
                    )
                    if img_err is not None:
                        return _result_payload(
                            ok=False,
                            error_code=img_err,
                            reason=(
                                "Embedded image XObject exceeds per-image pixel limit."
                                if img_err == "PDF_BOMB_DETECTED"
                                else "Malformed or non-positive PDF image XObject dimensions."
                            ),
                            page_count=page_count,
                            xref_count=xref_count,
                            total_uncompressed_bytes=total_uncompressed_bytes,
                            total_image_pixels=int(img_pixels or 0),
                        )
                    assert img_pixels is not None
                    validated_image_xref_pixels[xref] = img_pixels

            try:
                is_stream = bool(doc.xref_is_stream(xref))
            except Exception:
                return _result_payload(
                    ok=False,
                    error_code="PDF_CORRUPTED",
                    reason="Failed to inspect PDF xref stream status.",
                    page_count=page_count,
                    xref_count=xref_count,
                    total_uncompressed_bytes=total_uncompressed_bytes,
                )
            if not is_stream:
                continue

            # Pre-decompression metadata checks: /Length and strict /Filter validation
            try:
                declared_len = _parse_int_xref_key(doc, xref, "Length")
            except Exception:
                return _result_payload(
                    ok=False,
                    error_code="PDF_CORRUPTED",
                    reason="Malformed PDF stream /Length metadata.",
                    page_count=page_count,
                    xref_count=xref_count,
                    total_uncompressed_bytes=total_uncompressed_bytes,
                )

            if declared_len is not None:
                if declared_len < 0:
                    return _result_payload(
                        ok=False,
                        error_code="PDF_CORRUPTED",
                        reason="PDF stream declares negative /Length.",
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes,
                    )
                if declared_len > max_uncompressed_bytes:
                    return _result_payload(
                        ok=False,
                        error_code="PDF_BOMB_DETECTED",
                        reason="PDF stream declared /Length exceeds allowed uncompressed budget.",
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes,
                    )

            filters, filter_err = _parse_stream_filters_strict(doc, xref)
            if filter_err is not None or filters is None:
                return _result_payload(
                    ok=False,
                    error_code=filter_err or "PDF_CORRUPTED",
                    reason="Malformed, indirect, or invalid PDF stream /Filter entry.",
                    page_count=page_count,
                    xref_count=xref_count,
                    total_uncompressed_bytes=total_uncompressed_bytes,
                )

            is_allowed_ascii_flate_chain = (
                len(filters) == 2
                and filters[0] in _CONTRACTING_ASCII_FILTERS
                and filters[1] in _FLATE_FILTERS
            )
            if len(filters) > 1 and not is_allowed_ascii_flate_chain:
                return _result_payload(
                    ok=False,
                    error_code="PDF_BOMB_DETECTED",
                    reason="Chained PDF stream filters are rejected.",
                    page_count=page_count,
                    xref_count=xref_count,
                    total_uncompressed_bytes=total_uncompressed_bytes,
                )

            if "Crypt" in filters:
                return _result_payload(
                    ok=False,
                    error_code="PDF_ENCRYPTED",
                    reason="PDF stream uses /Crypt filter and is rejected.",
                    page_count=page_count,
                    xref_count=xref_count,
                    total_uncompressed_bytes=total_uncompressed_bytes,
                )

            try:
                raw_bytes = doc.xref_stream_raw(xref)
            except Exception:
                return _result_payload(
                    ok=False,
                    error_code="PDF_CORRUPTED",
                    reason="Failed to read raw PDF object stream.",
                    page_count=page_count,
                    xref_count=xref_count,
                    total_uncompressed_bytes=total_uncompressed_bytes,
                )

            raw_len = len(raw_bytes) if raw_bytes is not None else 0
            remaining_budget = max_uncompressed_bytes - total_uncompressed_bytes

            if not filters:
                uncompressed_len = raw_len
            elif len(filters) == 1 and filters[0] in _CONTRACTING_ASCII_FILTERS:
                ascii_decoded, ascii_err = _decode_ascii_filter_bounded(
                    filters[0],
                    raw_bytes,
                    remaining_total_budget=remaining_budget,
                    max_stream_inflation_bytes=max_stream_inflation_bytes,
                    max_inflation_ratio=max_inflation_ratio,
                )
                if ascii_err is not None or ascii_decoded is None:
                    return _result_payload(
                        ok=False,
                        error_code=ascii_err or "PDF_CORRUPTED",
                        reason=(
                            "PDF ASCII stream exceeded safe size limit."
                            if ascii_err == "PDF_BOMB_DETECTED"
                            else "Failed to decode ASCII-encoded PDF stream."
                        ),
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes,
                    )
                uncompressed_len = len(ascii_decoded)
            elif is_allowed_ascii_flate_chain:
                ascii_decoded, ascii_err = _decode_ascii_filter_bounded(
                    filters[0],
                    raw_bytes,
                    remaining_total_budget=remaining_budget,
                    max_stream_inflation_bytes=max_stream_inflation_bytes,
                    max_inflation_ratio=max_inflation_ratio,
                )
                if ascii_err is not None or ascii_decoded is None or len(ascii_decoded) == 0:
                    return _result_payload(
                        ok=False,
                        error_code=ascii_err or "PDF_CORRUPTED",
                        reason=(
                            "PDF ASCII+FlateDecode stream exceeded safe size limit."
                            if ascii_err == "PDF_BOMB_DETECTED"
                            else "Failed to decode outer ASCII layer of chained PDF stream."
                        ),
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes,
                    )
                observed_len, stream_err = _bounded_flate_uncompressed_len(
                    ascii_decoded,
                    remaining_total_budget=remaining_budget,
                    max_stream_inflation_bytes=max_stream_inflation_bytes,
                    max_inflation_ratio=max_inflation_ratio,
                    ratio_denominator=min(raw_len, len(ascii_decoded)),
                )
                if stream_err is not None:
                    return _result_payload(
                        ok=False,
                        error_code=stream_err,
                        reason=(
                            "PDF ASCII+FlateDecode stream exceeded safe inflation or size limit."
                            if stream_err == "PDF_BOMB_DETECTED"
                            else "Failed to decode FlateDecode layer of chained PDF stream."
                        ),
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes + int(observed_len or 0),
                    )
                uncompressed_len = int(observed_len or 0)
            elif len(filters) == 1 and filters[0] in _IMAGE_CODEC_FILTERS:
                # Image codecs require valid positive image XObject dimensions
                if xref not in validated_image_xref_pixels:
                    img_pixels, img_err = _inspect_image_xref_dims(
                        doc, xref, max_image_pixels=max_image_pixels
                    )
                    if img_err is not None:
                        return _result_payload(
                            ok=False,
                            error_code=img_err,
                            reason="Image codec stream missing valid positive dimensions or exceeds cap.",
                            page_count=page_count,
                            xref_count=xref_count,
                            total_uncompressed_bytes=total_uncompressed_bytes,
                            total_image_pixels=int(img_pixels or 0),
                        )
                    assert img_pixels is not None
                    validated_image_xref_pixels[xref] = img_pixels
                uncompressed_len = raw_len
            elif len(filters) == 1 and filters[0] in _FLATE_FILTERS:
                if raw_bytes is None or len(raw_bytes) == 0:
                    return _result_payload(
                        ok=False,
                        error_code="PDF_CORRUPTED",
                        reason="Empty or missing FlateDecode PDF stream payload.",
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes,
                    )
                observed_len, stream_err = _bounded_flate_uncompressed_len(
                    raw_bytes,
                    remaining_total_budget=remaining_budget,
                    max_stream_inflation_bytes=max_stream_inflation_bytes,
                    max_inflation_ratio=max_inflation_ratio,
                )
                if stream_err is not None:
                    return _result_payload(
                        ok=False,
                        error_code=stream_err,
                        reason=(
                            "PDF FlateDecode stream exceeded safe inflation or size limit."
                            if stream_err == "PDF_BOMB_DETECTED"
                            else "Failed to decode FlateDecode PDF stream."
                        ),
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes + int(observed_len or 0),
                    )
                uncompressed_len = int(observed_len or 0)
            elif len(filters) == 1 and filters[0] in _UNSUPPORTED_COMPRESSION_FILTERS:
                return _result_payload(
                    ok=False,
                    error_code="PDF_BOMB_DETECTED",
                    reason="Unsupported potentially expanding PDF stream filter rejected.",
                    page_count=page_count,
                    xref_count=xref_count,
                    total_uncompressed_bytes=total_uncompressed_bytes,
                )
            else:
                return _result_payload(
                    ok=False,
                    error_code="PDF_CORRUPTED",
                    reason="Unrecognized PDF stream filter rejected.",
                    page_count=page_count,
                    xref_count=xref_count,
                    total_uncompressed_bytes=total_uncompressed_bytes,
                )

            total_uncompressed_bytes += uncompressed_len

            if total_uncompressed_bytes > max_uncompressed_bytes:
                return _result_payload(
                    ok=False,
                    error_code="PDF_BOMB_DETECTED",
                    reason="Total uncompressed PDF stream size exceeds allowed limit.",
                    page_count=page_count,
                    xref_count=xref_count,
                    total_uncompressed_bytes=total_uncompressed_bytes,
                )

            if uncompressed_len > max_stream_inflation_bytes:
                if raw_len == 0 or (uncompressed_len / raw_len) > max_inflation_ratio:
                    return _result_payload(
                        ok=False,
                        error_code="PDF_BOMB_DETECTED",
                        reason="PDF stream inflation ratio exceeds safe threshold.",
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes,
                    )

        # Inspect every page's image pixel budget WITHOUT constructing Pixmaps
        for page_index in range(page_count):
            try:
                page = doc.load_page(page_index)
                page_images = page.get_images(full=True)
            except Exception:
                return _result_payload(
                    ok=False,
                    error_code="PDF_CORRUPTED",
                    reason="Failed to inspect PDF page image references.",
                    page_count=page_count,
                    xref_count=xref_count,
                    total_uncompressed_bytes=total_uncompressed_bytes,
                    total_image_pixels=total_image_pixels,
                )

            page_xref_pixels = 0
            for img_tuple in page_images:
                img_xref = int(img_tuple[0])
                if img_xref in validated_image_xref_pixels:
                    pixels = validated_image_xref_pixels[img_xref]
                else:
                    checked_pixels, img_err = _inspect_image_xref_dims(
                        doc, img_xref, max_image_pixels=max_image_pixels
                    )
                    if img_err is not None or checked_pixels is None:
                        return _result_payload(
                            ok=False,
                            error_code=img_err or "PDF_CORRUPTED",
                            reason=(
                                "Embedded image exceeds per-image pixel limit."
                                if img_err == "PDF_BOMB_DETECTED"
                                else "PDF page image has missing or invalid dimensions."
                            ),
                            page_count=page_count,
                            xref_count=xref_count,
                            total_uncompressed_bytes=total_uncompressed_bytes,
                            total_image_pixels=total_image_pixels + int(checked_pixels or 0),
                        )
                    pixels = checked_pixels
                    validated_image_xref_pixels[img_xref] = pixels

                if pixels > max_image_pixels:
                    return _result_payload(
                        ok=False,
                        error_code="PDF_BOMB_DETECTED",
                        reason="Embedded image exceeds per-image pixel limit.",
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes,
                        total_image_pixels=total_image_pixels + pixels,
                    )
                page_xref_pixels += pixels
                if total_image_pixels + page_xref_pixels > max_total_image_pixels:
                    return _result_payload(
                        ok=False,
                        error_code="PDF_BOMB_DETECTED",
                        reason="Cumulative embedded image pixels exceed document limit.",
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes,
                        total_image_pixels=total_image_pixels + page_xref_pixels,
                    )

            # Also inspect placed/inline images via get_image_info(hashes=False, xrefs=False) (no Pixmap!)
            try:
                image_infos = page.get_image_info(hashes=False, xrefs=False)
            except Exception:
                return _result_payload(
                    ok=False,
                    error_code="PDF_CORRUPTED",
                    reason="Failed to inspect PDF page image placements.",
                    page_count=page_count,
                    xref_count=xref_count,
                    total_uncompressed_bytes=total_uncompressed_bytes,
                    total_image_pixels=total_image_pixels,
                )

            page_info_pixels = 0
            for info in image_infos:
                raw_w = info.get("width")
                raw_h = info.get("height")
                if raw_w is None or raw_h is None:
                    return _result_payload(
                        ok=False,
                        error_code="PDF_CORRUPTED",
                        reason="PDF page image placement missing dimensions.",
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes,
                        total_image_pixels=total_image_pixels,
                    )
                width = int(raw_w)
                height = int(raw_h)
                if width <= 0 or height <= 0:
                    return _result_payload(
                        ok=False,
                        error_code="PDF_CORRUPTED",
                        reason="PDF page image placement has non-positive dimensions.",
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes,
                        total_image_pixels=total_image_pixels,
                    )
                pixels = width * height
                if pixels > max_image_pixels:
                    return _result_payload(
                        ok=False,
                        error_code="PDF_BOMB_DETECTED",
                        reason="Embedded image exceeds per-image pixel limit.",
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes,
                        total_image_pixels=total_image_pixels + pixels,
                    )
                page_info_pixels += pixels
                if total_image_pixels + page_info_pixels > max_total_image_pixels:
                    return _result_payload(
                        ok=False,
                        error_code="PDF_BOMB_DETECTED",
                        reason="Cumulative embedded image pixels exceed document limit.",
                        page_count=page_count,
                        xref_count=xref_count,
                        total_uncompressed_bytes=total_uncompressed_bytes,
                        total_image_pixels=total_image_pixels + page_info_pixels,
                    )

            total_image_pixels += max(page_xref_pixels, page_info_pixels)
            if total_image_pixels > max_total_image_pixels:
                return _result_payload(
                    ok=False,
                    error_code="PDF_BOMB_DETECTED",
                    reason="Cumulative embedded image pixels exceed document limit.",
                    page_count=page_count,
                    xref_count=xref_count,
                    total_uncompressed_bytes=total_uncompressed_bytes,
                    total_image_pixels=total_image_pixels,
                )

        return _result_payload(
            ok=True,
            error_code=None,
            reason=None,
            page_count=page_count,
            xref_count=xref_count,
            total_uncompressed_bytes=total_uncompressed_bytes,
            total_image_pixels=total_image_pixels,
        )
    finally:
        doc.close()


def _write_json_atomic(output_path: Path, payload: Dict[str, Any]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.parent / f".{output_path.name}.tmp.{os.getpid()}"
    serialized = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(serialized)
    os.replace(tmp_path, output_path)


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Isolated PDF integrity & bomb validator (OPS-03)."
    )
    parser.add_argument("--input", required=True, help="Path to quarantine PDF file.")
    parser.add_argument("--output", required=True, help="Path to write JSON validation result.")
    parser.add_argument("--max-pages", type=int, default=DEFAULT_MAX_PAGES)
    parser.add_argument("--max-xref", type=int, default=DEFAULT_MAX_XREF_OBJECTS)
    parser.add_argument("--max-uncompressed-mb", type=float, default=DEFAULT_MAX_UNCOMPRESSED_MB)
    parser.add_argument(
        "--max-stream-inflation-mb", type=float, default=DEFAULT_MAX_STREAM_INFLATION_MB
    )
    parser.add_argument("--max-inflation-ratio", type=float, default=DEFAULT_MAX_INFLATION_RATIO)
    parser.add_argument("--max-image-pixels", type=int, default=DEFAULT_MAX_IMAGE_PIXELS)
    parser.add_argument(
        "--max-total-image-pixels", type=int, default=DEFAULT_MAX_TOTAL_IMAGE_PIXELS
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    result = validate_pdf_file(
        Path(args.input),
        max_pages=args.max_pages,
        max_xref_objects=args.max_xref,
        max_uncompressed_mb=args.max_uncompressed_mb,
        max_stream_inflation_mb=args.max_stream_inflation_mb,
        max_inflation_ratio=args.max_inflation_ratio,
        max_image_pixels=args.max_image_pixels,
        max_total_image_pixels=args.max_total_image_pixels,
    )
    _write_json_atomic(Path(args.output), result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
