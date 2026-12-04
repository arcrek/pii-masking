"""PII Inference Engine for Bilingual Detection (ML-03).

Production hardening:
- Uses clean rules from app.ml_service.rules (no benchmark shortcuts)
- Dispatches models based on language (Vietnamese model only runs on Vietnamese/mixed text)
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

    @property
    def is_spacy_loaded(self) -> bool:
        """Return True if the Vietnamese spaCy NER checkpoint is loaded."""
        return self._spacy_nlp is not None

    @property
    def loaded_models(self) -> List[str]:
        """Return identifiers for currently loaded detection models and rule packs."""
        if self.is_spacy_loaded:
            return ["spacy_vn_19_ner", "vn_rules_19", "en_rules_25"]
        return ["vn_rules_19", "en_rules_25"]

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

    def _extract_model(self, text: str, lang: str) -> List[Dict[str, Any]]:
        """Run neural NER model only when language matches model capability."""
        # Never run Vietnamese NER model on pure English text
        if lang == "en":
            return []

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
            logger.error("Error during spaCy model inference: %s", e)
            raise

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

        # Sliding window with overlap
        step = self.max_chunk_chars - self.chunk_overlap
        all_entities: List[DetectedEntitySpan] = []

        for i in range(0, len(text), step):
            chunk = text[i : i + self.max_chunk_chars]
            chunk_entities = self.predict_chunk(chunk, offset=i, lang_hint=lang_hint)
            all_entities.extend(chunk_entities)

        # Deduplicate across sliding window boundaries, preserving longer matches and attribution
        formatted_for_arbiter = [
            {
                "start": e.start,
                "end": e.end,
                "score": e.score,
                "raw_label": e.raw_label,
                "source": e.source,
                "attribution": e.attribution,
                "orig": e,
            }
            for e in all_entities
        ]
        resolved = self.arbiter.resolve(formatted_for_arbiter, apply_thresholds=False)

        entities: List[DetectedEntitySpan] = []
        for item in resolved:
            orig: DetectedEntitySpan = item["orig"]
            orig.start = item["start"]
            orig.end = item["end"]
            orig.text = text[item["start"]:item["end"]]
            orig.raw_label = item["raw_label"]
            orig.canonical_group = item["canonical_group"]
            orig.score = float(item["score"])
            orig.source = item["source"]
            orig.attribution = item["attribution"]
            entities.append(orig)
        return entities

    def predict_batch(self, texts: List[str], lang_hint: str = "auto") -> List[List[DetectedEntitySpan]]:
        """Run batch detection on a list of texts."""
        return [self.predict(t, lang_hint=lang_hint) for t in texts]
