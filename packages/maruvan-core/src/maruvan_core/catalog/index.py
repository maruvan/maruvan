"""Projects and captures in the catalog, derived from the folders of the storage (FR-STO-08).

``maruvan run`` records its project and capture at the end (:func:`record_run`);
``maruvan reindex`` builds both tables again from the folders (:func:`rebuild`). Upserts
are an update, then an insert when nothing was updated: portable SQL (ADR-0008).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from sqlalchemy import Connection, Table, delete, insert, select, update

from ..errors import MaruvanError, UsageError
from ..export import capture_dirs
from ..history import Progress, SyncStats, forget_history, forget_others, open_history
from ..storage import read_id
from ..warc import mask_url
from .db import Catalog, utc_now
from .notifications import Found, tell_changes
from .schema import captures, collections, jobs, projects

MANIFEST = "maruvan.json"
PROJECT_FILE = "project.yaml"


Judge = Callable[[str, str, dict[str, int]], Found | None]
"""Called with a capture, the one before it and its counts: what the project tells of it."""


class _Skip(Exception):
    """A folder that is not a project or capture the catalog can hold."""


def record_run(
    catalog: Catalog,
    root: Path,
    project_dir: Path,
    capture_dir: Path | None,
    *,
    job_id: str | None,
) -> None:
    """Bring the project of a run, and its new capture when there is one, into the catalog."""
    now = utc_now()
    project = project_row(root, project_dir)
    capture = None
    if capture_dir is not None and (capture_dir / MANIFEST).is_file():
        capture = capture_row(root, capture_dir, project["id"])
        capture["job_id"] = job_id
    with catalog.write() as conn:
        _ensure_collection(conn, project["collection_id"], now)
        latest = _latest_capture(project_dir)
        if latest is not None:
            project.update(latest)
        # a project folder made again under the same name holds a new project id
        conn.execute(
            delete(projects).where(
                projects.c.collection_id == project["collection_id"],
                projects.c.name == project["name"],
                projects.c.id != project["id"],
            )
        )
        _upsert(conn, projects, project)
        if capture is not None:
            _upsert(conn, captures, capture)


def sync_project(catalog: Catalog, root: Path, project_dir: Path) -> None:
    """Bring a project and its captures in the catalog in line with its folder after
    captures left it or came back (the trash, FR-STO-09); jobs stay."""
    now = utc_now()
    project = project_row(root, project_dir)
    rows = []
    for capture_dir in capture_dirs(project_dir):
        try:
            rows.append(capture_row(root, capture_dir, project["id"]))
        except _Skip:
            continue
    with catalog.write() as conn:
        _ensure_collection(conn, project["collection_id"], now)
        latest = _latest_capture(project_dir)
        project.update(latest or {"last_capture_at": None})
        _upsert(conn, projects, project)
        present = {row["id"] for row in rows}
        stale = select(captures.c.id).where(captures.c.project_id == project["id"])
        for (capture_id,) in conn.execute(stale).all():
            if capture_id not in present:
                conn.execute(delete(captures).where(captures.c.id == capture_id))
        job_of = {
            capture_id: job_id
            for job_id, capture_id in conn.execute(
                select(jobs.c.id, jobs.c.capture_id).where(jobs.c.capture_id.in_(present))
            )
        }
        for row in rows:
            row["job_id"] = job_of.get(row["id"])
            _upsert(conn, captures, row)


def refresh_project(catalog: Catalog, root: Path, project_dir: Path) -> None:
    """Take the new title, address and strategy of a project whose file was changed; what its
    captures say stays, and they are not read."""
    project = project_row(root, project_dir)
    for name in ("canonical_url", "resource_type", "last_capture_at"):
        del project[name]
    with catalog.write() as conn:
        conn.execute(update(projects).where(projects.c.id == project["id"]).values(**project))


def record_changes(
    catalog: Catalog,
    root: Path,
    project_dir: Path,
    *,
    fresh: bool = False,
    progress: Progress | None = None,
    judge: Judge | None = None,
) -> tuple[dict[str, dict[str, int] | None], SyncStats]:
    """Compare the captures of a project with each other (ADR-0049) and keep the counts of each
    one that the catalog lists. Returns the counts by capture id, the oldest capture first.

    With ``judge``, for a run, the captures that were not compared before are judged for a
    notification (FR-SCH-04), and what is told is written together with their counts: a run that
    was killed in between leaves both to the next one."""
    try:
        project_id = project_row(root, project_dir)["id"]
    except _Skip as exc:
        raise UsageError(f"{project_dir}: {exc}") from None
    if not capture_dirs(project_dir):
        forget_history(root, project_id)
        return {}, SyncStats()
    history, stats = open_history(root, project_dir, fresh=fresh, progress=progress)
    with history:
        changes = history.changes()
    found = [] if judge is None else _judged(catalog, project_id, changes, judge)
    with catalog.write() as conn:
        for one in found:
            tell_changes(conn, project_id, one)
        listed = select(captures.c.id, captures.c.changes_json)
        for capture_id, before in conn.execute(
            listed.where(captures.c.project_id == project_id)
        ).all():
            counts = changes.get(capture_id)
            if counts != before:
                conn.execute(
                    update(captures).where(captures.c.id == capture_id).values(changes_json=counts)
                )
    return changes, stats


def _judged(
    catalog: Catalog, project_id: str, changes: Mapping[str, dict[str, int] | None], judge: Judge
) -> list[Found]:
    """What there is to tell of the captures at the end that have no counts yet. When none has,
    after an update of Maruvan, only the last one is news."""
    with catalog.read() as conn:
        rows = conn.execute(
            select(captures.c.id, captures.c.changes_json).where(
                captures.c.project_id == project_id
            )
        ).all()
    known = {row.id: row.changes_json for row in rows}
    usable = [capture_id for capture_id, counts in changes.items() if counts is not None]
    first = len(usable)
    while first > 0 and usable[first - 1] in known and known[usable[first - 1]] is None:
        first -= 1
    if first == 0:
        first = len(usable) - 1
    found = []
    for at in range(max(first, 1), len(usable)):  # the first capture of a project tells nothing
        counts = changes[usable[at]]
        if counts and any(counts.values()):
            one = judge(usable[at], usable[at - 1], counts)
            if one is not None:
                found.append(one)
    return found


def rebuild_changes(
    catalog: Catalog, root: Path, *, progress: Progress | None = None
) -> dict[str, Any]:
    """Build the history of every project in the catalog again and delete the others."""
    errors: list[dict[str, str]] = []
    compared = 0
    with catalog.read() as conn:
        listed = conn.execute(
            select(projects.c.id, projects.c.file_path).order_by(projects.c.file_path)
        ).all()
    for _, file_path in listed:
        project_dir = (root / file_path).parent
        try:
            _, stats = record_changes(catalog, root, project_dir, fresh=True, progress=progress)
        except MaruvanError as exc:
            errors.append({"path": str(project_dir), "error": str(exc)})
            continue
        errors += [{"path": one["capture"], "error": one["error"]} for one in stats.errors]
        compared += stats.captures - len(stats.errors)
    forget_others(root, (project_id for project_id, _ in listed))
    return {"projects": len(listed), "captures": compared, "errors": errors}


def known_project(
    catalog: Catalog, root: Path, project_dir: Path, capture_id: str | None = None
) -> dict[str, Any]:
    """The row of a project. A project or capture the catalog does not list yet, made by
    Maruvan 0.1 or copied by hand, is brought into it first."""
    try:
        project_id = project_row(root, project_dir)["id"]
        for attempt in range(2):
            with catalog.read() as conn:
                row = conn.execute(select(projects).where(projects.c.id == project_id)).first()
                listed = (
                    capture_id is None
                    or conn.execute(
                        select(captures.c.id).where(captures.c.id == capture_id)
                    ).first()
                )
            if row is not None and (listed or attempt):
                return dict(row._asdict())
            sync_project(catalog, root, project_dir)
    except _Skip as exc:
        raise UsageError(f"{project_dir}: {exc}") from None
    raise UsageError(f"{project_dir} cannot be listed in the catalog: run `maruvan reindex`")


def rename_project_jobs(catalog: Catalog, project_id: str, name: str) -> None:
    """Jobs of a renamed project carry its new name, so they are found by it (FR-PRJ-12)."""
    with catalog.write() as conn:
        conn.execute(update(jobs).where(jobs.c.project_id == project_id).values(project_name=name))


def forget_project(catalog: Catalog, project_id: str) -> None:
    """Take a project and its captures out of the catalog (moved to the trash); jobs stay."""
    with catalog.write() as conn:
        conn.execute(delete(captures).where(captures.c.project_id == project_id))
        conn.execute(delete(projects).where(projects.c.id == project_id))


def rebuild(catalog: Catalog, root: Path) -> dict[str, Any]:
    """Build ``projects`` and ``captures`` again from the folders; jobs stay."""
    now = utc_now()
    errors: list[dict[str, str]] = []
    found_projects: list[dict[str, Any]] = []
    found_captures: list[dict[str, Any]] = []
    seen: dict[str, str] = {}
    for project_dir in _project_dirs(root):
        try:
            project = project_row(root, project_dir)
        except _Skip as exc:
            errors.append({"path": str(project_dir), "error": str(exc)})
            continue
        if project["id"] in seen:
            errors.append(
                {
                    "path": str(project_dir),
                    "error": f"project id {project['id']} is also in {seen[project['id']]}",
                }
            )
            continue
        seen[project["id"]] = str(project_dir)
        latest = _latest_capture(project_dir)
        if latest is not None:
            project.update(latest)
        found_projects.append(project)
        for capture_dir in capture_dirs(project_dir):
            try:
                found_captures.append(capture_row(root, capture_dir, project["id"]))
            except _Skip as exc:
                errors.append({"path": str(capture_dir), "error": str(exc)})
    by_id: dict[str, dict[str, Any]] = {}
    for capture in found_captures:
        if capture["id"] in by_id:
            errors.append(
                {
                    "path": str(root / capture["package_path"]),
                    "error": f"capture id {capture['id']} is also in "
                    f"{root / by_id[capture['id']]['package_path']}",
                }
            )
            continue
        by_id[capture["id"]] = capture
    with catalog.write() as conn:
        job_of = {
            capture_id: job_id
            for job_id, capture_id in conn.execute(
                select(jobs.c.id, jobs.c.capture_id).where(jobs.c.capture_id.is_not(None))
            )
        }
        conn.execute(delete(captures))
        conn.execute(delete(projects))
        conn.execute(delete(collections))
        for slug in sorted({p["collection_id"] for p in found_projects}):
            conn.execute(insert(collections).values(id=slug, slug=slug, created_at=now))
        for project in found_projects:
            conn.execute(insert(projects).values(**project))
        for capture in by_id.values():
            capture["job_id"] = job_of.get(capture["id"])
            conn.execute(insert(captures).values(**capture))
    return {
        "path": str(catalog.path),
        "projects": len(found_projects),
        "captures": len(by_id),
        "errors": errors,
    }


def project_row(root: Path, project_dir: Path) -> dict[str, Any]:
    path = project_dir / PROJECT_FILE
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _Skip(f"cannot read {PROJECT_FILE}: {exc}") from None
    project_id = read_id(text)
    if project_id is None:
        raise _Skip(f"{PROJECT_FILE} has no project id: it was not registered by maruvan run")
    try:
        loaded = YAML(typ="safe", pure=True).load(text)
    except Exception:  # any YAML error: the project is still listed by its folder
        loaded = None
    data: dict[str, Any] = loaded if isinstance(loaded, dict) else {}
    target: dict[str, Any] = data["target"] if isinstance(data.get("target"), dict) else {}
    strategy: dict[str, Any] = data["strategy"] if isinstance(data.get("strategy"), dict) else {}
    source = target.get("url") or target.get("path")
    return {
        "id": project_id,
        "collection_id": project_dir.parents[1].name,
        "name": project_dir.name,
        "title": str(data["title"]) if data.get("title") else None,
        "input_url": mask_url(str(source)) if source else None,
        "canonical_url": None,
        "resource_type": None,
        "strategy_id": str(strategy["id"]) if strategy.get("id") else None,
        "file_path": _relative(root, path),
        "file_sha256": hashlib.sha256(raw).hexdigest(),
        "last_capture_at": None,
        "updated_at": dt.datetime.now(dt.UTC),  # not in whole seconds: see project_states
    }


def capture_row(root: Path, capture_dir: Path, project_id: str) -> dict[str, Any]:
    try:
        raw = (capture_dir / MANIFEST).read_bytes()
        manifest = json.loads(raw)
        strategy = manifest.get("strategy") or {}
        return {
            "id": str(manifest["capture_id"]),
            "project_id": project_id,
            "job_id": None,
            "status": str(manifest["status"]),
            "strategy_id": strategy.get("id"),
            "strategy_version": strategy.get("version"),
            "tool_versions_json": manifest.get("software"),
            "parent_capture_id": manifest.get("parent_capture_id"),
            "mode": manifest.get("mode"),
            "started_at": _time(manifest.get("started_at")),
            "finished_at": _time(manifest.get("finished_at")),
            "stats_json": manifest.get("stats"),
            "coverage_json": manifest.get("coverage"),
            "bytes": sum(int(a.get("bytes") or 0) for a in manifest.get("artifacts") or []),
            "package_path": _relative(root, capture_dir),
            "manifest_sha256": hashlib.sha256(raw).hexdigest(),
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise _Skip(f"cannot read {MANIFEST}: {exc}") from None


def _latest_capture(project_dir: Path) -> dict[str, Any] | None:
    """What the newest capture tells about the project: URL, type, when."""
    for capture_dir in reversed(capture_dirs(project_dir)):
        try:
            manifest = json.loads((capture_dir / MANIFEST).read_bytes())
            project = manifest.get("project") or {}
            return {
                "canonical_url": project.get("canonical_url"),
                "resource_type": project.get("resource_type"),
                "last_capture_at": _time(manifest.get("finished_at")),
            }
        except (OSError, ValueError, AttributeError):
            continue
    return None


def _project_dirs(root: Path) -> Iterator[Path]:
    for path in sorted((root / "collections").glob(f"*/projects/*/{PROJECT_FILE}")):
        yield path.parent


def _ensure_collection(conn: Connection, slug: str, now: dt.datetime) -> None:
    if conn.execute(select(collections.c.id).where(collections.c.id == slug)).first() is None:
        conn.execute(insert(collections).values(id=slug, slug=slug, created_at=now))


def _upsert(conn: Connection, table: Table, row: dict[str, Any]) -> None:
    values = {k: v for k, v in row.items() if k != "id"}
    result = conn.execute(update(table).where(table.c.id == row["id"]).values(**values))
    if result.rowcount == 0:
        conn.execute(insert(table).values(**row))


def _relative(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _time(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
