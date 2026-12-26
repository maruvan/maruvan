"""How many objects are new, changed, gone, returned and missing in a capture (FR-VER-02).

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision: str | None = "0005"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # None: not compared yet, or the capture is damaged; the next run, or `maruvan reindex`,
    # fills it from the history of the project (ADR-0049)
    op.add_column("captures", sa.Column("changes_json", sa.JSON()))


def downgrade() -> None:
    raise NotImplementedError("the catalog is never downgraded; an older Maruvan refuses it")
