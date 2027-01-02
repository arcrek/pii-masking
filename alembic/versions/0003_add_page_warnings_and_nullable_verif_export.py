"""Add document_pages.warnings JSONB and nullable verification_reports.export_id with document/revision FKs.

Revision ID: 0003_page_warnings_verif_fks
Revises: 0002_reviewed_pages_fk_idx
Create Date: 2026-12-17 00:00:00+00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003_page_warnings_verif_fks"
down_revision = "0002_reviewed_pages_fk_idx"
branch_labels = None
depends_on = None

JSONB_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.add_column(
        "document_pages",
        sa.Column("warnings", JSONB_TYPE, nullable=True),
    )

    with op.batch_alter_table("verification_reports") as batch_op:
        batch_op.add_column(sa.Column("document_id", sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column("revision_id", sa.String(length=36), nullable=True))
        batch_op.alter_column(
            "export_id",
            existing_type=sa.String(length=36),
            nullable=True,
        )
        batch_op.create_foreign_key(
            "fk_verification_reports_document_id",
            "documents",
            ["document_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_foreign_key(
            "fk_verification_reports_revision_id",
            "review_revisions",
            ["revision_id"],
            ["id"],
            ondelete="CASCADE",
        )

    # Backfill document_id and revision_id for any pre-existing verification reports
    op.execute(
        sa.text(
            """
            UPDATE verification_reports
            SET
                document_id = (
                    SELECT ea.document_id
                    FROM export_artifacts ea
                    WHERE ea.id = verification_reports.export_id
                ),
                revision_id = (
                    SELECT ea.revision_id
                    FROM export_artifacts ea
                    WHERE ea.id = verification_reports.export_id
                )
            WHERE export_id IS NOT NULL
              AND (document_id IS NULL OR revision_id IS NULL)
            """
        )
    )

    op.create_index(
        "idx_verification_reports_doc_rev",
        "verification_reports",
        ["document_id", "revision_id"],
        unique=False,
    )
    op.create_index(
        "idx_verification_reports_export_id",
        "verification_reports",
        ["export_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_verification_reports_export_id", table_name="verification_reports")
    op.drop_index("idx_verification_reports_doc_rev", table_name="verification_reports")

    # Fail-closed verification reports with NULL export_id cannot exist under schema 0002
    op.execute(sa.text("DELETE FROM verification_reports WHERE export_id IS NULL"))

    with op.batch_alter_table("verification_reports") as batch_op:
        batch_op.drop_constraint("fk_verification_reports_revision_id", type_="foreignkey")
        batch_op.drop_constraint("fk_verification_reports_document_id", type_="foreignkey")
        batch_op.alter_column(
            "export_id",
            existing_type=sa.String(length=36),
            nullable=False,
        )
        batch_op.drop_column("revision_id")
        batch_op.drop_column("document_id")

    op.drop_column("document_pages", "warnings")
