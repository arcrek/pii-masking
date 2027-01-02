"""Strict Pydantic v2 API request and response schemas for /api/v1 (CORE-03)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Literal, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    field_validator,
    model_validator,
)

DocumentStatus = Literal["PENDING_INTAKE", "ANALYZED", "REJECTED", "REDACTED"]
RegionUpdateStatus = Literal["PROPOSED", "ACCEPTED", "REJECTED", "MANUAL"]
CanonicalGroupName = Literal["PERSON", "EMAIL", "PHONE", "ADDRESS", "DATE", "ID_NUMBER", "MANUAL"]
RevisionStatus = Literal["DRAFT", "LOCKED", "SUPERSEDED"]
JobType = Literal["ANALYZE", "EXPORT"]
JobStatus = Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]
VerificationStatus = Literal["PASS", "FAIL", "INCONCLUSIVE"]

MAX_REGIONS_PER_REVIEW = 5000
MAX_RECTS_PER_REGION = 256
MAX_TOTAL_RECTS_PER_REVIEW = 10000
MAX_REVIEWED_PAGES = 500
_POSITIVE_PAGE_KEY_RE = re.compile(r"^[1-9]\d{0,3}$")


class _CoreApiModel(BaseModel):
    """Base model for /api/v1 contracts enforcing strict unknown-field rejection."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize model fields to a plain dictionary."""
        return self.model_dump()


class ApiErrorResponse(_CoreApiModel):
    error_code: str = Field(..., min_length=1, max_length=64)
    message: str = Field(..., min_length=1, max_length=2000)
    details: Optional[Dict[str, Any]] = None


class LoginRequest(_CoreApiModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=1024)


class UserInfoResponse(_CoreApiModel):
    user_id: str = Field(..., min_length=1, max_length=36)
    username: str = Field(..., min_length=1, max_length=64)
    role: str = Field(..., min_length=1, max_length=32)
    is_active: StrictBool


class AuthSessionResponse(_CoreApiModel):
    user: UserInfoResponse
    expires_in: StrictInt = Field(..., ge=1)
    csrf_token: str = Field(..., min_length=16, max_length=256)


class DocumentUploadResponse(_CoreApiModel):
    document_id: str = Field(..., min_length=1, max_length=64)
    filename: str = Field(..., min_length=1, max_length=255)
    file_size_bytes: StrictInt = Field(..., ge=0)
    status: DocumentStatus
    created_at: str
    job_id: str = Field(..., min_length=1, max_length=64)


class DocumentListItemResponse(_CoreApiModel):
    document_id: str = Field(..., min_length=1, max_length=64)
    filename: str = Field(..., min_length=1, max_length=255)
    title: str = Field(..., min_length=1, max_length=255)
    uploader: str = Field(..., min_length=1, max_length=64)
    uploaded_at: str
    page_type: str = "MIXED"
    processed_pages: StrictInt = Field(default=0, ge=0)
    total_pages: StrictInt = Field(default=0, ge=0)
    file_size_bytes: StrictInt = Field(..., ge=0)
    status: DocumentStatus
    job_id: Optional[str] = None
    error_page: Optional[StrictInt] = Field(default=None, ge=1)
    error_reason: Optional[str] = None


class DocumentListResponse(_CoreApiModel):
    documents: List[DocumentListItemResponse]


class ReviewPageDTO(_CoreApiModel):
    page_number: StrictInt = Field(..., ge=1)
    preview_url: str
    visual_width: StrictFloat = Field(..., gt=0)
    visual_height: StrictFloat = Field(..., gt=0)
    rotation_deg: StrictInt = 0
    classification: str = "NATIVE"
    quality: str = "OK"
    has_untrusted_ocr_layer: StrictBool = False
    warnings: List[str] = Field(default_factory=list)


class ReviewRegionDTO(_CoreApiModel):
    region_id: str = Field(..., min_length=1, max_length=64)
    entity_id: Optional[str] = Field(default=None, min_length=1, max_length=64)
    page_number: StrictInt = Field(..., ge=1)
    canonical_group: CanonicalGroupName
    visual_rects: List[List[StrictFloat]]
    status: RegionUpdateStatus
    provenance: str = "auto"
    score: Optional[StrictFloat] = None
    source: str = "model"
    model_version: Optional[str] = None
    resolution_reason: Optional[str] = None


class LockedRevisionDTO(_CoreApiModel):
    revision_id: str = Field(..., min_length=1, max_length=64)
    revision_no: StrictInt = Field(..., ge=1)
    document_id: str = Field(..., min_length=1, max_length=64)
    filename: str = Field(..., min_length=1, max_length=255)
    status: RevisionStatus = "LOCKED"
    verification_status: VerificationStatus = "INCONCLUSIVE"
    locked_at: Optional[str] = None
    regions: List[ReviewRegionDTO] = Field(default_factory=list)


class ReviewDocumentResponse(_CoreApiModel):
    document_id: str = Field(..., min_length=1, max_length=64)
    filename: str = Field(..., min_length=1, max_length=255)
    title: str = Field(..., min_length=1, max_length=255)
    status: DocumentStatus
    pages: List[ReviewPageDTO] = Field(default_factory=list)
    regions: List[ReviewRegionDTO] = Field(default_factory=list)
    reviewed_pages: Dict[str, StrictBool] = Field(default_factory=dict)
    revision_no: StrictInt = Field(..., ge=1)
    revision_status: RevisionStatus = "DRAFT"
    locked_revision: Optional[LockedRevisionDTO] = None


class RegionUpdatePayload(_CoreApiModel):
    region_id: str = Field(..., min_length=1, max_length=64)
    status: RegionUpdateStatus
    page_number: Optional[StrictInt] = Field(default=None, ge=1)
    canonical_group: Optional[CanonicalGroupName] = None
    visual_rects: Optional[List[List[StrictFloat]]] = Field(
        default=None,
        max_length=MAX_RECTS_PER_REGION,
    )

    @field_validator("visual_rects")
    @classmethod
    def _validate_visual_rects(
        cls,
        value: Optional[List[List[float]]],
    ) -> Optional[List[List[float]]]:
        if value is None:
            return None
        for idx, rect in enumerate(value):
            if len(rect) != 4:
                raise ValueError(
                    f"visual_rects[{idx}] must contain exactly 4 floats [x0, y0, x1, y1]."
                )
            x0, y0, x1, y1 = rect
            if x0 < 0 or y0 < 0:
                raise ValueError(
                    f"visual_rects[{idx}] coordinates must be non-negative (got {rect})."
                )
            if x1 <= x0 or y1 <= y0:
                raise ValueError(
                    f"visual_rects[{idx}] must satisfy x1 > x0 and y1 > y0 (got {rect})."
                )
        return value

    @model_validator(mode="after")
    def _validate_manual_region_rects(self) -> RegionUpdatePayload:
        if self.status == "MANUAL" and self.visual_rects is not None and len(self.visual_rects) == 0:
            raise ValueError("MANUAL regions cannot specify an empty visual_rects list.")
        return self


class ReviewRevisionCreateRequest(_CoreApiModel):
    regions: List[RegionUpdatePayload] = Field(..., max_length=MAX_REGIONS_PER_REVIEW)
    expected_revision_no: Optional[StrictInt] = Field(default=None, ge=1)
    reviewed_pages: Optional[Dict[str, StrictBool]] = None
    comment: Optional[str] = Field(default=None, max_length=2000)

    @field_validator("reviewed_pages")
    @classmethod
    def _validate_reviewed_pages(
        cls,
        value: Optional[Dict[str, bool]],
    ) -> Optional[Dict[str, bool]]:
        if value is None:
            return None
        if len(value) > MAX_REVIEWED_PAGES:
            raise ValueError(f"reviewed_pages cannot exceed {MAX_REVIEWED_PAGES} entries.")
        for page_key in value:
            if not _POSITIVE_PAGE_KEY_RE.fullmatch(page_key) or int(page_key) > MAX_REVIEWED_PAGES:
                raise ValueError(
                    f"reviewed_pages keys must be canonical positive 1-based page numbers (1..{MAX_REVIEWED_PAGES})."
                )
        return value

    @model_validator(mode="after")
    def _validate_total_rects_budget(self) -> ReviewRevisionCreateRequest:
        total_rects = sum(
            len(region.visual_rects) for region in self.regions if region.visual_rects is not None
        )
        if total_rects > MAX_TOTAL_RECTS_PER_REVIEW:
            raise ValueError(
                f"Total visual_rects across all regions cannot exceed {MAX_TOTAL_RECTS_PER_REVIEW}."
            )
        return self


class ReviewLockRequest(_CoreApiModel):
    expected_revision_no: StrictInt = Field(..., ge=1)


class ReviewRevisionResponse(_CoreApiModel):
    revision_no: StrictInt = Field(..., ge=1)
    document_id: str = Field(..., min_length=1, max_length=64)
    status: RevisionStatus
    created_at: str
    locked_at: Optional[str] = None
    regions_count: StrictInt = Field(default=0, ge=0)


class DocumentDeleteResponse(_CoreApiModel):
    document_id: str = Field(..., min_length=1, max_length=64)
    status: Literal["DELETED"] = "DELETED"
    deleted_at: str
    cancelled_jobs: StrictInt = Field(default=0, ge=0)
    purged_files: StrictInt = Field(default=0, ge=0)


class ExportTriggerResponse(_CoreApiModel):
    job_id: str = Field(..., min_length=1, max_length=64)
    document_id: str = Field(..., min_length=1, max_length=64)
    revision_no: StrictInt = Field(..., ge=1)
    status: JobStatus
    idempotency_key: str = Field(..., min_length=1, max_length=128)
    reused: StrictBool = False


class ExportListResponse(_CoreApiModel):
    exports: List[ExportResponse]


class VerificationReportResponse(_CoreApiModel):
    report_id: str = Field(..., min_length=1, max_length=64)
    export_id: Optional[str] = Field(default=None, min_length=1, max_length=64)
    document_id: str = Field(..., min_length=1, max_length=64)
    revision_no: StrictInt = Field(..., ge=1)
    overall_status: VerificationStatus
    details: Dict[str, Any] = Field(default_factory=dict)
    created_at: str


class JobListResponse(_CoreApiModel):
    jobs: List[JobStatusResponse]


class ExportRequest(_CoreApiModel):
    revision_no: StrictInt = Field(..., ge=1)
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=128)


class ExportResponse(_CoreApiModel):
    export_id: str = Field(..., min_length=1, max_length=64)
    document_id: str = Field(..., min_length=1, max_length=64)
    revision_no: StrictInt = Field(..., ge=1)
    download_url: str
    sha256_checksum: str
    verification_status: VerificationStatus
    created_at: str


class JobStatusResponse(_CoreApiModel):
    job_id: str = Field(..., min_length=1, max_length=64)
    document_id: str = Field(..., min_length=1, max_length=64)
    job_type: JobType
    status: JobStatus
    attempt: StrictInt = Field(..., ge=0)
    max_attempts: StrictInt = Field(..., ge=1)
    error_message: Optional[str] = None
    created_at: str = ""
    updated_at: str = ""


__all__ = [
    "DocumentStatus",
    "RegionUpdateStatus",
    "CanonicalGroupName",
    "RevisionStatus",
    "JobType",
    "JobStatus",
    "VerificationStatus",
    "MAX_REGIONS_PER_REVIEW",
    "MAX_RECTS_PER_REGION",
    "MAX_TOTAL_RECTS_PER_REVIEW",
    "MAX_REVIEWED_PAGES",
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
]
