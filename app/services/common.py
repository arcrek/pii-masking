"""Shared database locking and status normalization helpers for backend services."""

from __future__ import annotations

from typing import Literal, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts.api import JobStatus
from app.db.models import DocumentORM

_VALID_JOB_STATUSES = frozenset({"QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"})


def lock_document_row(db: Session, doc_id: str) -> None:
    """Serialize concurrent mutations on a single document row on PostgreSQL."""
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        db.execute(
            select(DocumentORM.id).where(DocumentORM.id == doc_id).with_for_update()
        ).one_or_none()


def normalize_job_status(raw: str) -> JobStatus:
    """Normalize persisted job status strings into the strict CORE-03 JobStatus literal."""
    upper = (raw or "").upper()
    if upper in _VALID_JOB_STATUSES:
        return cast(JobStatus, upper)
    return cast(Literal["QUEUED"], "QUEUED")
