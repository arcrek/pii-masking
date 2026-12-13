"""PII-free data contracts for the independent PDF verification engine (VER-01..VER-03)."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any, Dict, Iterable, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.contracts.api import VerificationStatus
from app.contracts.geometry import VisualRect

VERIFIER_VERSION = "1.0.0"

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
    "VerificationFinding",
    "CheckResult",
    "VerificationSummary",
    "combine_statuses",
    "sanitize_region_id",
    "sha256_text",
]
