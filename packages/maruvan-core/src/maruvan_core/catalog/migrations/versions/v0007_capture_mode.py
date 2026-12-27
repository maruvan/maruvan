"""Whether a capture is full or incremental (FR-VER-02).

Revision ID: 0007
Revises: 0006
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision: str | None = "0006"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # None: the manifest does not say it, or the row is older than this column; `maruvan
    # reindex` reads the manifests again
    op.add_column("captures", sa.Column("mode", sa.String()))


def downgrade() -> None:
    raise NotImplementedError("the catalog is never downgraded; an older Maruvan refuses it")
