"""Add reviewed_pages JSONB to review_revisions and hot FK indexes (BE-08/BE-09).

Revision ID: 0002_reviewed_pages_fk_idx
Revises: 0001_initial_core03_schema
Create Date: 2026-12-07 00:00:00+00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002_reviewed_pages_fk_idx"
down_revision = "0001_initial_core03_schema"
branch_labels = None
depends_on = None

JSONB_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.add_column(
        "review_revisions",
        sa.Column("reviewed_pages", JSONB_TYPE, nullable=True),
    )
    op.create_index(
        "idx_documents_owner_deleted",
        "documents",
        ["owner_id", "deleted_at"],
        unique=False,
    )
    op.create_index(
        "idx_sessions_user_id",
        "sessions",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "idx_review_regions_revision_id",
        "review_regions",
        ["revision_id"],
        unique=False,
    )
    op.create_index(
        "idx_jobs_document_id",
        "jobs",
        ["document_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_jobs_document_id", table_name="jobs")
    op.drop_index("idx_review_regions_revision_id", table_name="review_regions")
    op.drop_index("idx_sessions_user_id", table_name="sessions")
    op.drop_index("idx_documents_owner_deleted", table_name="documents")
    op.drop_column("review_revisions", "reviewed_pages")
