"""DATA-03: Deduplicating, source/template-aware dataset splitter and manifest verifier."""

from __future__ import annotations

import hashlib
import json
import random
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


def compute_document_fingerprint(text: str) -> str:
    """Compute a normalized SHA-256 fingerprint for deduplication across splits."""
    nfc = unicodedata.normalize("NFC", text)
    normalized = " ".join(nfc.strip().lower().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _extract_spans(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    if "spans" in doc and doc["spans"] is not None:
        return list(doc["spans"])
    if "entities" in doc and doc["entities"] is not None:
        return list(doc["entities"])
    return []


class DatasetSplitter:
    """Deterministic, deduplicating, group/template-aware train/dev/test splitter."""

    def __init__(
        self,
        data: Sequence[Dict[str, Any]],
        seed: int = 42,
        group_field: Optional[str] = None,
    ) -> None:
        self.seed = seed
        self.group_field = group_field
        self.dedup_dropped_count = 0
        self.fingerprints: Dict[str, Dict[str, Any]] = {}

        for doc in data:
            fp = compute_document_fingerprint(str(doc.get("text", "")))
            if fp in self.fingerprints:
                self.dedup_dropped_count += 1
                continue
            self.fingerprints[fp] = doc

    def split(
        self,
        train_ratio: float = 0.75,
        dev_ratio: float = 0.10,
        test_ratio: float = 0.15,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Split deduplicated docs into train/dev/test without cross-split or group leakage."""
        if min(train_ratio, dev_ratio, test_ratio) < 0.0:
            raise ValueError(
                f"Split ratios must be non-negative, got ({train_ratio}, {dev_ratio}, {test_ratio})."
            )
        total_ratio = train_ratio + dev_ratio + test_ratio
        if abs(total_ratio - 1.0) > 1e-6:
            raise ValueError(f"Split ratios must sum to 1.0, got {total_ratio:.6f}")

        rng = random.Random(self.seed)

        # Group by template/source key when requested (fallback to unique fingerprint)
        groups: Dict[str, List[Tuple[str, Dict[str, Any]]]] = defaultdict(list)
        for fp, doc in self.fingerprints.items():
            key = (
                str(doc[self.group_field])
                if self.group_field and doc.get(self.group_field) is not None
                else fp
            )
            groups[key].append((fp, doc))

        group_keys = sorted(groups.keys())
        rng.shuffle(group_keys)

        total_docs = len(self.fingerprints)
        target_train = int(round(total_docs * train_ratio))
        target_dev = int(round(total_docs * dev_ratio))

        splits: Dict[str, List[Dict[str, Any]]] = {"train": [], "dev": [], "test": []}
        for gk in group_keys:
            bucket = [doc for _, doc in groups[gk]]
            if len(splits["train"]) < target_train:
                splits["train"].extend(bucket)
            elif len(splits["dev"]) < target_dev:
                splits["dev"].extend(bucket)
            else:
                splits["test"].extend(bucket)

        return splits


def summarize_split(docs: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute document count, entity count, label distribution, and fingerprint digest."""
    label_counts: Counter[str] = Counter()
    fps: List[str] = []
    for doc in docs:
        fps.append(compute_document_fingerprint(str(doc.get("text", ""))))
        for span in _extract_spans(doc):
            lbl = str(span.get("label", "UNKNOWN")).strip()
            label_counts[lbl] += 1

    canonical_bytes = "\n".join(sorted(fps)).encode("utf-8")
    return {
        "num_docs": len(docs),
        "total_spans": sum(label_counts.values()),
        "label_counts": dict(sorted(label_counts.items())),
        "content_sha256": hashlib.sha256(canonical_bytes).hexdigest(),
    }


def verify_split_leakage(
    split_data: Dict[str, Sequence[Dict[str, Any]]],
    group_field: Optional[str] = None,
) -> Dict[str, Any]:
    """Verify zero text-fingerprint and optional group_field overlap across any pair of splits."""
    split_fps: Dict[str, set[str]] = {}
    split_groups: Dict[str, set[str]] = {}
    for split_name, docs in split_data.items():
        split_fps[split_name] = {
            compute_document_fingerprint(str(doc.get("text", ""))) for doc in docs
        }
        if group_field:
            split_groups[split_name] = {
                str(doc[group_field])
                for doc in docs
                if doc.get(group_field) is not None
            }

    overlaps: Dict[str, int] = {}
    group_overlaps: Dict[str, int] = {}
    names = list(split_fps.keys())
    total_cross = 0
    total_group_cross = 0
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i], names[j]
            inter = len(split_fps[a] & split_fps[b])
            if inter > 0:
                overlaps[f"{a}<->{b}"] = inter
                total_cross += inter
            if group_field:
                g_inter = len(split_groups[a] & split_groups[b])
                if g_inter > 0:
                    group_overlaps[f"{a}<->{b}"] = g_inter
                    total_group_cross += g_inter

    return {
        "cross_split_duplicates": total_cross,
        "pair_overlaps": overlaps,
        "cross_split_group_overlaps": total_group_cross,
        "group_pair_overlaps": group_overlaps,
        "split_unique_counts": {k: len(v) for k, v in split_fps.items()},
    }


def save_manifest(
    split_data: Dict[str, List[Dict[str, Any]]],
    output_dir: str | Path,
    seed: int = 42,
    dedup_dropped_count: int = 0,
    group_field: Optional[str] = None,
    prefix: str = "dataset",
    repo_root: Optional[str | Path] = None,
) -> Path:
    """Persist JSONL splits and a portable manifest compatible with DATA-01 LicenseRegistry."""
    out_path = Path(output_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    base_dir = Path(repo_root).resolve() if repo_root is not None else out_path

    leakage = verify_split_leakage(split_data, group_field=group_field)
    if leakage["cross_split_duplicates"] != 0 or leakage["cross_split_group_overlaps"] != 0:
        raise ValueError(f"Cross-split leakage detected: {leakage}")

    manifest_splits: Dict[str, Any] = {}
    for split_name, docs in split_data.items():
        split_file = out_path / f"{prefix}_{split_name}.jsonl"
        with split_file.open("w", encoding="utf-8", newline="\n") as f:
            for doc in docs:
                f.write(json.dumps(doc, ensure_ascii=False) + "\n")

        try:
            rel_path = split_file.relative_to(base_dir).as_posix()
        except ValueError:
            rel_path = split_file.name

        summary = summarize_split(docs)
        summary["path"] = rel_path
        summary["sha256"] = hashlib.sha256(split_file.read_bytes()).hexdigest()
        manifest_splits[split_name] = summary

    manifest = {
        "seed": seed,
        "group_field": group_field,
        "dedup_dropped_count": dedup_dropped_count,
        "cross_split_duplicates": leakage["cross_split_duplicates"],
        "cross_split_group_overlaps": leakage["cross_split_group_overlaps"],
        "evaluation_policy": {
            "test_tuning_allowed": False,
            "threshold_selection_split": "dev",
        },
        "splits": manifest_splits,
    }
    manifest_path = out_path / f"{prefix}_split_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest_path


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    docs: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if stripped:
                docs.append(json.loads(stripped))
    return docs
