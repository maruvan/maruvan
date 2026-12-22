"""The catalog of a storage: projects, captures and jobs in ``maruvan.db`` (ADR-0032)."""

from __future__ import annotations

from .annotations import (
    AnnotationTarget,
    add_annotation,
    change_annotation,
    delete_annotations,
    get_annotation,
    list_annotations,
)
from .checks import damaged_captures, last_checks, record_check
from .db import CATALOG_FILE, Catalog, CatalogUnavailable
from .index import (
    forget_project,
    known_project,
    rebuild,
    record_run,
    rename_project_jobs,
    sync_project,
)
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
    "AnnotationTarget",
    "Catalog",
    "CatalogUnavailable",
    "JobRecorder",
    "add_annotation",
    "change_annotation",
    "claim",
    "damaged_captures",
    "delete_annotations",
    "enqueue",
    "events_after",
    "forget_project",
    "get_annotation",
    "get_job",
    "hold",
    "known_project",
    "last_checks",
    "list_annotations",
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
