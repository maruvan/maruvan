"""Starting projects at their time: ``maruvan worker``, ``maruvan serve`` and ``maruvan
schedule tick`` (FR-SCH-01…03, FR-VER-08, ADR-0050).

The schedule of a project is in its stored ``project.yaml``, the one that ``maruvan run NAME``
runs. A look (:meth:`Scheduler.tick`) reads the files that changed, compares the schedules with
the clock and puts what is due into the queue, as a job that a worker runs like any other: the
result is that of ``maruvan run``.

* Runs that were missed while nobody looked are made up for by one run (``catch_up``).
* A run that is due outside its window waits for the window, and one whose turn in the queue
  comes too late waits for the next.
* A project that still runs, waits in the queue or is paused skips the run.
* After ``full_after`` incremental captures in a row the next one is full.

A project that came with a package from elsewhere (``maruvan import``) has its schedule paused,
because nobody here asked for its runs: ``maruvan schedule resume`` starts it. So does one that an
agent wrote (``create_project`` of the MCP server), until the user says yes to it. The pause is a
file in the folder of the project, so it holds without the catalog too.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .catalog.db import Catalog, utc_now
from .catalog.notifications import QUIET
from .catalog.schedules import (
    NewJob,
    Progress,
    Step,
    advance,
    drop_job,
    forget_schedules,
    halt,
    late_jobs,
    move_job,
    progress_of,
)
from .chain import FULL, INCREMENTAL, chain_of
from .export import capture_dirs
from .notify import Rules
from .plugin_api import Strategy
from .project import (
    Problem,
    ProjectFileError,
    load_project,
    validate_project,
)
from .schedule import Every, Schedule, set_schedule
from .storage import read_id
from .transfer import change_stored

PROJECT_FILE = "project.yaml"
PAUSE_FILE = ".maruvan-schedule.json"
LOOK_EVERY = 60.0
"""Seconds between two looks at the project files: a new schedule works after this time."""
SETTLED = 5.0
"""Seconds a file has to be left alone before a long-lived process reads it: an editor may be
half done with it, and ``maruvan run`` stores the project a moment before its job starts."""
MISSED = dt.timedelta(hours=1)
"""How late a run may start with ``catch_up: false``."""
_STAMP = re.compile(r"^([0-9]{8}T[0-9]{6}Z)-")


@dataclass(frozen=True)
class Scheduled:
    """A project of the storage that has a schedule."""

    project_id: str
    folder: Path
    title: str
    section: Mapping[str, Any]
    schedule: Schedule | None
    """None when the file has a ``problem``: it does not run then."""
    problem: str | None = None
    tells_failures: bool = True
    """Whether a run that fails is told (``notify.failed``, FR-SCH-04)."""

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def collection(self) -> str:
        return self.folder.parents[1].name


@dataclass(frozen=True)
class Plan:
    """What the clock says about a schedule."""

    after: Progress
    starts: bool = False


class Scheduler:
    """Looks at the schedules of a storage. One object for the life of a process: it knows the
    files it read before."""

    def __init__(self, root: Path, *, zone: dt.tzinfo | None = None, settled: float = 0.0) -> None:
        self.root = root
        self.zone = zone
        self.settled = settled
        self.problems: dict[str, str] = {}
        """Projects that cannot run by their schedule, and why, by ``collection/name``."""
        self._files: dict[Path, tuple[tuple[int, int], Scheduled | None]] = {}
        self._looked: dt.datetime | None = None
        self._wake: dt.datetime | None = None

    def due(self, now: dt.datetime) -> bool:
        """Whether it is time for a look. By the clock of the day: the monotonic one may stand
        still while the computer sleeps."""
        every = dt.timedelta(seconds=LOOK_EVERY)
        if self._looked is None or not self._looked <= now < self._looked + every:
            return True
        return self._wake is not None and now >= self._wake

    def hurry(self) -> None:
        """Look at once: a schedule was changed."""
        self._looked = None

    def tick(self, catalog: Catalog, now: dt.datetime | None = None) -> list[dict[str, Any]]:
        """Queue the runs that are due; returns their jobs."""
        now = now or utc_now()
        # first: after an error of the catalog the next look is not at once
        self._looked, self._wake = now, None
        if not (self.root / "collections").is_dir():
            return []  # nothing yet, or the disk is away
        found = self.scan(now)
        progress = progress_of(catalog)
        gone = progress.keys() - found.keys()
        if gone:
            forget_schedules(catalog, gone)
        steps, wake = [], []
        problems = {}
        for project_id, item in found.items():
            before, problem = progress.get(project_id), item.problem
            if item.schedule is not None:
                try:
                    after, job = self._look(item, before, now)
                except OSError as exc:  # of one project, the others go on
                    problem = str(exc)
                else:
                    if after is not None and after != before:
                        steps.append(Step(before, after, job))
                    if after is not None and after.next_due is not None:
                        due = max(after.next_due, now)
                        wake.append(item.schedule.opening(due, self.zone))
            if problem is not None:
                problems[f"{item.collection}/{item.name}"] = problem
        queued = advance(catalog, steps) if steps else []
        self._move_late(catalog, found, now)
        self._wake, self.problems = min(wake, default=None), problems
        return queued

    def _look(
        self, item: Scheduled, before: Progress | None, now: dt.datetime
    ) -> tuple[Progress | None, NewJob | None]:
        """How far a schedule is now, and the job that it wants."""
        if is_paused(item.folder):
            return None if before is None else replace(before, next_due=None, note=None), None
        plan = decide(item, before, now, self.zone)
        return plan.after, self._job(item, now) if plan.starts else None

    def scan(self, now: dt.datetime) -> dict[str, Scheduled]:
        """The projects with a schedule, by id. Only files that changed are read."""
        seen: dict[Path, tuple[tuple[int, int], Scheduled | None]] = {}
        for path in sorted((self.root / "collections").glob(f"*/projects/*/{PROJECT_FILE}")):
            known = self._files.get(path)
            try:
                stat = path.stat()
                state = (stat.st_mtime_ns, stat.st_size)
                if known is None or known[0] != state:
                    if 0 <= now.timestamp() - stat.st_mtime < self.settled:
                        if known is not None:
                            seen[path] = known
                        continue
                    known = (state, read_schedule(path))
            except OSError:
                continue  # it went away, or is not readable now
            seen[path] = known
        self._files = seen
        # an id that two folders have, after a copy by hand, runs once
        found = [item for _, item in seen.values() if item is not None]
        return {item.project_id: item for item in reversed(found)}

    def _job(self, item: Scheduled, now: dt.datetime) -> NewJob:
        assert item.schedule is not None
        options: dict[str, Any] = {"target": str((item.folder / PROJECT_FILE).resolve())}
        mode = item.schedule.mode
        if mode == INCREMENTAL and _incremental(item.folder) >= item.schedule.full_after:
            mode = FULL
        if mode is not None:
            options["mode"] = mode
        if not item.tells_failures:
            options[QUIET] = True
        closes = item.schedule.closing(now, self.zone)
        return NewJob(item.name, item.collection, options, closes)

    def _move_late(
        self, catalog: Catalog, found: Mapping[str, Scheduled], now: dt.datetime
    ) -> None:
        for project_id, job_id in late_jobs(catalog, now).items():
            item = found.get(project_id)
            if item is None or item.schedule is None or is_paused(item.folder):
                drop_job(catalog, job_id)
                continue
            opens = item.schedule.opening(now, self.zone)
            move_job(catalog, job_id, opens, item.schedule.closing(opens, self.zone))


def decide(
    item: Scheduled, before: Progress | None, now: dt.datetime, zone: dt.tzinfo | None = None
) -> Plan:
    """What the schedule of a project does at ``now``."""
    schedule = item.schedule
    assert schedule is not None
    if before is None or before.next_due is None or before.timing != schedule.timing:
        due = since = _first(item.folder, schedule, now, zone)
        last_due = None if before is None else before.last_due
        last_job = None if before is None else before.last_job_id
        progress = Progress(item.project_id, schedule.timing, since, due, last_due, last_job)
    else:
        since = before.since
        # no run is further away than the next one counted from now: a clock that was wrong
        # must not stop a schedule for years
        due = min(before.next_due, schedule.next_after(now, since, zone))
        progress = replace(before, next_due=due)
    if due > now:
        return Plan(progress)
    following = schedule.next_after(now, since, zone)
    if not schedule.catch_up and now - schedule.opening(due, zone) > MISSED:
        note = f"skipped: the run of {_text(due)} was missed"
        return Plan(replace(progress, next_due=following, note=note))
    if not schedule.may_start(now, zone):
        return Plan(progress)
    return Plan(replace(progress, next_due=following, last_due=due), starts=True)


def overview(
    catalog: Catalog | None,
    root: Path,
    now: dt.datetime | None = None,
    zone: dt.tzinfo | None = None,
) -> list[dict[str, Any]]:
    """The schedules of a storage, the next to run first."""
    now = now or utc_now()
    progress = {} if catalog is None else progress_of(catalog)
    found = Scheduler(root, zone=zone).scan(now)
    items = [about(item, progress.get(key), now, zone) for key, item in found.items()]
    items.sort(key=lambda i: (i["next_run_at"] is None, i["next_run_at"] or "", i["project"]))
    return items


def about(
    item: Scheduled,
    progress: Progress | None,
    now: dt.datetime | None = None,
    zone: dt.tzinfo | None = None,
) -> dict[str, Any]:
    """A schedule as ``maruvan schedule list`` and the interface show it."""
    now = now or utc_now()
    paused, problem, next_run = False, item.problem, None
    try:
        paused = is_paused(item.folder)
        if item.schedule is not None and not paused:
            plan = decide(item, progress, now, zone)
            due = now if plan.starts else plan.after.next_due
            assert due is not None
            next_run = item.schedule.opening(max(due, now), zone)
    except OSError as exc:  # of one project, the others are shown
        problem = str(exc)
    last_run = progress.last_due if progress else None
    return {
        "project_id": item.project_id,
        "project": item.name,
        "collection": item.collection,
        "title": item.title,
        "schedule": dict(item.section),
        "paused": paused,
        "problem": problem,
        "next_run_at": None if next_run is None else _text(next_run),
        "last_run_at": None if last_run is None else _text(last_run),
        "last_job_id": progress.last_job_id if progress else None,
        "note": progress.note if progress else None,
    }


def read_schedule(path: Path) -> Scheduled | None:
    """The schedule of a stored project file; None when it has none."""
    if b"schedule" not in path.read_bytes():
        return None  # most projects: no need to parse them
    folder = path.parent
    try:
        project = load_project(path)
    except ProjectFileError as exc:
        return Scheduled(str(folder), folder, folder.name, {}, None, exc.problems[0].message)
    section, project_id = project.data.get("schedule"), project.data.get("id")
    if not isinstance(section, dict) or not isinstance(project_id, str):
        return None  # without an id it was not registered: `maruvan run` or `project import`
    title = str(project.data.get("title") or folder.name)
    errors = [p for p in validate_project(project) if p.severity == "error"]
    if errors:
        where = f"{errors[0].path}: " if errors[0].path else ""
        return Scheduled(project_id, folder, title, section, None, where + errors[0].message)
    rules = Rules.of(project.data)
    return Scheduled(
        *(project_id, folder, title, section, Schedule.read(section)), tells_failures=rules.failed
    )


def change_schedule(
    folder: Path,
    section: Mapping[str, Any] | None,
    strategies: Mapping[str, type[Strategy]] | None = None,
) -> list[Problem]:
    """Write another ``schedule`` into the stored file of a project, or take it out; returns the
    warnings about it. ``InvalidProject`` when it is wrong, and nothing is written then.

    What the storage knows of the user's own file does not change: when that one runs again and
    differs, the run stops with a conflict, as after an edit by hand (FR-PRJ-15)."""
    return change_stored(folder, lambda text: set_schedule(text, section), "schedule", strategies)


# --- pausing ------------------------------------------------------------------------------


def is_paused(folder: Path) -> bool:
    return (folder / PAUSE_FILE).exists()


def paused_by(folder: Path) -> str | None:
    """Who paused the schedule of a project: ``user``, ``import`` or ``agent``; None when it is
    not paused."""
    try:
        state = json.loads((folder / PAUSE_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return "user"
    return str(state.get("why") or "user") if isinstance(state, dict) else "user"


def pause(folder: Path, why: str = "user") -> None:
    """Stop the schedule of a project until :func:`resume`; its file does not change."""
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"paused_at": _text(utc_now()), "why": why}, indent=2)
    (folder / PAUSE_FILE).write_text(text + "\n", encoding="utf-8")


def resume(folder: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        (folder / PAUSE_FILE).unlink()


def go_on(catalog: Catalog | None, folder: Path) -> None:
    """A schedule that the user sets runs, also when it was paused. The count of one that was
    not paused goes on."""
    if is_paused(folder):
        switch(catalog, folder, paused=False)


def switch(catalog: Catalog | None, folder: Path, *, paused: bool) -> None:
    """Pause the schedule of a project or let it go on, as the user says."""
    (pause if paused else resume)(folder)
    project_id = read_id((folder / PROJECT_FILE).read_text(encoding="utf-8"))
    if catalog is not None and project_id is not None:
        halt(catalog, project_id)


# --- internals ----------------------------------------------------------------------------


def _first(
    folder: Path, schedule: Schedule, now: dt.datetime, zone: dt.tzinfo | None
) -> dt.datetime:
    """When a schedule that is new, changed or resumed is due first: an interval after the last
    capture, and at once without one; by ``cron`` at its next time."""
    if not isinstance(schedule.times, Every):
        return schedule.next_after(now, now, zone)
    last = _last_capture(folder)
    return now if last is None else max(now, schedule.next_after(last, last, zone))


def _last_capture(folder: Path) -> dt.datetime | None:
    for capture in reversed(capture_dirs(folder)):
        stamp = _STAMP.match(capture.name)
        if stamp is not None:
            return dt.datetime.strptime(stamp[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.UTC)
    return None


def _incremental(folder: Path) -> int:
    """How many incremental captures there are since the last full one."""
    captures = capture_dirs(folder)
    if not captures:
        return 0
    return sum(member.incremental for member in chain_of(captures[-1]).members)


def _text(moment: dt.datetime) -> str:
    return moment.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
