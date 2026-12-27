"""What the user has to know without having asked (FR-SCH-04, ADR-0051).

Revision ID: 0009
Revises: 0008
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from maruvan_core.catalog.schema import UtcDateTime

revision = "0009"
down_revision: str | None = "0008"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("told", sa.Boolean()))
    # what ended before is no news
    op.execute("UPDATE jobs SET told = 1 WHERE finished_at IS NOT NULL")
    op.create_table(
        "notifications",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("capture_id", sa.String()),
        sa.Column("job_id", sa.String()),
        sa.Column("counts_json", sa.JSON()),
        sa.Column("state", sa.String()),
        sa.Column("message", sa.Text()),
        sa.Column("times", sa.Integer(), server_default="1", nullable=False),
        sa.Column("since", UtcDateTime(), nullable=False),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("read_at", UtcDateTime()),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notifications")),
    )
    op.create_index("ix_notifications_created_at", "notifications", ["created_at"])
    op.create_index("ix_notifications_project_id", "notifications", ["project_id"])


def downgrade() -> None:
    raise NotImplementedError("the catalog is never downgraded; an older Maruvan refuses it")
