"""Per-host request rate shared by every job and process of Maruvan (FR-NET-05, FR-NET-15).

Each strategy waits for the turn of a host before a request, with the interval of
``network.per_host_rps`` (and a ``Crawl-delay``). The turns live in a small SQLite file in
the user cache, ``pacing.sqlite``, so two captures of the same site, from two workers of
the queue, an MCP server and a terminal, do not double the rate: each reservation takes
the next free slot of the host and moves it on by its own interval. A transaction of
SQLite (``BEGIN IMMEDIATE``) makes the reservation atomic across processes.

``MARUVAN_PACING_FILE`` names another file; an empty value keeps the turns in the process,
as when the file cannot be used (a read-only home folder): then Maruvan warns once and
paces each process by itself.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import platformdirs

PACING_ENV = "MARUVAN_PACING_FILE"
PACING_FILE = "pacing.sqlite"
MAX_AHEAD = 3600.0
"""A turn further ahead than this is stale (the clock went back): it is not waited for."""
_FORGET_AFTER = 86400.0


def pacing_path() -> Path | None:
    """The shared file of turns: ``MARUVAN_PACING_FILE``, or ``pacing.sqlite`` in the user
    cache; ``None`` when the variable is set but empty."""
    value = os.environ.get(PACING_ENV)
    if value is not None:
        return Path(value).expanduser() if value.strip() else None
    return platformdirs.user_cache_path("maruvan", appauthor=False) / PACING_FILE


def pace_key(target: str) -> str:
    """``host[:port]`` in lower case, from a URL or a host name."""
    if "://" in target:
        parts = urlsplit(target)
        host = (parts.hostname or "").lower()
        return f"{host}:{parts.port}" if parts.port else host
    return target.lower()


class HostPacer:
    """Turns of requests to each host, shared through ``path`` or kept in this process."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        clock: Callable[[], float] = time.time,
        warn: Callable[[str], None] | None = None,
    ) -> None:
        self.path = path
        self._clock = clock
        self._warn = warn
        self._lock = threading.Lock()
        self._local: dict[str, float] = {}
        self._db: sqlite3.Connection | None = None
        if path is not None:
            try:
                self._db = self._open(path)
            except (OSError, sqlite3.Error) as exc:
                self._fall_back(exc)

    @property
    def shared(self) -> bool:
        """True while the turns go through the shared file."""
        return self._db is not None

    def reserve(self, target: str, interval: float) -> float:
        """Take the next turn of the host of ``target``; return the seconds to wait for it.

        The host is free again ``interval`` seconds after the turn, for every process."""
        if interval <= 0:
            return 0.0
        key = pace_key(target)
        with self._lock:
            now = self._clock()
            if self._db is not None:
                try:
                    return self._reserve_shared(self._db, key, interval, now)
                except sqlite3.Error as exc:
                    self._fall_back(exc)
            ready = self._local.get(key, now)
            slot = max(ready, now)
            self._local[key] = slot + interval
            return slot - now

    async def wait(self, target: str, interval: float) -> None:
        """Wait for the turn of the host of ``target``."""
        if interval <= 0:
            return
        delay = await asyncio.to_thread(self.reserve, target, interval)
        if delay > 0:
            await asyncio.sleep(delay)

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def _open(self, path: Path) -> sqlite3.Connection:
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=10.0, isolation_level=None, check_same_thread=False)
        try:
            # processes that open a new file at once: the change of the journal can be
            # refused without waiting, so it is tried again; the schema is written in a
            # transaction that waits for the others
            for attempt in range(100):
                try:
                    db.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError:
                    if attempt == 99:
                        raise
                    time.sleep(0.05)
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS hosts (host TEXT PRIMARY KEY, next REAL NOT NULL)"
                )
                db.execute("DELETE FROM hosts WHERE next < ?", (self._clock() - _FORGET_AFTER,))
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        except BaseException:
            db.close()
            raise
        return db

    def _reserve_shared(
        self, db: sqlite3.Connection, key: str, interval: float, now: float
    ) -> float:
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT next FROM hosts WHERE host = ?", (key,)).fetchone()
            ready = float(row[0]) if row else now
            if ready > now + MAX_AHEAD:
                ready = now
            slot = max(ready, now)
            db.execute(
                "INSERT INTO hosts (host, next) VALUES (?, ?)"
                " ON CONFLICT(host) DO UPDATE SET next = excluded.next",
                (key, slot + interval),
            )
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        return slot - now

    def _fall_back(self, exc: BaseException) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None
        if self._warn is not None:
            self._warn(
                f"the request rate cannot be shared with other Maruvan processes ({exc}): "
                f"{self.path} cannot be used; this process paces its requests by itself"
            )
