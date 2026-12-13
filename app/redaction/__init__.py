"""Format-preserving destructive PDF redaction package (RED-01..07)."""

from app.redaction.engine import (
    REDACTION_ENGINE_VERSION,
    RedactionEngine,
    RedactionReport,
    redact_pdf,
)
from app.redaction.sanitizer import SanitizationStats, sanitize_hidden_data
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
    merge_and_pad_page_boxes,
    validate_redaction_paths,
    validate_redaction_plan,
)
from app.redaction.xobject_decoupler import (
    DecouplingStats,
    decouple_shared_xobjects,
    validate_form_xobject_depth,
)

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
    "decouple_shared_xobjects",
    "merge_and_pad_page_boxes",
    "redact_pdf",
    "sanitize_hidden_data",
    "validate_form_xobject_depth",
    "validate_redaction_paths",
    "validate_redaction_plan",
]
