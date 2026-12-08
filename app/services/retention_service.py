"""Document lifecycle tombstone deletion and TTL retention purge service (BE-11, OPS-05).

Guarantees:
- Atomic PostgreSQL row lock (`SELECT ... FOR UPDATE`) before setting `deleted_at`.
- Immediate cancellation of active (`QUEUED`/`RUNNING`) jobs for the deleted document.
- Complete purge of PII-bearing DB child tables (`verification_reports`, `export_artifacts`,
  `review_regions`, `review_revisions`, `detected_entities`, `document_pages`) and scrubbing
  of `documents.original_filename` + `documents.storage_path` while preserving the tombstone
  record and PII-free `audit_logs`.
- Post-commit removal of all disk artifacts (quarantine, originals, previews, exports, temp).
"""

from __future__ import annotations

import datetime
from typing import Dict, Iterable, List, Optional, cast

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.orm import Session

from app.contracts.api import DocumentDeleteResponse
from app.db.models import (
    DetectedEntityORM,
    DocumentORM,
    DocumentPageORM,
    ExportArtifactORM,
    JobORM,
    ReviewRegionORM,
    ReviewRevisionORM,
    SessionORM,
    VerificationReportORM,
)
from app.security.audit import record_audit_event
from app.security.errors import ApiException
from app.storage.local_store import LocalDocumentStore

_TOMBSTONE_FILENAME = "[DELETED]"


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _ensure_utc(dt: Optional[datetime.datetime]) -> Optional[datetime.datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def _lock_document_row(db: Session, doc_id: str) -> None:
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        db.execute(
            select(DocumentORM.id).where(DocumentORM.id == doc_id).with_for_update()
        ).one_or_none()


def delete_document_tombstone(
    db: Session,
    *,
    doc: DocumentORM,
    store: LocalDocumentStore,
    actor_user_id: Optional[str],
    reason: str = "user_delete",
) -> DocumentDeleteResponse:
    """Tombstone a document, cancel active jobs, purge PII DB rows, and wipe disk artifacts."""
    _lock_document_row(db, doc.id)
    db.refresh(doc)
    if doc.deleted_at is not None:
        raise ApiException(
            status_code=404,
            error_code="DOCUMENT_NOT_FOUND",
            message="Document not found.",
        )

    now = _utc_now()

    # Collect artifact paths and job IDs before deleting child rows
    export_rows = (
        db.execute(select(ExportArtifactORM).where(ExportArtifactORM.document_id == doc.id))
        .scalars()
        .all()
    )
    export_ids = [row.id for row in export_rows]
    extra_paths: List[str] = [row.storage_path for row in export_rows if row.storage_path]
    if doc.storage_path:
        extra_paths.append(doc.storage_path)

    page_rows = (
        db.execute(select(DocumentPageORM).where(DocumentPageORM.document_id == doc.id))
        .scalars()
        .all()
    )
    for page in page_rows:
        if page.preview_path:
            extra_paths.append(page.preview_path)

    job_ids = list(
        db.execute(select(JobORM.id).where(JobORM.document_id == doc.id)).scalars().all()
    )

    revision_ids = list(
        db.execute(
            select(ReviewRevisionORM.id).where(ReviewRevisionORM.document_id == doc.id)
        )
        .scalars()
        .all()
    )

    # Cancel active jobs immediately so workers abort before publishing any staged output
    cancel_result = cast(
        CursorResult[object],
        db.execute(
            update(JobORM)
            .where(
                JobORM.document_id == doc.id,
                JobORM.status.in_(("QUEUED", "RUNNING")),
            )
            .values(status="CANCELLED", error_message=None, updated_at=now)
        ),
    )
    cancelled_jobs = int(cancel_result.rowcount or 0)
    # Scrub any residual error_message on historical jobs for this document
    db.execute(
        update(JobORM)
        .where(JobORM.document_id == doc.id)
        .values(error_message=None)
    )

    # Purge PII-bearing DB child rows in strict FK dependency order
    if export_ids:
        db.execute(
            delete(VerificationReportORM).where(
                VerificationReportORM.export_id.in_(export_ids)
            )
        )
        db.execute(delete(ExportArtifactORM).where(ExportArtifactORM.document_id == doc.id))

    if revision_ids:
        db.execute(
            delete(ReviewRegionORM).where(ReviewRegionORM.revision_id.in_(revision_ids))
        )
        db.execute(delete(ReviewRevisionORM).where(ReviewRevisionORM.document_id == doc.id))

    db.execute(delete(DetectedEntityORM).where(DetectedEntityORM.document_id == doc.id))
    db.execute(delete(DocumentPageORM).where(DocumentPageORM.document_id == doc.id))

    # Scrub filename and storage pointer on tombstone row
    doc.original_filename = _TOMBSTONE_FILENAME
    doc.storage_path = ""
    doc.page_count = 0
    doc.deleted_at = now
    doc.updated_at = now

    record_audit_event(
        db,
        action="DOCUMENT_DELETED",
        resource_type="document",
        resource_id=doc.id,
        user_id=actor_user_id,
        status="SUCCESS",
        metadata={"reason": reason, "cancelled_jobs": cancelled_jobs},
        commit=False,
    )
    db.commit()

    purged_files = store.purge_document_artifacts(
        doc_id=doc.id,
        extra_paths=extra_paths,
        job_ids=job_ids,
    )

    return DocumentDeleteResponse(
        document_id=doc.id,
        status="DELETED",
        deleted_at=now.isoformat(),
        cancelled_jobs=cancelled_jobs,
        purged_files=purged_files,
    )


def purge_expired_documents(
    db: Session,
    *,
    store: LocalDocumentStore,
    retention_days: int = 7,
    now: Optional[datetime.datetime] = None,
) -> Dict[str, int]:
    """Enforce retention TTL across documents, sweep tombstoned files, and prune expired sessions."""
    if retention_days < 1:
        raise ValueError("retention_days must be >= 1.")

    ref_now = _ensure_utc(now) or _utc_now()
    cutoff = ref_now - datetime.timedelta(days=retention_days)

    active_docs = (
        db.execute(select(DocumentORM).where(DocumentORM.deleted_at.is_(None)))
        .scalars()
        .all()
    )

    expired_docs_purged = 0
    cancelled_jobs_total = 0
    purged_files_total = 0

    for doc in active_docs:
        created_utc = _ensure_utc(doc.created_at)
        if created_utc is not None and created_utc < cutoff:
            res = delete_document_tombstone(
                db,
                doc=doc,
                store=store,
                actor_user_id=None,
                reason="retention_ttl",
            )
            expired_docs_purged += 1
            cancelled_jobs_total += res.cancelled_jobs
            purged_files_total += res.purged_files

    # Sweep any residual disk artifacts for already-tombstoned documents
    tombstoned_docs = (
        db.execute(select(DocumentORM).where(DocumentORM.deleted_at.is_not(None)))
        .scalars()
        .all()
    )
    tombstoned_swept = 0
    for doc in tombstoned_docs:
        job_ids: Iterable[str] = (
            db.execute(select(JobORM.id).where(JobORM.document_id == doc.id)).scalars().all()
        )
        removed = store.purge_document_artifacts(doc_id=doc.id, job_ids=job_ids)
        if removed > 0:
            tombstoned_swept += 1
            purged_files_total += removed

    # Prune expired sessions to prevent unbounded session table growth
    expired_sessions = 0
    all_sessions = db.execute(select(SessionORM)).scalars().all()
    expired_session_ids = [
        s.id
        for s in all_sessions
        if (exp := _ensure_utc(s.expires_at)) is not None and exp <= ref_now
    ]
    if expired_session_ids:
        del_res = cast(
            CursorResult[object],
            db.execute(delete(SessionORM).where(SessionORM.id.in_(expired_session_ids))),
        )
        expired_sessions = int(del_res.rowcount or 0)
        db.commit()

    return {
        "expired_documents_deleted": expired_docs_purged,
        "cancelled_jobs": cancelled_jobs_total,
        "purged_files": purged_files_total,
        "tombstones_swept": tombstoned_swept,
        "expired_sessions_pruned": expired_sessions,
    }
