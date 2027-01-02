"""Unit and integration tests for English Neural NER (Presidio + spaCy en_core_web_lg)."""

from __future__ import annotations

import importlib.util
import math
import re
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List
from unittest import mock

from app.contracts.pii_taxonomy import (
    ENGLISH_25_TO_CANONICAL,
    EXCLUDED_LABELS,
    CanonicalGroup,
    map_raw_label,
)
from app.ml_service.en_ner import (
    EN_NER_MODEL_ID,
    PRESIDIO_TO_RAW_LABEL,
    EnglishNeuralNerDetector,
    map_presidio_entity_type,
)
from app.ml_service.inference import PiiInferenceEngine
from config.model_registry import ModelRegistry

REPO_ROOT = Path(__file__).resolve().parent.parent
VALID_TEST_TOKEN = "test-ml-service-token-0123456789abcdef"

_REAL_EN_NER_AVAILABLE = (
    importlib.util.find_spec("presidio_analyzer") is not None
    and importlib.util.find_spec("en_core_web_lg") is not None
)
_FASTAPI_AVAILABLE = importlib.util.find_spec("fastapi") is not None


@dataclass
class _FakePresidioResult:
    entity_type: str
    start: int
    end: int
    score: float


class _FakePresidioAnalyzer:
    """Minimal Presidio AnalyzerEngine stub supporting call counting and concurrency checks."""

    def __init__(
        self,
        fn: Callable[[str, str], List[_FakePresidioResult]],
        delay_seconds: float = 0.0,
    ) -> None:
        self._fn = fn
        self._delay_seconds = delay_seconds
        self.call_count = 0
        self.active_calls = 0
        self.max_concurrent_calls = 0
        self._stats_lock = threading.Lock()

    def analyze(self, text: str, language: str = "en", **_kwargs: Any) -> List[_FakePresidioResult]:
        with self._stats_lock:
            self.call_count += 1
            self.active_calls += 1
            if self.active_calls > self.max_concurrent_calls:
                self.max_concurrent_calls = self.active_calls
        try:
            if self._delay_seconds > 0:
                time.sleep(self._delay_seconds)
            return self._fn(text, language)
        finally:
            with self._stats_lock:
                self.active_calls -= 1


@dataclass
class _FakeSpacyEnt:
    start_char: int
    end_char: int
    label_: str
    confidence: float = 1.0


class _FakeSpacyDoc:
    def __init__(self, ents: List[_FakeSpacyEnt]) -> None:
        self.ents = ents


class _SpyVnSpacyModel:
    """Spy callable standing in for spacy_vn_19_ner to verify language routing."""

    def __init__(self, fn: Callable[[str], List[_FakeSpacyEnt]] | None = None) -> None:
        self._fn = fn or (lambda _text: [])
        self.call_count = 0

    def __call__(self, text: str) -> _FakeSpacyDoc:
        self.call_count += 1
        return _FakeSpacyDoc(self._fn(text))


def _substring_results(
    text: str,
    specs: List[tuple[str, str, float]],
) -> List[_FakePresidioResult]:
    out: List[_FakePresidioResult] = []
    for needle, entity_type, score in specs:
        idx = text.find(needle)
        if idx != -1:
            out.append(_FakePresidioResult(entity_type=entity_type, start=idx, end=idx + len(needle), score=score))
    return out


class TestEnglishNeuralNerUnit(unittest.TestCase):
    """Unit tests for label mapping, excluded-label protection, routing, and thread safety."""

    def test_every_presidio_mapping_is_recognized_by_pii_taxonomy(self) -> None:
        """Every mapped target label in PRESIDIO_TO_RAW_LABEL must exist in pii_taxonomy."""
        for src_label, raw_label in PRESIDIO_TO_RAW_LABEL.items():
            group, is_excluded = map_raw_label(raw_label, strict=True)
            self.assertTrue(
                (group is not None and not is_excluded) or (group is None and is_excluded),
                f"Presidio label {src_label!r} -> {raw_label!r} must map cleanly in pii_taxonomy.",
            )

        # Spot-check canonical mappings
        self.assertEqual(map_presidio_entity_type("PERSON"), "PERSON")
        self.assertEqual(ENGLISH_25_TO_CANONICAL["PERSON"], CanonicalGroup.PERSON)
        self.assertEqual(map_presidio_entity_type("GPE"), "LOCATION")
        self.assertEqual(map_presidio_entity_type("LOCATION"), "LOCATION")
        self.assertEqual(ENGLISH_25_TO_CANONICAL["LOCATION"], CanonicalGroup.ADDRESS)
        self.assertEqual(map_presidio_entity_type("DATE_TIME"), "DATE_TIME")
        self.assertEqual(ENGLISH_25_TO_CANONICAL["DATE_TIME"], CanonicalGroup.DATE)
        self.assertEqual(map_presidio_entity_type("US_PASSPORT"), "US_PASSPORT")
        self.assertEqual(ENGLISH_25_TO_CANONICAL["US_PASSPORT"], CanonicalGroup.ID_NUMBER)
        self.assertEqual(map_presidio_entity_type("US_ITIN"), "US_ITIN")
        self.assertEqual(ENGLISH_25_TO_CANONICAL["US_ITIN"], CanonicalGroup.ID_NUMBER)

        # Spot-check excluded contextual labels
        for excl in ("ORGANIZATION", "ORG", "NRP", "NORP", "URL", "IP_ADDRESS", "FINANCIAL"):
            mapped = map_presidio_entity_type(excl)
            self.assertIsNotNone(mapped)
            self.assertIn(mapped, EXCLUDED_LABELS)

        # Unsupported entity types return None cleanly
        self.assertIsNone(map_presidio_entity_type("CRYPTO"))
        self.assertIsNone(map_presidio_entity_type("UNKNOWN_ENTITY"))
        self.assertIsNone(map_presidio_entity_type(""))

    def test_raw_score_preservation_and_bounds_sanitization(self) -> None:
        """Raw Presidio scores are preserved verbatim in [0.0, 1.0] and invalid spans dropped."""
        text = "John Smith lives in Seattle."
        fake_analyzer = _FakePresidioAnalyzer(
            lambda _t, _lang: [
                _FakePresidioResult("PERSON", 0, 10, 0.85),
                _FakePresidioResult("GPE", 20, 27, 0.72),
                _FakePresidioResult("LOCATION", -1, 5, 0.90),  # invalid negative start
                _FakePresidioResult("PERSON", 10, 10, 0.90),  # zero-length span
                _FakePresidioResult("PERSON", 0, 999, 0.90),  # out-of-bounds end
                _FakePresidioResult("PERSON", 0, 4, math.nan),  # NaN clamped to 0.0
                _FakePresidioResult("CRYPTO", 0, 4, 0.99),  # unknown entity dropped
            ]
        )
        detector = EnglishNeuralNerDetector(analyzer=fake_analyzer)
        self.assertTrue(detector.is_loaded)
        self.assertIsNone(detector.load_error)

        spans = detector.extract(text)
        self.assertEqual(len(spans), 3)
        self.assertEqual(
            spans[0],
            {"start": 0, "end": 10, "raw_label": "PERSON", "score": 0.85, "source": "model"},
        )
        self.assertEqual(
            spans[1],
            {"start": 20, "end": 27, "raw_label": "LOCATION", "score": 0.72, "source": "model"},
        )
        self.assertEqual(spans[2]["score"], 0.0)

    def test_excluded_labels_from_en_ner_filtered_before_dedup_never_shadow_pii(self) -> None:
        """Excluded ORG/NRP spans from EN neural NER must not shadow overlapping valid PII."""
        text = "Contact John Smith at Acme John Smith Labs (American)."
        john_start = text.index("John Smith")
        john_end = john_start + len("John Smith")
        org_start = text.index("Acme John Smith Labs")
        org_end = org_start + len("Acme John Smith Labs")
        inner_person_start = text.index("John Smith", org_start)
        inner_person_end = inner_person_start + len("John Smith")
        nrp_start = text.index("American")
        nrp_end = nrp_start + len("American")

        fake_analyzer = _FakePresidioAnalyzer(
            lambda _t, _lang: [
                # Wide ORGANIZATION span wrapping an inner PERSON span
                _FakePresidioResult("ORGANIZATION", org_start, org_end, 0.99),
                _FakePresidioResult("PERSON", inner_person_start, inner_person_end, 0.85),
                _FakePresidioResult("PERSON", john_start, john_end, 0.85),
                _FakePresidioResult("NRP", nrp_start, nrp_end, 0.95),
            ]
        )
        detector = EnglishNeuralNerDetector(analyzer=fake_analyzer)
        engine = PiiInferenceEngine(en_ner_detector=detector)
        engine._spacy_nlp = _SpyVnSpacyModel()

        entities = engine.predict(text, lang_hint="en")
        raw_labels = [e.raw_label for e in entities]
        self.assertNotIn("ORGANIZATION", raw_labels)
        self.assertNotIn("NRP", raw_labels)

        person_spans = [(e.start, e.end, e.text, e.score) for e in entities if e.canonical_group == "PERSON"]
        self.assertEqual(len(person_spans), 2)
        self.assertIn((john_start, john_end, "John Smith", 0.85), person_spans)
        self.assertIn((inner_person_start, inner_person_end, "John Smith", 0.85), person_spans)
        for ent in entities:
            self.assertIsNotNone(ent.attribution)
            self.assertFalse(ent.attribution["is_calibrated_probability"])

    def test_language_routing_vi_only_en_only_and_mixed(self) -> None:
        """Pure VI runs VN only; pure EN runs EN only; mixed runs both VN and EN."""
        vn_spy = _SpyVnSpacyModel(
            lambda t: [
                _FakeSpacyEnt(t.index("Nguyễn Văn An"), t.index("Nguyễn Văn An") + len("Nguyễn Văn An"), "GIVENNAME")
            ]
            if "Nguyễn Văn An" in t
            else []
        )
        en_spy = _FakePresidioAnalyzer(
            lambda t, _lang: _substring_results(
                t,
                [
                    ("John Smith", "PERSON", 0.85),
                    ("Seattle", "LOCATION", 0.85),
                ],
            )
        )
        detector = EnglishNeuralNerDetector(analyzer=en_spy)
        engine = PiiInferenceEngine(en_ner_detector=detector)
        engine._spacy_nlp = vn_spy

        self.assertTrue(engine.is_spacy_loaded)
        self.assertTrue(engine.is_en_ner_loaded)
        self.assertIn("spacy_vn_19_ner", engine.loaded_models)
        self.assertIn(EN_NER_MODEL_ID, engine.loaded_models)

        # 1. Pure VI -> VN model ONLY
        vi_text = "Khách hàng Nguyễn Văn An sinh sống tại Hà Nội."
        self.assertEqual(engine.detect_language(vi_text), "vi")
        vi_entities = engine.predict(vi_text, lang_hint="vi")
        self.assertEqual(vn_spy.call_count, 1)
        self.assertEqual(en_spy.call_count, 0)
        self.assertTrue(any(e.text == "Nguyễn Văn An" and e.canonical_group == "PERSON" for e in vi_entities))

        # 2. Pure EN -> EN neural NER ONLY (VN model must NEVER be called)
        en_text = "John Smith lives in Seattle and uses john.smith@example.com."
        self.assertEqual(engine.detect_language(en_text), "en")
        en_entities = engine.predict(en_text, lang_hint="en")
        self.assertEqual(vn_spy.call_count, 1)  # unchanged!
        self.assertEqual(en_spy.call_count, 1)
        en_by_text = {e.text: e.canonical_group for e in en_entities}
        self.assertEqual(en_by_text.get("John Smith"), "PERSON")
        self.assertEqual(en_by_text.get("Seattle"), "ADDRESS")
        self.assertEqual(en_by_text.get("john.smith@example.com"), "EMAIL")

        # 3. Mixed VI+EN -> BOTH VN model and EN neural NER run
        mixed_text = "Hợp đồng agreement giữa Nguyễn Văn An và John Smith tại Seattle."
        self.assertEqual(engine.detect_language(mixed_text), "mixed")
        mixed_entities = engine.predict(mixed_text, lang_hint="mixed")
        self.assertEqual(vn_spy.call_count, 2)
        self.assertEqual(en_spy.call_count, 2)
        mixed_by_text = {e.text: e.canonical_group for e in mixed_entities}
        self.assertEqual(mixed_by_text.get("Nguyễn Văn An"), "PERSON")
        self.assertEqual(mixed_by_text.get("John Smith"), "PERSON")
        self.assertEqual(mixed_by_text.get("Seattle"), "ADDRESS")

    def test_mixed_routing_suppresses_en_ner_hallucinations_on_accented_vietnamese_words(self) -> None:
        """In mixed VI+EN mode, English neural NER spans containing VI diacritics are dropped while VN model owns VI spans."""
        vn_spy = _SpyVnSpacyModel(
            lambda t: [
                _FakeSpacyEnt(
                    t.index("Nguyễn Văn An"),
                    t.index("Nguyễn Văn An") + len("Nguyễn Văn An"),
                    "GIVENNAME",
                )
            ]
            if "Nguyễn Văn An" in t
            else []
        )
        en_hallucinating_spy = _FakePresidioAnalyzer(
            lambda t, _lang: _substring_results(
                t,
                [
                    ("John Smith", "PERSON", 0.85),
                    ("Seattle", "LOCATION", 0.85),
                    ("Số", "PERSON", 0.85),
                    ("địa chỉ email", "PERSON", 0.85),
                    ("Biên", "LOCATION", 0.85),
                ],
            )
        )
        engine = PiiInferenceEngine(
            en_ner_detector=EnglishNeuralNerDetector(analyzer=en_hallucinating_spy)
        )
        engine._spacy_nlp = vn_spy

        mixed_doc = (
            "COMMERCIAL CONTRACT | Biên bản xác minh Nguyễn Văn An và John Smith tại Seattle. "
            "| chiếu: | Số giấy phép lái xe, địa chỉ email."
        )
        self.assertEqual(engine.detect_language(mixed_doc), "mixed")
        entities = engine.predict(mixed_doc, lang_hint="auto")
        by_text = {e.text: e.canonical_group for e in entities}

        self.assertEqual(by_text.get("Nguyễn Văn An"), "PERSON")
        self.assertEqual(by_text.get("John Smith"), "PERSON")
        self.assertEqual(by_text.get("Seattle"), "ADDRESS")
        self.assertNotIn("Số", by_text)
        self.assertNotIn("địa chỉ email", by_text)
        self.assertNotIn("Biên", by_text)

    def test_graceful_fallback_when_model_missing_with_zero_downloads(self) -> None:
        """Missing en_core_web_lg fails gracefully with is_loaded=False and zero runtime downloads."""
        detector = EnglishNeuralNerDetector(model_name="en_core_web_nonexistent_test_model")
        self.assertFalse(detector.is_loaded)
        self.assertIsNotNone(detector.load_error)
        self.assertEqual(detector.extract("John Smith in Seattle"), [])

        # Confirm zero runtime download calls even when spacy is present
        if importlib.util.find_spec("spacy") is not None:
            import spacy.cli

            with mock.patch.object(spacy.cli, "download") as download:
                offline_detector = EnglishNeuralNerDetector(model_name="en_core_web_missing_offline")
                self.assertFalse(offline_detector.is_loaded)
                self.assertIsNotNone(offline_detector.load_error)
            download.assert_not_called()

        # Engine with unloaded EN detector omits presidio_en_core_web_lg from loaded_models
        unloaded = EnglishNeuralNerDetector(auto_load=False)
        engine = PiiInferenceEngine(en_ner_detector=unloaded)
        self.assertFalse(engine.is_en_ner_loaded)
        self.assertNotIn(EN_NER_MODEL_ID, engine.loaded_models)
        self.assertEqual(engine._extract_model("John Smith in Seattle", lang="en"), [])

    def test_thread_safety_under_concurrent_en_and_mixed_requests(self) -> None:
        """Dedicated lock serializes concurrent EN/mixed calls and yields consistent spans."""
        spy_analyzer = _FakePresidioAnalyzer(
            lambda t, _lang: _substring_results(
                t,
                [
                    ("Alice Walker", "PERSON", 0.85),
                    ("Boston", "LOCATION", 0.85),
                ],
            ),
            delay_seconds=0.01,
        )
        vn_spy = _SpyVnSpacyModel(
            lambda t: [
                _FakeSpacyEnt(t.index("Trần Minh"), t.index("Trần Minh") + len("Trần Minh"), "GIVENNAME")
            ]
            if "Trần Minh" in t
            else []
        )
        detector = EnglishNeuralNerDetector(analyzer=spy_analyzer)
        engine = PiiInferenceEngine(en_ner_detector=detector)
        engine._spacy_nlp = vn_spy

        en_text = "Alice Walker moved to Boston. Email: alice@example.com."
        mixed_text = "Hợp đồng contract giữa Trần Minh và Alice Walker tại Boston."

        def run_worker(idx: int) -> List[tuple[int, int, str]]:
            if idx % 2 == 0:
                ents = engine.predict(en_text, lang_hint="en")
            else:
                ents = engine.predict(mixed_text, lang_hint="mixed")
            return [(e.start, e.end, e.canonical_group) for e in ents]

        with ThreadPoolExecutor(max_workers=8) as pool:
            outputs = list(pool.map(run_worker, range(12)))

        self.assertEqual(spy_analyzer.call_count, 12)
        self.assertEqual(spy_analyzer.max_concurrent_calls, 1)

        en_outputs = [outputs[i] for i in range(0, 12, 2)]
        mixed_outputs = [outputs[i] for i in range(1, 12, 2)]
        for res in en_outputs:
            self.assertEqual(res, en_outputs[0])
            self.assertIn("PERSON", {g for _, _, g in res})
            self.assertIn("ADDRESS", {g for _, _, g in res})
            self.assertIn("EMAIL", {g for _, _, g in res})
        for res in mixed_outputs:
            self.assertEqual(res, mixed_outputs[0])
            self.assertIn("PERSON", {g for _, _, g in res})
            self.assertIn("ADDRESS", {g for _, _, g in res})

    def test_sliding_window_edge_suppression_keeps_context_dependent_overlap_pii(self) -> None:
        """Sliding window drops only artificial-cut artifacts and keeps valid overlap PII."""
        text = "A" * 290 + " John Smith " + "B" * 290

        def _window_analyzer(chunk: str, _lang: str) -> List[_FakePresidioResult]:
            hits: List[_FakePresidioResult] = []
            # Simulate a spurious truncated edge detection at the very end of window 0
            # and a spurious split detection at the very start of window 1.
            if chunk.startswith("A" * 100):
                hits.append(_FakePresidioResult("PERSON", len(chunk) - 3, len(chunk), 0.85))
            if not chunk.startswith("A" * 100):
                hits.append(_FakePresidioResult("PERSON", 0, 5, 0.85))
            idx = chunk.find("John Smith")
            if idx != -1:
                hits.append(_FakePresidioResult("PERSON", idx, idx + len("John Smith"), 0.85))
            return hits

        detector = EnglishNeuralNerDetector(analyzer=_FakePresidioAnalyzer(_window_analyzer))
        engine = PiiInferenceEngine(max_chunk_chars=300, chunk_overlap=100, en_ner_detector=detector)
        engine._spacy_nlp = _SpyVnSpacyModel()

        entities = engine.predict(text, lang_hint="en")
        self.assertEqual([e.text for e in entities], ["John Smith"])
        self.assertEqual(entities[0].canonical_group, "PERSON")
        self.assertEqual(text[entities[0].start : entities[0].end], "John Smith")

        # Context-dependent rule spans inside overlap must NOT be dropped by windowing
        passport_text = (
            "Text. " * 215
            + "Passport number:"
            + " " * 94
            + "A12345678"
            + " More text." * 20
        )
        passport_engine = PiiInferenceEngine(
            max_chunk_chars=1500, chunk_overlap=200, en_ner_detector=detector
        )
        passport_engine._spacy_nlp = _SpyVnSpacyModel()
        passport_hits = [
            (e.text, e.raw_label) for e in passport_engine.predict(passport_text, lang_hint="en")
        ]
        self.assertIn(("A12345678", "US_PASSPORT"), passport_hits)

        dl_text = "Text. " * 41 + "driver's license number: A1234567" + " More text." * 5
        dl_engine = PiiInferenceEngine(
            max_chunk_chars=300, chunk_overlap=50, en_ner_detector=detector
        )
        dl_engine._spacy_nlp = _SpyVnSpacyModel()
        dl_hits = [(e.text, e.raw_label) for e in dl_engine.predict(dl_text, lang_hint="en")]
        self.assertIn(("A1234567", "US_DRIVER_LICENSE"), dl_hits)

        # Complete PII separated from artificial cut only by punctuation/whitespace must survive
        punct_edge_text = "Text. " * 12 + "Passport number: A12345678." + " More text." * 5
        punct_engine = PiiInferenceEngine(
            max_chunk_chars=100, chunk_overlap=20, en_ner_detector=detector
        )
        punct_engine._spacy_nlp = _SpyVnSpacyModel()
        punct_hits = [
            (e.text, e.raw_label) for e in punct_engine.predict(punct_edge_text, lang_hint="en")
        ]
        self.assertIn(("A12345678", "US_PASSPORT"), punct_hits)

        ws_edge_text = (
            "Text. " * 215
            + "Passport number:"
            + " " * 184
            + "A12345678"
            + " More text." * 20
        )
        ws_hits = [
            (e.text, e.raw_label) for e in passport_engine.predict(ws_edge_text, lang_hint="en")
        ]
        self.assertIn(("A12345678", "US_PASSPORT"), ws_hits)

        # Complete rule match ending EXACTLY at an artificial cut with a valid token boundary
        exact_cut_100 = "Text. " * 12 + "Passport number:   A12345678." + " More text." * 5
        exact_100_hits = [
            (e.text, e.raw_label) for e in punct_engine.predict(exact_cut_100, lang_hint="en")
        ]
        self.assertIn(("A12345678", "US_PASSPORT"), exact_100_hits)

        exact_cut_1500 = (
            "Text. " * 215
            + "Passport number:"
            + " " * 185
            + "A12345678"
            + " More text." * 20
        )
        exact_1500_hits = [
            (e.text, e.raw_label) for e in passport_engine.predict(exact_cut_1500, lang_hint="en")
        ]
        self.assertIn(("A12345678", "US_PASSPORT"), exact_1500_hits)

        # Rule match crossing the artificial cut by 1 char must still be detected completely
        cross_cut_100 = "Text. " * 12 + "Passport number:    A12345678." + " More text." * 5
        cross_100_hits = [
            (e.text, e.raw_label) for e in punct_engine.predict(cross_cut_100, lang_hint="en")
        ]
        self.assertIn(("A12345678", "US_PASSPORT"), cross_100_hits)

        cross_cut_1500 = (
            "Text. " * 215
            + "Passport number:"
            + " " * 186
            + "A12345678"
            + " More text." * 20
        )
        cross_1500_hits = [
            (e.text, e.raw_label) for e in passport_engine.predict(cross_cut_1500, lang_hint="en")
        ]
        self.assertIn(("A12345678", "US_PASSPORT"), cross_1500_hits)

        # Underscore suffix right across cut must NOT emit a false US_PASSPORT match
        underscore_100 = "Text. " * 12 + "Passport number:   A12345678_suffix." + " More text." * 5
        underscore_100_hits = [
            (e.text, e.raw_label) for e in punct_engine.predict(underscore_100, lang_hint="en")
        ]
        self.assertNotIn(("A12345678", "US_PASSPORT"), underscore_100_hits)

        underscore_1500 = (
            "Text. " * 215
            + "Passport number:"
            + " " * 185
            + "A12345678_suffix"
            + " More text." * 20
        )
        underscore_1500_hits = [
            (e.text, e.raw_label) for e in passport_engine.predict(underscore_1500, lang_hint="en")
        ]
        self.assertNotIn(("A12345678", "US_PASSPORT"), underscore_1500_hits)

        # Neural entity spanning the exact overlap [80, 100) confirmed by BOTH adjacent windows
        overlap_span_text = "A" * 70 + "I met     " + "Elizabeth Montgomery" + " in town today. " * 5
        self.assertEqual(overlap_span_text[80:100], "Elizabeth Montgomery")

        def _exact_overlap_analyzer(chunk: str, _lang: str) -> List[_FakePresidioResult]:
            idx = chunk.find("Elizabeth Montgomery")
            if idx != -1:
                return [_FakePresidioResult("PERSON", idx, idx + len("Elizabeth Montgomery"), 0.85)]
            return []

        ov_detector = EnglishNeuralNerDetector(
            analyzer=_FakePresidioAnalyzer(_exact_overlap_analyzer)
        )
        ov_engine = PiiInferenceEngine(
            max_chunk_chars=100, chunk_overlap=20, en_ner_detector=ov_detector
        )
        ov_engine._spacy_nlp = _SpyVnSpacyModel()
        ov_hits = [(e.text, e.start, e.end) for e in ov_engine.predict(overlap_span_text, lang_hint="en")]
        self.assertIn(("Elizabeth Montgomery", 80, 100), ov_hits)

        # Non-adjacent window confirmations (window 0 & window 2, missing window 1) must NOT keep edge artifact
        nonadj_text = "A" * 80 + "EdgeFakeNameHere1234" + "B" * 80
        nonadj_calls = {"n": 0}

        def _nonadj_analyzer(chunk: str, _lang: str) -> List[_FakePresidioResult]:
            idx = nonadj_calls["n"]
            nonadj_calls["n"] += 1
            pos = chunk.find("EdgeFakeNameHere1234")
            if pos != -1 and idx in (0, 2):
                return [_FakePresidioResult("PERSON", pos, pos + len("EdgeFakeNameHere1234"), 0.85)]
            return []

        nonadj_detector = EnglishNeuralNerDetector(
            analyzer=_FakePresidioAnalyzer(_nonadj_analyzer)
        )
        nonadj_engine = PiiInferenceEngine(
            max_chunk_chars=100, chunk_overlap=60, en_ner_detector=nonadj_detector
        )
        nonadj_engine._spacy_nlp = _SpyVnSpacyModel()
        self.assertEqual(nonadj_engine.predict(nonadj_text, lang_hint="en"), [])

        # ReDoS performance regression: blank CCCD/tax/Passport/acct fields with 4,000 spaces stay linear-time
        import time

        perf_engine = PiiInferenceEngine(
            max_chunk_chars=1500,
            chunk_overlap=200,
            en_ner_detector=EnglishNeuralNerDetector(auto_load=False),
        )
        perf_engine._spacy_nlp = _SpyVnSpacyModel()
        blank_cccd = "Số CCCD" + " " * 4000 + "không có dữ liệu."
        blank_tax = "tax" + " " * 4000 + "không có dữ liệu."
        blank_passport = "Passport number" + " " * 4000 + "none provided."
        blank_acct = "acct" + " " * 4000 + "none provided."
        t0 = time.perf_counter()
        self.assertEqual(perf_engine.predict(blank_cccd, lang_hint="vi"), [])
        self.assertEqual(perf_engine.predict(blank_tax, lang_hint="vi"), [])
        self.assertEqual(perf_engine.predict(blank_passport, lang_hint="en"), [])
        self.assertEqual(perf_engine.predict(blank_acct, lang_hint="en"), [])
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.5, f"Contextual rule regex backtracked excessively: {elapsed:.3f}s")


@unittest.skipUnless(_FASTAPI_AVAILABLE, "fastapi is not installed in this environment")
class TestEnglishNeuralNerServing(unittest.TestCase):
    """HTTP /ready and POST /v1/detect tests with injected and real EN neural NER."""

    def _auth_headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {VALID_TEST_TOKEN}"}

    def test_bilingual_detect_endpoint_with_injected_en_ner(self) -> None:
        """POST /v1/detect handles VI, EN, and mixed blocks with offset-only spans."""
        from fastapi.testclient import TestClient

        from app.contracts.ml_service import DetectResponse, ReadyResponse
        from app.ml_service.main import create_app
        from config.system_config import SystemConfig

        fake_en = _FakePresidioAnalyzer(
            lambda t, _lang: _substring_results(
                t,
                [
                    ("John Smith", "PERSON", 0.85),
                    ("Seattle", "LOCATION", 0.85),
                    ("Acme Corp", "ORGANIZATION", 0.95),
                    ("American", "NRP", 0.90),
                ],
            )
        )
        detector = EnglishNeuralNerDetector(analyzer=fake_en)
        engine = PiiInferenceEngine(model_version="1.0.0", en_ner_detector=detector)
        if not engine.is_spacy_loaded:
            engine._spacy_nlp = _SpyVnSpacyModel(
                lambda t: [
                    _FakeSpacyEnt(t.index("Nguyễn Văn An"), t.index("Nguyễn Văn An") + len("Nguyễn Văn An"), "GIVENNAME")
                ]
                if "Nguyễn Văn An" in t
                else []
            )

        cfg = SystemConfig(
            app_env="development",
            ml_service_token=VALID_TEST_TOKEN,
            allow_rule_only_fallback=False,
        )
        app = create_app(config=cfg, engine_factory=lambda _c: engine)

        vn_text = "Ông Nguyễn Văn An có số CCCD 079095001234 và điện thoại 0912 345 678."
        en_text = "John Smith works at Acme Corp in Seattle (American). Email: john.smith@example.com."
        mixed_text = (
            "Ông Nguyễn Văn An (CCCD 079095001234) signed an agreement "
            "with John Smith in Seattle."
        )
        blocks_by_id = {"vi-1": vn_text, "en-1": en_text, "mix-1": mixed_text}

        with TestClient(app) as client:
            ready_resp = client.get("/ready")
            self.assertEqual(ready_resp.status_code, 200)
            ready = ReadyResponse.model_validate(ready_resp.json())
            self.assertTrue(ready.ready)
            self.assertFalse(ready.degraded)
            self.assertIn("spacy_vn_19_ner", ready.loaded_models)
            self.assertIn(EN_NER_MODEL_ID, ready.loaded_models)
            self.assertTrue(ready.model_version.startswith("spacy_vn_19_ner:"))

            detect_resp = client.post(
                "/v1/detect",
                headers=self._auth_headers(),
                json={
                    "request_id": "req-en-ner-bilingual-01",
                    "blocks": [
                        {"block_id": "vi-1", "text": vn_text, "lang_hint": "auto"},
                        {"block_id": "en-1", "text": en_text, "lang_hint": "auto"},
                        {"block_id": "mix-1", "text": mixed_text, "lang_hint": "auto"},
                    ],
                },
            )
            self.assertEqual(detect_resp.status_code, 200)
            raw = detect_resp.json()
            parsed = DetectResponse.model_validate(raw)
            self.assertFalse(parsed.degraded)
            self.assertTrue(parsed.model_version.startswith("spacy_vn_19_ner:"))

            for raw_block in raw["results"]:
                src = blocks_by_id[raw_block["block_id"]]
                for raw_span in raw_block["spans"]:
                    self.assertNotIn("text", raw_span)
                    self.assertGreaterEqual(raw_span["start"], 0)
                    self.assertLess(raw_span["start"], raw_span["end"])
                    self.assertLessEqual(raw_span["end"], len(src))

            by_id = {r.block_id: r for r in parsed.results}

            # EN block: PERSON + ADDRESS from EN neural NER, EMAIL from rules, ORG/NRP filtered
            en_res = by_id["en-1"]
            self.assertEqual(en_res.detected_lang, "en")
            en_slices = {en_text[s.start : s.end]: s.canonical_group for s in en_res.spans}
            self.assertEqual(en_slices.get("John Smith"), "PERSON")
            self.assertEqual(en_slices.get("Seattle"), "ADDRESS")
            self.assertEqual(en_slices.get("john.smith@example.com"), "EMAIL")
            self.assertNotIn("Acme Corp", en_slices)
            self.assertNotIn("American", en_slices)

            # Mixed block: both VN and EN entities detected
            mix_res = by_id["mix-1"]
            self.assertEqual(mix_res.detected_lang, "mixed")
            mix_slices = {mixed_text[s.start : s.end]: s.canonical_group for s in mix_res.spans}
            self.assertEqual(mix_slices.get("John Smith"), "PERSON")
            self.assertEqual(mix_slices.get("Seattle"), "ADDRESS")
            self.assertTrue(any("Nguyễn" in k and v == "PERSON" for k, v in mix_slices.items()))

    def test_ready_backward_compatible_when_en_ner_unloaded(self) -> None:
        """Without EN neural NER installed, /ready remains ready=True, degraded=False if VN model loaded."""
        from fastapi.testclient import TestClient

        from app.contracts.ml_service import ReadyResponse
        from app.ml_service.main import create_app
        from config.system_config import SystemConfig

        engine = PiiInferenceEngine(
            model_version="1.0.0",
            en_ner_detector=EnglishNeuralNerDetector(auto_load=False),
        )
        if not engine.is_spacy_loaded:
            engine._spacy_nlp = _SpyVnSpacyModel()

        cfg = SystemConfig(
            app_env="development",
            ml_service_token=VALID_TEST_TOKEN,
            allow_rule_only_fallback=False,
        )
        app = create_app(config=cfg, engine_factory=lambda _c: engine)
        with TestClient(app) as client:
            resp = client.get("/ready")
            self.assertEqual(resp.status_code, 200)
            ready = ReadyResponse.model_validate(resp.json())
            self.assertTrue(ready.ready)
            self.assertFalse(ready.degraded)
            self.assertIn("spacy_vn_19_ner", ready.loaded_models)
            self.assertNotIn(EN_NER_MODEL_ID, ready.loaded_models)
            self.assertTrue(ready.model_version.startswith("spacy_vn_19_ner:"))

    def test_rule_only_fallback_disables_en_neural_ner_completely(self) -> None:
        """Under ALLOW_RULE_ONLY_FALLBACK=true with missing VN checkpoint, rules_only runs zero neural models."""
        from fastapi.testclient import TestClient

        from app.contracts.ml_service import DetectResponse, ReadyResponse
        from app.ml_service.main import create_app
        from config.system_config import SystemConfig

        fake_en = _FakePresidioAnalyzer(
            lambda t, _lang: _substring_results(
                t,
                [
                    ("John Smith", "PERSON", 0.85),
                    ("Seattle", "LOCATION", 0.85),
                ],
            )
        )
        en_text = "John Smith lives in Seattle. Email: john.smith@example.com."

        with tempfile.TemporaryDirectory() as empty_root:
            cfg = SystemConfig(
                app_env="development",
                ml_service_token=VALID_TEST_TOKEN,
                allow_rule_only_fallback=True,
            )
            app = create_app(
                config=cfg,
                engine_factory=lambda c: PiiInferenceEngine(
                    model_version=c.default_ner_version,
                    repo_root=empty_root,
                    en_ner_detector=EnglishNeuralNerDetector(analyzer=fake_en),
                ),
            )
            with TestClient(app) as client:
                ready_resp = client.get("/ready")
                self.assertEqual(ready_resp.status_code, 200)
                ready = ReadyResponse.model_validate(ready_resp.json())
                self.assertTrue(ready.ready)
                self.assertTrue(ready.degraded)
                self.assertEqual(ready.model_version, "rules_only:1.0.0")
                self.assertNotIn("spacy_vn_19_ner", ready.loaded_models)
                self.assertNotIn(EN_NER_MODEL_ID, ready.loaded_models)

                detect_resp = client.post(
                    "/v1/detect",
                    headers=self._auth_headers(),
                    json={
                        "request_id": "req-rules-only-en-01",
                        "blocks": [{"block_id": "en-1", "text": en_text, "lang_hint": "en"}],
                    },
                )
                self.assertEqual(detect_resp.status_code, 200)
                parsed = DetectResponse.model_validate(detect_resp.json())
                self.assertTrue(parsed.degraded)
                self.assertEqual(parsed.model_version, "rules_only:1.0.0")

                spans = parsed.results[0].spans
                self.assertTrue(all(s.source != "model" for s in spans))
                self.assertEqual(fake_en.call_count, 0)
                slices = {en_text[s.start : s.end]: s.canonical_group for s in spans}
                self.assertEqual(slices.get("john.smith@example.com"), "EMAIL")
                self.assertNotIn("John Smith", slices)
                self.assertNotIn("Seattle", slices)

    @unittest.skipUnless(
        _REAL_EN_NER_AVAILABLE,
        "presidio_analyzer and en_core_web_lg are not installed in this environment",
    )
    def test_real_presidio_en_core_web_lg_end_to_end_and_concurrency(self) -> None:
        """Real Presidio + en_core_web_lg detects English PERSON/LOCATION via locked registry & HTTP API."""
        from fastapi.testclient import TestClient

        from app.contracts.ml_service import DetectResponse, ReadyResponse
        from app.ml_service.main import create_app
        from config.system_config import SystemConfig

        detector = EnglishNeuralNerDetector()
        self.assertTrue(detector.is_loaded, f"Expected real EN NER to load, got error: {detector.load_error}")
        self.assertIsNone(detector.load_error)
        # Strictly locked RecognizerRegistry: only SpacyRecognizer (no colliding regex recognizers)
        self.assertEqual(detector.active_recognizers, ["SpacyRecognizer"])

        en_text = (
            "Sarah Johnson lives in Seattle and can be reached at "
            "sarah.johnson@example.com or +1-202-555-0199."
        )
        raw_en_spans = detector.extract(en_text)
        raw_by_text = {en_text[s["start"] : s["end"]]: s for s in raw_en_spans}
        self.assertIn("Sarah Johnson", raw_by_text)
        self.assertEqual(raw_by_text["Sarah Johnson"]["raw_label"], "PERSON")
        self.assertEqual(raw_by_text["Sarah Johnson"]["source"], "model")
        self.assertGreater(raw_by_text["Sarah Johnson"]["score"], 0.0)
        self.assertLessEqual(raw_by_text["Sarah Johnson"]["score"], 1.0)
        self.assertIn("Seattle", raw_by_text)
        self.assertEqual(raw_by_text["Seattle"]["raw_label"], "LOCATION")

        engine = PiiInferenceEngine(model_version="1.0.0", en_ner_detector=detector)
        if not engine.is_spacy_loaded:
            engine._spacy_nlp = _SpyVnSpacyModel()

        cfg = SystemConfig(
            app_env="development",
            ml_service_token=VALID_TEST_TOKEN,
            ml_max_concurrency=2,
            allow_rule_only_fallback=False,
        )
        app = create_app(config=cfg, engine_factory=lambda _c: engine)
        vn_text = "Khách hàng Nguyễn Văn An, CCCD 079095001234, thư điện tử an.nguyen@example.vn."

        with TestClient(app) as client:
            ready = ReadyResponse.model_validate(client.get("/ready").json())
            self.assertIn(EN_NER_MODEL_ID, ready.loaded_models)

            def call_detect(idx: int) -> DetectResponse:
                resp = client.post(
                    "/v1/detect",
                    headers=self._auth_headers(),
                    json={
                        "request_id": f"req-real-en-{idx}",
                        "blocks": [
                            {"block_id": "en-1", "text": en_text, "lang_hint": "auto"},
                            {"block_id": "vn-1", "text": vn_text, "lang_hint": "auto"},
                        ],
                    },
                )
                self.assertEqual(resp.status_code, 200)
                raw_json = resp.json()
                for blk in raw_json["results"]:
                    for sp in blk["spans"]:
                        self.assertNotIn("text", sp)
                return DetectResponse.model_validate(raw_json)

            with ThreadPoolExecutor(max_workers=4) as pool:
                responses = list(pool.map(call_detect, range(4)))

            for parsed in responses:
                by_id = {r.block_id: r for r in parsed.results}
                en_map = {en_text[s.start : s.end]: s.canonical_group for s in by_id["en-1"].spans}
                self.assertEqual(en_map.get("Sarah Johnson"), "PERSON")
                self.assertEqual(en_map.get("Seattle"), "ADDRESS")
                self.assertEqual(en_map.get("sarah.johnson@example.com"), "EMAIL")
                self.assertEqual(en_map.get("+1-202-555-0199"), "PHONE")

    @unittest.skipUnless(
        _REAL_EN_NER_AVAILABLE,
        "presidio_analyzer and en_core_web_lg are not installed in this environment",
    )
    def test_real_en_ner_maps_fac_street_addresses_and_avoids_window_boundary_fps(self) -> None:
        """Real en_core_web_lg maps FAC street addresses to LOCATION/ADDRESS and avoids chunk-edge FPs."""
        detector = EnglishNeuralNerDetector()
        self.assertTrue(detector.is_loaded, f"Expected real EN NER to load, got error: {detector.load_error}")

        # 1. FAC -> LOCATION (ADDRESS) street address regression
        street_cases = [
            ("Sherlock Holmes lives at 221B Baker Street in London.", "221B Baker Street"),
            ("The office is located at 10 Downing Street.", "10 Downing Street"),
            ("Please deliver the parcel to Main Street tomorrow.", "Main Street"),
        ]
        engine = PiiInferenceEngine(model_version="1.0.0", en_ner_detector=detector)
        for text, expected_street in street_cases:
            raw_spans = detector.extract(text)
            raw_streets = [
                text[s["start"] : s["end"]]
                for s in raw_spans
                if s["raw_label"] == "LOCATION"
            ]
            self.assertIn(expected_street, raw_streets, f"Expected FAC '{expected_street}' mapped to LOCATION")

            entities = engine.predict(text, lang_hint="en")
            address_texts = [e.text for e in entities if e.canonical_group == "ADDRESS"]
            self.assertIn(expected_street, address_texts)

        # 2. Sliding-window chunk-boundary regression (exact Codex repro)
        repro_text = (
            "Text. " * 215
            + "Johnson & Johnson is based in New Jersey."
            + " More text." * 20
        )
        windowed_engine = PiiInferenceEngine(
            model_version="1.0.0",
            max_chunk_chars=1500,
            chunk_overlap=200,
            en_ner_detector=detector,
        )
        full_doc_engine = PiiInferenceEngine(
            model_version="1.0.0",
            max_chunk_chars=len(repro_text) + 100,
            chunk_overlap=200,
            en_ner_detector=detector,
        )
        windowed = [(e.text, e.canonical_group) for e in windowed_engine.predict(repro_text, lang_hint="en")]
        full_doc = [(e.text, e.canonical_group) for e in full_doc_engine.predict(repro_text, lang_hint="en")]
        self.assertEqual(windowed, full_doc)
        self.assertIn(("New Jersey", "ADDRESS"), windowed)
        self.assertNotIn(("Johnson", "PERSON"), windowed)
        self.assertNotIn(("Mor", "PERSON"), windowed)

        # 3. Context-dependent overlap recall regressions (no false negatives across windows)
        recall_cases = [
            (
                1500,
                200,
                "Text. " * 215 + "Passport number:" + " " * 94 + "A12345678" + " More text." * 20,
                ("A12345678", "US_PASSPORT"),
            ),
            (
                300,
                50,
                "Text. " * 41 + "driver's license number: A1234567" + " More text." * 5,
                ("A1234567", "US_DRIVER_LICENSE"),
            ),
            (
                100,
                20,
                "Text. " * 13 + "I spoke to Grace." + " More text." * 5,
                ("Grace", "PERSON"),
            ),
            (
                100,
                20,
                "Text. " * 12 + "Passport number: A12345678." + " More text." * 5,
                ("A12345678", "US_PASSPORT"),
            ),
            (
                1500,
                200,
                "Text. " * 215 + "Passport number:" + " " * 184 + "A12345678" + " More text." * 20,
                ("A12345678", "US_PASSPORT"),
            ),
            (
                100,
                20,
                "Text. " * 12 + "Passport number:   A12345678." + " More text." * 5,
                ("A12345678", "US_PASSPORT"),
            ),
            (
                1500,
                200,
                "Text. " * 215 + "Passport number:" + " " * 185 + "A12345678" + " More text." * 20,
                ("A12345678", "US_PASSPORT"),
            ),
            (
                100,
                20,
                "Text. " * 12 + "Passport number:    A12345678." + " More text." * 5,
                ("A12345678", "US_PASSPORT"),
            ),
            (
                1500,
                200,
                "Text. " * 215 + "Passport number:" + " " * 186 + "A12345678" + " More text." * 20,
                ("A12345678", "US_PASSPORT"),
            ),
        ]
        for max_chars, overlap, case_text, expected in recall_cases:
            win_eng = PiiInferenceEngine(
                model_version="1.0.0",
                max_chunk_chars=max_chars,
                chunk_overlap=overlap,
                en_ner_detector=detector,
            )
            hits = [(e.text, e.raw_label) for e in win_eng.predict(case_text, lang_hint="en")]
            self.assertIn(expected, hits, f"Windowed ({max_chars}/{overlap}) dropped {expected}; got {hits}")

        # 4. Underscore suffix across cut must NOT emit false passport matches
        for max_chars, overlap, neg_text in [
            (100, 20, "Text. " * 12 + "Passport number:   A12345678_suffix." + " More text." * 5),
            (
                1500,
                200,
                "Text. " * 215 + "Passport number:" + " " * 185 + "A12345678_suffix" + " More text." * 20,
            ),
        ]:
            win_eng = PiiInferenceEngine(
                model_version="1.0.0",
                max_chunk_chars=max_chars,
                chunk_overlap=overlap,
                en_ner_detector=detector,
            )
            hits = [(e.text, e.raw_label) for e in win_eng.predict(neg_text, lang_hint="en")]
            self.assertNotIn(("A12345678", "US_PASSPORT"), hits)

        # 5. Real-model neural entity spanning the exact overlap [80, 100) survives via dual-window agreement
        exact_overlap_real = (
            "Text. " * 11
            + "We called     "
            + "Elizabeth Montgomery"
            + " yesterday in Seattle." * 2
        )
        self.assertEqual(exact_overlap_real[80:100], "Elizabeth Montgomery")
        ov_real_eng = PiiInferenceEngine(
            model_version="1.0.0",
            max_chunk_chars=100,
            chunk_overlap=20,
            en_ner_detector=detector,
        )
        ov_real_hits = [
            (e.text, e.start, e.end, e.raw_label)
            for e in ov_real_eng.predict(exact_overlap_real, lang_hint="en")
        ]
        self.assertIn(("Elizabeth Montgomery", 80, 100, "PERSON"), ov_real_hits)


class TestPackagingAndRegistryWiring(unittest.TestCase):
    """Verify models.json registry entry, requirements-ml.txt pinning, and Dockerfile ml-service wiring."""

    def test_models_json_registers_presidio_en_core_web_lg_and_passes_verification(self) -> None:
        registry = ModelRegistry(repo_root=REPO_ROOT)
        self.assertEqual(registry.registry_version, "1.0.0")

        meta = registry.get_model(EN_NER_MODEL_ID, "3.8.0")
        self.assertEqual(meta.id, "presidio_en_core_web_lg")
        self.assertEqual(meta.version, "3.8.0")
        self.assertEqual(meta.type, "ner")
        self.assertEqual(meta.framework, "presidio-spacy")
        self.assertEqual(meta.language, "en")
        self.assertEqual(meta.path, "app/ml_service/en_ner.py")
        self.assertEqual(meta.label_space, "checkpoints/en_gravitee_25_label_space.json")
        self.assertEqual(meta.label_count, 25)
        self.assertTrue(meta.description)

        status = registry.verify_checkpoints()
        self.assertIn("presidio_en_core_web_lg:3.8.0", status)
        self.assertTrue(status["presidio_en_core_web_lg:3.8.0"])

        labels = registry.load_label_space(EN_NER_MODEL_ID, "3.8.0")
        self.assertEqual(len(labels), 25)
        self.assertIn("PERSON", labels)
        self.assertIn("LOCATION", labels)

    def test_requirements_ml_pins_presidio_and_en_core_web_lg_wheel(self) -> None:
        req_file = REPO_ROOT / "requirements-ml.txt"
        self.assertTrue(req_file.is_file(), "requirements-ml.txt must exist")
        content = req_file.read_text(encoding="utf-8")
        self.assertIn("presidio-analyzer>=2.2.355,<3.0.0", content)
        self.assertIn(
            "https://github.com/explosion/spacy-models/releases/download/"
            "en_core_web_lg-3.8.0/en_core_web_lg-3.8.0-py3-none-any.whl",
            content,
        )

    def test_dockerfile_bakes_requirements_ml_into_ml_service_stage_only(self) -> None:
        dockerfile = (REPO_ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")

        stage_pattern = re.compile(r"^FROM\s+.+\s+AS\s+(\S+)\s*$", re.MULTILINE)
        matches = list(stage_pattern.finditer(dockerfile))
        stages: Dict[str, str] = {}
        for i, match in enumerate(matches):
            name = match.group(1)
            start = match.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(dockerfile)
            stages[name] = dockerfile[start:end]

        self.assertIn("api", stages)
        self.assertIn("worker", stages)
        self.assertIn("ml-service", stages)

        # api and worker must remain slim and never install requirements-ml.txt
        self.assertNotIn("requirements-ml.txt", stages["api"])
        self.assertNotIn("requirements-ml.txt", stages["worker"])

        # ml-service must install requirements-ml.txt BEFORE switching to USER appuser
        ml_stage = stages["ml-service"]
        self.assertIn("requirements-ml.txt", ml_stage)
        self.assertIn("pip install --no-cache-dir -r", ml_stage)
        install_pos = ml_stage.index("requirements-ml.txt")
        user_pos = ml_stage.index("USER appuser")
        self.assertLess(install_pos, user_pos)


if __name__ == "__main__":
    unittest.main()
