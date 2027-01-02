"""Automated tests for DATA-06 dataset versioning, checksum verification, and provenance catalog."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from engine.data.dataset_catalog import (
    CATALOG_SCHEMA_VERSION,
    DEFAULT_CATALOG_OUTPUT,
    build_dataset_catalog,
    verify_catalog_digest,
)
from engine.data.dataset_catalog import main as catalog_cli_main

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_live_dataset_catalog_verifies_all_five_datasets_and_separates_provenance():
    catalog = build_dataset_catalog(REPO_ROOT)

    assert catalog["catalog_version"] == CATALOG_SCHEMA_VERSION
    assert catalog["function_id"] == "DATA-06"
    assert catalog["all_real_pii_free"] is True
    assert catalog["all_present_datasets_verified"] is True
    assert catalog["pending_datasets"] == []
    assert catalog["integrity_failures"] == []
    assert verify_catalog_digest(catalog) is True

    upstream_summary = catalog["provenance_summary"]["upstream_public"]
    synthetic_summary = catalog["provenance_summary"]["project_synthetic"]

    assert set(upstream_summary["dataset_ids"]) == {
        "ai4privacy/pii-masking-openpii-1.5m",
        "gravitee-io/pii-detection-dataset",
    }
    assert set(synthetic_summary["dataset_ids"]) == {
        "independent_business_holdout_60",
        "gold_standard_pdf_suite_DATA-04",
        "adversarial_redaction_security_suite_DATA-05",
    }
    assert set(upstream_summary["dataset_ids"]).isdisjoint(synthetic_summary["dataset_ids"])
    assert synthetic_summary["total_documents"] == 113
    assert synthetic_summary["total_entities"] == 781

    by_id = {d["dataset_id"]: d for d in catalog["datasets"]}
    assert by_id["ai4privacy/pii-masking-openpii-1.5m"]["total_documents"] == 3975
    assert by_id["ai4privacy/pii-masking-openpii-1.5m"]["total_entities"] == 30253
    assert by_id["gravitee-io/pii-detection-dataset"]["total_documents"] == 360
    assert by_id["gravitee-io/pii-detection-dataset"]["total_entities"] == 1728
    assert by_id["independent_business_holdout_60"]["total_documents"] == 60
    assert by_id["independent_business_holdout_60"]["total_entities"] == 457
    assert by_id["gold_standard_pdf_suite_DATA-04"]["total_documents"] == 40
    assert by_id["gold_standard_pdf_suite_DATA-04"]["total_entities"] == 308
    assert len(by_id["gold_standard_pdf_suite_DATA-04"]["artifact_checksums"]) == 40
    assert by_id["adversarial_redaction_security_suite_DATA-05"]["status"] == "verified"
    assert by_id["adversarial_redaction_security_suite_DATA-05"]["total_documents"] == 13
    assert by_id["adversarial_redaction_security_suite_DATA-05"]["total_entities"] == 16
    assert len(by_id["adversarial_redaction_security_suite_DATA-05"]["artifact_checksums"]) == 13


def test_committed_dataset_catalog_matches_live_manifests():
    committed_path = REPO_ROOT / DEFAULT_CATALOG_OUTPUT
    assert committed_path.exists(), "evaluation/dataset_catalog.json must be committed"

    committed = json.loads(committed_path.read_text(encoding="utf-8"))
    live = build_dataset_catalog(REPO_ROOT)

    assert verify_catalog_digest(committed) is True
    assert committed == live
    assert catalog_cli_main(["--repo-root", str(REPO_ROOT), "--check"]) == 0


def test_gold_suite_tamper_and_path_traversal_fail_closed(tmp_path: Path):
    shutil.copytree(REPO_ROOT / "evaluation" / "data", tmp_path / "evaluation" / "data")
    shutil.copytree(REPO_ROOT / "evaluation" / "gold_suite", tmp_path / "evaluation" / "gold_suite")

    # 1. Tampering with a DATA-04 PDF fails closed even during regeneration (anchored manifest digest)
    gold_manifest_path = tmp_path / "evaluation" / "gold_suite" / "manifest.json"
    gold_manifest = json.loads(gold_manifest_path.read_text(encoding="utf-8"))
    first_pdf_name = gold_manifest["documents"][0]["filename"]
    first_pdf = tmp_path / "evaluation" / "gold_suite" / "pdfs" / first_pdf_name
    original_bytes = first_pdf.read_bytes()
    first_pdf.write_bytes(original_bytes + b"\n%tampered")

    cat_tampered = build_dataset_catalog(tmp_path)
    gold_entry = next(d for d in cat_tampered["datasets"] if d["function_id"] == "DATA-04")
    assert gold_entry["status"] == "failed"
    assert gold_entry["total_documents"] == 39
    assert cat_tampered["all_present_datasets_verified"] is False
    assert any("SHA-256 mismatch" in err for err in gold_entry["integrity_errors"])

    # Restore PDF and inject path-traversal filename into manifest
    first_pdf.write_bytes(original_bytes)
    gold_manifest["documents"][0]["filename"] = "../manifest.json"
    gold_manifest_path.write_text(json.dumps(gold_manifest), encoding="utf-8")

    cat_trav = build_dataset_catalog(tmp_path)
    gold_trav = next(d for d in cat_trav["datasets"] if d["function_id"] == "DATA-04")
    assert gold_trav["status"] == "failed"
    assert any("unsafe non-basename filename" in err for err in gold_trav["integrity_errors"])


def test_adversarial_suite_pending_verified_tamper_missing_sha_and_path_hygiene(tmp_path: Path):
    shutil.copytree(REPO_ROOT / "evaluation" / "data", tmp_path / "evaluation" / "data")
    shutil.copytree(REPO_ROOT / "evaluation" / "gold_suite", tmp_path / "evaluation" / "gold_suite")

    # 1. Without DATA-05 on disk, status is pending_merge
    catalog_pending = build_dataset_catalog(tmp_path)
    adv_pending = next(d for d in catalog_pending["datasets"] if d["function_id"] == "DATA-05")
    assert adv_pending["status"] == "pending_merge"
    assert catalog_pending["all_present_datasets_verified"] is True

    # 2. Valid synthetic DATA-05 manifest + PDF verifies cleanly
    adv_dir = tmp_path / "evaluation" / "adversarial_suite"
    (adv_dir / "pdfs").mkdir(parents=True, exist_ok=True)
    fake_pdf = adv_dir / "pdfs" / "ADV-01-test.pdf"
    fake_bytes = b"%PDF-1.7\n%synthetic-test\n%%EOF\n"
    fake_pdf.write_bytes(fake_bytes)
    fake_sha = hashlib.sha256(fake_bytes).hexdigest()

    adv_manifest = {
        "suite_name": "adversarial_redaction_security_suite_DATA-05",
        "version": "1.0.0",
        "total_fixtures": 1,
        "synthetic_only": True,
        "contains_real_pii": False,
        "fixtures": [
            {
                "fixture_id": "ADV-01",
                "category": "xobject_sharing",
                "filename": "ADV-01-test.pdf",
                "sha256": fake_sha,
                "targets": [{"region_id": "r1", "target_type": "raster_image"}],
            }
        ],
    }
    manifest_path = adv_dir / "manifest.json"
    manifest_path.write_text(json.dumps(adv_manifest), encoding="utf-8")

    catalog_verified = build_dataset_catalog(tmp_path)
    adv_verified = next(d for d in catalog_verified["datasets"] if d["function_id"] == "DATA-05")
    assert adv_verified["status"] == "verified"
    assert adv_verified["total_documents"] == 1
    assert adv_verified["total_entities"] == 1
    assert catalog_verified["all_present_datasets_verified"] is True

    # 3. Missing sha256 fails closed and does not count as verified document
    adv_manifest["fixtures"][0]["sha256"] = ""
    manifest_path.write_text(json.dumps(adv_manifest), encoding="utf-8")
    cat_no_sha = build_dataset_catalog(tmp_path)
    adv_no_sha = next(d for d in cat_no_sha["datasets"] if d["function_id"] == "DATA-05")
    assert adv_no_sha["status"] == "failed"
    assert adv_no_sha["total_documents"] == 0
    assert any("missing anchored sha256" in err for err in adv_no_sha["integrity_errors"])
    assert any("verified PDF count mismatch" in err for err in adv_no_sha["integrity_errors"])

    # 4. Path-traversal filename fails closed
    adv_manifest["fixtures"][0]["sha256"] = fake_sha
    adv_manifest["fixtures"][0]["filename"] = "../escape.pdf"
    manifest_path.write_text(json.dumps(adv_manifest), encoding="utf-8")
    cat_trav = build_dataset_catalog(tmp_path)
    adv_trav = next(d for d in cat_trav["datasets"] if d["function_id"] == "DATA-05")
    assert adv_trav["status"] == "failed"
    assert any("unsafe non-basename filename" in err for err in adv_trav["integrity_errors"])
