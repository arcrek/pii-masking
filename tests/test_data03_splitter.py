"""Tests for DATA-03: Deduplicating, group-aware dataset splitter and leakage checks."""

import json
from pathlib import Path

import pytest

from engine.data.splitter import (
    DatasetSplitter,
    load_jsonl,
    save_manifest,
    verify_split_leakage,
)


def _sample_docs():
    docs = []
    for i in range(20):
        docs.append(
            {
                "id": f"doc_{i}",
                "template_id": f"tpl_{i % 5}",
                "text": f"Khách hàng số {i} có email user{i}@example.com",
                "spans": [{"start": 25, "end": 41 + len(str(i)), "label": "EMAIL", "text": f"user{i}@example.com"}],
            }
        )
    # Add an exact whitespace/case duplicate that must be deduplicated
    docs.append(
        {
            "id": "doc_dup",
            "template_id": "tpl_0",
            "text": "  khách hàng số 0   có email USER0@example.com ",
            "spans": [],
        }
    )
    return docs


def test_rejects_negative_split_ratios():
    splitter = DatasetSplitter(_sample_docs(), seed=42)
    with pytest.raises(ValueError, match="non-negative"):
        splitter.split(1.2, -0.1, -0.1)


def test_dedup_deterministic_split_and_portable_manifest(tmp_path: Path):
    docs = _sample_docs()
    s1 = DatasetSplitter(docs, seed=42)
    s2 = DatasetSplitter(docs, seed=42)

    assert s1.dedup_dropped_count == 1
    assert len(s1.fingerprints) == 20

    res1 = s1.split(0.7, 0.15, 0.15)
    res2 = s2.split(0.7, 0.15, 0.15)
    assert [d["id"] for d in res1["train"]] == [d["id"] for d in res2["train"]]
    assert [d["id"] for d in res1["dev"]] == [d["id"] for d in res2["dev"]]
    assert [d["id"] for d in res1["test"]] == [d["id"] for d in res2["test"]]

    sub_dir = tmp_path / "splits"
    manifest_path = save_manifest(
        res1,
        sub_dir,
        seed=42,
        dedup_dropped_count=s1.dedup_dropped_count,
        prefix="vn",
        repo_root=tmp_path,
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["cross_split_duplicates"] == 0
    assert manifest["cross_split_group_overlaps"] == 0
    assert manifest["dedup_dropped_count"] == 1
    assert manifest["evaluation_policy"]["test_tuning_allowed"] is False
    assert manifest["evaluation_policy"]["threshold_selection_split"] == "dev"

    for split_name in ("train", "dev", "test"):
        info = manifest["splits"][split_name]
        assert info["path"] == f"splits/vn_{split_name}.jsonl"
        assert "sha256" in info and len(info["sha256"]) == 64


def test_group_aware_split_prevents_template_leakage():
    docs = _sample_docs()
    splitter = DatasetSplitter(docs, seed=42, group_field="template_id")
    splits = splitter.split(0.6, 0.2, 0.2)

    leakage = verify_split_leakage(splits, group_field="template_id")
    assert leakage["cross_split_duplicates"] == 0
    assert leakage["cross_split_group_overlaps"] == 0

    # Verify verify_split_leakage flags a synthetic group overlap
    bad_splits = {
        "train": [{"text": "doc a", "template_id": "tpl_1"}],
        "test": [{"text": "doc b", "template_id": "tpl_1"}],
    }
    bad_leakage = verify_split_leakage(bad_splits, group_field="template_id")
    assert bad_leakage["cross_split_group_overlaps"] == 1


def test_real_vn_splits_have_zero_cross_split_leakage():
    repo_root = Path(__file__).resolve().parents[1]
    split_data = {
        "train": load_jsonl(repo_root / "evaluation/data/vn_train.jsonl"),
        "dev": load_jsonl(repo_root / "evaluation/data/vn_dev.jsonl"),
        "test": load_jsonl(repo_root / "evaluation/data/vn_test.jsonl"),
        "holdout": load_jsonl(repo_root / "evaluation/data/vn_independent_holdout.jsonl"),
    }
    leakage = verify_split_leakage(split_data)
    assert leakage["cross_split_duplicates"] == 0, f"Leakage found: {leakage}"
    assert leakage["split_unique_counts"]["train"] == 3000
    assert leakage["split_unique_counts"]["dev"] == 300
    assert leakage["split_unique_counts"]["test"] == 600
    assert leakage["split_unique_counts"]["holdout"] == 75
