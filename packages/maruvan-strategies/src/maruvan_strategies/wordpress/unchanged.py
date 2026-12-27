"""What did not change on a WordPress site since the captures before (FR-VER-02, ADR-0049, item 10).

``wparc dump`` reads the lists of the site as a whole in every capture, also in an incremental
one: only a whole list tells what was deleted, and a comment, an author or a category has no date
of its last change to ask by. The lists stay in the package as they came. What an incremental
capture saves is the media files, which are most of the traffic and of the space, and a second
copy of the entities:

- A record whose entity would be the one that the last capture of it has gets a line ``same``
  (:func:`..listed.same`) and no entity. Everything in the entity counts, so a post is saved again
  when its author got another name or a picture in its text is not there any more.
- A media file is not downloaded when the list says of it what it said when the file was saved:
  its address, its dates, its size, its title and texts. The rest of the record does not count.
  Plugins write into it: the HTML of Yoast SEO has its version, so an update of the plugin changes
  the record of every file.

A site that puts another file at the same address without touching its record deceives this, and
a full capture finds it.

A record of this capture has an entity or a line, so ``maruvan normalize`` needs nothing else:
:class:`NotedRecords` reads the lines of the package.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Protocol

from maruvan_core.checked import CHECKED, read_checked
from maruvan_core.context import JobContext
from maruvan_core.errors import MaruvanError

from ..listed import same
from .content import media_path

DATABASE = "earlier.sqlite"
Key = tuple[str, str]
"""``kind`` and ``native_id``."""

_OF_THE_CAPTURE = frozenset(
    {"id", "project_id", "raw_ref", "first_seen_capture_id", "last_seen_capture_id"}
    | {"deleted_detected_at"}
)
"""Fields that are others in every capture."""
_LINKS = ("parent_id", "thread_id", "reply_to_id")
_OF_A_FILE = ("title", "text", "created_at", "edited_at")
_DETAILS = ("file", "filesize", "width", "height", "original_image")
"""Parts of ``media_details`` that tell a file, not its smaller copies."""


class UnchangedRecords(Protocol):
    """What a capture leaves to those before it."""

    def file(self, item: dict[str, Any], entity: dict[str, Any]) -> str | None:
        """Where the file of a medium lies in the capture that has it, relative to ``data/``.
        ``item`` is its record and ``entity`` what is made of it without the file."""

    def leaves(self, entity: dict[str, Any], parent: Key | None) -> bool:
        """Whether the entity is left to another capture."""


def mark_of(entity: dict[str, Any]) -> str:
    """The same for two entities that a reader could not tell apart. The ids that name other
    entities are others in every capture: only whether there is one counts, because the number
    of the record is there too."""
    if entity.get("kind") == "media":
        return _digest(_file_mark(entity))
    found = {name: value for name, value in entity.items() if name not in _OF_THE_CAPTURE}
    found |= {name: found.get(name) is not None for name in _LINKS}
    found["author"] = _author(entity)
    found["attachments"] = [
        {**one, "entity_id": True} for one in entity.get("attachments") or [] if one
    ]
    return _digest(found)


def _file_mark(entity: dict[str, Any]) -> list[Any]:
    extra = entity.get("extra") or {}
    details = extra.get("media_details")
    details = details if isinstance(details, dict) else {}
    return [
        *(entity.get(name) for name in _OF_A_FILE),
        *(entity.get("url"), extra.get("mime_type")),
        (entity.get("author") or {}).get("native_id"),
        *(details.get(name) for name in _DETAILS),
    ]


def _author(entity: dict[str, Any]) -> dict[str, Any] | None:
    author = entity.get("author")
    if not author:
        return None
    return {**author, "entity_id": author.get("entity_id") is not None}


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class EarlierRecords:
    """The records that the captures before have, for an incremental capture that runs. They are
    in the work folder of the capture: a resumed one has them at once, and a large site does not
    fill the memory."""

    def __init__(
        self, ctx: JobContext, kinds: tuple[str, ...], wanted: Callable[[dict[str, Any]], bool]
    ) -> None:
        self._wanted = wanted
        self._db = sqlite3.connect(ctx.require_package().tmp / DATABASE, isolation_level=None)
        try:
            self._load(ctx, kinds)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._db.close()

    def _load(self, ctx: JobContext, kinds: tuple[str, ...]) -> None:
        db = self._db
        if db.execute("PRAGMA user_version").fetchone()[0]:
            db.execute("DELETE FROM lines")  # the entities of a resumed capture are made again
            return
        db.execute("PRAGMA synchronous = OFF")
        db.execute("BEGIN")  # a run that is killed meanwhile leaves nothing
        db.execute(
            "CREATE TABLE versions (kind TEXT, native_id TEXT, capture TEXT NOT NULL, mark TEXT, "
            "path TEXT, size INTEGER, author TEXT, PRIMARY KEY (kind, native_id)) WITHOUT ROWID"
        )
        db.execute("CREATE TABLE lines (n INTEGER PRIMARY KEY, line TEXT NOT NULL)")
        count = 0
        try:
            for capture, entity, whole in ctx.previous.saved(kinds):
                file = entity.get("file") or {}
                # the newest version is the one to compare with, whatever came before it
                db.execute(
                    "INSERT OR IGNORE INTO versions VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        *(str(entity.get("kind")), str(entity.get("native_id")), capture),
                        mark_of(entity) if whole or not file else None,
                        *(file.get("path"), file.get("size")),
                        json.dumps(_author(entity)),
                    ),
                )
                count += 1
        except (EOFError, OSError, ValueError, zlib.error) as exc:
            # what was read is right; a record that is not known is saved again
            ctx.events.warning(f"an earlier capture cannot be read to its end: {exc}")
        db.execute("PRAGMA user_version = 1")
        db.execute("COMMIT")
        ctx.events.emit("log", level="debug", message=f"{count} records in the captures before")

    def file(self, item: dict[str, Any], entity: dict[str, Any]) -> str | None:
        url = item.get("source_url")
        rel = media_path(url) if isinstance(url, str) else None
        if rel is None or not self._wanted(item):
            return None
        found = self._db.execute(
            "SELECT 1 FROM versions WHERE kind = 'media' AND native_id = ? AND mark = ? "
            "AND path = ?",
            (entity["native_id"], mark_of(entity), f"data/{rel}"),
        ).fetchone()
        return rel if found is not None else None

    def leaves(self, entity: dict[str, Any], parent: Key | None) -> bool:
        """Also notes the line about the record."""
        kind, native_id, file = entity["kind"], entity["native_id"], entity["file"] or {}
        row = self._db.execute(
            "SELECT capture, size, author FROM versions "
            "WHERE kind = ? AND native_id = ? AND mark = ? AND path IS ?",
            (kind, native_id, mark_of(entity), file.get("path")),
        ).fetchone()
        if row is None:
            return False
        capture, size, before = row
        about = {name: entity[name] for name in ("title", "url", "created_at", "edited_at")}
        author = _author(entity)
        if author != json.loads(before):  # of a medium: somebody was called otherwise
            about["author"] = {name: (author or {}).get(name) for name in ("native_id", "name")}
        line = same(kind, native_id, capture, parent, size=size, **about)
        self._db.execute("INSERT INTO lines (line) VALUES (?)", (json.dumps(line),))
        return True

    def lines(self) -> Iterator[dict[str, Any]]:
        """The lines about what :meth:`leaves` left, after all entities were made."""
        for (line,) in self._db.execute("SELECT line FROM lines ORDER BY n"):
            yield json.loads(line)


class NotedRecords:
    """The records that a finished capture left to those before it, by its own lines."""

    def __init__(self, data: Path) -> None:
        self._db = sqlite3.connect("")  # on the disk when it grows
        self._db.execute(
            "CREATE TABLE same (kind TEXT, native_id TEXT, size INTEGER, "
            "PRIMARY KEY (kind, native_id)) WITHOUT ROWID"
        )
        path = data / CHECKED
        try:
            self._db.executemany(
                "INSERT OR IGNORE INTO same VALUES (?, ?, ?)",
                (
                    (line.kind, line.native_id, line.about.get("size"))
                    for line in (read_checked(path) if path.exists() else ())
                    if line.capture is not None
                ),
            )
        except (EOFError, OSError, ValueError, zlib.error) as exc:
            raise MaruvanError(f"cannot read data/{CHECKED}: {exc}") from None

    def file(self, item: dict[str, Any], entity: dict[str, Any]) -> str | None:
        found = self._db.execute(
            "SELECT 1 FROM same WHERE kind = 'media' AND native_id = ? AND size IS NOT NULL",
            (entity["native_id"],),
        ).fetchone()
        return media_path(item["source_url"]) if found is not None else None

    def leaves(self, entity: dict[str, Any], parent: Key | None) -> bool:
        key = entity["kind"], entity["native_id"]
        row = self._db.execute("SELECT 1 FROM same WHERE kind = ? AND native_id = ?", key)
        return row.fetchone() is not None


__all__ = [
    "EarlierRecords",
    "NotedRecords",
    "UnchangedRecords",
    "mark_of",
]
