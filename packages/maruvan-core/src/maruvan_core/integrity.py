"""Integrity checks on a schedule, and what the user hears about damage (FR-STO-16).

A capture is *due* when neither its end nor its last check (``catalog/checks.py``) is newer
than ``days``. :func:`check_due` checks the due captures, the one that waited longest
first, as a job of kind ``verify``: a check that was stopped goes on with the rest the next
time. ``maruvan verify --due`` runs it, by hand or from cron, and ``maruvan worker`` starts
that command once a day.

Damage stays known until a later check of the capture passes or the capture leaves the
storage; :func:`damage_note` is the line that commands show about it. A storage that
disappears during a check (a disk that was unplugged) is an error, never damage.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .catalog import (
    Catalog,
    CatalogUnavailable,
    JobRecorder,
    damaged_captures,
    last_checks,
    record_check,
)
from .catalog.db import utc_now
from .errors import MaruvanError, Unavailable
from .exitcodes import ExitCode
from .export import MANIFEST
from .ids import CAPTURE_ID
from .storage import Storage
from .verify import VerifyReport, all_captures, verify_capture

MAX_AGE_DAYS = 30
"""Days between two checks of a capture by default: monthly."""
SHOWN = 3
"""Damaged captures named in one line."""


@dataclass
class DueCheck:
    """The outcome of :func:`check_due`; without a job when nothing was due."""

    job_id: str | None = None
    reports: list[VerifyReport] = field(default_factory=list)

    @property
    def damaged(self) -> list[VerifyReport]:
        return [report for report in self.reports if not report.valid]


def due_captures(
    storage: Storage,
    catalog: Catalog,
    *,
    days: float = MAX_AGE_DAYS,
    now: dt.datetime | None = None,
) -> list[Path]:
    """Finished captures that nobody checked for ``days``, the longest waiting first."""
    now = now or utc_now()
    limit = now - dt.timedelta(days=days)
    checks = last_checks(catalog)
    due: list[tuple[dt.datetime, Path]] = []
    for path in all_captures(storage):
        name = CAPTURE_ID.search(path.name)
        check = checks.get(name.group(1)) if name else None
        since = check["checked_at"] if check is not None else _finished_at(path)
        # a time in the future comes from a clock that was wrong: it proves nothing
        if since is None or since <= limit or since > now + dt.timedelta(days=1):
            due.append((since or dt.datetime.min.replace(tzinfo=dt.UTC), path))
    return [path for _, path in sorted(due)]


def check_due(
    storage: Storage,
    catalog: Catalog,
    *,
    days: float = MAX_AGE_DAYS,
    on_cancel: Callable[[], None] | None = None,
    on_report: Callable[[VerifyReport], None] | None = None,
) -> DueCheck:
    """Check the due captures as one ``verify`` job; nothing is recorded when none is due.

    ``KeyboardInterrupt`` ends the job as cancelled and is raised again.
    """
    due = due_captures(storage, catalog, days=days)
    result = DueCheck()
    if not due:
        return result
    recorder = JobRecorder.start(
        catalog,
        kind="verify",
        project_id=None,
        project_name=None,
        collection=None,
        on_cancel=on_cancel,
    )
    result.job_id = recorder.job_id
    done = size = 0
    try:
        for path in due:
            recorder(
                {
                    "event": "progress",
                    "phase": "verify",
                    "done": done,
                    "total": len(due),
                    "bytes": size,
                    "current": path.name,
                }
            )
            report = verify_capture(path)
            done += 1
            if not record_report(catalog, storage.root, report):
                continue  # moved to the trash or renamed meanwhile
            size += report.bytes
            result.reports.append(report)
            if not report.valid:
                recorder({"event": "log", "level": "error", "message": describe_damage(report)})
            if on_report is not None:
                on_report(report)
    except KeyboardInterrupt:
        recorder.finish(
            "cancelled",
            exit_code=130,
            message=f"stopped after {done} of {len(due)} captures; the next check goes on "
            "with the rest",
        )
        raise
    except Exception as exc:
        code = exc.exit_code if isinstance(exc, MaruvanError) else ExitCode.ERROR
        recorder.finish("failed", exit_code=int(code), message=str(exc))
        raise
    bad = result.damaged
    if bad:
        recorder.finish(
            "failed",
            exit_code=int(ExitCode.INVALID),
            message=f"damaged: {len(bad)} of {len(result.reports)} captures checked "
            f"({_names([str(report.capture_id) for report in bad])})",
        )
    else:
        recorder.finish(
            "completed", exit_code=0, message=f"{len(result.reports)} captures checked, no damage"
        )
    return result


def check_now(
    root: Path,
    captures: list[Path],
    *,
    on_report: Callable[[VerifyReport], None] | None = None,
    on_warning: Callable[[str], None] | None = None,
) -> list[VerifyReport]:
    """Check these captures and keep the outcomes in the catalog. A check that the user asked
    for never fails because of the catalog: ``on_warning`` hears that nothing was kept."""
    catalog: Catalog | None = None
    reports: list[VerifyReport] = []

    def not_kept(exc: MaruvanError) -> None:
        if on_warning is not None:
            on_warning(f"the outcome of the check is not kept in the catalog: {exc}")

    try:
        if captures and (root / "collections").is_dir():
            catalog = Catalog.open(root)
    except MaruvanError as exc:
        not_kept(exc)
    try:
        for path in captures:
            report = verify_capture(path)
            if catalog is not None:
                try:
                    record_report(catalog, root, report)
                except CatalogUnavailable as exc:
                    not_kept(exc)
                    catalog.close()
                    catalog = None
            reports.append(report)
            if on_report is not None:
                on_report(report)
    finally:
        if catalog is not None:
            catalog.close()
    return reports


def record_report(catalog: Catalog, root: Path, report: VerifyReport) -> bool:
    """Keep the outcome of a check of a finished capture of the storage; False when it is
    not one, or is not there any more. Raises :class:`Unavailable` when the storage itself
    disappeared: then every file only looks missing."""
    collections = root.resolve() / "collections"
    path = report.path.resolve()
    name = CAPTURE_ID.search(path.name)  # none: interrupted or abandoned
    if name is None or not path.is_relative_to(collections):
        return False
    if not report.valid:
        if not collections.is_dir():
            raise Unavailable(f"the storage {root} disappeared during the check: is it connected?")
        if not path.is_dir():
            return False
    record_check(
        catalog,
        name.group(1),
        path.relative_to(root.resolve()).as_posix(),
        files=report.files,
        size=report.bytes,
        problems=[problem.to_dict() for problem in report.problems],
    )
    return True


def describe_damage(report: VerifyReport) -> str:
    """One line about a damaged capture: where, and its first problem."""
    first = report.problems[0]
    where = f"{first.path}: " if first.path else ""
    more = len(report.problems) - 1
    rest = f" (and {more} more)" if more else ""
    return f"damaged capture {report.path}: {first.kind}: {where}{first.message}{rest}"


def damage_note(catalog: Catalog, root: Path) -> str | None:
    """What to tell the user about captures whose last check found damage, if there are any."""
    bad = damaged_captures(catalog, root)
    if not bad:
        return None
    names = _names([str(item["path"].relative_to(root)) for item in bad])
    count = "1 capture is" if len(bad) == 1 else f"{len(bad)} captures are"
    return (
        f"{count} damaged, an integrity check found: {names}. See what is wrong with "
        "`maruvan verify --damaged`, and run it again after you restored the files from a copy"
    )


def add_integrity(root: Path, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add ``integrity`` to capture summaries: the last check, or None. A storage without a
    catalog gets none, and an unusable catalog is not an error of a listing."""
    checks: dict[str, dict[str, Any]] = {}
    try:
        catalog = Catalog.open_existing(root)
        if catalog is not None:
            with catalog:
                checks = last_checks(catalog)
    except MaruvanError:
        pass
    for item in items:
        check = checks.get(str(item.get("capture_id")))
        item["integrity"] = None
        if check is not None and CAPTURE_ID.search(Path(item["path"]).name):
            item["integrity"] = {
                "checked_at": check["checked_at"].isoformat().replace("+00:00", "Z"),
                "valid": check["valid"],
                "problems": check["problems"],
            }
    return items


def _names(names: list[str]) -> str:
    rest = len(names) - SHOWN
    return ", ".join(names[:SHOWN]) + (f" and {rest} more" if rest > 0 else "")


def _finished_at(path: Path) -> dt.datetime | None:
    """When a capture that was never checked was sealed: its sums were made then."""
    try:
        value = json.loads((path / MANIFEST).read_text(encoding="utf-8")).get("finished_at")
        parsed = dt.datetime.fromisoformat(value)
    except (OSError, ValueError, TypeError, AttributeError):
        return None  # damaged: due now
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
