"""A capture that a viewer of the interface has open (ADR-0041 to ADR-0044).

The entities of a capture are one compressed file, which cannot be opened in the middle. A
viewer reads it once into a temporary SQLite file and answers from there, so nothing of it is
held in memory, and nothing is written into the storage or the package.
"""

from __future__ import annotations

import json
import re
import sqlite3
import tempfile
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

from .chain import HELD, chain_of, parent_folder, unchanged_kinds, whole_entities
from .errors import MaruvanError, UsageError
from .export import MANIFEST
from .history import DAMAGED, storable
from .query import Query, parse_query
from .rebuilt import entities_path, rebuilt_info
from .search import matching_entities
from .storage import Storage

Document = dict[str, Any]
KEPT_QUERIES = 20
"""Searches whose results a viewer keeps."""
SHORT = 200
"""Characters of a quote."""
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


class CaptureClosed(Exception):
    """The capture was closed while a request was on its way to it."""


class Tables:
    """A temporary SQLite file that a viewer answers from. Requests come from several threads
    and share one connection: whatever asks the file does it inside :meth:`_reading`."""

    db: sqlite3.Connection

    def __init__(self, path: Path) -> None:
        self._lock = threading.Lock()
        self._closed = False
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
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

    @contextmanager
    def _reading(self) -> Iterator[None]:
        with self._lock:
            if self._closed:
                raise CaptureClosed
            yield


class OpenedCapture(Tables):
    """The temporary file of a viewer, made of the entities of a capture."""

    def __init__(self, capture: Path, storage: Storage) -> None:
        self.capture = capture
        self.storage = storage
        self.root = capture.resolve()
        self.manifest: Document = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
        self.stamp = self.stamp_of(capture)
        """Of what it was made from."""
        self.chain = chain_of(capture)
        self._stamps = [self.stamp_of(one.folder) for one in self.chain.members[1:]]
        self._tmp = tempfile.TemporaryDirectory(prefix="maruvan-view-")
        self.workdir = Path(self._tmp.name)
        super().__init__(self.workdir / "entities.sqlite")

    @staticmethod
    def stamp_of(capture: Path) -> tuple[str, int]:
        """Tells one version of what the viewer shows from another: ``maruvan normalize`` may
        replace the entities."""
        return entities_stamp(capture)

    def is_current(self) -> bool:
        """It shows what the capture says now. One that an incremental capture stands on may
        have been moved to the trash meanwhile, or may have come back."""
        if self.stamp != self.stamp_of(self.capture):
            return False
        before = self.chain.members[1:]
        if [self.stamp_of(one.folder) for one in before] != self._stamps:
            return False
        missing = self.chain.missing
        return missing is None or parent_folder(self.capture.parent, missing) is None

    def close(self) -> None:
        super().close()
        self._tmp.cleanup()

    def _entities(self) -> Iterator[Document]:
        """What the viewer shows: the entities of the capture, and of an incremental one also
        those that captures before it have (:func:`.chain.whole_entities`)."""
        try:
            yield from whole_entities(self.capture)
        except (OSError, *DAMAGED) as exc:
            raise MaruvanError(f"cannot read the entities of {self.capture.name}: {exc}") from None

    def _root_of(self, entity: Document) -> Path | None:
        """The capture that has the content of an entity; ``None`` when it is not here."""
        held = entity.get(HELD)
        if held is None:
            return self.root
        return Path(held["folder"]).resolve() if held["folder"] is not None else None


class SearchedCapture(OpenedCapture):
    """A viewer with a search by words. What the index of the storage finds in the capture is
    kept in the table ``found``."""

    FOUND: ClassVar[str] = "INSERT OR IGNORE INTO found VALUES (?1, ?2)"
    """Keeps the entity ``?2`` for the search ``?1``."""

    def __init__(self, capture: Path, storage: Storage) -> None:
        self._queries: dict[str, int] = {}
        super().__init__(capture, storage)

    def _load(self) -> None:
        self.db.execute(
            "CREATE TABLE found (query INTEGER, item TEXT, PRIMARY KEY (query, item)) WITHOUT ROWID"
        )

    def _find(self, text: str | None) -> Query | None:
        """Keep what the search index finds in this capture. The index is brought up to date
        first, so the first search in a capture may take a while: nobody waits for the lock."""
        if text is None:
            return None
        query = parse_query(text)
        with self._reading():
            if text in self._queries:
                return query
        found = matching_entities(self.storage, self.capture, query)
        with self._reading():
            if text in self._queries:
                return query
            if len(self._queries) >= KEPT_QUERIES:
                oldest = next(iter(self._queries))
                self.db.execute("DELETE FROM found WHERE query = ?", (self._queries.pop(oldest),))
            number = max(self._queries.values(), default=0) + 1
            self.db.execute("BEGIN")
            self.db.executemany(self.FOUND, ((number, entity_id) for entity_id in found))
            self.db.execute("COMMIT")
            self._queries[text] = number
        return query


def object_of(entity: Document) -> list[Document]:
    """The names by which the history of a project knows an entity (:mod:`.history`): none for
    what only the viewer made, such as the folders of an address."""
    native_id = entity.get("native_id")
    if native_id is None:
        return []
    return [{"kind": str(entity.get("kind")), "native_id": storable(str(native_id))}]


def kinds_of(capture: Path) -> dict[str, int]:
    """How many entities of each kind a finished capture has, with those that earlier captures
    have for it: what a viewer is chosen by (FR-VIEW-06). ``maruvan normalize`` may add a kind
    that its manifest does not know."""
    manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
    counts = (rebuilt_info(capture) or {}).get("kinds")
    if counts is None:
        counts = manifest.get("stats", {}).get("entities", {})
    found = Counter({str(kind): count for kind, count in counts.items() if count})
    return dict(found + Counter(unchanged_kinds(manifest)))


def entities_stamp(capture: Path) -> tuple[str, int]:
    """What tells one version of the entities of a capture from another. An incremental capture
    has none when nothing changed at all, and a capture that is gone has none either."""
    source = entities_path(capture)
    try:
        return str(source), source.stat().st_mtime_ns
    except FileNotFoundError:
        return str(source), 0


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


def short_text(text: Any, limit: int = SHORT) -> str | None:
    """The beginning of a text, in one line."""
    shown = " ".join(str(text or "").split())
    return (shown if len(shown) <= limit else shown[:limit].rstrip() + "…") or None


def check_day(day: str | None) -> None:
    """A day that a filter names."""
    if day is not None and not _DAY.fullmatch(day):
        raise UsageError(f"{day!r} is not a day such as 2026-03-01")


def web_address(url: Any) -> str | None:
    """An address that may become a link: a capture can be made by somebody else."""
    if isinstance(url, str) and url.lower().startswith(("http://", "https://")):
        return url
    return None


__all__ = [
    "CaptureClosed",
    "OpenedCapture",
    "SearchedCapture",
    "Tables",
    "check_day",
    "date_text",
    "entities_stamp",
    "kinds_of",
    "moment_of",
    "object_of",
    "short_text",
    "web_address",
]
