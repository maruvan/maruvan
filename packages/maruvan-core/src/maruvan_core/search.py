"""Search within the captures of the storage (FR-SRCH-01, FR-SRCH-03, ADR-0030).

The index is a SQLite FTS5 database in ``<storage>/search/index.sqlite``. It is derived
from the packages: every search first brings it up to date with the finished captures
(new ones are added, deleted ones dropped), and a damaged index or one of an older format
is built again. A storage that cannot be written keeps its index in the user cache. It
holds normalized entities: their title, text and author name.

Words are normalized (NFKC, case folded, ё as е) and stemmed with Snowball before they
reach the index: Russian for words in Cyrillic, English for words in Latin letters. The
index keeps the word as written next to its stem, because Snowball cuts some Russian forms
of one word to different stems ("архив" to "арх", "архивы" to "архив").

A document is a version of an entity: the same entity with the same content in several
captures of a project is stored once. A search returns one row per entity of a project
(``kind`` and ``native_id``), in its latest capture whose version matches.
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
import threading
import unicodedata
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import cache, lru_cache
from pathlib import Path
from types import TracebackType
from typing import Any

import platformdirs
import snowballstemmer

from maruvan_schemas import load as load_schema

from .errors import MaruvanError, UsageError
from .exitcodes import ExitCode
from .export import MANIFEST, capture_dirs, find_capture, find_project, has_entities, iter_entities
from .ids import CAPTURE_ID
from .rebuilt import rebuilt_times
from .storage import Storage

INDEX_DIR = "search"
INDEX_FILE = "index.sqlite"
SCHEMA_VERSION = 3
"""Format of the index: an older index is built again, a newer one is refused (another
Maruvan may still use it)."""
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
MAX_QUERY_CHARS = 1000
MAX_TERMS = 32
MAX_INDEXED_CHARS = 1_000_000
"""Longest title or text of one entity that goes into the index."""
SNIPPET_CHARS = 240
TITLE_CHARS = 300
BUSY_TIMEOUT = 10.0
"""Seconds to wait for another process that updates the index, then search without
waiting for it."""
WEIGHTS = "4.0, 1.0, 1.0"
"""bm25 weights of the columns ``title``, ``body`` and ``exact``."""
HIGHLIGHT = "**"
SEPARATOR = "\ue000"
"""Between title, text and author in the ``exact`` column: a private-use character that
FTS5 keeps as a token and queries never produce, so a phrase cannot run across them."""
SEEN_WORDS = 100_000
"""Words a snippet matcher remembers before it starts again."""
CLEANED = ("kind", "platform", "created_at")
"""Other fields of a result that come from the entity: cleaned like its title."""
DAMAGED = (EOFError, ValueError, zlib.error, gzip.BadGzipFile)
"""Errors of an entities file that is damaged, not of one that could not be read now."""

REFUSED = frozenset({errno.EACCES, errno.EPERM, errno.EROFS})
"""Errors of a folder or file that cannot be written; the index then goes to the cache."""
REFUSED_BY_SQLITE = (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM)
"""SQLite's codes for the same: a read-only file, folder or disk."""
TOKEN = re.compile(r"[^\W_]+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_SPACE = re.compile(r"\s+")
_SURROGATE = re.compile("[\ud800-\udfff]")
_QUERY = re.compile(r'(-?)"([^"]*)"?|(\S+)')
_CYRILLIC = re.compile("[а-я]")
_LATIN = re.compile("[a-z]")
_STEMMERS = {"ru": snowballstemmer.stemmer("russian"), "en": snowballstemmer.stemmer("english")}
_STEM_LOCK = threading.Lock()  # a Snowball stemmer keeps its state between calls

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
        error TEXT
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
    """CREATE TABLE IF NOT EXISTS occurrences (
        capture TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        doc INTEGER NOT NULL,
        PRIMARY KEY (capture, entity_id)
    ) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS occurrences_doc ON occurrences (doc)",
    "CREATE INDEX IF NOT EXISTS occurrences_entity ON occurrences (entity_id)",
)
FTS = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(title, body, exact{options}, "
    "tokenize = 'unicode61 remove_diacritics 0')"
)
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


Progress = Callable[[dict[str, Any]], None]
"""Receives ``progress`` events (see machine-interface.md) while captures are indexed."""


# --- words ------------------------------------------------------------------------------


def normalize(text: str) -> str:
    """NFKC, case folded, ё as е (FR-SRCH-03)."""
    return unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")


def tokens(text: str) -> list[str]:
    return TOKEN.findall(normalize(text))


@lru_cache(maxsize=200_000)
def stem(token: str) -> str:
    """The Snowball stem of a normalized word: Russian for Cyrillic, English for Latin."""
    if _CYRILLIC.search(token):
        language = "ru"
    elif _LATIN.search(token):
        language = "en"
    else:
        return token
    with _STEM_LOCK:
        return str(_STEMMERS[language].stemWord(token))


def terms(text: str) -> str:
    """What the index matches words against: each stem, and the word if it differs."""
    out: list[str] = []
    for token in tokens(text):
        root = stem(token)
        out.append(root)
        if root != token:
            out.append(token)
    return " ".join(out)


def clean(text: str) -> str:
    """Text of the archive for a terminal or an agent: no control characters, no bidi
    overrides, runs of white space as one space."""
    return _SPACE.sub(" ", _CONTROL.sub(" ", text)).strip()


# --- queries ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Query:
    """A parsed query: the FTS5 expression and the words to highlight in snippets."""

    text: str
    match: str
    words: frozenset[str] = frozenset()
    prefixes: tuple[str, ...] = ()


def parse_query(text: str) -> Query:
    """Words (all of them), "a phrase" (exactly), -word (not), a OR b, word* (prefix)."""
    if len(text) > MAX_QUERY_CHARS:
        raise UsageError(f"the query is longer than {MAX_QUERY_CHARS} characters")
    groups: list[list[str]] = []
    negative: list[str] = []
    words: set[str] = set()
    prefixes: list[str] = []
    join = False
    count = 0
    for found in _QUERY.finditer(text):
        sign, phrase, word = found.group(1), found.group(2), found.group(3)
        if word == "OR":
            join = bool(groups)
            continue
        prefix = False
        if phrase is not None:
            parts = tokens(phrase)
            highlight = set(parts)
        else:
            if word.startswith("-") and len(word) > 1:
                sign, word = "-", word[1:]
            prefix = word.endswith("*")
            parts = tokens(word)
            highlight = set(parts)
        if not parts:
            continue
        if phrase is not None or len(parts) > 1:
            # a phrase, or a word with punctuation inside ("e-mail"): the exact words in order
            clause = f'exact : "{" ".join(parts)}"' + (" *" if prefix else "")
            starts = [parts[-1]] if prefix else []
        else:
            forms = sorted({parts[0], stem(parts[0])})
            star = " *" if prefix else ""
            clause = "{title body} : (" + " OR ".join(f'"{f}"{star}' for f in forms) + ")"
            highlight = set() if prefix else set(forms)
            starts = forms if prefix else []
        count += 1
        if count > MAX_TERMS:
            raise UsageError(f"the query has more than {MAX_TERMS} words and phrases")
        clause = f"({clause})"
        if sign == "-":
            negative.append(clause)
            join = False
            continue
        words.update(highlight)
        prefixes.extend(starts)
        if join and groups:
            groups[-1].append(clause)
        else:
            groups.append([clause])
        join = False
    if not groups:
        raise UsageError(
            "give words to search for; a query of excluded words only (-word) finds nothing"
        )
    match = " AND ".join(g[0] if len(g) == 1 else "(" + " OR ".join(g) + ")" for g in groups)
    for clause in negative:
        match = f"({match}) NOT {clause}"
    return Query(text, match, frozenset(words), tuple(prefixes))


def snippet(text: str | None, query: Query, limit: int = SNIPPET_CHARS) -> str:
    """A piece of ``text`` around its first match, matches marked with ``**``."""
    if not text:
        return ""
    # composed letters, as the index has them: a combining mark is not a word character
    text = unicodedata.normalize("NFC", clean(text[:MAX_INDEXED_CHARS]))
    candidates, matches = _matcher(query)
    first = next((m for m in candidates.finditer(text) if matches(m.group())), None)
    if first is None:
        return text if len(text) <= limit else text[:limit].rstrip() + "…"
    start = max(0, first.start() - limit // 3)
    if start:
        space = text.find(" ", start, first.start())
        start = space + 1 if space >= 0 else start
    end = min(len(text), start + limit)
    if end < len(text):
        space = text.rfind(" ", first.end(), end)
        end = space if space > 0 else end
    parts: list[str] = []
    position = start
    for found in candidates.finditer(text, start, end):
        if matches(found.group()):
            parts += [text[position : found.start()], HIGHLIGHT, found.group(), HIGHLIGHT]
            position = found.end()
    parts.append(text[position:end])
    return ("…" if start else "") + "".join(parts) + ("…" if end < len(text) else "")


def places(text: str, query: Query) -> Iterator[tuple[int, int]]:
    """Where the words of a query are in a text, for a viewer that marks them."""
    candidates, matches = _matcher(query)
    for found in candidates.finditer(text):
        if matches(found.group()):
            yield found.span()


@lru_cache(maxsize=8)
def _matcher(query: Query) -> tuple[re.Pattern[str], Callable[[str], bool]]:
    """The words of a text that may match, and whether one does, remembered for the words
    seen with this query (the snippets of one page share it).

    Snowball changes only the ends of words, so a word can match only when it begins like a
    query word or prefix: the pattern finds those words without Python looking at the others.
    """
    words, prefixes = query.words, query.prefixes
    starts = {word[:3] for word in words} | {prefix[:3] for prefix in prefixes}
    alternatives = sorted({re.escape(start).replace("е", "[её]") for start in starts if start})
    candidates = re.compile(
        r"(?<![^\W_])(?:" + "|".join(alternatives or ["(?!)"]) + r")[^\W_]*", re.IGNORECASE
    )
    seen: dict[str, bool] = {}

    def decide(raw: str) -> bool:
        token = normalize(raw)
        if token in words or token.startswith(prefixes):
            return True
        if token[:3] not in starts:
            return False
        root = stem(token)
        return root in words or root.startswith(prefixes)

    def matches(raw: str) -> bool:
        answer = seen.get(raw)
        if answer is None:
            if len(seen) >= SEEN_WORDS:
                seen.clear()
            answer = seen[raw] = decide(raw)
        return answer

    return candidates, matches


@cache
def entity_kinds() -> tuple[str, ...]:
    return tuple(load_schema("entity")["properties"]["kind"]["enum"])


# --- the index --------------------------------------------------------------------------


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

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "captures": self.captures,
            "added": self.added,
            "removed": self.removed,
            "entities": self.entities,
            "busy": self.busy,
            "errors": self.errors,
        }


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
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = NORMAL")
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

    def sync(
        self,
        *,
        project_dir: Path | None = None,
        collection: str | None = None,
        progress: Progress | None = None,
    ) -> SyncStats:
        """Add new and changed finished captures, drop deleted ones (FR-SRCH-06).

        ``project_dir`` or ``collection`` limit the work to their captures; ``progress``
        hears of each capture to index.
        """
        stats = SyncStats(self.path)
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
        try:
            for rel in sorted(set(known) - set(found)):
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
                    stats.entities += self._add(rel, capture, mtime, stats)
                except (OSError, ValueError) as exc:
                    # could not be read now (a network drive, a lock, a damaged manifest):
                    # not recorded, so the next search tries it again
                    stats.errors.append({"capture": str(capture), "error": _describe(exc)})
                    continue
                stats.added += 1
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) and "busy" not in str(exc):
                raise
            stats.busy = True
        stats.captures = self.db.execute("SELECT count(*) FROM captures").fetchone()[0]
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
                "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' "
                "ORDER BY sql LIKE 'CREATE VIRTUAL TABLE%' DESC, name"
            ).fetchall()
            for (table,) in tables:
                # the index was opened, so this SQLite can open (and drop) its fts table
                quoted = str(table).replace('"', '""')
                self.db.execute(f'DROP TABLE IF EXISTS "{quoted}"')
            _make_schema(self.db)
            return self.sync(progress=progress)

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

    def _add(self, rel: str, capture: Path, mtime: int, stats: SyncStats) -> int:
        manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
        parts = rel.split("/")  # collections/<collection>/projects/<project>/captures/<dir>
        collection, project = parts[1], parts[3]
        count = 0
        error: str | None = None
        with self._writing():
            self._forget(rel)
            if has_entities(capture):
                try:
                    with self._writing("entities"):
                        for entity in iter_entities(capture):
                            count += self._add_entity(rel, collection, project, entity)
                except DAMAGED as exc:
                    # a damaged entities file: note it, keep the rest of the index; other
                    # read errors roll the capture back for the next search to try again
                    count, error = 0, _describe(exc)
                    stats.errors.append({"capture": str(capture), "error": error})
            self.db.execute(
                "INSERT INTO captures (rel, capture_id, collection, project, project_id, "
                "started_at, status, mtime_ns, entities, error) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                ),
            )
        return count

    def _add_entity(self, rel: str, collection: str, project: str, entity: Any) -> int:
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
        version = hashlib.sha256(
            f"{content_hash}\0{title}\0{text}\0{author_name}".encode()
        ).hexdigest()
        key = (collection, project, kind, native_id, version)
        row = self.db.execute(
            "SELECT id FROM docs WHERE collection = ? AND project = ? AND kind = ? "
            "AND native_id = ? AND version = ?",
            key,
        ).fetchone()
        if row is not None:
            doc = int(row[0])
        else:
            created = entity.get("created_at")
            cursor = self.db.execute(
                "INSERT INTO docs (collection, project, kind, native_id, version, "
                "platform, url, title, text, author, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    *key,
                    _optional(entity.get("platform")),
                    _optional(entity.get("url")),
                    title or None,
                    text or None,
                    author_name or None,
                    _optional(created),
                ),
            )
            doc = int(cursor.lastrowid or 0)
            if title or text or author_name:
                self.db.execute(
                    "INSERT INTO fts (rowid, title, body, exact) VALUES (?, ?, ?, ?)",
                    (
                        doc,
                        terms(title),
                        terms(f"{text} {author_name}"),
                        f" {SEPARATOR} ".join(
                            " ".join(tokens(part)) for part in (title, text, author_name)
                        ),
                    ),
                )
        self.db.execute(
            "INSERT OR REPLACE INTO occurrences (capture, entity_id, doc) VALUES (?, ?, ?)",
            (rel, entity_id, doc),
        )
        return 1

    def _forget(self, rel: str) -> None:
        """Drop a capture, and the versions of entities no other capture holds."""
        docs = [
            int(row[0])
            for row in self.db.execute(
                "SELECT DISTINCT doc FROM occurrences WHERE capture = ?", (rel,)
            )
        ]
        self.db.execute("DELETE FROM occurrences WHERE capture = ?", (rel,))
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

    # --- reading -------------------------------------------------------------------------

    def search(
        self,
        query: Query,
        *,
        collection: str | None = None,
        project: str | None = None,
        kind: str | None = None,
        capture_id: str | None = None,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
        scope: str = "collections/",
    ) -> tuple[int, list[dict[str, Any]], str]:
        """The number of matching entities, one page of them, the best first, and the
        :meth:`state` of the index they were read from."""
        self._needs_fts()
        params = {
            "match": query.match,
            "collection": collection,
            "project": project,
            "kind": kind,
            "capture": capture_id,
            "limit": limit,
            "offset": offset,
        }
        # LIMIT keeps SQLite from flattening the scan of fts into the join, where bm25()
        # cannot run (MATERIALIZED does the same, but needs SQLite 3.35)
        best = f"""
            WITH hits AS (
                SELECT rowid AS doc, bm25(fts, {WEIGHTS}) AS score FROM fts WHERE fts MATCH :match
                LIMIT -1 OFFSET 0
            ), occ AS (
                SELECT h.doc, h.score, o.entity_id, c.capture_id, c.started_at,
                       d.collection, d.project, d.kind, d.native_id
                FROM hits h
                JOIN docs d ON d.id = h.doc
                JOIN occurrences o ON o.doc = h.doc
                JOIN captures c ON c.rel = o.capture
                WHERE (:collection IS NULL OR d.collection = :collection)
                  AND (:project IS NULL OR d.project = :project)
                  AND (:kind IS NULL OR d.kind = :kind)
                  AND (:capture IS NULL OR c.capture_id = :capture)
            ), best AS (
                -- the bare columns come from the row of the latest capture
                SELECT doc, score, entity_id, capture_id, collection, project,
                       MAX(started_at) AS started_at, COUNT(*) AS captures
                FROM occ GROUP BY collection, project, kind, native_id
            )"""
        self.db.execute("BEGIN")  # one snapshot for the count, the page and the state
        try:
            total = int(self.db.execute(best + " SELECT count(*) FROM best", params).fetchone()[0])
            rows = self.db.execute(
                best
                + """
                SELECT b.entity_id, b.capture_id, b.collection, b.project, b.captures,
                       d.kind, d.platform, d.url, d.created_at, d.title, d.text, d.author
                FROM best b JOIN docs d ON d.id = b.doc
                ORDER BY b.score, b.started_at DESC, b.entity_id
                LIMIT :limit OFFSET :offset""",
                params,
            ).fetchall()
            state = self.state(scope)
        except sqlite3.OperationalError as exc:
            if "fts5" in str(exc):
                raise UsageError(f"cannot search for {query.text!r}: {exc}") from None
            raise
        finally:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
        names = (
            "entity_id",
            "capture_id",
            "collection",
            "project",
            "captures",
            "kind",
            "platform",
            "url",
            "created_at",
            "title",
            "text",
            "author",
        )
        return total, [dict(zip(names, row, strict=True)) for row in rows], state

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

    def state(self, scope: str = "collections/") -> str:
        """A short token that changes whenever a capture of ``scope`` (see :meth:`scope`) is
        added to the index or dropped, and when the index is rebuilt: the tables made again
        change the schema version of the file, while the rows may come back the same."""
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
        return SyncStats(self.path, captures=int(count))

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
    """The fts table of the index cannot be opened by this SQLite (:func:`_check_fts`): the
    index is handled as a damaged one (:func:`damaged_index`)."""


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


def _describe(exc: BaseException) -> str:
    name = "zlib.error" if isinstance(exc, zlib.error) else type(exc).__name__
    return f"{name}: {exc}"


def _string(value: Any) -> str:
    return _storable(value[:MAX_INDEXED_CHARS]) if isinstance(value, str) else ""


def _optional(value: Any) -> str | None:
    return _storable(value) if isinstance(value, str) and value else None


def _storable(text: str) -> str:
    """Text SQLite can store: a lone surrogate (from a JSON escape such as ``\\udc80``)
    cannot be encoded as UTF-8, so it becomes U+FFFD."""
    return _SURROGATE.sub("\ufffd", text) if _SURROGATE.search(text) else text


# --- the commands -----------------------------------------------------------------------


def search(
    storage: Storage,
    query: str,
    *,
    project: str | None = None,
    collection: str | None = None,
    kind: str | None = None,
    capture: str | None = None,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Search the entities of the storage: the document of ``maruvan search --json``.

    ``project``, ``collection``, ``kind`` and ``capture`` (an id, a path, or a project
    name for its latest capture) narrow it; ``cursor`` is the ``next_cursor`` of the
    previous page. The first page brings the index up to date; the next pages read it as
    it is, and fail with a usage error when it changed meanwhile, so that a page neither
    repeats nor skips a result.
    """
    parsed = parse_query(query)
    if kind is not None and kind not in entity_kinds():
        raise UsageError(f"unknown entity kind {kind!r}: use {', '.join(entity_kinds())}")
    offset, token = _cursor(cursor)
    limit = max(1, min(limit, MAX_LIMIT))
    project_dir = find_project(storage, project, collection) if project else None
    capture_id: str | None = None
    if capture:
        capture_path = find_capture(storage, capture, collection)
        root = storage.root.resolve()
        if not capture_path.resolve().is_relative_to(root):
            raise UsageError(f"{capture} is not a capture of the storage {storage.root}")
        manifest = json.loads((capture_path / MANIFEST).read_text(encoding="utf-8"))
        capture_id = str(manifest["capture_id"])
        rel = capture_path.resolve().relative_to(root)
        project_dir = project_dir or storage.root / rel.parents[1]

    def work(index: SearchIndex) -> tuple[SyncStats, int, list[dict[str, Any]], str]:
        if token is None:
            stats = index.sync(project_dir=project_dir, collection=collection)
        else:
            stats = index.stats()
        scope = index.scope(project_dir=project_dir, collection=collection)
        total, rows, state = index.search(
            parsed,
            collection=project_dir.parents[1].name if project_dir else collection,
            project=project_dir.name if project_dir else None,
            kind=kind,
            capture_id=capture_id,
            limit=limit,
            offset=offset,
            scope=scope,
        )
        return stats, total, rows, state

    # the next pages read the index of the first one, wherever it was
    later = token is not None and cache_in_use(storage.root)
    stats, total, rows, state = _using_index(storage, work, cache=later)
    if token is not None and state != token:
        raise UsageError(
            "the search index changed since the first page (a capture in the scope of the "
            "search was added or removed, or the index was rebuilt); search again without a "
            "cursor"
        )
    results = []
    for row in rows:
        text, title = row.pop("text"), row.pop("title")
        author, url = row.pop("author"), row.pop("url")
        results.append(
            {
                **row,
                **{key: clean(row[key]) if row[key] else None for key in CLEANED},
                "url": clean(url) if url else None,
                "title": clean(title)[:TITLE_CHARS] if title else None,
                "author": clean(author)[:TITLE_CHARS] if author else None,
                "snippet": snippet(text, parsed) or snippet(title, parsed),
            }
        )
    end = offset + len(rows)
    return {
        "query": query,
        "total": total,
        "results": results,
        "next_cursor": f"{end}:{state}" if end < total else None,
        "index": stats.to_dict(),
    }


def matching_entities(storage: Storage, capture: Path, query: Query) -> list[str]:
    """Ids of the entities of one capture of the storage that match, all of them and in no
    order: the filter of a viewer (FR-VIEW-25). The words match as in :func:`search`."""

    def work(index: SearchIndex) -> list[str]:
        index.sync(project_dir=capture.parents[1])
        return index.entities_of(capture.relative_to(storage.root).as_posix(), query)

    return _using_index(storage, work)


def reindex(storage: Storage, *, progress: Progress | None = None) -> dict[str, Any]:
    """Build the search index again from every finished capture of the storage: the
    document of ``maruvan reindex --json`` (FR-SRCH-06, FR-STO-08).

    The index in use is rebuilt: the one in the storage, or the copy in the user cache for
    a storage that cannot be written. Searches running meanwhile read the old index until
    the new one is committed.
    """
    try:
        stats = _using_index(storage, lambda index: index.rebuild(progress), wait=True)
    except sqlite3.OperationalError as exc:
        if _code(exc) == sqlite3.SQLITE_FULL:
            raise SearchIndexFull(
                f"no room on the disk to rebuild the search index ({exc}); the index is left "
                "as it was. A rebuild needs free space of about the size of the index"
            ) from None
        if "locked" not in str(exc) and "busy" not in str(exc):
            raise
        raise SearchIndexBusy(
            "another process is updating the search index; run reindex again when it is done"
        ) from None
    return {"search": stats.to_dict()}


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
