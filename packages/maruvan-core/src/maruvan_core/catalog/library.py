"""The library as an interface shows it: pages of projects, the captures of one, collections
(spec section 14). Reads only what the catalog holds, so a list does not open the packages.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Iterable, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import and_, desc, func, or_, select

from ..errors import UsageError
from ..export import capture_dirs
from .db import Catalog
from .index import _project_dirs, _Skip, sync_project
from .jobs import ACTIVE, WAITING
from .schema import captures, integrity_checks, jobs, projects

_AT_ONCE = 500
"""Addresses in one query."""


def add_missing(catalog: Catalog, root: Path) -> int:
    """Bring in the projects and captures that the catalog does not list: those of Maruvan
    0.1 and folders copied by hand. Nothing is taken out: a folder may be away with its
    disk. Returns how many projects were brought in line."""
    with catalog.read() as conn:
        listed = {
            (row.collection_id, row.name): row.id
            for row in conn.execute(
                select(projects.c.collection_id, projects.c.name, projects.c.id)
            )
        }
        paths = set(conn.execute(select(captures.c.package_path)).scalars())
    added = 0
    for project_dir in _project_dirs(root):
        known = (project_dir.parents[1].name, project_dir.name) in listed
        if known and all(
            path.relative_to(root).as_posix() in paths for path in capture_dirs(project_dir)
        ):
            continue
        try:
            sync_project(catalog, root, project_dir)
        except _Skip:
            continue  # not registered by Maruvan: `maruvan reindex` tells about it
        added += 1
    return added


def page_projects(
    catalog: Catalog,
    *,
    limit: int,
    cursor: str | None = None,
    query: str | None = None,
    collection: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Projects, the last captured or changed first, and the cursor of the next page.

    ``query`` looks for words in the title, the name and the URL. Each project has the number
    and size of its captures, the latest of them and its unfinished ``job``."""
    moment = func.coalesce(projects.c.last_capture_at, projects.c.updated_at)
    statement = select(projects, moment.label("moment")).order_by(desc(moment), desc(projects.c.id))
    if collection:
        statement = statement.where(projects.c.collection_id == collection)
    if cursor:
        when, project_id = _read_cursor(cursor)
        statement = statement.where(
            or_(moment < when, and_(moment == when, projects.c.id < project_id))
        )
    words = (query or "").casefold().split()
    if not words:
        statement = statement.limit(limit + 1)
    found: list[Any] = []
    with catalog.read() as conn:
        for row in conn.execute(statement):
            # not LIKE: SQLite ignores the case of ASCII letters only
            text = f"{row.title or ''} {row.name} {row.input_url or ''}".casefold()
            if all(word in text for word in words):
                found.append(row)
                if len(found) > limit:
                    break
        shown = found[:limit]
        ids = [row.id for row in shown]
        made: dict[str, list[Any]] = {}
        for item in conn.execute(
            select(
                captures.c.project_id,
                captures.c.id,
                captures.c.status,
                captures.c.bytes,
                captures.c.finished_at,
            )
            .where(captures.c.project_id.in_(ids))
            .order_by(captures.c.started_at, captures.c.id)
        ):
            made.setdefault(item.project_id, []).append(item)
        open_jobs = {
            job.project_id: {"job_id": job.id, "state": job.state}
            for job in conn.execute(
                select(jobs.c.id, jobs.c.project_id, jobs.c.state)
                .where(jobs.c.project_id.in_(ids), jobs.c.state.in_((*ACTIVE, *WAITING)))
                .order_by(jobs.c.created_at, jobs.c.id)
            )
        }
    items = []
    for row in shown:
        own = made.get(row.id, [])
        latest = own[-1] if own else None
        items.append(
            {
                **_project(row),
                "captures": len(own),
                "bytes": sum(item.bytes or 0 for item in own),
                "latest": None
                if latest is None
                else {
                    "capture_id": latest.id,
                    "status": latest.status,
                    "finished_at": _iso(latest.finished_at),
                },
                "job": open_jobs.get(row.id),
            }
        )
    last = shown[-1] if len(found) > limit else None
    return items, None if last is None else f"{last.moment.isoformat()}|{last.id}"


def find_listed(
    catalog: Catalog, project_id: str | None = None, *, collection: str = "", name: str = ""
) -> dict[str, Any] | None:
    """A project by its id, or by its collection and name, with ``file_path``, the project
    file relative to the storage; None when it is not listed."""
    if project_id is None:
        condition = and_(projects.c.collection_id == collection, projects.c.name == name)
    else:
        condition = projects.c.id == project_id
    with catalog.read() as conn:
        row = conn.execute(select(projects).where(condition)).first()
    return None if row is None else {**_project(row), "file_path": row.file_path}


def projects_at(catalog: Catalog, addresses: Iterable[str]) -> dict[str, dict[str, str]]:
    """The projects that save these addresses, as ``project_id`` and ``title`` by address; the
    oldest when several do. The catalog has no passwords of addresses, so give them masked."""
    wanted = sorted(set(addresses))
    found: dict[str, dict[str, str]] = {}
    with catalog.read() as conn:
        for start in range(0, len(wanted), _AT_ONCE):
            some = wanted[start : start + _AT_ONCE]
            for row in conn.execute(
                select(projects)
                .where(or_(projects.c.input_url.in_(some), projects.c.canonical_url.in_(some)))
                .order_by(projects.c.id)
            ):
                about = {"project_id": row.id, "title": row.title or row.name}
                for address in (row.input_url, row.canonical_url):
                    if address is not None:
                        found.setdefault(address, about)
    return found


def capture_row_of(catalog: Catalog, capture_id: str) -> dict[str, Any] | None:
    """The row of a capture with its last integrity check, or None."""
    rows = _captures(catalog, captures.c.id == capture_id)
    return rows[0] if rows else None


def project_captures(catalog: Catalog, project_id: str) -> list[dict[str, Any]]:
    """The finished captures of a project, the newest first, each with its last integrity
    check (FR-STO-16)."""
    return _captures(catalog, captures.c.project_id == project_id)


def project_states(catalog: Catalog) -> dict[str, dt.datetime]:
    """When each project was written into the catalog last, by any process: another time than
    before means that something of it is different, such as its captures after some went to the
    trash. Compare for equality: a write that took long has an earlier time than others."""
    with catalog.read() as conn:
        rows = conn.execute(select(projects.c.id, projects.c.updated_at))
        return {str(row.id): row.updated_at for row in rows}


def project_titles(catalog: Catalog) -> dict[str, str]:
    """The titles of all projects by their ids."""
    with catalog.read() as conn:
        rows = conn.execute(select(projects.c.id, projects.c.title, projects.c.name))
        return {str(row.id): row.title or row.name for row in rows}


def compared_captures(catalog: Catalog, capture_ids: Collection[str]) -> list[str]:
    """Those of these captures whose differences from the ones before are counted."""
    if not capture_ids:
        return []
    with catalog.read() as conn:
        rows = conn.execute(
            select(captures.c.id, captures.c.changes_json).where(captures.c.id.in_(capture_ids))
        ).all()
    return [row.id for row in rows if row.changes_json is not None]


def open_job_of(catalog: Catalog, project_id: str) -> str | None:
    """The job of a project that waits, runs or needs the user, or None."""
    with catalog.read() as conn:
        row = conn.execute(
            select(jobs.c.id)
            .where(jobs.c.project_id == project_id, jobs.c.state.in_((*ACTIVE, *WAITING)))
            .order_by(desc(jobs.c.created_at), desc(jobs.c.id))
        ).first()
    return None if row is None else str(row.id)


def list_collections(catalog: Catalog) -> list[dict[str, Any]]:
    """Collections that have projects, by name, with the number of projects."""
    with catalog.read() as conn:
        rows = conn.execute(
            select(projects.c.collection_id, func.count().label("projects"))
            .group_by(projects.c.collection_id)
            .order_by(projects.c.collection_id)
        ).all()
    return [{"name": row.collection_id, "projects": row.projects} for row in rows]


def _project(row: Any) -> dict[str, Any]:
    return {
        "project_id": row.id,
        "collection": row.collection_id,
        "name": row.name,
        "title": row.title or row.name,
        "url": row.input_url,
        "resource_type": row.resource_type,
        "strategy": row.strategy_id,
        "last_capture_at": _iso(row.last_capture_at),
    }


def _captures(catalog: Catalog, condition: Any) -> list[dict[str, Any]]:
    checks = integrity_checks
    with catalog.read() as conn:
        rows: Sequence[Any] = conn.execute(
            select(
                captures,
                checks.c.checked_at,
                checks.c.valid,
                checks.c.problems,
                checks.c.problems_json,
            )
            .outerjoin(checks, checks.c.capture_id == captures.c.id)
            .where(condition)
            .order_by(desc(captures.c.started_at), desc(captures.c.id))
        ).all()
    return [
        {
            "capture_id": row.id,
            "project_id": row.project_id,
            "job_id": row.job_id,
            "status": row.status,
            "strategy": row.strategy_id,
            "started_at": _iso(row.started_at),
            "finished_at": _iso(row.finished_at),
            "bytes": row.bytes or 0,
            "stats": row.stats_json or {},
            "coverage": row.coverage_json or {},
            "changes": row.changes_json,
            "mode": row.mode,
            "parent_capture_id": row.parent_capture_id,
            "path": row.package_path,
            "manifest_sha256": row.manifest_sha256,
            "integrity": None
            if row.checked_at is None
            else {
                "checked_at": _iso(row.checked_at),
                "valid": row.valid,
                "problems": row.problems,
                "first_problems": row.problems_json or [],
            },
        }
        for row in rows
    ]


def _read_cursor(cursor: str) -> tuple[dt.datetime, str]:
    when, _, project_id = cursor.partition("|")
    try:
        moment = dt.datetime.fromisoformat(when)
        if moment.tzinfo is not None and project_id:
            return moment, project_id
    except ValueError:
        pass
    raise UsageError(f"invalid cursor {cursor!r}")


def _iso(value: dt.datetime | None) -> str | None:
    return None if value is None else value.strftime("%Y-%m-%dT%H:%M:%SZ")
