"""Review revision, optimistic locking, immutable snapshot lock, and page retry service (BE-08, BE-09)."""

from __future__ import annotations

import datetime
import uuid
from typing import Dict, List, Literal, Optional, cast

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.contracts.api import (
    MAX_TOTAL_RECTS_PER_REVIEW,
    CanonicalGroupName,
    DocumentStatus,
    LockedRevisionDTO,
    RegionUpdateStatus,
    ReviewDocumentResponse,
    ReviewLockRequest,
    ReviewPageDTO,
    ReviewRegionDTO,
    ReviewRevisionCreateRequest,
    RevisionStatus,
    VerificationStatus,
)
from app.db.models import (
    DetectedEntityORM,
    DocumentORM,
    DocumentPageORM,
    JobORM,
    ReviewRegionORM,
    ReviewRevisionORM,
)
from app.security.audit import record_audit_event
from app.security.errors import ApiException
from app.security.rbac import AuthenticatedContext
from app.services.common import lock_active_document
from app.services.export_service import resolve_revision_verification_status
from config.system_config import SystemConfig

_VALID_CANONICAL_GROUPS = frozenset(
    {"PERSON", "EMAIL", "PHONE", "ADDRESS", "DATE", "ID_NUMBER", "MANUAL"}
)
_VALID_REGION_STATUSES = frozenset({"PROPOSED", "ACCEPTED", "REJECTED", "MANUAL"})
_VALID_REVISION_STATUSES = frozenset({"DRAFT", "LOCKED", "SUPERSEDED"})
_VALID_DOC_STATUSES = frozenset({"PENDING_INTAKE", "ANALYZED", "REJECTED", "REDACTED"})


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _iso_or_none(dt: Optional[datetime.datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc).isoformat()
    return dt.astimezone(datetime.timezone.utc).isoformat()


def _load_document_pages(db: Session, doc_id: str) -> List[DocumentPageORM]:
    return list(
        db.execute(
            select(DocumentPageORM)
            .where(DocumentPageORM.document_id == doc_id)
            .order_by(DocumentPageORM.page_number.asc())
        )
        .scalars()
        .all()
    )


def _load_latest_revision(db: Session, doc_id: str) -> Optional[ReviewRevisionORM]:
    return db.execute(
        select(ReviewRevisionORM)
        .where(ReviewRevisionORM.document_id == doc_id)
        .order_by(ReviewRevisionORM.revision_no.desc())
        .limit(1)
    ).scalar_one_or_none()


def _load_revision_regions(db: Session, revision_id: str) -> List[ReviewRegionORM]:
    return list(
        db.execute(
            select(ReviewRegionORM)
            .where(ReviewRegionORM.revision_id == revision_id)
            .order_by(ReviewRegionORM.page_number.asc(), ReviewRegionORM.created_at.asc())
        )
        .scalars()
        .all()
    )


def _normalize_group(raw: Optional[str]) -> CanonicalGroupName:
    upper = (raw or "MANUAL").upper()
    if upper in _VALID_CANONICAL_GROUPS:
        return cast(CanonicalGroupName, upper)
    return cast(Literal["MANUAL"], "MANUAL")


def _normalize_region_status(raw: str) -> RegionUpdateStatus:
    upper = (raw or "PROPOSED").upper()
    if upper in _VALID_REGION_STATUSES:
        return cast(RegionUpdateStatus, upper)
    return cast(Literal["PROPOSED"], "PROPOSED")


def _normalize_revision_status(raw: str) -> RevisionStatus:
    upper = (raw or "DRAFT").upper()
    if upper in _VALID_REVISION_STATUSES:
        return cast(RevisionStatus, upper)
    return cast(Literal["DRAFT"], "DRAFT")


def _normalize_doc_status(raw: str) -> DocumentStatus:
    upper = (raw or "PENDING_INTAKE").upper()
    if upper in _VALID_DOC_STATUSES:
        return cast(DocumentStatus, upper)
    return cast(Literal["PENDING_INTAKE"], "PENDING_INTAKE")


def _normalize_reviewed_pages(raw: object) -> Dict[str, bool]:
    if not isinstance(raw, dict):
        return {}
    cleaned: Dict[str, bool] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, bool):
            cleaned[k] = v
    return cleaned


def _rects_match(
    submitted: List[List[float]],
    existing: object,
    *,
    tol: float = 1e-4,
) -> bool:
    if not isinstance(existing, list) or len(submitted) != len(existing):
        return False
    for s_rect, e_rect in zip(submitted, existing):
        if not isinstance(e_rect, list) or len(s_rect) != 4 or len(e_rect) != 4:
            return False
        if any(abs(float(sv) - float(ev)) > tol for sv, ev in zip(s_rect, e_rect)):
            return False
    return True


def _has_active_analyze_job(db: Session, doc_id: str) -> bool:
    active_analyze = db.execute(
        select(JobORM.id)
        .where(
            JobORM.document_id == doc_id,
            JobORM.job_type == "ANALYZE",
            JobORM.status.in_(("QUEUED", "RUNNING")),
        )
        .limit(1)
    ).scalar_one_or_none()
    return active_analyze is not None


def _serialize_regions(
    db: Session,
    regions: List[ReviewRegionORM],
) -> List[ReviewRegionDTO]:
    entity_ids = [r.entity_id for r in regions if r.entity_id]
    entities_by_id: Dict[str, DetectedEntityORM] = {}
    if entity_ids:
        entity_rows = (
            db.execute(select(DetectedEntityORM).where(DetectedEntityORM.id.in_(entity_ids)))
            .scalars()
            .all()
        )
        entities_by_id = {e.id: e for e in entity_rows}

    result: List[ReviewRegionDTO] = []
    for reg in regions:
        ent = entities_by_id.get(reg.entity_id) if reg.entity_id else None
        raw_rects = reg.visual_rects if isinstance(reg.visual_rects, list) else []
        rects = [[float(c) for c in rect] for rect in raw_rects if isinstance(rect, list) and len(rect) == 4]
        status = _normalize_region_status(reg.status)
        provenance = "manual" if status == "MANUAL" or reg.provenance == "manual" else "auto"
        source = "manual" if provenance == "manual" else (ent.source if ent is not None else "model")
        result.append(
            ReviewRegionDTO(
                region_id=reg.id,
                entity_id=reg.entity_id,
                page_number=int(reg.page_number),
                canonical_group=_normalize_group(reg.canonical_group),
                visual_rects=rects,
                status=status,
                provenance=provenance,
                score=float(ent.confidence_score) if ent is not None else None,
                source=source,
                model_version=ent.model_version if ent is not None else None,
                resolution_reason=(
                    "manual_user_annotation" if provenance == "manual" else None
                ),
            )
        )
    return result


def _resolve_verification_status(db: Session, document_id: str, revision_id: str) -> VerificationStatus:
    return resolve_revision_verification_status(
        db,
        document_id=document_id,
        revision_id=revision_id,
    )


def build_review_document_response(db: Session, doc: DocumentORM) -> ReviewDocumentResponse:
    """Build the frontend-aligned ReviewDocumentResponse for GET/PATCH/LOCK/RETRY."""
    pages = _load_document_pages(db, doc.id)
    latest_rev = _load_latest_revision(db, doc.id)

    page_dtos = [
        ReviewPageDTO(
            page_number=int(p.page_number),
            preview_url=f"/api/v1/documents/{doc.id}/pages/{p.page_number}/preview",
            visual_width=float(p.visual_width),
            visual_height=float(p.visual_height),
            rotation_deg=int(p.rotation_deg),
            classification=p.classification or "NATIVE",
            quality=p.quality or "OK",
            has_untrusted_ocr_layer=bool(p.has_untrusted_ocr_layer),
            warnings=[str(w) for w in p.warnings] if isinstance(p.warnings, list) else [],
        )
        for p in pages
    ]

    if latest_rev is None:
        return ReviewDocumentResponse(
            document_id=doc.id,
            filename=doc.original_filename,
            title=doc.original_filename,
            status=_normalize_doc_status(doc.status),
            pages=page_dtos,
            regions=[],
            reviewed_pages={},
            revision_no=1,
            revision_status="DRAFT",
            locked_revision=None,
        )

    region_rows = _load_revision_regions(db, latest_rev.id)
    region_dtos = _serialize_regions(db, region_rows)
    rev_status = _normalize_revision_status(latest_rev.status)

    locked_dto: Optional[LockedRevisionDTO] = None
    if rev_status == "LOCKED":
        locked_dto = LockedRevisionDTO(
            revision_id=latest_rev.id,
            revision_no=int(latest_rev.revision_no),
            document_id=doc.id,
            filename=doc.original_filename,
            status="LOCKED",
            verification_status=_resolve_verification_status(db, doc.id, latest_rev.id),
            locked_at=_iso_or_none(latest_rev.locked_at),
            regions=region_dtos,
        )

    return ReviewDocumentResponse(
        document_id=doc.id,
        filename=doc.original_filename,
        title=doc.original_filename,
        status=_normalize_doc_status(doc.status),
        pages=page_dtos,
        regions=region_dtos,
        reviewed_pages=_normalize_reviewed_pages(latest_rev.reviewed_pages),
        revision_no=int(latest_rev.revision_no),
        revision_status=rev_status,
        locked_revision=locked_dto,
    )


def save_review_decisions(
    db: Session,
    *,
    doc: DocumentORM,
    payload: ReviewRevisionCreateRequest,
    current: AuthenticatedContext,
    config: SystemConfig,
) -> ReviewDocumentResponse:
    """Persist review decisions with optimistic locking (409) and CropBox bounds check (422)."""
    lock_active_document(db, doc)

    doc_status = (doc.status or "").upper()
    if doc_status in ("PENDING_INTAKE", "REJECTED"):
        raise ApiException(
            status_code=422,
            error_code="REVIEW_PRECONDITION_FAILED",
            message="Cannot modify review decisions before document analysis completes.",
        )

    if _has_active_analyze_job(db, doc.id):
        raise ApiException(
            status_code=409,
            error_code="ANALYSIS_ALREADY_IN_PROGRESS",
            message="Cannot modify review decisions while an analysis job is queued or running for this document.",
        )

    pages = _load_document_pages(db, doc.id)
    pages_by_num = {int(p.page_number): p for p in pages}

    latest_rev = _load_latest_revision(db, doc.id)
    if not pages or latest_rev is None:
        raise ApiException(
            status_code=422,
            error_code="REVIEW_PRECONDITION_FAILED",
            message="Cannot save review decisions before initial analysis pages and draft revision exist.",
        )

    current_rev_no = int(latest_rev.revision_no)

    if payload.expected_revision_no is None:
        raise ApiException(
            status_code=422,
            error_code="VALIDATION_ERROR",
            message="expected_revision_no is required when updating an existing review revision.",
        )

    if payload.expected_revision_no != current_rev_no:
        raise ApiException(
            status_code=409,
            error_code="REVISION_CONFLICT",
            message="Document revision has changed. Please reload the latest revision.",
            details={
                "expected_revision_no": payload.expected_revision_no,
                "current_revision_no": current_rev_no,
            },
        )

    existing_regions = _load_revision_regions(db, latest_rev.id)
    existing_by_id = {r.id: r for r in existing_regions}
    entity_id_counts: Dict[str, int] = {}
    for reg in existing_regions:
        if reg.entity_id:
            entity_id_counts[reg.entity_id] = entity_id_counts.get(reg.entity_id, 0) + 1
    existing_by_entity_id = {
        reg.entity_id: reg
        for reg in existing_regions
        if reg.entity_id and entity_id_counts.get(reg.entity_id) == 1
    }

    # Validate reviewed_pages references only existing document pages
    if payload.reviewed_pages is not None:
        for page_key in payload.reviewed_pages:
            if int(page_key) not in pages_by_num:
                raise ApiException(
                    status_code=422,
                    error_code="INVALID_PAGE_REFERENCE",
                    message="Reviewed page number does not exist on this document.",
                )

    resolved_regions: List[dict] = []
    seen_region_ids: set[str] = set()
    matched_existing_ids: set[str] = set()
    cumulative_rects = 0
    for item in payload.regions:
        if item.region_id in seen_region_ids:
            raise ApiException(
                status_code=422,
                error_code="DUPLICATE_REGION_ID",
                message="Duplicate region_id in review payload.",
            )
        seen_region_ids.add(item.region_id)

        prev = existing_by_id.get(item.region_id)
        if prev is None:
            prev = existing_by_entity_id.get(item.region_id)
        if prev is not None:
            if prev.id in matched_existing_ids:
                raise ApiException(
                    status_code=422,
                    error_code="DUPLICATE_REGION_ID",
                    message="Duplicate region reference in review payload.",
                )
            matched_existing_ids.add(prev.id)

        if prev is None:
            if item.status != "MANUAL":
                raise ApiException(
                    status_code=422,
                    error_code="INVALID_REGION_PROVENANCE",
                    message="New review regions must have status 'MANUAL'.",
                )
            provenance = "manual"
            entity_id = None
        elif prev.entity_id is not None or prev.provenance == "auto":
            if item.status == "MANUAL":
                raise ApiException(
                    status_code=422,
                    error_code="INVALID_REGION_STATUS_TRANSITION",
                    message="Cannot convert an auto-detected region into MANUAL status.",
                )
            if item.page_number is not None and int(item.page_number) != int(prev.page_number):
                raise ApiException(
                    status_code=422,
                    error_code="AUTO_REGION_IMMUTABLE",
                    message="Auto-detected regions cannot change page_number; add a MANUAL region instead.",
                )
            if item.visual_rects is not None and not _rects_match(item.visual_rects, prev.visual_rects):
                raise ApiException(
                    status_code=422,
                    error_code="AUTO_REGION_IMMUTABLE",
                    message="Auto-detected region geometry is immutable; add a MANUAL region to expand coverage.",
                )
            provenance = "auto"
            entity_id = prev.entity_id
        else:
            if item.status != "MANUAL":
                raise ApiException(
                    status_code=422,
                    error_code="INVALID_REGION_STATUS_TRANSITION",
                    message="Manual regions must retain MANUAL status.",
                )
            provenance = "manual"
            entity_id = None

        page_num: Optional[int]
        if provenance == "auto" and prev is not None:
            page_num = int(prev.page_number)
            rects = prev.visual_rects if isinstance(prev.visual_rects, list) else None
        else:
            page_num = item.page_number if item.page_number is not None else (prev.page_number if prev else None)
            rects = (
                item.visual_rects
                if item.visual_rects is not None
                else (prev.visual_rects if prev is not None and isinstance(prev.visual_rects, list) else None)
            )
        if page_num is None or page_num not in pages_by_num:
            raise ApiException(
                status_code=422,
                error_code="INVALID_PAGE_REFERENCE",
                message="Region references a page that does not exist on this document.",
            )
        page = pages_by_num[page_num]

        if not rects:
            raise ApiException(
                status_code=422,
                error_code="MISSING_VISUAL_RECTS",
                message="Each region must contain at least one bounding rectangle.",
            )
        cumulative_rects += len(rects)
        if cumulative_rects > MAX_TOTAL_RECTS_PER_REVIEW:
            raise ApiException(
                status_code=422,
                error_code="TOO_MANY_VISUAL_RECTS",
                message=f"Total visual_rects across all regions cannot exceed {MAX_TOTAL_RECTS_PER_REVIEW}.",
            )

        for rect in rects:
            x0, y0, x1, y1 = float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3])
            if (
                x0 < 0.0
                or y0 < 0.0
                or x1 > float(page.visual_width)
                or y1 > float(page.visual_height)
                or x1 <= x0
                or y1 <= y0
            ):
                raise ApiException(
                    status_code=422,
                    error_code="REGION_OUT_OF_BOUNDS",
                    message="Region bounding box exceeds page visual dimensions.",
                )

        canonical_group = (
            item.canonical_group
            if item.canonical_group is not None
            else (prev.canonical_group if prev is not None else "MANUAL")
        )
        resolved_regions.append(
            {
                "entity_id": entity_id,
                "page_number": page_num,
                "canonical_group": canonical_group,
                "visual_rects": [[float(c) for c in rect] for rect in rects],
                "status": item.status,
                "provenance": provenance,
            }
        )

    missing_auto_ids = [
        r.id
        for r in existing_regions
        if (r.entity_id is not None or r.provenance == "auto") and r.id not in matched_existing_ids
    ]
    if missing_auto_ids:
        raise ApiException(
            status_code=422,
            error_code="MISSING_AUTO_REGIONS",
            message=(
                "All auto-detected regions from the current revision must be included "
                "in review updates (reject them explicitly rather than omitting them)."
            ),
            details={"missing_count": len(missing_auto_ids)},
        )

    now = _utc_now()
    next_reviewed_pages = (
        dict(payload.reviewed_pages)
        if payload.reviewed_pages is not None
        else _normalize_reviewed_pages(latest_rev.reviewed_pages)
    )
    new_rev_no = current_rev_no + 1

    try:
        if latest_rev.status in ("DRAFT", "LOCKED"):
            latest_rev.status = "SUPERSEDED"
            db.flush()

        new_rev = ReviewRevisionORM(
            id=str(uuid.uuid4()),
            document_id=doc.id,
            revision_no=new_rev_no,
            status="DRAFT",
            pipeline_version=config.pipeline_version,
            model_version=config.default_ner_version,
            reviewed_pages=next_reviewed_pages,
            created_at=now,
        )
        db.add(new_rev)
        db.flush()

        for entry in resolved_regions:
            db.add(
                ReviewRegionORM(
                    id=str(uuid.uuid4()),
                    revision_id=new_rev.id,
                    entity_id=entry["entity_id"],
                    page_number=entry["page_number"],
                    canonical_group=entry["canonical_group"],
                    visual_rects=entry["visual_rects"],
                    status=entry["status"],
                    provenance=entry["provenance"],
                    created_at=now,
                )
            )

        if doc_status == "REDACTED":
            doc.status = "ANALYZED"
        doc.updated_at = now
        record_audit_event(
            db,
            action="REVIEW_SAVED",
            resource_type="review_revision",
            resource_id=new_rev.id,
            user_id=current.user.id,
            status="SUCCESS",
            metadata={"document_id": doc.id, "revision_no": new_rev_no, "regions_count": len(resolved_regions)},
            commit=False,
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiException(
            status_code=409,
            error_code="REVISION_CONFLICT",
            message="Concurrent review update detected. Please reload and retry.",
        ) from exc

    return build_review_document_response(db, doc)


def lock_review_revision(
    db: Session,
    *,
    doc: DocumentORM,
    payload: ReviewLockRequest,
    current: AuthenticatedContext,
) -> ReviewDocumentResponse:
    """Freeze the current DRAFT revision as an immutable LOCKED snapshot after checking all gates (BE-09)."""
    lock_active_document(db, doc)
    pages = _load_document_pages(db, doc.id)
    latest_rev = _load_latest_revision(db, doc.id)

    if latest_rev is None:
        raise ApiException(
            status_code=422,
            error_code="LOCK_PRECONDITION_FAILED",
            message="Cannot lock review before saving an initial draft revision.",
        )

    if int(latest_rev.revision_no) != payload.expected_revision_no:
        raise ApiException(
            status_code=409,
            error_code="REVISION_CONFLICT",
            message="Document revision has changed. Please reload before locking.",
            details={
                "expected_revision_no": payload.expected_revision_no,
                "current_revision_no": int(latest_rev.revision_no),
            },
        )

    if latest_rev.status == "LOCKED":
        return build_review_document_response(db, doc)

    if _has_active_analyze_job(db, doc.id):
        raise ApiException(
            status_code=409,
            error_code="ANALYSIS_ALREADY_IN_PROGRESS",
            message="Cannot lock review while an analysis job is queued or running for this document.",
        )

    if (doc.status or "").upper() != "ANALYZED":
        raise ApiException(
            status_code=422,
            error_code="LOCK_PRECONDITION_FAILED",
            message="Cannot lock review: document analysis is not complete.",
        )

    expected_page_count = int(doc.page_count or 0)
    if expected_page_count <= 0 or not pages:
        raise ApiException(
            status_code=422,
            error_code="LOCK_PRECONDITION_FAILED",
            message="Cannot lock review: document has no analyzed pages.",
        )

    expected_page_numbers = set(range(1, expected_page_count + 1))
    actual_page_numbers = {int(p.page_number) for p in pages}
    if actual_page_numbers != expected_page_numbers:
        raise ApiException(
            status_code=422,
            error_code="LOCK_PRECONDITION_FAILED",
            message="Cannot lock review: analyzed page set is incomplete for this document.",
        )

    failed_page = next((p for p in pages if (p.quality or "").upper() == "FAILED"), None)
    if failed_page is not None:
        raise ApiException(
            status_code=422,
            error_code="LOCK_PRECONDITION_FAILED",
            message=f"Cannot lock review: page {failed_page.page_number} failed analysis.",
        )

    reviewed_pages = _normalize_reviewed_pages(latest_rev.reviewed_pages)
    unreviewed_page = next(
        (p for p in pages if reviewed_pages.get(str(p.page_number)) is not True),
        None,
    )
    if unreviewed_page is not None:
        raise ApiException(
            status_code=422,
            error_code="LOCK_PRECONDITION_FAILED",
            message=f"Cannot lock review: page {unreviewed_page.page_number} has not been visually reviewed.",
        )

    regions = _load_revision_regions(db, latest_rev.id)
    pending_count = sum(1 for r in regions if (r.status or "").upper() == "PROPOSED")
    if pending_count > 0:
        raise ApiException(
            status_code=422,
            error_code="LOCK_PRECONDITION_FAILED",
            message=f"Cannot lock review: {pending_count} proposed region(s) still require a decision.",
        )

    now = _utc_now()
    latest_rev.status = "LOCKED"
    latest_rev.locked_by_user_id = current.user.id
    latest_rev.locked_at = now
    doc.updated_at = now

    record_audit_event(
        db,
        action="REVIEW_LOCKED",
        resource_type="review_revision",
        resource_id=latest_rev.id,
        user_id=current.user.id,
        status="SUCCESS",
        metadata={"document_id": doc.id, "revision_no": int(latest_rev.revision_no)},
        commit=False,
    )
    db.commit()
    return build_review_document_response(db, doc)


def retry_document_page(
    db: Session,
    *,
    doc: DocumentORM,
    page_number: int,
    current: AuthenticatedContext,
    config: SystemConfig,
) -> ReviewDocumentResponse:
    """Reset page reviewed state, supersede any locked revision, and enqueue a retry ANALYZE job."""
    lock_active_document(db, doc)
    pages = _load_document_pages(db, doc.id)
    target_page = next((p for p in pages if int(p.page_number) == page_number), None)
    if target_page is None:
        raise ApiException(
            status_code=404,
            error_code="PAGE_NOT_FOUND",
            message="Document page not found.",
        )

    latest_rev = _load_latest_revision(db, doc.id)
    if _has_active_analyze_job(db, doc.id):
        raise ApiException(
            status_code=409,
            error_code="ANALYSIS_ALREADY_IN_PROGRESS",
            message="An analysis job is already queued or running for this document.",
        )

    current_rev_no = int(latest_rev.revision_no) if latest_rev is not None else 1
    existing_regions = _load_revision_regions(db, latest_rev.id) if latest_rev is not None else []
    reviewed_pages = _normalize_reviewed_pages(latest_rev.reviewed_pages if latest_rev else None)
    reviewed_pages[str(page_number)] = False

    now = _utc_now()
    new_rev_no = current_rev_no + 1

    try:
        if latest_rev is not None and latest_rev.status in ("DRAFT", "LOCKED"):
            latest_rev.status = "SUPERSEDED"
            db.flush()

        new_rev = ReviewRevisionORM(
            id=str(uuid.uuid4()),
            document_id=doc.id,
            revision_no=new_rev_no,
            status="DRAFT",
            pipeline_version=config.pipeline_version,
            model_version=config.default_ner_version,
            reviewed_pages=reviewed_pages,
            created_at=now,
        )
        db.add(new_rev)
        db.flush()

        for prev in existing_regions:
            db.add(
                ReviewRegionORM(
                    id=str(uuid.uuid4()),
                    revision_id=new_rev.id,
                    entity_id=prev.entity_id,
                    page_number=prev.page_number,
                    canonical_group=prev.canonical_group,
                    visual_rects=prev.visual_rects,
                    status=prev.status,
                    provenance=prev.provenance,
                    created_at=now,
                )
            )

        job_id = str(uuid.uuid4())
        db.add(
            JobORM(
                id=job_id,
                document_id=doc.id,
                job_type="ANALYZE",
                status="QUEUED",
                attempt=0,
                max_attempts=3,
                available_at=now,
                idempotency_key=f"retry:{doc.id}:p{page_number}:r{new_rev_no}",
                created_at=now,
                updated_at=now,
            )
        )
        if (doc.status or "").upper() == "REDACTED":
            doc.status = "ANALYZED"
        doc.updated_at = now
        record_audit_event(
            db,
            action="PAGE_RETRY_REQUESTED",
            resource_type="document",
            resource_id=doc.id,
            user_id=current.user.id,
            status="SUCCESS",
            metadata={"page_number": page_number, "job_id": job_id, "revision_no": new_rev_no},
            commit=False,
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiException(
            status_code=409,
            error_code="REVISION_CONFLICT",
            message="Concurrent retry or revision update detected. Please reload and retry.",
        ) from exc
    return build_review_document_response(db, doc)
