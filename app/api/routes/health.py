"""Liveness, database readiness, and PII-free operational metrics routes (/health, /ready, /metrics)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import DocumentORM, JobORM
from app.db.session import check_db_readiness, get_db
from app.security.audit import record_audit_event
from app.security.errors import ApiException
from app.security.rbac import AuthenticatedContext, get_current_user
from config.system_config import SystemConfig

router = APIRouter(tags=["health"])

_QUEUE_BACKLOG_ALERT_THRESHOLD = 25
_DISK_FREE_PERCENT_ALERT_THRESHOLD = 10.0


def _resolve_disk_probe_path(target: Path) -> Path:
    current = target.resolve()
    while not current.exists() and current != current.parent:
        current = current.parent
    return current


@router.get("/health")
def health(request: Request) -> dict[str, str]:
    """Lightweight liveness probe for container orchestrators."""
    cfg: SystemConfig = request.app.state.config
    return {
        "status": "ok",
        "version": cfg.system_version,
        "api_version": cfg.api_version,
    }


@router.get("/ready")
def ready(request: Request) -> JSONResponse:
    """Readiness probe verifying database connectivity, core schema tables, and Alembic head."""
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "database": "unavailable"},
        )
    db_ok, db_state = check_db_readiness(engine)
    if not db_ok:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "database": db_state},
        )
    return JSONResponse(
        status_code=200,
        content={"status": "ready", "database": "ok"},
    )


@router.get("/metrics")
def metrics(
    request: Request,
    response: Response,
    current: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Admin-only PII-free operational metrics for queue health and disk headroom (OPS-04)."""
    response.headers["Cache-Control"] = "no-store"
    if (current.user.role or "").lower() != "admin":
        record_audit_event(
            db,
            action="ACCESS_DENIED",
            resource_type="metrics",
            user_id=current.user.id,
            status="DENIED",
            metadata={"reason": "admin_role_required"},
        )
        raise ApiException(
            status_code=403,
            error_code="FORBIDDEN",
            message="Admin privileges are required to view operational metrics.",
        )

    cfg: SystemConfig = request.app.state.config

    job_counts: Dict[str, int] = {
        "QUEUED": 0,
        "RUNNING": 0,
        "SUCCEEDED": 0,
        "FAILED": 0,
        "CANCELLED": 0,
    }
    for status_name, count_val in db.execute(
        select(JobORM.status, func.count(JobORM.id)).group_by(JobORM.status)
    ).all():
        key = str(status_name or "").upper()
        if key in job_counts:
            job_counts[key] = int(count_val or 0)

    active_docs = int(
        db.execute(
            select(func.count(DocumentORM.id)).where(DocumentORM.deleted_at.is_(None))
        ).scalar_one()
        or 0
    )
    tombstoned_docs = int(
        db.execute(
            select(func.count(DocumentORM.id)).where(DocumentORM.deleted_at.is_not(None))
        ).scalar_one()
        or 0
    )

    ranked_jobs = (
        select(
            JobORM.status.label("status"),
            func.row_number()
            .over(
                partition_by=(JobORM.document_id, JobORM.job_type),
                order_by=(JobORM.created_at.desc().nulls_last(), JobORM.id.desc()),
            )
            .label("rn"),
        )
        .join(DocumentORM, DocumentORM.id == JobORM.document_id)
        .where(DocumentORM.deleted_at.is_(None))
        .subquery()
    )
    active_failed_jobs = int(
        db.execute(
            select(func.count())
            .select_from(ranked_jobs)
            .where(ranked_jobs.c.rn == 1, ranked_jobs.c.status == "FAILED")
        ).scalar_one()
        or 0
    )

    usage = shutil.disk_usage(_resolve_disk_probe_path(cfg.storage_root))
    free_percent = round((usage.free / usage.total) * 100.0, 2) if usage.total > 0 else 0.0

    alerts: List[str] = []
    if active_failed_jobs > 0:
        alerts.append("FAILED_JOBS_PRESENT")
    if job_counts["QUEUED"] >= _QUEUE_BACKLOG_ALERT_THRESHOLD:
        alerts.append("QUEUE_BACKLOG_HIGH")
    if free_percent < _DISK_FREE_PERCENT_ALERT_THRESHOLD:
        alerts.append("STORAGE_DISK_LOW")

    return {
        "status": "degraded" if alerts else "ok",
        "version": cfg.system_version,
        "pipeline_version": cfg.pipeline_version,
        "jobs": {**job_counts, "active_failed": active_failed_jobs},
        "documents": {
            "active": active_docs,
            "tombstoned": tombstoned_docs,
        },
        "storage": {
            "total_bytes": int(usage.total),
            "used_bytes": int(usage.used),
            "free_bytes": int(usage.free),
            "free_percent": free_percent,
        },
        "alerts": alerts,
    }
