"""DATA-02: Annotation normalization, character-offset verification, and CORE-01 label mapping."""

from __future__ import annotations

import json
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.contracts.pii_taxonomy import (
    TAXONOMY_VERSION,
    CanonicalGroup,
    map_raw_label,
)


@dataclass(frozen=True)
class NormalizedEntitySpan:
    """Validated and normalized annotation span."""

    start: int
    end: int
    raw_label: str
    label: str
    canonical_group: Optional[str]
    is_excluded: bool
    text: str
    taxonomy_version: str = TAXONOMY_VERSION


@dataclass
class DatasetAnnotationAudit:
    """Aggregate audit report across a JSONL annotation dataset."""

    total_docs: int = 0
    valid_docs: int = 0
    non_nfc_docs: int = 0
    nfc_length_drift_docs: int = 0
    total_spans: int = 0
    mapped_spans: int = 0
    excluded_spans: int = 0
    uncovered_labels: Dict[str, int] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)


def _extract_raw_spans(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    if "spans" in doc and doc["spans"] is not None:
        return list(doc["spans"])
    if "entities" in doc and doc["entities"] is not None:
        return list(doc["entities"])
    return []


def _span_text_value(ent: Dict[str, Any]) -> Optional[str]:
    if "value" in ent and ent["value"] is not None:
        return str(ent["value"])
    if "text" in ent and ent["text"] is not None:
        return str(ent["text"])
    return None


def validate_annotation_integrity(
    doc: Dict[str, Any],
    allow_overlaps: bool = False,
    check_boundary_whitespace: bool = True,
    strict_labels: bool = False,
) -> Tuple[List[str], Dict[str, int]]:
    """Validate Unicode NFC consistency, bounds, substring equality, and overlap rules."""
    raw_text = doc.get("text")
    errors: List[str] = []
    uncovered_counts: Dict[str, int] = {}

    if not isinstance(raw_text, str):
        errors.append("Missing or non-string 'text' field")
        return errors, uncovered_counts

    nfc_text = unicodedata.normalize("NFC", raw_text)
    if len(nfc_text) != len(raw_text):
        errors.append(
            f"NFC normalization changed text length ({len(raw_text)} -> {len(nfc_text)}), risking offset drift"
        )
        return errors, uncovered_counts

    text = nfc_text
    occupied: List[Tuple[int, int, str]] = []

    for idx, ent in enumerate(_extract_raw_spans(doc)):
        try:
            start = int(ent["start"])
            end = int(ent["end"])
        except (KeyError, TypeError, ValueError):
            errors.append(f"Span #{idx}: invalid or missing start/end bounds")
            continue

        if not (0 <= start < end <= len(text)):
            errors.append(
                f"Span #{idx}: bounds [{start}, {end}) out of range for text length {len(text)}"
            )
            continue

        slice_text = text[start:end]
        expected_raw = _span_text_value(ent)
        if expected_raw is not None:
            expected_nfc = unicodedata.normalize("NFC", expected_raw)
            if slice_text != expected_nfc:
                errors.append(
                    f"Span #{idx} offset mismatch: expected '{expected_nfc}', got '{slice_text}'"
                )

        if check_boundary_whitespace and slice_text != slice_text.strip():
            errors.append(
                f"Span #{idx} boundary whitespace: '{slice_text}' has leading/trailing whitespace"
            )

        raw_label = str(ent.get("label") or "").strip()
        if not raw_label:
            errors.append(f"Span #{idx}: missing label")
        else:
            canonical, is_excluded = map_raw_label(raw_label, strict=False)
            if canonical is None and not is_excluded:
                uncovered_counts[raw_label] = uncovered_counts.get(raw_label, 0) + 1
                if strict_labels:
                    errors.append(f"Span #{idx}: unknown or unmapped PII raw label '{raw_label}'")

        if not allow_overlaps:
            for prev_s, prev_e, prev_lbl in occupied:
                if start < prev_e and prev_s < end:
                    errors.append(
                        f"Span #{idx} ({raw_label}) [{start}:{end}] overlaps [{prev_s}:{prev_e}] ({prev_lbl})"
                    )
        occupied.append((start, end, raw_label))

    return errors, uncovered_counts


def normalize_document(
    doc: Dict[str, Any],
    drop_excluded: bool = False,
    strict_labels: bool = False,
    allow_overlaps: bool = False,
    check_boundary_whitespace: bool = True,
) -> Dict[str, Any]:
    """Normalize text to NFC, verify offsets, and map spans to CORE-01 canonical taxonomy."""
    errors, _ = validate_annotation_integrity(
        doc,
        allow_overlaps=allow_overlaps,
        check_boundary_whitespace=check_boundary_whitespace,
        strict_labels=strict_labels,
    )
    if errors:
        raise ValueError(f"Annotation integrity check failed: {errors}")

    nfc_text = unicodedata.normalize("NFC", doc["text"])
    normalized_spans: List[Dict[str, Any]] = []
    for ent in _extract_raw_spans(doc):
        start = int(ent["start"])
        end = int(ent["end"])
        raw_label = str(ent["label"]).strip()
        canonical, is_excluded = map_raw_label(raw_label, strict=strict_labels)
        if drop_excluded and is_excluded:
            continue
        span_obj = NormalizedEntitySpan(
            start=start,
            end=end,
            raw_label=raw_label,
            label=canonical.value if canonical is not None else raw_label,
            canonical_group=canonical.value if canonical is not None else None,
            is_excluded=is_excluded,
            text=nfc_text[start:end],
            taxonomy_version=TAXONOMY_VERSION,
        )
        normalized_spans.append(asdict(span_obj))

    out = dict(doc)
    out.pop("entities", None)
    out["text"] = nfc_text
    out["spans"] = normalized_spans
    out["taxonomy_version"] = TAXONOMY_VERSION
    return out


def audit_jsonl_dataset(
    path: Path,
    strict_labels: bool = False,
    check_boundary_whitespace: bool = True,
) -> DatasetAnnotationAudit:
    """Run DATA-02 integrity & taxonomy coverage audit over a JSONL file."""
    audit = DatasetAnnotationAudit()
    with path.open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            doc = json.loads(stripped)
            audit.total_docs += 1

            raw_text = doc.get("text")
            if isinstance(raw_text, str):
                nfc_text = unicodedata.normalize("NFC", raw_text)
                if nfc_text != raw_text:
                    audit.non_nfc_docs += 1
                if len(nfc_text) != len(raw_text):
                    audit.nfc_length_drift_docs += 1

            errors, uncovered = validate_annotation_integrity(
                doc,
                check_boundary_whitespace=check_boundary_whitespace,
                strict_labels=strict_labels,
            )
            for lbl, cnt in uncovered.items():
                audit.uncovered_labels[lbl] = audit.uncovered_labels.get(lbl, 0) + cnt

            spans = _extract_raw_spans(doc)
            audit.total_spans += len(spans)
            for ent in spans:
                raw_label = str(ent.get("label") or "").strip()
                if not raw_label:
                    continue
                canonical, is_excluded = map_raw_label(raw_label, strict=False)
                if canonical is not None:
                    audit.mapped_spans += 1
                elif is_excluded:
                    audit.excluded_spans += 1

            if errors:
                for err in errors:
                    audit.errors.append(f"line {line_no}: {err}")
            elif not strict_labels and uncovered:
                # Even when strict_labels=False, docs with uncovered labels are tracked outside valid_docs
                pass
            else:
                audit.valid_docs += 1

    return audit
