"""Tables of the catalog (spec 5.2, ADR-0032).

``projects`` and ``captures`` are derived from the folders of the storage and can be built
again (``maruvan reindex``); ``jobs``, ``job_events`` and ``integrity_checks`` are history,
``annotations`` are the user's own words, and all four are kept. A change here needs a
migration in ``migrations/versions/``.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Dialect,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    TypeDecorator,
    UniqueConstraint,
)


class UtcDateTime(TypeDecorator[dt.datetime]):
    """A time in UTC (ADR-0008, NFR-I18N-03): stored without a zone, read back as UTC."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: dt.datetime | None, dialect: Dialect) -> Any:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("catalog times must carry a time zone")
        return value.astimezone(dt.UTC).replace(tzinfo=None)

    def process_result_value(self, value: Any, dialect: Dialect) -> dt.datetime | None:
        if value is None:
            return None
        assert isinstance(value, dt.datetime)
        return value.replace(tzinfo=dt.UTC)


metadata = MetaData()

collections = Table(
    "collections",
    metadata,
    Column("id", String, primary_key=True),
    Column("slug", String, nullable=False, unique=True),
    Column("created_at", UtcDateTime, nullable=False),
)

projects = Table(
    "projects",
    metadata,
    Column("id", String, primary_key=True),
    Column(
        "collection_id", String, ForeignKey("collections.id", ondelete="CASCADE"), nullable=False
    ),
    Column("name", String, nullable=False),
    Column("title", Text),
    Column("input_url", Text),
    Column("canonical_url", Text),
    Column("resource_type", String),
    Column("strategy_id", String),
    Column("file_path", Text, nullable=False),
    Column("file_sha256", String),
    Column("last_capture_at", UtcDateTime),
    Column("updated_at", UtcDateTime, nullable=False),
    UniqueConstraint("collection_id", "name", name="uq_projects_collection_name"),
)

captures = Table(
    "captures",
    metadata,
    Column("id", String, primary_key=True),
    Column("project_id", String, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
    Column("job_id", String),
    Column("status", String, nullable=False),
    Column("strategy_id", String),
    Column("strategy_version", String),
    Column("tool_versions_json", JSON),
    Column("parent_capture_id", String),
    Column("started_at", UtcDateTime),
    Column("finished_at", UtcDateTime),
    Column("stats_json", JSON),
    Column("coverage_json", JSON),
    Column("bytes", Integer),
    Column("package_path", Text, nullable=False),
    Column("manifest_sha256", String),
    # counts of the history of the project (ADR-0049); None when they are not known
    Column("changes_json", JSON),
    Column("mode", String),
    Index("ix_captures_project_id", "project_id"),
)

# the last integrity check of each capture (FR-STO-16)
integrity_checks = Table(
    "integrity_checks",
    metadata,
    # no foreign key: a check outlives a rebuild of the captures
    Column("capture_id", String, primary_key=True),
    Column("package_path", Text, nullable=False),
    Column("checked_at", UtcDateTime, nullable=False),
    Column("valid", Boolean, nullable=False),
    Column("files", Integer, nullable=False),
    Column("bytes", Integer, nullable=False),
    Column("problems", Integer, nullable=False),
    Column("problems_json", JSON),
)

# what a person wrote about a project, a capture or an entity (FR-STO-15)
annotations_table = Table(
    "annotations",
    metadata,
    Column("id", String, primary_key=True),
    Column("target_kind", String, nullable=False),
    # no foreign keys: an annotation outlives a rebuild, the trash and the deletion of its target
    Column("target_id", String, nullable=False),
    Column("project_id", String, nullable=False),
    # the capture itself, or the one an entity was read from: a new capture has new entity ids
    Column("capture_id", String),
    # what the target was, for an export that is read without the archive
    Column("title", Text),
    Column("url", Text),
    Column("native_id", Text),
    Column("text", Text, nullable=False),
    Column("tags_json", JSON),
    Column("author", Text),
    Column("created_at", UtcDateTime, nullable=False),
    Column("updated_at", UtcDateTime),
)

# when the schedule of each project is due (FR-SCH-01, ADR-0050); the schedule itself is in
# the file of the project
schedules = Table(
    "schedules",
    metadata,
    # no foreign key: the count goes on over a rebuild of the projects
    Column("project_id", String, primary_key=True),
    # what the times below were counted for: `every 1d`, `cron 0 3 * * *`
    Column("timing", Text, nullable=False),
    # a time on the grid of `every`
    Column("since", UtcDateTime, nullable=False),
    # None while the schedule is paused
    Column("next_due", UtcDateTime),
    Column("last_due", UtcDateTime),
    Column("last_job_id", String),
    # why the last run that was due did not start
    Column("note", Text),
)

# what the user has to know without having asked (FR-SCH-04, ADR-0051)
notifications = Table(
    "notifications",
    metadata,
    Column("id", String, primary_key=True),
    # changes: a new capture found what the rules of the project name; failed: a run by the
    # schedule ended without a capture, or waits for the user; damaged: an integrity check
    # found that a capture is not as it was
    Column("kind", String, nullable=False),
    # no foreign keys: what was told stays told over a rebuild, and is not shown while its
    # project is in the trash
    Column("project_id", String, nullable=False),
    Column("capture_id", String),
    Column("job_id", String),
    # changes_json of the capture, and `counted`: the changes that the rules count
    Column("counts_json", JSON),
    # of failed: the state of the job and what it says; of damaged: the first problem
    Column("state", String),
    Column("message", Text),
    # one failure after another is one notification: how many, and since when
    Column("times", Integer, nullable=False, default=1, server_default="1"),
    Column("since", UtcDateTime, nullable=False),
    Column("created_at", UtcDateTime, nullable=False),
    Column("read_at", UtcDateTime),
    Index("ix_notifications_created_at", "created_at"),
    Index("ix_notifications_project_id", "project_id"),
)

jobs = Table(
    "jobs",
    metadata,
    Column("id", String, primary_key=True),
    Column("kind", String, nullable=False),
    # no foreign key: a job outlives a rebuild or the removal of its project
    Column("project_id", String),
    Column("project_name", String),
    Column("collection", String),
    Column("state", String, nullable=False),
    # run: a direct `maruvan run`; queue: `maruvan run --queue`, run by `maruvan worker`;
    # schedule: queued by the schedule of the project; mcp: a capture of an MCP server
    Column("origin", String, nullable=False, default="run", server_default="run"),
    # what the worker passes to `maruvan run` for a queued job (target, fresh, force, policy)
    Column("options_json", JSON),
    Column("priority", Integer, nullable=False, default=0),
    Column("progress_json", JSON),
    Column("attempts", Integer, nullable=False, default=0),
    Column("exit_code", Integer),
    Column("message", Text),
    Column("error_json", JSON),
    Column("capture_id", String),
    Column("lease_owner", String),
    Column("lease_expires_at", UtcDateTime),
    Column("cancel_requested_at", UtcDateTime),
    # how a requested stop ends the job: pause, or discard the partial capture (FR-JOB-14)
    Column("stop_mode", String),
    Column("created_at", UtcDateTime, nullable=False),
    Column("started_at", UtcDateTime),
    Column("finished_at", UtcDateTime),
    # when a queued job may start: the window of a schedule, or a wait before a retry
    Column("not_before", UtcDateTime),
    Column("not_after", UtcDateTime),
    # whether the end of a job of a schedule was looked at for a notification
    Column("told", Boolean),
    Index("ix_jobs_state_priority", "state", "priority", "created_at"),
    Index("ix_jobs_project_id", "project_id"),
    Index("ix_jobs_created_at", "created_at"),
)

job_events = Table(
    "job_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("job_id", String, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False),
    Column("ts", UtcDateTime, nullable=False),
    Column("level", String),
    Column("type", String, nullable=False),
    Column("payload_json", JSON),
    Index("ix_job_events_job_id", "job_id", "id"),
)
