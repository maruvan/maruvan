"""What happens in the storage, as events for the open pages (FR-UI-05).

One thread looks at the catalog: captures run in processes of their own, and any of them, a
``maruvan run`` in a terminal included, writes its job there. The look is cheap: the size and
the time of the files of the catalog, and a query only when they changed.

A page that connects gets ``ready`` first and then what happens after it. An event says what
changed; it is no history. A page that was disconnected asks for the current state again.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import queue
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from maruvan_core.catalog import (
    Catalog,
    changes_since,
    compared_captures,
    count_unread,
    file_state,
    notices_state,
    project_states,
)
from maruvan_core.catalog.jobs import WAITING
from maruvan_core.chain import INCREMENTAL
from maruvan_core.diskspace import configured_reserve, disk_space
from maruvan_core.errors import MaruvanError
from maruvan_core.location import StorageWatch

from .models import Job, JobEvent, JobProgress

log = logging.getLogger(__name__)

POLL = 0.5
STORAGE_EVERY = 5.0
"""Seconds between looks at the storage and its disk."""
PING = 15.0
"""Seconds of silence after which a stream says something, to notice a page that is gone."""
WAITING_EVENTS = 1000
"""Events kept for a page that does not read; after that its stream ends."""
MAX_STREAMS = 32
BATCH = 500

EVENTS = {
    "ready": "The stream is open: ask for the current state now.",
    "job.state": "A job as it is now (Job): it is new, or anything but its progress changed.",
    "job.progress": "job_id and progress (JobProgress) of a running job.",
    "job.log": "A line of the journal of a job (JobEvent).",
    "job.awaiting_input": "A job that waits for the user (Job).",
    "capture.finished": "job_id, project_id and capture_id of a new finished capture.",
    "project.updated": "project_id of a project that was added, was changed or has other captures.",
    "capture.compared": "project_id and capture_id of a new capture whose differences from the "
    "captures before are counted now (changes of Capture).",
    "schedule.updated": "project_id of a project whose schedule was changed here.",
    "notifications.updated": "unread: how many notifications are not read. One is new, or was "
    "read.",
    "detect.finished": "detection_id and state.",
    "detect.batch": "batch_id and state (running, done) of a list of links: more of them are "
    "recognized now, or it is ready.",
    "import.updated": "import_id and state (running, done) of an import of dropped files.",
    "search.updated": "pending: the captures that the search does not know yet; unread_documents: "
    "the files that it knows by name only. ready: it knows more than before, so ask again.",
    "usage.updated": "state (counting, ready, failed) and files: how many files of the storage are "
    "counted. When it is ready, ask for the new count.",
    "storage.warning": "kind (away, back, low_space, damaged, worker) and message.",
}


class Stream:
    """The events of one open page."""

    def __init__(self) -> None:
        self._queue: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue(WAITING_EVENTS)
        self.lost = False

    def put(self, name: str, data: dict[str, Any]) -> None:
        try:
            self._queue.put_nowait((name, data))
        except queue.Full:
            self.lost = True

    def end(self) -> None:
        self.lost = True
        with contextlib.suppress(queue.Full):  # a full one is read, and then the stream ends
            self._queue.put_nowait(None)

    def chunks(self) -> Iterator[bytes]:
        """The stream as Server-Sent Events."""
        yield b": maruvan\n\n"
        while True:
            try:
                item = self._queue.get(timeout=PING)
            except queue.Empty:
                yield b": ping\n\n"
                continue
            if item is None:
                return
            name, data = item
            yield f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()
            if self.lost and self._queue.empty():
                return


class Hub:
    def __init__(self, catalog: Catalog, watch: StorageWatch) -> None:
        self.catalog = catalog
        self.watch = watch
        self.root: Path = watch.root
        self._lock = threading.Lock()
        self._streams: list[Stream] = []
        self._wake = threading.Event()
        self._stopped = False
        self._after: int | None = None
        self._projects: dict[str, dt.datetime] = {}
        """When each project of the catalog was written last."""
        self._files: tuple[Any, ...] | None = None
        self._jobs: dict[str, dict[str, Any]] = {}
        self._progress: dict[str, Any] = {}
        self._comparing: dict[str, str] = {}
        """Finished captures that their run still compares, with their projects."""
        self._notices: tuple[Any, ...] = ()
        self._away: str | None = None
        self._low = False
        self._next_storage = 0.0
        self.on_change: Callable[[], None] = lambda: None
        """Called when a project has another capture than before."""
        self._thread = threading.Thread(target=self._work, name="maruvan-events", daemon=True)

    def start(self) -> None:
        self._after = changes_since(self.catalog, None)[0]
        self._notices = notices_state(self.catalog)
        self._projects = project_states(self.catalog)
        self._thread.start()

    def close(self) -> None:
        self._stopped = True
        self._wake.set()
        with self._lock:
            streams, self._streams = self._streams, []
        for stream in streams:
            stream.end()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def open(self) -> Stream | None:
        """A stream for a page, or None when there are too many."""
        stream = Stream()
        stream.put("ready", {})
        with self._lock:
            if self._stopped or len(self._streams) >= MAX_STREAMS:
                return None
            self._streams.append(stream)
        return stream

    def leave(self, stream: Stream) -> None:
        with self._lock:
            if stream in self._streams:
                self._streams.remove(stream)

    def look(self) -> None:
        """Look at the catalog now: something was changed by a request."""
        self._wake.set()

    def emit(self, name: str, data: dict[str, Any]) -> None:
        if name == "project.updated":
            self.on_change()
        with self._lock:
            streams = list(self._streams)
        for stream in streams:
            stream.put(name, data)
            if stream.lost:
                self.leave(stream)

    def warn(self, kind: str, message: str, **more: Any) -> None:
        self.emit("storage.warning", {"kind": kind, "message": message, **more})

    def _work(self) -> None:
        while not self._stopped:
            self._wake.wait(POLL)
            self._wake.clear()
            try:
                if self._storage():
                    self._catalog()
            except Exception as exc:  # the next look may be better
                known = isinstance(exc, MaruvanError | OSError)
                log.log(logging.DEBUG if known else logging.ERROR, "events: %s", exc, exc_info=exc)

    def _storage(self) -> bool:
        """Whether the storage is there. The catalog of a disk that is gone is not touched."""
        problem = self.watch.problem()
        if problem is not None:
            if self._away is None:
                self.warn("away", str(problem))
            self._away = str(problem)
            return False
        if self._away is not None:
            self._away = None
            self.warn("back", f"the storage {self.root} is back")
        if time.monotonic() >= self._next_storage:
            self._next_storage = time.monotonic() + STORAGE_EVERY
            space = disk_space(self.root)
            low = configured_reserve() != 0 and space.short
            if low and not self._low:
                self.warn(
                    "low_space",
                    f"the disk of {self.root} is nearly full: captures pause until there is "
                    "more free space",
                    free=space.free,
                )
            self._low = low
        return True

    def _catalog(self) -> None:
        files = file_state(self.catalog.path)
        if files == self._files:
            return
        while True:
            after = self._after
            self._after, events, jobs = changes_since(self.catalog, after, limit=BATCH)
            self._tell(events, jobs)
            if len(events) < BATCH:
                break
        before, self._projects = self._projects, project_states(self.catalog)
        for project_id, written in self._projects.items():
            if written != before.get(project_id):  # captures also go to the trash, and come back
                self.emit("project.updated", {"project_id": project_id})
        for capture_id in compared_captures(self.catalog, self._comparing):
            project_id = self._comparing.pop(capture_id)
            self.emit("capture.compared", {"project_id": project_id, "capture_id": capture_id})
        notices = notices_state(self.catalog)
        if notices != self._notices:
            self._notices = notices
            self.emit("notifications.updated", {"unread": count_unread(self.catalog)})
        self._files = files  # what was written since is seen at the next look

    def _tell(self, events: list[dict[str, Any]], jobs: list[dict[str, Any]]) -> None:
        for event in events:
            if event["event"] not in ("state", "progress"):
                self.emit("job.log", event_document(event).model_dump(mode="json"))
        for row in jobs:
            job = job_document(row).model_dump(mode="json")
            job_id, progress = job["job_id"], job["progress"]
            if progress and progress != self._progress.get(job_id) and job["state"] == "running":
                self._progress[job_id] = progress
                self.emit("job.progress", {"job_id": job_id, "progress": progress})
            facts = {**job, "progress": None}
            if facts == self._jobs.get(job_id):
                continue
            before = self._jobs.get(job_id)
            self._jobs[job_id] = facts
            self.emit("job.state", job)
            if before is not None and before["state"] == job["state"]:
                continue
            if job["state"] in WAITING:
                self.emit("job.awaiting_input", job)
            if job["state"] in ("queued", "running"):
                continue
            self._progress.pop(job_id, None)
            if job["capture_id"] and job["project_id"]:
                self.emit(
                    "capture.finished",
                    {key: job[key] for key in ("job_id", "project_id", "capture_id")},
                )
                self._comparing[job["capture_id"]] = job["project_id"]
                if len(self._comparing) > BATCH:  # a run that was killed never compares
                    del self._comparing[next(iter(self._comparing))]
            if job["project_id"]:
                self.emit("project.updated", {"project_id": job["project_id"]})


def job_document(row: dict[str, Any]) -> Job:
    """A job of the catalog for the pages."""
    stopping = None
    if row["state"] == "running" and row["cancel_requested_at"]:
        stopping = row["stop_mode"] or "cancel"
    progress = row.get("progress")
    return Job.model_validate(
        {
            **row,
            "stopping": stopping,
            "incremental": (row.get("options") or {}).get("mode") == INCREMENTAL,
            "project_title": row.get("project_title") or row.get("project"),
            "progress": JobProgress.model_validate(progress) if progress else None,
        }
    )


def event_document(event: dict[str, Any]) -> JobEvent:
    named = ("seq", "job_id", "ts", "event", "level", "message")
    message = event.get("message")
    return JobEvent(
        seq=event["seq"],
        job_id=event["job_id"],
        ts=event["ts"],
        event=event["event"],
        level=event.get("level"),
        message=None if message is None else str(message),
        data={key: value for key, value in event.items() if key not in named},
    )
