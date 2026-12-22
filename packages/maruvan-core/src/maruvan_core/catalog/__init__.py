"""The catalog of a storage: projects, captures and jobs in ``maruvan.db`` (ADR-0032)."""

from __future__ import annotations

from .checks import damaged_captures, last_checks, record_check
from .db import CATALOG_FILE, Catalog, CatalogUnavailable
from .index import forget_project, rebuild, record_run, rename_project_jobs, sync_project
from .jobs import (
    MAX_ATTEMPTS,
    STATES,
    JobRecorder,
    claim,
    enqueue,
    events_after,
    get_job,
    hold,
    list_jobs,
    note,
    owner,
    page_jobs,
    request_cancel,
    request_pause,
    request_resume,
    settle,
)

__all__ = [
    "CATALOG_FILE",
    "MAX_ATTEMPTS",
    "STATES",
    "Catalog",
    "CatalogUnavailable",
    "JobRecorder",
    "claim",
    "damaged_captures",
    "enqueue",
    "events_after",
    "forget_project",
    "get_job",
    "hold",
    "last_checks",
    "list_jobs",
    "note",
    "owner",
    "page_jobs",
    "rebuild",
    "record_check",
    "record_run",
    "rename_project_jobs",
    "request_cancel",
    "request_pause",
    "request_resume",
    "settle",
    "sync_project",
]
