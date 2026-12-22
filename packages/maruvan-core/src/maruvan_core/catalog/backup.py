"""Daily backups of the catalog (NFR-REL-02, ADR-0032).

The jobs and annotations of the catalog are what the folders of the storage do not hold. The
first open of a catalog on each day (UTC) copies it with the backup API of SQLite, while other
processes go on using it, to ``backups/maruvan-YYYYMMDD.db`` beside it; the newest
:data:`KEEP` copies stay. A copy is kept only after it passes an integrity check, so a
catalog that is damaged unnoticed never pushes out the good copies.

A catalog found damaged on open is restored from the newest good copy. Jobs that were
queued or running in that copy become ``interrupted``: they may have run since, and a
worker must not run them a second time.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import logging
import os
import re
import shutil
import sqlite3
from pathlib import Path

from sqlalchemy import create_engine, insert, select, update
from sqlalchemy.exc import SQLAlchemyError

from .schema import job_events, jobs

BACKUPS = "backups"
KEEP = 7
"""How many daily copies stay."""
_NAME = re.compile(r"^maruvan-\d{8}\.db$")
_STALE = 86400.0
"""Seconds after which an unfinished copy was left by a process that was killed."""

log = logging.getLogger(__name__)


def backups_of(path: Path) -> list[Path]:
    """The backups of the catalog at ``path``, oldest first."""
    folder = path.parent / BACKUPS
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if _NAME.match(p.name))


def backup_if_due(path: Path, now: dt.datetime) -> Path | None:
    """Back the catalog up unless that was done today; the new backup, or ``None``.

    A catalog without jobs and annotations is not backed up: ``maruvan reindex`` builds
    the rest again. An error is logged as a warning and never stops the command that
    opened the catalog."""
    target = path.parent / BACKUPS / f"maruvan-{now:%Y%m%d}.db"
    if target.exists():
        return None
    temporary = _temporary(target)
    try:
        with contextlib.closing(sqlite3.connect(path, timeout=10.0)) as source:
            kept = "SELECT 1 FROM jobs UNION ALL SELECT 1 FROM annotations LIMIT 1"
            if source.execute(kept).fetchone() is None:
                return None
            target.parent.mkdir(exist_ok=True)
            with contextlib.closing(sqlite3.connect(temporary)) as copy:
                source.backup(copy)
                # one file on its own, without the -wal and -shm of the original
                copy.execute("PRAGMA journal_mode = DELETE")
        problem = _problem(temporary)
        if problem is not None:
            log.warning(
                "the catalog %s is damaged (%s): it was not backed up, older backups stay in %s",
                path,
                problem,
                target.parent,
            )
            return None
        os.replace(temporary, target)
    except (OSError, sqlite3.Error) as exc:
        log.warning("the catalog %s was not backed up: %s", path, exc)
        return None
    finally:
        _discard(temporary)
    _prune(path, now)
    return target


def restore_latest(path: Path, now: dt.datetime) -> Path | None:
    """Put the newest good backup in the place of the catalog at ``path``, which was moved
    away; the backup used, or ``None`` when there is none."""
    for backup in reversed(backups_of(path)):
        temporary = _temporary(path)
        try:
            shutil.copyfile(backup, temporary)
            if _problem(temporary) is not None:
                continue
            _interrupt_active(temporary, backup, now)
            os.replace(temporary, path)
        except (OSError, sqlite3.Error, SQLAlchemyError) as exc:
            log.warning("the backup %s cannot be restored: %s", backup, exc)
            continue
        finally:
            _discard(temporary)
        return backup
    return None


def _interrupt_active(path: Path, backup: Path, now: dt.datetime) -> None:
    """End the queued and running jobs of a restored copy, before anyone can open it."""
    engine = create_engine(f"sqlite:///{path}")
    try:
        with engine.begin() as conn:
            active = select(jobs.c.id).where(jobs.c.state.in_(("queued", "running")))
            for (job_id,) in conn.execute(active).all():
                conn.execute(
                    update(jobs)
                    .where(jobs.c.id == job_id)
                    .values(
                        state="interrupted",
                        message=f"the catalog was restored from {backup.name}: how this job "
                        "ended is not known",
                        finished_at=now,
                        lease_owner=None,
                        lease_expires_at=None,
                    )
                )
                conn.execute(
                    insert(job_events).values(
                        job_id=job_id, ts=now, type="state", payload_json={"state": "interrupted"}
                    )
                )
    finally:
        engine.dispose()


def _problem(path: Path) -> str | None:
    """What the integrity check of SQLite finds wrong with the file, or ``None``."""
    try:
        with contextlib.closing(sqlite3.connect(path)) as conn:
            row = conn.execute("PRAGMA quick_check(1)").fetchone()
    except sqlite3.DatabaseError as exc:
        return str(exc)
    found = str(row[0]) if row else "no answer"
    return None if found == "ok" else found


def _prune(path: Path, now: dt.datetime) -> None:
    """Keep the newest :data:`KEEP` backups; drop copies that a killed process left."""
    try:
        for old in backups_of(path)[:-KEEP]:
            old.unlink(missing_ok=True)
        for unfinished in (path.parent / BACKUPS).glob("maruvan-*.db.*.tmp"):
            if now.timestamp() - unfinished.stat().st_mtime > _STALE:
                unfinished.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("old backups of the catalog %s were not removed: %s", path, exc)


def _temporary(path: Path) -> Path:
    return path.with_name(f"{path.name}.{os.getpid()}.tmp")


def _discard(temporary: Path) -> None:
    for suffix in ("", "-journal", "-wal", "-shm"):
        with contextlib.suppress(OSError):
            temporary.with_name(temporary.name + suffix).unlink(missing_ok=True)
