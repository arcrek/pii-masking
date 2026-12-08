"""Export trigger, verification report, and fail-closed artifact download routes (BE-10)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.contracts.api import (
    ExportListResponse,
    ExportRequest,
    ExportResponse,
    ExportTriggerResponse,
    VerificationReportResponse,
)
from app.db.session import get_db
from app.security.csrf import verify_csrf
from app.security.rbac import AuthenticatedContext, get_current_user, require_document_owner
from app.services.export_service import (
    get_document_export,
    get_latest_verification_report,
    list_document_exports,
    prepare_export_download,
    request_export,
)
from app.storage.local_store import LocalDocumentStore

router = APIRouter(prefix="/api/v1/documents", tags=["exports"])


@router.post(
    "/{document_id}/exports",
    response_model=ExportTriggerResponse,
    status_code=202,
    dependencies=[Depends(verify_csrf)],
)
def post_trigger_export(
    document_id: str,
    payload: ExportRequest,
    response: Response,
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ExportTriggerResponse:
    """Enqueue an idempotent EXPORT job for the current LOCKED revision."""
    response.headers["Cache-Control"] = "no-store"
    doc = require_document_owner(document_id, db, current)
    return request_export(db, doc=doc, payload=payload, current=current)


@router.get("/{document_id}/exports", response_model=ExportListResponse)
def get_exports(
    document_id: str,
    response: Response,
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ExportListResponse:
    """List export artifacts for an owned document."""
    response.headers["Cache-Control"] = "no-store"
    doc = require_document_owner(document_id, db, current)
    return list_document_exports(db, doc=doc)


@router.get("/{document_id}/exports/{artifact_id}", response_model=ExportResponse)
def get_export_metadata(
    document_id: str,
    artifact_id: str,
    response: Response,
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ExportResponse:
    """Fetch metadata for a specific export artifact."""
    response.headers["Cache-Control"] = "no-store"
    doc = require_document_owner(document_id, db, current)
    return get_document_export(db, doc=doc, artifact_id=artifact_id)


@router.get("/{document_id}/exports/{artifact_id}/download")
def download_export(
    document_id: str,
    artifact_id: str,
    request: Request,
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FileResponse:
    """Stream a verified redacted PDF strictly after checking lock, PASS report, and SHA-256."""
    doc = require_document_owner(document_id, db, current)
    store: LocalDocumentStore = request.app.state.document_store
    pdf_path, download_name = prepare_export_download(
        db,
        doc=doc,
        artifact_id=artifact_id,
        store=store,
        current=current,
    )
    return FileResponse(
        path=pdf_path,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{download_name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "Content-Security-Policy": "default-src 'none'",
        },
    )


@router.get("/{document_id}/verification", response_model=VerificationReportResponse)
def get_verification_report(
    document_id: str,
    response: Response,
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> VerificationReportResponse:
    """Return the latest PII-free VerificationReport for an owned document."""
    response.headers["Cache-Control"] = "no-store"
    doc = require_document_owner(document_id, db, current)
    return get_latest_verification_report(db, doc=doc)
