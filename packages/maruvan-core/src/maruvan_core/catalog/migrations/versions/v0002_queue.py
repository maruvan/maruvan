"""The job queue: where a job comes from and the options of a queued run (ADR-0032, item 9).

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision: str | None = "0001"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # jobs recorded before the queue were all direct runs
    op.add_column("jobs", sa.Column("origin", sa.String(), nullable=False, server_default="run"))
    op.add_column("jobs", sa.Column("options_json", sa.JSON()))


def downgrade() -> None:
    raise NotImplementedError("the catalog is never downgraded; an older Maruvan refuses it")
