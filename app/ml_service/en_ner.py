"""English Neural NER Detector backed by Presidio + spaCy en_core_web_lg (ML-03).

Production hardening:
- Zero runtime downloads: strictly refuses to invoke `spacy.cli.download` when
  `en_core_web_lg` is absent, failing gracefully with `is_loaded = False` and a
  sanitized `load_error` so slim API/worker/CI environments continue working.
- Locked RecognizerRegistry: registers ONLY Presidio's `SpacyRecognizer` because
  `app/ml_service/rules/en_rules.py` already owns all deterministic structured
  English PII (`EMAIL_ADDRESS`, `PHONE_NUMBER`, `US_SSN`, `US_ITIN`,
  `US_PASSPORT`, `US_DRIVER_LICENSE`, `US_BANK_NUMBER`, `IBAN_CODE`,
  `CREDIT_CARD`, `PASSWORD`, and structured `DATE_TIME`). Avoiding Presidio's
  predefined regex recognizers prevents rule duplication, collisions, and bare
  numeric false positives.
- Canonical label mapping: maps every Presidio/spaCy entity type strictly to
  raw labels recognized by `app/contracts/pii_taxonomy.py` so `HybridArbiter`
  maps valid PII to the 6 canonical groups and drops `EXCLUDED_LABELS`
  (e.g., `ORGANIZATION`, `NRP`) before overlap deduplication.
- Thread-safe inference guarded by a dedicated `threading.Lock`.
- Preserves raw Presidio/spaCy scores in `[0.0, 1.0]` without fabricating
  calibrated probabilities.
"""

from __future__ import annotations

import logging
import math
import threading
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

EN_NER_MODEL_ID = "presidio_en_core_web_lg"
DEFAULT_SPACY_MODEL_NAME = "en_core_web_lg"

# Non-PII spaCy NER tags ignored at the NLP engine layer to suppress Presidio
# unmapped-entity warnings without dropping any canonical or policy-excluded PII.
SPACY_IGNORED_LABELS: Tuple[str, ...] = (
    "CARDINAL",
    "ORDINAL",
    "MONEY",
    "PERCENT",
    "QUANTITY",
    "PRODUCT",
    "EVENT",
    "WORK_OF_ART",
    "LAW",
    "LANGUAGE",
)

# Entities requested from Presidio's SpacyRecognizer (contextual neural NER only;
# structured EN PII rules — including calendar-validated DATE_TIME — live in
# app/ml_service/rules/en_rules.py so prose words like "daily" are not flagged).
SPACY_RECOGNIZER_ENTITIES: Tuple[str, ...] = (
    "PERSON",
    "LOCATION",
    "NRP",
)

# Exhaustive mapping from Presidio / spaCy English entity types to canonical raw
# labels defined in app/contracts/pii_taxonomy.py (ENGLISH_25_TO_CANONICAL or
# EXCLUDED_LABELS).
PRESIDIO_TO_RAW_LABEL: Dict[str, str] = {
    # Canonical PII labels (ENGLISH_25_TO_CANONICAL)
    "PERSON": "PERSON",
    "PER": "PERSON",
    "LOCATION": "LOCATION",
    "GPE": "LOCATION",
    "LOC": "LOCATION",
    "FAC": "LOCATION",
    "COORDINATE": "COORDINATE",
    "DATE_TIME": "DATE_TIME",
    "DATE": "DATE_TIME",
    "TIME": "DATE_TIME",
    "EMAIL_ADDRESS": "EMAIL_ADDRESS",
    "PHONE_NUMBER": "PHONE_NUMBER",
    "US_SSN": "US_SSN",
    "US_PASSPORT": "US_PASSPORT",
    "US_DRIVER_LICENSE": "US_DRIVER_LICENSE",
    "US_ITIN": "US_ITIN",
    "CREDIT_CARD": "CREDIT_CARD",
    "IBAN_CODE": "IBAN_CODE",
    "US_BANK_NUMBER": "US_BANK_NUMBER",
    "US_LICENSE_PLATE": "US_LICENSE_PLATE",
    "PASSWORD": "PASSWORD",
    # Excluded contextual labels (EXCLUDED_LABELS — filtered by HybridArbiter
    # before overlap deduplication so they never shadow valid PII spans)
    "ORGANIZATION": "ORGANIZATION",
    "ORG": "ORGANIZATION",
    "NRP": "NRP",
    "NORP": "NRP",
    "URL": "URL",
    "IP_ADDRESS": "IP_ADDRESS",
    "MAC_ADDRESS": "MAC_ADDRESS",
    "IMEI": "IMEI",
    "AGE": "AGE",
    "TITLE": "TITLE",
    "HONORIFIC": "HONORIFIC",
    "FINANCIAL": "FINANCIAL",
}


def map_presidio_entity_type(entity_type: str) -> Optional[str]:
    """Map a Presidio/spaCy entity type to a canonical raw label in pii_taxonomy.

    Returns None for unsupported or unknown entity types so they do not pollute
    downstream arbitration.
    """
    if not entity_type:
        return None
    normalized = str(entity_type).strip().upper()
    return PRESIDIO_TO_RAW_LABEL.get(normalized)


def _clamp_raw_score(value: Any) -> float:
    """Normalize a raw Presidio/spaCy score into [0.0, 1.0] without recalibrating."""
    try:
        score = float(value)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(score) or math.isinf(score):
        return 0.0
    return max(0.0, min(1.0, score))


class EnglishNeuralNerDetector:
    """Thread-safe English neural NER detector powered by Presidio + spaCy en_core_web_lg."""

    def __init__(
        self,
        model_name: str = DEFAULT_SPACY_MODEL_NAME,
        analyzer: Optional[Any] = None,
        auto_load: bool = True,
    ) -> None:
        self.model_name = model_name
        self._lock = threading.Lock()
        self._analyzer: Optional[Any] = analyzer
        self._load_error: Optional[str] = None
        self._active_recognizers: List[str] = []

        if analyzer is not None:
            registry = getattr(analyzer, "registry", None)
            recognizers = getattr(registry, "recognizers", None) if registry is not None else None
            if recognizers:
                self._active_recognizers = [type(r).__name__ for r in recognizers]
        elif auto_load:
            self._try_load()

    def _try_load(self) -> None:
        """Load Presidio AnalyzerEngine backed by a locally installed spaCy model."""
        try:
            import spacy
        except ImportError:
            self._load_error = "spaCy package is not installed."
            logger.info("spaCy package not installed; English neural NER disabled.")
            return

        try:
            from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
            from presidio_analyzer.nlp_engine import NerModelConfiguration, SpacyNlpEngine
            from presidio_analyzer.predefined_recognizers import SpacyRecognizer
        except ImportError:
            self._load_error = "presidio-analyzer package is not installed."
            logger.info("presidio-analyzer package not installed; English neural NER disabled.")
            return

        if not spacy.util.is_package(self.model_name):
            self._load_error = f"spaCy model '{self.model_name}' is not installed."
            logger.info(
                "spaCy model '%s' is not installed locally; English neural NER disabled.",
                self.model_name,
            )
            return

        class _OfflineSpacyNlpEngine(SpacyNlpEngine):
            """SpacyNlpEngine subclass that strictly forbids runtime model downloads."""

            def _download_spacy_model_if_needed(self, model_name: str) -> None:
                if not spacy.util.is_package(model_name):
                    raise OSError(
                        f"spaCy model '{model_name}' is not installed locally; "
                        "runtime downloads are disabled."
                    )

            def load(self) -> None:
                for model_cfg in self.models:
                    target_name = model_cfg["model_name"]
                    if not spacy.util.is_package(target_name):
                        raise OSError(
                            f"spaCy model '{target_name}' is not installed locally; "
                            "runtime downloads are disabled."
                        )
                super().load()

        try:
            default_ner_cfg = NerModelConfiguration()
            model_mapping = dict(default_ner_cfg.model_to_presidio_entity_mapping)
            model_mapping["FAC"] = "LOCATION"
            ner_cfg = NerModelConfiguration(
                model_to_presidio_entity_mapping=model_mapping,
                labels_to_ignore=list(SPACY_IGNORED_LABELS),
            )
            nlp_engine = _OfflineSpacyNlpEngine(
                models=[{"lang_code": "en", "model_name": self.model_name}],
                ner_model_configuration=ner_cfg,
            )
            nlp_engine.load()

            # Lock RecognizerRegistry strictly to SpacyRecognizer to prevent
            # duplicating or colliding with app/ml_service/rules/en_rules.py.
            spacy_recognizer = SpacyRecognizer(
                supported_language="en",
                supported_entities=list(SPACY_RECOGNIZER_ENTITIES),
            )
            registry = RecognizerRegistry(
                recognizers=[spacy_recognizer],
                supported_languages=["en"],
            )
            analyzer = AnalyzerEngine(
                registry=registry,
                nlp_engine=nlp_engine,
                supported_languages=["en"],
            )

            self._analyzer = analyzer
            self._active_recognizers = [type(r).__name__ for r in registry.recognizers]
            self._load_error = None
            logger.info(
                "Successfully loaded %s (%s) with recognizers=%s",
                EN_NER_MODEL_ID,
                self.model_name,
                self._active_recognizers,
            )
        except Exception as exc:
            self._analyzer = None
            self._active_recognizers = []
            self._load_error = f"Failed to load {self.model_name}: {type(exc).__name__}"
            logger.warning(
                "Could not load %s (%s): %s",
                EN_NER_MODEL_ID,
                self.model_name,
                type(exc).__name__,
            )

    @property
    def model_id(self) -> str:
        """Return the canonical ModelRegistry identifier."""
        return EN_NER_MODEL_ID

    @property
    def is_loaded(self) -> bool:
        """Return True when the Presidio + spaCy analyzer is ready for inference."""
        return self._analyzer is not None

    @property
    def load_error(self) -> Optional[str]:
        """Return sanitized load error reason, or None if loaded."""
        return self._load_error

    @property
    def active_recognizers(self) -> List[str]:
        """Return the class names of recognizers registered in Presidio."""
        return list(self._active_recognizers)

    def extract(self, text: str) -> List[Dict[str, Any]]:
        """Run thread-safe English neural NER inference and return canonical raw spans."""
        if not text or not text.strip() or self._analyzer is None:
            return []

        text_len = len(text)
        try:
            with self._lock:
                raw_results = self._analyzer.analyze(text=text, language="en")
        except Exception as exc:
            logger.error(
                "Error during English neural NER inference: %s",
                type(exc).__name__,
            )
            raise

        spans: List[Dict[str, Any]] = []
        for res in raw_results or []:
            mapped_label = map_presidio_entity_type(getattr(res, "entity_type", ""))
            if mapped_label is None:
                continue

            start = int(res.start)
            end = int(res.end)
            if start < 0 or end <= start or end > text_len:
                continue

            spans.append(
                {
                    "start": start,
                    "end": end,
                    "raw_label": mapped_label,
                    "score": _clamp_raw_score(getattr(res, "score", 0.0)),
                    "source": "model",
                }
            )

        return spans
