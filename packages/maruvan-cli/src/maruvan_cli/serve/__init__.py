"""``maruvan serve``: the interface of Maruvan in the browser of this computer (ADR-0039).

One process has the HTTP server (:mod:`.server`), the queue worker of ``maruvan worker`` in a
thread, and a thread that tells the pages what happens (:mod:`.events`). Captures run as
``maruvan run`` processes of their own: one that fails or is killed does not touch the server
(NFR-REL-05).
"""

from __future__ import annotations

import errno
import logging
import threading
import time
from functools import partial
from pathlib import Path
from typing import Any, Self

from maruvan_core.catalog import Catalog, add_missing
from maruvan_core.errors import ConflictError
from maruvan_core.integrity import MAX_AGE_DAYS
from maruvan_core.location import StorageWatch, is_empty, is_storage, mark_storage
from maruvan_core.storage import Storage

from ..worker import Worker
from .api import Api, capture_folder
from .blogs import Blogs
from .clips import Clips
from .detections import Detections
from .differences import Differences
from .events import Hub
from .feeds import Feeds
from .histories import Histories
from .opened import FilesServer
from .packages import Packages
from .searches import Searches
from .server import InterfaceServer
from .trees import Trees
from .uploads import Drops
from .usages import Usages
from .views import Views

log = logging.getLogger(__name__)

RESTART = 5.0
"""Seconds before the worker starts again after an error nobody expected."""
REPORTS = {
    "started": "a job started",
    "finished": "a job ended",
    "notification": "the user is told",
    "checked": "an integrity check ended",
    "resumed": "the storage is back",
    "online": "the network is back",
}
"""What the log says about a report of the worker."""
REPORTED = ("job_id", "kind", "project", "collection", "state", "exit_code", "message", "captures")
"""What the log keeps of it."""
STOP_TRIES = 3
"""How often a worker that has to stop may fail before its captures are killed."""


def prepare_storage(root: Path) -> None:
    """Make a new storage, as the interface opens before the first capture. A folder with
    other files is most likely a mistake."""
    if is_storage(root):
        return
    if not is_empty(root):
        raise ConflictError(
            f"{root} has files and is not a Maruvan storage: choose a new or empty folder"
        )
    mark_storage(root)


class Interface:
    """The server with everything it needs. Use as a context manager."""

    def __init__(
        self,
        root: Path,
        *,
        port: int = 0,
        workers: int = 2,
        verify_every: int = MAX_AGE_DAYS,
        pages: Path | None = None,
    ) -> None:
        prepare_storage(root)
        self.root = root
        self.catalog = Catalog.open(root)
        try:
            self.server = InterfaceServer(port, pages=pages)
        except OSError as exc:
            self.catalog.close()
            if exc.errno not in (errno.EADDRINUSE, errno.EACCES):
                raise
            raise ConflictError(
                f"port {port} is taken: choose another --port, or leave it out for a free one"
            ) from None
        watch = StorageWatch(root)
        self.hub = Hub(self.catalog, watch)
        self.views = Views(self.server.origin)
        self.files = FilesServer()
        """The origin of the media and files that the pages show themselves."""
        locate = partial(capture_folder, self.catalog, root)
        self.feeds = Feeds(Storage(root), locate, self.files)
        self.trees = Trees(Storage(root), locate, self.files)
        self.blogs = Blogs(Storage(root), locate, self.files)
        self.clips = Clips(Storage(root), locate, self.files)
        self.packages = Packages(Storage(root), locate, self.files)
        self.searches = Searches(Storage(root), self.catalog, watch, self.hub)
        self.differences = Differences(Storage(root), locate, self.files)
        self.histories = Histories(Storage(root))
        self.detections = Detections(self.hub.emit)
        self.drops = Drops(Storage(root), self.catalog, watch, self.hub)
        self.usages = Usages(Storage(root), self.catalog, self.hub)
        self.worker = Worker(root, workers=workers, verify_every=verify_every, report=self._report)
        self._worker_thread = threading.Thread(target=self._work, name="maruvan-worker")
        self.server.hub = self.hub
        self.server.views = self.views
        self.server.files = self.files
        self.server.api = Api(
            self.catalog,
            watch,
            self.hub,
            self.views,
            self.feeds,
            self.trees,
            self.blogs,
            self.clips,
            self.packages,
            self.searches,
            self.differences,
            self.histories,
            self.detections,
            self.drops,
            self.usages,
            workers=workers,
            worker_running=self._worker_running,
            exchange=self.server.exchange,
            reschedule=self.worker.scheduler.hurry,
        )
        self._working = False
        self._closed = False

    def __enter__(self) -> Self:
        self.hub.start()
        self.drops.open()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.server.running = True
        threading.Thread(target=self._list_missing, daemon=True).start()
        self.searches.start()
        self._worker_thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def stop(self) -> None:
        """Stop the captures: once puts them back in the queue, twice kills them. Safe to call
        from a signal handler."""
        self.worker.stop()

    def close(self) -> None:
        """Close the pages, then wait for the captures to stop."""
        if self._closed:
            return
        self._closed = True
        if self.worker.stops == 0:
            self.worker.stop()
        self.detections.close()
        self.drops.close()
        self.searches.close()
        self.usages.close()
        self.hub.close()
        if self.server.running:
            self.server.shutdown()
        self.server.server_close()
        self.views.close()
        self.files.close()
        self.feeds.close()
        self.trees.close()
        self.blogs.close()
        self.clips.close()
        self.packages.close()
        while self._worker_thread.is_alive():
            self._worker_thread.join(timeout=0.5)  # short: a signal is handled in between
        self.catalog.close()

    def _worker_running(self) -> bool:
        return self._working and self.worker.away is None

    def _work(self) -> None:
        """The worker, started again after an error: its captures go on meanwhile."""
        failed = 0
        while True:
            try:
                self._working = True
                self.worker.run(self.catalog)
                return
            except Exception as exc:
                self._working = False
                log.error("the queue stopped: %s", exc, exc_info=exc)
                self.hub.warn("worker", f"the queue stopped and starts again: {exc}")
            if self.worker.stopping:
                failed += 1
                if failed == STOP_TRIES:
                    self.worker.abandon()
                    return
                time.sleep(1)
            until = time.monotonic() + RESTART
            while time.monotonic() < until and not self.worker.stopping:
                time.sleep(0.2)

    def _report(self, kind: str, item: dict[str, Any]) -> None:
        if kind == "warning":
            log.warning("%s", item["message"])
            self.hub.warn("worker", str(item["message"]))
            return
        data = {name: item[name] for name in REPORTED if item.get(name) is not None}
        log.info("%s", REPORTS.get(kind, kind), extra={"data": data})
        if kind == "checked" and item["damaged"]:
            self.hub.warn(
                "damaged",
                "an integrity check found damaged captures",
                captures=[report.get("capture_id") for report in item["damaged"]],
            )

    def _list_missing(self) -> None:
        try:
            if add_missing(self.catalog, self.root):
                self.hub.emit("project.updated", {})
        except Exception as exc:
            log.warning("cannot list the projects of the storage: %s", exc)
