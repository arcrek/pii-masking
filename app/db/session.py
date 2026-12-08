"""SQLAlchemy 2.x database engine and FastAPI session dependency (CORE-03 / BE-01..08)."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from fastapi import Request
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool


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
