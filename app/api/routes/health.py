"""Liveness and database readiness routes (/health, /ready)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.db.session import check_db_connection
from config.system_config import SystemConfig

router = APIRouter(tags=["health"])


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
    """Readiness probe verifying database connectivity."""
    engine = getattr(request.app.state, "engine", None)
    db_ok = engine is not None and check_db_connection(engine)
    if not db_ok:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "database": "unavailable"},
        )
    return JSONResponse(
        status_code=200,
        content={"status": "ready", "database": "ok"},
    )
