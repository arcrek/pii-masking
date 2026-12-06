"""Strict Pydantic v2 API request and response schemas for /api/v1 (CORE-03)."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, field_validator

DocumentStatus = Literal["PENDING_INTAKE", "ANALYZED", "REJECTED", "REDACTED"]
RegionUpdateStatus = Literal["PROPOSED", "ACCEPTED", "REJECTED", "MANUAL"]
RevisionStatus = Literal["DRAFT", "LOCKED", "SUPERSEDED"]
JobType = Literal["ANALYZE", "EXPORT"]
JobStatus = Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]
VerificationStatus = Literal["PASS", "FAIL", "INCONCLUSIVE"]


class _CoreApiModel(BaseModel):
    """Base model for /api/v1 contracts enforcing strict unknown-field rejection."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize model fields to a plain dictionary."""
        return self.model_dump()


class ApiErrorResponse(_CoreApiModel):
    error_code: str
    message: str
    details: Optional[Dict[str, Any]] = None


class DocumentUploadResponse(_CoreApiModel):
    document_id: str
    filename: str
    file_size_bytes: StrictInt = Field(..., ge=0)
    status: DocumentStatus
    created_at: str
    job_id: str


class RegionUpdatePayload(_CoreApiModel):
    region_id: str
    status: RegionUpdateStatus
    canonical_group: Optional[str] = None
    visual_rects: Optional[List[List[StrictFloat]]] = None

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
            if not all(math.isfinite(coord) for coord in rect):
                raise ValueError(f"visual_rects[{idx}] coordinates must be finite numbers.")
            x0, y0, x1, y1 = rect
            if x1 <= x0 or y1 <= y0:
                raise ValueError(
                    f"visual_rects[{idx}] must satisfy x1 > x0 and y1 > y0 (got {rect})."
                )
        return value


class ReviewRevisionCreateRequest(_CoreApiModel):
    regions: List[RegionUpdatePayload]
    comment: Optional[str] = None


class ReviewRevisionResponse(_CoreApiModel):
    revision_no: StrictInt = Field(..., ge=1)
    document_id: str
    status: RevisionStatus
    created_at: str
    locked_at: Optional[str] = None
    regions_count: StrictInt = Field(default=0, ge=0)


class ExportRequest(_CoreApiModel):
    revision_no: StrictInt = Field(..., ge=1)
    idempotency_key: Optional[str] = None


class ExportResponse(_CoreApiModel):
    export_id: str
    document_id: str
    revision_no: StrictInt = Field(..., ge=1)
    download_url: str
    sha256_checksum: str
    verification_status: VerificationStatus
    created_at: str


class JobStatusResponse(_CoreApiModel):
    job_id: str
    document_id: str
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
    "RevisionStatus",
    "JobType",
    "JobStatus",
    "VerificationStatus",
    "ApiErrorResponse",
    "DocumentUploadResponse",
    "RegionUpdatePayload",
    "ReviewRevisionCreateRequest",
    "ReviewRevisionResponse",
    "ExportRequest",
    "ExportResponse",
    "JobStatusResponse",
]
