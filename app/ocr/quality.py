"""Unified PII-free page quality and enum warning evaluator (OCR-08).

Produces strictly canonical ``PageQuality`` values (``OK``, ``NEEDS_ATTENTION``, ``FAILED``)
and deduplicated uppercase warning enum codes matching ``frontend/dlpHelpers.js``
(``PAGE_WARNING_MESSAGES``) with zero raw PII leakage and zero fitz/pymupdf/cv2 imports.
"""

from __future__ import annotations

import math
import unicodedata
from typing import List, Optional, Sequence, Tuple

from app.contracts.document_ir import PageClassification, PageQuality, TokenIR

# Canonical warning enum codes aligned 1:1 with frontend/dlpHelpers.js PAGE_WARNING_MESSAGES.
ALLOWED_PAGE_WARNING_CODES: frozenset[str] = frozenset(
    {
        "PDF_BOMB_DETECTED",
        "PDF_UNSUPPORTED_FILTER",
        "UNTRUSTED_INVISIBLE_OCR_LAYER",
        "VECTOR_ONLY_NO_SELECTABLE_TEXT",
        "EMPTY_PAGE_NO_TEXT_OR_IMAGE",
        "EMPTY_NATIVE_TEXT",
        "NATIVE_EXTRACTION_FAILED",
        "SCANNED_EXTRACTION_FAILED",
        "OCR_ENGINE_ERROR",
        "OCR_TIMEOUT",
        "OCR_EXTRACTION_FAILED",
        "OCR_ENGINE_UNAVAILABLE",
        "LOW_OCR_CONFIDENCE",
        "EMPTY_IMAGE_PAGE",
        "ML_DEGRADED_RULE_ONLY",
        "GARBLED_TEXT",
        "HANDWRITING_SUSPECTED",
        "VERIFICATION_FAILED",
        "VERIFICATION_INCONCLUSIVE",
        "EXPORT_SUPERSEDED",
        "PAGE_RETRY_SUPERSEDED",
        "JOB_LEASE_EXPIRED_MAX_ATTEMPTS",
        "REDACTION_ENGINE_UNAVAILABLE",
    }
)

_OCR_FAILURE_CODES: frozenset[str] = frozenset(
    {
        "SCANNED_EXTRACTION_FAILED",
        "OCR_ENGINE_ERROR",
        "OCR_TIMEOUT",
        "OCR_EXTRACTION_FAILED",
        "OCR_ENGINE_UNAVAILABLE",
    }
)

_FAILURE_WARNING_CODES: frozenset[str] = _OCR_FAILURE_CODES | frozenset(
    {
        "NATIVE_EXTRACTION_FAILED",
        "PDF_BOMB_DETECTED",
        "PDF_UNSUPPORTED_FILTER",
    }
)

_EMPTY_PAGE_CODES: frozenset[str] = frozenset(
    {
        "EMPTY_IMAGE_PAGE",
        "EMPTY_NATIVE_TEXT",
        "EMPTY_PAGE_NO_TEXT_OR_IMAGE",
        "VECTOR_ONLY_NO_SELECTABLE_TEXT",
    }
)


def _append_unique(target: List[str], seen: set[str], code: str) -> None:
    if code in ALLOWED_PAGE_WARNING_CODES and code not in seen:
        seen.add(code)
        target.append(code)


def _sanitize_warning_code(raw_warning: object) -> Optional[str]:
    """Normalize a raw warning string into an allowlisted PII-free uppercase enum code."""
    if not isinstance(raw_warning, str):
        return None
    cleaned = raw_warning.strip()
    if not cleaned:
        return None
    # Strip any `: detail` suffix so PII in diagnostic suffixes can never pass through.
    prefix = cleaned.split(":", 1)[0].strip().upper()
    if prefix in ALLOWED_PAGE_WARNING_CODES:
        return prefix
    return None


def _normalize_confidence_scale(value: float) -> float:
    """Normalize an OCR confidence score or threshold to [0.0, 1.0]."""
    val = float(value)
    if not math.isfinite(val):
        return 0.0
    if val > 1.0:
        val = val / 100.0
    return max(0.0, min(1.0, val))


def is_garbled_text(text: str, *, ratio_threshold: float = 0.05) -> bool:
    """Return True when ``text`` shows broken ToUnicode/encoding or garbled symbol ratios."""
    if not text:
        return False
    nonspace = [ch for ch in text if not ch.isspace()]
    total = len(nonspace)
    if total == 0:
        return False

    thresh = max(0.005, min(1.0, float(ratio_threshold)))
    replacement_count = 0
    bad_count = 0
    alnum_count = 0

    for ch in nonspace:
        if ch == "\ufffd":
            replacement_count += 1
            bad_count += 1
            continue
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cn", "Co", "Cs"):
            bad_count += 1
            continue
        if ch.isalnum():
            alnum_count += 1

    if replacement_count >= 2 or (replacement_count >= 1 and (replacement_count / total) >= min(0.01, thresh)):
        return True
    if (bad_count / total) >= thresh:
        return True
    if total >= 12 and (alnum_count / total) < 0.15:
        return True
    return False


def evaluate_page_quality(
    tokens: Sequence[TokenIR] = (),
    normalized_text: str = "",
    warnings: Optional[Sequence[str]] = None,
    *,
    classification: Optional[PageClassification] = None,
    has_untrusted_ocr_layer: bool = False,
    mean_ocr_confidence: Optional[float] = None,
    ocr_status: Optional[str] = None,
    low_ocr_confidence_threshold: float = 0.60,
    garbled_ratio_threshold: float = 0.05,
    handwriting_suspected: bool = False,
) -> Tuple[PageQuality, List[str]]:
    """Evaluate page quality and return ``(PageQuality, deduplicated_uppercase_warnings)``.

    Strictly emits canonical ``PageQuality`` and allowlisted uppercase enum warning codes
    with zero raw PII text.
    """
    out_warnings: List[str] = []
    seen: set[str] = set()

    for raw in warnings or ():
        code = _sanitize_warning_code(raw)
        if code is not None:
            _append_unique(out_warnings, seen, code)

    if has_untrusted_ocr_layer:
        _append_unique(out_warnings, seen, "UNTRUSTED_INVISIBLE_OCR_LAYER")

    if handwriting_suspected:
        _append_unique(out_warnings, seen, "HANDWRITING_SUSPECTED")

    status_upper = (ocr_status or "").strip().upper()
    if status_upper == "TIMEOUT":
        _append_unique(out_warnings, seen, "OCR_TIMEOUT")
    elif status_upper == "UNAVAILABLE":
        _append_unique(out_warnings, seen, "OCR_ENGINE_UNAVAILABLE")
    elif status_upper == "ERROR":
        if not any(c in _OCR_FAILURE_CODES for c in out_warnings):
            _append_unique(out_warnings, seen, "OCR_ENGINE_ERROR")
    elif status_upper == "EMPTY" and classification == PageClassification.SCANNED_FLATTENED and not tokens:
        _append_unique(out_warnings, seen, "EMPTY_IMAGE_PAGE")

    effective_text = normalized_text if normalized_text else " ".join(t.text for t in tokens if t.text)
    has_usable_output = bool(tokens) or bool(effective_text.strip())

    # Evaluate OCR confidence when OCR tokens exist (or when explicitly supplied by caller)
    conf_thresh = _normalize_confidence_scale(low_ocr_confidence_threshold)
    ocr_tokens = [t for t in tokens if t.source == "ocr"]
    raw_confs = [float(t.ocr_confidence) for t in ocr_tokens if t.ocr_confidence is not None and math.isfinite(float(t.ocr_confidence))]

    resolved_mean_conf: Optional[float] = None
    if raw_confs:
        scale_100 = any(c > 1.0 for c in raw_confs)
        norm_confs = [max(0.0, min(1.0, (c / 100.0) if scale_100 else c)) for c in raw_confs]
        resolved_mean_conf = sum(norm_confs) / len(norm_confs)
    elif mean_ocr_confidence is not None and math.isfinite(float(mean_ocr_confidence)):
        if ocr_tokens or (
            not tokens
            and status_upper not in ("EMPTY", "ERROR", "TIMEOUT", "UNAVAILABLE")
            and not any(c in (_FAILURE_WARNING_CODES | _EMPTY_PAGE_CODES) for c in out_warnings)
        ):
            resolved_mean_conf = _normalize_confidence_scale(float(mean_ocr_confidence))

    if resolved_mean_conf is not None and resolved_mean_conf < conf_thresh:
        _append_unique(out_warnings, seen, "LOW_OCR_CONFIDENCE")

    if effective_text.strip() and is_garbled_text(effective_text, ratio_threshold=garbled_ratio_threshold):
        _append_unique(out_warnings, seen, "GARBLED_TEXT")

    if (
        not has_usable_output
        and not any(c in (_FAILURE_WARNING_CODES | _EMPTY_PAGE_CODES) for c in out_warnings)
        and classification is not None
    ):
        if classification == PageClassification.NATIVE:
            _append_unique(out_warnings, seen, "EMPTY_NATIVE_TEXT")
        elif classification == PageClassification.SCANNED_FLATTENED:
            _append_unique(out_warnings, seen, "EMPTY_IMAGE_PAGE")
        else:
            _append_unique(out_warnings, seen, "EMPTY_PAGE_NO_TEXT_OR_IMAGE")

    has_failure = any(c in _FAILURE_WARNING_CODES for c in out_warnings)
    if has_failure:
        if not has_usable_output:
            return PageQuality.FAILED, out_warnings
        if classification == PageClassification.SCANNED_FLATTENED and any(
            c in _OCR_FAILURE_CODES for c in out_warnings
        ):
            return PageQuality.FAILED, out_warnings
        if (
            classification == PageClassification.NATIVE
            and "NATIVE_EXTRACTION_FAILED" in seen
            and not any(t.source == "ocr" for t in tokens)
        ):
            return PageQuality.FAILED, out_warnings
        return PageQuality.NEEDS_ATTENTION, out_warnings

    if out_warnings:
        return PageQuality.NEEDS_ATTENTION, out_warnings

    return PageQuality.OK, []
