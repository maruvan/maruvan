"""When each project runs next, and when a queued job may start (FR-SCH-01, ADR-0050).

Revision ID: 0008
Revises: 0007
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from maruvan_core.catalog.schema import UtcDateTime

revision = "0008"
down_revision: str | None = "0007"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("not_before", UtcDateTime()))
    op.add_column("jobs", sa.Column("not_after", UtcDateTime()))
    op.create_table(
        "schedules",
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("timing", sa.Text(), nullable=False),
        sa.Column("since", UtcDateTime(), nullable=False),
        sa.Column("next_due", UtcDateTime()),
        sa.Column("last_due", UtcDateTime()),
        sa.Column("last_job_id", sa.String()),
        sa.Column("note", sa.Text()),
        sa.PrimaryKeyConstraint("project_id", name=op.f("pk_schedules")),
    )


def downgrade() -> None:
    raise NotImplementedError("the catalog is never downgraded; an older Maruvan refuses it")
