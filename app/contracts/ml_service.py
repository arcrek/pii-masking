"""Pydantic v2 HTTP contracts for the internal ML inference service."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_DETECT_BLOCKS = 64
MAX_CHARS_PER_BLOCK = 50_000
MAX_TOTAL_CHARS = 250_000

LangHint = Literal["auto", "vi", "en", "mixed"]


class DetectBlockInput(BaseModel):
    """Single text block submitted for PII detection."""

    model_config = ConfigDict(extra="forbid")

    block_id: str = Field(..., min_length=1, max_length=128)
    text: str = Field(..., max_length=MAX_CHARS_PER_BLOCK)
    lang_hint: LangHint = "auto"


class DetectRequest(BaseModel):
    """Batch PII detection request payload."""

    model_config = ConfigDict(extra="forbid")

    request_id: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9._:/-]+$",
    )
    blocks: List[DetectBlockInput] = Field(..., min_length=1, max_length=MAX_DETECT_BLOCKS)

    @model_validator(mode="after")
    def _validate_blocks(self) -> DetectRequest:
        total_chars = sum(len(block.text) for block in self.blocks)
        if total_chars > MAX_TOTAL_CHARS:
            raise ValueError(
                f"Total character count across blocks ({total_chars}) exceeds maximum of {MAX_TOTAL_CHARS}."
            )

        seen_ids: set[str] = set()
        for block in self.blocks:
            if block.block_id in seen_ids:
                raise ValueError("Duplicate block_id values are not allowed.")
            seen_ids.add(block.block_id)

        return self


class DetectedSpanDTO(BaseModel):
    """Offset-only detected PII span DTO (strictly omits raw span text)."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    entity_id: str
    start: int = Field(..., ge=0)
    end: int = Field(..., gt=0)
    raw_label: str
    canonical_group: str
    score: float
    source: str
    model_version: str
    attribution: Optional[Dict[str, Any]] = None

    @model_validator(mode="after")
    def _validate_span_bounds(self) -> DetectedSpanDTO:
        if self.end <= self.start:
            raise ValueError(f"Span end ({self.end}) must be strictly greater than start ({self.start}).")
        return self


class DetectBlockResult(BaseModel):
    """Detection output for a single input block."""

    model_config = ConfigDict(extra="forbid")

    block_id: str
    detected_lang: str
    spans: List[DetectedSpanDTO] = Field(default_factory=list)


class DetectResponse(BaseModel):
    """Batch PII detection response payload."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    request_id: str
    model_version: str
    degraded: bool = False
    results: List[DetectBlockResult]


class HealthResponse(BaseModel):
    """Liveness probe response for the ML inference service."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    service: str = "ml-service"
    version: str


class ReadyResponse(BaseModel):
    """Readiness probe response reporting model loading status."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    status: Literal["ready", "not_ready"]
    ready: bool
    degraded: bool
    loaded_models: List[str]
    model_version: str
    reason: Optional[str] = None
