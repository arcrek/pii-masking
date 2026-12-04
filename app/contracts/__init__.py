"""Data and domain contracts for PII masking system (CORE-01, CORE-02, CORE-03)."""

from app.contracts.pii_taxonomy import (
    TAXONOMY_VERSION,
    CanonicalGroup,
    EXCLUDED_LABELS,
    VIETNAMESE_19_TO_CANONICAL,
    ENGLISH_25_TO_CANONICAL,
    ALL_CANONICAL_MAPPINGS,
    map_raw_label,
)
from app.contracts.geometry import (
    AffineMatrix2D,
    PageTransforms,
    VisualRect,
    UnrotRect,
    build_page_transforms,
    visual_to_unrot_rect,
    unrot_to_visual_rect,
    ocr_quad_to_visual_rect,
    ocr_bbox_to_visual_rect,
    unrot_to_pdf_user_rect,
    pdf_user_to_unrot_rect,
    merge_line_rects,
    clamp_and_pad_rect,
)
from app.contracts.document_ir import (
    PageClassification,
    PageQuality,
    TokenIR,
    CanonicalEntity,
    RegionPayload,
    PageIR,
)
from app.contracts.api import (
    ApiErrorResponse,
    DocumentUploadResponse,
    RegionUpdatePayload,
    ReviewRevisionCreateRequest,
    ReviewRevisionResponse,
    ExportRequest,
    ExportResponse,
    JobStatusResponse,
)

_ML_SERVICE_EXPORTS: list[str] = []
try:
    from app.contracts.ml_service import (
        MAX_DETECT_BLOCKS,
        MAX_CHARS_PER_BLOCK,
        MAX_TOTAL_CHARS,
        LangHint,
        DetectBlockInput,
        DetectRequest,
        DetectedSpanDTO,
        DetectBlockResult,
        DetectResponse,
        HealthResponse,
        ReadyResponse,
    )

    _ML_SERVICE_EXPORTS = [
        "MAX_DETECT_BLOCKS",
        "MAX_CHARS_PER_BLOCK",
        "MAX_TOTAL_CHARS",
        "LangHint",
        "DetectBlockInput",
        "DetectRequest",
        "DetectedSpanDTO",
        "DetectBlockResult",
        "DetectResponse",
        "HealthResponse",
        "ReadyResponse",
    ]
except ImportError:
    pass

__all__ = [
    # Taxonomy
    "TAXONOMY_VERSION",
    "CanonicalGroup",
    "EXCLUDED_LABELS",
    "VIETNAMESE_19_TO_CANONICAL",
    "ENGLISH_25_TO_CANONICAL",
    "ALL_CANONICAL_MAPPINGS",
    "map_raw_label",
    # Geometry
    "AffineMatrix2D",
    "PageTransforms",
    "VisualRect",
    "UnrotRect",
    "build_page_transforms",
    "visual_to_unrot_rect",
    "unrot_to_visual_rect",
    "ocr_quad_to_visual_rect",
    "ocr_bbox_to_visual_rect",
    "unrot_to_pdf_user_rect",
    "pdf_user_to_unrot_rect",
    "merge_line_rects",
    "clamp_and_pad_rect",
    # Document IR
    "PageClassification",
    "PageQuality",
    "TokenIR",
    "CanonicalEntity",
    "RegionPayload",
    "PageIR",
    # API
    "ApiErrorResponse",
    "DocumentUploadResponse",
    "RegionUpdatePayload",
    "ReviewRevisionCreateRequest",
    "ReviewRevisionResponse",
    "ExportRequest",
    "ExportResponse",
    "JobStatusResponse",
    # ML Service (when pydantic is installed)
    *_ML_SERVICE_EXPORTS,
]
