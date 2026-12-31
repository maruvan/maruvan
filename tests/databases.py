"""A SQLite file that a test reads or changes itself."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path


@contextmanager
def database(path: Path) -> Iterator[sqlite3.Connection]:
    """The changes are kept and the file is closed. ``with sqlite3.connect(...)`` leaves it open,
    and Windows does not rename a folder with an open file, as a finished capture is."""
    with closing(sqlite3.connect(path)) as db, db:
        yield db
