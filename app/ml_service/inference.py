"""PII Inference Engine for Bilingual Detection (ML-03).

Production hardening:
- Uses clean rules from app.ml_service.rules (no benchmark shortcuts)
- Dispatches neural models strictly by language:
  * 'vi': spacy_vn_19_ner only
  * 'en': English neural NER (Presidio + en_core_web_lg) only
  * 'mixed': both spacy_vn_19_ner and English neural NER
- Excluded labels are filtered BEFORE deduplication to prevent shadowing of valid PII
- Proper chunk overlap validation and boundary-safe sliding window deduplication
- Explicit logging instead of silent exception swallowing
"""

from __future__ import annotations

import logging
import re
import threading
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.ml_service.en_ner import EN_NER_MODEL_ID, EnglishNeuralNerDetector
from app.ml_service.hybrid import HybridArbiter, HybridThresholds
from app.ml_service.rules.en_rules import extract_en_production_rules
from app.ml_service.rules.vn_rules import extract_vn_production_rules

logger = logging.getLogger(__name__)

# Serialize spaCy + pyvi (sklearn_crfsuite.Tagger) inference calls across threads
# because pyvi reuses a single process-global mutable CRF tagger instance.
_SPACY_INFERENCE_LOCK = threading.Lock()

# Detect Vietnamese diacritics
VI_DIACRITICS_REGEX = re.compile(
    r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđĐ]",
    re.IGNORECASE,
)


@dataclass
class DetectedEntitySpan:
    """A detected PII entity span."""
    entity_id: str
    start: int
    end: int
    text: str
    raw_label: str
    canonical_group: str
    score: float
    source: str
    model_version: str
    attribution: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class PiiInferenceEngine:
    """Production-grade engine for running bilingual PII inference on normalized text."""

    def __init__(
        self,
        model_version: str = "1.0.0",
        repo_root: Optional[Path | str] = None,
        max_chunk_chars: int = 1500,
        chunk_overlap: int = 200,
        thresholds: Optional[HybridThresholds] = None,
        checkpoints_dir: Optional[Path | str] = None,
        en_ner_detector: Optional[EnglishNeuralNerDetector] = None,
    ) -> None:
        if chunk_overlap <= 0 or chunk_overlap >= max_chunk_chars:
            raise ValueError(
                f"chunk_overlap ({chunk_overlap}) must be > 0 and strictly < max_chunk_chars ({max_chunk_chars})."
            )

        if repo_root is None:
            self.repo_root = Path(__file__).resolve().parent.parent.parent
        else:
            self.repo_root = Path(repo_root)

        if checkpoints_dir is None:
            self.checkpoints_dir = self.repo_root / "checkpoints"
        else:
            ckpt_root = Path(checkpoints_dir)
            self.checkpoints_dir = (
                ckpt_root if ckpt_root.is_absolute() else (self.repo_root / ckpt_root)
            )

        self.model_version = model_version
        self.max_chunk_chars = max_chunk_chars
        self.chunk_overlap = chunk_overlap
        self.arbiter = HybridArbiter(thresholds=thresholds)
        self._spacy_nlp = None
        self._spacy_lock = _SPACY_INFERENCE_LOCK
        self._model_load_error: Optional[str] = None
        self._try_load_spacy_model()
        self._en_ner: EnglishNeuralNerDetector = (
            en_ner_detector
            if en_ner_detector is not None
            else EnglishNeuralNerDetector()
        )

    def _try_load_spacy_model(self) -> None:
        """Attempt to load the Vietnamese spaCy model from checkpoints."""
        ckpt_path = self.checkpoints_dir / "spacy_vn_19_ner"
        if not ckpt_path.is_dir():
            self._model_load_error = "Checkpoint directory 'spacy_vn_19_ner' not found."
            logger.warning(
                "Checkpoint directory 'spacy_vn_19_ner' not found at %s; running in rule-based mode.",
                ckpt_path,
            )
            return

        try:
            import spacy
        except ImportError:
            self._model_load_error = "spaCy package is not installed."
            logger.info("spaCy package not installed; running in rule-based mode.")
            return

        try:
            self._spacy_nlp = spacy.load(str(ckpt_path))
            self._model_load_error = None
            logger.info("Successfully loaded spacy_vn_19_ner model from %s", ckpt_path)
        except ImportError as e:
            self._model_load_error = f"Missing dependency for spacy_vn_19_ner: {type(e).__name__}"
            logger.warning("Could not load spacy_vn_19_ner from %s: %s", ckpt_path, e)
        except Exception as e:
            self._model_load_error = f"Failed to load spacy_vn_19_ner: {type(e).__name__}"
            logger.warning("Could not load spacy_vn_19_ner from %s: %s", ckpt_path, e)

    def disable_neural_models(self) -> None:
        """Disable all neural NER models so inference runs in strict rule-only mode."""
        self._spacy_nlp = None
        self._en_ner = EnglishNeuralNerDetector(auto_load=False)

    @property
    def is_spacy_loaded(self) -> bool:
        """Return True if the Vietnamese spaCy NER checkpoint is loaded."""
        return self._spacy_nlp is not None

    @property
    def is_en_ner_loaded(self) -> bool:
        """Return True if the English neural NER detector (Presidio + en_core_web_lg) is loaded."""
        return bool(self._en_ner is not None and self._en_ner.is_loaded)

    @property
    def en_ner_load_error(self) -> Optional[str]:
        """Return the sanitized English neural NER load failure reason, or None if loaded."""
        if self._en_ner is None:
            return None
        return self._en_ner.load_error

    @property
    def loaded_models(self) -> List[str]:
        """Return identifiers for currently loaded detection models and rule packs."""
        models: List[str] = []
        if self.is_spacy_loaded:
            models.append("spacy_vn_19_ner")
        if self.is_en_ner_loaded:
            models.append(EN_NER_MODEL_ID)
        models.extend(["vn_rules_19", "en_rules_25"])
        return models

    @property
    def model_load_error(self) -> Optional[str]:
        """Return the sanitized model load failure reason, or None if loaded."""
        return self._model_load_error

    def detect_language(self, text: str) -> str:
        """Heuristic language detection: 'vi', 'en', or 'mixed'.

        Returns:
            'vi' if text has Vietnamese diacritics without prominent English tokens.
            'en' if purely Latin ASCII without Vietnamese diacritics.
            'mixed' if Vietnamese text also contains standard English structural words.
        """
        has_vn = bool(VI_DIACRITICS_REGEX.search(text))
        if has_vn:
            if re.search(r"\b(?:the|and|or|in|at|on|for|with|to|from|is|are|was|were|contract|agreement|passport|email|phone|date)\b", text, re.IGNORECASE):
                return "mixed"
            return "vi"
        return "en"

    def _extract_rules(self, text: str, lang: str) -> List[Dict[str, Any]]:
        """Run deterministic rule-based detection using clean production extractors."""
        results: List[Dict[str, Any]] = []

        if lang == "en":
            try:
                results.extend(extract_en_production_rules(text))
            except Exception as e:
                logger.error("Error executing English production rules: %s", e)
                raise
        elif lang in ("vi", "mixed"):
            try:
                results.extend(extract_vn_production_rules(text))
                # Vietnamese and mixed documents may contain foreign IBANs, SSNs, cards, or
                # explicitly formatted international phones, while bare 10-digit numbers must not
                # be misclassified as US phone numbers.
                for span in extract_en_production_rules(text):
                    if span["raw_label"] == "PHONE_NUMBER":
                        matched = text[span["start"]:span["end"]]
                        if not any(ch in matched for ch in ("+", "(", ")", "-", ".")):
                            continue
                    results.append(span)
            except Exception as e:
                logger.error("Error executing Vietnamese/dual production rules: %s", e)
                raise

        return results

    def _extract_vn_model(self, text: str) -> List[Dict[str, Any]]:
        """Run the Vietnamese spaCy NER checkpoint."""
        if self._spacy_nlp is None:
            return []

        try:
            with self._spacy_lock:
                doc = self._spacy_nlp(text)
                results: List[Dict[str, Any]] = []
                for ent in doc.ents:
                    # Note: spaCy Span objects do not provide calibrated probabilities or
                    # confidence scores without a separate span scorer or threshold component.
                    # We use 1.0 as a non-probabilistic detection sentinel indicator.
                    score = getattr(ent, "confidence", 1.0)
                    results.append({
                        "start": ent.start_char,
                        "end": ent.end_char,
                        "raw_label": ent.label_,
                        "score": float(score),
                        "source": "model",
                    })
            return results
        except Exception as e:
            logger.error("Error during Vietnamese spaCy model inference: %s", type(e).__name__)
            raise

    def _extract_en_model(self, text: str) -> List[Dict[str, Any]]:
        """Run the English neural NER detector (Presidio + en_core_web_lg)."""
        if self._en_ner is None or not self._en_ner.is_loaded:
            return []
        return self._en_ner.extract(text)

    def _extract_model(self, text: str, lang: str) -> List[Dict[str, Any]]:
        """Run neural NER models strictly matched to the language routing policy.

        - 'vi': runs spacy_vn_19_ner ONLY (never runs English neural NER on pure VI).
        - 'en': runs English neural NER ONLY (never runs spacy_vn_19_ner on pure EN).
        - 'mixed': runs BOTH spacy_vn_19_ner and English neural NER, dropping English
          neural NER spans containing Vietnamese diacritics (owned by spacy_vn_19_ner)
          so English OntoNotes weights do not hallucinate PERSON/LOCATION on Vietnamese prose.
        """
        if lang == "vi":
            return self._extract_vn_model(text)
        if lang == "en":
            return self._extract_en_model(text)
        if lang == "mixed":
            vn_spans = self._extract_vn_model(text)
            en_spans = [
                span
                for span in self._extract_en_model(text)
                if not VI_DIACRITICS_REGEX.search(text[span["start"] : span["end"]])
            ]
            return vn_spans + en_spans
        return []

    def predict_chunk(self, chunk_text: str, offset: int = 0, lang_hint: str = "auto") -> List[DetectedEntitySpan]:
        """Run prediction on a single chunk of text via HybridArbiter."""
        if not chunk_text or not chunk_text.strip():
            return []

        lang = self.detect_language(chunk_text) if lang_hint == "auto" else lang_hint

        # 1. Extract rules and model outputs
        rule_spans = self._extract_rules(chunk_text, lang)
        model_spans = self._extract_model(chunk_text, lang)

        # 2. Filter excluded labels + thresholds and resolve overlaps via HybridArbiter
        resolved = self.arbiter.resolve(
            rule_spans + model_spans, apply_thresholds=True, source_text=chunk_text
        )

        entities: List[DetectedEntitySpan] = []
        for s in resolved:
            abs_start = s["start"] + offset
            abs_end = s["end"] + offset
            span_text = chunk_text[s["start"]:s["end"]]

            entities.append(
                DetectedEntitySpan(
                    entity_id=str(uuid.uuid4()),
                    start=abs_start,
                    end=abs_end,
                    text=span_text,
                    raw_label=s["raw_label"],
                    canonical_group=s["canonical_group"],
                    score=float(s.get("score", 1.0)),
                    source=s.get("source", "rule"),
                    model_version=self.model_version,
                    attribution=s.get("attribution"),
                )
            )

        return entities

    def predict(self, text: str, lang_hint: str = "auto") -> List[DetectedEntitySpan]:
        """Run PII detection on normalized text of arbitrary length with safe windowing."""
        if not text or not text.strip():
            return []

        if len(text) <= self.max_chunk_chars:
            return self.predict_chunk(text, offset=0, lang_hint=lang_hint)

        # 1. Run deterministic rules once on the full document so regex matches
        # and context anchors are never truncated or split across chunk cuts.
        doc_lang = self.detect_language(text) if lang_hint == "auto" else lang_hint
        rule_spans = self._extract_rules(text, doc_lang)

        # 2. Run neural NER across overlapping sliding windows. Suppress neural
        # candidates touching an artificial chunk cut UNLESS both adjacent windows
        # independently confirm the exact same (start, end, raw_label) span (e.g.
        # a multi-word entity spanning the entire overlap width).
        step = self.max_chunk_chars - self.chunk_overlap
        text_len = len(text)
        window_candidates: List[tuple[Dict[str, Any], bool]] = []
        span_window_indices: Dict[tuple[int, int, str], set[int]] = {}

        for win_idx, win_start in enumerate(range(0, text_len, step)):
            win_end = min(win_start + self.max_chunk_chars, text_len)
            chunk = text[win_start:win_end]
            chunk_lang = self.detect_language(chunk) if lang_hint == "auto" else lang_hint
            has_left_cut = win_start > 0
            has_right_cut = win_end < text_len

            for span in self._extract_model(chunk, chunk_lang):
                abs_start = span["start"] + win_start
                abs_end = span["end"] + win_start
                is_edge = (has_left_cut and abs_start <= win_start) or (
                    has_right_cut and abs_end >= win_end
                )
                shifted = dict(span)
                shifted["start"] = abs_start
                shifted["end"] = abs_end
                key = (abs_start, abs_end, str(shifted.get("raw_label", "")))
                span_window_indices.setdefault(key, set()).add(win_idx)
                window_candidates.append((shifted, is_edge))

            if win_end >= text_len:
                break

        adjacent_confirmed = {
            key
            for key, idxs in span_window_indices.items()
            if any((i + 1) in idxs for i in idxs)
        }
        model_spans: List[Dict[str, Any]] = [
            span
            for span, is_edge in window_candidates
            if not is_edge
            or (span["start"], span["end"], str(span.get("raw_label", "")))
            in adjacent_confirmed
        ]

        # 3. Filter excluded labels + thresholds and deduplicate across windows
        # in one pass against the full document text.
        resolved = self.arbiter.resolve(
            rule_spans + model_spans, apply_thresholds=True, source_text=text
        )

        entities: List[DetectedEntitySpan] = []
        for s in resolved:
            entities.append(
                DetectedEntitySpan(
                    entity_id=str(uuid.uuid4()),
                    start=s["start"],
                    end=s["end"],
                    text=text[s["start"]:s["end"]],
                    raw_label=s["raw_label"],
                    canonical_group=s["canonical_group"],
                    score=float(s.get("score", 1.0)),
                    source=s.get("source", "rule"),
                    model_version=self.model_version,
                    attribution=s.get("attribution"),
                )
            )
        return entities

    def predict_batch(self, texts: List[str], lang_hint: str = "auto") -> List[List[DetectedEntitySpan]]:
        """Run batch detection on a list of texts."""
        return [self.predict(t, lang_hint=lang_hint) for t in texts]
