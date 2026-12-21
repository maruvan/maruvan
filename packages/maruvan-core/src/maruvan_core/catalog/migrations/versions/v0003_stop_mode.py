"""How a job is to stop: paused, or cancelled with its partial capture discarded (FR-JOB-14).

Revision ID: 0003
Revises: 0002
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision: str | None = "0002"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # None: a plain cancel; "pause": the job ends as paused; "discard": the partial capture
    # of the cancelled run goes to the trash instead of being kept for a resume
    op.add_column("jobs", sa.Column("stop_mode", sa.String()))


def downgrade() -> None:
    raise NotImplementedError("the catalog is never downgraded; an older Maruvan refuses it")
