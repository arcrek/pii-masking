"""Double-submit CSRF protection and Origin/Sec-Fetch-Site validation (BE-02 / R2.3)."""

from __future__ import annotations

import hmac
import secrets
from urllib.parse import urlsplit

from fastapi import Request

from app.security.errors import ApiException
from config.system_config import SystemConfig

SESSION_COOKIE_NAME = "access_token"
CSRF_COOKIE_NAME = "csrf_token"
CSRF_HEADER_NAME = "X-CSRF-Token"

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def generate_csrf_token() -> str:
    """Generate a URL-safe printable ASCII CSRF token matching frontend/apiClient.js."""
    return secrets.token_urlsafe(32)


def _normalize_origin(raw: str) -> str:
    parsed = urlsplit(raw.strip())
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _is_same_origin(request: Request, origin: str) -> bool:
    req_scheme = request.url.scheme.lower()
    host_header = request.headers.get("host", "").strip().lower()
    if not host_header:
        host_header = request.url.netloc.lower()
    expected = f"{req_scheme}://{host_header}"
    return origin == expected


def verify_request_origin(request: Request, config: SystemConfig) -> None:
    """Validate Origin / Sec-Fetch-Site headers to block cross-site state-changing requests."""
    if request.method.upper() in _SAFE_METHODS:
        return

    origin_header = request.headers.get("origin")
    if origin_header is not None:
        normalized = _normalize_origin(origin_header)
        allowed = {_normalize_origin(item) for item in config.allowed_origins}
        if not normalized or (not _is_same_origin(request, normalized) and normalized not in allowed):
            raise ApiException(
                status_code=403,
                error_code="CSRF_ORIGIN_REJECTED",
                message="Cross-origin request rejected.",
            )
        return

    sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
    if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
        raise ApiException(
            status_code=403,
            error_code="CSRF_ORIGIN_REJECTED",
            message="Cross-site request rejected.",
        )


def verify_csrf(request: Request) -> None:
    """FastAPI dependency enforcing Origin/Sec-Fetch-Site and double-submit CSRF token match."""
    if request.method.upper() in _SAFE_METHODS:
        return

    config: SystemConfig = request.app.state.config
    verify_request_origin(request, config)

    cookie_token = request.cookies.get(CSRF_COOKIE_NAME, "").strip()
    header_token = request.headers.get(CSRF_HEADER_NAME, "").strip()
    if not cookie_token or not header_token or not hmac.compare_digest(cookie_token, header_token):
        raise ApiException(
            status_code=403,
            error_code="CSRF_VALIDATION_FAILED",
            message="Missing or invalid CSRF token.",
        )
