"""What did not change since the captures before (FR-VER-02, ADR-0049).

A strategy that lists files compares what the list says of a file now with what it said of the
version that an earlier capture has. When both are the same, an incremental capture does not
ask for the file again: it has a line ``same`` (:func:`.listed.same`) with the capture that has
the content.

What is compared is the *mark* of a file, made by the strategy: everything the list says that
tells one version from another, such as the ETag and the size. The name and the path are in it
too, so a file that was moved is saved again and never shown under its old name. A strategy
makes the mark of an earlier version from its entity, and ``None`` when that version proves
nothing, for example when the file changed while it was downloaded.

:class:`Unchanged` keeps the marks in the work folder of the capture, so a resumed capture has
them at once and a storage with a million files does not fill the memory.
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from collections.abc import Callable
from types import TracebackType
from typing import Any

from maruvan_core.checked import masked_id
from maruvan_core.context import JobContext

DATABASE = "earlier.sqlite"

MarkOf = Callable[[dict[str, Any]], Any]
"""The mark of the version that an entity is, as JSON has it, or ``None``."""


class Unchanged:
    """The versions of files that an incremental capture may refer to. In a full capture there
    are none."""

    def __init__(self, ctx: JobContext, mark_of: MarkOf) -> None:
        self._db: sqlite3.Connection | None = None
        self._events = ctx.events
        if ctx.previous.incremental:
            path = ctx.require_package().tmp / DATABASE
            self._db = sqlite3.connect(path, isolation_level=None)
            try:
                self._load(self._db, ctx, mark_of)
            except BaseException:
                self.close()
                raise

    def __enter__(self) -> Unchanged:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    def _load(self, db: sqlite3.Connection, ctx: JobContext, mark_of: MarkOf) -> None:
        if db.execute("PRAGMA user_version").fetchone()[0]:
            return  # a resumed capture
        db.execute("PRAGMA synchronous = OFF")
        db.execute("BEGIN")  # a run that is killed meanwhile leaves nothing
        db.execute(
            "CREATE TABLE versions (native_id TEXT PRIMARY KEY, capture TEXT NOT NULL, "
            "entity TEXT, mark TEXT) WITHOUT ROWID"
        )
        count = 0
        try:
            for capture, entity, whole in ctx.previous.saved(("file",)):
                mark = mark_of(entity) if whole else None
                # the newest version is the one to compare with, whatever came before it
                db.execute(
                    "INSERT OR IGNORE INTO versions VALUES (?, ?, ?, ?)",
                    (
                        *(_key(str(entity.get("native_id"))), capture, entity.get("id")),
                        None if mark is None else _text(mark),
                    ),
                )
                if not whole and entity.get("parent_id"):
                    # a document is whole with all its forms
                    db.execute(
                        "UPDATE versions SET mark = NULL WHERE capture = ? AND entity = ?",
                        (capture, entity["parent_id"]),
                    )
                count += 1
        except (EOFError, OSError, ValueError, zlib.error) as exc:
            # what was read is right; a version that is not known is saved again
            self._events.warning(f"an earlier capture cannot be read to its end: {exc}")
        db.execute("PRAGMA user_version = 1")
        db.execute("COMMIT")
        self._events.emit(
            "log", level="debug", message=f"{count} versions of files in the captures before"
        )

    def capture_of(self, native_id: str, mark: Any) -> str | None:
        """The id of the capture that has this very version, if there is one."""
        if self._db is None or mark is None:
            return None
        row = self._db.execute(
            "SELECT capture FROM versions WHERE native_id = ? AND mark = ?",
            (_key(native_id), _text(mark)),
        ).fetchone()
        return str(row[0]) if row is not None else None


def _key(native_id: str) -> str:
    return masked_id(native_id).encode("utf-8", "replace").decode("utf-8")


def _text(mark: Any) -> str:
    return json.dumps(mark, sort_keys=True)


__all__ = ["MarkOf", "Unchanged"]
