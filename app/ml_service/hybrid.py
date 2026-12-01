"""Hybrid Arbiter combining ML NER detections and deterministic policy rules (ML-06).

Key invariants:
- Filter EXCLUDED_LABELS before any overlap resolution so excluded tags never shadow valid PII.
- Apply validation-tuned confidence thresholds (never tuned on held-out test splits).
- Resolve exact overlaps, containment, and partial overlaps deterministically regardless of input order.
- Preserve raw uncalibrated scores and attach source attribution explaining why each span was kept.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.contracts.pii_taxonomy import CanonicalGroup, map_raw_label

NON_PII_NUMERIC_CONTEXT_RE = re.compile(
    r"(?i)(?:mã\s+vận\s+đơn|vận\s+đơn|mã\s+đơn\s+hàng|số\s+đơn\s+hàng|mã\s+hóa\s+đơn|"
    r"tracking\s*(?:no|number|#)?|waybill\s*(?:no|number|#)?|order\s*(?:no|number|id|#)?|"
    r"invoice\s*(?:no|number|id|#)?)\s*[:#-]?\s*$"
)

STRUCTURED_RULE_GROUPS = frozenset(
    {
        CanonicalGroup.EMAIL.value,
        CanonicalGroup.PHONE.value,
        CanonicalGroup.DATE.value,
        CanonicalGroup.ID_NUMBER.value,
    }
)
CONTEXTUAL_MODEL_GROUPS = frozenset(
    {
        CanonicalGroup.PERSON.value,
        CanonicalGroup.ADDRESS.value,
    }
)


@dataclass(frozen=True)
class HybridThresholds:
    """Validation-tuned thresholds per source and canonical group (tuned on dev split only)."""

    tuning_split: str = "dev"
    rule_min_score: float = 0.80
    model_min_score: float = 0.50
    group_model_min_scores: Dict[str, float] = field(
        default_factory=lambda: {
            CanonicalGroup.PERSON.value: 0.50,
            CanonicalGroup.ADDRESS.value: 0.50,
            CanonicalGroup.EMAIL.value: 0.55,
            CanonicalGroup.PHONE.value: 0.55,
            CanonicalGroup.DATE.value: 0.55,
            CanonicalGroup.ID_NUMBER.value: 0.60,
        }
    )

    def min_score_for(self, source: str, canonical_group: str) -> float:
        if source == "rule":
            return self.rule_min_score
        if source == "model":
            return self.group_model_min_scores.get(canonical_group, self.model_min_score)
        return min(self.rule_min_score, self.model_min_score)


def _normalize_candidate(cand: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Map raw label to CanonicalGroup, dropping excluded or unmapped candidates."""
    start = int(cand["start"])
    end = int(cand["end"])
    if start >= end:
        return None

    raw_label = str(cand["raw_label"]).strip()
    group, is_excluded = map_raw_label(raw_label)
    if is_excluded or group is None:
        return None

    source = str(cand.get("source", "rule"))
    score = float(cand.get("score", 1.0))

    existing_attr = cand.get("attribution")
    if isinstance(existing_attr, dict):
        attribution = dict(existing_attr)
    else:
        attribution = {
            "sources": [source],
            "rule_score": score if source == "rule" else None,
            "model_score": score if source == "model" else None,
            "rule_label": raw_label if source == "rule" else None,
            "model_label": raw_label if source == "model" else None,
            "is_calibrated_probability": False,
            "resolution_reason": f"single_{source}_detection",
        }

    out = dict(cand)
    out["start"] = start
    out["end"] = end
    out["raw_label"] = raw_label
    out["canonical_group"] = group.value
    out["score"] = score
    out["source"] = source
    out["attribution"] = attribution
    return out


def _merge_attribution(
    winner: Dict[str, Any],
    other: Dict[str, Any],
    reason: str,
    merged_start: Optional[int] = None,
    merged_end: Optional[int] = None,
) -> Dict[str, Any]:
    """Combine attribution from two agreeing or overlapping candidates without fabricating probability."""
    w_attr = dict(winner["attribution"])
    o_attr = dict(other["attribution"])
    sources = sorted(
        set(w_attr.get("sources", [winner["source"]])) | set(o_attr.get("sources", [other["source"]]))
    )

    rule_score = w_attr.get("rule_score") if w_attr.get("rule_score") is not None else o_attr.get("rule_score")
    model_score = w_attr.get("model_score") if w_attr.get("model_score") is not None else o_attr.get("model_score")
    rule_label = w_attr.get("rule_label") or o_attr.get("rule_label")
    model_label = w_attr.get("model_label") or o_attr.get("model_label")

    out = dict(winner)
    if merged_start is not None:
        out["start"] = merged_start
    if merged_end is not None:
        out["end"] = merged_end
    out["score"] = max(float(winner["score"]), float(other["score"]))
    out["source"] = "hybrid" if len(sources) > 1 else sources[0]
    out["attribution"] = {
        "sources": sources,
        "rule_score": rule_score,
        "model_score": model_score,
        "rule_label": rule_label,
        "model_label": model_label,
        "is_calibrated_probability": False,
        "resolution_reason": reason,
    }
    return out


def _overlap_ratio(a: Dict[str, Any], b: Dict[str, Any]) -> float:
    inter = max(0, min(a["end"], b["end"]) - max(a["start"], b["start"]))
    if inter == 0:
        return 0.0
    union = (a["end"] - a["start"]) + (b["end"] - b["start"]) - inter
    return inter / union if union > 0 else 0.0


def _source_set(cand: Dict[str, Any]) -> set[str]:
    return set(cand["attribution"].get("sources", [cand["source"]]))


def _prefer_model_id_over_rule_phone(
    existing: Dict[str, Any],
    incoming: Dict[str, Any],
) -> Optional[Tuple[Dict[str, Any], bool]]:
    """Protect context-aware model ID_NUMBER predictions from bare rule PHONE conflicts."""
    e_grp, i_grp = existing["canonical_group"], incoming["canonical_group"]
    if (
        e_grp == CanonicalGroup.ID_NUMBER.value
        and "model" in _source_set(existing)
        and i_grp == CanonicalGroup.PHONE.value
        and incoming["source"] == "rule"
    ):
        return existing, False
    if (
        i_grp == CanonicalGroup.ID_NUMBER.value
        and "model" in _source_set(incoming)
        and e_grp == CanonicalGroup.PHONE.value
        and existing["source"] == "rule"
    ):
        return incoming, True
    return None


class HybridArbiter:
    """Deterministic conflict and overlap arbiter for bilingual ML + Rule detections."""

    def __init__(self, thresholds: Optional[HybridThresholds] = None) -> None:
        self.thresholds = thresholds or HybridThresholds()

    def _passes_threshold(self, cand: Dict[str, Any]) -> bool:
        min_req = self.thresholds.min_score_for(cand["source"], cand["canonical_group"])
        return float(cand["score"]) >= min_req

    @staticmethod
    def _sort_key(cand: Dict[str, Any]) -> Tuple[int, int, str, str, str]:
        return (
            cand["start"],
            -(cand["end"] - cand["start"]),
            cand["canonical_group"],
            cand["raw_label"],
            cand["source"],
        )

    def _pick_winner(self, existing: Dict[str, Any], incoming: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """Resolve overlap between two candidates. Returns (winning_or_merged_span, replace_existing)."""
        e_start, e_end = existing["start"], existing["end"]
        i_start, i_end = incoming["start"], incoming["end"]
        e_grp, i_grp = existing["canonical_group"], incoming["canonical_group"]
        e_sources = _source_set(existing)
        i_sources = _source_set(incoming)

        # 1. Exact coordinate match
        if e_start == i_start and e_end == i_end:
            if e_grp == i_grp:
                e_has_rule = "rule" in e_sources
                i_has_rule = "rule" in i_sources
                e_has_model = "model" in e_sources
                i_has_model = "model" in i_sources

                if e_grp in STRUCTURED_RULE_GROUPS:
                    if i_has_rule and not e_has_rule:
                        return _merge_attribution(incoming, existing, "exact_match_rule_preferred"), True
                    if e_has_rule and not i_has_rule:
                        return _merge_attribution(existing, incoming, "exact_match_rule_preferred"), True

                if e_grp in CONTEXTUAL_MODEL_GROUPS:
                    if i_has_model and not e_has_model:
                        return _merge_attribution(incoming, existing, "exact_match_model_preferred"), True
                    if e_has_model and not i_has_model:
                        return _merge_attribution(existing, incoming, "exact_match_model_preferred"), True

                # Neither overrides by source role; keep hybrid or higher score without losing label
                if len(e_sources) > len(i_sources) or (
                    len(e_sources) == len(i_sources) and existing["score"] >= incoming["score"]
                ):
                    return _merge_attribution(existing, incoming, "exact_match_corroborated"), True
                return _merge_attribution(incoming, existing, "exact_match_higher_score"), True

            phone_id_res = _prefer_model_id_over_rule_phone(existing, incoming)
            if phone_id_res is not None:
                return phone_id_res

            if "rule" in i_sources and i_grp in STRUCTURED_RULE_GROUPS and incoming["source"] == "rule" and existing["source"] == "model":
                return incoming, True
            if "rule" in e_sources and e_grp in STRUCTURED_RULE_GROUPS and existing["source"] == "rule" and incoming["source"] == "model":
                return existing, False
            if incoming["score"] > existing["score"]:
                return incoming, True
            return existing, False

        # 2. Containment (one span wraps the other)
        i_inside_e = i_start >= e_start and i_end <= e_end
        e_inside_i = e_start >= i_start and e_end <= i_end
        if i_inside_e or e_inside_i:
            outer, inner = (existing, incoming) if i_inside_e else (incoming, existing)
            outer_is_existing = i_inside_e

            if outer["canonical_group"] == inner["canonical_group"]:
                merged = _merge_attribution(outer, inner, "container_span_merged")
                return merged, True

            phone_id_res = _prefer_model_id_over_rule_phone(existing, incoming)
            if phone_id_res is not None:
                return phone_id_res

            if inner["source"] == "rule" and inner["canonical_group"] in STRUCTURED_RULE_GROUPS and outer["source"] == "model":
                return inner, outer_is_existing

            return outer, not outer_is_existing

        # 3. Partial overlap
        if e_grp == i_grp and _overlap_ratio(existing, incoming) >= 0.3:
            if e_sources != i_sources or "hybrid" in {existing["source"], incoming["source"]}:
                primary = existing if (
                    (e_grp in STRUCTURED_RULE_GROUPS and "rule" in e_sources and "rule" not in i_sources)
                    or (e_grp in CONTEXTUAL_MODEL_GROUPS and "model" in e_sources and "model" not in i_sources)
                    or existing["score"] >= incoming["score"]
                ) else incoming
                secondary = incoming if primary is existing else existing
                merged = _merge_attribution(
                    primary,
                    secondary,
                    "partial_overlap_same_group_union",
                    merged_start=min(e_start, i_start),
                    merged_end=max(e_end, i_end),
                )
                return merged, True

        phone_id_res = _prefer_model_id_over_rule_phone(existing, incoming)
        if phone_id_res is not None:
            return phone_id_res

        if incoming["source"] == "rule" and i_grp in STRUCTURED_RULE_GROUPS and existing["source"] == "model":
            return incoming, True
        if existing["source"] == "rule" and e_grp in STRUCTURED_RULE_GROUPS and incoming["source"] == "model":
            return existing, False

        i_len = i_end - i_start
        e_len = e_end - e_start
        if i_len > e_len or (i_len == e_len and incoming["score"] > existing["score"]):
            return incoming, True
        return existing, False

    def resolve(
        self,
        candidates: Iterable[Dict[str, Any]],
        apply_thresholds: bool = True,
        source_text: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Filter excluded labels + thresholds, then resolve overlaps deterministically."""
        normalized: List[Dict[str, Any]] = []
        for raw in candidates:
            norm = _normalize_candidate(raw)
            if norm is None:
                continue
            if apply_thresholds and not self._passes_threshold(norm):
                continue
            if (
                source_text is not None
                and norm["source"] == "model"
                and norm["canonical_group"] == CanonicalGroup.ID_NUMBER.value
            ):
                prefix = source_text[max(0, norm["start"] - 32) : norm["start"]]
                if NON_PII_NUMERIC_CONTEXT_RE.search(prefix):
                    continue
            normalized.append(norm)

        if not normalized:
            return []

        ordered = sorted(normalized, key=self._sort_key)
        resolved: List[Dict[str, Any]] = []

        for cand in ordered:
            overlapping_indices = [
                idx
                for idx, r in enumerate(resolved)
                if not (cand["end"] <= r["start"] or cand["start"] >= r["end"])
            ]
            if not overlapping_indices:
                resolved.append(cand)
                continue

            current = cand
            to_remove: List[int] = []
            keep_current = True
            for idx in overlapping_indices:
                existing = resolved[idx]
                winner, replace_existing = self._pick_winner(existing, current)
                if replace_existing:
                    to_remove.append(idx)
                    current = winner
                else:
                    keep_current = False
                    break

            if keep_current:
                for idx in reversed(to_remove):
                    resolved.pop(idx)
                resolved.append(current)

        return sorted(resolved, key=self._sort_key)


def compare_ml_rules_hybrid(
    engine: Any,
    dataset_path: Path,
    thresholds: Optional[HybridThresholds] = None,
    max_docs: Optional[int] = None,
) -> Dict[str, Any]:
    """Compare Rules-only, ML-only, and Hybrid on a validation JSONL dataset (never test)."""
    from evaluation.metrics import score_predictions

    if "test" in dataset_path.name.lower() or "holdout" in dataset_path.name.lower():
        raise ValueError(
            f"Refusing to run threshold tuning/comparison on held-out/test file: {dataset_path.name}"
        )

    arbiter = HybridArbiter(thresholds=thresholds)
    canonical_docs: List[Dict[str, Any]] = []
    rules_by_doc: Dict[str, List[Dict[str, Any]]] = {}
    ml_by_doc: Dict[str, List[Dict[str, Any]]] = {}
    hybrid_by_doc: Dict[str, List[Dict[str, Any]]] = {}

    with dataset_path.open("r", encoding="utf-8") as f:
        for idx, line in enumerate(f):
            stripped = line.strip()
            if not stripped:
                continue
            doc = json.loads(stripped)
            doc_id = str(doc.get("id", f"doc_{idx}"))
            text = doc["text"]
            lang = engine.detect_language(text)

            raw_gold = doc.get("spans") if doc.get("spans") is not None else (doc.get("entities") or [])
            gold_spans: List[Dict[str, Any]] = []
            for s in raw_gold:
                grp, is_excl = map_raw_label(s["label"])
                if grp is not None and not is_excl:
                    gold_spans.append({"start": s["start"], "end": s["end"], "label": grp.value})
            canonical_docs.append({"id": doc_id, "text": text, "spans": gold_spans})

            rule_raw = engine._extract_rules(text, lang)
            model_raw = engine._extract_model(text, lang)

            r_resolved = arbiter.resolve(rule_raw, apply_thresholds=True, source_text=text)
            m_resolved = arbiter.resolve(model_raw, apply_thresholds=True, source_text=text)
            h_resolved = arbiter.resolve(rule_raw + model_raw, apply_thresholds=True, source_text=text)

            rules_by_doc[doc_id] = [
                {"start": x["start"], "end": x["end"], "label": x["canonical_group"], "score": x["score"]}
                for x in r_resolved
            ]
            ml_by_doc[doc_id] = [
                {"start": x["start"], "end": x["end"], "label": x["canonical_group"], "score": x["score"]}
                for x in m_resolved
            ]
            hybrid_by_doc[doc_id] = [
                {"start": x["start"], "end": x["end"], "label": x["canonical_group"], "score": x["score"]}
                for x in h_resolved
            ]
            if max_docs is not None and len(canonical_docs) >= max_docs:
                break

    label_list = [g.value for g in CanonicalGroup]
    return {
        "dataset": str(dataset_path),
        "num_docs": len(canonical_docs),
        "tuning_split": arbiter.thresholds.tuning_split,
        "rules_only": score_predictions(canonical_docs, rules_by_doc, label_list, required_labels=label_list),
        "ml_only": score_predictions(canonical_docs, ml_by_doc, label_list, required_labels=label_list),
        "hybrid": score_predictions(canonical_docs, hybrid_by_doc, label_list, required_labels=label_list),
    }
