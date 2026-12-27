"""When the schedules of the projects are due, and the jobs they queue (FR-SCH-01, ADR-0050).

What a schedule says is in the file of its project; here is only how far it got.
:mod:`maruvan_core.scheduler` decides, and this writes it down. Several processes may look at
one storage, ``maruvan worker`` beside ``maruvan serve``: each writes only if the row is still
as it read it, in one transaction with the job, so a run that is due is queued once.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, delete, insert, select, update

from ..ids import new_id
from .db import Catalog, utc_now
from .jobs import ACTIVE, _event, job_dict, reap, withdraw
from .schema import jobs, schedules

PRIORITY = -10
"""Of a scheduled job: what the user queues goes first."""


@dataclass(frozen=True)
class Progress:
    """How far the schedule of a project got."""

    project_id: str
    timing: str
    since: dt.datetime
    next_due: dt.datetime | None
    last_due: dt.datetime | None = None
    last_job_id: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class NewJob:
    """The run that a schedule wants to queue."""

    project_name: str
    collection: str
    options: Mapping[str, Any]
    not_after: dt.datetime | None = None


@dataclass(frozen=True)
class Step:
    """What a look at one schedule changes."""

    before: Progress | None
    after: Progress
    job: NewJob | None = None


def progress_of(catalog: Catalog) -> dict[str, Progress]:
    with catalog.read() as conn:
        rows = conn.execute(select(schedules)).all()
    return {row.project_id: Progress(**row._asdict()) for row in rows}


def advance(catalog: Catalog, steps: Iterable[Step]) -> list[dict[str, Any]]:
    """Write the steps and queue their jobs; returns the jobs. A step whose row another process
    changed meanwhile is left out: that process did it. No job is queued for a project that
    has one in the queue, running or paused: captures of one project never run at the same
    time (FR-PRJ-14), and what the user paused stays paused."""
    now = utc_now()
    queued = []
    with catalog.write() as conn:
        reap(conn, now)
        for step in steps:
            if _read(conn, step.after.project_id) != step.before:
                continue
            values = {**vars(step.after)}
            if step.job is not None:
                open_job = conn.execute(
                    select(jobs.c.id, jobs.c.state).where(
                        jobs.c.project_id == step.after.project_id,
                        jobs.c.state.in_((*ACTIVE, "paused")),
                    )
                ).first()
                if open_job is not None:
                    values["note"] = f"skipped: job {open_job.id} is {open_job.state}"
                else:
                    job = _queue(conn, step.after.project_id, step.job, now)
                    values.update(last_job_id=job["job_id"], note=None)
                    queued.append(job)
            if step.before is None:
                conn.execute(insert(schedules).values(**values))
            else:
                conn.execute(
                    update(schedules)
                    .where(schedules.c.project_id == step.after.project_id)
                    .values(**values)
                )
    return queued


def forget_schedules(catalog: Catalog, project_ids: Collection[str]) -> None:
    """Schedules that are not there any more: one that comes back starts to count again."""
    with catalog.write() as conn:
        conn.execute(delete(schedules).where(schedules.c.project_id.in_(project_ids)))


def halt(catalog: Catalog, project_id: str) -> None:
    """Stop the count of a schedule that is paused or resumed: it starts again from the last
    capture, and what was due meanwhile is not missed."""
    with catalog.write() as conn:
        conn.execute(
            update(schedules)
            .where(schedules.c.project_id == project_id)
            .values(next_due=None, note=None)
        )


def late_jobs(catalog: Catalog, at: dt.datetime) -> dict[str, str]:
    """Queued jobs of schedules whose window closed before their turn came, by project."""
    with catalog.read() as conn:
        rows = conn.execute(
            select(jobs.c.id, jobs.c.project_id).where(
                jobs.c.state == "queued",
                jobs.c.origin == "schedule",
                jobs.c.not_after <= at,
            )
        )
        return {str(row.project_id): row.id for row in rows}


def move_job(catalog: Catalog, job_id: str, opens: dt.datetime, closes: dt.datetime | None) -> None:
    """Let a late job wait for the window to open again."""
    with catalog.write() as conn:
        conn.execute(
            update(jobs)
            .where(jobs.c.id == job_id, jobs.c.state == "queued")
            .values(
                not_before=opens,
                not_after=closes,
                message="its window closed before it could start; it waits for the next one",
            )
        )


def drop_job(catalog: Catalog, job_id: str) -> None:
    """End a late job whose project has no schedule now."""
    with catalog.write() as conn:
        withdraw(conn, job_id, "the project is not scheduled any more", utc_now())


def _read(conn: Connection, project_id: str) -> Progress | None:
    row = conn.execute(select(schedules).where(schedules.c.project_id == project_id)).first()
    return None if row is None else Progress(**row._asdict())


def _queue(conn: Connection, project_id: str, new: NewJob, now: dt.datetime) -> dict[str, Any]:
    job_id = new_id("job")
    conn.execute(
        insert(jobs).values(
            id=job_id,
            kind="capture",
            origin="schedule",
            options_json=dict(new.options),
            project_id=project_id,
            project_name=new.project_name,
            collection=new.collection,
            state="queued",
            priority=PRIORITY,
            attempts=0,
            created_at=now,
            not_after=new.not_after,
        )
    )
    _event(conn, job_id, "state", None, {"state": "queued", "priority": PRIORITY}, now)
    return job_dict(conn.execute(select(jobs).where(jobs.c.id == job_id)).one())
