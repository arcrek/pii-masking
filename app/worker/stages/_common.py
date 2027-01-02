"""Shared lease, tombstone, and revision lookup helpers for BE-06 worker stages."""

from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ReviewRevisionORM
from app.worker.runner import (
    DocumentTombstonedError,
    LeaseLostError,
    StageContext,
    check_attempt_state,
)


def ensure_attempt_active(ctx: StageContext, *, stage_name: str) -> None:
    """Check tombstone and lease ownership and raise the exact runner exception."""
    state = check_attempt_state(
        ctx.session_factory,
        ctx.job.id,
        ctx.document_id,
        ctx.job.attempt,
    )
    if state == "TOMBSTONED":
        raise DocumentTombstonedError(f"Document tombstoned during {stage_name} stage.")
    if state == "LEASE_LOST":
        raise LeaseLostError(f"Lease lost during {stage_name} stage.")


def load_latest_revision(db: Session, document_id: str) -> Optional[ReviewRevisionORM]:
    """Return the highest-numbered ReviewRevisionORM for a document, or None."""
    return db.execute(
        select(ReviewRevisionORM)
        .where(ReviewRevisionORM.document_id == document_id)
        .order_by(ReviewRevisionORM.revision_no.desc())
        .limit(1)
    ).scalar_one_or_none()
