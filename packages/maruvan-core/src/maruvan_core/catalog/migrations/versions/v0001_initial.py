"""The first catalog: collections, projects, captures, jobs and job events (ADR-0032).

Revision ID: 0001
Revises:
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from maruvan_core.catalog.schema import UtcDateTime

revision = "0001"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "collections",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("slug", sa.String(), nullable=False, unique=True),
        sa.Column("created_at", UtcDateTime(), nullable=False),
    )
    op.create_table(
        "projects",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "collection_id",
            sa.String(),
            sa.ForeignKey("collections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("title", sa.Text()),
        sa.Column("input_url", sa.Text()),
        sa.Column("canonical_url", sa.Text()),
        sa.Column("resource_type", sa.String()),
        sa.Column("strategy_id", sa.String()),
        sa.Column("file_path", sa.Text(), nullable=False),
        sa.Column("file_sha256", sa.String()),
        sa.Column("last_capture_at", UtcDateTime()),
        sa.Column("updated_at", UtcDateTime(), nullable=False),
        sa.UniqueConstraint("collection_id", "name", name="uq_projects_collection_name"),
    )
    op.create_table(
        "captures",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "project_id",
            sa.String(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("job_id", sa.String()),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("strategy_id", sa.String()),
        sa.Column("strategy_version", sa.String()),
        sa.Column("tool_versions_json", sa.JSON()),
        sa.Column("parent_capture_id", sa.String()),
        sa.Column("started_at", UtcDateTime()),
        sa.Column("finished_at", UtcDateTime()),
        sa.Column("stats_json", sa.JSON()),
        sa.Column("coverage_json", sa.JSON()),
        sa.Column("bytes", sa.Integer()),
        sa.Column("package_path", sa.Text(), nullable=False),
        sa.Column("manifest_sha256", sa.String()),
    )
    op.create_index("ix_captures_project_id", "captures", ["project_id"])
    op.create_table(
        "jobs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("project_id", sa.String()),
        sa.Column("project_name", sa.String()),
        sa.Column("collection", sa.String()),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("progress_json", sa.JSON()),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("exit_code", sa.Integer()),
        sa.Column("message", sa.Text()),
        sa.Column("error_json", sa.JSON()),
        sa.Column("capture_id", sa.String()),
        sa.Column("lease_owner", sa.String()),
        sa.Column("lease_expires_at", UtcDateTime()),
        sa.Column("cancel_requested_at", UtcDateTime()),
        sa.Column("created_at", UtcDateTime(), nullable=False),
        sa.Column("started_at", UtcDateTime()),
        sa.Column("finished_at", UtcDateTime()),
    )
    op.create_index("ix_jobs_state_priority", "jobs", ["state", "priority", "created_at"])
    op.create_index("ix_jobs_project_id", "jobs", ["project_id"])
    op.create_index("ix_jobs_created_at", "jobs", ["created_at"])
    op.create_table(
        "job_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "job_id", sa.String(), sa.ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("ts", UtcDateTime(), nullable=False),
        sa.Column("level", sa.String()),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("payload_json", sa.JSON()),
    )
    op.create_index("ix_job_events_job_id", "job_events", ["job_id", "id"])


def downgrade() -> None:
    raise NotImplementedError("the catalog is never downgraded; build it again instead")
