"""Files of SQLite that several processes make at the same time."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from maruvan_core.catalog.db import Catalog
from maruvan_core.search import SearchIndex
from maruvan_core.storage import Storage
from maruvan_core.wal import use_wal


@pytest.mark.parametrize(
    "make",
    [
        pytest.param(lambda root: SearchIndex(Storage(root)).close(), id="search index"),
        pytest.param(lambda root: Catalog.open(root).close(), id="catalog"),
    ],
)
def test_a_new_file_is_made_by_several_at_once(
    tmp_path: Path, make: Callable[[Path], None]
) -> None:
    """SQLite refuses the change to WAL at once, without waiting for the other one."""
    refused: list[Exception] = []
    for number in range(40):
        root, start = tmp_path / str(number), threading.Barrier(4)
        root.mkdir()

        def one(root: Path = root, start: threading.Barrier = start) -> None:
            start.wait()
            try:
                make(root)
            except Exception as exc:
                refused.append(exc)

        makers = [threading.Thread(target=one) for _ in range(4)]
        for maker in makers:
            maker.start()
        for maker in makers:
            maker.join()
    assert refused == []


def test_a_file_that_stays_locked_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    with sqlite3.connect(path) as other:
        other.execute("CREATE TABLE a (b)")
    other.execute("BEGIN IMMEDIATE")
    db = sqlite3.connect(path, timeout=0)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        use_wal(db, 0.1)
    other.execute("ROLLBACK")
    use_wal(db, 0.1)
    assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    db.close()
    other.close()
