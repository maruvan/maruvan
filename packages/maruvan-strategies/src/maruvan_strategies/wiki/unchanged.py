"""What did not change in a wiki since the captures before (FR-VER-02, ADR-0049, item 10).

An incremental capture asks every page only for what tells its version: the number of the last
revision, the time of the last edit, or the current text where a wiki has neither. The page as
it would be if nothing had changed is compared with the page that an earlier capture has. When
both are the same, its history is not asked for: the capture has a line ``same``
(:func:`..listed.same`) with the capture that has the content. A page that did change is saved
with all its history, as a full capture saves it.

A file is compared by what the list of the wiki says of it. A wiki whose list has no dates and no
checksums (DokuWiki) is asked for the file by the version that the earlier capture has, and one
that sends it again costs the traffic, but the content is not saved twice.

The earlier versions are in the state of the capture (``.tmp/wiki.sqlite``), so a resumed
capture has them at once and a large wiki does not fill the memory.
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from collections.abc import Callable, Collection
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from maruvan_core.context import JobContext
from maruvan_core.export import MANIFEST

from .entities import file_fields, page_fields

LOADED = "earlier_loaded"
TRUNCATED = "truncated"
"""``history`` of a page: some of its versions were left out."""
_PAGE = ("url", "author", "created_at", "edited_at", "title", "lang", "extra", "content_hash")
_ABOUT = ("title", "url", "created_at", "edited_at")
"""What a line says of an object, as its entity has it."""
_REVISIONS = "data/wiki/revisions.jsonl.gz"
_FILES = "data/wiki/files.jsonl"
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS earlier (kind TEXT, key TEXT, capture TEXT NOT NULL, fields TEXT,"
    " PRIMARY KEY (kind, key)) WITHOUT ROWID"
)

SameOptions = Callable[[dict[str, Any]], bool]
"""Whether a capture with these options saved of a page what this one would save."""


@dataclass(frozen=True)
class Earlier:
    """The version of a page or a file that an earlier capture has."""

    capture: str
    fields: dict[str, Any]
    """Of a page those of its entity, of a file what :func:`_file` says."""

    @property
    def about(self) -> dict[str, Any]:
        """For the line about it."""
        size = self.fields.get("size")
        found = {name: self.fields.get(name) for name in _ABOUT}
        return {**found, "size": size} if isinstance(size, int) else found

    def has_content(self, sha256: str, mime: str | None) -> bool:
        """Whether a file that was downloaded again is this version. What is only in the WARC of
        the earlier capture has no type in its entity."""
        return self.fields["sha256"] == sha256 and self.fields["mime"] in (None, mime)


class EarlierWiki:
    """The versions that an incremental capture may refer to. In a full capture there are none."""

    def __init__(self, db: sqlite3.Connection | None = None) -> None:
        self._db = db

    @property
    def known(self) -> bool:
        return self._db is not None

    def page(self, key: str) -> Earlier | None:
        return self._find("page", key)

    def file(self, row: dict[str, Any]) -> Earlier | None:
        """The earlier version of a file, when the list says of it what it said then: ``row`` is
        its line for ``files.jsonl`` before it is downloaded."""
        found = self._find("file", str(row["key"]))
        if found is None:
            return None
        now = _json(_file(file_fields(row)))
        if any(now[name] != found.fields[name] for name in ("listed", "created_at")):
            return None
        # a file that is only in the WARC has no checksum of the wiki in its entity
        known = found.fields["checksums"]
        same = row.get("timestamp") if known is None else known == (row["source_checksums"] or {})
        return found if same or not tells_version(row) else None

    def _find(self, kind: str, key: str) -> Earlier | None:
        if self._db is None:
            return None
        row = self._db.execute(
            "SELECT capture, fields FROM earlier WHERE kind = ? AND key = ? AND fields IS NOT NULL",
            (kind, key),
        ).fetchone()
        return Earlier(str(row[0]), json.loads(row[1])) if row is not None else None


def tells_version(row: dict[str, Any]) -> bool:
    """Whether the list of a wiki tells one version of a file from another."""
    return bool(row.get("timestamp") or row.get("source_checksums"))


def is_same_page(
    earlier: Earlier,
    row: dict[str, Any],
    latest: dict[str, Any] | None,
    lang: str | None,
    unknown: Collection[str],
) -> bool:
    """Whether a page is still the version that an earlier capture has. ``row`` is its line for
    ``pages.jsonl`` and ``latest`` its current revision. What is ``unknown`` of the row, because
    the wiki was not asked for it, is taken as it was; so is the text when there is no
    ``latest``: then the row itself has to tell the version."""
    fields = earlier.fields
    extra = fields.get("extra") or {}
    was = {name: fields[name] if name in _ABOUT else extra.get(name) for name in unknown}
    made = page_fields({**row, **was}, latest or {}, lambda row, content: None)
    made["lang"] = lang
    if latest is None:
        made.update(author=fields.get("author"), content_hash=fields.get("content_hash"))
    return bool(_json({name: made[name] for name in _PAGE}) == fields)


def load(path: Path, ctx: JobContext, same_options: SameOptions, limited: bool) -> int:
    """Note in the state at ``path`` what the captures before have. It runs in a thread with a
    connection of its own. How many versions there are.

    A history may be cut only when the project has a limit (``limited``); else a version could not
    be read then, and the page is saved again."""
    pages_of = {one.capture_id for one in ctx.previous.chain if _usable(one.folder, same_options)}
    count = 0
    with closing(sqlite3.connect(path, isolation_level=None, timeout=60)) as db:
        db.execute("BEGIN")  # a run that is killed meanwhile leaves nothing
        db.execute(_SCHEMA)
        try:
            for capture, entity, whole in ctx.previous.saved(("page", "file")):
                kind = str(entity.get("kind"))
                fields = None
                if kind == "file":
                    fields = _file(entity) if whole else None
                elif capture in pages_of:
                    cut = (entity.get("extra") or {}).get("history") == TRUNCATED
                    if limited or not cut:
                        fields = {name: entity.get(name) for name in _PAGE}
                # the newest version is the one to compare with, whatever came before it
                db.execute(
                    "INSERT OR IGNORE INTO earlier (kind, key, capture, fields) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        *(kind, str(entity.get("native_id")), capture),
                        None if fields is None else json.dumps(fields, ensure_ascii=False),
                    ),
                )
                count += 1
            for one in reversed(ctx.previous.chain):
                _take_validators(db, one.folder / _FILES)
        except (EOFError, OSError, ValueError, zlib.error) as exc:
            # what was read is right; a version that is not known is saved again
            ctx.events.warning(f"an earlier capture cannot be read to its end: {exc}")
        db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES (?, 'true')", (LOADED,))
        db.execute("COMMIT")
    return count


def _take_validators(db: sqlite3.Connection, files: Path) -> None:
    """A capture that was sent the same file with another date has a line that tells it."""
    with files.open(encoding="utf-8") as lines:
        for line in lines:
            row = json.loads(line)
            if row.get("status") == "same" and row.get("validators"):
                db.execute(
                    "UPDATE earlier SET fields = json_set(fields, '$.validators', json(?)) "
                    "WHERE kind = 'file' AND key = ? AND capture = ? AND fields IS NOT NULL",
                    (json.dumps(row["validators"]), str(row["key"]), row.get("capture")),
                )


def _usable(capture: Path, same_options: SameOptions) -> bool:
    """Whether the pages of a capture are those that this one would save."""
    try:
        manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
        options = manifest["strategy"].get("options") or {}
    except (OSError, ValueError, KeyError, AttributeError):
        return False
    return (capture / _REVISIONS).is_file() and same_options(options)


def _file(entity: dict[str, Any]) -> dict[str, Any]:
    """What is known of a file: what the list says of it, and what was saved."""
    extra, file = entity.get("extra") or {}, entity.get("file") or {}
    listed = {
        "title": entity.get("title"),
        "author": entity.get("author"),
        **{name: extra.get(name) for name in ("listed_size", "listed_mime", "extra")},
    }
    return {
        "listed": listed,
        "checksums": (file.get("source_checksums") or {}) if file else None,
        **{name: entity.get(name) for name in ("title", "url", "created_at")},
        **{name: file.get(name) for name in ("size", "mime")},
        "sha256": str(entity.get("content_hash")).removeprefix("sha256:"),
        "validators": extra.get("validators") or {},
    }


def _json(value: Any) -> Any:
    """As it is after it was written and read."""
    return json.loads(json.dumps(value, ensure_ascii=False))


__all__ = [
    "LOADED",
    "TRUNCATED",
    "Earlier",
    "EarlierWiki",
    "SameOptions",
    "is_same_page",
    "load",
    "tells_version",
]
