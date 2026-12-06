"""Tests for DATA-02: Annotation normalization, offset integrity, and CORE-01 label mapping."""

import json
from pathlib import Path

import pytest

from engine.data.normalizer import (
    audit_jsonl_dataset,
    normalize_document,
    validate_annotation_integrity,
)


def test_nfc_normalization_and_entities_key_removed():
    doc = {
        "text": "Nguyễn Văn An - 0912345678",
        "entities": [
            {"start": 0, "end": 6, "value": "Nguyễn", "label": "SURNAME"},
            {"start": 16, "end": 26, "value": "0912345678", "label": "TELEPHONENUM"},
        ],
    }
    normalized = normalize_document(doc)
    assert "entities" not in normalized
    assert normalized["spans"][0]["canonical_group"] == "PERSON"
    assert normalized["spans"][1]["canonical_group"] == "PHONE"


def test_missing_or_none_text_and_nfc_length_drift_rejected():
    with pytest.raises(ValueError, match="non-string 'text'"):
        normalize_document({"text": None, "spans": []})

    doc = {
        "text": "a\u0301bc",
        "entities": [{"start": 0, "end": 2, "value": "a\u0301", "label": "GIVENNAME"}],
    }
    with pytest.raises(ValueError, match="NFC normalization changed text length"):
        normalize_document(doc)


def test_offset_mismatch_whitespace_and_overlap_rejected():
    doc = {
        "text": "Nguyễn Văn An",
        "entities": [{"start": 0, "end": 5, "value": "Nguyễn", "label": "SURNAME"}],
    }
    errors, _ = validate_annotation_integrity(doc)
    assert any("offset mismatch" in err for err in errors)

    ws_doc = {
        "text": "Email: test@example.com ",
        "spans": [{"start": 6, "end": 24, "text": " test@example.com ", "label": "EMAIL"}],
    }
    ws_errors, _ = validate_annotation_integrity(ws_doc)
    assert any("boundary whitespace" in err for err in ws_errors)

    # check_boundary_whitespace=False is also supported on normalize_document
    ws_relaxed = normalize_document(ws_doc, check_boundary_whitespace=False)
    assert ws_relaxed["spans"][0]["canonical_group"] == "EMAIL"

    overlap_doc = {
        "text": "Nguyễn Văn An",
        "spans": [
            {"start": 0, "end": 10, "text": "Nguyễn Văn", "label": "SURNAME"},
            {"start": 7, "end": 13, "text": "Văn An", "label": "GIVENNAME"},
        ],
    }
    ov_errors, _ = validate_annotation_integrity(overlap_doc, allow_overlaps=False)
    assert any("overlaps" in err for err in ov_errors)


def test_uncovered_label_is_reported_and_strict_audit_completes_full_file(tmp_path: Path):
    doc = {
        "text": "An (Age 30) custom_tag",
        "spans": [
            {"start": 0, "end": 2, "text": "An", "label": "GIVENNAME"},
            {"start": 8, "end": 10, "text": "30", "label": "AGE"},
            {"start": 12, "end": 22, "text": "custom_tag", "label": "CUSTOM_UNKNOWN"},
        ],
    }
    errors, uncovered = validate_annotation_integrity(doc)
    assert errors == []
    assert uncovered == {"CUSTOM_UNKNOWN": 1}

    filtered = normalize_document(doc, drop_excluded=True)
    assert [s["raw_label"] for s in filtered["spans"]] == ["GIVENNAME", "CUSTOM_UNKNOWN"]

    with pytest.raises(ValueError, match="unknown or unmapped"):
        normalize_document(doc, strict_labels=True)

    # Strict audit on JSONL must NOT crash mid-file; it reports all offending lines
    jsonl_file = tmp_path / "sample.jsonl"
    jsonl_file.write_text(
        "\n".join(
            [
                json.dumps(doc),
                json.dumps({"text": "Valid An", "spans": [{"start": 6, "end": 8, "text": "An", "label": "GIVENNAME"}]}),
                json.dumps(doc),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    strict_audit = audit_jsonl_dataset(jsonl_file, strict_labels=True)
    assert strict_audit.total_docs == 3
    assert strict_audit.valid_docs == 1
    assert len(strict_audit.errors) == 2
    assert "line 1:" in strict_audit.errors[0]
    assert "line 3:" in strict_audit.errors[1]


def test_real_repo_datasets_pass_annotation_integrity_and_taxonomy_coverage():
    repo_root = Path(__file__).resolve().parents[1]

    vn_audit = audit_jsonl_dataset(repo_root / "evaluation/data/vn_dev.jsonl", strict_labels=True)
    assert vn_audit.total_docs == 300
    assert vn_audit.valid_docs == vn_audit.total_docs, f"vn_dev errors: {vn_audit.errors[:5]}"
    assert vn_audit.uncovered_labels == {}
    assert vn_audit.mapped_spans > 0

    biz_strict = audit_jsonl_dataset(
        repo_root / "evaluation/data/business_holdout_60.jsonl",
        strict_labels=True,
        check_boundary_whitespace=True,
    )
    assert biz_strict.total_docs == 60
    assert len(biz_strict.errors) == 2
    assert all("boundary whitespace" in err for err in biz_strict.errors)

    biz_relaxed = audit_jsonl_dataset(
        repo_root / "evaluation/data/business_holdout_60.jsonl",
        strict_labels=True,
        check_boundary_whitespace=False,
    )
    assert biz_relaxed.valid_docs == 60
    assert biz_relaxed.uncovered_labels == {}
    assert biz_relaxed.mapped_spans == 457
