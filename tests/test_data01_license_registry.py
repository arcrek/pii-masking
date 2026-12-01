"""Tests for DATA-01: Dataset license registry and manifest integrity."""

import hashlib
import json
from pathlib import Path

import pytest

from engine.data.license_registry import (
    DatasetSourceRecord,
    LicenseRegistry,
    build_default_project_registry,
)


def test_rejects_real_pii_dataset():
    registry = LicenseRegistry()
    bad_record = DatasetSourceRecord(
        dataset_id="unsafe-real-dump",
        source_url="https://example.invalid/dump",
        revision="v1",
        license_type="MIT",
        is_synthetic=False,
        has_real_pii=True,
        supported_languages=["en"],
        provenance_notes="Contains live customer records",
    )
    with pytest.raises(ValueError, match="real PII"):
        registry.register_dataset(bad_record)


def test_rejects_unapproved_license():
    registry = LicenseRegistry()
    bad_record = DatasetSourceRecord(
        dataset_id="proprietary-ds",
        source_url="https://example.invalid/ds",
        revision="v1",
        license_type="PROPRIETARY-ALL-RIGHTS-RESERVED",
        is_synthetic=True,
        has_real_pii=False,
        supported_languages=["en"],
        provenance_notes="Unknown commercial terms",
    )
    with pytest.raises(ValueError, match="unapproved license"):
        registry.register_dataset(bad_record)


def test_default_project_registry_and_manifests_verify():
    repo_root = Path(__file__).resolve().parents[1]
    registry = build_default_project_registry(repo_root)

    assert len(registry.records) == 3
    by_id = {rec.dataset_id: rec for rec in registry.records}
    assert len(by_id["ai4privacy/pii-masking-openpii-1.5m"].label_schema) == 19
    assert len(by_id["gravitee-io/pii-detection-dataset"].label_schema) == 25
    assert len(by_id["independent_business_holdout_60"].label_schema) == 6

    for rec in registry.records:
        assert rec.has_real_pii is False
        assert rec.is_synthetic is True

    audit = registry.verify_manifests(repo_root)
    assert audit["all_passed"] is True, f"Manifest verification errors: {audit}"

    verified_files = {f for d in audit["datasets"] for f in d["files_verified"]}
    verified_indices = {i for d in audit["datasets"] for i in d["indices_verified"]}
    assert "evaluation/data/vn_train.jsonl" in verified_files
    assert "evaluation/data/vn_dev.jsonl" in verified_files
    assert "evaluation/data/vn_test.jsonl" in verified_files
    assert "evaluation/data/vn_independent_holdout.jsonl" in verified_files
    assert "evaluation/data/business_holdout_60.jsonl" in verified_files
    assert {"dev_indices", "test_indices"} <= verified_indices


def test_verify_manifests_fails_closed_on_missing_empty_or_tampered_manifests(tmp_path: Path):
    # 1. Missing manifest file
    reg_missing = LicenseRegistry()
    reg_missing.register_dataset(
        DatasetSourceRecord(
            dataset_id="missing-ds",
            source_url="https://example.invalid/missing",
            revision="v1",
            license_type="MIT",
            is_synthetic=True,
            has_real_pii=False,
            supported_languages=["en"],
            provenance_notes="Synthetic",
            manifest_path="missing.json",
        )
    )
    res_missing = reg_missing.verify_manifests(tmp_path)
    assert res_missing["all_passed"] is False
    assert res_missing["datasets"][0]["manifest_verified"] is False

    # 2. Empty manifest {} must fail closed instead of passing with 0 checks
    empty_manifest = tmp_path / "empty.json"
    empty_manifest.write_text("{}", encoding="utf-8")
    reg_empty = LicenseRegistry()
    reg_empty.register_dataset(
        DatasetSourceRecord(
            dataset_id="empty-ds",
            source_url="https://example.invalid/empty",
            revision="v1",
            license_type="MIT",
            is_synthetic=True,
            has_real_pii=False,
            supported_languages=["en"],
            provenance_notes="Synthetic",
            manifest_path="empty.json",
        )
    )
    res_empty = reg_empty.verify_manifests(tmp_path)
    assert res_empty["all_passed"] is False
    assert "0 verifiable" in res_empty["datasets"][0]["errors"][0]

    # 3. Corrupted JSON / SHA-256 mismatch on split file & index hash
    bad_data = tmp_path / "bad.jsonl"
    bad_data.write_text('{"text":"hello"}\n', encoding="utf-8")
    tampered_manifest = tmp_path / "tampered.json"
    tampered_manifest.write_text(
        json.dumps(
            {
                "splits": {"train": {"path": "bad.jsonl", "sha256": "0" * 64}},
                "dev_indices": [1, 2],
                "dev_indices_sha256": "f" * 64,
            }
        ),
        encoding="utf-8",
    )
    reg_bad = LicenseRegistry()
    reg_bad.register_dataset(
        DatasetSourceRecord(
            dataset_id="tampered-ds",
            source_url="https://example.invalid/tampered",
            revision="v1",
            license_type="MIT",
            is_synthetic=True,
            has_real_pii=False,
            supported_languages=["en"],
            provenance_notes="Synthetic",
            manifest_path="tampered.json",
        )
    )
    res_bad = reg_bad.verify_manifests(tmp_path)
    assert res_bad["all_passed"] is False
    errors = res_bad["datasets"][0]["errors"]
    assert any("bad.jsonl" in err for err in errors)
    assert any("dev_indices" in err for err in errors)


def test_verify_manifests_handles_malformed_types_partial_splits_and_overlap(tmp_path: Path):
    good_data = tmp_path / "good.jsonl"
    good_data.write_text('{"text":"ok"}\n', encoding="utf-8")
    good_sha = hashlib.sha256(good_data.read_bytes()).hexdigest()

    # 1. Partial split entry (missing sha256) alongside a valid split must fail closed
    partial_manifest = tmp_path / "partial.json"
    partial_manifest.write_text(
        json.dumps(
            {
                "splits": {
                    "train": {"path": "good.jsonl", "sha256": good_sha},
                    "dev": {"path": "good.jsonl"},
                }
            }
        ),
        encoding="utf-8",
    )
    reg_partial = LicenseRegistry()
    reg_partial.register_dataset(
        DatasetSourceRecord(
            dataset_id="partial-ds",
            source_url="https://example.invalid/partial",
            revision="v1",
            license_type="MIT",
            is_synthetic=True,
            has_real_pii=False,
            supported_languages=["en"],
            provenance_notes="Synthetic",
            manifest_path="partial.json",
        )
    )
    res_partial = reg_partial.verify_manifests(tmp_path)
    assert res_partial["all_passed"] is False
    assert any("Incomplete split integrity fields" in err for err in res_partial["datasets"][0]["errors"])

    # 2. Malformed non-list dev_indices must report an error instead of raising TypeError
    malformed_manifest = tmp_path / "malformed.json"
    malformed_manifest.write_text(
        json.dumps({"dev_indices": None, "test_indices": [1, 2]}),
        encoding="utf-8",
    )
    reg_malformed = LicenseRegistry()
    reg_malformed.register_dataset(
        DatasetSourceRecord(
            dataset_id="malformed-ds",
            source_url="https://example.invalid/malformed",
            revision="v1",
            license_type="MIT",
            is_synthetic=True,
            has_real_pii=False,
            supported_languages=["en"],
            provenance_notes="Synthetic",
            manifest_path="malformed.json",
        )
    )
    res_malformed = reg_malformed.verify_manifests(tmp_path)
    assert res_malformed["all_passed"] is False
    assert any("Incomplete index integrity fields" in err for err in res_malformed["datasets"][0]["errors"])

    # 3. Overlapping dev_indices and test_indices must fail closed even when hashes match
    dev_idx = [1, 2]
    test_idx = [2, 3]
    overlap_manifest = tmp_path / "overlap.json"
    overlap_manifest.write_text(
        json.dumps(
            {
                "dev_indices": dev_idx,
                "dev_indices_sha256": hashlib.sha256(json.dumps(dev_idx).encode()).hexdigest(),
                "test_indices": test_idx,
                "test_indices_sha256": hashlib.sha256(json.dumps(test_idx).encode()).hexdigest(),
            }
        ),
        encoding="utf-8",
    )
    reg_overlap = LicenseRegistry()
    reg_overlap.register_dataset(
        DatasetSourceRecord(
            dataset_id="overlap-ds",
            source_url="https://example.invalid/overlap",
            revision="v1",
            license_type="MIT",
            is_synthetic=True,
            has_real_pii=False,
            supported_languages=["en"],
            provenance_notes="Synthetic",
            manifest_path="overlap.json",
        )
    )
    res_overlap = reg_overlap.verify_manifests(tmp_path)
    assert res_overlap["all_passed"] is False
    assert any("Cross-split index overlap" in err for err in res_overlap["datasets"][0]["errors"])
