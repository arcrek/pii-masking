"""DATA-06: Dataset versioning, checksum verification, and provenance catalog builder."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from engine.data.license_registry import LicenseRegistry, build_default_project_registry

CATALOG_SCHEMA_VERSION = "1.0.0"
DEFAULT_CATALOG_OUTPUT = Path("evaluation/dataset_catalog.json")
GOLD_SUITE_MANIFEST_REL = Path("evaluation/gold_suite/manifest.json")
ADVERSARIAL_SUITE_MANIFEST_REL = Path("evaluation/adversarial_suite/manifest.json")


def _lf_normalized_sha256(path: Path) -> str:
    """Compute SHA-256 normalizing CRLF to LF for deterministic cross-OS text hashes."""
    raw = path.read_bytes()
    if path.suffix.lower() in {".json", ".jsonl", ".csv", ".txt", ".md"}:
        raw = raw.replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


def _match_file_sha256(path: Path, expected_sha: str) -> Tuple[bool, str]:
    """Compare raw SHA-256 first, with LF-normalized fallback for Windows autocrlf checkouts."""
    raw = path.read_bytes()
    direct = hashlib.sha256(raw).hexdigest()
    if direct == expected_sha:
        return True, direct
    lf_normalized = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
    if lf_normalized == expected_sha:
        return True, lf_normalized
    return False, direct


def _canonical_json_sha256(payload: Dict[str, Any]) -> str:
    serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _load_json(path: Path) -> Dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def _safe_pdf_path(pdfs_dir: Path, filename: Any, context: str) -> Tuple[Optional[Path], Optional[str]]:
    """Validate that a manifest PDF filename is a strict basename inside `pdfs_dir`."""
    if not isinstance(filename, str) or not filename.strip():
        return None, f"{context}: missing or empty filename"
    if "/" in filename or "\\" in filename or Path(filename).name != filename or filename in {".", ".."}:
        return None, f"{context}: unsafe non-basename filename '{filename}'"
    base_resolved = pdfs_dir.resolve()
    candidate = (pdfs_dir / filename).resolve()
    if not candidate.is_relative_to(base_resolved) or candidate == base_resolved:
        return None, f"{context}: filename '{filename}' escapes {pdfs_dir.name}/"
    return candidate, None


def _build_registry_entries(
    repo_root: Path,
    registry: LicenseRegistry,
) -> List[Dict[str, Any]]:
    verification = registry.verify_manifests(repo_root)
    ver_by_id = {item["dataset_id"]: item for item in verification["datasets"]}

    entries: List[Dict[str, Any]] = []
    for rec in registry.records:
        ver = ver_by_id.get(rec.dataset_id, {})
        is_public_upstream = rec.source_url.startswith("https://")
        provenance_category = "upstream_public" if is_public_upstream else "project_synthetic"

        manifest_rel = rec.manifest_path
        manifest_sha256: Optional[str] = None
        splits_summary: Dict[str, Any] = {}
        class_counts: Counter[str] = Counter()
        total_documents = 0
        total_entities = 0
        artifact_checksums: Dict[str, str] = {}

        if manifest_rel:
            manifest_abs = repo_root / manifest_rel
            if manifest_abs.exists():
                manifest_sha256 = _lf_normalized_sha256(manifest_abs)
                manifest = _load_json(manifest_abs)

                # Case 1: Multi-split manifest (e.g., vn_openpii_manifest.json)
                if isinstance(manifest.get("splits"), dict):
                    for split_name, info in manifest["splits"].items():
                        num_docs = int(info.get("num_docs", 0))
                        num_spans = int(info.get("total_spans", 0))
                        total_documents += num_docs
                        total_entities += num_spans
                        label_counts = dict(sorted(info.get("label_span_counts", {}).items()))
                        class_counts.update(label_counts)
                        splits_summary[split_name] = {
                            "num_documents": num_docs,
                            "total_entities": num_spans,
                            "path": info.get("path"),
                            "sha256": info.get("sha256"),
                            "opf_path": info.get("opf_path"),
                            "opf_sha256": info.get("opf_sha256"),
                        }
                        if info.get("path") and info.get("sha256"):
                            artifact_checksums[str(info["path"])] = str(info["sha256"])
                        if info.get("opf_path") and info.get("opf_sha256"):
                            artifact_checksums[str(info["opf_path"])] = str(info["opf_sha256"])

                # Case 2: Index-based upstream manifest (e.g., gravitee_split_manifest.json)
                elif "dev_indices_sha256" in manifest or "test_indices_sha256" in manifest:
                    for split_key in ("dev", "test"):
                        size_val = int(manifest.get(f"{split_key}_size", 0))
                        counts_map = dict(sorted(manifest.get(f"{split_key}_label_span_counts", {}).items()))
                        split_spans = sum(int(v) for v in counts_map.values())
                        total_documents += size_val
                        total_entities += split_spans
                        class_counts.update(counts_map)
                        sha_val = manifest.get(f"{split_key}_indices_sha256")
                        splits_summary[split_key] = {
                            "num_documents": size_val,
                            "total_entities": split_spans,
                            "indices_sha256": sha_val,
                        }
                        if sha_val:
                            artifact_checksums[f"{split_key}_indices"] = str(sha_val)

                # Case 3: Single-file manifest (e.g., business_holdout_manifest.json)
                elif "sha256" in manifest:
                    total_documents = int(manifest.get("num_documents", 0))
                    total_entities = int(manifest.get("total_spans", 0))
                    counts_map = dict(sorted(manifest.get("label_counts", {}).items()))
                    class_counts.update(counts_map)
                    data_rel = rec.data_paths[0] if rec.data_paths else manifest.get("data_path")
                    splits_summary["holdout"] = {
                        "num_documents": total_documents,
                        "total_entities": total_entities,
                        "path": data_rel,
                        "sha256": manifest.get("sha256"),
                        "doc_type_counts": dict(sorted(manifest.get("doc_type_counts", {}).items())),
                    }
                    if data_rel and manifest.get("sha256"):
                        artifact_checksums[str(data_rel)] = str(manifest["sha256"])

        entries.append(
            {
                "dataset_id": rec.dataset_id,
                "function_id": "DATA-03" if rec.dataset_id == "independent_business_holdout_60" else "DATA-01",
                "status": "verified" if ver.get("manifest_verified") else "failed",
                "provenance_category": provenance_category,
                "is_synthetic": rec.is_synthetic,
                "contains_real_pii": rec.has_real_pii,
                "license": rec.license_type,
                "version_or_revision": rec.revision,
                "source_url": rec.source_url,
                "languages": list(rec.supported_languages),
                "manifest_path": manifest_rel,
                "manifest_sha256": manifest_sha256,
                "total_documents": total_documents,
                "total_entities": total_entities,
                "splits": splits_summary,
                "class_counts": dict(sorted(class_counts.items())),
                "artifact_checksums": dict(sorted(artifact_checksums.items())),
                "integrity_errors": list(ver.get("errors", [])),
            }
        )

    return entries


def _build_gold_suite_entry(repo_root: Path) -> Dict[str, Any]:
    manifest_abs = repo_root / GOLD_SUITE_MANIFEST_REL
    if not manifest_abs.exists():
        return {
            "dataset_id": "gold_standard_pdf_suite_DATA-04",
            "function_id": "DATA-04",
            "status": "missing",
            "provenance_category": "project_synthetic",
            "is_synthetic": True,
            "contains_real_pii": False,
            "license": "CC-BY-4.0",
            "version_or_revision": "unknown",
            "source_url": "internal://evaluation/gold_suite",
            "languages": ["vi", "en"],
            "manifest_path": GOLD_SUITE_MANIFEST_REL.as_posix(),
            "manifest_sha256": None,
            "total_documents": 0,
            "total_entities": 0,
            "splits": {},
            "class_counts": {},
            "artifact_checksums": {},
            "integrity_errors": [f"Missing manifest: {GOLD_SUITE_MANIFEST_REL.as_posix()}"],
        }

    manifest = _load_json(manifest_abs)
    pdfs_dir = manifest_abs.parent / "pdfs"
    errors: List[str] = []
    pdf_checksums: Dict[str, str] = {}

    contains_real_pii = bool(manifest.get("contains_real_pii", False))
    if contains_real_pii:
        errors.append("Security violation: DATA-04 manifest declares contains_real_pii=true")

    is_synthetic = bool(manifest.get("synthetic_only", True))
    if not is_synthetic:
        errors.append("Security violation: DATA-04 manifest declares synthetic_only=false")

    documents = manifest.get("documents", [])
    if not isinstance(documents, list):
        errors.append("DATA-04 manifest 'documents' field must be a list")
        documents = []

    for doc_meta in documents:
        doc_id = str(doc_meta.get("doc_id", "unknown"))
        if doc_meta.get("contains_real_pii", False):
            contains_real_pii = True
            errors.append(f"Security violation: DATA-04 document '{doc_id}' declares contains_real_pii=true")

        filename = doc_meta.get("filename")
        pdf_path, path_err = _safe_pdf_path(pdfs_dir, filename, f"DATA-04 ({doc_id})")
        if path_err is not None or pdf_path is None:
            errors.append(path_err or f"DATA-04 ({doc_id}): invalid filename")
            continue

        expected_sha = doc_meta.get("sha256")
        if not isinstance(expected_sha, str) or not expected_sha.strip():
            errors.append(f"DATA-04 ({doc_id}): missing anchored sha256 digest in manifest")
            continue

        if not pdf_path.exists():
            errors.append(f"Missing gold suite PDF: evaluation/gold_suite/pdfs/{filename}")
            continue

        ok, actual_sha = _match_file_sha256(pdf_path, expected_sha)
        if not ok:
            errors.append(
                f"SHA-256 mismatch for evaluation/gold_suite/pdfs/{filename}: "
                f"{actual_sha} != {expected_sha}"
            )
            continue

        pdf_checksums[f"evaluation/gold_suite/pdfs/{filename}"] = actual_sha

    expected_docs = int(manifest.get("total_documents", len(documents)))
    if len(pdf_checksums) != expected_docs:
        errors.append(
            f"Gold suite verified PDF count mismatch: verified {len(pdf_checksums)}, expected {expected_docs}"
        )

    bundle_digest = _canonical_json_sha256({"pdfs": pdf_checksums})
    label_dist = dict(sorted(manifest.get("label_distribution", {}).items()))
    doc_types = dict(sorted(manifest.get("doc_type_distribution", {}).items()))

    return {
        "dataset_id": str(manifest.get("suite_name", "gold_standard_pdf_suite_DATA-04")),
        "function_id": "DATA-04",
        "status": "verified" if not errors else "failed",
        "provenance_category": "project_synthetic",
        "is_synthetic": is_synthetic,
        "contains_real_pii": contains_real_pii,
        "license": "CC-BY-4.0",
        "version_or_revision": str(manifest.get("version", "1.0.0")),
        "source_url": "internal://evaluation/gold_suite",
        "languages": ["vi", "en"],
        "manifest_path": GOLD_SUITE_MANIFEST_REL.as_posix(),
        "manifest_sha256": _lf_normalized_sha256(manifest_abs),
        "total_documents": len(pdf_checksums),
        "total_pages": int(manifest.get("total_pages", len(pdf_checksums))),
        "total_entities": int(manifest.get("total_ground_truth_entities", sum(label_dist.values()))),
        "doc_type_distribution": doc_types,
        "splits": {
            "gold_pdf_suite": {
                "num_documents": len(pdf_checksums),
                "total_entities": int(manifest.get("total_ground_truth_entities", 0)),
                "pdf_bundle_sha256": bundle_digest,
            }
        },
        "class_counts": label_dist,
        "artifact_checksums": dict(sorted(pdf_checksums.items())),
        "integrity_errors": errors,
    }


def _build_adversarial_suite_entry(repo_root: Path) -> Dict[str, Any]:
    manifest_abs = repo_root / ADVERSARIAL_SUITE_MANIFEST_REL
    if not manifest_abs.exists():
        return {
            "dataset_id": "adversarial_redaction_security_suite_DATA-05",
            "function_id": "DATA-05",
            "status": "pending_merge",
            "provenance_category": "project_synthetic",
            "is_synthetic": True,
            "contains_real_pii": False,
            "license": "MIT",
            "version_or_revision": "pending_merge",
            "source_url": "internal://evaluation/adversarial_suite",
            "expected_source_branch": "feat/cs2-data05-adversarial-suite",
            "owner": "CS2",
            "languages": ["en"],
            "manifest_path": ADVERSARIAL_SUITE_MANIFEST_REL.as_posix(),
            "manifest_sha256": None,
            "total_documents": 0,
            "total_entities": 0,
            "splits": {},
            "class_counts": {},
            "artifact_checksums": {},
            "integrity_errors": [],
        }

    manifest = _load_json(manifest_abs)
    pdfs_dir = manifest_abs.parent / "pdfs"
    errors: List[str] = []
    pdf_checksums: Dict[str, str] = {}
    category_counts: Counter[str] = Counter()
    target_type_counts: Counter[str] = Counter()
    total_targets = 0

    contains_real_pii = bool(manifest.get("contains_real_pii", False))
    if contains_real_pii:
        errors.append("Security violation: DATA-05 manifest declares contains_real_pii=true")

    is_synthetic = bool(manifest.get("synthetic_only", True))
    if not is_synthetic:
        errors.append("Security violation: DATA-05 manifest declares synthetic_only=false")

    fixtures = manifest.get("fixtures", [])
    if not isinstance(fixtures, list):
        errors.append("DATA-05 manifest 'fixtures' field must be a list")
        fixtures = []

    for fx in fixtures:
        fixture_id = str(fx.get("fixture_id", "unknown"))
        if fx.get("contains_real_pii", False):
            contains_real_pii = True
            errors.append(f"Security violation: DATA-05 fixture '{fixture_id}' declares contains_real_pii=true")

        category = fx.get("category", "unknown")
        category_counts[str(category)] += 1
        for tgt in fx.get("targets", []):
            total_targets += 1
            target_type_counts[str(tgt.get("target_type", "unknown"))] += 1

        filename = fx.get("filename")
        pdf_path, path_err = _safe_pdf_path(pdfs_dir, filename, f"DATA-05 ({fixture_id})")
        if path_err is not None or pdf_path is None:
            errors.append(path_err or f"DATA-05 ({fixture_id}): invalid filename")
            continue

        expected_sha = fx.get("sha256")
        if not isinstance(expected_sha, str) or not expected_sha.strip():
            errors.append(f"DATA-05 ({fixture_id}): missing anchored sha256 digest in manifest")
            continue

        if not pdf_path.exists():
            errors.append(f"Missing adversarial PDF: evaluation/adversarial_suite/pdfs/{filename}")
            continue

        ok, actual_sha = _match_file_sha256(pdf_path, expected_sha)
        if not ok:
            errors.append(
                f"SHA-256 mismatch for evaluation/adversarial_suite/pdfs/{filename}: "
                f"{actual_sha} != {expected_sha}"
            )
            continue

        pdf_checksums[f"evaluation/adversarial_suite/pdfs/{filename}"] = actual_sha

    expected_count = int(manifest.get("total_fixtures", len(fixtures)))
    if len(pdf_checksums) != expected_count:
        errors.append(
            f"Adversarial verified PDF count mismatch: verified {len(pdf_checksums)}, expected {expected_count}"
        )

    return {
        "dataset_id": str(manifest.get("suite_name", "adversarial_redaction_security_suite_DATA-05")),
        "function_id": "DATA-05",
        "status": "verified" if not errors else "failed",
        "provenance_category": "project_synthetic",
        "is_synthetic": is_synthetic,
        "contains_real_pii": contains_real_pii,
        "license": "MIT",
        "version_or_revision": str(manifest.get("version", "1.0.0")),
        "source_url": "internal://evaluation/adversarial_suite",
        "languages": ["en"],
        "manifest_path": ADVERSARIAL_SUITE_MANIFEST_REL.as_posix(),
        "manifest_sha256": _lf_normalized_sha256(manifest_abs),
        "total_documents": len(pdf_checksums),
        "total_entities": total_targets,
        "category_distribution": dict(sorted(category_counts.items())),
        "splits": {
            "adversarial_pdf_suite": {
                "num_documents": len(pdf_checksums),
                "total_targets": total_targets,
                "pdf_bundle_sha256": _canonical_json_sha256({"pdfs": pdf_checksums}),
            }
        },
        "class_counts": dict(sorted(target_type_counts.items())),
        "artifact_checksums": dict(sorted(pdf_checksums.items())),
        "integrity_errors": errors,
    }


def build_dataset_catalog(repo_root: Optional[Path] = None) -> Dict[str, Any]:
    """Build the unified DATA-06 dataset version, checksum, and provenance catalog."""
    root = (repo_root or Path(__file__).resolve().parents[2]).resolve()
    registry = build_default_project_registry(root)

    datasets: List[Dict[str, Any]] = []
    datasets.extend(_build_registry_entries(root, registry))
    datasets.append(_build_gold_suite_entry(root))
    datasets.append(_build_adversarial_suite_entry(root))

    upstream_ids = [d["dataset_id"] for d in datasets if d["provenance_category"] == "upstream_public"]
    synthetic_ids = [d["dataset_id"] for d in datasets if d["provenance_category"] == "project_synthetic"]

    upstream_docs = sum(
        int(d["total_documents"])
        for d in datasets
        if d["provenance_category"] == "upstream_public" and d["status"] == "verified"
    )
    synthetic_docs = sum(
        int(d["total_documents"])
        for d in datasets
        if d["provenance_category"] == "project_synthetic" and d["status"] == "verified"
    )
    upstream_entities = sum(
        int(d["total_entities"])
        for d in datasets
        if d["provenance_category"] == "upstream_public" and d["status"] == "verified"
    )
    synthetic_entities = sum(
        int(d["total_entities"])
        for d in datasets
        if d["provenance_category"] == "project_synthetic" and d["status"] == "verified"
    )

    aggregate_class_counts: Counter[str] = Counter()
    for d in datasets:
        if d["status"] == "verified":
            aggregate_class_counts.update(d.get("class_counts", {}))

    integrity_failures = [
        {"dataset_id": d["dataset_id"], "errors": d["integrity_errors"]}
        for d in datasets
        if d["status"] in {"failed", "missing"} or d["integrity_errors"]
    ]
    pending_datasets = [d["dataset_id"] for d in datasets if d["status"] == "pending_merge"]
    all_real_pii_free = all(not d["contains_real_pii"] for d in datasets)

    body: Dict[str, Any] = {
        "catalog_name": "pii-masking-dataset-catalog",
        "catalog_version": CATALOG_SCHEMA_VERSION,
        "function_id": "DATA-06",
        "all_real_pii_free": all_real_pii_free,
        "all_present_datasets_verified": len(integrity_failures) == 0,
        "pending_datasets": pending_datasets,
        "provenance_summary": {
            "upstream_public": {
                "dataset_ids": upstream_ids,
                "dataset_count": len(upstream_ids),
                "total_documents": upstream_docs,
                "total_entities": upstream_entities,
                "notes": (
                    "Public HuggingFace benchmark releases with audited licenses "
                    "(synthetic/anonymized upstream corpora; zero real PII)."
                ),
            },
            "project_synthetic": {
                "dataset_ids": synthetic_ids,
                "dataset_count": len(synthetic_ids),
                "total_documents": synthetic_docs,
                "total_entities": synthetic_entities,
                "notes": (
                    "Project-authored synthetic holdout, gold PDF, and adversarial PDF suites "
                    "generated exclusively from fictional entities."
                ),
            },
        },
        "aggregate_class_counts": dict(sorted(aggregate_class_counts.items())),
        "integrity_failures": integrity_failures,
        "datasets": datasets,
    }

    catalog_sha256 = _canonical_json_sha256(body)
    return {"catalog_sha256": catalog_sha256, **body}


def verify_catalog_digest(catalog: Dict[str, Any]) -> bool:
    """Verify the top-level `catalog_sha256` against the canonical catalog body."""
    recorded = catalog.get("catalog_sha256")
    if not isinstance(recorded, str) or not recorded:
        return False
    body = {k: v for k, v in catalog.items() if k != "catalog_sha256"}
    return _canonical_json_sha256(body) == recorded


def write_dataset_catalog(
    output_path: Path,
    repo_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Generate and write `evaluation/dataset_catalog.json` deterministically."""
    catalog = build_dataset_catalog(repo_root=repo_root)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(catalog, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return catalog


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="DATA-06: Build or verify the versioned dataset catalog."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="Repository root directory.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_CATALOG_OUTPUT,
        help="Output JSON path relative to repo root (or absolute).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify that the existing catalog file matches live manifests and checksums.",
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    out_path = args.output if args.output.is_absolute() else (repo_root / args.output)

    if args.check:
        if not out_path.exists():
            print(f"ERROR: Catalog file not found: {out_path}")
            return 1
        committed = _load_json(out_path)
        live = build_dataset_catalog(repo_root=repo_root)
        if not verify_catalog_digest(committed):
            print("ERROR: Committed catalog_sha256 does not match its body.")
            return 1
        if committed != live:
            print("ERROR: Committed dataset catalog is out of sync with on-disk manifests.")
            return 1
        if not live["all_present_datasets_verified"]:
            print(f"ERROR: Integrity failures detected: {live['integrity_failures']}")
            return 1
        print(
            f"OK: dataset_catalog.json verified "
            f"(sha256={live['catalog_sha256'][:16]}..., "
            f"datasets={len(live['datasets'])}, pending={len(live['pending_datasets'])})"
        )
        return 0

    catalog = write_dataset_catalog(out_path, repo_root=repo_root)
    if not catalog["all_present_datasets_verified"]:
        print(f"ERROR: Integrity failures detected: {catalog['integrity_failures']}")
        return 1
    print(
        f"Wrote {out_path} "
        f"(sha256={catalog['catalog_sha256'][:16]}..., "
        f"datasets={len(catalog['datasets'])}, pending={len(catalog['pending_datasets'])})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
