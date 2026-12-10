"""Export orchestration API layer, verification report lookup, and fail-closed download gates (BE-10)."""

from __future__ import annotations

import datetime
import hashlib
import re
import uuid
from typing import Any, BinaryIO, Dict, List, Optional, Tuple, cast

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.contracts.api import (
    ExportListResponse,
    ExportRequest,
    ExportResponse,
    ExportTriggerResponse,
    VerificationReportResponse,
    VerificationStatus,
)
from app.db.models import (
    DocumentORM,
    DocumentPageORM,
    ExportArtifactORM,
    JobORM,
    ReviewRegionORM,
    ReviewRevisionORM,
    VerificationReportORM,
)
from app.security.audit import record_audit_event
from app.security.errors import ApiException
from app.security.rbac import AuthenticatedContext
from app.services.common import lock_active_document, normalize_job_status
from app.storage.local_store import LocalDocumentStore

_VALID_VERIF_STATUSES = frozenset({"PASS", "FAIL", "INCONCLUSIVE"})
_SAFE_DOWNLOAD_STEM_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _to_iso_utc(dt: Optional[datetime.datetime]) -> str:
    if dt is None:
        return _utc_now().isoformat()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc).isoformat()
    return dt.astimezone(datetime.timezone.utc).isoformat()


def _normalize_verification_status(raw: Optional[str]) -> VerificationStatus:
    upper = (raw or "").upper()
    if upper in _VALID_VERIF_STATUSES:
        return cast(VerificationStatus, upper)
    return "INCONCLUSIVE"


def _load_latest_revision(db: Session, doc_id: str) -> Optional[ReviewRevisionORM]:
    return db.execute(
        select(ReviewRevisionORM)
        .where(ReviewRevisionORM.document_id == doc_id)
        .order_by(ReviewRevisionORM.revision_no.desc())
        .limit(1)
    ).scalar_one_or_none()


def _latest_report_for_export(db: Session, export_id: str) -> Optional[VerificationReportORM]:
    return db.execute(
        select(VerificationReportORM)
        .where(VerificationReportORM.export_id == export_id)
        .order_by(
            VerificationReportORM.created_at.desc().nulls_last(),
            VerificationReportORM.id.desc(),
        )
        .limit(1)
    ).scalar_one_or_none()


def _build_scoped_idempotency_key(
    *,
    doc_id: str,
    revision_no: int,
    caller_key: Optional[str],
) -> str:
    """Scope idempotency keys to (doc_id, revision_no) to prevent cross-tenant collisions."""
    if caller_key and caller_key.strip():
        digest = hashlib.sha256(caller_key.strip().encode("utf-8")).hexdigest()[:24]
        return f"export:{doc_id}:r{revision_no}:{digest}"[:128]
    return f"export:{doc_id}:r{revision_no}"[:128]


def _safe_download_filename(original_filename: str, artifact_id: str) -> str:
    base = original_filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    stem = base[:-4] if base.lower().endswith(".pdf") else base
    cleaned = _SAFE_DOWNLOAD_STEM_RE.sub("_", stem).strip("._")
    if not cleaned:
        cleaned = artifact_id[:16]
    return f"redacted_{cleaned[:120]}.pdf"


def _serialize_export(
    artifact: ExportArtifactORM,
    revision_no: int,
    report: Optional[VerificationReportORM],
) -> ExportResponse:
    verif_status = (
        _normalize_verification_status(report.overall_status)
        if report is not None
        else "INCONCLUSIVE"
    )
    return ExportResponse(
        export_id=artifact.id,
        document_id=artifact.document_id,
        revision_no=revision_no,
        download_url=(
            f"/api/v1/documents/{artifact.document_id}/exports/{artifact.id}/download"
        ),
        sha256_checksum=artifact.sha256_checksum,
        verification_status=verif_status,
        created_at=_to_iso_utc(artifact.created_at),
    )


def request_export(
    db: Session,
    *,
    doc: DocumentORM,
    payload: ExportRequest,
    current: AuthenticatedContext,
) -> ExportTriggerResponse:
    """Validate LOCKED revision preconditions and enqueue an idempotent EXPORT job (BE-10)."""
    lock_active_document(db, doc)

    latest_rev = _load_latest_revision(db, doc.id)
    if latest_rev is None or latest_rev.status != "LOCKED":
        raise ApiException(
            status_code=422,
            error_code="EXPORT_PRECONDITION_FAILED",
            message="Document review revision must be LOCKED before requesting an export.",
        )

    if int(latest_rev.revision_no) != payload.revision_no:
        raise ApiException(
            status_code=409,
            error_code="REVISION_CONFLICT",
            message="Requested revision does not match the latest locked revision.",
            details={
                "requested_revision_no": payload.revision_no,
                "current_revision_no": int(latest_rev.revision_no),
            },
        )

    active_analyze = db.execute(
        select(JobORM.id)
        .where(
            JobORM.document_id == doc.id,
            JobORM.job_type == "ANALYZE",
            JobORM.status.in_(("QUEUED", "RUNNING")),
        )
        .limit(1)
    ).scalar_one_or_none()
    if active_analyze is not None:
        raise ApiException(
            status_code=409,
            error_code="ANALYSIS_ALREADY_IN_PROGRESS",
            message="Cannot start export while an analysis job is queued or running.",
        )

    failed_page = db.execute(
        select(DocumentPageORM.page_number)
        .where(
            DocumentPageORM.document_id == doc.id,
            DocumentPageORM.quality == "FAILED",
        )
        .limit(1)
    ).scalar_one_or_none()
    if failed_page is not None:
        raise ApiException(
            status_code=422,
            error_code="EXPORT_PRECONDITION_FAILED",
            message=f"Cannot start export: page {failed_page} failed analysis.",
        )

    pending_region = db.execute(
        select(ReviewRegionORM.id)
        .where(
            ReviewRegionORM.revision_id == latest_rev.id,
            ReviewRegionORM.status == "PROPOSED",
        )
        .limit(1)
    ).scalar_one_or_none()
    if pending_region is not None:
        raise ApiException(
            status_code=422,
            error_code="EXPORT_PRECONDITION_FAILED",
            message="Cannot start export while proposed regions remain unresolved.",
        )

    scoped_key = _build_scoped_idempotency_key(
        doc_id=doc.id,
        revision_no=int(latest_rev.revision_no),
        caller_key=payload.idempotency_key,
    )

    existing_job = db.execute(
        select(JobORM)
        .where(
            JobORM.document_id == doc.id,
            JobORM.job_type == "EXPORT",
            JobORM.idempotency_key == scoped_key,
            JobORM.status.in_(("QUEUED", "RUNNING", "SUCCEEDED")),
        )
        .order_by(JobORM.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if existing_job is not None:
        return ExportTriggerResponse(
            job_id=existing_job.id,
            document_id=doc.id,
            revision_no=int(latest_rev.revision_no),
            status=normalize_job_status(existing_job.status),
            idempotency_key=scoped_key,
            reused=True,
        )

    other_active_export = db.execute(
        select(JobORM.id)
        .where(
            JobORM.document_id == doc.id,
            JobORM.job_type == "EXPORT",
            JobORM.status.in_(("QUEUED", "RUNNING")),
        )
        .limit(1)
    ).scalar_one_or_none()
    if other_active_export is not None:
        raise ApiException(
            status_code=409,
            error_code="EXPORT_ALREADY_IN_PROGRESS",
            message="An export job is already queued or running for this document.",
        )

    now = _utc_now()
    job_id = str(uuid.uuid4())
    try:
        job = JobORM(
            id=job_id,
            document_id=doc.id,
            job_type="EXPORT",
            status="QUEUED",
            attempt=0,
            max_attempts=3,
            available_at=now,
            idempotency_key=scoped_key,
            created_at=now,
            updated_at=now,
        )
        db.add(job)
        record_audit_event(
            db,
            action="EXPORT_REQUESTED",
            resource_type="document",
            resource_id=doc.id,
            user_id=current.user.id,
            status="SUCCESS",
            metadata={"job_id": job_id, "revision_no": int(latest_rev.revision_no)},
            commit=False,
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raced_job = db.execute(
            select(JobORM)
            .where(
                JobORM.document_id == doc.id,
                JobORM.job_type == "EXPORT",
                JobORM.idempotency_key == scoped_key,
                JobORM.status.in_(("QUEUED", "RUNNING", "SUCCEEDED")),
            )
            .limit(1)
        ).scalar_one_or_none()
        if raced_job is not None:
            return ExportTriggerResponse(
                job_id=raced_job.id,
                document_id=doc.id,
                revision_no=int(latest_rev.revision_no),
                status=normalize_job_status(raced_job.status),
                idempotency_key=scoped_key,
                reused=True,
            )
        raise ApiException(
            status_code=409,
            error_code="EXPORT_ALREADY_IN_PROGRESS",
            message="An export job is already active for this revision.",
        ) from exc

    return ExportTriggerResponse(
        job_id=job_id,
        document_id=doc.id,
        revision_no=int(latest_rev.revision_no),
        status="QUEUED",
        idempotency_key=scoped_key,
        reused=False,
    )


def list_document_exports(db: Session, *, doc: DocumentORM) -> ExportListResponse:
    """List export artifacts recorded for an owned document."""
    artifacts = (
        db.execute(
            select(ExportArtifactORM)
            .where(ExportArtifactORM.document_id == doc.id)
            .order_by(
                ExportArtifactORM.created_at.desc().nulls_last(),
                ExportArtifactORM.id.desc(),
            )
        )
        .scalars()
        .all()
    )
    if not artifacts:
        return ExportListResponse(exports=[])

    rev_ids = {a.revision_id for a in artifacts}
    revs = (
        db.execute(select(ReviewRevisionORM).where(ReviewRevisionORM.id.in_(rev_ids)))
        .scalars()
        .all()
    )
    rev_no_by_id = {r.id: int(r.revision_no) for r in revs}

    export_ids = [a.id for a in artifacts]
    reports = (
        db.execute(
            select(VerificationReportORM)
            .where(VerificationReportORM.export_id.in_(export_ids))
            .order_by(
                VerificationReportORM.created_at.desc().nulls_last(),
                VerificationReportORM.id.desc(),
            )
        )
        .scalars()
        .all()
    )
    latest_report_by_export: Dict[str, VerificationReportORM] = {}
    for rep in reports:
        latest_report_by_export.setdefault(rep.export_id, rep)

    items: List[ExportResponse] = [
        _serialize_export(
            artifact,
            rev_no_by_id.get(artifact.revision_id, 1),
            latest_report_by_export.get(artifact.id),
        )
        for artifact in artifacts
    ]
    return ExportListResponse(exports=items)


def get_document_export(
    db: Session,
    *,
    doc: DocumentORM,
    artifact_id: str,
) -> ExportResponse:
    """Fetch metadata for a single export artifact belonging to doc."""
    artifact = db.execute(
        select(ExportArtifactORM).where(
            ExportArtifactORM.id == artifact_id,
            ExportArtifactORM.document_id == doc.id,
        )
    ).scalar_one_or_none()
    if artifact is None:
        raise ApiException(
            status_code=404,
            error_code="EXPORT_NOT_FOUND",
            message="Export artifact not found.",
        )
    rev = db.get(ReviewRevisionORM, artifact.revision_id)
    rev_no = int(rev.revision_no) if rev is not None else 1
    report = _latest_report_for_export(db, artifact.id)
    return _serialize_export(artifact, rev_no, report)


def get_latest_verification_report(
    db: Session,
    *,
    doc: DocumentORM,
) -> VerificationReportResponse:
    """Return the latest PII-free VerificationReport for doc's newest export artifact."""
    artifact = db.execute(
        select(ExportArtifactORM)
        .where(ExportArtifactORM.document_id == doc.id)
        .order_by(
            ExportArtifactORM.created_at.desc().nulls_last(),
            ExportArtifactORM.id.desc(),
        )
        .limit(1)
    ).scalar_one_or_none()
    if artifact is None:
        raise ApiException(
            status_code=404,
            error_code="VERIFICATION_REPORT_NOT_FOUND",
            message="No verification report is available for this document.",
        )

    report = _latest_report_for_export(db, artifact.id)
    if report is None:
        raise ApiException(
            status_code=404,
            error_code="VERIFICATION_REPORT_NOT_FOUND",
            message="No verification report is available for this export.",
        )

    rev = db.get(ReviewRevisionORM, artifact.revision_id)
    rev_no = int(rev.revision_no) if rev is not None else 1
    details: Dict[str, Any] = report.details if isinstance(report.details, dict) else {}
    return VerificationReportResponse(
        report_id=report.id,
        export_id=artifact.id,
        document_id=doc.id,
        revision_no=rev_no,
        overall_status=_normalize_verification_status(report.overall_status),
        details=details,
        created_at=_to_iso_utc(report.created_at),
    )


def prepare_export_download(
    db: Session,
    *,
    doc: DocumentORM,
    artifact_id: str,
    store: LocalDocumentStore,
    current: AuthenticatedContext,
) -> Tuple[BinaryIO, int, str]:
    """Enforce BE-10 fail-closed release gates before streaming a verified export PDF."""
    lock_active_document(db, doc, share=True)

    artifact = db.execute(
        select(ExportArtifactORM).where(
            ExportArtifactORM.id == artifact_id,
            ExportArtifactORM.document_id == doc.id,
        )
    ).scalar_one_or_none()
    if artifact is None:
        raise ApiException(
            status_code=404,
            error_code="EXPORT_NOT_FOUND",
            message="Export artifact not found.",
        )

    latest_rev = _load_latest_revision(db, doc.id)
    if (
        latest_rev is None
        or latest_rev.status != "LOCKED"
        or artifact.revision_id != latest_rev.id
    ):
        raise ApiException(
            status_code=409,
            error_code="EXPORT_SUPERSEDED",
            message="Export artifact belongs to a superseded revision and cannot be downloaded.",
        )

    report = _latest_report_for_export(db, artifact.id)
    if (
        report is None
        or report.created_at is None
        or _normalize_verification_status(report.overall_status) != "PASS"
    ):
        raise ApiException(
            status_code=409,
            error_code="VERIFICATION_NOT_PASSED",
            message="Export cannot be downloaded because mandatory verification did not pass.",
        )

    conflicting_report = db.execute(
        select(VerificationReportORM.id)
        .where(
            VerificationReportORM.export_id == artifact.id,
            or_(
                VerificationReportORM.overall_status.is_(None),
                func.upper(VerificationReportORM.overall_status) != "PASS",
            ),
            or_(
                VerificationReportORM.created_at.is_(None),
                VerificationReportORM.created_at >= report.created_at,
            ),
        )
        .limit(1)
    ).scalar_one_or_none()
    if conflicting_report is not None:
        raise ApiException(
            status_code=409,
            error_code="VERIFICATION_NOT_PASSED",
            message="Export cannot be downloaded because mandatory verification did not pass.",
        )

    verified_handle, content_length = store.open_verified_export_pdf(
        export_storage_path=artifact.storage_path,
        expected_sha256=artifact.sha256_checksum,
    )
    try:
        record_audit_event(
            db,
            action="EXPORT_DOWNLOADED",
            resource_type="export_artifact",
            resource_id=artifact.id,
            user_id=current.user.id,
            status="SUCCESS",
            metadata={"document_id": doc.id, "revision_no": int(latest_rev.revision_no)},
        )
        download_name = _safe_download_filename(doc.original_filename, artifact.id)
    except Exception:
        verified_handle.close()
        raise
    return verified_handle, content_length, download_name
