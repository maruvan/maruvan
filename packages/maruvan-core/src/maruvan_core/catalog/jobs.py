"""Jobs and their events in the catalog (FR-JOB-01, FR-JOB-02, FR-JOB-13, ADR-0032).

Every registered ``maruvan run`` is a ``capture`` job: it starts ``running`` with a lease
of :data:`LEASE` seconds that a :class:`JobRecorder` thread renews every :data:`HEARTBEAT`
seconds. A job whose lease ran out (the process was killed) becomes ``interrupted`` when
the catalog is next asked. ``maruvan jobs cancel`` marks a job; the thread of its owner
sees the mark and stops the run as Ctrl+C would.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import queue
import re
import socket
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import Connection, Row, desc, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ..errors import ConflictError, MaruvanError, UsageError
from ..ids import new_id
from ..warc import mask_urls
from .db import Catalog, utc_now
from .schema import job_events, jobs

log = logging.getLogger(__name__)

LEASE = 60.0
"""Seconds a lease lasts without a heartbeat (FR-JOB-13)."""
HEARTBEAT = 10.0
"""Seconds between heartbeats (FR-JOB-13)."""
PROGRESS_EVERY = 5.0
"""Seconds between progress records of a job (spec 4.3)."""
EVENTS_SHOWN = 50
STATES = ("queued", "running", "completed", "partial", "failed", "cancelled", "interrupted")
ACTIVE = ("queued", "running")
KINDS = ("capture",)
JOB_ID = re.compile(r"^job_[0-9A-HJKMNP-TV-Z]{26}$")
RECORDED = frozenset({"state", "warning", "error", "wait", "finished"})
"""Event types kept in ``job_events``; ``log`` only from ``info`` up, ``progress`` sampled."""
CANCELLED_EXIT = 130


def owner() -> str:
    """Who holds a lease: this host and process."""
    return f"{socket.gethostname()}:{os.getpid()}"


def reap(conn: Connection, now: dt.datetime | None = None) -> int:
    """Running jobs whose lease ran out become ``interrupted``; returns how many."""
    now = now or utc_now()
    expired = conn.execute(
        update(jobs)
        .where(jobs.c.state == "running", jobs.c.lease_expires_at < now)
        .values(
            state="interrupted",
            finished_at=now,
            lease_owner=None,
            lease_expires_at=None,
            message="the process of the job ended without finishing it (lease expired)",
        )
        .returning(jobs.c.id)
    ).all()
    for (job_id,) in expired:
        _event(conn, job_id, "state", None, {"state": "interrupted"}, now)
    return len(expired)


def list_jobs(
    catalog: Catalog,
    *,
    states: tuple[str, ...] = (),
    project: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Jobs, the newest first."""
    for state in states:
        if state not in STATES:
            raise UsageError(f"unknown job state {state!r}: use {', '.join(STATES)}")
    with catalog.write() as conn:
        reap(conn)
    query = select(jobs).order_by(desc(jobs.c.created_at), desc(jobs.c.id)).limit(limit)
    if states:
        query = query.where(jobs.c.state.in_(states))
    if project:
        query = query.where(or_(jobs.c.project_name == project, jobs.c.project_id == project))
    with catalog.read() as conn:
        return [job_dict(row) for row in conn.execute(query)]


def get_job(catalog: Catalog, job_id: str, *, events: int = EVENTS_SHOWN) -> dict[str, Any]:
    """A job and its last ``events`` events, oldest first."""
    with catalog.write() as conn:
        reap(conn)
    with catalog.read() as conn:
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).first()
        if row is None:
            raise UsageError(f"no job {job_id!r} in the catalog {catalog.path}")
        document = job_dict(row)
        total = conn.execute(
            select(func.count()).select_from(job_events).where(job_events.c.job_id == job_id)
        ).scalar_one()
        rows = conn.execute(
            select(job_events)
            .where(job_events.c.job_id == job_id)
            .order_by(desc(job_events.c.id))
            .limit(events)
        ).all()
    document["events"] = [event_dict(r) for r in reversed(rows)]
    document["events_total"] = total
    return document


def request_cancel(catalog: Catalog, job_id: str) -> dict[str, Any]:
    """Mark a job to stop (FR-JOB-05); its owner stops it at the next heartbeat."""
    now = utc_now()
    with catalog.write() as conn:
        reap(conn, now)
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).first()
        if row is None:
            raise UsageError(f"no job {job_id!r} in the catalog {catalog.path}")
        if row.state not in ACTIVE:
            raise ConflictError(f"job {job_id} is {row.state}: only a running job is cancelled")
        if row.cancel_requested_at is None:
            conn.execute(update(jobs).where(jobs.c.id == job_id).values(cancel_requested_at=now))
            _event(conn, job_id, "log", "info", {"message": "cancel requested"}, now)
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).one()
    return job_dict(row)


def job_dict(row: Row[Any]) -> dict[str, Any]:
    data = row._asdict()
    return {
        "job_id": data["id"],
        "kind": data["kind"],
        "state": data["state"],
        "project": data["project_name"],
        "project_id": data["project_id"],
        "collection": data["collection"],
        "priority": data["priority"],
        "attempts": data["attempts"],
        "exit_code": data["exit_code"],
        "message": data["message"],
        "error": data["error_json"],
        "progress": data["progress_json"],
        "capture_id": data["capture_id"],
        "lease_owner": data["lease_owner"],
        "lease_expires_at": _iso(data["lease_expires_at"]),
        "cancel_requested_at": _iso(data["cancel_requested_at"]),
        "created_at": _iso(data["created_at"]),
        "started_at": _iso(data["started_at"]),
        "finished_at": _iso(data["finished_at"]),
    }


def event_dict(row: Row[Any]) -> dict[str, Any]:
    payload = row.payload_json or {}
    return {
        "ts": _iso(row.ts),
        "event": row.type,
        **({"level": row.level} if row.level else {}),
        **payload,
    }


class JobRecorder:
    """Records one run as a job: an event sink for :class:`~maruvan_core.events.Emitter`
    and a thread that writes events, keeps the lease and watches for a cancel.

    The run must never fail because of the catalog: an error of the catalog is logged once
    and the recorder goes quiet (ADR-0032, item 5).
    """

    def __init__(
        self,
        catalog: Catalog,
        job_id: str,
        *,
        on_cancel: Callable[[], None] | None = None,
        heartbeat: float | None = None,
        lease: float | None = None,
        progress_every: float | None = None,
    ) -> None:
        self.catalog = catalog
        self.job_id = job_id
        self.owner = owner()
        self.on_cancel = on_cancel
        self.cancel_requested = False
        self.broken: str | None = None
        self._heartbeat = HEARTBEAT if heartbeat is None else heartbeat
        self._lease = LEASE if lease is None else lease
        self._progress_every = PROGRESS_EVERY if progress_every is None else progress_every
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._last_progress: dict[str, Any] | None = None
        self._progress_written = 0.0
        self._thread = threading.Thread(target=self._work, name="maruvan-job", daemon=True)

    @classmethod
    def start(
        cls,
        catalog: Catalog,
        *,
        project_id: str,
        project_name: str,
        collection: str,
        job_id: str | None = None,
        kind: str = "capture",
        **options: Any,
    ) -> JobRecorder:
        """Create a running job held by this process and start its thread."""
        job_id = job_id or new_id("job")
        if not JOB_ID.match(job_id):
            raise UsageError(f"not a job id: {job_id!r}")
        recorder = cls(catalog, job_id, **options)
        now = utc_now()
        try:
            with catalog.write() as conn:
                reap(conn, now)
                conn.execute(
                    insert(jobs).values(
                        id=job_id,
                        kind=kind,
                        project_id=project_id,
                        project_name=project_name,
                        collection=collection,
                        state="running",
                        priority=0,
                        attempts=1,
                        lease_owner=recorder.owner,
                        lease_expires_at=now + dt.timedelta(seconds=recorder._lease),
                        created_at=now,
                        started_at=now,
                    )
                )
                _event(conn, job_id, "state", None, {"state": "running"}, now)
        except IntegrityError:
            raise ConflictError(f"job {job_id} is already in the catalog") from None
        recorder._thread.start()
        return recorder

    def __call__(self, record: dict[str, Any]) -> None:
        """The event sink: called on the thread of the run, never blocks it."""
        if self.broken is None:
            self._queue.put(dict(record))

    def finish(
        self,
        state: str,
        *,
        exit_code: int | None,
        message: str | None = None,
        capture_id: str | None = None,
        error: Mapping[str, Any] | None = None,
    ) -> None:
        """Write the remaining events and the end of the job, then stop the thread."""
        self._stop()
        if self.broken is not None:
            return
        if self.cancel_requested and state != "completed":
            state = "cancelled"
        now = utc_now()
        try:
            with self.catalog.write() as conn:
                if self._last_progress is not None:
                    self._write_progress(conn, self._last_progress)
                conn.execute(
                    update(jobs)
                    .where(jobs.c.id == self.job_id)
                    .values(
                        state=state,
                        exit_code=exit_code,
                        message=message,
                        capture_id=capture_id,
                        error_json=dict(error) if error else None,
                        finished_at=now,
                        lease_owner=None,
                        lease_expires_at=None,
                    )
                )
                _event(conn, self.job_id, "state", None, {"state": state}, now)
        except (SQLAlchemyError, OSError, MaruvanError) as exc:
            self._break(exc)

    def close(self) -> None:
        """Stop the thread without finishing the job (its lease then runs out)."""
        self._stop()

    def _stop(self) -> None:
        if self._thread.is_alive():
            self._queue.put(None)
            self._thread.join()

    def _work(self) -> None:
        next_beat = time.monotonic() + self._heartbeat
        done = False
        while not done:
            items: list[dict[str, Any] | None] = []
            try:
                items.append(self._queue.get(timeout=max(0.0, next_beat - time.monotonic())))
                while True:
                    items.append(self._queue.get_nowait())
            except queue.Empty:
                pass
            done = None in items
            beat = time.monotonic() >= next_beat
            try:
                self._write([item for item in items if item], beat=beat)
            except (SQLAlchemyError, OSError, MaruvanError) as exc:
                self._break(exc)
                return
            if beat:
                next_beat = time.monotonic() + self._heartbeat

    def _write(self, records: list[dict[str, Any]], *, beat: bool) -> None:
        """Write the events worth keeping, the sampled progress and, on a beat, the lease."""
        events: list[tuple[str, Any, dict[str, Any]]] = []
        progress: dict[str, Any] | None = None
        for record in records:
            kind = str(record.get("event") or "")
            level = record.get("level")
            if kind == "progress":
                self._last_progress = record
                if time.monotonic() - self._progress_written >= self._progress_every:
                    progress = record
            elif kind in RECORDED or (kind == "log" and level in ("info", "warning", "error")):
                payload = {
                    k: v
                    for k, v in mask_urls(record).items()
                    if k not in ("ts", "event", "level", "job_id", "project")
                }
                events.append((kind, level, payload))
        if not (events or progress or beat):
            return
        now = utc_now()
        cancel = False
        with self.catalog.write() as conn:
            for kind, level, payload in events:
                _event(conn, self.job_id, kind, level, payload, now)
            if progress is not None:
                self._write_progress(conn, progress)
            if beat:
                row = conn.execute(
                    update(jobs)
                    .where(jobs.c.id == self.job_id, jobs.c.lease_owner == self.owner)
                    .values(lease_expires_at=now + dt.timedelta(seconds=self._lease))
                    .returning(jobs.c.cancel_requested_at)
                ).first()
                if row is None:
                    raise _LeaseLost(f"job {self.job_id} is no longer held by this process")
                cancel = row.cancel_requested_at is not None
        if cancel and not self.cancel_requested:
            self.cancel_requested = True
            if self.on_cancel is not None:
                self.on_cancel()

    def _write_progress(self, conn: Connection, record: dict[str, Any]) -> None:
        payload = {
            k: v
            for k, v in mask_urls(record).items()
            if k in ("phase", "done", "total", "bytes", "current", "message")
        }
        conn.execute(update(jobs).where(jobs.c.id == self.job_id).values(progress_json=payload))
        _event(conn, self.job_id, "progress", "info", payload, utc_now())
        self._progress_written = time.monotonic()
        if record is self._last_progress:
            self._last_progress = None

    def _break(self, exc: BaseException) -> None:
        if self.broken is None:
            self.broken = str(exc)
            log.warning("the catalog stopped recording job %s: %s", self.job_id, exc)


class _LeaseLost(MaruvanError):
    pass


def _event(
    conn: Connection,
    job_id: str,
    kind: str,
    level: str | None,
    payload: Mapping[str, Any] | None,
    ts: dt.datetime,
) -> None:
    conn.execute(
        insert(job_events).values(
            job_id=job_id, ts=ts, level=level, type=kind, payload_json=dict(payload or {})
        )
    )


def _iso(value: dt.datetime | None) -> str | None:
    return None if value is None else value.strftime("%Y-%m-%dT%H:%M:%SZ")
