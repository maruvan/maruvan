"""Jobs and their events in the catalog (FR-JOB-01, FR-JOB-02, FR-JOB-13, ADR-0032).

Every registered ``maruvan run`` is a ``capture`` job: it starts ``running`` with a lease
of :data:`LEASE` seconds that a :class:`JobRecorder` thread renews every :data:`HEARTBEAT`
seconds. A job whose lease ran out (the process was killed) becomes ``interrupted`` when
the catalog is next asked. ``maruvan jobs cancel`` marks a job; the thread of its owner
sees the mark and stops the run as Ctrl+C would.

A lease also runs out while the computer sleeps, and the process goes on after that. So a
job whose process is still there gets one more lease (:func:`reap`), the heartbeat is due as
soon as the computer wakes (:class:`Beats`), and a process whose job was given up all the
same takes it back, unless somebody else has it.

``maruvan run --queue`` adds a ``queued`` job of origin ``queue`` (:func:`enqueue`).
``maruvan worker`` takes it (:func:`claim`): the job becomes ``running`` under the lease
of the worker, and the ``maruvan run`` process the worker starts records it under the
same lease (``claimed_by``). A queued job whose lease ran out goes back to the queue, at
most :data:`MAX_ATTEMPTS` times in all (FR-JOB-07, FR-JOB-13).

The MCP server queues its captures as jobs of origin ``mcp`` that it runs itself: it
holds them from the start, waiting ones included, and takes each by its id
(``claim(..., job_id=)``) under the limit it shares with the workers. A worker never takes
them; one whose server is gone ends ``interrupted`` when its lease runs out.

The schedule of a project queues jobs of origin ``schedule`` (:mod:`.schedules`), which the
workers take like those of the queue. ``not_before`` and ``not_after`` say when a queued job
may start: in the window of its schedule, and some time after a network error (ADR-0050).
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
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Row, and_, desc, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ..errors import ConflictError, MaruvanError, UsageError
from ..ids import new_id
from ..storage import pid_alive
from ..warc import mask_urls
from .db import Catalog, utc_now
from .notifications import seen, tell_ended, tell_failure
from .schema import captures, job_events, jobs, projects

log = logging.getLogger(__name__)

LEASE = 60.0
"""Seconds a lease lasts without a heartbeat (FR-JOB-13)."""
HEARTBEAT = 10.0
"""Seconds between heartbeats (FR-JOB-13)."""
PROGRESS_SHOWN = 1.0
"""Seconds between two updates of the progress that a job shows (FR-UI-05)."""
STOP_CHECK = 2.0
"""Seconds between two looks of a run for a requested cancel or pause."""
PROGRESS_EVERY = 5.0
"""Seconds between progress records in the events of a job (spec 4.3)."""
EVENTS_SHOWN = 50
STATES = (
    "queued",
    "running",
    "completed",
    "partial",
    "failed",
    "cancelled",
    "paused",
    "awaiting_input",
    "interrupted",
)
WAITING = ("paused", "awaiting_input")
"""Ended runs that wait for the user: ``jobs resume`` queues them again (FR-JOB-14, FR-JOB-16)."""
STOP_MODES = ("pause", "discard")
"""How a requested stop ends a job: ``pause`` (the job is ``paused`` and ``resume`` queues it
again) or ``discard`` (cancelled, its partial capture moved to the trash) (FR-JOB-14)."""
ACTIVE = ("queued", "running")
KINDS = ("capture", "verify")
"""``capture`` a run of a project; ``verify`` an integrity check of the storage, which has no
project and runs once at a time (FR-STO-16)."""
ORIGINS = ("run", "queue", "mcp", "schedule")
"""``run`` a direct run, ``queue`` a job for ``maruvan worker``, ``mcp`` a capture that an
MCP server queued for itself, ``schedule`` one that the schedule of its project queued."""
FOR_WORKERS = ("queue", "schedule")
"""Origins of the jobs that ``maruvan worker`` runs."""
RUN_BY_LIMIT = (*FOR_WORKERS, "mcp")
"""Origins under the limit that workers and MCP servers share (FR-JOB-03)."""
TEMPORARY = ("network", "unreachable")
"""Error classes that go away by themselves (FR-JOB-07)."""
RETRY_AFTER = (60.0, 600.0)
"""Seconds before the second and the third try of a scheduled job after such an error."""
MAX_ATTEMPTS = 3
"""Starts of a queued job in all, counting those that ended with an expired lease."""
JOB_ID = re.compile(r"^job_[0-9A-HJKMNP-TV-Z]{26}$")
RECORDED = frozenset({"state", "warning", "error", "wait", "finished"})
"""Event types kept in ``job_events``; ``log`` only from ``info`` up, ``progress`` sampled."""
CANCELLED_EXIT = 130
SILENT = "no heartbeat for a while, as after a sleep of the computer; its process is still there"
"""The message of a running job that got one more lease. The next heartbeat takes it away."""


def owner() -> str:
    """Who holds a lease: this host and process."""
    return f"{socket.gethostname()}:{os.getpid()}"


def _is_there(holder: str | None) -> bool:
    """Whether the process that holds a lease runs on this computer. Another process may have
    got its number since."""
    host, _, rest = (holder or "").partition(":")
    pid = rest.partition(":")[0]
    return host == socket.gethostname() and pid.isdigit() and pid_alive(int(pid))


class Beats:
    """When the next heartbeat is due. The monotonic clock may stand still while a computer
    sleeps, but a lease runs out by the clock of the day: after a sleep it is due at once."""

    def __init__(self, every: float) -> None:
        self.every = every
        self.done()

    def done(self) -> None:
        self._next, self._time = time.monotonic() + self.every, time.time() + self.every

    def hurry(self) -> None:
        """The next one is due now."""
        self._next = 0.0

    def due(self) -> bool:
        return self.left() <= 0 or time.time() >= self._time

    def left(self) -> float:
        return self._next - time.monotonic()


def reap(conn: Connection, now: dt.datetime | None = None) -> int:
    """Jobs whose lease ran out: a direct run or a capture of an MCP server becomes
    ``interrupted``, a job of the queue goes back to the queue, or fails after
    :data:`MAX_ATTEMPTS` starts; returns how many. One whose process is still there keeps its
    state for one lease more: the computer slept."""
    now = now or utc_now()
    expired = conn.execute(
        select(
            jobs.c.id,
            jobs.c.state,
            jobs.c.origin,
            jobs.c.attempts,
            jobs.c.options_json,
            jobs.c.lease_owner,
            jobs.c.message,
        ).where(
            or_(jobs.c.state == "running", and_(jobs.c.state == "queued", jobs.c.origin == "mcp")),
            jobs.c.lease_expires_at < now,
        )
    ).all()
    gone = "the process of the job ended without finishing it (lease expired)"
    count = 0
    for row in expired:
        if row.message != SILENT and _is_there(row.lease_owner):
            conn.execute(
                update(jobs)
                .where(jobs.c.id == row.id)
                .values(lease_expires_at=now + dt.timedelta(seconds=LEASE), message=SILENT)
            )
            continue
        count += 1
        values: dict[str, Any]
        if row.state == "queued":
            values = {
                "state": "interrupted",
                "finished_at": now,
                "message": "the MCP server that queued it ended before it started (lease expired)",
            }
        elif row.origin in FOR_WORKERS and row.attempts < MAX_ATTEMPTS:
            values = {
                "state": "queued",
                "options_json": _resumed(row.options_json),
                "message": f"{gone}; back in the queue after {row.attempts} of "
                f"{MAX_ATTEMPTS} attempts",
            }
        elif row.origin in FOR_WORKERS:
            values = {
                "state": "failed",
                "finished_at": now,
                "message": f"{gone} {MAX_ATTEMPTS} times; not queued again",
            }
        else:
            values = {"state": "interrupted", "finished_at": now, "message": gone}
        conn.execute(
            update(jobs)
            .where(jobs.c.id == row.id, jobs.c.state == row.state)
            .values(lease_owner=None, lease_expires_at=None, **values)
        )
        _event(conn, row.id, "state", None, {"state": values["state"]}, now)
    tell_ended(conn, now)
    return count


def _renewed(now: dt.datetime, lease: float | None) -> dict[str, Any]:
    """What a heartbeat writes into a job."""
    return {
        "lease_expires_at": now + dt.timedelta(seconds=LEASE if lease is None else lease),
        "message": func.nullif(jobs.c.message, SILENT),
    }


def enqueue(
    catalog: Catalog,
    *,
    project_id: str,
    project_name: str,
    collection: str,
    options: Mapping[str, Any],
    priority: int = 0,
    holder: str | None = None,
    lease: float | None = None,
) -> dict[str, Any]:
    """Add a queued job for ``maruvan worker`` (FR-JOB-01, FR-JOB-04).

    A project waits in the queue once: a second job while one is queued is a conflict.
    With ``holder``, the job is a capture of that MCP server (origin ``mcp``), held by it
    from now on; its project must not run either, as a direct run would refuse (FR-PRJ-14).
    A run of the schedule that is still in the queue makes room for it: it would save the same.
    """
    now = utc_now()
    job_id = new_id("job")
    with catalog.write() as conn:
        reap(conn, now)
        active = ACTIVE if holder else ("queued",)
        waiting = conn.execute(
            select(jobs.c.id, jobs.c.state, jobs.c.origin)
            .where(jobs.c.project_id == project_id, jobs.c.state.in_(active))
            .order_by(jobs.c.state.desc())  # a running one first
        ).first()
        if waiting is not None and (waiting.state, waiting.origin) == ("queued", "schedule"):
            withdraw(conn, waiting.id, f"replaced by job {job_id}", now)
        elif waiting is not None:
            where = "in the queue" if waiting.state == "queued" else "running"
            raise ConflictError(
                f"project {project_name} is already {where} as job {waiting.id}; wait for "
                f"it or cancel it (`maruvan jobs cancel {waiting.id}`)"
            )
        held: dict[str, Any] = {}
        if holder is not None:
            held = {
                "lease_owner": holder,
                "lease_expires_at": now + dt.timedelta(seconds=LEASE if lease is None else lease),
            }
        conn.execute(
            insert(jobs).values(
                id=job_id,
                kind="capture",
                origin="queue" if holder is None else "mcp",
                options_json=dict(options),
                project_id=project_id,
                project_name=project_name,
                collection=collection,
                state="queued",
                priority=priority,
                attempts=0,
                created_at=now,
                **held,
            )
        )
        _event(conn, job_id, "state", None, {"state": "queued", "priority": priority}, now)
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).one()
    return job_dict(row)


def claim(
    catalog: Catalog,
    holder: str,
    *,
    limit: int,
    lease: float | None = None,
    job_id: str | None = None,
    origins: Sequence[str] = FOR_WORKERS,
    at: dt.datetime | None = None,
    only: Callable[[Mapping[str, Any]], bool] | None = None,
) -> dict[str, Any] | None:
    """Take the next queued job for the worker ``holder``, or None.

    The highest priority first, then the oldest. Nothing is taken while ``limit`` jobs of
    the queue and of MCP servers already run, whoever runs them (FR-JOB-03), and a job
    waits while its project runs. One ``BEGIN IMMEDIATE`` transaction: two workers never
    take one job. With ``job_id``, only that job, which the MCP server ``holder`` queued.

    A job is not taken before its ``not_before`` or after its ``not_after``, by the clock
    ``at``, nor when ``only`` refuses its options.
    """
    now = utc_now()
    with catalog.write() as conn:
        reap(conn, now)
        running = conn.execute(
            select(func.count())
            .select_from(jobs)
            .where(jobs.c.state == "running", jobs.c.origin.in_(RUN_BY_LIMIT))
        ).scalar_one()
        if running >= limit:
            return None
        busy = select(jobs.c.project_id).where(
            jobs.c.state == "running", jobs.c.project_id.is_not(None)
        )
        which = (
            [jobs.c.origin.in_(origins)]
            if job_id is None
            else [jobs.c.id == job_id, jobs.c.origin == "mcp", jobs.c.lease_owner == holder]
        )
        at = at or now
        ready = conn.execute(
            select(jobs.c.id, jobs.c.options_json)
            .where(
                jobs.c.state == "queued",
                *which,
                or_(jobs.c.project_id.is_(None), jobs.c.project_id.not_in(busy)),
                or_(jobs.c.not_before.is_(None), jobs.c.not_before <= at),
                or_(jobs.c.not_after.is_(None), jobs.c.not_after > at),
            )
            .order_by(desc(jobs.c.priority), jobs.c.created_at, jobs.c.id)
            .limit(1 if only is None else None)
        ).all()
        row = next((r for r in ready if only is None or only(r.options_json or {})), None)
        if row is None:
            return None
        conn.execute(
            update(jobs)
            .where(jobs.c.id == row.id, jobs.c.state == "queued")
            .values(
                state="running",
                lease_owner=holder,
                lease_expires_at=now + dt.timedelta(seconds=LEASE if lease is None else lease),
                attempts=jobs.c.attempts + 1,
                started_at=now,
                message=None,
            )
        )
        _event(conn, row.id, "state", None, {"state": "running", "worker": holder}, now)
        claimed = conn.execute(select(jobs).where(jobs.c.id == row.id)).one()
    return job_dict(claimed)


def withdraw(conn: Connection, job_id: str, why: str, now: dt.datetime) -> None:
    """End a queued job that will not run."""
    conn.execute(
        update(jobs)
        .where(jobs.c.id == job_id, jobs.c.state == "queued")
        .values(state="cancelled", finished_at=now, message=why)
    )
    _event(conn, job_id, "state", None, {"state": "cancelled"}, now)


def hold(catalog: Catalog, holder: str, *, lease: float | None = None) -> int:
    """Renew the leases of the jobs that the worker ``holder`` runs, or that the MCP server
    ``holder`` queued; returns how many."""
    now = utc_now()
    with catalog.write() as conn:
        renewed = conn.execute(
            update(jobs)
            .where(jobs.c.state.in_(ACTIVE), jobs.c.lease_owner == holder)
            .values(**_renewed(now, lease))
        )
    return int(renewed.rowcount or 0)


def settle(
    catalog: Catalog,
    job_id: str,
    holder: str,
    *,
    exit_code: int | None,
    message: str | None,
    stopped: bool = False,
    signalled: bool = False,
    cancelled: bool = False,
    stopped_why: str = "the worker stopped before the end",
    error_class: str | None = None,
    offline: bool = False,
    at: dt.datetime | None = None,
) -> dict[str, Any] | None:
    """The end of the run that the worker ``holder`` started for a queued job.

    The run records the end of its job itself; this covers a run that could not: one that
    failed before it reached the catalog (an invalid project, a missing tool), one killed
    by a signal (``signalled``: back to the queue, as on an expired lease) or one the worker
    stopped because the worker stops (``stopped``: back to the queue, the attempt not
    counted). A capture of an MCP server is never queued again: it ends with the state of
    its exit code, ``cancelled`` when the server stopped it on a cancel (the server signals
    the run itself instead of marking the job, so the run is never stopped twice). Returns
    the job, or None when it is gone.

    A run that failed because of the network is no end for a job that waits for one: with
    ``offline``, when this computer has no connection, it goes back to the queue and the
    attempt does not count (FR-NET-08). A scheduled job, which nobody watches, is tried again
    after :data:`RETRY_AFTER` by the clock ``at`` (FR-JOB-07).
    """
    now = utc_now()
    with catalog.write() as conn:
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).first()
        if row is None:
            return None
        values: dict[str, Any] | None = None
        unfinished = row.state == "running" and row.lease_owner == holder
        cancelled = cancelled or row.cancel_requested_at is not None
        paused = row.stop_mode == "pause"
        requeue = row.origin in FOR_WORKERS and not paused
        again = requeue and not cancelled and (unfinished or row.state == "failed")
        again = again and (error_class or (row.error_json or {}).get("class")) in TEMPORARY
        if requeue and stopped and not cancelled and (unfinished or row.state == "cancelled"):
            values = {
                "state": "queued",
                "attempts": max(0, row.attempts - 1),
                "message": f"{stopped_why}; back in the queue",
            }
        elif requeue and unfinished and signalled and not cancelled and row.attempts < MAX_ATTEMPTS:
            values = {
                "state": "queued",
                "message": f"{message or 'the run was killed'}; back in the queue after "
                f"{row.attempts} of {MAX_ATTEMPTS} attempts",
            }
        elif again and offline:
            values = {
                "state": "queued",
                "attempts": max(0, row.attempts - 1),
                "message": "no network connection; back in the queue until there is one",
            }
        elif again and row.origin == "schedule" and row.attempts < MAX_ATTEMPTS:
            wait = RETRY_AFTER[min(row.attempts, len(RETRY_AFTER)) - 1]
            values = {
                "state": "queued",
                "not_before": (at or now) + dt.timedelta(seconds=wait),
                "message": f"{message or 'network error'}; tried again after "
                f"{row.attempts} of {MAX_ATTEMPTS} attempts",
            }
        elif unfinished:
            values = {
                "state": "paused" if paused and exit_code != 0 else _state_of(exit_code, cancelled),
                "exit_code": exit_code,
                "message": message,
                "finished_at": now,
            }
        if values is not None:
            if values["state"] == "queued":
                values.update(
                    exit_code=None,
                    finished_at=None,
                    capture_id=None,
                    error_json=None,
                    options_json=_resumed(row.options_json),
                )
            conn.execute(
                update(jobs)
                .where(jobs.c.id == job_id)
                .values(lease_owner=None, lease_expires_at=None, **values)
            )
            _event(conn, job_id, "state", None, {"state": values["state"]}, now)
            row = conn.execute(select(jobs).where(jobs.c.id == job_id)).one()
        tell_failure(conn, row)
    return job_dict(row)


def held_jobs(catalog: Catalog) -> list[str]:
    """Jobs that a process holds now: running ones and those an MCP server queued."""
    with catalog.write() as conn:
        reap(conn)
        rows = conn.execute(
            select(jobs.c.id)
            .where(or_(jobs.c.state == "running", jobs.c.lease_owner.is_not(None)))
            .order_by(jobs.c.id)
        )
        return [row.id for row in rows]


def move_targets(catalog: Catalog, old: Path, new: Path) -> int:
    """Point the jobs that can still run at the project files of a storage that moved from
    ``old`` to ``new`` (FR-STO-14); returns how many."""
    moved = 0
    with catalog.write() as conn:
        rows = conn.execute(
            select(jobs.c.id, jobs.c.options_json).where(jobs.c.state.in_(("queued", *WAITING)))
        ).all()
        for row in rows:
            target = Path(str((row.options_json or {}).get("target") or ""))
            if not target.is_relative_to(old):
                continue
            options = {**row.options_json, "target": str(new / target.relative_to(old))}
            conn.execute(update(jobs).where(jobs.c.id == row.id).values(options_json=options))
            moved += 1
    return moved


def _resumed(options: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The options of a job that goes back to the queue: without ``fresh``, so the next
    start continues the capture of this one instead of starting it again."""
    if options is None:
        return None
    return {key: value for key, value in options.items() if key != "fresh"}


def _state_of(exit_code: int | None, cancelled: bool) -> str:
    if exit_code == 0:
        return "completed"
    if exit_code == CANCELLED_EXIT or cancelled:
        return "cancelled"
    if exit_code == 3:
        return "partial"
    return "failed"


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


def events_after(
    catalog: Catalog, job_id: str, after: int | None = 0, *, limit: int = 1000
) -> tuple[dict[str, Any], list[tuple[int, dict[str, Any]]]]:
    """A job and its events newer than the event number ``after``, for following a job;
    with None, its last ``limit`` events.

    The job has ``capture_path`` too: its capture relative to the storage, once known."""
    with catalog.write() as conn:
        reap(conn)
    with catalog.read() as conn:
        row = conn.execute(_with_capture().where(jobs.c.id == job_id)).first()
        if row is None:
            raise UsageError(f"no job {job_id!r} in the catalog {catalog.path}")
        query = select(job_events).where(job_events.c.job_id == job_id).limit(limit)
        if after is None:
            rows = conn.execute(query.order_by(desc(job_events.c.id))).all()[::-1]
        else:
            query = query.where(job_events.c.id > after)
            rows = conn.execute(query.order_by(job_events.c.id)).all()
    return _with_path(row), [(r.id, event_dict(r)) for r in rows]


def page_jobs(
    catalog: Catalog, *, limit: int, before: str | None = None, states: Sequence[str] = ()
) -> tuple[list[dict[str, Any]], bool, dict[str, int]]:
    """Jobs, the newest first, older than the job ``before``, in one of ``states`` when it
    names any; whether more are left; and how many jobs there are in all and how many run.
    The cursor is a job, so a page never repeats or skips one while others start and end.
    Jobs have ``capture_path`` too."""
    with catalog.write() as conn:
        reap(conn)
    with catalog.read() as conn:
        query = _with_capture().order_by(desc(jobs.c.created_at), desc(jobs.c.id))
        if states:
            query = query.where(jobs.c.state.in_(states))
        if before is not None:
            mark = conn.execute(select(jobs.c.created_at).where(jobs.c.id == before)).first()
            if mark is None:
                raise UsageError(f"invalid cursor {before!r}: no such job")
            query = query.where(
                or_(
                    jobs.c.created_at < mark.created_at,
                    and_(jobs.c.created_at == mark.created_at, jobs.c.id < before),
                )
            )
        rows = conn.execute(query.limit(limit + 1)).all()
        counts = {
            str(state): int(count)
            for state, count in conn.execute(
                select(jobs.c.state, func.count()).group_by(jobs.c.state)
            )
        }
    totals = {"total": sum(counts.values()), "running": counts.get("running", 0)}
    return [_with_path(row) for row in rows[:limit]], len(rows) > limit, totals


def changes_since(
    catalog: Catalog, after: int | None, *, limit: int = 500
) -> tuple[int, list[dict[str, Any]], list[dict[str, Any]]]:
    """What happened to the jobs of the storage after the event number ``after``: the number
    to ask with the next time, the new events with ``seq`` and ``job_id``, and the jobs they
    belong to with every running one, whose progress changes without an event. Without
    ``after`` there are no events: it only tells where to begin."""
    with catalog.read() as conn:
        if after is None:
            last = conn.execute(select(func.max(job_events.c.id))).scalar_one() or 0
            rows: Sequence[Row[Any]] = []
        else:
            rows = conn.execute(
                select(job_events)
                .where(job_events.c.id > after)
                .order_by(job_events.c.id)
                .limit(limit)
            ).all()
            last = rows[-1].id if rows else after
        of_events = {row.job_id for row in rows}
        found = conn.execute(
            _with_capture().where(or_(jobs.c.state == "running", jobs.c.id.in_(of_events)))
        ).all()
    events = [{"seq": row.id, "job_id": row.job_id, **event_dict(row)} for row in rows]
    return last, events, [_with_path(row) for row in found]


def note(catalog: Catalog, job_id: str, level: str, message: str) -> None:
    """Add a ``log`` event to a job: what its supervisor saw (URL secrets masked)."""
    with catalog.write() as conn:
        _event(conn, job_id, "log", level, mask_urls({"message": message}), utc_now())


def _with_capture() -> Any:
    return (
        select(jobs, captures.c.package_path, projects.c.title.label("project_title"))
        .outerjoin(captures, captures.c.id == jobs.c.capture_id)
        .outerjoin(projects, projects.c.id == jobs.c.project_id)
    )


def _with_path(row: Row[Any]) -> dict[str, Any]:
    return {
        **job_dict(row),
        "capture_path": row.package_path,
        "project_title": row.project_title,
    }


def request_cancel(catalog: Catalog, job_id: str, *, discard: bool = False) -> dict[str, Any]:
    """Mark a job to stop (FR-JOB-05); its owner sees the mark within :data:`STOP_CHECK`
    seconds and stops it.

    With ``discard``, the partial capture of the run goes to the trash instead of being kept
    for a resume (FR-JOB-14). A queued or paused job ends at once."""
    now = utc_now()
    with catalog.write() as conn:
        reap(conn, now)
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).first()
        if row is None:
            raise UsageError(f"no job {job_id!r} in the catalog {catalog.path}")
        if row.state not in (*ACTIVE, *WAITING):
            raise ConflictError(
                f"job {job_id} is {row.state}: only a queued, running, paused or "
                "awaiting_input job is cancelled"
            )
        mode = "discard" if discard else None
        if row.state in ("queued", *WAITING):
            # nobody runs it now: it ends here
            conn.execute(
                update(jobs)
                .where(jobs.c.id == job_id)
                .values(
                    state="cancelled",
                    cancel_requested_at=now,
                    stop_mode=mode,
                    finished_at=now,
                    message=f"cancelled while {row.state}"
                    if row.state in WAITING
                    else "cancelled before it started",
                    lease_owner=None,
                    lease_expires_at=None,
                )
            )
            _event(conn, job_id, "state", None, {"state": "cancelled"}, now)
        elif row.cancel_requested_at is None or (discard and row.stop_mode != "discard"):
            conn.execute(
                update(jobs)
                .where(jobs.c.id == job_id)
                .values(cancel_requested_at=row.cancel_requested_at or now, stop_mode=mode)
            )
            what = (
                "cancel requested, the partial capture to the trash"
                if discard
                else ("cancel requested")
            )
            _event(conn, job_id, "log", "info", {"message": what}, now)
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).one()
    return job_dict(row)


def request_pause(catalog: Catalog, job_id: str) -> dict[str, Any]:
    """Pause a job (FR-JOB-14): a queued one at once, a running one when its owner sees the
    mark, where it stops as on a cancel and keeps its resumable state; ``resume`` queues it
    again."""
    now = utc_now()
    with catalog.write() as conn:
        reap(conn, now)
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).first()
        if row is None:
            raise UsageError(f"no job {job_id!r} in the catalog {catalog.path}")
        if row.state not in ACTIVE:
            raise ConflictError(
                f"job {job_id} is {row.state}: only a queued or running job is paused"
            )
        if row.kind == "verify":
            raise ConflictError(
                f"job {job_id} is an integrity check: cancel it instead; the next check goes "
                "on with the captures it did not reach"
            )
        if row.state == "queued":
            conn.execute(
                update(jobs)
                .where(jobs.c.id == job_id)
                .values(
                    state="paused",
                    stop_mode="pause",
                    message="paused before it started",
                    lease_owner=None,
                    lease_expires_at=None,
                )
            )
            _event(conn, job_id, "state", None, {"state": "paused"}, now)
        elif row.cancel_requested_at is None:
            conn.execute(
                update(jobs)
                .where(jobs.c.id == job_id)
                .values(cancel_requested_at=now, stop_mode="pause")
            )
            _event(conn, job_id, "log", "info", {"message": "pause requested"}, now)
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).one()
    return job_dict(row)


def request_resume(
    catalog: Catalog, job_id: str, root: Path, *, from_storage: bool = False
) -> dict[str, Any]:
    """Queue a paused job again (FR-JOB-14). ``maruvan worker`` runs it and a resumable
    capture continues; a paused direct run or MCP capture runs from the stored project, and so
    does any job with ``from_storage``: its stored project was changed (FR-JOB-16)."""
    now = utc_now()
    with catalog.write() as conn:
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).first()
        if row is None:
            raise UsageError(f"no job {job_id!r} in the catalog {catalog.path}")
        if row.state not in WAITING:
            raise ConflictError(
                f"job {job_id} is {row.state}: only a paused or awaiting_input job is resumed"
            )
        options: dict[str, Any] | None
        if row.origin in FOR_WORKERS and row.options_json and not from_storage:
            options = _resumed(row.options_json)
        else:
            stored = (
                root
                / "collections"
                / str(row.collection or "default")
                / "projects"
                / str(row.project_name)
                / "project.yaml"
            )
            if not stored.is_file():
                raise ConflictError(f"the project of job {job_id} is not in the storage: {stored}")
            options = {"target": str(stored)}
        conn.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                state="queued",
                origin="queue",
                options_json=options,
                cancel_requested_at=None,
                stop_mode=None,
                exit_code=None,
                finished_at=None,
                capture_id=None,
                lease_owner=None,
                lease_expires_at=None,
                not_before=None,
                not_after=None,
                message="resumed; `maruvan worker` runs it",
            )
        )
        _event(conn, job_id, "state", None, {"state": "queued", "resumed": True}, now)
        seen(conn, job_id, now)
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).one()
    return job_dict(row)


def job_dict(row: Row[Any]) -> dict[str, Any]:
    data = row._asdict()
    return {
        "job_id": data["id"],
        "kind": data["kind"],
        "origin": data["origin"],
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
        "options": data["options_json"],
        "lease_owner": data["lease_owner"],
        "lease_expires_at": _iso(data["lease_expires_at"]),
        "cancel_requested_at": _iso(data["cancel_requested_at"]),
        "stop_mode": data.get("stop_mode"),
        "created_at": _iso(data["created_at"]),
        "started_at": _iso(data["started_at"]),
        "finished_at": _iso(data["finished_at"]),
        "not_before": _iso(data["not_before"]),
        "not_after": _iso(data["not_after"]),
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
        self.stop_mode: str | None = None
        """``pause`` or ``discard`` when the stop asked for one (FR-JOB-14)."""
        self.broken: str | None = None
        self._heartbeat = HEARTBEAT if heartbeat is None else heartbeat
        self._lease = LEASE if lease is None else lease
        self._progress_every = PROGRESS_EVERY if progress_every is None else progress_every
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._last_progress: dict[str, Any] | None = None
        self._progress_written = 0.0
        self._progress_shown = 0.0
        self._thread = threading.Thread(target=self._work, name="maruvan-job", daemon=True)

    @classmethod
    def start(
        cls,
        catalog: Catalog,
        *,
        project_id: str | None,
        project_name: str | None,
        collection: str | None,
        job_id: str | None = None,
        kind: str = "capture",
        claimed_by: str | None = None,
        **options: Any,
    ) -> JobRecorder:
        """Create a running job held by this process and start its thread.

        With ``claimed_by``, the job is a queued one that the worker ``claimed_by`` took:
        the run records it under the lease of that worker instead of creating it, and a
        job no longer held by that worker is a conflict. A second ``verify`` job while one
        runs is a conflict too.
        """
        job_id = job_id or new_id("job")
        if not JOB_ID.match(job_id):
            raise UsageError(f"not a job id: {job_id!r}")
        recorder = cls(catalog, job_id, **options)
        if claimed_by is not None:
            assert project_id is not None
            recorder.owner = claimed_by
            recorder._adopt(project_id)
            recorder._thread.start()
            return recorder
        now = utc_now()
        try:
            with catalog.write() as conn:
                reap(conn, now)
                if kind == "verify":
                    other = conn.execute(
                        select(jobs.c.id).where(jobs.c.kind == kind, jobs.c.state == "running")
                    ).first()
                    if other is not None:
                        raise ConflictError(
                            f"an integrity check of this storage already runs as job {other.id}"
                        )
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

    def _adopt(self, project_id: str) -> None:
        now = utc_now()
        with self.catalog.write() as conn:
            row = conn.execute(select(jobs).where(jobs.c.id == self.job_id)).first()
            if row is None or row.state != "running" or row.lease_owner != self.owner:
                state = "not in the catalog" if row is None else f"{row.state}"
                raise ConflictError(
                    f"job {self.job_id} is no longer held by the worker {self.owner} "
                    f"({state}); this run stops"
                )
            conn.execute(
                update(jobs)
                .where(jobs.c.id == self.job_id)
                .values(
                    project_id=project_id,
                    lease_expires_at=now + dt.timedelta(seconds=self._lease),
                )
            )
            _event(
                conn,
                self.job_id,
                "log",
                "info",
                {"message": f"run started in process {os.getpid()}"},
                now,
            )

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
            state = "paused" if self.stop_mode == "pause" else "cancelled"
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
        beats = Beats(self._heartbeat)
        next_look = time.monotonic() + STOP_CHECK
        done = False
        while not done:
            items: list[dict[str, Any] | None] = []
            wait = min(beats.left(), next_look - time.monotonic())
            try:
                items.append(self._queue.get(timeout=max(0.0, wait)))
                while True:
                    items.append(self._queue.get_nowait())
            except queue.Empty:
                pass
            done = None in items
            beat = beats.due()
            look = not beat and time.monotonic() >= next_look
            try:
                self._write([item for item in items if item], beat=beat)
                if look:
                    self._look()
            except (SQLAlchemyError, OSError, MaruvanError) as exc:
                self._break(exc)
                return
            if beat:
                beats.done()
            if beat or look:
                next_look = time.monotonic() + STOP_CHECK

    def _look(self) -> None:
        """See a cancel or a pause between two heartbeats, without writing."""
        if self.cancel_requested:
            return
        with self.catalog.read() as conn:
            row = conn.execute(
                select(jobs.c.cancel_requested_at, jobs.c.stop_mode).where(
                    jobs.c.id == self.job_id, jobs.c.lease_owner == self.owner
                )
            ).first()
        if row is not None and row.cancel_requested_at is not None:
            self._cancel(row.stop_mode)

    def _cancel(self, stop_mode: str | None) -> None:
        self.stop_mode = stop_mode
        if not self.cancel_requested:
            self.cancel_requested = True
            if self.on_cancel is not None:
                self.on_cancel()

    def _write(self, records: list[dict[str, Any]], *, beat: bool) -> None:
        """Write the events worth keeping, the sampled progress and, on a beat, the lease."""
        events: list[tuple[str, Any, dict[str, Any]]] = []
        progress: dict[str, Any] | None = None
        shown: dict[str, Any] | None = None
        for record in records:
            kind = str(record.get("event") or "")
            level = record.get("level")
            if kind == "progress":
                self._last_progress = record
                if time.monotonic() - self._progress_written >= self._progress_every:
                    progress = record
                elif time.monotonic() - self._progress_shown >= PROGRESS_SHOWN:
                    shown = record
            elif kind in RECORDED or (kind == "log" and level in ("info", "warning", "error")):
                payload = {
                    k: v
                    for k, v in mask_urls(record).items()
                    if k not in ("ts", "event", "level", "job_id", "project")
                }
                events.append((kind, level, payload))
        if not (events or progress or shown or beat):
            return
        now = utc_now()
        cancel = False
        stop_mode = self.stop_mode
        with self.catalog.write() as conn:
            for kind, level, payload in events:
                _event(conn, self.job_id, kind, level, payload, now)
            if progress is not None:
                self._write_progress(conn, progress)
            elif shown is not None:
                self._show_progress(conn, shown)
            if beat:
                row = conn.execute(
                    update(jobs)
                    .where(jobs.c.id == self.job_id, jobs.c.lease_owner == self.owner)
                    .values(**_renewed(now, self._lease))
                    .returning(jobs.c.cancel_requested_at, jobs.c.stop_mode)
                ).first() or self._take_back(conn, now)
                if row is None:
                    raise _LeaseLost(f"job {self.job_id} is no longer held by this process")
                cancel = row.cancel_requested_at is not None
                stop_mode = row.stop_mode
        if cancel:
            self._cancel(stop_mode)

    def _take_back(self, conn: Connection, now: dt.datetime) -> Row[Any] | None:
        """The job was given up while this process still runs it. It is its job again, unless
        somebody took it or ended it since."""
        row = conn.execute(
            update(jobs)
            .where(
                jobs.c.id == self.job_id,
                jobs.c.lease_owner.is_(None),
                jobs.c.state.in_(("interrupted", "queued")),
            )
            .values(
                state="running",
                lease_owner=self.owner,
                lease_expires_at=now + dt.timedelta(seconds=self._lease),
                finished_at=None,
                message=None,
            )
            .returning(jobs.c.cancel_requested_at, jobs.c.stop_mode)
        ).first()
        if row is not None:
            _event(conn, self.job_id, "state", None, {"state": "running"}, now)
        return row

    def _show_progress(self, conn: Connection, record: dict[str, Any]) -> dict[str, Any]:
        """Update what the job shows; only :meth:`_write_progress` keeps it as an event."""
        payload = {
            k: v
            for k, v in mask_urls(record).items()
            if k in ("phase", "done", "total", "bytes", "current", "message")
        }
        conn.execute(update(jobs).where(jobs.c.id == self.job_id).values(progress_json=payload))
        self._progress_shown = time.monotonic()
        return payload

    def _write_progress(self, conn: Connection, record: dict[str, Any]) -> None:
        payload = self._show_progress(conn, record)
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
