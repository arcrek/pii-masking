"""Alembic migration environment for PII Detection & Redaction MVP."""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.db.models import Base
from config.system_config import get_config

# Alembic Config object, providing access to values in alembic.ini.
config = context.config

# Configure Python logging from alembic.ini when present.
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Target metadata for autogenerate support.
target_metadata = Base.metadata


def _resolve_database_url() -> str:
    """Resolve database URL from environment, SystemConfig, or alembic.ini."""
    url = (os.environ.get("DATABASE_URL") or "").strip() or get_config().database_url.strip()
    if not url:
        url = (config.get_main_option("sqlalchemy.url") or "").strip()
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not configured. Set DATABASE_URL in the environment or .env."
        )
    return url


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode without a live DBAPI connection."""
    url = _resolve_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode using an Engine and live connection."""
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = _resolve_database_url()

    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
