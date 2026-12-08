"""Review decisions, immutable revision lock, and failed-page retry routes (BE-08, BE-09)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from fastapi import Path as ApiPath
from sqlalchemy.orm import Session

from app.contracts.api import (
    ReviewDocumentResponse,
    ReviewLockRequest,
    ReviewRevisionCreateRequest,
)
from app.db.session import get_db
from app.security.csrf import verify_csrf
from app.security.rbac import AuthenticatedContext, get_current_user, require_document_owner
from app.services.review_service import (
    build_review_document_response,
    lock_review_revision,
    retry_document_page,
    save_review_decisions,
)
from config.system_config import SystemConfig

router = APIRouter(prefix="/api/v1/documents", tags=["review"])


@router.get("/{document_id}/review", response_model=ReviewDocumentResponse)
def get_review_document(
    document_id: str,
    response: Response,
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReviewDocumentResponse:
    """Return document pages, current revision regions, reviewed_pages, and lock state."""
    response.headers["Cache-Control"] = "no-store"
    doc = require_document_owner(document_id, db, current)
    return build_review_document_response(db, doc)


@router.patch(
    "/{document_id}/review",
    response_model=ReviewDocumentResponse,
    dependencies=[Depends(verify_csrf)],
)
def patch_review_decisions(
    document_id: str,
    payload: ReviewRevisionCreateRequest,
    request: Request,
    response: Response,
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReviewDocumentResponse:
    """Save reviewer decisions and manual regions with optimistic concurrency (409) & bounds check (422)."""
    response.headers["Cache-Control"] = "no-store"
    cfg: SystemConfig = request.app.state.config
    doc = require_document_owner(document_id, db, current)
    return save_review_decisions(db, doc=doc, payload=payload, current=current, config=cfg)


@router.post(
    "/{document_id}/review/lock",
    response_model=ReviewDocumentResponse,
    dependencies=[Depends(verify_csrf)],
)
def post_lock_review(
    document_id: str,
    payload: ReviewLockRequest,
    response: Response,
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReviewDocumentResponse:
    """Freeze the current draft revision as an immutable LOCKED snapshot."""
    response.headers["Cache-Control"] = "no-store"
    doc = require_document_owner(document_id, db, current)
    return lock_review_revision(db, doc=doc, payload=payload, current=current)


@router.post(
    "/{document_id}/pages/{page_number}/retry",
    response_model=ReviewDocumentResponse,
    dependencies=[Depends(verify_csrf)],
)
def post_retry_page(
    document_id: str,
    request: Request,
    response: Response,
    page_number: int = ApiPath(..., ge=1, le=500),
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReviewDocumentResponse:
    """Re-queue analysis for a document page and invalidate any prior locked snapshot."""
    response.headers["Cache-Control"] = "no-store"
    cfg: SystemConfig = request.app.state.config
    doc = require_document_owner(document_id, db, current)
    return retry_document_page(db, doc=doc, page_number=page_number, current=current, config=cfg)
