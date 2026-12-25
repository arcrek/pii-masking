"""Format-preserving destructive PDF redaction package (RED-01..07)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.redaction.sanitizer import (
    SanitizationStats,
    sanitize_hidden_data,
    sanitize_pre_redaction,
)
from app.redaction.validator import (
    PageDimensionContract,
    RedactionError,
    RedactionRegionInput,
    RedactionRequest,
    RedactionSettings,
    RedactionValidationError,
    UnsupportedPdfStructureError,
    ValidatedRedactionBox,
    ValidatedRedactionPlan,
    from_locked_revision_dto,
    merge_and_pad_page_boxes,
    validate_redaction_paths,
    validate_redaction_plan,
)
from app.redaction.xobject_decoupler import (
    DecouplingStats,
    decouple_shared_content_streams,
    decouple_shared_xobjects,
    materialize_inherited_page_resources,
    validate_form_xobject_depth,
)

if TYPE_CHECKING:
    from app.redaction.engine import (
        REDACTION_ENGINE_VERSION,
        RedactionEngine,
        RedactionReport,
        redact_pdf,
    )

_ENGINE_EXPORTS = frozenset(
    {
        "REDACTION_ENGINE_VERSION",
        "RedactionEngine",
        "RedactionReport",
        "redact_pdf",
    }
)


def __getattr__(name: str) -> Any:
    """Defer importing `engine` until accessed so `python -m app.redaction.engine` has no runpy warning."""
    if name in _ENGINE_EXPORTS:
        from app.redaction import engine

        return getattr(engine, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "DecouplingStats",
    "PageDimensionContract",
    "REDACTION_ENGINE_VERSION",
    "RedactionEngine",
    "RedactionError",
    "RedactionRegionInput",
    "RedactionReport",
    "RedactionRequest",
    "RedactionSettings",
    "RedactionValidationError",
    "SanitizationStats",
    "UnsupportedPdfStructureError",
    "ValidatedRedactionBox",
    "ValidatedRedactionPlan",
    "decouple_shared_content_streams",
    "decouple_shared_xobjects",
    "from_locked_revision_dto",
    "materialize_inherited_page_resources",
    "merge_and_pad_page_boxes",
    "redact_pdf",
    "sanitize_hidden_data",
    "sanitize_pre_redaction",
    "validate_form_xobject_depth",
    "validate_redaction_paths",
    "validate_redaction_plan",
]
