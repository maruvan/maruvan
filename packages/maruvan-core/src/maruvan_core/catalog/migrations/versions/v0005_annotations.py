"""Annotations of projects, captures and entities (FR-STO-15).

Revision ID: 0005
Revises: 0004
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision: str | None = "0004"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "annotations",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("target_kind", sa.String(), nullable=False),
        # no foreign keys: an annotation outlives a rebuild and the deletion of its target
        sa.Column("target_id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("capture_id", sa.String()),
        sa.Column("title", sa.Text()),
        sa.Column("url", sa.Text()),
        sa.Column("native_id", sa.Text()),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("tags_json", sa.JSON()),
        sa.Column("author", sa.Text()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime()),
    )


def downgrade() -> None:
    raise NotImplementedError("the catalog is never downgraded; an older Maruvan refuses it")
