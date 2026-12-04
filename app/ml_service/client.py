"""Typed synchronous HTTP client SDK for the internal ML PII serving service."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any, Dict, List, Optional, Union

import httpx
from pydantic import ValidationError

from app.contracts.ml_service import (
    DetectBlockInput,
    DetectBlockResult,
    DetectResponse,
    HealthResponse,
    LangHint,
    ReadyResponse,
)
from config.logger import get_logger
from config.system_config import SystemConfig

_RETRYABLE_STATUS_CODES = frozenset({502, 503, 504})
_RETRYABLE_EXCEPTIONS = (
    httpx.ConnectError,
    httpx.TimeoutException,
    httpx.RemoteProtocolError,
)


class MlServiceError(Exception):
    """Base exception raised for ML serving client errors."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        detail: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


class MlServiceAuthError(MlServiceError):
    """Raised when the ML service rejects caller authentication/authorization (401/403)."""


class MlServiceValidationError(MlServiceError):
    """Raised when the ML service rejects a malformed or out-of-bounds request (400/422)."""


class MlServiceUnavailableError(MlServiceError):
    """Raised when the ML service is unreachable, times out, or returns 502/503/504."""


def _extract_safe_detail(response: httpx.Response) -> Optional[str]:
    """Extract a sanitized error detail string from an ML service JSON error body."""
    try:
        body = response.json()
    except ValueError:
        return f"HTTP {response.status_code}"

    if not isinstance(body, dict):
        return f"HTTP {response.status_code}"

    raw_detail = body.get("detail")
    if isinstance(raw_detail, str) and raw_detail:
        return raw_detail

    if isinstance(raw_detail, list):
        parts: List[str] = []
        for item in raw_detail:
            if isinstance(item, dict):
                loc = ".".join(str(part) for part in item.get("loc", []))
                msg = str(item.get("msg", "Invalid input"))
                parts.append(f"{loc}: {msg}" if loc else msg)
            else:
                parts.append(str(item))
        if parts:
            return "; ".join(parts)

    reason = body.get("reason")
    if isinstance(reason, str) and reason:
        return reason

    return f"HTTP {response.status_code}"


class MlServiceClient:
    """Typed client for calling ml-service over internal HTTP with bounded retries."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        token: Optional[str] = None,
        connect_timeout: float = 5.0,
        read_timeout: float = 30.0,
        max_retries: int = 2,
        retry_backoff_seconds: float = 0.25,
        http_client: Optional[httpx.Client] = None,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        cfg: Optional[SystemConfig] = None
        if base_url is None or token is None:
            cfg = SystemConfig.from_env()

        resolved_base_url = (
            base_url if base_url is not None else (cfg.ml_service_url if cfg else "http://localhost:8001")
        )
        resolved_token = (
            token if token is not None else (cfg.ml_service_token if cfg else "")
        )

        self.base_url = resolved_base_url.rstrip("/")
        self._token = resolved_token.strip()
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff_seconds = max(0.0, float(retry_backoff_seconds))
        self._logger = get_logger("app.ml_service.client", scrub_pii=True)

        if http_client is not None:
            self._client = http_client
            self._owns_client = False
        else:
            timeout = httpx.Timeout(
                connect=connect_timeout,
                read=read_timeout,
                write=read_timeout,
                pool=connect_timeout,
            )
            self._client = httpx.Client(
                base_url=f"{self.base_url}/",
                timeout=timeout,
                transport=transport,
            )
            self._owns_client = True

    def __repr__(self) -> str:
        return (
            f"MlServiceClient(base_url={self.base_url!r}, "
            f"max_retries={self.max_retries})"
        )

    def __enter__(self) -> MlServiceClient:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying httpx.Client if owned by this MlServiceClient."""
        if self._owns_client:
            self._client.close()

    def _build_url(self, path: str) -> str:
        clean_path = path.lstrip("/")
        client_base = str(self._client.base_url).rstrip("/")
        if client_base:
            return f"{client_base}/{clean_path}"
        return f"{self.base_url}/{clean_path}"

    def _build_headers(self, include_auth: bool) -> Dict[str, str]:
        headers: Dict[str, str] = {"Accept": "application/json"}
        if include_auth and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _sleep_backoff(self, attempt: int) -> None:
        delay = self.retry_backoff_seconds * (2 ** attempt)
        if delay > 0:
            time.sleep(delay)

    def _request(
        self,
        method: str,
        path: str,
        *,
        include_auth: bool = False,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> httpx.Response:
        url = self._build_url(path)
        headers = self._build_headers(include_auth=include_auth)

        for attempt in range(self.max_retries + 1):
            try:
                response = self._client.request(
                    method=method,
                    url=url,
                    headers=headers,
                    json=json_body,
                )
            except _RETRYABLE_EXCEPTIONS as exc:
                error_type = type(exc).__name__
                if attempt < self.max_retries:
                    self._logger.warning(
                        "ml_service_retry method=%s path=%s attempt=%d max_retries=%d error_type=%s",
                        method,
                        path,
                        attempt + 1,
                        self.max_retries,
                        error_type,
                    )
                    self._sleep_backoff(attempt)
                    continue
                raise MlServiceUnavailableError(
                    f"ML service unavailable after {attempt + 1} attempt(s): {error_type}",
                    status_code=None,
                    detail=error_type,
                ) from exc
            except httpx.HTTPError as exc:
                error_type = type(exc).__name__
                raise MlServiceError(
                    f"ML service HTTP transport error: {error_type}",
                    status_code=None,
                    detail=error_type,
                ) from exc

            code = response.status_code
            if code in _RETRYABLE_STATUS_CODES:
                detail = _extract_safe_detail(response)
                if attempt < self.max_retries:
                    self._logger.warning(
                        "ml_service_retry method=%s path=%s attempt=%d max_retries=%d status_code=%d",
                        method,
                        path,
                        attempt + 1,
                        self.max_retries,
                        code,
                    )
                    self._sleep_backoff(attempt)
                    continue
                raise MlServiceUnavailableError(
                    f"ML service unavailable (HTTP {code})",
                    status_code=code,
                    detail=detail,
                )

            if code in (401, 403):
                detail = _extract_safe_detail(response)
                raise MlServiceAuthError(
                    f"ML service authentication failed (HTTP {code})",
                    status_code=code,
                    detail=detail,
                )

            if code in (400, 422):
                detail = _extract_safe_detail(response)
                raise MlServiceValidationError(
                    f"ML service rejected request (HTTP {code})",
                    status_code=code,
                    detail=detail,
                )

            if code >= 400:
                detail = _extract_safe_detail(response)
                raise MlServiceError(
                    f"ML service error (HTTP {code})",
                    status_code=code,
                    detail=detail,
                )

            return response

        raise MlServiceUnavailableError("ML service request exhausted retries.")

    def health(self) -> HealthResponse:
        """Query the unauthenticated liveness endpoint GET /health."""
        response = self._request("GET", "/health", include_auth=False)
        try:
            return HealthResponse.model_validate(response.json())
        except (ValueError, ValidationError) as exc:
            raise MlServiceError(
                "Invalid HealthResponse payload from ML service.",
                status_code=response.status_code,
                detail=type(exc).__name__,
            ) from exc

    def ready(self) -> ReadyResponse:
        """Query the unauthenticated readiness endpoint GET /ready.

        Returns ReadyResponse on HTTP 200 and raises MlServiceUnavailableError on 503
        or network/timeout failures.
        """
        response = self._request("GET", "/ready", include_auth=False)
        try:
            return ReadyResponse.model_validate(response.json())
        except (ValueError, ValidationError) as exc:
            raise MlServiceError(
                "Invalid ReadyResponse payload from ML service.",
                status_code=response.status_code,
                detail=type(exc).__name__,
            ) from exc

    def detect_blocks(
        self,
        blocks: Sequence[Union[DetectBlockInput, Dict[str, Any]]],
        request_id: Optional[str] = None,
    ) -> DetectResponse:
        """Run offset-only PII detection over a batch of text blocks via POST /v1/detect."""
        serialized_blocks: List[Dict[str, Any]] = []
        for block in blocks:
            if isinstance(block, DetectBlockInput):
                serialized_blocks.append(block.model_dump(mode="json"))
            elif isinstance(block, Mapping):
                serialized_blocks.append(dict(block))
            else:
                raise MlServiceValidationError(
                    "Each block must be a DetectBlockInput or mapping.",
                    status_code=None,
                    detail=f"Unsupported block type: {type(block).__name__}",
                )

        payload: Dict[str, Any] = {"blocks": serialized_blocks}
        if request_id is not None:
            payload["request_id"] = request_id

        response = self._request(
            "POST",
            "/v1/detect",
            include_auth=True,
            json_body=payload,
        )
        try:
            return DetectResponse.model_validate(response.json())
        except (ValueError, ValidationError) as exc:
            raise MlServiceError(
                "Invalid DetectResponse payload from ML service.",
                status_code=response.status_code,
                detail=type(exc).__name__,
            ) from exc

    def detect_text(
        self,
        text: str,
        block_id: str = "block-0",
        lang_hint: LangHint = "auto",
        request_id: Optional[str] = None,
    ) -> DetectBlockResult:
        """Convenience wrapper around detect_blocks for a single text block."""
        try:
            block = DetectBlockInput(
                block_id=block_id,
                text=text,
                lang_hint=lang_hint,
            )
        except ValidationError as exc:
            parts: List[str] = []
            for err in exc.errors():
                loc = ".".join(str(part) for part in err.get("loc", []))
                msg = str(err.get("msg", "Invalid input"))
                parts.append(f"{loc}: {msg}" if loc else msg)
            detail = "; ".join(parts) or "Invalid detect_text parameters."
            raise MlServiceValidationError(
                "Invalid detect_text request parameters.",
                status_code=None,
                detail=detail,
            ) from None

        response = self.detect_blocks(
            blocks=[block],
            request_id=request_id,
        )
        if not response.results:
            raise MlServiceError(
                "ML service returned an empty results list for detect_text.",
                status_code=200,
            )
        return response.results[0]
