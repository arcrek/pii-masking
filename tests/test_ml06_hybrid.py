"""Tests for ML-06: Hybrid Arbiter, conflict resolution, determinism, and dev comparison."""

from __future__ import annotations

from pathlib import Path
import random
import pytest

from app.ml_service.hybrid import (
    HybridArbiter,
    HybridThresholds,
    compare_ml_rules_hybrid,
)
from app.ml_service.inference import PiiInferenceEngine


def test_exact_match_merges_to_hybrid_with_attribution():
    arbiter = HybridArbiter()
    candidates = [
        {"start": 10, "end": 26, "raw_label": "EMAIL_ADDRESS", "score": 0.99, "source": "rule"},
        {"start": 10, "end": 26, "raw_label": "EMAIL", "score": 0.85, "source": "model"},
    ]
    resolved = arbiter.resolve(candidates)
    assert len(resolved) == 1
    hit = resolved[0]
    assert hit["source"] == "hybrid"
    assert hit["canonical_group"] == "EMAIL"
    assert hit["raw_label"] == "EMAIL_ADDRESS"  # structured group prefers rule label
    assert hit["attribution"]["sources"] == ["model", "rule"]
    assert hit["attribution"]["rule_score"] == 0.99
    assert hit["attribution"]["model_score"] == 0.85
    assert hit["attribution"]["is_calibrated_probability"] is False


def test_conflict_and_containment_resolution():
    arbiter = HybridArbiter()
    candidates = [
        # Excluded URL must not shadow EMAIL
        {"start": 0, "end": 30, "raw_label": "URL", "score": 0.99, "source": "rule"},
        {"start": 8, "end": 24, "raw_label": "EMAIL", "score": 1.0, "source": "rule"},
        # Structured rule inside noisy wider model ADDRESS must win
        {"start": 40, "end": 70, "raw_label": "LOCATION", "score": 0.70, "source": "model"},
        {"start": 50, "end": 62, "raw_label": "IDCARDNUM", "score": 0.98, "source": "rule"},
        # Contextual PERSON: outer full name from model + inner surname from rule/other -> container kept
        {"start": 80, "end": 95, "raw_label": "PERSON", "score": 0.90, "source": "model"},
        {"start": 80, "end": 86, "raw_label": "SURNAME", "score": 0.88, "source": "model"},
    ]
    resolved = arbiter.resolve(candidates)
    labels = [(r["start"], r["end"], r["canonical_group"]) for r in resolved]
    assert labels == [
        (8, 24, "EMAIL"),
        (50, 62, "ID_NUMBER"),
        (80, 95, "PERSON"),
    ]


def test_threshold_filtering_and_deterministic_order_invariance():
    thresholds = HybridThresholds(
        tuning_split="dev",
        rule_min_score=0.80,
        model_min_score=0.50,
        group_model_min_scores={"PERSON": 0.65, "ADDRESS": 0.55},
    )
    arbiter = HybridArbiter(thresholds=thresholds)
    base_candidates = [
        {"start": 0, "end": 10, "raw_label": "PERSON", "score": 0.60, "source": "model"},  # below 0.65 -> dropped
        {"start": 15, "end": 28, "raw_label": "PERSON", "score": 0.85, "source": "model"},
        {"start": 35, "end": 47, "raw_label": "TELEPHONENUM", "score": 0.99, "source": "rule"},
        {"start": 35, "end": 47, "raw_label": "TELEPHONENUM", "score": 0.80, "source": "model"},
    ]

    first = arbiter.resolve(base_candidates)
    assert [(x["start"], x["end"], x["source"]) for x in first] == [
        (15, 28, "model"),
        (35, 47, "hybrid"),
    ]

    # Repeated runs with shuffled input order must produce bit-for-bit identical output
    rng = random.Random(42)
    for _ in range(10):
        shuffled = list(base_candidates)
        rng.shuffle(shuffled)
        again = arbiter.resolve(shuffled)
        assert again == first


def test_refuses_tuning_or_comparison_on_test_or_holdout():
    engine = PiiInferenceEngine()
    with pytest.raises(ValueError, match="held-out/test"):
        compare_ml_rules_hybrid(engine, Path("evaluation/data/vn_test.jsonl"))
    with pytest.raises(ValueError, match="held-out/test"):
        compare_ml_rules_hybrid(engine, Path("evaluation/data/business_holdout_60.jsonl"))


def test_non_pii_tracking_context_guard_suppresses_model_false_positive():
    arbiter = HybridArbiter()
    text = "Kiểm tra mã vận đơn 1234567890 và mã số thuế 0101234567."
    candidates = [
        {"start": 20, "end": 30, "raw_label": "TAXNUM", "score": 1.0, "source": "model"},
        {"start": 45, "end": 55, "raw_label": "TAXNUM", "score": 0.95, "source": "rule"},
    ]
    resolved = arbiter.resolve(candidates, source_text=text)
    assert len(resolved) == 1
    assert text[resolved[0]["start"]:resolved[0]["end"]] == "0101234567"


def test_dev_comparison_rules_ml_hybrid_and_engine_repeatability():
    repo_root = Path(__file__).resolve().parents[1]
    dev_path = repo_root / "evaluation" / "data" / "vn_dev.jsonl"
    engine = PiiInferenceEngine()

    report = compare_ml_rules_hybrid(engine, dev_path, max_docs=100)
    assert report["tuning_split"] == "dev"
    assert report["num_docs"] == 100

    rules_f1 = report["rules_only"]["exact"]["overall_micro"]["f1"]
    ml_f1 = report["ml_only"]["exact"]["overall_micro"]["f1"]
    hybrid_f1 = report["hybrid"]["exact"]["overall_micro"]["f1"]

    # Hybrid must beat or match both individual branches on dev
    assert hybrid_f1 >= rules_f1
    assert hybrid_f1 >= ml_f1

    # Repeated calls on PiiInferenceEngine must be stable (same spans, labels, sources, attribution)
    sample = "Liên hệ Nguyễn Văn An qua email an.nguyen@example.vn hoặc 0912345678."
    run1 = engine.predict(sample)
    run2 = engine.predict(sample)
    assert [(e.start, e.end, e.canonical_group, e.source, e.attribution) for e in run1] == [
        (e.start, e.end, e.canonical_group, e.source, e.attribution) for e in run2
    ]
