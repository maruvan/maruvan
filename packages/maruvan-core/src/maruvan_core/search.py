"""Search within the captures of the storage (FR-SRCH-01, FR-SRCH-04, ADR-0030, ADR-0045).

The index is a SQLite FTS5 database in ``<storage>/search/index.sqlite``. It is derived
from the packages: every search first brings it up to date with the finished captures
(new ones are added, deleted ones dropped), and a damaged index or one of an older format
is built again. A storage that cannot be written keeps its index in the user cache. It
holds normalized entities: their title, text and author name, and as words of a column of
its own what the fields of a query name (:mod:`.query`).

Words are normalized (NFKC, case folded, ё as е) and stemmed with Snowball before they
reach the index: Russian for words in Cyrillic, English for words in Latin letters. The
index keeps the word as written next to its stem, because Snowball cuts some Russian forms
of one word to different stems ("архив" to "арх", "архивы" to "архив").

A document is a version of an entity: the same entity with the same content in several
captures of a project is stored once. A search returns one row per entity of a project
(``kind`` and ``native_id``), in its latest capture whose version matches.

What filters and facets need of a document is in ``facts``, a table of numbers only: a
search reads its row for every match, and the text of the documents only for the page that
it returns. One of the numbers names a group, the documents of the same project, kind,
platform and type: there are few of them, so they are counted once and the facets come from
the counts (NFR-PERF-08).

A saved PDF, DOCX, ODT or text is found by what is in it too (FR-SRCH-02, ADR-0046). That takes
long to read, so a document is in the index without its text first and waits in ``files``;
:func:`read_documents` adds the texts one by one. ``texts`` keeps them by the
SHA-256 of the file: the same file is read once, and a rebuild does not read it again.
"""

from __future__ import annotations

import contextlib
import errno
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Literal, NamedTuple, get_args

import platformdirs

from .chain import absent_id, chain_of, held_by, parent_folder
from .doctext import (
    READER,
    DocumentText,
    Format,
    TextReader,
    format_of,
    parts_of,
)
from .errors import MaruvanError, UsageError
from .exitcodes import ExitCode
from .export import MANIFEST, capture_dirs, find_capture, find_project, has_entities, iter_entities
from .file_types import TYPES
from .ids import CAPTURE_ID
from .query import (
    MAX_INDEXED_CHARS,
    Query,
    best_part,
    clean,
    day_of,
    end_of,
    entity_kinds,
    file_type_of,
    midnight,
    parse_query,
    places,
    snippet,
    tags_of,
    terms,
    tokens,
)
from .rebuilt import rebuilt_times
from .recorded import Contents, NotKept, Place, ReadingStopped, is_there, place_of
from .storage import Storage
from .wal import use_wal

INDEX_DIR = "search"
INDEX_FILE = "index.sqlite"
SCHEMA_VERSION = 6
"""Format of the index: an older index is built again, a newer one is refused (another
Maruvan may still use it)."""
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
TITLE_CHARS = 300
BUSY_TIMEOUT = 10.0
"""Seconds to wait for another process that updates the index, then search without
waiting for it."""
WEIGHTS = "4.0, 1.0, 1.0, 1.0, 0.0"
"""bm25 weights of the columns ``title``, ``body``, ``exact``, ``author`` and ``tags``."""
CACHE_KIB = 65536
"""Memory for the pages of the index that a search reads."""
KEPT_NUMBERS = 100_000
"""Numbers of groups and authors remembered while a capture is added."""
STOP_EVERY = 500
"""Entities between two questions whether to stop."""
READ_SECONDS = 10.0
"""How long a search reads documents before it answers without the texts of the others."""
NO_FILE = "the package does not have the file"
MAX_DOCUMENT = 1 << 30
"""Bytes of a document that is copied out of a WARC record to be read."""
WINDOW = 3
"""Lines of a page that a snippet looks at together."""
SEPARATOR = "\ue000"
"""Between title, text and author in the ``exact`` column: a private-use character that
FTS5 keeps as a token and queries never produce, so a phrase cannot run across them."""
RESULT = (
    *("entity_id", "capture_id", "collection", "project", "kind", "type", "platform", "url"),
    *("created_at", "title", "text", "author"),
)
"""Fields of a result as the index has them."""
CLEANED = ("kind", "platform", "created_at")
"""Other fields of a result that come from the entity: cleaned like its title."""
DAMAGED = (EOFError, ValueError, zlib.error, gzip.BadGzipFile)
"""Errors of an entities file that is damaged, not of one that could not be read now."""

REFUSED = frozenset({errno.EACCES, errno.EPERM, errno.EROFS})
"""Errors of a folder or file that cannot be written; the index then goes to the cache."""
FULL = frozenset({errno.ENOSPC, errno.EDQUOT})
"""Errors of a disk that has no room."""
REFUSED_BY_SQLITE = (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM)
"""SQLite's codes for the same: a read-only file, folder or disk."""
_SURROGATE = re.compile("[\ud800-\udfff]")

Sort = Literal["relevance", "newest", "oldest"]
SORTS: tuple[Sort, ...] = get_args(Sort)
FacetName = Literal["collection", "project", "kind", "platform", "type", "author", "year"]
FACETS: tuple[FacetName, ...] = get_args(FacetName)
FACET_VALUES = 50
"""Values of a facet that a search names, those with the most results first."""
GROUP = ("collection", "project", "kind", "platform", "type")
"""What the documents of a group have in common. A storage has few groups, so a search counts
them once and makes the facets of these fields from the counts."""
FIRST_YEAR = 1990
"""Years from here on are found by comparing, the ones before by the calendar of SQLite."""

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS captures (
        rel TEXT PRIMARY KEY,
        capture_id TEXT NOT NULL,
        collection TEXT NOT NULL,
        project TEXT NOT NULL,
        project_id TEXT,
        started_at TEXT,
        status TEXT,
        mtime_ns INTEGER NOT NULL,
        entities INTEGER NOT NULL,
        error TEXT,
        started INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS captures_id ON captures (capture_id)",
    """CREATE TABLE IF NOT EXISTS docs (
        id INTEGER PRIMARY KEY,
        collection TEXT NOT NULL,
        project TEXT NOT NULL,
        kind TEXT NOT NULL,
        native_id TEXT NOT NULL,
        version TEXT NOT NULL,
        platform TEXT,
        url TEXT,
        title TEXT,
        text TEXT,
        author TEXT,
        created_at TEXT,
        UNIQUE (collection, project, kind, native_id, version)
    )""",
    # platform and type are empty when there is none: UNIQUE takes every NULL for another value
    """CREATE TABLE IF NOT EXISTS groups (
        id INTEGER PRIMARY KEY,
        collection TEXT NOT NULL,
        project TEXT NOT NULL,
        kind TEXT NOT NULL,
        platform TEXT NOT NULL,
        type TEXT NOT NULL,
        UNIQUE (collection, project, kind, platform, type)
    )""",
    """CREATE TABLE IF NOT EXISTS authors (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE
    )""",
    # entity: the first document of the same entity, so all its versions have the number;
    # at: created_at in seconds; seen: when the latest capture with this version started
    """CREATE TABLE IF NOT EXISTS facts (
        doc INTEGER PRIMARY KEY,
        entity INTEGER NOT NULL,
        grp INTEGER NOT NULL,
        author INTEGER,
        at INTEGER,
        seen INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS facts_versions ON facts (entity) WHERE doc != entity",
    """CREATE TABLE IF NOT EXISTS occurrences (
        capture TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        doc INTEGER NOT NULL,
        PRIMARY KEY (capture, entity_id)
    ) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS occurrences_doc ON occurrences (doc)",
    "CREATE INDEX IF NOT EXISTS occurrences_entity ON occurrences (entity_id)",
    # the documents whose text is read; tags: the words of fts, which a change must give again
    """CREATE TABLE IF NOT EXISTS files (
        doc INTEGER PRIMARY KEY,
        sha256 TEXT NOT NULL,
        format TEXT NOT NULL,
        tags TEXT NOT NULL,
        waiting INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS files_waiting ON files (doc) WHERE waiting",
    "CREATE INDEX IF NOT EXISTS files_content ON files (sha256)",
    # where each capture has them: record is the place in a WARC file, which every capture
    # writes anew
    """CREATE TABLE IF NOT EXISTS places (
        doc INTEGER NOT NULL,
        capture TEXT NOT NULL,
        path TEXT NOT NULL,
        record TEXT,
        PRIMARY KEY (doc, capture)
    ) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS places_capture ON places (capture)",
    """CREATE TABLE IF NOT EXISTS texts (
        sha256 TEXT PRIMARY KEY,
        reader INTEGER NOT NULL,
        state TEXT NOT NULL,
        text BLOB
    )""",
)
FTS = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(title, body, exact, author, tags{options}, "
    "tokenize = 'unicode61 remove_diacritics 0')"
)
ADD_WORDS = "INSERT INTO fts (rowid, title, body, exact, author, tags) VALUES (?, ?, ?, ?, ?, ?)"
CONTENTLESS = ", content = '', contentless_delete = 1"
"""Keep only the inverted index, not a copy of the columns (SQLite 3.43 and newer); the
text for snippets is in ``docs``. Older SQLite keeps the copy."""


class SearchUnavailable(MaruvanError):
    """The SQLite of this Python has no FTS5."""

    exit_code = ExitCode.NEEDS_ACCESS


def _no_fts5(detail: str = "") -> SearchUnavailable:
    where = f" ({detail})" if detail else ""
    return SearchUnavailable(
        f"the SQLite of this Python has no full-text search (FTS5){where}; install Python "
        "from python.org or with uv, which include it"
    )


class SearchIndexFull(MaruvanError):
    """The disk has no room for the search index; a rebuild left the index as it was."""


class SearchIndexBusy(MaruvanError):
    """Another process holds the search index for a change longer than BUSY_TIMEOUT."""

    exit_code = ExitCode.CONFLICT


class SearchIndexChanged(UsageError):
    """The index is not the one that the first page of a search was read from."""


class _Stopped(Exception):
    """The index is wanted no more: a capture that was half added is taken back."""


Row = tuple[str, str, str, str, str]
"""The columns of the fts table."""
Progress = Callable[[dict[str, Any]], None]
"""Receives ``progress`` events (see machine-interface.md) while captures are indexed."""


# --- the index --------------------------------------------------------------------------


@dataclass(frozen=True)
class Filters:
    """What narrows a search besides its query (FR-SRCH-04). ``project`` is a name in
    ``collection``; ``since`` and ``until`` are days on the clock of this computer, the first
    and the last one."""

    collection: str | None = None
    project: str | None = None
    kind: str | None = None
    platform: str | None = None
    type: str | None = None
    author: str | None = None
    since: str | None = None
    until: str | None = None

    def check(self) -> None:
        for name, known in (("kind", entity_kinds()), ("type", TYPES)):
            value = getattr(self, name)
            if value is not None and value not in known:
                what = "entity kind" if name == "kind" else "file type"
                raise UsageError(f"unknown {what} {value!r}: use {', '.join(known)}")
        for day in (self.since, self.until):
            if day is not None:
                day_of(day)


@dataclass
class Matches:
    """One page of what the index found."""

    total: int
    rows: list[dict[str, Any]]
    state: str
    """The :meth:`SearchIndex.state` that they were read from."""
    facets: dict[FacetName, dict[str, Any]] | None = None


@dataclass
class SyncStats:
    """What bringing the index up to date did."""

    path: Path
    captures: int = 0
    added: int = 0
    removed: int = 0
    entities: int = 0
    busy: bool = False
    """Another process was updating the index: this search used it as it was."""
    errors: list[dict[str, str]] = field(default_factory=list)
    pending: int = 0
    """Finished captures that are not in the index as they are, for :meth:`SearchIndex.behind`."""
    unread: int = 0
    """Documents whose text the index does not know yet."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "captures": self.captures,
            "added": self.added,
            "removed": self.removed,
            "entities": self.entities,
            "busy": self.busy,
            "errors": self.errors,
            "unread_documents": self.unread,
        }


class Unread(NamedTuple):
    """A document that waits for its text."""

    doc: int
    sha256: str
    how: Format
    path: str
    """For who watches the work."""
    root: Path | None
    """The folder of a capture that has it, and where it is there."""
    place: Place | None
    there: bool
    """Whether a capture that has it is there: without ``place`` its package is damaged."""


class SearchIndex:
    """The search index of a storage. Open it, :meth:`sync`, then :meth:`search`."""

    fts_missing: str | None = None
    """Why this SQLite cannot use the fts table (no FTS5 module), if it cannot: searches and
    changes of the index then fail, reading what it knows (:meth:`locate`) does not."""

    def __init__(self, storage: Storage, *, cache: bool = False) -> None:
        if not storage.root.is_dir():
            raise UsageError(
                f"no storage at {storage.root}: nothing was captured there; check --storage "
                "or MARUVAN_STORAGE"
            )
        self.root = storage.root
        self._numbers: dict[tuple[str, ...], int] = {}
        self.path = cache_index_path(self.root) if cache else index_path(self.root)
        self.in_cache = self.path.parent == cache_folder(self.root)
        try:
            self.db = self._open()
        except (sqlite3.OperationalError, OSError) as exc:
            if not self.refused(exc):
                if _code(exc) == sqlite3.SQLITE_CANTOPEN:
                    # a passing error (no free file handles): not a reason for a second index
                    raise SearchUnavailable(
                        f"cannot open the search index {self.path}: {exc}"
                    ) from None
                raise
            self.path, self.in_cache = cache_index_path(self.root), True
            self.db = self._open()

    def refused(self, exc: BaseException) -> bool:
        """Whether ``exc`` means that the storage does not let the index be written in it: a
        read-only file, folder or disk. The index then lives in the user cache."""
        if self.in_cache:
            return False
        if isinstance(exc, OSError):
            return exc.errno in REFUSED
        code = _code(exc)
        if code in REFUSED_BY_SQLITE:
            return True
        # SQLite could not make the file: a folder that refuses it, or a passing error
        return code == sqlite3.SQLITE_CANTOPEN and _refuses_files(self.path.parent)

    def _open(self) -> sqlite3.Connection:
        try:
            return self._connect()
        except sqlite3.DatabaseError as exc:
            if not damaged_index(exc):
                raise
            # the index is derived from the packages, build it again
            self._drop()
            return self._connect()

    def __enter__(self) -> SearchIndex:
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
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise SearchUnavailable(
                    f"the search index {self.path} was made by a newer Maruvan (format "
                    f"{version}); update Maruvan, or delete {self.path.parent} to build it again"
                )
            if version not in (0, SCHEMA_VERSION):
                db.close()
                self._drop()
                db = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT, isolation_level=None)
            use_wal(db, BUSY_TIMEOUT)
            db.execute("PRAGMA synchronous = NORMAL")
            db.execute(f"PRAGMA cache_size = -{CACHE_KIB}")
            if version != SCHEMA_VERSION:
                self._create(db)
            db.execute("SELECT count(*) FROM captures").fetchone()
            self.fts_missing = _check_fts(db)
        except BaseException:
            db.close()
            raise
        return db

    def _create(self, db: sqlite3.Connection) -> None:
        db.execute("BEGIN IMMEDIATE")
        try:
            # another process may have made it while this one waited for the lock
            if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                _make_schema(db)
            db.execute("COMMIT")
        except sqlite3.OperationalError as exc:
            if db.in_transaction:
                db.execute("ROLLBACK")
            if "fts5" in str(exc):
                raise _no_fts5() from None
            raise
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise

    def _drop(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self.path}{suffix}").unlink(missing_ok=True)

    # --- bringing it up to date ----------------------------------------------------------

    def _compare(
        self, project_dir: Path | None, collection: str | None
    ) -> tuple[dict[str, tuple[Path, int]], list[str], list[str]]:
        """The finished captures with the time of each, those to index, and those of the index
        that are gone."""
        scope = self.scope(project_dir=project_dir, collection=collection)
        if project_dir is not None:
            projects = [project_dir]
        else:
            projects = sorted((self.root / "collections").glob(f"{collection or '*'}/projects/*"))
        found: dict[str, tuple[Path, int]] = {}
        rebuilt = rebuilt_times(self.root)  # entities of `maruvan normalize` (ADR-0036)
        for directory in projects:
            for capture in capture_dirs(directory):
                try:
                    mtime = (capture / MANIFEST).stat().st_mtime_ns
                except OSError:
                    continue  # deleted meanwhile
                name = CAPTURE_ID.search(capture.name)
                mtime = rebuilt.get(name.group(1), mtime) if name else mtime
                found[capture.relative_to(self.root).as_posix()] = (capture, mtime)
        known = dict(
            self.db.execute(
                "SELECT rel, mtime_ns FROM captures WHERE substr(rel, 1, ?) = ?",
                (len(scope), scope),
            ).fetchall()
        )
        todo = [rel for rel in sorted(found) if known.get(rel) != found[rel][1]]
        return found, todo, sorted(set(known) - set(found))

    def behind(self) -> SyncStats:
        """The index as it is, and how many captures :meth:`sync` would change in it."""
        _, todo, gone = self._compare(None, None)
        stats = self.stats()
        stats.pending = len(todo) + len(gone)
        return stats

    def sync(
        self,
        *,
        project_dir: Path | None = None,
        collection: str | None = None,
        progress: Progress | None = None,
        stop: Callable[[], bool] | None = None,
    ) -> SyncStats:
        """Add new and changed finished captures, drop deleted ones (FR-SRCH-06).

        ``project_dir`` or ``collection`` limit the work to their captures; ``progress``
        hears of each capture to index. When ``stop`` says so, the work ends with the
        captures that are done.
        """
        stats = SyncStats(self.path)
        found, todo, gone = self._compare(project_dir, collection)
        try:
            for rel in gone:
                with self._writing():
                    self._forget(rel)
                stats.removed += 1
            for done, rel in enumerate(todo):
                capture, mtime = found[rel]
                if progress is not None:
                    progress(
                        {
                            "event": "progress",
                            "phase": "search index",
                            "done": done,
                            "total": len(todo),
                            "current": rel,
                        }
                    )
                try:
                    stats.entities += self._add(rel, capture, mtime, stats, stop)
                except _Stopped:
                    break
                except (OSError, ValueError) as exc:
                    # could not be read now (a network drive, a lock, a damaged manifest):
                    # not recorded, so the next search tries it again
                    stats.errors.append({"capture": str(capture), "error": _describe(exc)})
                    continue
                stats.added += 1
            else:
                if project_dir is None and collection is None and (todo or gone):
                    with self._writing():  # what deleted captures had must not stay
                        self.db.execute(
                            "DELETE FROM texts WHERE sha256 NOT IN (SELECT sha256 FROM files)"
                        )
        except sqlite3.OperationalError as exc:
            if not _locked(exc):
                raise
            stats.busy = True
        stats.captures = self.db.execute("SELECT count(*) FROM captures").fetchone()[0]
        stats.unread = self.unread(project_dir, collection)
        return stats

    def rebuild(self, progress: Progress | None = None) -> SyncStats:
        """Empty the index and add every finished capture again (FR-SRCH-06, FR-STO-08).

        All of it is one transaction of this file, not a new file: other processes keep
        their connection and SQLite's locks, and read the old index until the new one is
        committed, so their searches neither see it half built nor index the captures
        themselves. An interrupted rebuild leaves the old index.
        """
        with self._writing():
            # virtual tables first: dropping one drops its shadow tables
            tables = self.db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' AND name != 'texts' "
                "ORDER BY sql LIKE 'CREATE VIRTUAL TABLE%' DESC, name"
            ).fetchall()
            for (table,) in tables:
                # the index was opened, so this SQLite can open (and drop) its fts table
                quoted = str(table).replace('"', '""')
                self.db.execute(f'DROP TABLE IF EXISTS "{quoted}"')
            _make_schema(self.db)
            self.db.execute("DELETE FROM texts WHERE state = 'failed'")  # to be tried again
            return self.sync(progress=progress)

    # --- the text of documents --------------------------------------------------------------

    def unread(self, project_dir: Path | None = None, collection: str | None = None) -> int:
        """How many documents of the scope wait for their text."""
        where, values = _of_documents(project_dir, collection)
        # asked after every document that is read, so without the table of texts if possible
        joined = "JOIN docs d ON d.id = f.doc" if values else ""
        row = self.db.execute(
            f"SELECT count(*) FROM files f {joined} WHERE {where}", values
        ).fetchone()
        return int(row[0])

    def documents(self) -> dict[str, int]:
        """How many documents there are, by what is known of their text."""
        found = {"read": 0, "empty": 0, "failed": 0, "unread": 0}
        for state, count in self.db.execute(
            "SELECT iif(f.waiting, 'unread', t.state), count(*) FROM files f "
            "LEFT JOIN texts t ON t.sha256 = f.sha256 GROUP BY 1"
        ):
            found[state] = count
        return found

    def next_document(
        self, after: int, project_dir: Path | None = None, collection: str | None = None
    ) -> Unread | None:
        """The next document of the scope that waits for its text, with its place in a capture
        that has it."""
        where, values = _of_documents(project_dir, collection)
        row = self.db.execute(
            f"SELECT f.doc, f.sha256, f.format FROM files f JOIN docs d ON d.id = f.doc "
            f"WHERE {where} AND f.doc > ? ORDER BY f.doc LIMIT 1",
            (*values, after),
        ).fetchone()
        if row is None:
            return None
        doc, sha256, how = row
        places = [
            ((self.root / str(rel)).resolve(), Place(str(path), record, sha256))
            for rel, path, record in self.db.execute(
                "SELECT capture, path, record FROM places WHERE doc = ?", (doc,)
            )
        ]
        root, place = next((one for one in places if is_there(*one)), (None, None))
        there = any((folder / MANIFEST).exists() for folder, _ in places)
        path = places[0][1].path if places else ""
        return Unread(doc, sha256, how, path, root, place, there)

    def keep_text(self, sha256: str, found: DocumentText) -> bool:
        """Put a text into the index, for every document that is this file. ``False``: the index
        cannot be changed now; it is of use without the texts that are missing."""
        waiting = self.db.execute(
            "SELECT f.doc, d.title, d.text, d.author, f.tags FROM files f "
            "JOIN docs d ON d.id = f.doc WHERE f.sha256 = ? AND f.waiting",
            (sha256,),
        ).fetchall()
        if not found.text:
            waiting = []  # the words stay as they are
        rows = [
            (doc, *_words(title, text, author, tags, found.text))
            for doc, title, text, author, tags in waiting
        ]
        try:
            with self._writing():
                self.db.execute(
                    "INSERT OR REPLACE INTO texts (sha256, reader, state, text) "
                    "VALUES (?, ?, ?, ?)",
                    (sha256, READER, found.state, _packed(found.text)),
                )
                for row in rows:
                    # another process may have read it, or dropped its capture, meanwhile
                    if self.db.execute(
                        "SELECT 1 FROM files WHERE doc = ? AND sha256 = ? AND waiting",
                        (row[0], sha256),
                    ).fetchone():
                        self.db.execute("DELETE FROM fts WHERE rowid = ?", (row[0],))
                        self.db.execute(ADD_WORDS, row)
                self.db.execute("UPDATE files SET waiting = 0 WHERE sha256 = ?", (sha256,))
        except sqlite3.OperationalError as exc:
            if _locked(exc) or self.refused(exc):
                return False
            raise
        return True

    def text_of(self, sha256: str) -> DocumentText | None:
        """The text of a file, if it was read."""
        row = self.db.execute(
            "SELECT state, text FROM texts WHERE sha256 = ? AND reader = ?", (sha256, READER)
        ).fetchone()
        return None if row is None else DocumentText(row[0], _unpacked(row[1]))

    def scope(self, *, project_dir: Path | None = None, collection: str | None = None) -> str:
        """The start of the ``rel`` of the captures of a project, a collection or all."""
        if project_dir is not None:
            return project_dir.relative_to(self.root).as_posix() + "/"
        return f"collections/{collection}/" if collection else "collections/"

    def _needs_fts(self) -> None:
        if self.fts_missing is not None:
            raise _no_fts5(self.fts_missing)

    def _writing(self, savepoint: str | None = None) -> _Transaction:
        """A write transaction, or a savepoint when ``savepoint`` is named or a transaction is
        open already (:meth:`rebuild` holds one for all the captures). Changes of the index
        may touch the fts table, so they need its module."""
        self._needs_fts()
        if savepoint is None and self.db.in_transaction:
            savepoint = "capture"
        return _Transaction(self.db, savepoint=savepoint)

    def _add(
        self,
        rel: str,
        capture: Path,
        mtime: int,
        stats: SyncStats,
        stop: Callable[[], bool] | None = None,
    ) -> int:
        manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
        parts = rel.split("/")  # collections/<collection>/projects/<project>/captures/<dir>
        collection, project = parts[1], parts[3]
        started = _seconds(manifest.get("started_at")) or 0
        count = 0
        error: str | None = None
        with self._writing():
            self._numbers.clear()  # a capture that was taken back took its numbers with it
            self._forget(rel)
            if has_entities(capture):
                try:
                    with self._writing("entities"):
                        for entity in iter_entities(capture):
                            count += self._add_entity(rel, collection, project, entity, started)
                            if stop is not None and count % STOP_EVERY == 0 and stop():
                                raise _Stopped
                except DAMAGED as exc:
                    # a damaged entities file: note it, keep the rest of the index; other
                    # read errors roll the capture back for the next search to try again
                    count, error = 0, _describe(exc)
                    stats.errors.append({"capture": str(capture), "error": error})
            self.db.execute(
                "INSERT INTO captures (rel, capture_id, collection, project, project_id, "
                "started_at, status, mtime_ns, entities, error, started) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rel,
                    str(manifest.get("capture_id") or capture.name.rsplit("-", 1)[-1]),
                    collection,
                    project,
                    (manifest.get("project") or {}).get("id"),
                    manifest.get("started_at"),
                    manifest.get("status"),
                    mtime,
                    count,
                    error,
                    started,
                ),
            )
        return count

    def _add_entity(
        self, rel: str, collection: str, project: str, entity: Any, started: int
    ) -> int:
        if not isinstance(entity, dict):
            return 0
        entity_id, kind = entity.get("id"), entity.get("kind")
        if not isinstance(entity_id, str) or not isinstance(kind, str):
            return 0
        entity_id, kind = _storable(entity_id), _storable(kind)
        native = entity.get("native_id")
        native_id = entity_id if native is None else _storable(str(native))
        title, text = _string(entity.get("title")), _string(entity.get("text"))
        author = entity.get("author")
        author_name = _string(author.get("name")) if isinstance(author, dict) else ""
        # `content_hash` is of the source: another version of Maruvan may read other text out
        # of the same source, so the text counts too (`maruvan normalize`, ADR-0036)
        content_hash = _optional(entity.get("content_hash")) or ""
        # an attachment says nothing of its content: another file is another version
        how = format_of(entity)
        place = place_of(entity) if how else None
        file = _storable(place.sha256) if place else ""
        version = hashlib.sha256(
            f"{content_hash}\0{title}\0{text}\0{author_name}\0{file}".encode()
        ).hexdigest()
        key = (collection, project, kind, native_id)
        versions = self.db.execute(
            "SELECT d.version, d.id, f.entity FROM docs d JOIN facts f ON f.doc = d.id "
            "WHERE d.collection = ? AND d.project = ? AND d.kind = ? AND d.native_id = ?",
            key,
        ).fetchall()
        doc = next((int(row[1]) for row in versions if row[0] == version), None)
        if doc is not None:
            self.db.execute("UPDATE facts SET seen = ? WHERE doc = ? AND seen < ?", (
                started, doc, started,
            ))  # fmt: skip
        else:
            platform, created = (
                _optional(entity.get("platform")),
                _optional(entity.get("created_at")),
            )
            cursor = self.db.execute(
                "INSERT INTO docs (collection, project, kind, native_id, version, "
                "platform, url, title, text, author, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    *(*key, version, platform, _optional(entity.get("url"))),
                    *(title or None, text or None, author_name or None, created),
                ),
            )
            doc = int(cursor.lastrowid or 0)
            group = (collection, project, kind, clean(platform or ""), file_type_of(entity) or "")
            author_name = clean(author_name)
            self.db.execute(
                "INSERT INTO facts (doc, entity, grp, author, at, seen) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    doc,
                    versions[0][2] if versions else doc,
                    self._number("groups", GROUP, group),
                    self._number("authors", ("name",), (author_name[:TITLE_CHARS],))
                    if author_name
                    else None,
                    _seconds(created),
                    started,
                ),
            )
            tags = " ".join(tags_of(entity))
            known = self.text_of(file) if how else None
            if how:
                self.db.execute(
                    "INSERT INTO files (doc, sha256, format, tags, waiting) VALUES (?, ?, ?, ?, ?)",
                    (doc, file, how, tags, known is None),
                )
            inside = known.text if known else ""
            self.db.execute(ADD_WORDS, (doc, *_words(title, text, author_name, tags, inside)))
        if place is not None:
            self.db.execute(
                "INSERT OR REPLACE INTO places (doc, capture, path, record) VALUES (?, ?, ?, ?)",
                (doc, rel, _storable(place.path), _optional(place.record)),
            )
        self.db.execute(
            "INSERT OR REPLACE INTO occurrences (capture, entity_id, doc) VALUES (?, ?, ?)",
            (rel, entity_id, doc),
        )
        return 1

    def _number(self, table: str, columns: tuple[str, ...], values: tuple[str, ...]) -> int:
        """The number of a group or of an author; it gets one when it has none."""
        key = (table, *values)
        known = self._numbers.get(key)
        if known is None:
            where = " AND ".join(f"{column} = ?" for column in columns)
            row = self.db.execute(f"SELECT id FROM {table} WHERE {where}", values).fetchone()
            if row is None:
                marks = ", ".join("?" * len(columns))
                added = self.db.execute(
                    f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({marks})", values
                )
                known = int(added.lastrowid or 0)
            else:
                known = int(row[0])
            if len(self._numbers) >= KEPT_NUMBERS:
                self._numbers.clear()
            self._numbers[key] = known
        return known

    def _forget(self, rel: str) -> None:
        """Drop a capture, and the versions of entities no other capture holds."""
        docs = [
            int(row[0])
            for row in self.db.execute(
                "SELECT DISTINCT doc FROM occurrences WHERE capture = ?", (rel,)
            )
        ]
        self.db.execute("DELETE FROM occurrences WHERE capture = ?", (rel,))
        self.db.execute("DELETE FROM places WHERE capture = ?", (rel,))
        self.db.execute("DELETE FROM captures WHERE rel = ?", (rel,))
        for start in range(0, len(docs), 500):
            chunk = docs[start : start + 500]
            marks = ", ".join("?" * len(chunk))
            orphans = [
                int(row[0])
                for row in self.db.execute(
                    f"SELECT id FROM docs WHERE id IN ({marks}) "
                    "AND NOT EXISTS (SELECT 1 FROM occurrences o WHERE o.doc = docs.id)",
                    chunk,
                )
            ]
            if orphans:
                marks = ", ".join("?" * len(orphans))
                self.db.execute(f"DELETE FROM fts WHERE rowid IN ({marks})", orphans)
                self.db.execute(f"DELETE FROM docs WHERE id IN ({marks})", orphans)
                self.db.execute(f"DELETE FROM facts WHERE doc IN ({marks})", orphans)
                self.db.execute(f"DELETE FROM files WHERE doc IN ({marks})", orphans)
            kept = sorted(set(chunk) - set(orphans))
            if kept:
                marks = ", ".join("?" * len(kept))
                self.db.execute(
                    "UPDATE facts SET seen = (SELECT max(c.started) FROM occurrences o "
                    "JOIN captures c ON c.rel = o.capture WHERE o.doc = facts.doc) "
                    f"WHERE doc IN ({marks})",
                    kept,
                )

    # --- reading -------------------------------------------------------------------------

    def search(
        self,
        query: Query,
        filters: Filters | None = None,
        *,
        capture_id: str | None = None,
        sort: Sort = "relevance",
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
        scope: str = "collections/",
        facets: bool = False,
    ) -> Matches:
        """One page of the entities that match, their number, and with ``facets`` how many
        there are of each kind, project and so on. A facet counts what every filter but its own
        leaves, so it says what another value of it would find."""
        self._needs_fts()
        filters = filters or Filters()
        score = f"bm25(fts, {WEIGHTS})" if query.ranked else "0.0"
        inside = (
            "WHERE EXISTS (SELECT 1 FROM occurrences o WHERE o.doc = h.doc AND o.capture IN "
            "(SELECT rel FROM captures WHERE capture_id = :capture))"
            if capture_id is not None
            else ""
        )
        order = {
            "relevance": "score, seen DESC, doc",
            "newest": "at IS NULL, at DESC, doc",
            "oldest": "at IS NULL, at, doc",
        }[sort if query.ranked or sort != "relevance" else "newest"]
        self.db.execute("BEGIN")  # one snapshot for the count, the page, the facets, the state
        try:
            # LIMIT keeps SQLite from flattening the scan of fts into the join, where bm25()
            # cannot run (MATERIALIZED does the same, but needs SQLite 3.35). The columns of a
            # group come from the row of max(): the version in the latest capture
            self.db.execute(
                f"""
                CREATE TEMP TABLE hits AS
                WITH h AS (
                    SELECT rowid AS doc, {score} AS score FROM fts WHERE fts MATCH :match
                    LIMIT -1 OFFSET 0
                )
                SELECT h.score, f.doc, f.entity, f.grp, f.author, f.at, max(f.seen) AS seen
                FROM h LEFT JOIN facts f ON f.doc = h.doc {inside} GROUP BY f.entity""",
                {"match": query.match, **({"capture": capture_id} if capture_id else {})},
            )
            if self.db.execute("SELECT 1 FROM temp.hits WHERE entity IS NULL").fetchone():
                raise _Unreadable("the index has words of documents that it does not know")
            conditions = _conditions(filters)
            groups = self._groups(conditions)
            where, values = _joined(conditions)
            found = self.db.execute(
                f"SELECT doc, entity FROM temp.hits {where} ORDER BY {order} LIMIT ? OFFSET ?",
                (*values, limit, offset),
            ).fetchall()
            return Matches(
                sum(count for group, count in groups if _fits(group, filters)),
                [self._result(doc, entity, query, capture_id) for doc, entity in found],
                self.state(scope),
                self._facets(filters, conditions, groups) if facets else None,
            )
        except sqlite3.OperationalError as exc:
            if "fts5" in str(exc):
                raise UsageError(f"cannot search for {query.text!r}: {exc}") from None
            raise
        finally:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")  # takes the temporary table with it

    def _groups(self, conditions: Conditions) -> list[tuple[Group, int]]:
        """How many hits each group has that the filters on other things leave."""
        where, values = _joined(conditions, "group")
        rows = self.db.execute(
            f"SELECT {', '.join(GROUP)}, found FROM (SELECT grp, count(*) AS found "
            f"FROM temp.hits {where} GROUP BY grp) JOIN groups ON id = grp",
            values,
        )
        return [(dict(zip(GROUP, row, strict=False)), row[-1]) for row in rows]

    def _facets(
        self, filters: Filters, conditions: Conditions, groups: list[tuple[Group, int]]
    ) -> dict[FacetName, dict[str, Any]]:
        """The values of each facet, those with the most results first and years in their
        order. A value that is chosen is there even when it finds nothing."""
        out: dict[FacetName, dict[str, Any]] = {}
        for name in ("collection", "project", "kind", "platform", "type"):
            # a project is in one collection: with its filter there would be no other one
            own = ("collection", "project") if name == "collection" else (name,)
            sums: dict[str, int] = {}
            for group, count in groups:
                if group[name] and _fits(group, filters, *own):
                    value = _facet_value(name, group)
                    sums[value] = sums.get(value, 0) + count
            chosen = getattr(filters, name)
            if chosen and name == "project":
                chosen = f"{filters.collection}/{chosen}"
            listed = sorted(sums.items(), key=lambda item: (-item[1], item[0]))
            out[name] = _facet(listed, chosen, sums.get(chosen, 0))
        out["author"] = self._authors(filters, conditions)
        where, values = _joined(conditions, "period")
        years = self.db.execute(
            f"SELECT {_year_of_hit()} AS year, count(*) FROM temp.hits {where} GROUP BY 1", values
        )
        known = ((f"{year:04}", count) for year, count in years if year is not None)
        listed = sorted(known, reverse=True)
        out["year"] = _facet(listed, None, 0, limit=len(listed))
        return out

    def _authors(self, filters: Filters, conditions: Conditions) -> dict[str, Any]:
        where, values = _joined(conditions, "author")
        rows = self.db.execute(
            f"SELECT name, found, count(*) OVER () FROM (SELECT author, count(*) AS found "
            f"FROM temp.hits {where} GROUP BY 1) JOIN authors ON id = author "
            "ORDER BY found DESC, name LIMIT ?",
            (*values, FACET_VALUES),
        ).fetchall()
        chosen, count = _author_of(filters), 0
        if chosen and chosen not in (name for name, _, _ in rows):
            where, values = _joined(conditions)
            (count,) = self.db.execute(f"SELECT count(*) FROM temp.hits {where}", values).fetchone()
        listed = [(name, found) for name, found, _ in rows]
        return _facet(listed, chosen, count, total=rows[0][2] if rows else 0)

    def _result(
        self, doc: int, entity: int, query: Query, capture_id: str | None
    ) -> dict[str, Any]:
        """A document with the latest capture that has it."""
        row = self.db.execute(
            "SELECT o.entity_id, c.capture_id, d.collection, d.project, d.kind, "
            "nullif(g.type, ''), d.platform, d.url, d.created_at, d.title, d.text, d.author, "
            "t.text FROM docs d JOIN facts f ON f.doc = d.id JOIN groups g ON g.id = f.grp "
            "JOIN occurrences o ON o.doc = d.id JOIN captures c ON c.rel = o.capture "
            "LEFT JOIN files x ON x.doc = d.id AND NOT x.waiting "
            "LEFT JOIN texts t ON t.sha256 = x.sha256 "
            "WHERE d.id = ? AND (?2 IS NULL OR c.capture_id = ?2) "
            "ORDER BY c.started DESC, c.rel DESC LIMIT 1",
            (doc, capture_id),
        ).fetchone()
        versions = [doc]
        others = self.db.execute(
            "SELECT doc FROM facts WHERE entity = ?1 AND doc != entity "
            "UNION SELECT doc FROM facts WHERE doc = ?1",
            (entity,),
        ).fetchall()
        if len(others) > 1:  # versions of one entity: which of them have the words
            marks = ", ".join("?" * len(others))
            versions = [
                one
                for (one,) in self.db.execute(
                    f"SELECT rowid FROM fts WHERE fts MATCH ? AND rowid IN ({marks})",
                    (query.match, *(one for (one,) in others)),
                )
            ]
        marks = ", ".join("?" * len(versions))
        captures = 1
        if capture_id is None:
            (captures,) = self.db.execute(
                f"SELECT count(DISTINCT capture) FROM occurrences WHERE doc IN ({marks})", versions
            ).fetchone()
        found = dict(zip(RESULT, row[:-1], strict=True))
        found["text"], page = _passage(found["text"], _unpacked(row[-1]), query)
        return {**found, "page": page, "captures": captures}

    def entities_of(self, rel: str, query: Query) -> list[str]:
        """Ids of the entities of one capture that match, in no order. ``rel`` is the folder
        of the capture in the storage."""
        self._needs_fts()
        try:
            rows = self.db.execute(
                """
                WITH hits AS (
                    SELECT rowid AS doc FROM fts WHERE fts MATCH ? LIMIT -1 OFFSET 0
                )
                SELECT o.entity_id FROM hits h JOIN occurrences o ON o.doc = h.doc
                WHERE o.capture = ?""",
                (query.match, rel),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if "fts5" in str(exc):
                raise UsageError(f"cannot search for {query.text!r}: {exc}") from None
            raise
        return [str(entity_id) for (entity_id,) in rows]

    def has(self, rel: str) -> bool:
        """Whether a capture is in the index."""
        row = self.db.execute("SELECT 1 FROM captures WHERE rel = ?", (rel,)).fetchone()
        return row is not None

    def summary(self, rel: str, entity_id: str) -> dict[str, Any] | None:
        """``kind`` and ``url`` of an entity of a capture."""
        row = self.db.execute(
            "SELECT d.kind, d.url FROM occurrences o JOIN docs d ON d.id = o.doc "
            "WHERE o.capture = ? AND o.entity_id = ?",
            (rel, entity_id),
        ).fetchone()
        return None if row is None else {"kind": row[0], "url": row[1]}

    def twin(self, rel: str, entity_id: str) -> str | None:
        """The entity of a capture that is the same object as this entity of another capture of
        its project."""
        row = self.db.execute(
            "SELECT here.entity_id FROM occurrences there JOIN docs d ON d.id = there.doc "
            "JOIN docs same ON same.collection = d.collection AND same.project = d.project "
            "AND same.kind = d.kind AND same.native_id = d.native_id "
            "JOIN occurrences here ON here.doc = same.id AND here.capture = ? "
            "WHERE there.entity_id = ? LIMIT 1",
            (rel, entity_id),
        ).fetchone()
        return None if row is None else str(row[0])

    def key_of(self, entity_id: str) -> tuple[str, str] | None:
        """``kind`` and ``native_id`` of an entity of any capture."""
        row = self.db.execute(
            "SELECT d.kind, d.native_id FROM occurrences o JOIN docs d ON d.id = o.doc "
            "WHERE o.entity_id = ? LIMIT 1",
            (entity_id,),
        ).fetchone()
        return None if row is None else (str(row[0]), str(row[1]))

    def state(self, scope: str = "collections/") -> str:
        """A short token that changes whenever a capture of ``scope`` (see :meth:`scope`) is
        added to the index or dropped, and when the index is rebuilt: the tables made again
        change the schema version of the file, while the rows may come back the same.

        The text of a document does not change it. They come in one after the other for as long
        as there are any, and no list would have a second page until then; a result may be on
        two pages or on none meanwhile."""
        row = self.db.execute(
            "SELECT count(*), total(mtime_ns), max(rowid) FROM captures "
            "WHERE substr(rel, 1, ?) = ?",
            (len(scope), scope),
        ).fetchone()
        schema = self.db.execute("PRAGMA schema_version").fetchone()[0]
        return hashlib.sha256(repr((scope, *row, schema)).encode()).hexdigest()[:12]

    def stats(self) -> SyncStats:
        """The index as it is, without bringing it up to date."""
        count = self.db.execute("SELECT count(*) FROM captures").fetchone()[0]
        return SyncStats(self.path, captures=int(count), unread=self.unread())

    def locate(self, entity_id: str) -> Path | None:
        """The latest capture that holds an entity, if the index knows it."""
        row = self.db.execute(
            "SELECT c.rel FROM occurrences o JOIN captures c ON c.rel = o.capture "
            "WHERE o.entity_id = ? ORDER BY c.started_at DESC LIMIT 1",
            (entity_id,),
        ).fetchone()
        if row is None:
            return None
        path = self.root / str(row[0])
        return path if (path / MANIFEST).exists() else None


class _Unreadable(sqlite3.DatabaseError):
    """The fts table of the index cannot be opened by this SQLite (:func:`_check_fts`), or it
    does not fit the other tables, as SQLite does not notice every damage itself: the index is
    handled as a damaged one (:func:`damaged_index`)."""


class _Transaction:
    """``BEGIN IMMEDIATE`` … ``COMMIT``, or the savepoint ``savepoint`` inside a
    transaction."""

    def __init__(self, db: sqlite3.Connection, *, savepoint: str | None = None) -> None:
        self.db = db
        self.savepoint = savepoint

    def __enter__(self) -> None:
        self.db.execute(f"SAVEPOINT {self.savepoint}" if self.savepoint else "BEGIN IMMEDIATE")

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if not self.db.in_transaction:
            # SQLite rolled the whole transaction back by itself (a full disk, an I/O
            # error): its error is the one to report, not a ROLLBACK that has nothing to undo
            if exc_type is None:
                raise sqlite3.OperationalError("SQLite rolled the transaction back")
            return
        if self.savepoint:
            if exc_type is not None:
                self.db.execute(f"ROLLBACK TO {self.savepoint}")
            self.db.execute(f"RELEASE {self.savepoint}")
        elif exc_type is None:
            try:
                self.db.execute("COMMIT")
            except sqlite3.Error:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise
        else:
            self.db.execute("ROLLBACK")


def _check_fts(db: sqlite3.Connection) -> str | None:
    """Whether this SQLite can open the full-text table of the index. An FTS5 table made by
    a newer SQLite, with an option this one does not know, cannot be read, changed or
    dropped: such an index is damaged for this SQLite and made again. A SQLite without
    the module itself (a Python without FTS5) leaves the index for one that has it: the
    error is returned, for the work that needs the table (:attr:`SearchIndex.fts_missing`)."""
    try:
        db.execute("SELECT 1 FROM fts LIMIT 0").fetchall()
    except sqlite3.OperationalError as exc:
        if "no such module" in str(exc):
            return str(exc)
        if _code(exc) != sqlite3.SQLITE_ERROR:
            raise  # busy, I/O: for the caller
        raise _Unreadable(str(exc)) from exc
    return None


def _make_schema(db: sqlite3.Connection) -> None:
    """The tables of the index, in the transaction of the caller."""
    for statement in SCHEMA:
        db.execute(statement)
    try:
        db.execute(FTS.format(options=CONTENTLESS))
    except sqlite3.OperationalError as exc:
        if "fts5" in str(exc) and "no such module" in str(exc):
            raise
        db.execute(FTS.format(options=""))
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def user_cache_root() -> Path:
    return platformdirs.user_cache_path("maruvan", appauthor=False)


def index_path(root: Path) -> Path:
    """``<storage>/search/index.sqlite``, or :func:`cache_index_path` when the storage
    refuses the ``search`` folder (an archive on a read-only disk or share).

    Whether the index itself can be written there is learned from SQLite
    (:meth:`SearchIndex.refused`), never by opening a file of the index: closing it would
    drop the POSIX locks that SQLite holds on that file in this process
    (https://www.sqlite.org/howtocorrupt.html, 2.2), and a test file on every search is a
    sync event in Dropbox. ``os.access`` is not asked: on Windows and on many shares it says
    yes where writes are refused.
    """
    folder = root / INDEX_DIR
    try:
        folder.mkdir(exist_ok=True)
    except OSError as exc:
        if exc.errno in REFUSED:
            return cache_index_path(root)
        raise SearchUnavailable(f"cannot make the search index folder {folder}: {exc}") from None
    return folder / INDEX_FILE


def cache_folder(root: Path) -> Path:
    """The folder of the index of a storage that cannot be written, in the user cache."""
    key = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]
    return user_cache_root() / INDEX_DIR / key


def cache_index_path(root: Path) -> Path:
    """The index of a storage that cannot be written; its folder is made."""
    folder = cache_folder(root)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SearchUnavailable(
            f"cannot write the search index to {root / INDEX_DIR} or {folder}: {exc}"
        ) from None
    return folder / INDEX_FILE


def _refuses_files(folder: Path) -> bool:
    """Whether ``folder`` refuses a new file. Asked only after SQLite could not make the
    index there, to tell a read-only folder from a passing error."""
    try:
        handle, name = tempfile.mkstemp(prefix=".write-test-", dir=folder)
    except OSError as exc:
        return exc.errno in REFUSED
    os.close(handle)
    os.unlink(name)
    return False


def cache_in_use(root: Path) -> bool:
    """Whether the index of the storage lives in the user cache: from the first search the
    storage refused until one that finds that SQLite can change the index in the storage
    again (:func:`_storage_takes_writes`), which removes the copy."""
    return (cache_folder(root) / INDEX_FILE).exists()


def _storage_takes_writes(root: Path, *, wait: bool = False) -> bool:
    """Whether SQLite can change the index in the storage. Asked only while the index lives
    in the user cache, by beginning a change and rolling it back: SQLite opens and closes
    the files itself, so the locks of the process stay, and nothing reaches the disk. An
    index another process is changing (busy) is not taken for a writable one this time; a
    damaged one is, so that the storage builds it again (or, when the folder refuses that,
    sends the work back to the cache). With ``wait``, a busy index is waited for like any
    write, and still busy raises the error: work that must reach the index the next search
    uses (a rebuild) cannot go to a copy that search would drop."""
    folder = root / INDEX_DIR
    try:
        folder.mkdir(exist_ok=True)
        db = sqlite3.connect(
            folder / INDEX_FILE, timeout=BUSY_TIMEOUT if wait else 0, isolation_level=None
        )
    except (OSError, sqlite3.Error):
        return False
    try:
        version = int(db.execute("PRAGMA user_version").fetchone()[0])
        db.execute("BEGIN IMMEDIATE")
        db.execute(f"PRAGMA user_version = {version}")
    except sqlite3.DatabaseError as exc:
        if wait and _code(exc) == sqlite3.SQLITE_BUSY:
            raise
        return damaged_index(exc)
    except sqlite3.Error:
        return False
    finally:
        with contextlib.suppress(sqlite3.Error):
            if db.in_transaction:
                db.execute("ROLLBACK")
        db.close()
    return True


def _code(exc: BaseException) -> int:
    return int(getattr(exc, "sqlite_errorcode", 0)) & 0xFF


def damaged_index(exc: sqlite3.DatabaseError) -> bool:
    """The index file is corrupt or not a database (not a lock or a full disk), or holds a
    table this SQLite cannot open."""
    if isinstance(exc, _Unreadable):
        return True
    return _code(exc) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def _using_index[T](
    storage: Storage,
    work: Callable[[SearchIndex], T],
    *,
    cache: bool = False,
    wait: bool = False,
) -> T:
    """Run ``work`` on the index of the storage, or on the one in the user cache.

    An index found damaged on the way is built again once. SQLite opens a file it may not
    write for reading, so a read-only index serves the work as it is until it must change:
    then the work runs again on the index in the user cache. While that copy is in use, the
    work starts on it, so a storage is not read twice per search; the storage takes over
    again, and the copy is removed, only once SQLite can change the index there. A read-only
    index that needed no change proves nothing: removing the copy then would make the next
    search build it again from all the captures. ``wait``: see :func:`_storage_takes_writes`.
    """
    moved_back = False
    if not cache and cache_in_use(storage.root):
        cache = not _storage_takes_writes(storage.root, wait=wait)
        moved_back = not cache
    rebuilt = False
    while True:
        index = SearchIndex(storage, cache=cache)
        try:
            result = work(index)
        except sqlite3.DatabaseError as exc:
            index.close()
            if damaged_index(exc) and not rebuilt:
                rebuilt = True
                try:
                    index._drop()
                except OSError as error:
                    if not index.refused(error):
                        raise
                    cache = True
                continue
            if not (isinstance(exc, sqlite3.OperationalError) and index.refused(exc)):
                raise
            cache = True
            continue
        index.close()
        if moved_back and not index.in_cache:
            shutil.rmtree(cache_folder(storage.root), ignore_errors=True)
        return result


Group = dict[str, str]
"""The values that the documents of a group have in common, by the names of ``GROUP``."""
Conditions = dict[str, tuple[str, list[Any]]]
"""SQL for a row of ``hits`` with its values: of the ``group``, the ``author``, the
``period``."""


def _author_of(filters: Filters) -> str | None:
    """The author of the filter as the index has names."""
    return clean(filters.author)[:TITLE_CHARS] if filters.author else None


def _conditions(filters: Filters) -> Conditions:
    """What the filters want of a row of ``hits``."""
    found: Conditions = {}
    wanted = {name: value for name in GROUP if (value := getattr(filters, name))}
    if wanted:
        text = " AND ".join(f"{name} = ?" for name in wanted)
        found["group"] = f"grp IN (SELECT id FROM groups WHERE {text})", [*wanted.values()]
    author = _author_of(filters)
    if author:
        found["author"] = "author = (SELECT id FROM authors WHERE name = ?)", [author]
    days: list[tuple[str, int]] = []
    if filters.since:
        days.append(("at >= ?", midnight(day_of(filters.since))))
    if filters.until:
        days.append(("at < ?", end_of(day_of(filters.until))))
    if days:
        found["period"] = " AND ".join(text for text, _ in days), [second for _, second in days]
    return found


def _joined(conditions: Conditions, without: str = "") -> tuple[str, list[Any]]:
    """The ``WHERE`` of all conditions but one."""
    kept = [one for name, one in conditions.items() if name != without]
    text = " AND ".join(text for text, _ in kept)
    return f"WHERE {text}" if text else "", [value for _, values in kept for value in values]


def _fits(group: Group, filters: Filters, *without: str) -> bool:
    """Whether a group passes the filters on its fields, but for some of them."""
    return all(
        name in without or not getattr(filters, name) or getattr(filters, name) == group[name]
        for name in GROUP
    )


def _facet_value(name: str, group: Group) -> str:
    # other collections have projects of the same name
    return f"{group['collection']}/{group['project']}" if name == "project" else group[name]


def _facet(
    listed: list[tuple[str, int]],
    chosen: str | None,
    count: int,
    *,
    total: int | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """The first values of a facet, and the chosen one with its ``count`` if it is not there."""
    total = len(listed) if total is None else total
    shown = listed[: FACET_VALUES if limit is None else limit]
    if chosen and chosen not in (value for value, _ in shown):
        shown.append((chosen, count))
        total += not count
    return {"total": total, "values": [{"value": value, "count": n} for value, n in shown]}


def _year_of_hit() -> str:
    """SQL for the year of ``at`` on the clock of this computer. SQLite asks its calendar for
    every row, which takes longer than all the other facets; comparing with the first seconds of
    the years needs five steps."""

    def among(first: int, last: int) -> str:
        if first == last:
            return str(first)
        middle = (first + last + 1) // 2
        return (
            f"CASE WHEN at < {midnight(date(middle, 1, 1))} THEN {among(first, middle - 1)} "
            f"ELSE {among(middle, last)} END"
        )

    last = datetime.now().year + 1
    begin, end = midnight(date(FIRST_YEAR, 1, 1)), midnight(date(last + 1, 1, 1))
    return (
        f"CASE WHEN at >= {begin} AND at < {end} THEN {among(FIRST_YEAR, last)} "
        "ELSE CAST(strftime('%Y', at, 'unixepoch', 'localtime') AS INTEGER) END"
    )


def _seconds(value: Any) -> int | None:
    """A time of an entity as a number, so that times with other offsets compare."""
    if not isinstance(value, str):
        return None
    try:
        time = datetime.fromisoformat(value)
        return int((time if time.tzinfo else time.replace(tzinfo=UTC)).timestamp())
    except (ValueError, OverflowError):
        return None


def _describe(exc: BaseException) -> str:
    name = "zlib.error" if isinstance(exc, zlib.error) else type(exc).__name__
    return f"{name}: {exc}"


def _string(value: Any) -> str:
    return _storable(value[:MAX_INDEXED_CHARS]) if isinstance(value, str) else ""


def _words(title: str | None, text: str | None, author: str | None, tags: str, inside: str) -> Row:
    """What the fts table has of a document, with the text ``inside`` its file."""
    title, text, author = title or "", text or "", author or ""
    parts = [title, text, author, *([inside] if inside else [])]
    return (
        terms(title),
        terms(f"{text} {author} {inside}"),
        f" {SEPARATOR} ".join(" ".join(tokens(part)) for part in parts),
        " ".join(tokens(author)),
        tags,
    )


def _packed(text: str) -> bytes | None:
    return zlib.compress(text.encode()) if text else None


def _unpacked(data: bytes | None) -> str:
    return zlib.decompress(data).decode() if data else ""


def _of_documents(project_dir: Path | None, collection: str | None) -> tuple[str, list[str]]:
    """SQL for the documents ``f`` of the scope that wait for their text."""
    wanted = {"collection": collection}
    if project_dir is not None:
        wanted = {"collection": project_dir.parents[1].name, "project": project_dir.name}
    given = {name: value for name, value in wanted.items() if value}
    return " AND ".join(["f.waiting", *(f"d.{name} = ?" for name in given)]), [*given.values()]


def _passage(text: str | None, inside: str, query: Query) -> tuple[str | None, int | None]:
    """What a result shows of an entity: its own text, or the place in its file that has the
    most of the query, with the number of the page if the file has pages."""
    if not inside or (text and next(places(text, query), None)):
        return text, None
    parts, paged = parts_of(inside)
    best = best_part(parts, query)
    if best is None:
        return text or parts[0], None
    lines = parts[best].split("\n")
    windows = ["\n".join(lines[start : start + WINDOW]) for start in range(len(lines))]
    first = best_part(windows, query) or 0
    return "\n".join(lines[first:]), best + 1 if paged else None


def _locked(exc: sqlite3.OperationalError) -> bool:
    return "locked" in str(exc) or "busy" in str(exc)


def _optional(value: Any) -> str | None:
    return _storable(value) if isinstance(value, str) and value else None


def _storable(text: str) -> str:
    """Text SQLite can store: a lone surrogate (from a JSON escape such as ``\\udc80``)
    cannot be encoded as UTF-8, so it becomes U+FFFD."""
    return _SURROGATE.sub("\ufffd", text) if _SURROGATE.search(text) else text


# --- the commands -----------------------------------------------------------------------


@dataclass
class Found:
    """What a search of the storage found, for the command and for the interface."""

    query: Query
    matches: Matches
    stats: SyncStats
    next_cursor: str | None


def find(
    storage: Storage,
    query: str,
    filters: Filters | None = None,
    *,
    capture: str | None = None,
    sort: Sort = "relevance",
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
    facets: bool = False,
    sync: bool = True,
) -> Found:
    """Search the entities of the storage (FR-SRCH-02, FR-SRCH-04).

    The project of ``filters`` may come without its collection when no other has the name.
    ``capture`` is an id, a path, or a project name for its latest capture. ``cursor`` is the
    ``next_cursor`` of the previous page. The first page brings the index up to date, unless
    ``sync`` is false: then it is read as it is, and the stats say how much is missing. The
    next pages read the index of the first one, and fail with :class:`SearchIndexChanged` when
    it changed meanwhile, so that a page neither repeats nor skips a result.
    """
    parsed = parse_query(query)
    filters = filters or Filters()
    filters.check()
    if sort not in SORTS:
        raise UsageError(f"unknown order {sort!r}: use {', '.join(SORTS)}")
    offset, token = _cursor(cursor)
    limit = max(1, min(limit, MAX_LIMIT))
    project_dir: Path | None = None
    if filters.project:
        project_dir = find_project(storage, filters.project, filters.collection)
    capture_id: str | None = None
    if capture:
        capture_path = find_capture(storage, capture, filters.collection)
        root = storage.root.resolve()
        if not capture_path.resolve().is_relative_to(root):
            raise UsageError(f"{capture} is not a capture of the storage {storage.root}")
        manifest = json.loads((capture_path / MANIFEST).read_text(encoding="utf-8"))
        capture_id = str(manifest["capture_id"])
        rel = capture_path.resolve().relative_to(root)
        project_dir = project_dir or storage.root / rel.parents[1]
    if project_dir is not None:
        filters = replace(filters, collection=project_dir.parents[1].name, project=project_dir.name)
    # facets count what is in other projects too, so the whole index has to be up to date
    part = None if facets else project_dir
    collection = None if facets else filters.collection

    def work(index: SearchIndex) -> tuple[SyncStats, Matches]:
        if token is not None:
            stats = index.stats()
        elif sync:
            stats = index.sync(project_dir=part, collection=collection)
        else:
            stats = index.behind()
        matches = index.search(
            parsed,
            filters,
            capture_id=capture_id,
            sort=sort,
            limit=limit,
            offset=offset,
            scope=index.scope(project_dir=part, collection=collection),
            facets=facets,
        )
        return stats, matches

    # the next pages read the index of the first one, wherever it was
    later = token is not None and cache_in_use(storage.root)
    stats, matches = _using_index(storage, work, cache=later)
    if token is None and sync and stats.unread:
        left = read_documents(
            storage, project_dir=part, collection=collection, seconds=READ_SECONDS
        )
        if left < stats.unread:
            _, matches = _using_index(storage, work)
            stats.unread = left
    if token is not None and matches.state != token:
        raise SearchIndexChanged(
            "the search index changed since the first page (a capture in the scope of the "
            "search was added or removed, or the index was rebuilt); search again without a "
            "cursor"
        )
    end = offset + len(matches.rows)
    more = f"{end}:{matches.state}" if end < matches.total else None
    return Found(parsed, matches, stats, more)


def search(
    storage: Storage,
    query: str,
    *,
    project: str | None = None,
    collection: str | None = None,
    kind: str | None = None,
    platform: str | None = None,
    type: str | None = None,
    author: str | None = None,
    since: str | None = None,
    until: str | None = None,
    capture: str | None = None,
    sort: Sort = "relevance",
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
    facets: bool = False,
) -> dict[str, Any]:
    """:func:`find` as the document of ``maruvan search --json``."""
    filters = Filters(collection, project, kind, platform, type, author, since, until)
    found = find(
        storage,
        query,
        filters,
        capture=capture,
        sort=sort,
        limit=limit,
        cursor=cursor,
        facets=facets,
    )
    results = []
    for row in found.matches.rows:
        text, title = row.pop("text"), row.pop("title")
        author_name, url = row.pop("author"), row.pop("url")
        results.append(
            {
                **row,
                **{key: clean(row[key]) if row[key] else None for key in CLEANED},
                "url": clean(url) if url else None,
                "title": clean(title)[:TITLE_CHARS] if title else None,
                "author": clean(author_name)[:TITLE_CHARS] if author_name else None,
                "snippet": snippet(text, found.query) or snippet(title, found.query),
            }
        )
    return {
        "query": query,
        "total": found.matches.total,
        "results": results,
        **({"facets": found.matches.facets} if facets else {}),
        "next_cursor": found.next_cursor,
        "index": found.stats.to_dict(),
    }


def update(
    storage: Storage,
    *,
    progress: Progress | None = None,
    stop: Callable[[], bool] | None = None,
) -> SyncStats:
    """Bring the index up to date before somebody searches (FR-SRCH-06)."""
    return _using_index(storage, lambda index: index.sync(progress=progress, stop=stop))


def read_documents(
    storage: Storage,
    *,
    project_dir: Path | None = None,
    collection: str | None = None,
    seconds: float | None = None,
    progress: Progress | None = None,
    stop: Callable[[], bool] | None = None,
    reader: TextReader | None = None,
) -> int:
    """Add the texts of the documents that wait for them to the index, one by one: that takes
    long, and other processes change the index meanwhile. ``seconds`` ends the work after the
    document that it falls on. Returns how many documents still wait.

    The index is not open while a document is read: the system ends a process that touches the
    index of a disk that is gone (FR-STO-14)."""

    def waiting(index: SearchIndex) -> int:
        return index.unread(project_dir, collection)

    unread = total = _using_index(storage, waiting)
    until = None if seconds is None else time.monotonic() + seconds
    after = 0
    stopped = stop or (lambda: False)
    with TextReader() as own, Contents(stop=stopped) as contents:
        while unread and not stopped():
            if until is not None and time.monotonic() >= until:
                break
            found = _using_index(storage, _next_after(after, project_dir, collection))
            if found is None:
                break
            after = found.doc
            if progress is not None:
                progress(
                    {
                        "event": "progress",
                        "phase": "text of documents",
                        "done": total - unread,
                        "total": total,
                        "current": found.path,
                    }
                )
            if found.root is not None and found.place is not None:
                try:
                    text = _text_at(contents, reader or own, found.root, found.place, found.how)
                except ReadingStopped:
                    break
                if text is None:
                    continue
            elif found.there:
                text = DocumentText("failed", error=NO_FILE)
            else:
                continue  # its disk is gone, or somebody deleted the capture just now
            if not _using_index(storage, _keeping(found.sha256, text)):
                break
            unread = _using_index(storage, waiting)
    return unread


def _next_after(
    after: int, project_dir: Path | None, collection: str | None
) -> Callable[[SearchIndex], Unread | None]:
    return lambda index: index.next_document(after, project_dir, collection)


def _keeping(sha256: str, text: DocumentText) -> Callable[[SearchIndex], bool]:
    return lambda index: index.keep_text(sha256, text)


def _text_at(
    contents: Contents, reader: TextReader, root: Path, place: Place, how: Format
) -> DocumentText | None:
    """The text of a document at its place; ``None`` when it cannot be read now."""
    try:
        source = contents.file(root, place, MAX_DOCUMENT)
    except NotKept:
        return DocumentText("failed", error=NO_FILE)
    except MaruvanError as exc:
        return DocumentText("failed", error=str(exc))
    except OSError as exc:
        if exc.errno in FULL or not (root / MANIFEST).exists():
            return None  # no room for the copy, or the disk of the storage is gone
        return DocumentText("failed", error=_describe(exc))
    return reader.read(source, how)


def document_text(
    storage: Storage, capture: Path, entity: dict[str, Any], *, read: bool = True
) -> DocumentText | None:
    """The text of the saved file of an entity, as the search has it; if it has not, it is read
    now, or ``unread``. ``None``: the entity has no file whose text is searched."""
    how, place = format_of(entity), place_of(entity)
    if how is None or place is None:
        return None
    found = _using_index(storage, lambda index: index.text_of(place.sha256))
    if found is None and not read:
        return DocumentText("unread")
    if found is None:
        with TextReader() as reader, Contents() as contents:
            found = _text_at(contents, reader, capture.resolve(), place, how)
    return found or DocumentText("unread")


def matching_entities(storage: Storage, capture: Path, query: Query) -> list[str]:
    """Ids of the entities of one capture of the storage that match, all of them and in no
    order: the filter of a viewer (FR-VIEW-25). The words match as in :func:`search`."""
    rel = capture.relative_to(storage.root).as_posix()

    def work(index: SearchIndex) -> list[str]:
        stats = index.sync(project_dir=capture.parents[1])
        if stats.busy and not index.has(rel):
            raise SearchIndexBusy(
                "the search index is taking in other captures, and this one is not in it yet; "
                "search again in a moment"
            )
        found = index.entities_of(rel, query)
        for one in chain_of(capture).members[1:]:  # which have what did not change
            found += index.entities_of(one.folder.relative_to(storage.root).as_posix(), query)
        return found

    return _using_index(storage, work)


def entity_summary(storage: Storage, capture: Path, entity_id: str) -> dict[str, Any] | None:
    """``kind`` and ``url`` of an entity of a finished capture; None when it has no such
    entity. The index knows them without reading the capture, unless it is not in it yet."""
    rel = capture.relative_to(storage.root).as_posix()

    def work(index: SearchIndex) -> tuple[bool, dict[str, Any] | None]:
        return index.has(rel), index.summary(rel, entity_id)

    indexed, found = _using_index(storage, work)
    if indexed or not has_entities(capture):
        return found
    for entity in readable_entities(capture):
        if entity.get("id") == entity_id:
            return {"kind": entity.get("kind"), "url": entity.get("url")}
    return None


def entity_twin(
    storage: Storage, capture: Path, entity_id: str
) -> tuple[str, dict[str, Any]] | None:
    """The entity of a finished capture that is the same page, message or file as this entity of
    another capture of the project, and its ``kind`` and ``url``. None when the capture has none,
    or when the index does not have both captures yet.

    An incremental capture shows what did not change as the entity of the capture that has it."""

    def there(folder: Path) -> tuple[str, dict[str, Any]] | None:
        rel = folder.relative_to(storage.root).as_posix()

        def work(index: SearchIndex) -> tuple[str, dict[str, Any]] | None:
            found = index.twin(rel, entity_id)
            return None if found is None else (found, index.summary(rel, found) or {})

        return _using_index(storage, work)

    if (found := there(capture)) is not None:
        return found
    key = _using_index(storage, lambda index: index.key_of(entity_id))
    if key is None or (holder := held_by(capture, *key)) is None:
        return None
    folder = parent_folder(capture.parent, holder)
    if folder is None:
        return absent_id(capture, *key), {"kind": key[0], "url": None}
    return there(folder)


def reindex(storage: Storage, *, progress: Progress | None = None) -> dict[str, Any]:
    """Build the search index again from every finished capture of the storage: the
    document of ``maruvan reindex --json`` (FR-SRCH-06, FR-STO-08).

    The index in use is rebuilt: the one in the storage, or the copy in the user cache for
    a storage that cannot be written. Searches running meanwhile read the old index until
    the new one is committed.
    """

    try:
        stats = _using_index(storage, lambda index: index.rebuild(progress), wait=True)
        stats.unread = read_documents(storage, progress=progress)
        documents = _using_index(storage, lambda index: index.documents())
    except sqlite3.OperationalError as exc:
        if _code(exc) == sqlite3.SQLITE_FULL:
            raise SearchIndexFull(
                f"no room on the disk to rebuild the search index ({exc}); the index is left "
                "as it was. A rebuild needs free space of about the size of the index"
            ) from None
        if not _locked(exc):
            raise
        raise SearchIndexBusy(
            "another process is updating the search index; run reindex again when it is done"
        ) from None
    return {"search": {**stats.to_dict(), "documents": documents}}


def find_entity(
    storage: Storage, entity_id: str, *, capture: str | None = None, collection: str | None = None
) -> tuple[Path, dict[str, Any]]:
    """An entity and the capture it was read from (the package, not the index).

    Without ``capture`` the search index finds the latest capture that holds the entity.
    """
    if capture:
        path = find_capture(storage, capture, collection)
    else:

        def work(index: SearchIndex) -> Path | None:
            index.sync(collection=collection)
            return index.locate(entity_id)

        located = _using_index(storage, work)
        if located is None:
            raise UsageError(
                f"entity {entity_id} not found in {storage.root}; pass the capture_id of a "
                "search result"
            )
        path = located
    if has_entities(path):
        for entity in readable_entities(path):
            if entity.get("id") == entity_id:
                return path, entity
    raise UsageError(f"entity {entity_id} not found in capture {path.name}")


def readable_entities(path: Path) -> Iterator[dict[str, Any]]:
    """The entities of a capture; a damaged file is an error that says so."""
    try:
        yield from iter_entities(path)
    except (OSError, *DAMAGED) as exc:
        raise MaruvanError(f"cannot read the entities of {path.name}: {exc}") from None


def cursor_offset(cursor: str | None) -> int:
    """How many results come before the page of a ``next_cursor``."""
    return _cursor(cursor)[0]


def _cursor(cursor: str | None) -> tuple[int, str | None]:
    """A ``next_cursor``: the offset and the state of the index of the first page."""
    if not cursor:
        return 0, None
    number, _, state = cursor.partition(":")
    try:
        offset = int(number)
    except ValueError:
        offset = -1
    if offset < 0 or not re.fullmatch("[0-9a-f]{12}", state):
        raise UsageError(f"invalid cursor {cursor!r}: pass the next_cursor of a search")
    return offset, state
