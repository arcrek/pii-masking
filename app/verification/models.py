"""PII-free data contracts for the independent PDF verification engine (VER-01..VER-06)."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.contracts.api import VerificationStatus
from app.contracts.geometry import VisualRect

VERIFIER_VERSION = "2.0.0"

CANONICAL_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_HASHED_REGION_ID_RE = re.compile(r"^sha256:[0-9a-f]{16}$")


def sha256_text(text: str) -> str:
    """Return a SHA-256 hex digest of UTF-8 text without retaining plaintext."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sanitize_region_id(region_id: Optional[str]) -> Optional[str]:
    """Allow only canonical UUIDs verbatim; hash all other inputs exactly once."""
    if region_id is None:
        return None
    if CANONICAL_UUID_RE.fullmatch(region_id):
        return region_id
    return f"sha256:{sha256_text(region_id)[:16]}"


def combine_statuses(statuses: Iterable[VerificationStatus]) -> VerificationStatus:
    """Aggregate verification statuses fail-closed (FAIL > INCONCLUSIVE > PASS)."""
    collected = list(statuses)
    if not collected:
        return "INCONCLUSIVE"
    if any(status == "FAIL" for status in collected):
        return "FAIL"
    if any(status == "INCONCLUSIVE" for status in collected):
        return "INCONCLUSIVE"
    if all(status == "PASS" for status in collected):
        return "PASS"
    return "INCONCLUSIVE"


class RedactionTarget(BaseModel):
    """Single redacted region target in visual top-left CropBox coordinates."""

    model_config = ConfigDict(extra="forbid")

    region_id: str = Field(..., min_length=1, max_length=128)
    page_number: int = Field(..., ge=1)
    rect: VisualRect
    expected_removed_hashes: List[str] = Field(default_factory=list)

    @field_validator("region_id")
    @classmethod
    def _validate_region_id(cls, value: str) -> str:
        if not value.strip() or not all(0x20 <= ord(ch) <= 0x7E for ch in value):
            raise ValueError(
                "region_id must be non-empty printable ASCII without control characters."
            )
        return value

    @field_validator("rect")
    @classmethod
    def _validate_positive_finite_rect(cls, value: VisualRect) -> VisualRect:
        coords = (value.x0, value.y0, value.x1, value.y1)
        if not all(math.isfinite(coord) for coord in coords):
            raise ValueError("Target rectangle coordinates must be finite.")
        if value.x1 <= value.x0 or value.y1 <= value.y0:
            raise ValueError(
                "Target rectangle must have strictly positive width and height (x1 > x0, y1 > y0)."
            )
        return value


class VerificationFinding(BaseModel):
    """PII-free finding emitted by an independent verification check."""

    model_config = ConfigDict(extra="forbid")

    check_code: str = Field(..., min_length=1, max_length=32)
    category: str = Field(..., min_length=1, max_length=64)
    page_number: Optional[int] = Field(default=None, ge=1)
    region_id: Optional[str] = Field(default=None, max_length=128)
    object_path: Optional[str] = Field(default=None, max_length=512)
    char_count: int = Field(default=0, ge=0)
    text_sha256: Optional[str] = Field(default=None, max_length=64)
    detail: str = Field(default="", max_length=500)

    @field_validator("region_id")
    @classmethod
    def _validate_finding_region_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if CANONICAL_UUID_RE.fullmatch(value) or _HASHED_REGION_ID_RE.fullmatch(value):
            return value
        raise ValueError(
            "VerificationFinding.region_id must be a canonical UUID or a sanitized "
            "sha256:<16hex> digest."
        )


class CheckResult(BaseModel):
    """Structured PII-free result of a single verification check (e.g., VER-01, VER-03)."""

    model_config = ConfigDict(extra="forbid")

    check_code: str = Field(..., min_length=1, max_length=32)
    status: VerificationStatus
    leak_count: int = Field(default=0, ge=0)
    findings: List[VerificationFinding] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize check result to a JSON-compatible dictionary."""
        return self.model_dump(mode="json")


class ExpectedPageSpec(BaseModel):
    """Expected pre-redaction page geometry contract for VER-04 integrity checks.

    Accepts both ``rotation`` and ``rotation_deg`` (used by DocumentPageORM / BE-06
    export_stage.py) on input while serializing canonically as ``rotation``.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    page_number: int = Field(..., ge=1)
    visual_width: float = Field(..., gt=0.0)
    visual_height: float = Field(..., gt=0.0)
    rotation: int = Field(
        default=0,
        validation_alias=AliasChoices("rotation", "rotation_deg"),
    )
    user_unit: float = Field(default=1.0, gt=0.0)
    cropbox: Optional[Tuple[float, float, float, float]] = None
    mediabox: Optional[Tuple[float, float, float, float]] = None

    @model_validator(mode="before")
    @classmethod
    def _reject_conflicting_rotation_aliases(cls, data: Any) -> Any:
        if (
            isinstance(data, dict)
            and "rotation" in data
            and "rotation_deg" in data
            and data["rotation"] != data["rotation_deg"]
        ):
            raise ValueError("Conflicting values supplied for rotation and rotation_deg.")
        return data

    @field_validator("visual_width", "visual_height", "user_unit")
    @classmethod
    def _validate_positive_finite(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0:
            raise ValueError("Page dimension and user_unit values must be positive finite floats.")
        return float(value)

    @field_validator("rotation")
    @classmethod
    def _validate_rotation(cls, value: int) -> int:
        if isinstance(value, bool) or value % 90 != 0:
            raise ValueError("Page rotation must be a multiple of 90 degrees.")
        return int(value) % 360

    @field_validator("cropbox", "mediabox")
    @classmethod
    def _validate_box(
        cls, value: Optional[Tuple[float, float, float, float]]
    ) -> Optional[Tuple[float, float, float, float]]:
        if value is None:
            return None
        if not all(math.isfinite(coord) for coord in value):
            raise ValueError("PDF box coordinates must be finite.")
        if value[2] <= value[0] or value[3] <= value[1]:
            raise ValueError("PDF box must have strictly positive width and height.")
        return value


class RejectedRegionSpec(BaseModel):
    """PII-free fingerprint of a user-rejected span for VER-06 1-to-1 suppression.

    Supports two fail-closed anchoring modes:
    1. Content-hash anchor (``context_sha256`` and/or ``page_content_sha256``): enforces
       that the surrounding window or entire page text is unchanged post-redaction.
    2. LOCKED review-region DB anchor (``region_id`` + ``canonical_group``): directly
       constructible from ``ReviewRegionORM(status='REJECTED')`` + ``DetectedEntityORM.text_hash``
       in ``export_stage.py`` on pages that mix ``ACCEPTED`` redactions (which mutate page
       and nearby context hashes) with ``REJECTED`` spans, while still enforcing strict
       per-page 1-to-1 suppression deduplicated by ``(page_number, region_id)``.
    """

    model_config = ConfigDict(extra="forbid")

    page_number: int = Field(..., ge=1)
    text_sha256: str = Field(..., min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    region_id: Optional[str] = Field(default=None, max_length=128)
    canonical_group: Optional[str] = Field(default=None, max_length=64)
    context_sha256: Optional[str] = Field(
        default=None, min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$"
    )
    page_content_sha256: Optional[str] = Field(
        default=None, min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$"
    )

    @field_validator("region_id")
    @classmethod
    def _validate_optional_region_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if not value.strip() or not all(0x20 <= ord(ch) <= 0x7E for ch in value):
            raise ValueError(
                "region_id must be non-empty printable ASCII without control characters."
            )
        return value

    @field_validator("canonical_group")
    @classmethod
    def _validate_optional_canonical_group(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned or not all(0x20 <= ord(ch) <= 0x7E for ch in cleaned):
            raise ValueError(
                "canonical_group must be non-empty printable ASCII without control characters."
            )
        return cleaned

    @model_validator(mode="after")
    def _require_rejection_anchor(self) -> RejectedRegionSpec:
        has_content_anchor = (
            self.context_sha256 is not None or self.page_content_sha256 is not None
        )
        has_db_region_anchor = (
            self.region_id is not None and self.canonical_group is not None
        )
        if not (has_content_anchor or has_db_region_anchor):
            raise ValueError(
                "RejectedRegionSpec requires context_sha256/page_content_sha256 "
                "or both region_id and canonical_group to anchor 1-to-1 suppression."
            )
        return self


class ExtractedPageText(BaseModel):
    """Transient sandbox-extracted page text payload for parent-side VER-06 rescanning.

    Must never be persisted in VerificationFinding, logs, or VerificationReportORM.details.
    """

    model_config = ConfigDict(extra="forbid")

    page_number: int = Field(..., ge=1)
    text: str = Field(default="")


class VerificationSummary(BaseModel):
    """Aggregated PII-free verification summary compatible with VerificationReportORM.details."""

    model_config = ConfigDict(extra="forbid")

    overall_status: VerificationStatus
    checks: Dict[str, CheckResult] = Field(default_factory=dict)
    verifier_version: str = Field(default=VERIFIER_VERSION, min_length=1, max_length=32)

    def to_report_details(self) -> Dict[str, Any]:
        """Return a JSON-serializable PII-free dict for VerificationReportORM.details."""
        return {
            "verifier_version": self.verifier_version,
            "overall_status": self.overall_status,
            "total_leak_count": sum(check.leak_count for check in self.checks.values()),
            "checks": {
                code: check.model_dump(mode="json")
                for code, check in self.checks.items()
            },
        }


__all__ = [
    "VERIFIER_VERSION",
    "CANONICAL_UUID_RE",
    "VerificationStatus",
    "RedactionTarget",
    "ExpectedPageSpec",
    "RejectedRegionSpec",
    "ExtractedPageText",
    "VerificationFinding",
    "CheckResult",
    "VerificationSummary",
    "combine_statuses",
    "sanitize_region_id",
    "sha256_text",
]
