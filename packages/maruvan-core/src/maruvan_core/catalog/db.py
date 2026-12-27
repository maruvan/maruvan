"""Opening the catalog ``<storage>/maruvan.db`` (ADR-0008, ADR-0032).

SQLite in WAL mode through SQLAlchemy 2 Core. Transactions that write start with
``BEGIN IMMEDIATE``, so two processes never deadlock on upgrading a read lock; reads start a
plain ``BEGIN``. A storage that cannot be written keeps its catalog in the user cache, as
the search index does (ADR-0030). The schema is brought to the newest revision on open, and
the first open of a day backs the catalog up (``backup.py``, NFR-REL-02).
"""

from __future__ import annotations

import datetime as dt
import errno
import hashlib
import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import Any

import platformdirs
from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.exc import DatabaseError, DBAPIError, IntegrityError
from sqlalchemy.pool import NullPool

from ..errors import Unavailable, UsageError
from ..wal import use_wal
from .backup import backup_if_due, restore_latest

CATALOG_FILE = "maruvan.db"
CACHE_DIR = "catalog"
BUSY_TIMEOUT = 30.0
"""Seconds to wait for another process that writes the catalog."""
REVISIONS = ("0001", "0002", "0003", "0004", "0005", "0006", "0007", "0008", "0009")
"""Every revision in ``migrations/versions``, oldest first; the last one is the head."""
REFUSED = frozenset({errno.EACCES, errno.EPERM, errno.EROFS})
REFUSED_BY_SQLITE = (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM, sqlite3.SQLITE_CANTOPEN)
DAMAGED_BY_SQLITE = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
_READ = "maruvan_read"

logging.getLogger("alembic").setLevel(logging.WARNING)


class CatalogUnavailable(Unavailable):
    """The catalog cannot be opened or written (exit code 8)."""


class Catalog:
    """The catalog of one storage. Use as a context manager, or call :meth:`close`."""

    def __init__(
        self,
        engine: Engine,
        path: Path,
        *,
        in_cache: bool,
        recovered: Path | None,
        restored_from: Path | None = None,
    ):
        self.engine = engine
        self.path = path
        self.in_cache = in_cache
        self.recovered = recovered
        """Where a damaged catalog was moved when it was found, if it was."""
        self.restored_from = restored_from
        """The backup that took the place of the damaged catalog, if there was a good one."""

    @property
    def recovery_note(self) -> str | None:
        """What to tell the user when this open found the catalog damaged."""
        if self.recovered is None:
            return None
        if self.restored_from is None:
            outcome = "there is no good backup, so the history of jobs and the annotations are lost"
        else:
            outcome = (
                f"it was restored from the backup {self.restored_from}: jobs and annotations "
                "recorded after it are lost, and jobs queued or running in it are now "
                "interrupted"
            )
        return (
            f"the catalog was damaged and was moved to {self.recovered}; {outcome}. Run "
            "maruvan reindex to list projects again"
        )

    @classmethod
    def open(cls, root: Path) -> Catalog:
        """Open, and create or upgrade, the catalog of the storage at ``root``."""
        if not root.is_dir():
            raise UsageError(
                f"no storage at {root}: nothing was captured there; check --storage or "
                "MARUVAN_STORAGE"
            )
        path = root / CATALOG_FILE
        try:
            return cls._open(path, in_cache=False)
        except DBAPIError as exc:
            if _code(exc) not in REFUSED_BY_SQLITE or not _refuses_files(root):
                raise CatalogUnavailable(f"cannot open the catalog {path}: {exc.orig}") from None
        cached = cache_path(root)
        try:
            return cls._open(cached, in_cache=True)
        except DBAPIError as exc:
            raise CatalogUnavailable(
                f"cannot write the catalog to {path} or {cached}: {exc.orig}"
            ) from None

    @classmethod
    def open_existing(cls, root: Path) -> Catalog | None:
        """The catalog of the storage at ``root`` when it has one: for commands that only
        look and must not create it."""
        if (root / CATALOG_FILE).is_file() or (_cache_folder(root) / CATALOG_FILE).is_file():
            return cls.open(root)
        return None

    @classmethod
    def _open(cls, path: Path, *, in_cache: bool) -> Catalog:
        recovered: Path | None = None
        restored: Path | None = None
        engine = _engine(path)
        try:
            try:
                _migrate(engine, path)
            except DBAPIError as exc:
                if _code(exc) not in DAMAGED_BY_SQLITE:
                    raise
                # projects and captures are built again from the folders; the jobs and
                # annotations come from the last backup, or are lost
                engine.dispose()
                recovered = _move_aside(path)
                restored = restore_latest(path, utc_now())
                engine = _engine(path)
                _migrate(engine, path)
        except BaseException:
            engine.dispose()
            raise
        backup_if_due(path, utc_now())
        return cls(engine, path, in_cache=in_cache, recovered=recovered, restored_from=restored)

    def close(self) -> None:
        self.engine.dispose()

    def __enter__(self) -> Catalog:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    @contextmanager
    def write(self) -> Iterator[Connection]:
        """A transaction that writes: ``BEGIN IMMEDIATE``, committed at the end."""
        with self._errors(), self.engine.begin() as conn:
            yield conn

    @contextmanager
    def read(self) -> Iterator[Connection]:
        """A transaction that only reads."""
        with self._errors(), self.engine.connect() as conn:
            conn.execution_options(**{_READ: True})
            with conn.begin():
                yield conn

    @contextmanager
    def _errors(self) -> Iterator[None]:
        """A locked, full or broken database is :class:`CatalogUnavailable`; a broken
        constraint stays an :class:`IntegrityError` for the caller."""
        if not os.path.exists(self.path):
            # its disk was disconnected; SQLite would make an empty catalog in its place
            raise CatalogUnavailable(f"the catalog {self.path} is not there any more")
        try:
            yield
        except IntegrityError:
            raise
        except DatabaseError as exc:
            raise CatalogUnavailable(
                f"the catalog {self.path} cannot be used: {exc.orig}"
            ) from None


def file_state(path: Path) -> tuple[Any, ...]:
    """Size and time of a catalog file and of its write-ahead log: a cheap look whether
    anything was written since the last one."""
    state: list[Any] = []
    for name in (path, path.with_name(path.name + "-wal")):
        try:
            info = name.stat()
            state += [info.st_size, info.st_mtime_ns]
        except OSError:
            state.append(None)
    return tuple(state)


def user_cache_root() -> Path:
    return platformdirs.user_cache_path("maruvan", appauthor=False)


def cache_path(root: Path) -> Path:
    """The catalog of a storage that cannot be written, in the user cache."""
    folder = _cache_folder(root)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CatalogUnavailable(f"cannot make the catalog folder {folder}: {exc}") from None
    return folder / CATALOG_FILE


def _cache_folder(root: Path) -> Path:
    key = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]
    return user_cache_root() / CACHE_DIR / key


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(microsecond=0)


def _engine(path: Path) -> Engine:
    # A connection lives as long as its transaction (FR-STO-14). An open one keeps the disk
    # of the storage from being ejected, and maps the index of the WAL into memory: once the
    # disk is gone, the system kills the process that touches it, even to close it (SIGBUS)
    engine = create_engine(
        f"sqlite:///{path}",
        poolclass=NullPool,
        connect_args={"timeout": BUSY_TIMEOUT, "check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _connect(dbapi_connection: Any, record: Any) -> None:
        # SQLAlchemy, not the driver, starts transactions (and DDL runs inside them)
        dbapi_connection.isolation_level = None
        use_wal(dbapi_connection, BUSY_TIMEOUT)
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA synchronous = NORMAL")
            cursor.execute("PRAGMA foreign_keys = ON")
        finally:
            cursor.close()

    @event.listens_for(engine, "begin")
    def _begin(conn: Connection) -> None:
        conn.exec_driver_sql(
            "BEGIN" if conn.get_execution_options().get(_READ) else "BEGIN IMMEDIATE"
        )

    return engine


def _migrate(engine: Engine, path: Path) -> None:
    """Bring the schema to the head revision, in one transaction. A catalog that is up to
    date is only read: opening it does not wait for a process that writes."""
    with engine.connect() as conn:
        conn.execution_options(**{_READ: True})
        with conn.begin():
            current = _revision(conn)
    _check_revision(current, path)
    if current == REVISIONS[-1]:
        return
    with engine.begin() as conn:
        current = _revision(conn)  # another process may have upgraded it meanwhile
        _check_revision(current, path)
        if current == REVISIONS[-1]:
            return
        from alembic import command
        from alembic.config import Config

        config = Config()
        config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
        config.attributes["connection"] = conn
        command.upgrade(config, REVISIONS[-1])


def _check_revision(current: str | None, path: Path) -> None:
    if current is not None and current not in REVISIONS:
        raise CatalogUnavailable(
            f"the catalog {path} was made by a newer Maruvan (revision {current}); update Maruvan"
        )


def _revision(conn: Connection) -> str | None:
    exists = conn.execute(
        text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'alembic_version'")
    ).first()
    if exists is None:
        return None
    row = conn.execute(text("SELECT version_num FROM alembic_version")).first()
    return None if row is None else str(row[0])


def _move_aside(path: Path) -> Path:
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    target = path.with_name(f"{path.name}.damaged-{stamp}")
    path.replace(target)
    for suffix in ("-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)
    return target


def _code(exc: DBAPIError) -> int:
    return int(getattr(exc.orig, "sqlite_errorcode", 0)) & 0xFF


def _refuses_files(folder: Path) -> bool:
    """Whether ``folder`` refuses a new file: asked only after SQLite could not open the
    catalog there, to tell a read-only storage from a passing error."""
    probe = folder / f".maruvan-write-test-{hashlib.sha256(str(folder).encode()).hexdigest()[:8]}"
    try:
        probe.touch()
    except OSError as exc:
        return exc.errno in REFUSED
    probe.unlink(missing_ok=True)
    return False
