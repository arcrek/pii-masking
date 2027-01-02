"""Double-submit CSRF protection and Origin/Sec-Fetch-Site validation (BE-02 / R2.3)."""

from __future__ import annotations

import hmac
import secrets
from urllib.parse import urlsplit

from fastapi import Request

from app.security.auth_db import is_trusted_proxy
from app.security.errors import ApiException
from config.system_config import SystemConfig

SESSION_COOKIE_NAME = "access_token"
CSRF_COOKIE_NAME = "csrf_token"
CSRF_HEADER_NAME = "X-CSRF-Token"

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def generate_csrf_token() -> str:
    """Generate a URL-safe printable ASCII CSRF token matching frontend/apiClient.js."""
    return secrets.token_urlsafe(32)


def compare_csrf_tokens(cookie_token: str, header_token: str) -> bool:
    """Constant-time CSRF token match safe against non-ASCII inputs (never raises TypeError)."""
    if not cookie_token or not header_token:
        return False
    if not cookie_token.isascii() or not header_token.isascii():
        return False
    return hmac.compare_digest(
        cookie_token.encode("utf-8"),
        header_token.encode("utf-8"),
    )


def _normalize_origin(raw: str) -> str:
    stripped = raw.strip()
    if not stripped:
        return ""
    try:
        parsed = urlsplit(stripped)
        port = parsed.port
    except ValueError:
        return ""
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower()
    if (
        scheme not in ("http", "https")
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        return ""
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    host_display = f"[{hostname}]" if ":" in hostname else hostname
    if port is not None:
        return f"{scheme}://{host_display}:{port}"
    return f"{scheme}://{host_display}"


def _resolve_request_scheme(request: Request, config: SystemConfig) -> str:
    scheme = request.url.scheme.lower()
    peer_host = request.client.host if request.client and request.client.host else ""
    if config.trusted_proxy_cidrs and peer_host and is_trusted_proxy(peer_host, config.trusted_proxy_cidrs):
        xfp_values = request.headers.getlist("x-forwarded-proto")
        raw_xfp = ",".join(xfp_values)
        if raw_xfp:
            # Prefer the rightmost proxy-appended proto so client-injected leading values cannot spoof scheme
            parts = [part.strip().lower() for part in raw_xfp.split(",") if part.strip()]
            if parts and parts[-1] in ("http", "https"):
                return parts[-1]
    return scheme


def _is_same_origin(request: Request, origin: str, config: SystemConfig) -> bool:
    req_scheme = _resolve_request_scheme(request, config)
    host_header = request.headers.get("host", "").strip().lower()
    if not host_header:
        host_header = request.url.netloc.lower()
    expected = _normalize_origin(f"{req_scheme}://{host_header}")
    return bool(expected) and origin == expected


def verify_request_origin(request: Request, config: SystemConfig) -> None:
    """Validate Origin / Sec-Fetch-Site headers to block cross-site state-changing requests."""
    if request.method.upper() in _SAFE_METHODS:
        return

    origin_header = request.headers.get("origin")
    if origin_header is not None:
        normalized = _normalize_origin(origin_header)
        allowed = {
            norm for item in config.allowed_origins if (norm := _normalize_origin(item))
        }
        if not normalized or (
            not _is_same_origin(request, normalized, config) and normalized not in allowed
        ):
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
    if not compare_csrf_tokens(cookie_token, header_token):
        raise ApiException(
            status_code=403,
            error_code="CSRF_VALIDATION_FAILED",
            message="Missing or invalid CSRF token.",
        )
