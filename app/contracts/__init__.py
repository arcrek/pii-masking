"""Data and domain contracts for PII masking system (CORE-01, CORE-02, CORE-03)."""

from app.contracts.api import (
    ApiErrorResponse,
    AuthSessionResponse,
    CanonicalGroupName,
    DocumentDeleteResponse,
    DocumentListItemResponse,
    DocumentListResponse,
    DocumentStatus,
    DocumentUploadResponse,
    ExportListResponse,
    ExportRequest,
    ExportResponse,
    ExportTriggerResponse,
    JobListResponse,
    JobStatus,
    JobStatusResponse,
    JobType,
    LockedRevisionDTO,
    LoginRequest,
    RegionUpdatePayload,
    RegionUpdateStatus,
    ReviewDocumentResponse,
    ReviewLockRequest,
    ReviewPageDTO,
    ReviewRegionDTO,
    ReviewRevisionCreateRequest,
    ReviewRevisionResponse,
    RevisionStatus,
    UserInfoResponse,
    VerificationReportResponse,
    VerificationStatus,
)
from app.contracts.document_ir import (
    CanonicalEntity,
    PageClassification,
    PageIR,
    PageQuality,
    RegionPayload,
    TokenIR,
)
from app.contracts.geometry import (
    AffineMatrix2D,
    PageTransforms,
    UnrotRect,
    VisualRect,
    build_page_transforms,
    clamp_and_pad_rect,
    merge_line_rects,
    ocr_bbox_to_visual_rect,
    ocr_quad_to_visual_rect,
    pdf_user_to_unrot_rect,
    unrot_to_pdf_user_rect,
    unrot_to_visual_rect,
    visual_to_unrot_rect,
)
from app.contracts.pii_taxonomy import (
    ALL_CANONICAL_MAPPINGS,
    ENGLISH_25_TO_CANONICAL,
    EXCLUDED_LABELS,
    TAXONOMY_VERSION,
    VIETNAMESE_19_TO_CANONICAL,
    CanonicalGroup,
    map_raw_label,
)

_ML_SERVICE_EXPORTS: list[str] = []
try:
    from app.contracts.ml_service import (
        MAX_CHARS_PER_BLOCK as MAX_CHARS_PER_BLOCK,
    )
    from app.contracts.ml_service import (
        MAX_DETECT_BLOCKS as MAX_DETECT_BLOCKS,
    )
    from app.contracts.ml_service import (
        MAX_TOTAL_CHARS as MAX_TOTAL_CHARS,
    )
    from app.contracts.ml_service import (
        DetectBlockInput as DetectBlockInput,
    )
    from app.contracts.ml_service import (
        DetectBlockResult as DetectBlockResult,
    )
    from app.contracts.ml_service import (
        DetectedSpanDTO as DetectedSpanDTO,
    )
    from app.contracts.ml_service import (
        DetectRequest as DetectRequest,
    )
    from app.contracts.ml_service import (
        DetectResponse as DetectResponse,
    )
    from app.contracts.ml_service import (
        HealthResponse as HealthResponse,
    )
    from app.contracts.ml_service import (
        LangHint as LangHint,
    )
    from app.contracts.ml_service import (
        ReadyResponse as ReadyResponse,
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
    "DocumentStatus",
    "RegionUpdateStatus",
    "CanonicalGroupName",
    "RevisionStatus",
    "JobType",
    "JobStatus",
    "VerificationStatus",
    "ApiErrorResponse",
    "LoginRequest",
    "UserInfoResponse",
    "AuthSessionResponse",
    "DocumentUploadResponse",
    "DocumentListItemResponse",
    "DocumentListResponse",
    "DocumentDeleteResponse",
    "ReviewPageDTO",
    "ReviewRegionDTO",
    "LockedRevisionDTO",
    "ReviewDocumentResponse",
    "RegionUpdatePayload",
    "ReviewRevisionCreateRequest",
    "ReviewLockRequest",
    "ReviewRevisionResponse",
    "ExportRequest",
    "ExportTriggerResponse",
    "ExportResponse",
    "ExportListResponse",
    "VerificationReportResponse",
    "JobStatusResponse",
    "JobListResponse",
    # ML Service (when pydantic is installed)
    *_ML_SERVICE_EXPORTS,
]
