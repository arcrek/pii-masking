"""Database ORM models and schema DDL (CORE-03).

Schema covers:
- users: Demo / system accounts with Argon2/bcrypt password hash
- sessions: Active login sessions with revocation support
- login_rate_limits: Login rate-limiting entries keyed by (username, client_ip)
- documents: Uploaded documents with soft deletion (deleted_at)
- document_pages: Page-level metadata, unrot_width, unrot_height, mediabox, cropbox
- detected_entities: Raw PII entities detected by ML/rules with text_hash
- review_revisions: Document review revision snapshots with pipeline_version and model_version
- review_regions: Reviewer approved/modified redaction regions (default status PROPOSED)
- jobs: Asynchronous processing jobs with available_at, max_attempts, and idempotency
- export_artifacts: Generated redacted PDF artifacts with checksum
- verification_reports: Independent verification results
- audit_logs: PII-free operational audit logging
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Any, Optional

try:
    from sqlalchemy import (
        JSON,
        BigInteger,
        Boolean,
        DateTime,
        Double,
        ForeignKey,
        Index,
        Integer,
        String,
        Text,
        UniqueConstraint,
        false,
        func,
        text,
        true,
    )
    from sqlalchemy.dialects.postgresql import JSONB
    from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

    _SQLALCHEMY_AVAILABLE = True
except ImportError:  # pragma: no cover - optional when running DDL-only tests without SQLAlchemy
    _SQLALCHEMY_AVAILABLE = False

# PostgreSQL 16 DDL Scripts with Partial Unique Indexes
SQL_SCHEMA_DDL = """
-- Users & Auth
CREATE TABLE IF NOT EXISTS users (
    id VARCHAR(36) PRIMARY KEY,
    username VARCHAR(64) UNIQUE NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role VARCHAR(32) NOT NULL DEFAULT 'reviewer',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS sessions (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_jti VARCHAR(64) UNIQUE NOT NULL,
    ip_address VARCHAR(45) NOT NULL,
    user_agent TEXT,
    is_revoked BOOLEAN NOT NULL DEFAULT FALSE,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions (user_id);

CREATE TABLE IF NOT EXISTS login_rate_limits (
    key VARCHAR(128) PRIMARY KEY, -- hash of (username, client_ip)
    attempts INTEGER NOT NULL DEFAULT 1,
    locked_until TIMESTAMP WITH TIME ZONE,
    last_attempt_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Documents & Pages
CREATE TABLE IF NOT EXISTS documents (
    id VARCHAR(36) PRIMARY KEY,
    owner_id VARCHAR(36) NOT NULL REFERENCES users(id),
    original_filename VARCHAR(255) NOT NULL,
    file_size_bytes BIGINT NOT NULL,
    sha256_checksum VARCHAR(64) NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'PENDING_INTAKE', -- PENDING_INTAKE, ANALYZED, REJECTED, REDACTED
    page_count INTEGER NOT NULL DEFAULT 0,
    storage_path VARCHAR(512) NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE, -- Tombstone soft-delete
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_documents_owner_deleted ON documents (owner_id, deleted_at);

CREATE TABLE IF NOT EXISTS document_pages (
    id VARCHAR(36) PRIMARY KEY,
    document_id VARCHAR(36) NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    classification VARCHAR(32) NOT NULL, -- NATIVE, SCANNED_FLATTENED, MIXED
    quality VARCHAR(32) NOT NULL DEFAULT 'OK', -- OK, NEEDS_ATTENTION, FAILED
    unrot_width DOUBLE PRECISION NOT NULL,
    unrot_height DOUBLE PRECISION NOT NULL,
    visual_width DOUBLE PRECISION NOT NULL,
    visual_height DOUBLE PRECISION NOT NULL,
    rotation_deg INTEGER NOT NULL DEFAULT 0,
    mediabox JSONB,
    cropbox JSONB,
    has_untrusted_ocr_layer BOOLEAN NOT NULL DEFAULT FALSE,
    warnings JSONB,
    preview_path VARCHAR(512),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_doc_page UNIQUE (document_id, page_number)
);

-- Entities & Revisions
CREATE TABLE IF NOT EXISTS detected_entities (
    id VARCHAR(36) PRIMARY KEY,
    document_id VARCHAR(36) NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    raw_label VARCHAR(64) NOT NULL,
    canonical_group VARCHAR(32) NOT NULL,
    char_start INTEGER NOT NULL,
    char_end INTEGER NOT NULL,
    text_hash VARCHAR(64),
    confidence_score DOUBLE PRECISION NOT NULL,
    source VARCHAR(32) NOT NULL, -- rule, model, hybrid
    model_version VARCHAR(32) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS review_revisions (
    id VARCHAR(36) PRIMARY KEY,
    document_id VARCHAR(36) NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    revision_no INTEGER NOT NULL DEFAULT 1,
    status VARCHAR(32) NOT NULL DEFAULT 'DRAFT', -- DRAFT, LOCKED, SUPERSEDED
    pipeline_version VARCHAR(32) NOT NULL DEFAULT '1.0.0',
    model_version VARCHAR(32) NOT NULL DEFAULT '1.0.0',
    reviewed_pages JSONB,
    locked_by_user_id VARCHAR(36) REFERENCES users(id),
    locked_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_doc_revision UNIQUE (document_id, revision_no)
);

-- Partial unique index: Only one active DRAFT per document allowed (Finding 8)
CREATE UNIQUE INDEX IF NOT EXISTS uq_one_draft_per_doc ON review_revisions (document_id) WHERE status = 'DRAFT';

CREATE TABLE IF NOT EXISTS review_regions (
    id VARCHAR(36) PRIMARY KEY,
    revision_id VARCHAR(36) NOT NULL REFERENCES review_revisions(id) ON DELETE CASCADE,
    entity_id VARCHAR(36) REFERENCES detected_entities(id) ON DELETE SET NULL,
    page_number INTEGER NOT NULL,
    canonical_group VARCHAR(32) NOT NULL,
    visual_rects JSONB NOT NULL, -- array of [x0, y0, x1, y1]
    status VARCHAR(32) NOT NULL DEFAULT 'PROPOSED', -- PROPOSED, ACCEPTED, REJECTED, MANUAL
    provenance VARCHAR(32) NOT NULL DEFAULT 'auto', -- auto, manual
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_review_regions_revision_id ON review_regions (revision_id);

-- Jobs & Queue (PostgreSQL SKIP LOCKED Queue)
CREATE TABLE IF NOT EXISTS jobs (
    id VARCHAR(36) PRIMARY KEY,
    document_id VARCHAR(36) NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    job_type VARCHAR(32) NOT NULL, -- ANALYZE, EXPORT
    status VARCHAR(32) NOT NULL DEFAULT 'QUEUED', -- QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED
    attempt INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3, -- Finding 9
    available_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    lease_expires_at TIMESTAMP WITH TIME ZONE,
    idempotency_key VARCHAR(128),
    error_message TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Partial index for active jobs
CREATE INDEX IF NOT EXISTS idx_jobs_active ON jobs (status, available_at) WHERE status IN ('QUEUED', 'RUNNING');

-- Partial unique index for idempotency: failed/cancelled jobs can be retried cleanly (Finding 9)
CREATE UNIQUE INDEX IF NOT EXISTS uq_jobs_active_idempotency ON jobs (idempotency_key) WHERE status IN ('QUEUED', 'RUNNING', 'SUCCEEDED');

CREATE INDEX IF NOT EXISTS idx_jobs_document_id ON jobs (document_id);

-- Output & Verification
CREATE TABLE IF NOT EXISTS export_artifacts (
    id VARCHAR(36) PRIMARY KEY,
    document_id VARCHAR(36) NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    revision_id VARCHAR(36) NOT NULL REFERENCES review_revisions(id),
    storage_path VARCHAR(512) NOT NULL,
    sha256_checksum VARCHAR(64) NOT NULL,
    file_size_bytes BIGINT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS verification_reports (
    id VARCHAR(36) PRIMARY KEY,
    export_id VARCHAR(36) REFERENCES export_artifacts(id) ON DELETE CASCADE,
    document_id VARCHAR(36) REFERENCES documents(id) ON DELETE CASCADE,
    revision_id VARCHAR(36) REFERENCES review_revisions(id) ON DELETE CASCADE,
    overall_status VARCHAR(32) NOT NULL, -- PASS, FAIL, INCONCLUSIVE
    details JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_verification_reports_doc_rev ON verification_reports (document_id, revision_id);
CREATE INDEX IF NOT EXISTS idx_verification_reports_export_id ON verification_reports (export_id);

CREATE TABLE IF NOT EXISTS audit_logs (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36),
    action VARCHAR(64) NOT NULL,
    resource_type VARCHAR(32) NOT NULL,
    resource_id VARCHAR(36),
    status VARCHAR(32) NOT NULL,
    metadata JSONB, -- Strictly NO raw PII
    timestamp TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
"""


@dataclass
class UserModel:
    id: str
    username: str
    password_hash: str
    role: str = "reviewer"
    is_active: bool = True
    created_at: Optional[datetime.datetime] = None


@dataclass
class SessionModel:
    id: str
    user_id: str
    token_jti: str
    ip_address: str
    user_agent: Optional[str]
    expires_at: datetime.datetime
    is_revoked: bool = False
    created_at: Optional[datetime.datetime] = None


@dataclass
class DocumentModel:
    id: str
    owner_id: str
    original_filename: str
    file_size_bytes: int
    sha256_checksum: str
    storage_path: str
    status: str = "PENDING_INTAKE"
    page_count: int = 0
    deleted_at: Optional[datetime.datetime] = None
    created_at: Optional[datetime.datetime] = None


@dataclass
class JobModel:
    id: str
    document_id: str
    job_type: str
    status: str = "QUEUED"
    attempt: int = 0
    max_attempts: int = 3
    idempotency_key: Optional[str] = None
    error_message: Optional[str] = None
    created_at: Optional[datetime.datetime] = None


if _SQLALCHEMY_AVAILABLE:
    JSONB_TYPE = JSON().with_variant(JSONB(), "postgresql")

    class Base(DeclarativeBase):
        """Declarative base for all CORE-03 SQLAlchemy 2.x ORM models."""

        pass

    class UserORM(Base):
        """ORM model for `users` table."""

        __tablename__ = "users"

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
        password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
        role: Mapped[str] = mapped_column(
            String(32),
            nullable=False,
            default="reviewer",
            server_default=text("'reviewer'"),
        )
        is_active: Mapped[bool] = mapped_column(
            Boolean,
            nullable=False,
            default=True,
            server_default=true(),
        )
        created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )
        updated_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )

    class SessionORM(Base):
        """ORM model for `sessions` table."""

        __tablename__ = "sessions"
        __table_args__ = (
            Index("idx_sessions_user_id", "user_id"),
        )

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        user_id: Mapped[str] = mapped_column(
            String(36),
            ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        )
        token_jti: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
        ip_address: Mapped[str] = mapped_column(String(45), nullable=False)
        user_agent: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
        is_revoked: Mapped[bool] = mapped_column(
            Boolean,
            nullable=False,
            default=False,
            server_default=false(),
        )
        expires_at: Mapped[datetime.datetime] = mapped_column(
            DateTime(timezone=True),
            nullable=False,
        )
        created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )

    class LoginRateLimitORM(Base):
        """ORM model for `login_rate_limits` table."""

        __tablename__ = "login_rate_limits"

        key: Mapped[str] = mapped_column(String(128), primary_key=True)
        attempts: Mapped[int] = mapped_column(
            Integer,
            nullable=False,
            default=1,
            server_default=text("1"),
        )
        locked_until: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
        )
        last_attempt_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )

    class DocumentORM(Base):
        """ORM model for `documents` table."""

        __tablename__ = "documents"
        __table_args__ = (
            Index("idx_documents_owner_deleted", "owner_id", "deleted_at"),
        )

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        owner_id: Mapped[str] = mapped_column(
            String(36),
            ForeignKey("users.id"),
            nullable=False,
        )
        original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
        file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
        sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
        status: Mapped[str] = mapped_column(
            String(32),
            nullable=False,
            default="PENDING_INTAKE",
            server_default=text("'PENDING_INTAKE'"),
        )
        page_count: Mapped[int] = mapped_column(
            Integer,
            nullable=False,
            default=0,
            server_default=text("0"),
        )
        storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
        deleted_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
        )
        created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )
        updated_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )

    class DocumentPageORM(Base):
        """ORM model for `document_pages` table."""

        __tablename__ = "document_pages"
        __table_args__ = (
            UniqueConstraint("document_id", "page_number", name="uq_doc_page"),
        )

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        document_id: Mapped[str] = mapped_column(
            String(36),
            ForeignKey("documents.id", ondelete="CASCADE"),
            nullable=False,
        )
        page_number: Mapped[int] = mapped_column(Integer, nullable=False)
        classification: Mapped[str] = mapped_column(String(32), nullable=False)
        quality: Mapped[str] = mapped_column(
            String(32),
            nullable=False,
            default="OK",
            server_default=text("'OK'"),
        )
        unrot_width: Mapped[float] = mapped_column(Double, nullable=False)
        unrot_height: Mapped[float] = mapped_column(Double, nullable=False)
        visual_width: Mapped[float] = mapped_column(Double, nullable=False)
        visual_height: Mapped[float] = mapped_column(Double, nullable=False)
        rotation_deg: Mapped[int] = mapped_column(
            Integer,
            nullable=False,
            default=0,
            server_default=text("0"),
        )
        mediabox: Mapped[Optional[Any]] = mapped_column(JSONB_TYPE, nullable=True)
        cropbox: Mapped[Optional[Any]] = mapped_column(JSONB_TYPE, nullable=True)
        has_untrusted_ocr_layer: Mapped[bool] = mapped_column(
            Boolean,
            nullable=False,
            default=False,
            server_default=false(),
        )
        warnings: Mapped[Optional[Any]] = mapped_column(JSONB_TYPE, nullable=True)
        preview_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
        created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )

    class DetectedEntityORM(Base):
        """ORM model for `detected_entities` table."""

        __tablename__ = "detected_entities"

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        document_id: Mapped[str] = mapped_column(
            String(36),
            ForeignKey("documents.id", ondelete="CASCADE"),
            nullable=False,
        )
        page_number: Mapped[int] = mapped_column(Integer, nullable=False)
        raw_label: Mapped[str] = mapped_column(String(64), nullable=False)
        canonical_group: Mapped[str] = mapped_column(String(32), nullable=False)
        char_start: Mapped[int] = mapped_column(Integer, nullable=False)
        char_end: Mapped[int] = mapped_column(Integer, nullable=False)
        text_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
        confidence_score: Mapped[float] = mapped_column(Double, nullable=False)
        source: Mapped[str] = mapped_column(String(32), nullable=False)
        model_version: Mapped[str] = mapped_column(String(32), nullable=False)
        created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )

    class ReviewRevisionORM(Base):
        """ORM model for `review_revisions` table."""

        __tablename__ = "review_revisions"
        __table_args__ = (
            UniqueConstraint("document_id", "revision_no", name="uq_doc_revision"),
            Index(
                "uq_one_draft_per_doc",
                "document_id",
                unique=True,
                postgresql_where=text("status = 'DRAFT'"),
                sqlite_where=text("status = 'DRAFT'"),
            ),
        )

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        document_id: Mapped[str] = mapped_column(
            String(36),
            ForeignKey("documents.id", ondelete="CASCADE"),
            nullable=False,
        )
        revision_no: Mapped[int] = mapped_column(
            Integer,
            nullable=False,
            default=1,
            server_default=text("1"),
        )
        status: Mapped[str] = mapped_column(
            String(32),
            nullable=False,
            default="DRAFT",
            server_default=text("'DRAFT'"),
        )
        pipeline_version: Mapped[str] = mapped_column(
            String(32),
            nullable=False,
            default="1.0.0",
            server_default=text("'1.0.0'"),
        )
        model_version: Mapped[str] = mapped_column(
            String(32),
            nullable=False,
            default="1.0.0",
            server_default=text("'1.0.0'"),
        )
        reviewed_pages: Mapped[Optional[Any]] = mapped_column(JSONB_TYPE, nullable=True)
        locked_by_user_id: Mapped[Optional[str]] = mapped_column(
            String(36),
            ForeignKey("users.id"),
            nullable=True,
        )
        locked_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
        )
        created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )

    class ReviewRegionORM(Base):
        """ORM model for `review_regions` table."""

        __tablename__ = "review_regions"
        __table_args__ = (
            Index("idx_review_regions_revision_id", "revision_id"),
        )

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        revision_id: Mapped[str] = mapped_column(
            String(36),
            ForeignKey("review_revisions.id", ondelete="CASCADE"),
            nullable=False,
        )
        entity_id: Mapped[Optional[str]] = mapped_column(
            String(36),
            ForeignKey("detected_entities.id", ondelete="SET NULL"),
            nullable=True,
        )
        page_number: Mapped[int] = mapped_column(Integer, nullable=False)
        canonical_group: Mapped[str] = mapped_column(String(32), nullable=False)
        visual_rects: Mapped[Any] = mapped_column(JSONB_TYPE, nullable=False)
        status: Mapped[str] = mapped_column(
            String(32),
            nullable=False,
            default="PROPOSED",
            server_default=text("'PROPOSED'"),
        )
        provenance: Mapped[str] = mapped_column(
            String(32),
            nullable=False,
            default="auto",
            server_default=text("'auto'"),
        )
        created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )

    class JobORM(Base):
        """ORM model for `jobs` table."""

        __tablename__ = "jobs"
        __table_args__ = (
            Index("idx_jobs_document_id", "document_id"),
            Index(
                "idx_jobs_active",
                "status",
                "available_at",
                postgresql_where=text("status IN ('QUEUED', 'RUNNING')"),
                sqlite_where=text("status IN ('QUEUED', 'RUNNING')"),
            ),
            Index(
                "uq_jobs_active_idempotency",
                "idempotency_key",
                unique=True,
                postgresql_where=text("status IN ('QUEUED', 'RUNNING', 'SUCCEEDED')"),
                sqlite_where=text("status IN ('QUEUED', 'RUNNING', 'SUCCEEDED')"),
            ),
        )

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        document_id: Mapped[str] = mapped_column(
            String(36),
            ForeignKey("documents.id", ondelete="CASCADE"),
            nullable=False,
        )
        job_type: Mapped[str] = mapped_column(String(32), nullable=False)
        status: Mapped[str] = mapped_column(
            String(32),
            nullable=False,
            default="QUEUED",
            server_default=text("'QUEUED'"),
        )
        attempt: Mapped[int] = mapped_column(
            Integer,
            nullable=False,
            default=0,
            server_default=text("0"),
        )
        max_attempts: Mapped[int] = mapped_column(
            Integer,
            nullable=False,
            default=3,
            server_default=text("3"),
        )
        available_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )
        lease_expires_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
        )
        idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
        error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
        created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )
        updated_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )

    class ExportArtifactORM(Base):
        """ORM model for `export_artifacts` table."""

        __tablename__ = "export_artifacts"

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        document_id: Mapped[str] = mapped_column(
            String(36),
            ForeignKey("documents.id", ondelete="CASCADE"),
            nullable=False,
        )
        revision_id: Mapped[str] = mapped_column(
            String(36),
            ForeignKey("review_revisions.id"),
            nullable=False,
        )
        storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
        sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
        file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
        created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )

    class VerificationReportORM(Base):
        """ORM model for `verification_reports` table."""

        __tablename__ = "verification_reports"
        __table_args__ = (
            Index("idx_verification_reports_doc_rev", "document_id", "revision_id"),
            Index("idx_verification_reports_export_id", "export_id"),
        )

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        export_id: Mapped[Optional[str]] = mapped_column(
            String(36),
            ForeignKey("export_artifacts.id", ondelete="CASCADE"),
            nullable=True,
        )
        document_id: Mapped[Optional[str]] = mapped_column(
            String(36),
            ForeignKey("documents.id", ondelete="CASCADE"),
            nullable=True,
        )
        revision_id: Mapped[Optional[str]] = mapped_column(
            String(36),
            ForeignKey("review_revisions.id", ondelete="CASCADE"),
            nullable=True,
        )
        overall_status: Mapped[str] = mapped_column(String(32), nullable=False)
        details: Mapped[Any] = mapped_column(JSONB_TYPE, nullable=False)
        created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )

    class AuditLogORM(Base):
        """ORM model for `audit_logs` table (PII-free audit trail)."""

        __tablename__ = "audit_logs"

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        user_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
        action: Mapped[str] = mapped_column(String(64), nullable=False)
        resource_type: Mapped[str] = mapped_column(String(32), nullable=False)
        resource_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
        status: Mapped[str] = mapped_column(String(32), nullable=False)
        metadata_: Mapped[Optional[Any]] = mapped_column("metadata", JSONB_TYPE, nullable=True)
        timestamp: Mapped[Optional[datetime.datetime]] = mapped_column(
            DateTime(timezone=True),
            nullable=True,
            server_default=func.current_timestamp(),
        )
