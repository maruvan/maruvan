"""Notifications in the catalog: what new captures found, scheduled runs that failed, and
captures that an integrity check found damaged (FR-SCH-04, FR-STO-16, ADR-0051).

The rules of a project (:mod:`maruvan_core.notify`) decide what becomes a notification, once,
when a capture is compared or a run by the schedule ends. Damage is told always. The list can
also have the captures that found a change no rule names: those are read from ``captures``, so
they are there after ``maruvan reindex`` too.
"""

from __future__ import annotations

import datetime as dt
import heapq
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, Row, and_, case, desc, exists, func, insert, or_, select, update

from ..errors import UsageError
from ..ids import id_after, new_id
from .db import Catalog, utc_now
from .schema import captures, jobs, notifications, projects

CHANGES, FAILED, DAMAGED = "changes", "failed", "damaged"
QUIET = "quiet"
"""The option of a scheduled job whose project does not want to hear of failures."""
TOLD_STATES = ("failed", "awaiting_input")
"""The ends of a scheduled run that the user has to know."""
GRACE = dt.timedelta(minutes=1)
"""How long the worker of a job has for its end before anybody else tells it: a job that failed
because of the network goes back to the queue."""


@dataclass(frozen=True)
class Found:
    """What a capture found that the rules of its project name."""

    capture_id: str
    counts: Mapping[str, int]
    counted: int | None = None
    """How many of the changed objects count, when not all of them do."""


# --- telling ----------------------------------------------------------------------------


def tell_changes(conn: Connection, project_id: str, found: Found) -> None:
    """A notification about a capture, once."""
    known = select(notifications.c.id).where(
        notifications.c.capture_id == found.capture_id, notifications.c.kind == CHANGES
    )
    if conn.execute(known).first() is not None:
        return
    counts = dict(found.counts)
    if found.counted is not None:
        counts["counted"] = found.counted
    job_id = conn.execute(
        select(captures.c.job_id).where(captures.c.id == found.capture_id)
    ).scalar()
    _add(conn, CHANGES, project_id, capture_id=found.capture_id, job_id=job_id, counts_json=counts)


def tell_failure(conn: Connection, job: Row[Any]) -> None:
    """A notification about a run by the schedule that ended without what it was for, once.
    One failure after another is one notification, until it is read."""
    if job.origin != "schedule" or job.state not in TOLD_STATES or job.told:
        return
    conn.execute(update(jobs).where(jobs.c.id == job.id).values(told=True))
    if job.project_id is None or (job.options_json or {}).get(QUIET):
        return
    last = conn.execute(
        select(notifications)
        .where(notifications.c.project_id == job.project_id)
        .order_by(desc(notifications.c.created_at), desc(notifications.c.id))
        .limit(1)
    ).first()
    says = {"job_id": job.id, "state": job.state, "message": job.message}
    if last is not None and last.kind == FAILED and last.read_at is None:
        again = {**says, "times": last.times + 1, "created_at": utc_now()}
        conn.execute(update(notifications).where(notifications.c.id == last.id).values(**again))
    else:
        _add(conn, FAILED, job.project_id, **says)


def tell_damage(conn: Connection, capture_id: str, problems: Sequence[Mapping[str, Any]]) -> None:
    """A notification about a capture that is not as it was made (FR-STO-16)."""
    project_id = conn.execute(
        select(captures.c.project_id).where(captures.c.id == capture_id)
    ).scalar()
    if project_id is not None:
        first = problems[0]
        parts = (first["kind"], first["path"], first["message"])
        message = ": ".join(str(part) for part in parts if part)
        if len(problems) > 1:
            message += f" (and {len(problems) - 1} more)"
        _add(conn, DAMAGED, project_id, capture_id=capture_id, message=message)


def seen(conn: Connection, job_id: str, now: dt.datetime) -> None:
    """The user resumed a job, so what was told of it is known."""
    conn.execute(
        update(notifications)
        .where(notifications.c.job_id == job_id, notifications.c.read_at.is_(None))
        .values(read_at=now)
    )


def tell_ended(conn: Connection, now: dt.datetime) -> None:
    """Tell the failures of runs whose worker was gone before they ended."""
    ended = select(jobs).where(
        jobs.c.origin == "schedule",
        jobs.c.state.in_(TOLD_STATES),
        jobs.c.told.is_(None),
        jobs.c.finished_at < now - GRACE,
    )
    for job in conn.execute(ended).all():
        tell_failure(conn, job)


def _add(conn: Connection, kind: str, project_id: str, **values: Any) -> None:
    """Add a notification after all others. The list is in the order of ``created_at``, which has
    whole seconds, and then of ``id``, so the id has to grow within a second."""
    now = utc_now()
    item_id = new_id("ntf")
    last = conn.execute(
        select(func.max(notifications.c.id)).where(notifications.c.created_at == now)
    ).scalar()
    if last is not None and item_id <= last:
        item_id = id_after(last)
    conn.execute(
        insert(notifications).values(
            id=item_id,
            kind=kind,
            project_id=project_id,
            times=1,
            since=now,
            created_at=now,
            **values,
        )
    )


# --- reading ----------------------------------------------------------------------------


def page_notifications(
    catalog: Catalog,
    *,
    unread: bool = False,
    every: bool = False,
    project_id: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
) -> tuple[list[dict[str, Any]], str | None, int]:
    """Notifications, the newest first; the cursor of the next page; and how many are not read
    in the whole storage, at the moment of the list. ``every`` adds the captures that found a
    change which no rule names, with ``notification_id`` None."""
    after = None if cursor is None else _read_cursor(cursor)
    with catalog.read() as conn:
        sources = [_told(conn, unread, project_id, after)]
        if every and not unread:
            sources.append(_untold(conn, project_id, after))
        found = []
        for _, item in heapq.merge(*sources, key=lambda one: one[0], reverse=True):
            found.append(item)
            if len(found) > limit:
                break
        shown = found[:limit]
        for item in shown:
            if item["kind"] == CHANGES:
                item["before"] = _capture_before(conn, item)
        count = _count_unread(conn)
    if len(found) <= limit:
        return shown, None, count
    last = shown[-1]
    return shown, f"{last['at']}|{last['notification_id'] or last['capture_id']}", count


def notifications_of(catalog: Catalog, job_id: str) -> list[dict[str, Any]]:
    """What is told about the run of a job, the newest first."""
    with catalog.read() as conn:
        items = [
            _item(row)
            for row in conn.execute(_select().where(notifications.c.job_id == job_id)).all()
        ]
        for item in items:
            if item["kind"] == CHANGES:
                item["before"] = _capture_before(conn, item)
    return items


def notices_state(catalog: Catalog) -> tuple[Any, ...]:
    """Something that differs when the list of notifications does."""
    table = notifications
    unread = func.sum(case((table.c.read_at.is_(None), 1), else_=0))
    with catalog.read() as conn:
        row = conn.execute(
            select(func.count(), unread, func.sum(table.c.times), func.max(table.c.id))
            .select_from(table)
            .join(projects, projects.c.id == table.c.project_id)
        ).one()
    return tuple(row)


def count_unread(catalog: Catalog) -> int:
    """How many are not read. For an answer that has the list too, take the number of
    :func:`page_notifications`: one may be told between two transactions."""
    with catalog.read() as conn:
        return _count_unread(conn)


def read_notifications(catalog: Catalog, ids: Sequence[str] | None = None) -> int:
    """Mark notifications as read, all of them without ``ids``; returns how many were not."""
    with catalog.write() as conn:
        if ids is not None:
            wanted = set(ids)
            known = select(notifications.c.id).where(notifications.c.id.in_(wanted))
            missing = wanted - {row.id for row in conn.execute(known)}
            if missing:
                raise UsageError(f"no notification {sorted(missing)[0]!r}")
        mark = update(notifications).where(notifications.c.read_at.is_(None))
        if ids is not None:
            mark = mark.where(notifications.c.id.in_(ids))
        done = conn.execute(mark.values(read_at=utc_now()))
    return int(done.rowcount or 0)


Placed = tuple[tuple[dt.datetime, str], dict[str, Any]]


def _count_unread(conn: Connection) -> int:
    return int(
        conn.execute(
            select(func.count())
            .select_from(notifications)
            .join(projects, projects.c.id == notifications.c.project_id)
            .where(notifications.c.read_at.is_(None))
        ).scalar_one()
    )


def _select() -> Any:
    shown = captures.c.id.label("shown_capture")
    return (
        select(notifications, projects.c.name, projects.c.title, projects.c.collection_id, shown)
        # a project in the trash has nothing to tell
        .join(projects, projects.c.id == notifications.c.project_id)
        .outerjoin(captures, captures.c.id == notifications.c.capture_id)
        .order_by(desc(notifications.c.created_at), desc(notifications.c.id))
    )


def _told(
    conn: Connection, unread: bool, project_id: str | None, after: tuple[dt.datetime, str] | None
) -> Iterator[Placed]:
    query = _select()
    if unread:
        query = query.where(notifications.c.read_at.is_(None))
    if project_id is not None:
        query = query.where(notifications.c.project_id == project_id)
    if after is not None:
        query = query.where(_older(notifications.c.created_at, notifications.c.id, after))
    for row in conn.execute(query):
        yield (row.created_at, row.id), _item(row)


def _untold(
    conn: Connection, project_id: str | None, after: tuple[dt.datetime, str] | None
) -> Iterator[Placed]:
    """The captures that found a change nobody was told of. The first capture of a project has
    nothing to compare with."""
    earlier = captures.alias("earlier")
    at = func.coalesce(captures.c.finished_at, captures.c.started_at)
    query = (
        select(captures, at.label("at"), projects.c.name, projects.c.title)
        .add_columns(projects.c.collection_id)
        .join(projects, projects.c.id == captures.c.project_id)
        .where(
            at.is_not(None),
            exists().where(
                earlier.c.project_id == captures.c.project_id,
                _made_before(earlier, captures.c.started_at, captures.c.id),
            ),
            ~exists().where(
                notifications.c.capture_id == captures.c.id, notifications.c.kind == CHANGES
            ),
        )
        .order_by(desc(at), desc(captures.c.id))
    )
    if project_id is not None:
        query = query.where(captures.c.project_id == project_id)
    if after is not None:
        query = query.where(_older(at, captures.c.id, after))
    for row in conn.execute(query):
        if row.changes_json and any(row.changes_json.values()):
            yield (
                (row.at, row.id),
                {
                    **_about(row, row.project_id),
                    "kind": CHANGES,
                    "at": _iso(row.at),
                    "since": _iso(row.at),
                    "capture_id": row.id,
                    "changes": row.changes_json,
                    "job_id": row.job_id,
                },
            )


def _item(row: Row[Any]) -> dict[str, Any]:
    counts = dict(row.counts_json) if row.counts_json else None
    return {
        **_about(row, row.project_id),
        "notification_id": row.id,
        "kind": row.kind,
        "at": _iso(row.created_at),
        "since": _iso(row.since),
        "read": row.read_at is not None,
        # a capture that was deleted since has nothing to open
        "capture_id": row.shown_capture,
        "counted": None if counts is None else counts.pop("counted", None),
        "changes": counts,
        "job_id": row.job_id,
        "state": row.state,
        "message": row.message,
        "times": row.times,
    }


def _about(row: Row[Any], project_id: str) -> dict[str, Any]:
    return {
        "notification_id": None,
        "kind": None,
        "at": None,
        "since": None,
        "read": True,
        "project_id": project_id,
        "project": row.name,
        "collection": row.collection_id,
        "title": row.title or row.name,
        "capture_id": None,
        "before": None,
        "changes": None,
        "counted": None,
        "job_id": None,
        "state": None,
        "message": None,
        "times": 1,
    }


def _capture_before(conn: Connection, item: Mapping[str, Any]) -> str | None:
    """The capture that the one of a notification was compared with."""
    if item["capture_id"] is None:
        return None
    made = conn.execute(
        select(captures.c.started_at).where(captures.c.id == item["capture_id"])
    ).scalar_one()
    rows = conn.execute(
        select(captures.c.id, captures.c.changes_json)
        .where(
            captures.c.project_id == item["project_id"],
            _made_before(captures, made, item["capture_id"]),
        )
        .order_by(desc(captures.c.started_at), desc(captures.c.id))
    )
    # a damaged one takes no part in the comparison and has no counts
    return next((str(row.id) for row in rows if row.changes_json is not None), None)


def _made_before(table: Any, started_at: Any, capture_id: Any) -> Any:
    """The captures before one, in the order of the history: ids grow within a second."""
    return or_(
        table.c.started_at < started_at,
        and_(table.c.started_at == started_at, table.c.id < capture_id),
    )


def _older(at: Any, name: Any, after: tuple[dt.datetime, str]) -> Any:
    when, item_id = after
    return or_(at < when, and_(at == when, name < item_id))


def _read_cursor(cursor: str) -> tuple[dt.datetime, str]:
    when, _, item_id = cursor.partition("|")
    try:
        moment = dt.datetime.fromisoformat(when)
        if moment.tzinfo is not None and item_id:
            return moment, item_id
    except ValueError:
        pass
    raise UsageError(f"invalid cursor {cursor!r}")


def _iso(value: dt.datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


__all__ = [
    "CHANGES",
    "DAMAGED",
    "FAILED",
    "QUIET",
    "Found",
    "count_unread",
    "notices_state",
    "notifications_of",
    "page_notifications",
    "read_notifications",
    "seen",
    "tell_changes",
    "tell_damage",
    "tell_ended",
    "tell_failure",
]
