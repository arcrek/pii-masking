"""DATA-01: Dataset catalog, license compliance registry, and manifest auditing."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


APPROVED_LICENSES = frozenset(
    {
        "CC-BY-4.0",
        "MIT",
        "Apache-2.0",
        "BSD-3-Clause",
        "CC0-1.0",
    }
)


@dataclass(frozen=True)
class DatasetSourceRecord:
    """Metadata and safety/license record for a curated or upstream dataset."""

    dataset_id: str
    source_url: str
    revision: str
    license_type: str
    is_synthetic: bool
    has_real_pii: bool
    supported_languages: List[str]
    provenance_notes: str
    usage_limits: str = "Evaluation, training, and benchmarking only; no redistribution of unredacted real PII."
    label_schema: List[str] = field(default_factory=list)
    manifest_path: Optional[str] = None

    def validate(self, approved_licenses: Iterable[str] = APPROVED_LICENSES) -> None:
        """Validate safety, provenance, and license constraints."""
        if self.has_real_pii:
            raise ValueError(
                f"Security Violation: Dataset '{self.dataset_id}' contains real PII and cannot be included."
            )
        if not self.dataset_id.strip():
            raise ValueError("dataset_id must be non-empty.")
        if not self.source_url.strip():
            raise ValueError(f"Dataset '{self.dataset_id}' is missing source_url.")
        if not self.revision.strip():
            raise ValueError(f"Dataset '{self.dataset_id}' is missing revision/version.")
        if not self.provenance_notes.strip():
            raise ValueError(f"Dataset '{self.dataset_id}' is missing provenance_notes.")
        if self.license_type not in set(approved_licenses):
            raise ValueError(
                f"Dataset '{self.dataset_id}' uses unapproved license '{self.license_type}'."
            )


class LicenseRegistry:
    """Registry validating dataset provenance, licenses, and on-disk manifest integrity."""

    def __init__(self, approved_licenses: Iterable[str] = APPROVED_LICENSES) -> None:
        self.approved_licenses = frozenset(approved_licenses)
        self._records: Dict[str, DatasetSourceRecord] = {}

    @property
    def records(self) -> List[DatasetSourceRecord]:
        return list(self._records.values())

    def register_dataset(self, record: DatasetSourceRecord) -> None:
        record.validate(self.approved_licenses)
        self._records[record.dataset_id] = record

    def get(self, dataset_id: str) -> Optional[DatasetSourceRecord]:
        return self._records.get(dataset_id)

    @staticmethod
    def _sha256_matches(target: Path, expected_sha: str) -> tuple[bool, str]:
        raw = target.read_bytes()
        direct = hashlib.sha256(raw).hexdigest()
        if direct == expected_sha:
            return True, direct
        # Git on Windows (autocrlf=true) converts LF -> CRLF on text JSONL checkouts
        lf_normalized = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
        if lf_normalized == expected_sha:
            return True, lf_normalized
        return False, direct

    def verify_manifests(self, repo_root: Path) -> Dict[str, Any]:
        """Verify registered manifests and split SHA-256 digests under repo_root."""
        results: Dict[str, Any] = {"datasets": [], "all_passed": True}

        for rec in self._records.values():
            rec.validate(self.approved_licenses)
            entry: Dict[str, Any] = {
                "dataset_id": rec.dataset_id,
                "license_type": rec.license_type,
                "revision": rec.revision,
                "has_real_pii": rec.has_real_pii,
                "manifest_verified": False,
                "files_verified": [],
                "errors": [],
            }

            if rec.manifest_path:
                manifest_abs = repo_root / rec.manifest_path
                if not manifest_abs.exists():
                    entry["errors"].append(f"Missing manifest: {rec.manifest_path}")
                    results["all_passed"] = False
                else:
                    manifest = json.loads(manifest_abs.read_text(encoding="utf-8"))
                    # Verify VN OpenPII style split hashes
                    for split_name, split_info in (manifest.get("splits") or {}).items():
                        for path_key, hash_key in (("path", "sha256"), ("opf_path", "opf_sha256")):
                            rel = split_info.get(path_key)
                            expected_sha = split_info.get(hash_key)
                            if rel and expected_sha:
                                target = repo_root / rel
                                if not target.exists():
                                    entry["errors"].append(f"Missing split file: {rel}")
                                    results["all_passed"] = False
                                else:
                                    ok, actual_sha = self._sha256_matches(target, expected_sha)
                                    if not ok:
                                        entry["errors"].append(
                                            f"SHA-256 mismatch for {rel}: {actual_sha} != {expected_sha}"
                                        )
                                        results["all_passed"] = False
                                    else:
                                        entry["files_verified"].append(rel)
                    # Verify single-file holdout manifest sha256 if present
                    if "sha256" in manifest and rec.dataset_id == "independent_business_holdout_60":
                        holdout_file = repo_root / "evaluation/data/business_holdout_60.jsonl"
                        if not holdout_file.exists():
                            entry["errors"].append("Missing evaluation/data/business_holdout_60.jsonl")
                            results["all_passed"] = False
                        else:
                            ok, actual_sha = self._sha256_matches(holdout_file, manifest["sha256"])
                            if not ok:
                                entry["errors"].append(
                                    f"SHA-256 mismatch for business_holdout_60.jsonl: {actual_sha} != {manifest['sha256']}"
                                )
                                results["all_passed"] = False
                            else:
                                entry["files_verified"].append("evaluation/data/business_holdout_60.jsonl")
                    entry["manifest_verified"] = len(entry["errors"]) == 0
            else:
                entry["manifest_verified"] = True

            results["datasets"].append(entry)

        return results


def build_default_project_registry(repo_root: Optional[Path] = None) -> LicenseRegistry:
    """Build the audited registry for all datasets tracked in evaluation/data/."""
    root = repo_root or Path(__file__).resolve().parents[2]
    registry = LicenseRegistry()

    vn_manifest_path = root / "evaluation/data/vn_openpii_manifest.json"
    vn_labels: List[str] = []
    vn_rev = "a785eb528e28be2693c3718a27e066970de5dadb"
    vn_license = "CC-BY-4.0"
    if vn_manifest_path.exists():
        vn_meta = json.loads(vn_manifest_path.read_text(encoding="utf-8"))
        vn_labels = list(vn_meta.get("canonical_19_labels", []))
        vn_rev = str(vn_meta.get("dataset_revision", vn_rev))
        vn_license = str(vn_meta.get("license", vn_license))

    registry.register_dataset(
        DatasetSourceRecord(
            dataset_id="ai4privacy/pii-masking-openpii-1.5m",
            source_url="https://huggingface.co/datasets/ai4privacy/pii-masking-openpii-1.5m",
            revision=vn_rev,
            license_type=vn_license,
            is_synthetic=True,
            has_real_pii=False,
            supported_languages=["vi"],
            provenance_notes=(
                "Synthetic PII masking corpus filtered to language='vi', region='VN', "
                "seed=42 via evaluation/prepare_vn_data.py."
            ),
            usage_limits="Attribution required under CC-BY-4.0; no real human PII.",
            label_schema=vn_labels,
            manifest_path="evaluation/data/vn_openpii_manifest.json",
        )
    )

    grav_manifest_path = root / "evaluation/data/gravitee_split_manifest.json"
    grav_labels: List[str] = []
    if grav_manifest_path.exists():
        grav_meta = json.loads(grav_manifest_path.read_text(encoding="utf-8"))
        grav_labels = sorted((grav_meta.get("test_label_distribution") or {}).keys())

    registry.register_dataset(
        DatasetSourceRecord(
            dataset_id="gravitee-io/pii-detection-dataset",
            source_url="https://huggingface.co/datasets/gravitee-io/pii-detection-dataset",
            revision="rows:175881-seed42",
            license_type="Apache-2.0",
            is_synthetic=True,
            has_real_pii=False,
            supported_languages=["en"],
            provenance_notes=(
                "Multi-source synthetic English PII corpus (DataikuNLP, privy, gravitee, gretelai, "
                "urchade) stratified into 120 dev + 240 test rows with seed=42."
            ),
            usage_limits="Apache-2.0 terms; evaluation splits referenced by deterministic row indices.",
            label_schema=grav_labels,
            manifest_path="evaluation/data/gravitee_split_manifest.json",
        )
    )

    biz_manifest_path = root / "evaluation/data/business_holdout_manifest.json"
    biz_labels: List[str] = []
    biz_rev = "a634d46d04b00e4bff6025c2dd0962bdc6d98748250f228b465bb90d96ba35f7"
    if biz_manifest_path.exists():
        biz_meta = json.loads(biz_manifest_path.read_text(encoding="utf-8"))
        biz_labels = sorted((biz_meta.get("label_counts") or {}).keys())
        biz_rev = str(biz_meta.get("sha256", biz_rev))

    registry.register_dataset(
        DatasetSourceRecord(
            dataset_id="independent_business_holdout_60",
            source_url="internal://evaluation/generate_business_holdout.py",
            revision=biz_rev,
            license_type="MIT",
            is_synthetic=True,
            has_real_pii=False,
            supported_languages=["en"],
            provenance_notes=(
                "100% deterministic synthetic English forms/invoices/correspondence generated in-repo "
                "with verified character spans."
            ),
            usage_limits="Held-out benchmark only; never used in training or threshold tuning.",
            label_schema=biz_labels,
            manifest_path="evaluation/data/business_holdout_manifest.json",
        )
    )

    return registry
