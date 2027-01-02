"""What the storage takes on the disk, counted while the page waits (FR-STO-10, ADR-0070).

One count at a time runs in a thread. The last one is kept in memory: the page shows it at once,
with its time, and a new one is made when a project changed since, or after :data:`HOLDS`
seconds, because the trash and a running capture change without the catalog.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from maruvan_core.catalog import Catalog, project_states, project_titles
from maruvan_core.errors import MaruvanError
from maruvan_core.storage import Storage
from maruvan_core.usage import measure

from .events import Hub
from .failures import failure_of
from .models import Failure, StorageUsage, Usage

log = logging.getLogger(__name__)

HOLDS = 600.0
TELL_EVERY = 0.5
"""Seconds between two events of a count."""


class Usages:
    def __init__(self, storage: Storage, catalog: Catalog, hub: Hub) -> None:
        self.storage = storage
        self.catalog = catalog
        self.hub = hub
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None
        self._state = "none"
        self._seen = 0
        self._told = 0.0
        self._error: Failure | None = None
        self._usage: dict[str, Any] | None = None
        self._projects: dict[str, Any] = {}
        """When each project was written last, as the kept count knows it."""
        self._until = 0.0

    def get(self) -> StorageUsage:
        with self._lock:
            state, seen, error, usage = self._state, self._seen, self._error, self._usage
        if usage is not None:
            # a project may have got another title since
            titles = project_titles(self.catalog)
            projects = [
                {
                    **one,
                    "title": titles.get(one["project_id"], one["name"]),
                    "listed": one["project_id"] in titles,
                }
                for one in usage["projects"]
            ]
            usage = {**usage, "projects": projects}
        return StorageUsage(
            state=state,  # type: ignore[arg-type]
            files_seen=seen,
            error=error,
            usage=None if usage is None else Usage.model_validate(usage),
        )

    def count(self, *, again: bool) -> StorageUsage:
        """Start a count, unless one runs or the last one still holds."""
        known = project_states(self.catalog)
        with self._lock:
            holds = self._state == "ready" and time.monotonic() < self._until
            if (
                self._state != "counting"
                and not self._stopped.is_set()
                and (again or not holds or known != self._projects)
            ):
                self._state, self._seen, self._error = "counting", 0, None
                self._thread = threading.Thread(
                    target=self._work, args=(known,), name="maruvan-usage", daemon=True
                )
                self._thread.start()
        return self.get()

    def close(self) -> None:
        self._stopped.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=10)

    def _work(self, known: dict[str, Any]) -> None:
        try:
            usage = measure(self.storage, progress=self._progress, stop=self._stopped.is_set)
        except Exception as exc:
            if isinstance(exc, MaruvanError | OSError):
                log.warning("the size of the storage: %s", exc)
            _, failure = failure_of(exc)
            with self._lock:
                self._state, self._error = "failed", failure
        else:
            if usage is None:
                return
            with self._lock:
                self._state, self._usage = "ready", usage.to_dict()
                self._seen = usage.total.files
                self._projects, self._until = known, time.monotonic() + HOLDS
        self._tell()

    def _progress(self, files: int) -> None:
        self._seen = files
        if time.monotonic() - self._told > TELL_EVERY:
            self._told = time.monotonic()
            self._tell()

    def _tell(self) -> None:
        self.hub.emit("usage.updated", {"state": self._state, "files": self._seen})
