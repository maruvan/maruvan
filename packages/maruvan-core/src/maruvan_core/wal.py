"""The write-ahead log of the SQLite files that several processes use."""

from __future__ import annotations

import sqlite3
import time

PAUSE = 0.02


def use_wal(db: sqlite3.Connection, timeout: float) -> None:
    """Change ``db`` to WAL. Processes that make a new file at the same time all change its
    mode, and SQLite refuses some of them at once, without the wait that ``timeout`` of the
    connection asks for: so it is tried again here."""
    until = time.monotonic() + timeout
    while True:
        try:
            db.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as exc:
            busy = getattr(exc, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_BUSY
            if not busy or time.monotonic() >= until:
                raise
            time.sleep(PAUSE)
