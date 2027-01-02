"""SQLAlchemy 2.x database engine and FastAPI session dependency (CORE-03 / BE-01..08)."""

from __future__ import annotations

from collections.abc import Generator
from functools import lru_cache
from pathlib import Path
from typing import Any

from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from fastapi import Request
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

CORE_REQUIRED_TABLES = frozenset(
    {
        "users",
        "sessions",
        "login_rate_limits",
        "documents",
        "document_pages",
        "detected_entities",
        "review_revisions",
        "review_regions",
        "jobs",
        "export_artifacts",
        "verification_reports",
        "audit_logs",
    }
)


@lru_cache(maxsize=1)
def get_expected_alembic_heads() -> frozenset[str]:
    """Read expected Alembic head revision ID(s) from the repository alembic/ directory."""
    repo_root = Path(__file__).resolve().parents[2]
    alembic_dir = repo_root / "alembic"
    cfg = AlembicConfig()
    cfg.set_main_option("script_location", str(alembic_dir))
    script_dir = ScriptDirectory.from_config(cfg)
    return frozenset(script_dir.get_heads())


def normalize_database_url(database_url: str) -> str:
    """Normalize plain postgresql:// URLs to psycopg v3 driver while preserving other schemes."""
    raw = database_url.strip()
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw[len("postgresql://") :]
    if raw.startswith("postgres://"):
        return "postgresql+psycopg://" + raw[len("postgres://") :]
    return raw


def create_db_engine(database_url: str, *, echo: bool = False) -> Engine:
    """Create a configured SQLAlchemy 2.x Engine for PostgreSQL 16 (or SQLite in unit tests)."""
    normalized = normalize_database_url(database_url)
    kwargs: dict[str, Any] = {
        "echo": echo,
        "pool_pre_ping": True,
        "future": True,
    }
    if normalized.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        if normalized in ("sqlite://", "sqlite:///:memory:"):
            kwargs["poolclass"] = StaticPool
    return create_engine(normalized, **kwargs)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a standard non-autocommit SQLAlchemy Session factory."""
    return sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def check_db_connection(engine: Engine) -> bool:
    """Verify database connectivity with a lightweight SELECT 1 probe."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def check_db_readiness(engine: Engine) -> tuple[bool, str]:
    """Verify DB connectivity, presence of all core tables, and Alembic head revision on PostgreSQL."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            table_names = set(inspect(conn).get_table_names())
            if not CORE_REQUIRED_TABLES.issubset(table_names):
                return False, "schema_not_ready"

            if engine.dialect.name == "postgresql":
                if "alembic_version" not in table_names:
                    return False, "schema_not_ready"
                current_revs = {
                    str(row[0])
                    for row in conn.execute(text("SELECT version_num FROM alembic_version")).all()
                }
                expected_heads = get_expected_alembic_heads()
                if not expected_heads or current_revs != expected_heads:
                    return False, "schema_not_ready"
        return True, "ok"
    except Exception:
        return False, "unavailable"


def get_db(request: Request) -> Generator[Session, None, None]:
    """FastAPI dependency yielding a per-request SQLAlchemy Session."""
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    db = session_factory()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
