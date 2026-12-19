"""The catalog of a storage: projects, captures and jobs in ``maruvan.db`` (ADR-0032)."""

from __future__ import annotations

from .db import CATALOG_FILE, Catalog, CatalogUnavailable
from .index import rebuild, record_run
from .jobs import (
    STATES,
    JobRecorder,
    get_job,
    list_jobs,
    request_cancel,
)

__all__ = [
    "CATALOG_FILE",
    "STATES",
    "Catalog",
    "CatalogUnavailable",
    "JobRecorder",
    "get_job",
    "list_jobs",
    "rebuild",
    "record_run",
    "request_cancel",
]
