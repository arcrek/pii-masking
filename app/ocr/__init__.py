"""Document extraction and OCR package (OCR-01..09)."""

from __future__ import annotations

from typing import Any

_CLASSIFIER_EXPORTS = (
    "ClassifierConfig",
    "PageClassificationMetrics",
    "PageClassificationResult",
    "classify_document",
    "classify_page",
)

__all__ = list(_CLASSIFIER_EXPORTS)


def __getattr__(name: str) -> Any:
    # Keep package import free of pymupdf for Phase 5 verification isolation (R5.4).
    if name in _CLASSIFIER_EXPORTS:
        from app.ocr import classifier

        return getattr(classifier, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
