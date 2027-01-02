"""Document extraction and OCR package (OCR-01..09, ML-08)."""

from __future__ import annotations

from typing import Any

_MODULE_EXPORTS: dict[str, tuple[str, ...]] = {
    "classifier": (
        "ClassifierConfig",
        "PageClassificationMetrics",
        "PageClassificationResult",
        "classify_document",
        "classify_page",
    ),
    "layout_order": (
        "LayoutBlock",
        "detect_layout_blocks",
        "order_rects_by_layout",
        "order_tokens_by_layout",
    ),
    "native_extractor": (
        "NativeExtractionResult",
        "extract_native_page",
        "extract_native_tokens",
    ),
    "normalizer": (
        "NormalizedPageText",
        "normalize_bbox_to_visual",
        "normalize_tokens_to_page_text",
    ),
    "pipeline": (
        "fuse_mixed_tokens",
        "process_page_to_ir",
    ),
    "quality": (
        "ALLOWED_PAGE_WARNING_CODES",
        "evaluate_page_quality",
        "is_garbled_text",
    ),
    "region_mapper": (
        "RegionMappingResult",
        "map_entities_to_regions",
    ),
    "scanned_extractor": (
        "ScannedExtractionResult",
        "deskew_image",
        "estimate_skew_angle",
        "extract_scanned_page",
    ),
    "tesseract_engine": (
        "OcrEngineResult",
        "OcrWord",
        "TesseractOcrEngine",
    ),
}

_SYMBOL_TO_MODULE = {
    symbol: module_name
    for module_name, symbols in _MODULE_EXPORTS.items()
    for symbol in symbols
}

__all__ = [symbol for symbols in _MODULE_EXPORTS.values() for symbol in symbols]


def __getattr__(name: str) -> Any:
    # Keep package import free of pymupdf/cv2 for Phase 5 verification isolation (R5.4).
    module_name = _SYMBOL_TO_MODULE.get(name)
    if module_name is not None:
        from importlib import import_module

        module = import_module(f"app.ocr.{module_name}")
        attr = getattr(module, name)
        globals()[name] = attr
        return attr
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
