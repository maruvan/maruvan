"""What changed in a project from capture to capture (FR-VER-03…05, FR-VER-07, ADR-0049).

The captures of a project are observations: what was saved, what was looked at
(:mod:`.checked`). This module takes them in the order they were made and finds what is new,
changed, gone or back. The conclusions are in ``<storage>/history/<project_id>.sqlite``, never
in the packages: a capture that is deleted, restored or imported changes them. The file is
derived, so a new capture is added to it, and after any other change it is built again. A
storage that cannot be written keeps it in the user cache.

An object is an entity by its kind and ``native_id``. It has an event in a capture only when
the capture told something new about it:

``new``
    seen for the first time. What a capture only names, saving nothing of it, is not new when
    no capture before it told what it left out: it may have been there all the time (``seen``);
``changed``
    another version of what a reader sees: the title, the text, the attachments, the file;
``gone``
    the source confirmed that it is not there: it answered so, or did not show it in an area
    that the capture checked as a whole;
``returned``
    seen again after it was gone;
``missing``
    not there, but so much else disappeared with it that this may be a broken site: ``gone``
    when another capture does not find it either;
``seen``
    no change: a missing object turned out to be there, or the content of one that was only
    known is saved for the first time.

An incremental capture has only a line for what did not change, and the line names the capture
that has the content. The version is the one of that capture, whatever others say; when it is
not in the storage, nobody knows which version that was, and the event says where it would be.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import batched, groupby
from pathlib import Path
from types import TracebackType
from typing import Any, NamedTuple
from urllib.parse import urlsplit

import platformdirs

from .checked import CHECKED, GONE, LISTING, RANGE, Area, masked_id, read_area, read_checked
from .errors import MaruvanError, UsageError
from .export import MANIFEST, capture_dirs, iter_entities, stored_project
from .ids import CAPTURE_ID, entity_id
from .query import entity_kinds
from .rebuilt import PACKAGE_ENTITIES, entities_path, rebuilt_info, rebuilt_times
from .recorded import place_of
from .storage import read_id
from .wal import use_wal

HISTORY_DIR = "history"
SCHEMA_VERSION = 9
"""Format of the file and of the rules: a file of another version is built again."""
BUSY_TIMEOUT = 60.0
"""Seconds to wait for another process that adds captures to the same history."""
MASS_COUNT = 20
MASS_SHARE = 0.5
"""So many objects, and more than this share of the known ones, do not disappear in one
capture without a second one that confirms it (FR-VER-07)."""

EVENTS = ("new", "changed", "gone", "returned", "missing", "seen")
_NEW, _CHANGED, _GONE, _RETURNED, _MISSING, _SEEN = range(1, len(EVENTS) + 1)
CHANGES = EVENTS[:5]
"""The events that are counted: ``seen`` is not a change."""
THERE, LOST, AWAY = 1, 2, 3
"""States of an object: in the source, missing without a confirmation, gone."""
STATES = {THERE: "there", LOST: "missing", AWAY: "gone"}

FILES = frozenset({"file", "media"})
"""Kinds that are their content."""
NAMED = frozenset({"folder", "taxonomy", "playlist"})
"""Kinds that are their name."""
WITH_ATTACHMENTS = ("page", "post", "message", "comment")
BATCH = 5000

REFUSED = frozenset({errno.EACCES, errno.EPERM, errno.EROFS})
DAMAGED = (EOFError, ValueError, zlib.error)
"""Errors of a package that is damaged. ``gzip.BadGzipFile`` is an ``OSError`` without an
``errno``; other ``OSError`` are of a disk that could not be read now."""

SCHEMA = (
    # one row for every finished capture, seq in the order they were made; view: who looked;
    # maker: whose rules read the entities; reports: it says what it did not save
    """CREATE TABLE captures (
        seq INTEGER PRIMARY KEY,
        folder TEXT NOT NULL UNIQUE,
        stamp INTEGER NOT NULL,
        capture_id TEXT NOT NULL,
        started_at TEXT,
        view INTEGER,
        maker TEXT,
        reports INTEGER NOT NULL DEFAULT 0,
        error TEXT
    )""",
    "CREATE INDEX captures_id ON captures (capture_id)",
    """CREATE TABLE views (
        id INTEGER PRIMARY KEY,
        strategy TEXT NOT NULL,
        access TEXT NOT NULL,
        source TEXT NOT NULL,
        UNIQUE (strategy, access, source)
    )""",
    # first, seen, saved: captures; visible, content, listed, hash: see Revision; chosen: what
    # the project chose of the address when it was seen last, NULL when no capture told; away:
    # the capture that has the version it has now, when that one is not here; sure: the last
    # capture that saved it or found it to be the same; whole: as saved, but for a file only a
    # capture that has its content; proved: the last capture that took over from earlier ones
    # that it is gone
    """CREATE TABLE objects (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        native_id TEXT NOT NULL,
        parent INTEGER,
        state INTEGER NOT NULL,
        first INTEGER NOT NULL,
        seen INTEGER NOT NULL,
        saved INTEGER,
        whole INTEGER,
        view INTEGER,
        chosen TEXT,
        visible BLOB,
        content BLOB,
        listed BLOB,
        hash BLOB,
        away TEXT,
        sure INTEGER,
        proved INTEGER,
        UNIQUE (kind, native_id)
    )""",
    # edited: another version than the one before, also of an object that returned; held: the
    # capture that has the entity, when it is an earlier one; away: the id of the capture that
    # has the version, when that one is not here; found, since: of an object that is gone, the
    # earlier capture that did not find it first, when this one only took that over
    """CREATE TABLE events (
        object INTEGER NOT NULL,
        capture INTEGER NOT NULL,
        what INTEGER NOT NULL,
        edited INTEGER NOT NULL DEFAULT 0,
        revision BLOB,
        entity_id TEXT,
        held INTEGER,
        away TEXT,
        found TEXT,
        since TEXT,
        PRIMARY KEY (object, capture)
    ) WITHOUT ROWID""",
    "CREATE INDEX events_capture ON events (capture, object, what)",
    # the attachments of the last saved version
    """CREATE TABLE attached (
        object INTEGER NOT NULL,
        target INTEGER NOT NULL,
        PRIMARY KEY (object, target)
    ) WITHOUT ROWID""",
)
TABLES = ("captures", "views", "objects", "events", "attached")
WORK = (
    """CREATE TEMP TABLE IF NOT EXISTS rows (
        n INTEGER PRIMARY KEY, kind TEXT, native_id TEXT, entity_id TEXT, parent TEXT,
        visible BLOB, content BLOB, listed BLOB, hash BLOB, revision BLOB
    )""",
    "CREATE TEMP TABLE IF NOT EXISTS links (entity_id TEXT, target TEXT)",
    """CREATE TEMP TABLE IF NOT EXISTS lines (
        kind TEXT, native_id TEXT, gone INTEGER, of_kind TEXT, of_id TEXT, holder TEXT,
        found TEXT, since TEXT,
        PRIMARY KEY (kind, native_id)
    ) WITHOUT ROWID""",
    "CREATE TEMP TABLE IF NOT EXISTS ids (entity_id TEXT PRIMARY KEY, object INTEGER)"
    " WITHOUT ROWID",
    # what this capture says of the objects it has seen
    """CREATE TEMP TABLE IF NOT EXISTS now (
        object INTEGER PRIMARY KEY, saved INTEGER, entity_id TEXT, parent INTEGER,
        visible BLOB, content BLOB, listed BLOB, hash BLOB, revision BLOB,
        held INTEGER, away TEXT
    )""",
    # what did not change: the id of the capture that has it, and its number when it is here
    "CREATE TEMP TABLE IF NOT EXISTS same (object INTEGER PRIMARY KEY, holder TEXT, held INTEGER)",
    """CREATE TEMP TABLE IF NOT EXISTS pairs (
        object INTEGER, target INTEGER, PRIMARY KEY (object, target)
    ) WITHOUT ROWID""",
    "CREATE TEMP TABLE IF NOT EXISTS lost (object INTEGER PRIMARY KEY, found TEXT, since TEXT)",
)
WORK_TABLES = ("rows", "links", "lines", "ids", "now", "same", "pairs", "lost")

Progress = Callable[[dict[str, Any]], None]


class HistoryUnavailable(MaruvanError):
    """The history of a project cannot be read or written now."""


@dataclass(frozen=True)
class Revision:
    """What a reader sees of an entity, in digests that can be compared (FR-VER-03)."""

    visible: bytes
    """The title and the text; of a file or a folder the name."""
    content: bytes | None
    """The bytes of a saved file."""
    listed: bytes | None
    """What the source said of a file that was not saved."""
    hash: bytes
    """``content_hash``: the source the entity was made from."""

    @property
    def digest(self) -> bytes:
        return _digest(self.visible, self.content or self.listed or b"")


def _digest(*parts: bytes) -> bytes:
    return hashlib.sha256(b"\0".join(parts)).digest()[:16]


def _seen(value: Any) -> bytes:
    """A text as a reader has it: spaces and line breaks of the source are not a change."""
    return " ".join(value.split()).encode("utf-8", "replace") if isinstance(value, str) else b""


def revision_of(entity: dict[str, Any]) -> Revision:
    kind = entity.get("kind")
    title = _seen(entity.get("title"))
    of_name = kind in FILES or kind in NAMED
    visible = _digest(title) if of_name else _digest(title, _seen(entity.get("text")))
    source = _digest(str(entity.get("content_hash") or "").encode())
    if kind not in FILES:
        return Revision(visible, None, None, source)
    place = place_of(entity)
    whole = place is not None and place.sha256 and not (entity.get("extra") or {}).get("truncated")
    if place is not None and whole:
        return Revision(visible, _digest(place.sha256.encode()), None, source)
    return Revision(visible, None, source, source)


def edited_fields(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """What a reader sees changed between two entities of one object, by the rules of
    :func:`revision_of`: ``title``, ``text`` and ``content``, the bytes of a file. Attachments
    are named by the ids of their entities, which are others in every capture, so whoever reads
    the captures compares those."""
    kind = after.get("kind")
    old, new = revision_of(before), revision_of(after)
    found = ["title"] if _seen(before.get("title")) != _seen(after.get("title")) else []
    if kind not in FILES | NAMED and _seen(before.get("text")) != _seen(after.get("text")):
        found.append("text")
    # only what both have is compared: a file that was not saved before did not change
    same = old.content == new.content if old.content and new.content else True
    if old.content is None and new.content is None:
        same = old.listed == new.listed
    if not same:
        found.append("content")
    return found


# --- the file ---------------------------------------------------------------------------


def user_cache_root() -> Path:
    return platformdirs.user_cache_path("maruvan", appauthor=False)


def _cache_folder(root: Path) -> Path:
    key = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]
    return user_cache_root() / HISTORY_DIR / key


def history_paths(root: Path, project_id: str) -> tuple[Path, Path]:
    """Where the history of a project belongs, and where it is when the storage refuses it."""
    name = f"{project_id}.sqlite"
    return root / HISTORY_DIR / name, _cache_folder(root) / name


def forget_history(root: Path, project_id: str) -> None:
    """Delete the history of a project that left the storage; it can be made again."""
    for path in history_paths(root, project_id):
        _delete(path)


def forget_others(root: Path, project_ids: Iterable[str]) -> None:
    """Delete the histories of projects that are not in the storage any more."""
    kept = {f"{project_id}.sqlite" for project_id in project_ids}
    for folder in (root / HISTORY_DIR, _cache_folder(root)):
        if folder.is_dir():
            for path in folder.glob("prj_*.sqlite"):
                if path.name not in kept:
                    _delete(path)


def _delete(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


@dataclass
class SyncStats:
    """What bringing a history up to date did."""

    captures: int = 0
    added: int = 0
    rebuilt: bool = False
    errors: list[dict[str, str]] = field(default_factory=list)
    """Captures of the history that are damaged: it goes on without them."""


class History:
    """The history of one project. Use :func:`open_history`, which brings it up to date."""

    def __init__(self, root: Path, project_dir: Path, *, cache: bool = False) -> None:
        try:
            project_id = read_id((project_dir / "project.yaml").read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise UsageError(f"{project_dir}: cannot read project.yaml: {exc}") from None
        if project_id is None:
            raise UsageError(f"{project_dir}: project.yaml has no project id")
        self.root, self.project_dir, self.project_id = root, project_dir, project_id
        self.path = history_paths(root, project_id)[1 if cache else 0]
        # not with parents: nothing is made in the place of a storage that is away (FR-STO-14)
        self.path.parent.mkdir(exist_ok=True, parents=cache)
        try:
            self.db = self._connect()
        except sqlite3.DatabaseError as exc:
            if _code(exc) not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                raise
            _delete(self.path)
            self.db = self._connect()

    def __enter__(self) -> History:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self.db.close()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT, isolation_level=None)
        try:
            use_wal(db, BUSY_TIMEOUT)
            db.execute("PRAGMA synchronous = NORMAL")
            if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                db.execute("BEGIN IMMEDIATE")
                # another process may have made it while this one waited
                if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                    tables = "SELECT name FROM sqlite_master WHERE type = 'table'"
                    for (name,) in db.execute(tables).fetchall():
                        db.execute(f'DROP TABLE "{name}"')
                    for statement in SCHEMA:
                        db.execute(statement)
                    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                db.execute("COMMIT")
            db.execute("SELECT count(*) FROM captures").fetchone()
        except BaseException:
            db.close()
            raise
        return db

    # --- bringing it up to date ------------------------------------------------------------

    def _found(self) -> list[tuple[str, int]]:
        """The finished captures, the oldest first: the folder and when it was written. The
        name of a folder begins with the time the capture started and goes on with its id."""
        rebuilt = rebuilt_times(self.root)  # entities of `maruvan normalize` (ADR-0036)
        found = []
        for capture in capture_dirs(self.project_dir):
            try:
                stamp = (capture / MANIFEST).stat().st_mtime_ns
            except OSError:
                continue  # deleted meanwhile
            name = CAPTURE_ID.search(capture.name)
            found.append((capture.name, rebuilt.get(name.group(1), stamp) if name else stamp))
        return found

    def _known(self) -> list[tuple[str, int]]:
        return self.db.execute("SELECT folder, stamp FROM captures ORDER BY seq").fetchall()

    def sync(self, *, fresh: bool = False, progress: Progress | None = None) -> SyncStats:
        """Add the captures that came after the last one, or build the history again when
        another was added, changed or taken away, or when ``fresh`` asks for it."""
        stats = SyncStats()
        found = self._found()
        if fresh or found != self._known():
            self.db.execute("BEGIN IMMEDIATE")
            try:
                known = self._known()  # another process may have done the work meanwhile
                if fresh or found[: len(known)] != known:
                    for table in TABLES:
                        self.db.execute(f"DELETE FROM {table}")
                    stats.rebuilt, known = bool(known), []
                for statement in WORK:
                    self.db.execute(statement)
                for done, (folder, stamp) in enumerate(found[len(known) :], len(known)):
                    if progress is not None:
                        progress(
                            {
                                "event": "progress",
                                "phase": "history",
                                "done": done,
                                "total": len(found),
                                "current": f"{self.project_dir.name}/{folder}",
                            }
                        )
                    self._add(done + 1, folder, stamp)
                    stats.added += 1
                for table in WORK_TABLES:
                    self.db.execute(f"DELETE FROM temp.{table}")
                self.db.execute("COMMIT")
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise
        stats.captures = len(found)
        stats.errors = [
            {"capture": str(self.project_dir / "captures" / folder), "error": error}
            for folder, error in self.db.execute(
                "SELECT folder, error FROM captures WHERE error IS NOT NULL ORDER BY seq"
            )
        ]
        return stats

    def _add(self, seq: int, folder: str, stamp: int) -> None:
        capture = self.project_dir / "captures" / folder
        try:
            seen = self._read(capture)
        except (*DAMAGED, OSError) as exc:
            if isinstance(exc, OSError) and exc.errno is not None:
                raise  # a disk that is away or busy: try the whole of it again later
            # what the capture saved is not known, so it says nothing of what is gone either
            name = CAPTURE_ID.search(folder)
            self.db.execute(
                "INSERT INTO captures (seq, folder, stamp, capture_id, error) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    seq,
                    folder,
                    stamp,
                    name.group(1) if name else folder,
                    f"{type(exc).__name__}: {exc}",
                ),
            )
            return
        view = self._view(seen)
        self.db.execute(
            "INSERT INTO captures (seq, folder, stamp, capture_id, started_at, view, maker, "
            "reports) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (seq, folder, stamp, seen.capture_id, seen.started_at, view, seen.maker, seen.reports),
        )
        # what was there before this capture, for the share of it that disappeared
        known = dict(
            self.db.execute(
                "SELECT kind, count(*) FROM objects WHERE state = ? GROUP BY kind", (THERE,)
            )
        )
        self._take_seen(seq, view, seen)
        self._find_lost(seq, view, seen)
        self._judge_lost(seq, known)

    # --- reading a capture -----------------------------------------------------------------

    def _read(self, capture: Path) -> _Capture:
        """The capture as rows of the work tables. Nothing of the history is changed here, so a
        package that turns out to be damaged leaves no trace."""
        for table in WORK_TABLES:
            self.db.execute(f"DELETE FROM temp.{table}")
        seen = _Capture.read(capture)
        if entities_path(capture).exists():
            self._read_entities(iter_entities(capture))
        elif PACKAGE_ENTITIES in seen.artifacts:
            raise ValueError(f"the package has no {PACKAGE_ENTITIES}")
        if (capture / "data" / CHECKED).exists():
            self.db.executemany(
                "INSERT INTO lines (kind, native_id, gone, of_kind, of_id, holder, found, since) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT DO UPDATE SET gone = min(gone, excluded.gone),"
                " of_kind = coalesce(of_kind, excluded.of_kind),"
                " of_id = coalesce(of_id, excluded.of_id),"
                " holder = coalesce(holder, excluded.holder),"
                " found = coalesce(found, excluded.found), since = coalesce(since, excluded.since)",
                (
                    (
                        *(line.kind, storable(line.native_id), line.state == GONE),
                        *(
                            (line.parent[0], storable(line.parent[1]))
                            if line.parent
                            else (None, None)
                        ),
                        line.capture,
                        *(line.found or (None, None)),
                    )
                    for line in read_checked(capture / "data" / CHECKED)
                ),
            )
        elif f"data/{CHECKED}" in seen.artifacts:
            raise ValueError(f"the package has no data/{CHECKED}")
        return seen

    def _read_entities(self, entities: Iterator[Any]) -> None:
        rows: list[tuple[Any, ...]] = []
        links: list[tuple[str, str]] = []

        def flush() -> None:
            self.db.executemany(
                "INSERT INTO rows (kind, native_id, entity_id, parent, visible, content, listed,"
                " hash, revision) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            self.db.executemany("INSERT INTO links (entity_id, target) VALUES (?, ?)", links)
            rows.clear()
            links.clear()

        for entity in entities:
            if not isinstance(entity, dict):
                raise ValueError("an entity is not an object")
            kind, entity_id = entity.get("kind"), entity.get("id")
            native = entity.get("native_id")
            if not isinstance(kind, str) or not isinstance(entity_id, str) or native is None:
                raise ValueError("an entity has no kind, id or native_id")
            parent = entity.get("parent_id")
            parent = parent if isinstance(parent, str) else None
            of = revision_of(entity)
            rows.append(
                (
                    *(kind, storable(str(native)), entity_id, parent),
                    *(of.visible, of.content, of.listed, of.hash, of.digest),
                )
            )
            if kind in WITH_ATTACHMENTS:
                for one in entity.get("attachments") or []:
                    if isinstance(one, dict):
                        links.append((entity_id, str(one.get("entity_id"))))
            if len(rows) >= BATCH:
                flush()
        flush()

    def _view(self, seen: _Capture) -> int:
        key = (seen.strategy, seen.access, seen.source)
        self.db.execute(
            "INSERT OR IGNORE INTO views (strategy, access, source) VALUES (?, ?, ?)", key
        )
        row = self.db.execute(
            "SELECT id FROM views WHERE strategy = ? AND access = ? AND source = ?", key
        ).fetchone()
        return int(row[0])

    # --- what is there ---------------------------------------------------------------------

    def _take_seen(self, seq: int, view: int, seen: _Capture) -> None:
        db = self.db
        for source in ("rows ORDER BY n", "lines WHERE NOT gone"):
            db.execute(
                "INSERT OR IGNORE INTO objects (kind, native_id, state, first, seen) "
                f"SELECT kind, native_id, {THERE}, ?, 0 FROM {source}",
                (seq,),
            )
        db.execute(
            "INSERT OR IGNORE INTO ids SELECT r.entity_id, o.id FROM rows r "
            "JOIN objects o ON o.kind = r.kind AND o.native_id = r.native_id"
        )
        self._name_unchanged(seen.capture_id)
        # of entities with the same native_id the first; _merge puts the others in
        db.execute(
            "INSERT INTO now (object, saved, entity_id, parent, visible, content, listed, hash,"
            " revision) SELECT object, 1, entity_id, parent, visible, content, listed, hash,"
            " revision FROM (SELECT o.id AS object, r.entity_id, p.object AS parent, r.visible,"
            " r.content, r.listed, r.hash, r.revision, min(r.n) FROM rows r"
            " JOIN objects o ON o.kind = r.kind AND o.native_id = r.native_id"
            " LEFT JOIN ids p ON p.entity_id = r.parent GROUP BY o.id)"
        )
        self._merge()
        db.execute(
            "INSERT OR IGNORE INTO now (object, saved, parent) SELECT o.id, 0, p.id FROM lines l "
            "JOIN objects o ON o.kind = l.kind AND o.native_id = l.native_id "
            "LEFT JOIN objects p ON p.kind = l.of_kind AND p.native_id = l.of_id WHERE NOT l.gone"
        )
        self._take_same(seq)
        # whether a capture before this one could have named what this one only names
        told = db.execute(
            "SELECT count(*) = 0 OR max(reports) FROM captures WHERE seq < ? AND error IS NULL",
            (seq,),
        ).fetchone()[0]
        named = ", ".join(f"'{kind}'" for kind in sorted(FILES | NAMED))
        # only what both sides have is compared: NULL makes a condition not true. The second
        # line: other bytes of the source, or the name of a file or folder, which they do not
        # hold; another Maruvan may read another name or text out of the same bytes
        db.execute(
            f"""INSERT INTO events (object, capture, what, edited, revision, entity_id, held, away)
            SELECT id, ?1, what, edited, revision, entity_id, held, away_now FROM (
                SELECT id, revision, entity_id, edited, held, away_now, CASE
                    WHEN first = ?1 THEN CASE WHEN by_entity OR ?3 THEN {_NEW} ELSE {_SEEN} END
                    WHEN state = {AWAY} THEN {_RETURNED}
                    WHEN edited THEN {_CHANGED}
                    WHEN state = {LOST} OR (by_entity AND saved IS NULL)
                        OR (content IS NULL AND content_now IS NOT NULL)
                        OR (by_entity AND away IS NOT NULL) OR held IS NOT NULL
                        OR (away_now IS NOT NULL AND away IS NOT away_now) THEN {_SEEN}
                END AS what
                FROM (
                    SELECT o.id, o.first, o.state, o.saved, o.content, o.away, w.revision,
                        w.entity_id, w.held, w.away AS away_now, w.saved AS by_entity,
                        w.content AS content_now, coalesce(
                            o.visible != w.visible AND (o.hash != w.hash
                                OR (o.kind IN ({named}) AND c.maker = coalesce(h.maker, ?2))),
                            0
                        ) OR coalesce(o.content != w.content, 0)
                        OR coalesce(w.content IS NULL AND o.listed != w.listed, 0) AS edited
                    FROM now w JOIN objects o ON o.id = w.object
                    LEFT JOIN captures c ON c.seq = o.saved
                    LEFT JOIN captures h ON h.seq = w.held
                )
            ) WHERE what IS NOT NULL""",
            (seq, seen.maker, told),
        )
        self._compare_attachments(seq, seen)
        files = ", ".join(f"'{kind}'" for kind in sorted(FILES))
        db.execute(
            f"""UPDATE objects SET state = {THERE}, seen = ?1, view = ?2,
                saved = CASE WHEN w.saved THEN ?1 ELSE coalesce(w.held, objects.saved) END,
                whole = CASE WHEN w.saved AND (w.content IS NOT NULL OR objects.kind NOT IN
                    ({files})) THEN ?1 ELSE coalesce(w.held, objects.whole) END,
                sure = CASE WHEN w.saved OR EXISTS (SELECT 1 FROM same s
                    WHERE s.object = w.object) THEN ?1 ELSE objects.sure END,
                away = CASE WHEN w.entity_id IS NULL THEN coalesce(w.away, objects.away) END,
                parent = coalesce(w.parent, objects.parent),
                visible = coalesce(w.visible, objects.visible),
                content = coalesce(w.content, objects.content),
                listed = CASE WHEN w.content IS NULL THEN coalesce(w.listed, objects.listed) END,
                hash = coalesce(w.hash, objects.hash)
            FROM now w WHERE w.object = objects.id""",
            (seq, view),
        )
        for kind, chosen in _chosen(seen.areas).items():
            db.execute(
                "UPDATE objects SET chosen = ?1 WHERE kind = ?2 AND chosen IS NOT ?1 "
                "AND id IN (SELECT object FROM now)",
                (chosen, kind),
            )

    def _name_unchanged(self, capture_id: str) -> None:
        """A file that is new belongs to a page that did not change, and a post that changed has a
        picture that did not. These have only a line then, and are named by the id that they would
        have in this capture."""
        named = {
            one
            for (one,) in self.db.execute(
                "SELECT parent FROM rows WHERE parent IS NOT NULL "
                "AND parent NOT IN (SELECT entity_id FROM ids) UNION "
                "SELECT target FROM links WHERE target NOT IN (SELECT entity_id FROM ids)"
            )
        }
        if not named:
            return
        unchanged = self.db.execute(
            "SELECT o.kind, o.native_id, o.id FROM lines l JOIN objects o ON o.kind = l.kind "
            "AND o.native_id = l.native_id WHERE l.holder IS NOT NULL AND l.kind != 'file'"
        )
        found = [
            (stand, number)
            for kind, native_id, number in unchanged
            if (stand := entity_id(capture_id, kind, native_id)) in named
        ]
        self.db.executemany("INSERT OR IGNORE INTO ids VALUES (?, ?)", found)

    def _take_same(self, seq: int) -> None:
        """What a line calls the same has the version of the capture that the line names. That
        is the last version that the history knows, unless other captures came in between, by an
        import, or the one named was taken away."""
        db = self.db
        db.execute(
            "INSERT OR IGNORE INTO same SELECT w.object, l.holder, (SELECT max(c.seq) "
            "FROM captures c WHERE c.capture_id = l.holder AND c.seq < ? AND c.error IS NULL) "
            "FROM lines l JOIN objects o ON o.kind = l.kind AND o.native_id = l.native_id "
            "JOIN now w ON w.object = o.id WHERE l.holder IS NOT NULL AND NOT l.gone "
            "AND NOT w.saved",
            (seq,),
        )
        version = (
            "(SELECT e.capture FROM events e WHERE e.object = s.object AND {} "
            "ORDER BY e.capture DESC LIMIT 1)"
        )
        last = version.format("(e.entity_id IS NOT NULL OR e.away IS NOT NULL)")
        then = version.format("e.entity_id IS NOT NULL AND e.capture <= s.held")
        others = db.execute(
            "SELECT s.object, s.held, e.revision, o.kind, o.native_id FROM ("
            f"SELECT s.object, s.held, {last} AS last, {then} AS made FROM same s "
            "WHERE s.held IS NOT NULL) s JOIN objects o ON o.id = s.object "
            "JOIN events e ON e.object = s.object AND e.capture = s.made "
            "WHERE s.last != s.made AND NOT EXISTS (SELECT 1 FROM events l "
            "WHERE l.object = s.object AND l.capture = s.last AND l.revision = e.revision)"
        ).fetchall()
        for held in {row[1] for row in others}:
            wanted = {row[3:]: row for row in others if row[1] == held}
            for entity in self._entities_of(held):
                key = (str(entity.get("kind")), storable(str(entity.get("native_id"))))
                if (row := wanted.pop(key, None)) is not None:
                    of = revision_of(entity)
                    db.execute(
                        "UPDATE now SET held = ?, revision = ?, entity_id = ?, visible = ?, "
                        "content = ?, listed = ?, hash = ? WHERE object = ?",
                        (
                            *(*row[1:3], entity.get("id")),
                            *(of.visible, of.content, of.listed, of.hash, row[0]),
                        ),
                    )
                if not wanted:
                    break
            for row in wanted.values():
                db.execute("UPDATE same SET held = NULL WHERE object = ?", (row[0],))
        # an object that was gone returned with this version: the event has it, as when the
        # capture had saved it
        db.execute(
            "UPDATE now SET held = coalesce(e.held, e.capture), revision = e.revision, "
            "entity_id = e.entity_id "
            f"FROM (SELECT s.object, {then} AS made FROM same s WHERE s.held IS NOT NULL) s "
            "JOIN events e ON e.object = s.object AND e.capture = s.made "
            f"JOIN objects o ON o.id = s.object AND o.state = {AWAY} "
            "WHERE now.object = s.object AND now.entity_id IS NULL"
        )
        db.execute(
            "UPDATE now SET away = s.holder FROM same s "
            "WHERE s.object = now.object AND s.held IS NULL"
        )

    def _entities_of(self, seq: int) -> Iterator[dict[str, Any]]:
        """The entities of an earlier capture, as far as they can be read now."""
        (folder,) = self.db.execute("SELECT folder FROM captures WHERE seq = ?", (seq,)).fetchone()
        try:
            yield from iter_entities(self.project_dir / "captures" / folder)
        except (*DAMAGED, OSError) as exc:
            if isinstance(exc, OSError) and exc.errno is not None:
                raise

    def _merge(self) -> None:
        """Entities with one ``native_id``, such as copies of a message, are compared as a set."""
        doubles = self.db.execute(
            "SELECT kind, native_id FROM rows GROUP BY kind, native_id HAVING count(*) > 1"
        ).fetchall()
        for key in doubles:
            parts = self.db.execute(
                "SELECT visible, content, listed, hash, revision FROM rows "
                "WHERE kind = ? AND native_id = ?",
                key,
            ).fetchall()
            merged = [
                _digest(*sorted(set(column))) if all(column) else None
                for column in zip(*parts, strict=True)
            ]
            self.db.execute(
                "UPDATE now SET visible = ?, content = ?, listed = ?, hash = ?, revision = ? "
                "WHERE object = (SELECT id FROM objects WHERE kind = ? AND native_id = ?)",
                (*merged, *key),
            )

    def _compare_attachments(self, seq: int, seen: _Capture) -> None:
        """Another photo in a message is another version of it. An attachment that is not there
        may only not have been saved: this is told apart in captures that name what they did
        not save, so others are not compared. One that the capture of the last version did not
        see was not there then, whether it is new or put back; neither was one that it has and
        that the message did not name."""
        db = self.db
        db.execute(
            "INSERT OR IGNORE INTO pairs SELECT o.object, t.object FROM links l "
            "JOIN ids o ON o.entity_id = l.entity_id JOIN ids t ON t.entity_id = l.target"
        )
        # it is not named any more, and not because it is there and was not saved
        left = (
            "NOT EXISTS (SELECT 1 FROM pairs p WHERE p.object = a.object AND p.target = a.target) "
            "AND NOT EXISTS (SELECT 1 FROM now n WHERE n.object = a.target AND NOT n.saved "
            "AND NOT EXISTS (SELECT 1 FROM same s WHERE s.object = n.object))"
        )
        if seen.reports:
            db.execute(
                f"""INSERT INTO events (object, capture, what, edited, revision, entity_id)
                SELECT w.object, ?1, {_CHANGED}, 1, w.revision, w.entity_id
                FROM now w JOIN objects o ON o.id = w.object JOIN captures c ON c.seq = o.sure
                WHERE w.saved AND c.reports AND o.first < ?1 AND (
                    EXISTS (SELECT 1 FROM pairs p JOIN objects t ON t.id = p.target
                        WHERE p.object = w.object AND (t.seen < o.sure OR t.sure = o.sure)
                        AND NOT EXISTS (SELECT 1 FROM attached a
                            WHERE a.object = p.object AND a.target = p.target))
                    OR EXISTS (SELECT 1 FROM attached a WHERE a.object = w.object AND {left}))
                ON CONFLICT (object, capture) DO UPDATE SET edited = 1,
                    what = CASE what WHEN {_SEEN} THEN {_CHANGED} ELSE what END""",
                (seq,),
            )
            db.execute(
                "DELETE FROM attached AS a WHERE object IN (SELECT object FROM now WHERE saved) "
                f"AND {left}"
            )
        db.execute("INSERT OR IGNORE INTO attached SELECT object, target FROM pairs")
        # they are a part of the version: it is the same one again when a photo is put back
        of_events = db.execute(
            "SELECT e.object, e.revision, t.kind, t.native_id FROM events e "
            "JOIN attached a ON a.object = e.object JOIN objects t ON t.id = a.target "
            "WHERE e.capture = ? AND e.revision IS NOT NULL AND e.held IS NULL "
            "ORDER BY e.object, t.kind, t.native_id",
            (seq,),
        )
        signed = [
            (
                _digest(revision, *(f"{kind} {name}".encode() for *_, kind, name in rows)),
                number,
                seq,
            )
            for (number, revision), rows in groupby(of_events, key=lambda row: row[:2])
        ]
        db.executemany("UPDATE events SET revision = ? WHERE object = ? AND capture = ?", signed)

    # --- what is not -----------------------------------------------------------------------

    def _find_lost(self, seq: int, view: int, seen: _Capture) -> None:
        """Objects that the source says it does not have, into the table ``lost``."""
        views = self.db.execute("SELECT id, strategy, access, source FROM views").fetchall()
        # an answer about the object itself counts for whoever could see no more before
        own = set(seen.access.split())
        able = [one[0] for one in views if set(one[2].split()) <= own]
        told = (
            "FROM lines l JOIN objects o ON o.kind = l.kind AND o.native_id = l.native_id "
            f"WHERE l.gone AND o.seen < ? AND o.view IN ({_list(able)})"
        )
        self.db.execute(
            f"INSERT INTO lost SELECT o.id, l.found, l.since {told} AND o.state != {AWAY}", (seq,)
        )
        self.db.execute(
            f"UPDATE objects SET proved = ? WHERE id IN (SELECT o.id {told} AND l.found NOT NULL)",
            (seq, seq),
        )
        # an area counts for what was seen in the same way (ADR-0049, item 5)
        alike = [one[0] for one in views if one[1:3] == (seen.strategy, seen.access)]
        for area in seen.areas:
            if area.by == RANGE:
                self._lost_of_range(seq, area, alike)
        listings = [area for area in seen.areas if area.by == LISTING]
        if listings:
            here = [one[0] for one in views if one[0] in alike and one[3] == seen.source]
            self._lost_of_listings(seq, listings, alike, set(here))

    def _lost_of_range(self, seq: int, area: Area, views: list[int]) -> None:
        start = f"{area.of}/"
        for kind in sorted(area.kinds):
            self.db.execute(
                "INSERT OR IGNORE INTO lost (object) SELECT id FROM objects WHERE kind = ? "
                "AND native_id > ? AND native_id < ? "  # "0" is the character after "/"
                f"AND seen < ? AND state != {AWAY} AND view IN ({_list(views)}) "
                "AND substr(native_id, ?) NOT GLOB '*[^0-9]*' "
                "AND CAST(substr(native_id, ?) AS INTEGER) BETWEEN ? AND ?",
                (kind, start, f"{area.of}0", seq, *(len(start) + 1,) * 2, area.first, area.last),
            )

    def _lost_of_listings(
        self, seq: int, areas: list[Area], views: list[int], here: set[int]
    ) -> None:
        kinds = sorted({kind for area in areas for kind in area.kinds})
        rooted: dict[str, list[Area]] = {}
        for area in areas:
            if area.of is not None:
                rooted.setdefault(area.of, []).append(area)
        whole = [area for area in areas if area.of is None]
        folders = [area for area in areas if area.of is not None and area.of.endswith("/")]
        above = _Ancestors(self.db)
        lost = []
        for number, kind, native_id, parent, view, chosen in self.db.execute(
            "SELECT id, kind, native_id, parent, view, chosen FROM objects "
            f"WHERE seen < ? AND state != {AWAY} AND view IN ({_list(views)}) "
            f"AND kind IN ({', '.join('?' * len(kinds))})",
            (seq, *kinds),
        ).fetchall():
            name = masked_id(native_id)
            chain = above.of(parent)
            found = [area for root in chain for area in rooted.get(root, ())]
            found += [
                one for one in folders if one.of and name.startswith(one.of) and name != one.of
            ]
            found += [one for one in whole if view in here and _holds(one.only, chosen)]
            if any(kind in one.kinds and not _within(one.excluded, name, chain) for one in found):
                lost.append((number,))
        self.db.executemany("INSERT OR IGNORE INTO lost (object) VALUES (?)", lost)

    def _judge_lost(self, seq: int, known: dict[str, int]) -> None:
        """Whether what is lost is gone, or missing until another capture confirms it
        (FR-VER-07): of all objects, or of one kind, because a source is asked kind by kind.
        What this capture took over from earlier ones is confirmed already."""
        lost = dict(
            self.db.execute(
                "SELECT o.kind, count(*) FROM lost l JOIN objects o ON o.id = l.object "
                "WHERE o.state = ? AND l.found IS NULL GROUP BY o.kind",
                (THERE,),
            )
        )
        if _mass(sum(lost.values()), sum(known.values())):
            doubted = sorted(lost)
        else:
            doubted = [
                kind for kind, count in sorted(lost.items()) if _mass(count, known.get(kind, 0))
            ]
        marks = ", ".join("?" * len(doubted))
        doubt = f"o.state = {THERE} AND l.found IS NULL AND o.kind IN ({marks})"
        self.db.execute(
            "INSERT INTO events (object, capture, what, found, since) "
            f"SELECT o.id, ?, CASE WHEN {doubt} THEN {_MISSING} ELSE {_GONE} END, l.found, l.since "
            "FROM lost l JOIN objects o ON o.id = l.object",
            (seq, *doubted),
        )
        self.db.execute(
            f"UPDATE objects AS o SET state = CASE WHEN {doubt} THEN {LOST} ELSE {AWAY} END "
            "FROM lost l WHERE l.object = o.id",
            doubted,
        )

    # --- what it tells ---------------------------------------------------------------------

    def changes(self) -> dict[str, dict[str, int] | None]:
        """How many objects are new, changed, gone, returned and missing in each capture, by
        capture id; ``None`` for a capture that is damaged."""
        found: dict[str, dict[str, int] | None] = {}
        by_seq: dict[int, dict[str, int]] = {}
        for seq, capture_id, error in self.db.execute(
            "SELECT seq, capture_id, error FROM captures ORDER BY seq"
        ):
            by_seq[seq] = dict.fromkeys(CHANGES, 0)
            found[capture_id] = None if error is not None else by_seq[seq]
        for seq, what, count in self.db.execute(
            "SELECT capture, what, count(*) FROM events WHERE what != ? GROUP BY capture, what",
            (_SEEN,),
        ):
            by_seq[seq][EVENTS[what - 1]] = count
        return found

    def numbers(self) -> dict[str, dict[str, dict[str, dict[str, int]]]]:
        """By the folder of a capture and the kind of objects: under ``counts`` how many are in
        each of the :data:`STATES` at that time, as :meth:`standing` has them, and under
        ``changes`` how many the capture found to be new, changed and so on. The events are read
        once for all captures (FR-DIFF-04)."""
        standing: dict[str, Counter[str]] = {}
        moves: dict[int, dict[str, tuple[Counter[str], Counter[str]]]] = {}
        for seq, kind, what, was, count in self.db.execute(
            "SELECT capture, kind, what, was, count(*) FROM (SELECT e.capture, o.kind, e.what, "
            "lag(e.what) OVER (PARTITION BY e.object ORDER BY e.capture) AS was "
            "FROM events e JOIN objects o ON o.id = e.object) GROUP BY capture, kind, what, was"
        ):
            moved, changes = moves.setdefault(seq, {}).setdefault(kind, (Counter(), Counter()))
            moved[_state_after(what)] += count
            if was is not None:
                moved[_state_after(was)] -= count
            changes[EVENTS[what - 1]] += count
        found = {}
        for seq, folder in self.db.execute("SELECT seq, folder FROM captures ORDER BY seq"):
            here = moves.get(seq, {})
            for kind, (moved, _) in here.items():
                standing.setdefault(kind, Counter()).update(moved)
            found[folder] = {
                kind: {
                    "counts": {name: counts[name] for name in STATES.values()},
                    "changes": {name: changes[name] for name in CHANGES},
                }
                for kind, counts in standing.items()
                for changes in [here[kind][1] if kind in here else Counter[str]()]
            }
        return found

    @contextmanager
    def snapshot(self) -> Iterator[None]:
        """Several questions about the same state, whatever other processes add meanwhile."""
        self.db.execute("BEGIN")
        try:
            yield
        finally:
            self.db.execute("ROLLBACK")

    def captures(self) -> list[Compared]:
        """The finished captures, in the order they were made."""
        rows = self.db.execute(
            "SELECT folder, capture_id, started_at, reports, error FROM captures ORDER BY seq"
        )
        return [
            Compared(folder, capture_id, started_at, bool(reports), error)
            for folder, capture_id, started_at, reports, error in rows
        ]

    def between(self, first: str, last: str) -> Iterator[Difference]:
        """What differs between the source at the time of the capture ``first`` and at the time of
        the later one ``last``, both by the name of their folders. What was changed and changed
        back, or came and went between the two, is no difference."""
        seqs = dict(self.db.execute("SELECT folder, seq FROM captures"))
        start, end = seqs[first], seqs[last]
        folders = {seq: folder for folder, seq in seqs.items()}
        rows = self.db.execute(
            "SELECT o.id, o.kind, o.native_id, coalesce(e.held, e.capture), e.what, e.edited,"
            " e.revision, e.entity_id, e.away, e.capture"
            " FROM events e JOIN objects o ON o.id = e.object WHERE e.capture <= ?2 AND e.object IN"
            " (SELECT object FROM events WHERE capture > ?1 AND capture <= ?2)"
            " ORDER BY e.object, e.capture",
            (start, end),
        )
        for (number, kind, native_id), events in groupby(rows, key=lambda row: row[:3]):
            what, *moments = _difference([_Event(*row[3:]) for row in events], start)
            if what is not None:
                before, after = (
                    (folders[one.entity[0]], one.entity[1])
                    if one is not None and one.entity is not None and one.away is None
                    else None
                    for one in moments
                )
                yield Difference(
                    *(number, kind, native_id, what, before, after),
                    *(one.away if one is not None else None for one in moments),
                )

    def changed(self, capture_id: str, *, after: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        """A page of what is new, changed, gone, returned or missing in a capture; the next one
        begins ``after`` the ``number`` of the last object."""
        rows = self.db.execute(
            "SELECT o.id, o.kind, o.native_id, e.what, e.entity_id FROM events e "
            "JOIN objects o ON o.id = e.object WHERE e.capture = ? AND e.what != ? "
            "AND e.object > ? ORDER BY e.object LIMIT ?",
            (self._seq(capture_id), _SEEN, after, limit),
        )
        return [
            {
                "number": number,
                "kind": kind,
                "native_id": native_id,
                "event": EVENTS[what - 1],
                "entity_id": entity_id,
            }
            for number, kind, native_id, what, entity_id in rows
        ]

    def entity(self, kind: str, native_id: str) -> dict[str, Any] | None:
        """All that is known of an object: whether the source has it, when it was seen first and
        last, since when it is gone, and its events with the entity of each version: ``held_by``
        is the folder that has the entity, ``away`` the id of a capture that is not here."""
        row = self.db.execute(
            "SELECT o.id, o.state, f.capture_id, s.capture_id FROM objects o "
            "JOIN captures f ON f.seq = o.first JOIN captures s ON s.seq = o.seen "
            "WHERE o.kind = ? AND o.native_id = ?",
            (kind, storable(native_id)),
        ).fetchone()
        if row is None:
            return None
        number, state, first, last = row
        events = [
            {
                "event": EVENTS[what - 1],
                "edited": bool(edited),
                "folder": folder,
                "capture_id": capture_id,
                "started_at": started,
                "since": since,
                "revision": revision.hex() if revision is not None else None,
                "entity_id": entity_id,
                "held_by": held if entity_id is not None else None,
                "away": away,
            }
            for (
                what,
                edited,
                folder,
                capture_id,
                started,
                revision,
                entity_id,
                held,
                away,
                since,
            ) in self.db.execute(
                "SELECT e.what, e.edited, c.folder, c.capture_id, c.started_at, e.revision, "
                "e.entity_id, coalesce(h.folder, c.folder), e.away, e.since FROM events e "
                "JOIN captures c ON c.seq = e.capture LEFT JOIN captures h ON h.seq = e.held "
                "WHERE e.object = ? ORDER BY e.capture",
                (number,),
            )
        ]
        detected = _detected([(one["event"], one["started_at"], one["since"]) for one in events])
        return {
            "kind": kind,
            "native_id": native_id,
            "state": STATES[state],
            "first_seen_capture_id": first,
            "last_seen_capture_id": last,
            "deleted_detected_at": detected,
            "events": events,
        }

    def at(self, capture_id: str) -> Iterator[tuple[str, str, str]]:
        """``(kind, native_id, state)`` of everything known at the time of a capture."""
        for _, *found in self._standing(self._seq(capture_id)):
            yield found[0], found[1], found[2]

    def standing(self, folder: str) -> Iterator[tuple[int, str, str, str]]:
        """``(number, kind, native_id, state)`` of everything known at the time of a capture, by
        the name of its folder, in the order in which the project saw it."""
        return self._standing(self._seq_of(folder))

    def _standing(self, seq: int) -> Iterator[tuple[int, str, str, str]]:
        rows = self.db.execute(
            "SELECT id, kind, native_id, what FROM (SELECT o.id, o.kind, o.native_id, (SELECT "
            "e.what FROM events e WHERE e.object = o.id AND e.capture <= ?1 "
            "ORDER BY e.capture DESC LIMIT 1) AS what FROM objects o WHERE o.first <= ?1 "
            "ORDER BY o.id)",
            (seq,),
        )
        for number, kind, native_id, what in rows:
            yield number, kind, native_id, _state_after(what)

    def find(self, keys: Iterable[tuple[str, str]]) -> dict[tuple[str, str], tuple[int, str]]:
        """The number and the state of those of these objects, by ``kind`` and ``native_id``,
        that some capture has seen."""
        found = {}
        for kind, native_id in keys:
            row = self.db.execute(
                "SELECT id, state FROM objects WHERE kind = ? AND native_id = ?",
                (kind, storable(native_id)),
            ).fetchone()
            if row is not None:
                found[kind, native_id] = (int(row[0]), STATES[row[1]])
        return found

    def told(self, folder: str, numbers: Iterable[int]) -> dict[int, Told]:
        """What the captures up to this one say of these objects, by their numbers."""
        seq, found = self._seq_of(folder), {}
        for some in batched(numbers, BATCH):
            rows = self.db.execute(
                "SELECT e.object, e.what, e.edited, e.entity_id, coalesce(h.folder, c.folder), "
                "c.started_at, e.away, e.since "
                "FROM events e JOIN captures c ON c.seq = e.capture "
                "LEFT JOIN captures h ON h.seq = e.held "
                f"WHERE e.object IN ({_list(some)}) AND e.capture <= ? "
                "ORDER BY e.object, e.capture",
                (seq,),
            )
            for number, events in groupby(rows, key=lambda row: int(row[0])):
                known = list(events)
                edits = [row[5] for row in known if row[2]]
                version, away = None, None
                for _, _, _, saved, made, _, elsewhere, _ in known:
                    if saved is not None or elsewhere is not None:
                        version = (made, saved) if saved is not None else None
                        away = elsewhere
                found[number] = Told(
                    first_seen_at=known[0][5],
                    changed_at=edits[-1] if edits else None,
                    deleted_detected_at=_detected(
                        [(EVENTS[row[1] - 1], row[5], row[7]) for row in known]
                    ),
                    version=version,
                    away=away,
                    turns=sum(row[1] != _SEEN for row in known[1:]),
                )
        return found

    def kinds_of(self, native_id: str) -> list[str]:
        """The kinds of the objects with this ``native_id``."""
        name = storable(native_id)
        return [
            kind
            for kind in entity_kinds()
            if self.db.execute(
                "SELECT 1 FROM objects WHERE kind = ? AND native_id = ?", (kind, name)
            ).fetchone()
        ]

    def last_saved(self) -> list[str]:
        """The captures, by their folders, that have the last version of some object, the newest
        first: together they have every object that was ever saved."""
        rows = self.db.execute(
            "SELECT folder FROM captures WHERE seq IN (SELECT saved FROM objects) ORDER BY seq DESC"
        )
        return [folder for (folder,) in rows]

    def last_copies(self) -> dict[str, int]:
        """The captures, by their folders, that have the last copy of something, and of how many
        objects: no later capture has them. A file that a later one only names, without its
        content, counts for the capture that has it."""
        rows = self.db.execute(
            "SELECT c.folder, count(*) FROM objects o JOIN captures c "
            "ON c.seq = coalesce(o.whole, o.saved) GROUP BY c.seq ORDER BY c.seq DESC"
        )
        return dict(rows.fetchall())

    def proofs(self) -> dict[str, int]:
        """The captures, by their folders, without which something that is gone, or was not found
        once, would count as there again, and for how many objects. A strategy that asks about
        single objects does not ask about them again, so no later capture says it."""
        rows = self.db.execute(
            "SELECT c.folder, count(*) FROM (SELECT proved AS capture FROM objects "
            f"WHERE state != {THERE} AND proved > seen UNION ALL SELECT e.capture FROM objects o "
            f"JOIN events e ON e.object = o.id AND e.capture > o.seen WHERE o.state != {THERE} "
            "AND coalesce(o.proved, 0) <= o.seen) p JOIN captures c ON c.seq = p.capture "
            "GROUP BY c.seq ORDER BY c.seq DESC"
        )
        return dict(rows.fetchall())

    def known_gone(self, access: str) -> Iterator[tuple[str, str, str, str | None]]:
        """``(kind, native_id, capture_id, started_at)`` of what is gone for captures with no other
        credentials than those of ``access``: the capture that did not find it first, whether it
        is here or not, and its time."""
        own = set(access.split())
        views = [
            number
            for number, rights in self.db.execute("SELECT id, access FROM views")
            if set(rights.split()) <= own
        ]
        yield from self.db.execute(
            "SELECT o.kind, o.native_id, coalesce(e.found, c.capture_id),"
            " coalesce(e.since, c.started_at) FROM objects o JOIN events e ON e.object = o.id "
            "AND e.capture = (SELECT min(f.capture) FROM events f WHERE f.object = o.id "
            "AND f.capture > o.seen) JOIN captures c ON c.seq = e.capture "
            f"WHERE o.state = {AWAY} AND o.view IN ({_list(views)}) ORDER BY o.id"
        )

    def known(self, strategy: str, access: str, source: str) -> Iterator[tuple[str, str]]:
        """``(kind, native_id)`` of what was there, or is missing without a confirmation, when
        captures of this strategy at this address looked last, with no other credentials than
        those of ``access``. An answer of the source about such an object says whether it is
        gone (:meth:`_find_lost`)."""
        own = set(access.split())
        views = [
            number
            for number, one, rights in self.db.execute(
                "SELECT id, strategy, access FROM views WHERE source = ?", (source,)
            )
            if one == strategy and set(rights.split()) <= own
        ]
        yield from self.db.execute(
            f"SELECT kind, native_id FROM objects WHERE state != {AWAY} "
            f"AND view IN ({_list(views)}) ORDER BY id"
        )

    def _seq_of(self, folder: str) -> int:
        row = self.db.execute("SELECT seq FROM captures WHERE folder = ?", (folder,)).fetchone()
        if row is None:
            raise UsageError(f"the history of {self.project_dir.name} has no capture {folder}")
        return int(row[0])

    def _seq(self, capture_id: str) -> int:
        row = self.db.execute(
            "SELECT seq FROM captures WHERE capture_id = ? ORDER BY seq", (capture_id,)
        ).fetchone()
        if row is None:
            raise UsageError(f"the history of {self.project_dir.name} has no capture {capture_id}")
        return int(row[0])


@dataclass(frozen=True)
class Compared:
    """A finished capture as the history knows it."""

    folder: str
    capture_id: str
    started_at: str | None
    reports: bool
    """It says what it checked: what is gone can be known from it."""
    error: str | None
    """Why it is damaged and takes no part."""


@dataclass(frozen=True)
class Difference:
    """An object that is not the same at two moments (FR-DIFF-02, FR-DIFF-03)."""

    number: int
    kind: str
    native_id: str
    what: str
    """One of :data:`CHANGES`."""
    before: tuple[str, str] | None
    """The capture, by its folder, and the id of the entity that has the version of the first
    moment; ``None`` when there was none, or when no capture saved it."""
    after: tuple[str, str] | None
    """The same of the second moment."""
    before_away: str | None = None
    """The id of the capture that has the version of the first moment, when it is not here."""
    after_away: str | None = None


@dataclass(frozen=True)
class Told:
    """What the captures up to a moment say of an object (FR-VER-06)."""

    first_seen_at: str | None
    changed_at: str | None
    """When its version was found; ``None`` for the first one."""
    deleted_detected_at: str | None
    version: tuple[str, str] | None
    """The capture, by its folder, and the id of the entity that has the version of that moment;
    ``None`` when no capture had saved one."""
    away: str | None
    """The id of the capture that has the version, when that one is not here."""
    turns: int
    """How often a capture found it changed, gone, back or missing."""


def _state_after(what: int) -> str:
    """Where an event leaves its object."""
    return STATES[{_GONE: AWAY, _MISSING: LOST}.get(what, THERE)]


def _detected(events: Sequence[tuple[str, str | None, str | None]]) -> str | None:
    """Since when an object with these events is gone: since the first capture that did not find
    it, also when a later one confirmed it, or took it over from one that is not here."""
    if not events or events[-1][0] != "gone":
        return None
    if events[-1][2] is not None:
        return events[-1][2]
    missed = len(events) > 1 and events[-2][0] == "missing"
    return events[-2 if missed else -1][1]


class _Event(NamedTuple):
    saved: int
    """The capture that has the entity."""
    what: int
    edited: int
    revision: bytes | None
    entity_id: str | None
    away: str | None
    capture: int


@dataclass(frozen=True)
class _Moment:
    """What the events up to a capture say of an object."""

    state: int | None = None
    """``None``: nobody knew it."""
    revision: bytes | None = None
    entity: tuple[int, str] | None = None
    away: str | None = None
    """The capture that has the version, when it is not here."""

    def then(self, event: _Event) -> _Moment:
        state = {_GONE: AWAY, _MISSING: LOST}.get(event.what, THERE)
        if event.away is not None:
            return _Moment(state, away=event.away)
        if event.entity_id is not None:
            return _Moment(state, event.revision, (event.saved, event.entity_id))
        return _Moment(state, self.revision, self.entity, self.away)


def _difference(
    events: list[_Event], start: int
) -> tuple[str | None, _Moment | None, _Moment | None]:
    """What differs of an object with these events after the capture ``start``, and the versions
    of both moments."""
    before = _Moment()
    for event in events:
        if event.capture <= start:
            before = before.then(event)
    later = [event for event in events if event.capture > start]
    if before.state is None and later[0].what == _SEEN:
        before = _Moment(THERE)  # named for the first time: may have been there all the time
    if before.state in (THERE, LOST) and before.entity is None:
        # nobody had saved it then, so the first version that was saved stands for that one
        for event in later:
            if event.entity_id is not None:
                before = _Moment(
                    before.state, event.revision, (event.saved, event.entity_id), before.away
                )
                break
    after = before
    for event in later:
        after = after.then(event)
    what = None
    if after.state == THERE:
        if before.state is None:
            return "new", None, after
        if before.state == AWAY:
            what = "returned"
        elif any(event.edited for event in later) and before.revision != after.revision:
            what = "changed"
    elif before.state is not None and before.state != AWAY:
        if after.state == AWAY:
            return "gone", before, None
        if before.state == THERE:
            return "missing", before, None
    return what, before, after


@dataclass(frozen=True)
class _Capture:
    """What the manifest and the project file of a capture say of how it looked."""

    capture_id: str
    started_at: str | None
    strategy: str
    access: str
    """The credentials it was made with, separated by spaces."""
    source: str
    maker: str
    """The versions whose rules made its entities."""
    reports: bool
    areas: tuple[Area, ...]
    artifacts: frozenset[str]

    @classmethod
    def read(cls, capture: Path) -> _Capture:
        manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
        try:
            return cls._of(capture, manifest)
        except (AttributeError, TypeError) as exc:
            raise ValueError(f"{MANIFEST} is not a manifest: {exc}") from None

    @classmethod
    def _of(cls, capture: Path, manifest: Any) -> _Capture:
        if not isinstance(manifest, dict) or not isinstance(manifest.get("capture_id"), str):
            raise ValueError(f"{MANIFEST} has no capture_id")
        strategy = manifest.get("strategy") or {}
        coverage = manifest.get("coverage") or {}
        project = manifest.get("project") or {}
        checked = coverage.get("checked")
        areas = []
        for entry in checked if isinstance(checked, list) else ():
            try:
                areas.append(read_area(entry))
            except ValueError:
                continue  # made by a newer Maruvan: what is not understood proves nothing
        rebuilt = rebuilt_info(capture)
        software = {
            str(one.get("name")): str(one.get("version")) for one in manifest.get("software") or []
        }
        version = str(rebuilt.get("maruvan_version")) if rebuilt else software.get("maruvan", "")
        return cls(
            manifest["capture_id"],
            manifest.get("started_at"),
            str(strategy.get("id") or ""),
            access_of(stored_project(capture)),
            address_of(str(project.get("canonical_url") or project.get("input_url") or "")),
            f"{version} {strategy.get('version') or ''}",
            isinstance(checked, list),
            tuple(areas),
            frozenset(str(one.get("path")) for one in manifest.get("artifacts") or []),
        )


def view_of(capture: Path) -> tuple[str, str, str]:
    """Who looked at the source for a finished capture and how: the strategy, the credentials
    and the address. ``ValueError`` when its manifest is damaged."""
    seen = _Capture.read(capture)
    return seen.strategy, seen.access, seen.source


class _Ancestors:
    """The ``native_id`` of the objects above an object, the nearest first."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db
        self._known: dict[int | None, tuple[str, ...]] = {None: ()}

    def of(self, number: int | None) -> tuple[str, ...]:
        path: list[tuple[int, str]] = []
        while number not in self._known:
            assert number is not None
            row = self._db.execute(
                "SELECT native_id, parent FROM objects WHERE id = ?", (number,)
            ).fetchone()
            if row is None or any(number == one for one, _ in path):
                break  # damaged data: a parent that is not there, or its own ancestor
            path.append((number, masked_id(row[0])))
            number = row[1]
        chain = self._known.get(number, ())
        for one, name in reversed(path):
            chain = (name, *chain)
            self._known[one] = chain
        return chain


def _chosen(areas: Iterable[Area]) -> dict[str, str]:
    """What the project chose of the whole address for every kind, as a text to compare. Of
    two lists that hold different things nobody knows which one had an object."""
    found: dict[str, set[str]] = {}
    for area in areas:
        if area.by != RANGE and area.of is None:
            text = json.dumps({name: sorted(area.only[name]) for name in sorted(area.only)})
            for kind in area.kinds:
                found.setdefault(kind, set()).add(text)
    return {kind: texts.pop() for kind, texts in found.items() if len(texts) == 1}


def _holds(only: Mapping[str, frozenset[str]], chosen: str | None) -> bool:
    """Whether a list of what the project chose now has to name an object that a list had
    before: one of the main namespace is not missing in a list of the talk pages."""
    if not only:
        return True
    before = json.loads(chosen) if chosen else {}
    return all(name in before and only[name].issuperset(before[name]) for name in only)


def _within(branches: frozenset[str], name: str, chain: tuple[str, ...]) -> bool:
    """There may be as many branches as folders below the depth of the project, so it is the
    names above an object that are looked up."""
    if name in branches or not branches.isdisjoint(chain):
        return True
    return any(name[: at + 1] in branches for at, one in enumerate(name) if one == "/")


def _mass(lost: int, known: int) -> bool:
    return lost >= MASS_COUNT and lost > known * MASS_SHARE


def _list(numbers: Iterable[int]) -> str:
    return ", ".join(str(int(one)) for one in numbers) or "NULL"


def access_of(project: Mapping[str, Any]) -> str:
    """The credentials that a project file lists: two accounts do not see the same."""
    network = project.get("network")
    network = network if isinstance(network, dict) else {}
    secret = {str(name).lower() for name in network.get("mask_headers") or ()}
    headers = {str(name).lower() for name in network.get("headers") or {}} & secret
    names = [str(ref) for ref in project.get("credentials") or ()]
    return " ".join(sorted({*names, *(f"header:{name}" for name in headers)}))


def address_of(url: str) -> str:
    """The address of a project without what does not make it another source."""
    parts = urlsplit(url)
    if not parts.netloc:
        return url
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.netloc.lower().removeprefix('www.')}{parts.path.rstrip('/')}{query}"


_SURROGATE = re.compile("[\ud800-\udfff]")


def storable(text: str) -> str:
    """Text that SQLite can store: a lone surrogate cannot be encoded as UTF-8."""
    return _SURROGATE.sub("\ufffd", text) if _SURROGATE.search(text) else text


def _code(exc: BaseException) -> int:
    return int(getattr(exc, "sqlite_errorcode", 0)) & 0xFF


def _refused(exc: BaseException, folder: Path) -> bool:
    """Whether the storage does not let the file be written, and not for a passing reason."""
    if isinstance(exc, OSError):
        return exc.errno in REFUSED
    code = _code(exc)
    if code in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM):
        return True
    if code != sqlite3.SQLITE_CANTOPEN:
        return False
    try:
        handle, name = tempfile.mkstemp(prefix=".write-test-", dir=folder)
    except OSError as error:
        return error.errno in REFUSED
    os.close(handle)
    os.unlink(name)
    return False


def open_history(
    root: Path, project_dir: Path, *, fresh: bool = False, progress: Progress | None = None
) -> tuple[History, SyncStats]:
    """The history of a project, with all its finished captures. The caller closes it.

    On a disk or a share that is read-only it is made in the user cache; the copy goes when the
    storage takes writes again."""
    for cache in (False, True):
        history = None
        try:
            history = History(root, project_dir, cache=cache)
            stats = history.sync(fresh=fresh, progress=progress)
        except BaseException as exc:
            if history is not None:
                history.close()
            if not isinstance(exc, OSError | sqlite3.Error):
                raise
            if cache or not _refused(exc, root / HISTORY_DIR):
                raise HistoryUnavailable(
                    f"the history of {project_dir.name} cannot be brought up to date: {exc}"
                ) from exc
            continue
        if not cache:
            _delete(history_paths(root, history.project_id)[1])
        return history, stats
    raise AssertionError("not reached")


__all__ = [
    "CHANGES",
    "EVENTS",
    "HISTORY_DIR",
    "MASS_COUNT",
    "Compared",
    "Difference",
    "History",
    "HistoryUnavailable",
    "Revision",
    "SyncStats",
    "Told",
    "access_of",
    "address_of",
    "edited_fields",
    "forget_history",
    "forget_others",
    "history_paths",
    "open_history",
    "revision_of",
    "storable",
    "view_of",
]
