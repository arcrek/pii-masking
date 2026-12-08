"""Authenticated principal resolution and Owner RBAC enforcement (BE-02, BE-03 P0)."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.db.models import DocumentORM, SessionORM, UserORM
from app.db.session import get_db
from app.security.audit import record_audit_event
from app.security.auth_db import DbSessionService
from app.security.csrf import SESSION_COOKIE_NAME
from app.security.errors import ApiException


@dataclass(frozen=True)
class AuthenticatedContext:
    """Verified user and active server-side session for the current request."""

    user: UserORM
    session: SessionORM


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> AuthenticatedContext:
    """Resolve and verify the active session from the HttpOnly session cookie."""
    token = request.cookies.get(SESSION_COOKIE_NAME, "").strip()
    if not token:
        raise ApiException(
            status_code=401,
            error_code="AUTHENTICATION_REQUIRED",
            message="Authentication is required.",
        )

    session_service: DbSessionService = request.app.state.session_service
    user, session_row = session_service.authenticate_token(db, token)
    return AuthenticatedContext(user=user, session=session_row)


def require_document_owner(
    document_id: str,
    db: Session,
    current: AuthenticatedContext,
) -> DocumentORM:
    """Enforce BE-03 owner RBAC on any document-scoped endpoint.

    - Returns 404 when the document does not exist or has been tombstone-deleted.
    - Returns 403 and records a PII-free ACCESS_DENIED audit event on cross-user access.
    """
    doc = db.get(DocumentORM, document_id)
    if doc is None or doc.deleted_at is not None:
        raise ApiException(
            status_code=404,
            error_code="DOCUMENT_NOT_FOUND",
            message="Document not found.",
        )

    if doc.owner_id != current.user.id:
        record_audit_event(
            db,
            action="ACCESS_DENIED",
            resource_type="document",
            resource_id=doc.id,
            user_id=current.user.id,
            status="DENIED",
            metadata={"reason": "owner_mismatch"},
        )
        raise ApiException(
            status_code=403,
            error_code="FORBIDDEN",
            message="You do not have permission to access this resource.",
        )

    return doc
