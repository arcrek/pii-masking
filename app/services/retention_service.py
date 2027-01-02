"""Document lifecycle tombstone deletion and TTL retention purge service (BE-11, OPS-05).

Guarantees:
- Atomic PostgreSQL row lock (`SELECT ... FOR UPDATE`) before setting `deleted_at`.
- Immediate cancellation of active (`QUEUED`/`RUNNING`) jobs and scrubbing of `error_message`.
- Complete purge of PII-bearing DB child tables (`verification_reports`, `export_artifacts`,
  `review_regions`, `review_revisions`, `detected_entities`, `document_pages`) and scrubbing
  of `documents.original_filename` + `documents.storage_path` while preserving the tombstone
  record and PII-free `audit_logs`.
- Post-commit removal of all disk artifacts (quarantine, originals, previews, exports, temp)
  plus orphan export reclamation in `purge_expired_documents()` so a post-commit crash cannot
  permanently strand export PDFs past TTL.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Dict, List, Optional, cast

from sqlalchemy import CursorResult, delete, or_, select, update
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
from app.services.common import lock_active_document
from app.storage.local_store import LocalDocumentStore

_TOMBSTONE_FILENAME = "[DELETED]"
_DEFAULT_PURGE_BATCH_SIZE = 500


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _ensure_utc(dt: Optional[datetime.datetime]) -> Optional[datetime.datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def _dialect_timestamp(db: Session, dt: datetime.datetime) -> datetime.datetime:
    """Adapt UTC datetime to naive UTC for SQLite comparisons and aware UTC for PostgreSQL."""
    utc_dt = dt.astimezone(datetime.timezone.utc) if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "sqlite":
        return utc_dt.replace(tzinfo=None)
    return utc_dt


def delete_document_tombstone(
    db: Session,
    *,
    doc: DocumentORM,
    store: LocalDocumentStore,
    actor_user_id: Optional[str],
    reason: str = "user_delete",
) -> DocumentDeleteResponse:
    """Tombstone a document, cancel active jobs, purge PII DB rows, and wipe disk artifacts."""
    lock_active_document(db, doc)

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
    verif_conditions = [VerificationReportORM.document_id == doc.id]
    if export_ids:
        verif_conditions.append(VerificationReportORM.export_id.in_(export_ids))
    if revision_ids:
        verif_conditions.append(VerificationReportORM.revision_id.in_(revision_ids))
    db.execute(delete(VerificationReportORM).where(or_(*verif_conditions)))

    if export_ids:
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
    batch_size: int = _DEFAULT_PURGE_BATCH_SIZE,
) -> Dict[str, int]:
    """Enforce retention TTL in bounded SQL batches, sweep orphaned files, and prune expired sessions."""
    if retention_days < 1:
        raise ValueError("retention_days must be >= 1.")
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1.")

    ref_now = _ensure_utc(now) or _utc_now()
    cutoff = ref_now - datetime.timedelta(days=retention_days)
    cutoff_sql = _dialect_timestamp(db, cutoff)
    ref_now_sql = _dialect_timestamp(db, ref_now)

    expired_docs_purged = 0
    concurrently_deleted_skipped = 0
    cancelled_jobs_total = 0
    purged_files_total = 0

    # 1. Bounded keyset-paginated SQL scan of expired active documents
    last_expired_id: Optional[str] = None
    while True:
        stmt = (
            select(DocumentORM)
            .where(
                DocumentORM.deleted_at.is_(None),
                DocumentORM.created_at < cutoff_sql,
            )
            .order_by(DocumentORM.id.asc())
            .limit(batch_size)
        )
        if last_expired_id is not None:
            stmt = stmt.where(DocumentORM.id > last_expired_id)

        batch = db.execute(stmt).scalars().all()
        if not batch:
            break
        last_expired_id = batch[-1].id

        for doc in batch:
            try:
                res = delete_document_tombstone(
                    db,
                    doc=doc,
                    store=store,
                    actor_user_id=None,
                    reason="retention_ttl",
                )
            except ApiException as exc:
                if exc.error_code == "DOCUMENT_NOT_FOUND":
                    db.rollback()
                    concurrently_deleted_skipped += 1
                    continue
                raise
            expired_docs_purged += 1
            cancelled_jobs_total += res.cancelled_jobs
            purged_files_total += res.purged_files

    # 2. Bounded keyset-paginated tombstone disk sweep (1 batched JobORM query per batch)
    tombstoned_swept = 0
    last_tomb_id: Optional[str] = None
    while True:
        tomb_stmt = (
            select(DocumentORM.id)
            .where(DocumentORM.deleted_at.is_not(None))
            .order_by(DocumentORM.id.asc())
            .limit(batch_size)
        )
        if last_tomb_id is not None:
            tomb_stmt = tomb_stmt.where(DocumentORM.id > last_tomb_id)

        tomb_doc_ids = list(db.execute(tomb_stmt).scalars().all())
        if not tomb_doc_ids:
            break
        last_tomb_id = tomb_doc_ids[-1]

        jobs_by_doc: Dict[str, List[str]] = {}
        for doc_id_val, job_id_val in db.execute(
            select(JobORM.document_id, JobORM.id).where(JobORM.document_id.in_(tomb_doc_ids))
        ).all():
            jobs_by_doc.setdefault(str(doc_id_val), []).append(str(job_id_val))

        for tomb_id in tomb_doc_ids:
            removed = store.purge_document_artifacts(
                doc_id=tomb_id,
                job_ids=jobs_by_doc.get(tomb_id, ()),
            )
            if removed > 0:
                tombstoned_swept += 1
                purged_files_total += removed

    # 3. Reclaim any orphaned export PDFs left on disk after a post-commit crash
    # (60s mtime/ctime grace window + live DB re-verification protect concurrent export commits)
    referenced_export_paths = list(
        db.execute(select(ExportArtifactORM.storage_path)).scalars().all()
    )

    def _is_export_referenced(candidate_path: Path) -> bool:
        matched = db.execute(
            select(ExportArtifactORM.id)
            .where(ExportArtifactORM.storage_path == str(candidate_path))
            .limit(1)
        ).scalar_one_or_none()
        return matched is not None

    orphaned_exports_purged = store.purge_unreferenced_exports(
        referenced_paths=referenced_export_paths,
        min_age_seconds=60,
        now_timestamp=ref_now.timestamp(),
        is_referenced=_is_export_referenced,
    )
    purged_files_total += orphaned_exports_purged

    # 4. Direct SQL delete of expired sessions (no full-table load or IN (...) bind limit)
    del_res = cast(
        CursorResult[object],
        db.execute(delete(SessionORM).where(SessionORM.expires_at <= ref_now_sql)),
    )
    expired_sessions = int(del_res.rowcount or 0)
    db.commit()

    return {
        "expired_documents_deleted": expired_docs_purged,
        "concurrently_deleted_skipped": concurrently_deleted_skipped,
        "cancelled_jobs": cancelled_jobs_total,
        "purged_files": purged_files_total,
        "tombstones_swept": tombstoned_swept,
        "orphaned_exports_purged": orphaned_exports_purged,
        "expired_sessions_pruned": expired_sessions,
    }
