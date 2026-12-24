"""A capture that a viewer of the interface has open (ADR-0041, ADR-0042).

The entities of a capture are one compressed file, which cannot be opened in the middle. A
viewer reads it once into a temporary SQLite file and answers from there, so nothing of it is
held in memory, and nothing is written into the storage or the package.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from .export import MANIFEST
from .rebuilt import entities_path
from .storage import Storage

Document = dict[str, Any]


class CaptureClosed(Exception):
    """The capture was closed while a request was on its way to it."""


class OpenedCapture:
    """The temporary file of a viewer. Safe to use from several threads: whatever asks the
    file does it inside :meth:`_reading`."""

    def __init__(self, capture: Path, storage: Storage) -> None:
        self.capture = capture
        self.storage = storage
        self.root = capture.resolve()
        self.manifest: Document = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
        self.stamp = entities_stamp(capture)
        """Of the entities it was made from: ``maruvan normalize`` may replace them."""
        self._lock = threading.Lock()
        self._closed = False
        self._tmp = tempfile.TemporaryDirectory(prefix="maruvan-view-")
        self.workdir = Path(self._tmp.name)
        self.db = sqlite3.connect(
            self.workdir / "entities.sqlite", check_same_thread=False, isolation_level=None
        )
        try:
            for pragma in ("journal_mode = OFF", "synchronous = OFF"):
                self.db.execute(f"PRAGMA {pragma}")
            self.db.execute("BEGIN")
            self._load()
            self.db.execute("COMMIT")
            self.db.execute("PRAGMA optimize")
        except BaseException:
            self.close()
            raise

    def _load(self) -> None:
        """Make the tables, in one transaction."""
        raise NotImplementedError

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self.db.close()
            self._tmp.cleanup()

    @contextmanager
    def _reading(self) -> Iterator[None]:
        """Requests come from several threads and share one connection."""
        with self._lock:
            if self._closed:
                raise CaptureClosed
            yield


def kinds_of(capture: Path) -> dict[str, int]:
    """How many entities of each kind a finished capture has: what a viewer is chosen by
    (FR-VIEW-06)."""
    manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
    counts = manifest.get("stats", {}).get("entities", {})
    return {str(kind): count for kind, count in counts.items() if count}


def entities_stamp(capture: Path) -> tuple[str, int]:
    """What tells one version of the entities of a capture from another."""
    source = entities_path(capture)
    return str(source), source.stat().st_mtime_ns


def moment_of(value: Any) -> datetime | None:
    """A time of an entity on the clock of this computer."""
    try:
        return datetime.fromisoformat(str(value)).astimezone() if value else None
    except (ValueError, OverflowError, OSError):
        return None


def date_text(value: Any) -> str | None:
    """A time in the form that a page reads; ``None`` for what is not a time, because a page
    would not open with it."""
    return datetime.fromisoformat(str(value)).isoformat() if moment_of(value) else None


def web_address(url: Any) -> str | None:
    """An address that may become a link: a capture can be made by somebody else."""
    if isinstance(url, str) and url.lower().startswith(("http://", "https://")):
        return url
    return None


__all__ = [
    "CaptureClosed",
    "OpenedCapture",
    "date_text",
    "entities_stamp",
    "kinds_of",
    "moment_of",
    "web_address",
]
