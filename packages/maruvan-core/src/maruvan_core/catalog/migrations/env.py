"""Alembic environment: runs on the connection that :mod:`maruvan_core.catalog.db` opened.

Migrations are written by hand, portable (ADR-0008) and never edited once released; add a
new file to ``versions/`` and its revision to ``REVISIONS`` in ``db.py``.
"""

from __future__ import annotations

from alembic import context

from maruvan_core.catalog.schema import metadata

connection = context.config.attributes["connection"]
context.configure(
    connection=connection,
    target_metadata=metadata,
    render_as_batch=True,  # SQLite changes a table by copying it
    transactional_ddl=True,
)
with context.begin_transaction():
    context.run_migrations()
