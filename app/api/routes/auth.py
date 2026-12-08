"""Authentication and session lifecycle routes (/api/v1/auth/* — BE-01, BE-02)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.contracts.api import AuthSessionResponse, LoginRequest, UserInfoResponse
from app.db.session import get_db
from app.security.audit import record_audit_event
from app.security.auth_db import DbLoginRateLimiter, DbSessionService, extract_client_ip
from app.security.csrf import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    generate_csrf_token,
    verify_csrf,
    verify_request_origin,
)
from app.security.errors import ApiException
from app.security.rbac import AuthenticatedContext, get_current_user
from config.system_config import SystemConfig

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _set_auth_cookies(
    response: Response,
    *,
    access_token: str,
    csrf_token: str,
    max_age: int,
    secure: bool,
) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=access_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=max_age,
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        secure=secure,
        samesite="lax",
        max_age=max_age,
        path="/",
    )


def _clear_auth_cookies(response: Response, *, secure: bool) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=secure,
        samesite="lax",
    )
    response.delete_cookie(
        key=CSRF_COOKIE_NAME,
        path="/",
        httponly=False,
        secure=secure,
        samesite="lax",
    )


def _set_no_store_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


@router.post("/login", response_model=AuthSessionResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> AuthSessionResponse:
    """Authenticate demo account, issue HttpOnly session cookie + double-submit CSRF cookie."""
    cfg: SystemConfig = request.app.state.config
    verify_request_origin(request, cfg)
    _set_no_store_headers(response)

    rate_limiter: DbLoginRateLimiter = request.app.state.rate_limiter
    session_service: DbSessionService = request.app.state.session_service
    client_ip = extract_client_ip(request, cfg.trusted_proxy_cidrs)

    # Atomically reserve attempt slot BEFORE slow Argon2id verification to prevent TOCTOU burst bypass
    is_locked, attempt_count, retry_after = rate_limiter.reserve_attempt(
        db, payload.username, client_ip
    )
    if is_locked:
        record_audit_event(
            db,
            action="AUTH_LOGIN_BLOCKED",
            resource_type="auth",
            status="BLOCKED",
            metadata={"reason": "rate_limited"},
        )
        raise ApiException(
            status_code=429,
            error_code="TOO_MANY_ATTEMPTS",
            message="Too many failed login attempts. Please try again later.",
            details={"retry_after_seconds": retry_after or 60},
            headers={"Retry-After": str(retry_after or 60), "Cache-Control": "no-store"},
        )

    user = session_service.verify_user_credentials(db, payload.username, payload.password)
    if user is None:
        now_locked = attempt_count >= rate_limiter.max_attempts
        record_audit_event(
            db,
            action="AUTH_LOGIN_FAILED",
            resource_type="auth",
            status="FAILED",
            metadata={"locked": now_locked},
        )
        raise ApiException(
            status_code=401,
            error_code="INVALID_CREDENTIALS",
            message="Invalid username or password.",
            headers={"Cache-Control": "no-store"},
        )

    rate_limiter.record_success(db, payload.username, client_ip)
    user_agent = request.headers.get("user-agent", "")
    access_token, session_row, expires_in = session_service.create_session(
        db,
        user=user,
        ip_address=client_ip,
        user_agent=user_agent,
    )
    csrf_token = generate_csrf_token()
    _set_auth_cookies(
        response,
        access_token=access_token,
        csrf_token=csrf_token,
        max_age=expires_in,
        secure=cfg.cookie_secure,
    )
    record_audit_event(
        db,
        action="AUTH_LOGIN_SUCCESS",
        resource_type="session",
        resource_id=session_row.id,
        user_id=user.id,
        status="SUCCESS",
    )

    return AuthSessionResponse(
        user=UserInfoResponse(
            user_id=user.id,
            username=user.username,
            role=user.role,
            is_active=user.is_active,
        ),
        expires_in=expires_in,
        csrf_token=csrf_token,
    )


@router.post("/logout", status_code=204, dependencies=[Depends(verify_csrf)])
def logout(
    request: Request,
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Revoke the active session server-side and clear auth + CSRF cookies."""
    cfg: SystemConfig = request.app.state.config
    session_service: DbSessionService = request.app.state.session_service
    session_service.revoke_session(db, current.session.token_jti)
    record_audit_event(
        db,
        action="AUTH_LOGOUT",
        resource_type="session",
        resource_id=current.session.id,
        user_id=current.user.id,
        status="SUCCESS",
    )
    resp = Response(status_code=204)
    _set_no_store_headers(resp)
    _clear_auth_cookies(resp, secure=cfg.cookie_secure)
    return resp


@router.get("/me", response_model=UserInfoResponse)
def me(
    request: Request,
    response: Response,
    current: AuthenticatedContext = Depends(get_current_user),
) -> UserInfoResponse:
    """Return the authenticated user's profile and refresh CSRF cookie if absent."""
    cfg: SystemConfig = request.app.state.config
    _set_no_store_headers(response)
    if not request.cookies.get(CSRF_COOKIE_NAME, "").strip():
        response.set_cookie(
            key=CSRF_COOKIE_NAME,
            value=generate_csrf_token(),
            httponly=False,
            secure=cfg.cookie_secure,
            samesite="lax",
            max_age=cfg.access_token_expire_minutes * 60,
            path="/",
        )
    return UserInfoResponse(
        user_id=current.user.id,
        username=current.user.username,
        role=current.user.role,
        is_active=current.user.is_active,
    )
