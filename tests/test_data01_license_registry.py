"""Tests for DATA-01: Dataset license registry and manifest integrity."""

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
    for rec in registry.records:
        assert rec.has_real_pii is False
        assert rec.is_synthetic is True

    audit = registry.verify_manifests(repo_root)
    assert audit["all_passed"] is True, f"Manifest verification errors: {audit}"
    verified_files = {f for d in audit["datasets"] for f in d["files_verified"]}
    assert "evaluation/data/vn_train.jsonl" in verified_files
    assert "evaluation/data/vn_dev.jsonl" in verified_files
    assert "evaluation/data/vn_test.jsonl" in verified_files
    assert "evaluation/data/vn_independent_holdout.jsonl" in verified_files
    assert "evaluation/data/business_holdout_60.jsonl" in verified_files
