"""Tests for ML-06: Hybrid Arbiter, conflict resolution, determinism, and dev comparison."""

from __future__ import annotations

import json
import random
from pathlib import Path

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


def test_hybrid_span_not_overwritten_by_lower_scoring_rule_in_reconciliation():
    arbiter = HybridArbiter()
    hybrid_span = {
        "start": 10,
        "end": 22,
        "raw_label": "IDCARDNUM",
        "score": 0.99,
        "source": "hybrid",
        "attribution": {
            "sources": ["model", "rule"],
            "rule_score": 0.99,
            "model_score": 0.90,
            "rule_label": "IDCARDNUM",
            "model_label": "IDCARDNUM",
            "is_calibrated_probability": False,
            "resolution_reason": "exact_match_rule_preferred",
        },
    }
    lower_rule_span = {
        "start": 10,
        "end": 22,
        "raw_label": "TELEPHONENUM",
        "score": 0.95,
        "source": "rule",
    }
    # Order-independent: hybrid span (0.99, IDCARDNUM) must survive over lower-scoring rule (0.95)
    res_a = arbiter.resolve([hybrid_span, lower_rule_span])
    res_b = arbiter.resolve([lower_rule_span, hybrid_span])
    assert res_a == res_b
    assert len(res_a) == 1
    assert res_a[0]["raw_label"] == "IDCARDNUM"
    assert res_a[0]["source"] == "hybrid"


def test_model_id_number_protected_from_rule_phone_across_containment_and_partial_overlap():
    arbiter = HybridArbiter()
    # Containment: 10-digit PHONE inside 12-digit model IDCARDNUM
    res_contain = arbiter.resolve([
        {"start": 0, "end": 12, "raw_label": "IDCARDNUM", "score": 0.95, "source": "model"},
        {"start": 2, "end": 12, "raw_label": "TELEPHONENUM", "score": 0.99, "source": "rule"},
    ])
    assert len(res_contain) == 1
    assert res_contain[0]["canonical_group"] == "ID_NUMBER"

    # Partial overlap: rule PHONE partially overlaps model IDCARDNUM
    res_partial = arbiter.resolve([
        {"start": 0, "end": 10, "raw_label": "SOCIALNUM", "score": 0.95, "source": "model"},
        {"start": 2, "end": 12, "raw_label": "TELEPHONENUM", "score": 0.99, "source": "rule"},
    ])
    assert len(res_partial) == 1
    assert res_partial[0]["canonical_group"] == "ID_NUMBER"


def test_conflict_and_containment_resolution():
    arbiter = HybridArbiter()
    candidates = [
        # Excluded URL must not shadow EMAIL
        {"start": 0, "end": 30, "raw_label": "URL", "score": 0.99, "source": "rule"},
        {"start": 8, "end": 24, "raw_label": "EMAIL", "score": 1.0, "source": "rule"},
        # Structured rule inside noisy wider model ADDRESS must win
        {"start": 40, "end": 70, "raw_label": "LOCATION", "score": 0.70, "source": "model"},
        {"start": 50, "end": 62, "raw_label": "IDCARDNUM", "score": 0.98, "source": "rule"},
        # Contextual PERSON: outer full name from model + inner surname -> container kept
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

    rng = random.Random(42)
    for _ in range(10):
        shuffled = list(base_candidates)
        rng.shuffle(shuffled)
        again = arbiter.resolve(shuffled)
        assert again == first


def test_formatted_international_phone_preserved_on_vietnamese_text():
    engine = PiiInferenceEngine()
    text = "Vui lòng gọi số quốc tế +1 (555) 234-5678 hoặc xem mã đơn 6471492996."
    entities = engine.predict(text)
    phones = [e.text for e in entities if e.canonical_group == "PHONE"]
    assert "+1 (555) 234-5678" in phones
    assert "6471492996" not in phones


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


def test_compare_supports_entities_schema_and_dev_repeatability(tmp_path: Path):
    engine = PiiInferenceEngine()
    entities_jsonl = tmp_path / "sample_dev.jsonl"
    entities_jsonl.write_text(
        json.dumps(
            {
                "id": "ent_doc_1",
                "text": "Liên hệ test@example.vn ngay.",
                "entities": [{"start": 8, "end": 23, "label": "EMAIL", "value": "test@example.vn"}],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    ent_report = compare_ml_rules_hybrid(engine, entities_jsonl)
    assert ent_report["rules_only"]["exact"]["overall_micro"]["support"] == 1
    assert ent_report["hybrid"]["exact"]["overall_micro"]["f1"] == 1.0

    repo_root = Path(__file__).resolve().parents[1]
    dev_path = repo_root / "evaluation" / "data" / "vn_dev.jsonl"
    report = compare_ml_rules_hybrid(engine, dev_path, max_docs=100)
    assert report["tuning_split"] == "dev"
    assert report["num_docs"] == 100

    rules_f1 = report["rules_only"]["exact"]["overall_micro"]["f1"]
    ml_f1 = report["ml_only"]["exact"]["overall_micro"]["f1"]
    hybrid_f1 = report["hybrid"]["exact"]["overall_micro"]["f1"]
    assert hybrid_f1 >= rules_f1
    assert hybrid_f1 >= ml_f1

    sample = "Liên hệ Nguyễn Văn An qua email an.nguyen@example.vn hoặc 0912345678."
    run1 = engine.predict(sample)
    run2 = engine.predict(sample)
    assert [(e.start, e.end, e.canonical_group, e.source, e.attribution) for e in run1] == [
        (e.start, e.end, e.canonical_group, e.source, e.attribution) for e in run2
    ]
