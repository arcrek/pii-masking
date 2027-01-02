"""Main FastAPI application for PII Detection & Secure PDF Redaction MVP.

Strictly native-PDF-parser-free (zero PyMuPDF/fitz imports in `api` container):
- Fail-closed startup security validation (`JWT_SECRET_KEY`, `DATABASE_URL`, `COOKIE_SECURE`)
- Global PII/secret-safe logging across root, uvicorn, sqlalchemy, and httpx
- Structured ApiErrorResponse exception handlers aligned with `frontend/apiClient.js`
- Authenticated cookie + double-submit CSRF routes (`/api/v1/auth/*`, `/health`, `/ready`)
- Production static SPA serving for compiled `frontend/dist`
"""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

import anyio
from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy.engine import Engine
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import cookie_parser
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.routes.auth import router as auth_router
from app.api.routes.documents import router as documents_router
from app.api.routes.exports import router as exports_router
from app.api.routes.health import router as health_router
from app.api.routes.review import router as review_router
from app.contracts.api import ApiErrorResponse
from app.db.session import create_db_engine, create_session_factory
from app.security.auth_db import DbLoginRateLimiter, DbSessionService
from app.security.csrf import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    compare_csrf_tokens,
    verify_request_origin,
)
from app.security.errors import ApiException
from app.storage.local_store import LocalDocumentStore
from config.logger import configure_global_logging, get_logger, scrub_log_text
from config.system_config import SystemConfig, get_config

_SPA_RESERVED_PREFIXES = ("api/", "api", "health", "ready", "metrics")
_SPA_CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)
_SPA_BASE_SECURITY_HEADERS: Dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}
_SPA_HTML_SECURITY_HEADERS: Dict[str, str] = {
    **_SPA_BASE_SECURITY_HEADERS,
    "Cache-Control": "no-store",
    "Content-Security-Policy": _SPA_CSP_POLICY,
}
_MULTIPART_FRAMING_OVERHEAD_BYTES = 1024 * 1024  # 1 MiB headroom for multipart headers/boundaries
_DEFAULT_API_BODY_LIMIT_BYTES = 4 * 1024 * 1024  # 4 MiB hard ceiling for non-upload JSON APIs


class RequestBodyLimitMiddleware:
    """Outermost ASGI middleware bounding request body size before Starlette spools multipart/JSON.

    Also verifies the session JWT signature/claims and double-submit CSRF token on
    `POST /api/v1/documents` before reading multipart bodies so unauthenticated or
    CSRF-lacking callers cannot exhaust `/tmp` via SpooledTemporaryFile.
    """

    def __init__(self, app: ASGIApp, *, config: Optional[SystemConfig] = None) -> None:
        self.app = app
        self._explicit_config = config

    def _get_config(self, scope: Scope) -> Optional[SystemConfig]:
        app_obj = scope.get("app")
        state = getattr(app_obj, "state", None)
        return getattr(state, "config", None) or self._explicit_config

    def _get_max_upload_bytes(self, scope: Scope) -> int:
        cfg = self._get_config(scope)
        max_mb = cfg.max_file_size_mb if cfg is not None else 25
        return max_mb * 1024 * 1024 + _MULTIPART_FRAMING_OVERHEAD_BYTES

    @staticmethod
    async def _send_json_error(
        send: Send,
        *,
        status_code: int,
        error_code: str,
        message: str,
    ) -> None:
        payload = json.dumps(
            ApiErrorResponse(error_code=error_code, message=message).to_dict()
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status_code,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(payload)).encode("ascii")),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": payload, "more_body": False})

    @staticmethod
    def _extract_cookies(scope: Scope) -> Dict[str, str]:
        cookies: Dict[str, str] = {}
        for raw_name, raw_val in scope.get("headers", []):
            if raw_name.lower() == b"cookie":
                cookie_str = raw_val.decode("latin-1", errors="ignore")
                cookies.update(cookie_parser(cookie_str))
        return cookies

    @staticmethod
    def _get_header(scope: Scope, target_name: bytes) -> str:
        for raw_name, raw_val in scope.get("headers", []):
            if raw_name.lower() == target_name:
                return raw_val.decode("latin-1", errors="ignore").strip()
        return ""

    def _check_upload_preauth_sync(self, scope: Scope) -> Optional[tuple[int, str, str]]:
        """Validate active/non-revoked DB session, Origin/Sec-Fetch-Site, and CSRF before multipart parsing."""
        cookies = self._extract_cookies(scope)
        token = cookies.get(SESSION_COOKIE_NAME, "").strip()
        if not token:
            return (401, "AUTHENTICATION_REQUIRED", "Authentication is required.")

        cfg = self._get_config(scope)
        app_obj = scope.get("app")
        state = getattr(app_obj, "state", None)
        session_factory = getattr(state, "session_factory", None)
        session_service: Optional[DbSessionService] = getattr(state, "session_service", None)
        if cfg is None or session_factory is None or session_service is None:
            return (503, "SERVICE_UNAVAILABLE", "Authentication service unavailable.")

        try:
            with session_factory() as db:
                session_service.authenticate_token(db, token)
        except ApiException as exc:
            return (exc.status_code, exc.error_code, exc.message)
        except Exception as exc:
            logger = get_logger("app.main", scrub_pii=cfg.safe_logging)
            logger.error("upload_preauth_db_error exc_type=%s", type(exc).__name__)
            return (503, "SERVICE_UNAVAILABLE", "Authentication service temporarily unavailable.")

        try:
            verify_request_origin(Request(scope), cfg)
        except ApiException as exc:
            return (exc.status_code, exc.error_code, exc.message)

        csrf_cookie = cookies.get(CSRF_COOKIE_NAME, "").strip()
        csrf_header = self._get_header(scope, CSRF_HEADER_NAME.lower().encode("ascii"))
        if not compare_csrf_tokens(csrf_cookie, csrf_header):
            return (403, "CSRF_VALIDATION_FAILED", "Missing or invalid CSRF token.")

        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        if method in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        is_upload = method == "POST" and path.rstrip("/") == "/api/v1/documents"

        # Block unauthenticated/revoked/cross-origin/CSRF-lacking multipart spooling before reading any body bytes
        if is_upload:
            preauth_err = await anyio.to_thread.run_sync(self._check_upload_preauth_sync, scope)
            if preauth_err is not None:
                status_code, error_code, message = preauth_err
                await self._send_json_error(
                    send,
                    status_code=status_code,
                    error_code=error_code,
                    message=message,
                )
                return

        limit_bytes = (
            self._get_max_upload_bytes(scope) if is_upload else _DEFAULT_API_BODY_LIMIT_BYTES
        )

        # Reject immediately if Content-Length header is invalid or exceeds limit
        for raw_name, raw_val in scope.get("headers", []):
            if raw_name.lower() == b"content-length":
                try:
                    declared = int(raw_val.decode("ascii").strip())
                except ValueError:
                    await self._send_json_error(
                        send,
                        status_code=400,
                        error_code="BAD_REQUEST",
                        message="Invalid Content-Length header.",
                    )
                    return
                if declared < 0 or declared > limit_bytes:
                    await self._send_json_error(
                        send,
                        status_code=413,
                        error_code="PAYLOAD_TOO_LARGE",
                        message="Request payload exceeds maximum allowed size.",
                    )
                    return

        received_bytes = 0
        response_started = False
        limit_exceeded = False

        async def limited_receive() -> Message:
            nonlocal received_bytes, limit_exceeded
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                received_bytes += len(chunk)
                if received_bytes > limit_bytes:
                    limit_exceeded = True
                    raise StarletteHTTPException(
                        status_code=413,
                        detail="Request payload exceeds maximum allowed size.",
                    )
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if limit_exceeded:
                # Suppress any downstream 400/500 response if FastAPI swallowed the body-limit error
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except StarletteHTTPException:
            if not limit_exceeded:
                raise

        if limit_exceeded and not response_started:
            await self._send_json_error(
                send,
                status_code=413,
                error_code="PAYLOAD_TOO_LARGE",
                message="Request payload exceeds maximum allowed size.",
            )


def _resolve_default_frontend_dist() -> Path:
    repo_dist = Path(__file__).resolve().parent.parent / "frontend" / "dist"
    if repo_dist.is_dir():
        return repo_dist
    return Path("/app/frontend/dist")


def _status_to_error_code(status_code: int) -> str:
    mapping = {
        400: "BAD_REQUEST",
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        405: "METHOD_NOT_ALLOWED",
        409: "CONFLICT",
        413: "PAYLOAD_TOO_LARGE",
        422: "VALIDATION_ERROR",
        429: "TOO_MANY_REQUESTS",
        503: "SERVICE_UNAVAILABLE",
    }
    return mapping.get(status_code, "HTTP_ERROR")


def _error_response(
    *,
    status_code: int,
    error_code: str,
    message: str,
    details: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> JSONResponse:
    safe_msg = scrub_log_text(message, scrub_pii=True)[:2000] or "Request failed."
    body = ApiErrorResponse(
        error_code=error_code[:64],
        message=safe_msg,
        details=details,
    ).to_dict()
    return JSONResponse(status_code=status_code, content=body, headers=headers or None)


def create_app(
    config: Optional[SystemConfig] = None,
    *,
    engine: Optional[Engine] = None,
    frontend_dist_dir: Optional[Path] = None,
    extra_routers: Optional[List[APIRouter]] = None,
) -> FastAPI:
    """Create and configure the main API FastAPI application."""

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        cfg = config or get_config()
        configure_global_logging(level=logging.INFO, scrub_pii=cfg.safe_logging)
        logger = get_logger("app.main", scrub_pii=cfg.safe_logging)

        cfg.validate_startup_security(
            require_jwt=True,
            require_ml_token=False,
            require_database_url=engine is None,
            require_cookie_secure=True,
        )

        owned_engine = engine is None
        active_engine = engine if engine is not None else create_db_engine(cfg.database_url)
        application.state.config = cfg
        application.state.engine = active_engine
        application.state.session_factory = create_session_factory(active_engine)
        application.state.rate_limiter = DbLoginRateLimiter()
        application.state.session_service = DbSessionService(cfg)
        application.state.document_store = LocalDocumentStore(
            storage_root=cfg.storage_root,
            temp_storage_dir=cfg.temp_storage_dir,
        )

        logger.info(
            "api_startup env=%s version=%s api_version=%s",
            cfg.app_env,
            cfg.system_version,
            cfg.api_version,
        )
        try:
            yield
        finally:
            if owned_engine:
                active_engine.dispose()
            logger.info("api_shutdown")

    application = FastAPI(
        title="PII Masking API",
        version=(config.system_version if config is not None else "0.1.0"),
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    application.add_middleware(RequestBodyLimitMiddleware, config=config)

    @application.exception_handler(ApiException)
    async def api_exception_handler(request: Request, exc: ApiException) -> JSONResponse:
        return _error_response(
            status_code=exc.status_code,
            error_code=exc.error_code,
            message=exc.message,
            details=exc.details,
            headers=exc.headers,
        )

    @application.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        raw_detail = exc.detail if isinstance(exc.detail, str) else "Request failed."
        return _error_response(
            status_code=exc.status_code,
            error_code=_status_to_error_code(exc.status_code),
            message=raw_detail,
        )

    @application.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        cfg = getattr(request.app.state, "config", None)
        scrub = cfg.safe_logging if cfg is not None else True
        logger = get_logger("app.main", scrub_pii=scrub)

        sanitized_errors: List[Dict[str, Any]] = []
        for err in exc.errors()[:25]:
            sanitized_loc = [
                part
                if isinstance(part, int)
                else scrub_log_text(str(part)[:4096], scrub_pii=True)[:128]
                for part in err.get("loc", [])
            ]
            sanitized_errors.append(
                {
                    "loc": sanitized_loc,
                    "msg": scrub_log_text(
                        str(err.get("msg", "Invalid input"))[:4096], scrub_pii=True
                    )[:256],
                    "type": str(err.get("type", "value_error"))[:64],
                }
            )
        logger.warning(
            "api_validation_failed path=%s error_count=%d",
            request.url.path,
            len(sanitized_errors),
        )
        return _error_response(
            status_code=422,
            error_code="VALIDATION_ERROR",
            message="Request validation failed.",
            details={"errors": sanitized_errors},
        )

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        cfg = getattr(request.app.state, "config", None)
        scrub = cfg.safe_logging if cfg is not None else True
        logger = get_logger("app.main", scrub_pii=scrub)
        logger.error("api_unhandled_error path=%s exc_type=%s", request.url.path, type(exc).__name__)
        return _error_response(
            status_code=500,
            error_code="INTERNAL_SERVER_ERROR",
            message="Internal server error.",
        )

    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(documents_router)
    application.include_router(exports_router)
    application.include_router(review_router)
    for router in extra_routers or ():
        application.include_router(router)

    dist_dir = (frontend_dist_dir or _resolve_default_frontend_dist()).resolve()
    index_html = dist_dir / "index.html"
    if index_html.is_file():

        def _spa_file_response(file_path: Path, *, is_html: bool) -> FileResponse:
            headers = _SPA_HTML_SECURITY_HEADERS if is_html else _SPA_BASE_SECURITY_HEADERS
            return FileResponse(file_path, headers=headers)

        @application.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str) -> Response:
            normalized = full_path.lstrip("/")
            if normalized in _SPA_RESERVED_PREFIXES or normalized.startswith("api/"):
                return _error_response(
                    status_code=404,
                    error_code="NOT_FOUND",
                    message="Endpoint not found.",
                )
            if normalized:
                candidate = (dist_dir / normalized).resolve()
                if not candidate.is_relative_to(dist_dir):
                    return _error_response(
                        status_code=404,
                        error_code="NOT_FOUND",
                        message="Resource not found.",
                    )
                if candidate.is_file():
                    return _spa_file_response(
                        candidate,
                        is_html=candidate.suffix.lower() in (".html", ".htm"),
                    )
                if candidate.is_dir():
                    nested_index = (candidate / "index.html").resolve()
                    if nested_index.is_relative_to(dist_dir) and nested_index.is_file():
                        return _spa_file_response(nested_index, is_html=True)
            return _spa_file_response(index_html, is_html=True)

    return application


app = create_app()
