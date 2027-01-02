"""Document upload (quarantine), listing, and safe preview serving routes (BE-04, BE-05)."""

from __future__ import annotations

import datetime
import uuid
from typing import Dict, List, Literal, Optional, cast

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile
from fastapi import Path as ApiPath
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.contracts.api import (
    DocumentDeleteResponse,
    DocumentListItemResponse,
    DocumentListResponse,
    DocumentStatus,
    DocumentUploadResponse,
    JobListResponse,
    JobStatusResponse,
    JobType,
)
from app.db.models import DocumentORM, DocumentPageORM, JobORM
from app.db.session import get_db
from app.security.audit import record_audit_event
from app.security.csrf import verify_csrf
from app.security.errors import ApiException
from app.security.rbac import AuthenticatedContext, get_current_user, require_document_owner
from app.services.common import normalize_job_status
from app.services.retention_service import delete_document_tombstone
from app.storage.local_store import LocalDocumentStore, sanitize_filename
from config.logger import scrub_log_text
from config.system_config import SystemConfig

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])

_VALID_DOC_STATUSES = frozenset({"PENDING_INTAKE", "ANALYZED", "REJECTED", "REDACTED"})
_VALID_JOB_TYPES = frozenset({"ANALYZE", "EXPORT"})


def _to_iso_utc(dt: Optional[datetime.datetime]) -> str:
    if dt is None:
        return datetime.datetime.now(datetime.timezone.utc).isoformat()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc).isoformat()
    return dt.astimezone(datetime.timezone.utc).isoformat()


def _normalize_doc_status(raw: str) -> DocumentStatus:
    upper = (raw or "").upper()
    if upper in _VALID_DOC_STATUSES:
        return cast(DocumentStatus, upper)
    return cast(Literal["PENDING_INTAKE"], "PENDING_INTAKE")


def _normalize_job_type(raw: str) -> JobType:
    upper = (raw or "").upper()
    if upper in _VALID_JOB_TYPES:
        return cast(JobType, upper)
    return cast(Literal["ANALYZE"], "ANALYZE")


def _serialize_job(job: JobORM) -> JobStatusResponse:
    safe_error = (
        scrub_log_text(job.error_message, scrub_pii=True)
        if job.error_message is not None
        else None
    )
    return JobStatusResponse(
        job_id=job.id,
        document_id=job.document_id,
        job_type=_normalize_job_type(job.job_type),
        status=normalize_job_status(job.status),
        attempt=max(0, int(job.attempt)),
        max_attempts=max(1, int(job.max_attempts)),
        error_message=safe_error,
        created_at=_to_iso_utc(job.created_at),
        updated_at=_to_iso_utc(job.updated_at),
    )


def _derive_page_type(pages: List[DocumentPageORM]) -> str:
    if not pages:
        return "MIXED"
    classes = {p.classification.upper() for p in pages if p.classification}
    if classes == {"NATIVE"}:
        return "NATIVE"
    if classes and classes <= {"SCANNED", "SCANNED_FLATTENED"}:
        return "SCANNED"
    return "MIXED"


@router.get("", response_model=DocumentListResponse)
def list_documents(
    response: Response,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DocumentListResponse:
    """List non-deleted documents owned by the authenticated user with pagination."""
    response.headers["Cache-Control"] = "no-store"
    docs = (
        db.execute(
            select(DocumentORM)
            .where(
                DocumentORM.owner_id == current.user.id,
                DocumentORM.deleted_at.is_(None),
            )
            .order_by(DocumentORM.created_at.desc().nulls_last(), DocumentORM.id.desc())
            .offset(offset)
            .limit(limit)
        )
        .scalars()
        .all()
    )

    if not docs:
        return DocumentListResponse(documents=[])

    doc_ids = [d.id for d in docs]
    all_pages = (
        db.execute(
            select(DocumentPageORM)
            .where(DocumentPageORM.document_id.in_(doc_ids))
            .order_by(DocumentPageORM.page_number.asc())
        )
        .scalars()
        .all()
    )
    pages_by_doc: Dict[str, List[DocumentPageORM]] = {}
    for page in all_pages:
        pages_by_doc.setdefault(page.document_id, []).append(page)

    ranked_jobs = (
        select(
            JobORM.id.label("id"),
            JobORM.document_id.label("document_id"),
            JobORM.status.label("status"),
            JobORM.error_message.label("error_message"),
            func.row_number()
            .over(
                partition_by=JobORM.document_id,
                order_by=(JobORM.created_at.desc().nulls_last(), JobORM.id.desc()),
            )
            .label("rn"),
        )
        .where(JobORM.document_id.in_(doc_ids))
        .subquery()
    )
    latest_job_rows = db.execute(
        select(
            ranked_jobs.c.document_id,
            ranked_jobs.c.id,
            ranked_jobs.c.status,
            ranked_jobs.c.error_message,
        ).where(ranked_jobs.c.rn == 1)
    ).all()
    latest_job_by_doc = {
        str(row.document_id): (str(row.id), str(row.status or ""), row.error_message)
        for row in latest_job_rows
    }

    items: List[DocumentListItemResponse] = []
    for doc in docs:
        doc_pages = pages_by_doc.get(doc.id, [])
        failed_page = next((p for p in doc_pages if (p.quality or "").upper() == "FAILED"), None)
        latest_job = latest_job_by_doc.get(doc.id)
        total_pages = max(doc.page_count, len(doc_pages))
        processed_pages = sum(1 for p in doc_pages if (p.quality or "").upper() != "FAILED")
        items.append(
            DocumentListItemResponse(
                document_id=doc.id,
                filename=doc.original_filename,
                title=doc.original_filename,
                uploader=current.user.username,
                uploaded_at=_to_iso_utc(doc.created_at),
                page_type=_derive_page_type(doc_pages),
                processed_pages=processed_pages,
                total_pages=total_pages,
                file_size_bytes=int(doc.file_size_bytes),
                status=_normalize_doc_status(doc.status),
                job_id=latest_job[0] if latest_job is not None else None,
                error_page=failed_page.page_number if failed_page is not None else None,
                error_reason=(
                    scrub_log_text(latest_job[2], scrub_pii=True)
                    if latest_job is not None
                    and latest_job[1].upper() == "FAILED"
                    and latest_job[2] is not None
                    else None
                ),
            )
        )
    return DocumentListResponse(documents=items)


@router.post(
    "",
    response_model=DocumentUploadResponse,
    status_code=202,
    dependencies=[Depends(verify_csrf)],
)
def upload_document(
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DocumentUploadResponse:
    """Stream PDF into quarantine (no native PDF parsing in API) and enqueue ANALYZE job."""
    response.headers["Cache-Control"] = "no-store"
    cfg: SystemConfig = request.app.state.config
    store: LocalDocumentStore = request.app.state.document_store

    max_size_bytes = cfg.max_file_size_mb * 1024 * 1024
    doc_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    safe_filename = sanitize_filename(file.filename)

    quarantine_path, file_size_bytes, sha256_hex = store.write_quarantine_pdf(
        doc_id=doc_id,
        stream=file.file,
        max_size_bytes=max_size_bytes,
    )

    now = datetime.datetime.now(datetime.timezone.utc)
    try:
        doc = DocumentORM(
            id=doc_id,
            owner_id=current.user.id,
            original_filename=safe_filename,
            file_size_bytes=file_size_bytes,
            sha256_checksum=sha256_hex,
            status="PENDING_INTAKE",
            page_count=0,
            storage_path=str(quarantine_path),
            created_at=now,
            updated_at=now,
        )
        job = JobORM(
            id=job_id,
            document_id=doc_id,
            job_type="ANALYZE",
            status="QUEUED",
            attempt=0,
            max_attempts=3,
            available_at=now,
            idempotency_key=f"analyze:{doc_id}:v1",
            created_at=now,
            updated_at=now,
        )
        db.add(doc)
        db.add(job)
        record_audit_event(
            db,
            action="DOCUMENT_UPLOADED",
            resource_type="document",
            resource_id=doc_id,
            user_id=current.user.id,
            status="SUCCESS",
            metadata={"file_size_bytes": file_size_bytes, "job_id": job_id},
            commit=False,
        )
        db.commit()
    except Exception:
        db.rollback()
        store.delete_file_quiet(quarantine_path)
        raise

    return DocumentUploadResponse(
        document_id=doc_id,
        filename=safe_filename,
        file_size_bytes=file_size_bytes,
        status="PENDING_INTAKE",
        created_at=now.isoformat(),
        job_id=job_id,
    )


@router.get("/{document_id}/pages/{page_number}/preview")
def get_page_preview(
    document_id: str,
    request: Request,
    page_number: int = ApiPath(..., ge=1, le=500),
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FileResponse:
    """Serve authenticated server-rendered preview PNG with strict non-script security headers."""
    doc = require_document_owner(document_id, db, current)
    page = db.execute(
        select(DocumentPageORM).where(
            DocumentPageORM.document_id == doc.id,
            DocumentPageORM.page_number == page_number,
        )
    ).scalar_one_or_none()
    if page is None:
        raise ApiException(
            status_code=404,
            error_code="PAGE_NOT_FOUND",
            message="Document page not found.",
        )

    store: LocalDocumentStore = request.app.state.document_store
    preview_file = store.resolve_preview_png(doc_id=doc.id, page_number=page_number)
    return FileResponse(
        path=preview_file,
        media_type="image/png",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "Content-Security-Policy": "default-src 'none'; img-src 'self'",
        },
    )


@router.get("/{document_id}/jobs", response_model=JobListResponse)
def list_document_jobs(
    document_id: str,
    response: Response,
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JobListResponse:
    """List processing jobs (ANALYZE/EXPORT) for an owned document."""
    response.headers["Cache-Control"] = "no-store"
    doc = require_document_owner(document_id, db, current)
    jobs = (
        db.execute(
            select(JobORM)
            .where(JobORM.document_id == doc.id)
            .order_by(JobORM.created_at.desc())
        )
        .scalars()
        .all()
    )
    return JobListResponse(jobs=[_serialize_job(job) for job in jobs])


@router.get("/{document_id}/jobs/{job_id}", response_model=JobStatusResponse)
def get_document_job(
    document_id: str,
    job_id: str,
    response: Response,
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JobStatusResponse:
    """Inspect a single processing job belonging to an owned document."""
    response.headers["Cache-Control"] = "no-store"
    doc = require_document_owner(document_id, db, current)
    job = db.execute(
        select(JobORM).where(JobORM.id == job_id, JobORM.document_id == doc.id)
    ).scalar_one_or_none()
    if job is None:
        raise ApiException(
            status_code=404,
            error_code="JOB_NOT_FOUND",
            message="Processing job not found.",
        )
    return _serialize_job(job)


@router.delete(
    "/{document_id}",
    response_model=DocumentDeleteResponse,
    dependencies=[Depends(verify_csrf)],
)
def delete_document(
    document_id: str,
    request: Request,
    response: Response,
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DocumentDeleteResponse:
    """Tombstone-delete an owned document, cancel active jobs, and purge PII rows & files (BE-11)."""
    response.headers["Cache-Control"] = "no-store"
    doc = require_document_owner(document_id, db, current)
    store: LocalDocumentStore = request.app.state.document_store
    return delete_document_tombstone(
        db,
        doc=doc,
        store=store,
        actor_user_id=current.user.id,
        reason="user_delete",
    )
