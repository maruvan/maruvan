"""Read the queue of a running or interrupted crawl (FR-CLI-11).

A strategy with a crawl queue keeps it in ``.tmp/frontier.sqlite`` of the capture, table
``urls`` with the columns ``url``, ``kind``, ``depth``, ``via``, ``state`` (``queued``,
``active``, ``done``, ``failed``, ``skipped``) and ``reason``. The file exists until the
capture is finished. Reading never changes it.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .errors import UsageError
from .export import MANIFEST, find_project
from .package import RESUME_FILE
from .storage import Storage
from .warc import mask_url

FRONTIER = Path(".tmp") / "frontier.sqlite"
STATES = ("queued", "active", "done", "failed", "skipped")


def is_capture_dir(path: Path) -> bool:
    """A capture folder: unfinished (``.partial``, resume file, crawl queue) or finished
    (manifest). Any other folder, such as ``work/NAME`` with a project file, is not one."""
    return path.is_dir() and (
        path.name.endswith(".partial")
        or any((path / marker).exists() for marker in (FRONTIER, RESUME_FILE, MANIFEST))
    )


def find_crawl(storage: Storage, ref: str, collection: str | None = None) -> Path:
    """The capture folder with a crawl queue: a capture path, or the latest unfinished
    capture of a project."""
    as_path = Path(ref)
    if is_capture_dir(as_path):
        if not (as_path / FRONTIER).exists():
            raise UsageError(f"{as_path} has no crawl queue: it exists until a capture finishes")
        return as_path.resolve()
    try:
        project = find_project(storage, ref, collection)
    except UsageError as exc:
        if as_path.is_dir():
            raise UsageError(
                f"{as_path} has no crawl queue: it is not a capture folder, "
                f"and as a project name: {exc}"
            ) from None
        raise
    captures = project / "captures"
    unfinished = sorted(
        p
        for p in (captures.iterdir() if captures.is_dir() else [])
        if p.is_dir() and p.name.endswith(".partial") and (p / FRONTIER).exists()
    )
    if not unfinished:
        raise UsageError(
            f"project {ref!r} has no running or interrupted crawl: "
            "the queue exists only until a capture finishes"
        )
    return unfinished[-1]


def _group_key(url: str, group_by: str) -> str:
    parts = urlsplit(url)
    if group_by == "host":
        return parts.netloc
    first = next((s for s in parts.path.split("/") if s), "")
    return f"{parts.netloc}/{first}/" if first else f"{parts.netloc}/"


def read_queue(
    capture: Path,
    *,
    status: str | None = None,
    host: str | None = None,
    group_by: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Counts by state, the matching URLs (at most ``limit``) and optional groups."""
    if status is not None and status not in STATES:
        raise UsageError(f"unknown status {status!r}: use {', '.join(STATES)}")
    if group_by not in (None, "host", "prefix"):
        raise UsageError(f"unknown grouping {group_by!r}: use host or prefix")
    db = sqlite3.connect(f"file:{capture / FRONTIER}?mode=ro", uri=True)
    try:
        columns = {row[1] for row in db.execute("PRAGMA table_info(urls)")}
        attempts = "attempts" if "attempts" in columns else "0"
        counts = {state: 0 for state in STATES}
        for state, count in db.execute("SELECT state, COUNT(*) FROM urls GROUP BY state"):
            counts[str(state)] = int(count)
        query = f"SELECT url, state, kind, depth, via, reason, {attempts} FROM urls"
        conditions, params = [], []
        if status:
            conditions.append("state = ?")
            params.append(status)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        rows = db.execute(query + " ORDER BY id", params).fetchall()
    finally:
        db.close()
    if host:
        rows = [row for row in rows if urlsplit(row[0]).netloc.lower() == host.lower()]
    result: dict[str, Any] = {"capture": str(capture), "counts": counts, "matching": len(rows)}
    if group_by:
        groups: dict[str, Counter[str]] = defaultdict(Counter)
        for row in rows:
            groups[_group_key(row[0], group_by)][str(row[1])] += 1
        ordered = sorted(groups.items(), key=lambda item: (-sum(item[1].values()), item[0]))
        result["groups"] = [
            {"key": key, "count": sum(states.values()), "states": dict(states)}
            for key, states in ordered[:limit]
        ]
    else:
        # the queue keeps raw URLs for fetching; output masks secret parameters (FR-REC-02)
        result["items"] = [
            {
                "url": mask_url(url),
                "state": state,
                "kind": kind,
                "depth": depth,
                "via": mask_url(via) if via else via,
                "reason": reason,
                "attempts": int(tries or 0),
            }
            for url, state, kind, depth, via, reason, tries in rows[:limit]
        ]
    return result
