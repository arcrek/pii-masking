"""Shared database locking and status normalization helpers for backend services."""

from __future__ import annotations

from typing import Literal, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts.api import JobStatus
from app.db.models import DocumentORM
from app.security.errors import ApiException

_VALID_JOB_STATUSES = frozenset({"QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"})


def lock_document_row(db: Session, doc_id: str, *, share: bool = False) -> None:
    """Serialize concurrent operations on a single document row on PostgreSQL."""
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        db.execute(
            select(DocumentORM.id)
            .where(DocumentORM.id == doc_id)
            .with_for_update(read=share)
        ).one_or_none()


def lock_active_document(db: Session, doc: DocumentORM, *, share: bool = False) -> None:
    """Acquire document row lock, refresh state, and fail closed with 404 if tombstoned."""
    lock_document_row(db, doc.id, share=share)
    db.refresh(doc)
    if doc.deleted_at is not None:
        raise ApiException(
            status_code=404,
            error_code="DOCUMENT_NOT_FOUND",
            message="Document not found.",
        )


def normalize_job_status(raw: str) -> JobStatus:
    """Normalize persisted job status strings into the strict CORE-03 JobStatus literal."""
    upper = (raw or "").upper()
    if upper in _VALID_JOB_STATUSES:
        return cast(JobStatus, upper)
    return cast(Literal["QUEUED"], "QUEUED")
