"""The folders and files of a capture as a file manager shows them (FR-VIEW-30..33, ADR-0042).
The media library of a site is the same without folders (FR-VIEW-43, ADR-0043). The documents
of a crawled site are in the folders that their addresses name (ADR-0047).

:class:`Files` reads the entities of a capture once into a temporary SQLite file
(:mod:`.opened`) and answers from it: a part of a folder at any place, the folders inside one,
everything that is known of a file, and the content of a text, a Markdown document or a table
as data.

The parents of the entities may be wrong: a capture can be made by somebody else (FR-IMP-06).
A file without a folder that exists is shown at the top, and so are folders that are inside
each other.

An incremental capture is shown as a whole (FR-VER-02): what did not change is opened from the
capture that has it. When that one is not here, the file is in the list and says where it is.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import re
import unicodedata
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any, Literal, NamedTuple
from urllib.parse import unquote, unquote_to_bytes, urlsplit

from .chain import HELD, whole_entities
from .document import MediumKind, Node, from_markdown
from .encoding import decode, text_encoding
from .errors import MaruvanError, UsageError
from .export import has_web
from .file_types import (
    TYPES,
    FileType,
    extension_of,
    file_name,
    mime_of,
    name_of,
    type_of,
)
from .history import DAMAGED
from .opened import (
    CaptureClosed,
    Document,
    OpenedCapture,
    date_text,
    kinds_of,
    moment_of,
    object_of,
    web_address,
)
from .recorded import WARC_NAMES, Contents, Place, ReadingStopped, is_there, place_of
from .storage import Storage
from .view import file_mime, is_program

KINDS = frozenset({"file", "folder", "media"})
"""What a capture of files consists of. With anything else in it, such as the pages of a wiki
or the messages of a mail box, it is a capture of something else."""
OWNERS = frozenset({"post", "page"})
"""What the media of a site belong to."""
TOP = ""
"""The parent of what is in no folder."""

SHOWN_IMAGES = frozenset(
    {
        "image/jpeg", "image/png", "image/gif", "image/webp", "image/avif", "image/bmp",
        "image/svg+xml", "image/x-icon", "image/vnd.microsoft.icon", "image/x-ms-bmp",
    }
)  # fmt: skip
"""What every browser draws."""

Preview = Literal[
    "image", "video", "audio", "pdf", "markdown", "table", "text", "records", "log", "none"
]
"""``records`` and ``log``: only of the files of a package (:mod:`.package_files`)."""


class Recorded(NamedTuple):
    """A content that is only in a WARC file."""

    root: Path
    """The resolved folder of the capture that has it."""
    place: Place


Source = Path | Recorded
"""A file of a package, or a content in one of its WARC files."""
Sort = Literal["name", "size", "date", "type"]
SORTS: tuple[Sort, ...] = ("name", "size", "date", "type")

KEPT_COPIES = 16
"""Contents of WARC records that a viewer has as files at the same time: more than a browser
asks for at once."""
MAX_PAGE = 100
MAX_FOLDERS = 500
"""Folders inside one that the tree shows; the list of the folder has them all."""
MAX_PATH = 64
HEAD_BYTES = 4096
"""Enough of a file to tell a text from anything else."""
TEXT_BYTES = 512 * 1024
"""How much of a text a preview has."""
MARKDOWN_BYTES = 256 * 1024
MAX_ROWS = 1000
MAX_COLUMNS = 100
MAX_CELL = 1000
_DIGITS = re.compile(r"\d+")
_BOM_16 = (b"\xff\xfe", b"\xfe\xff")


def is_files(capture: Path) -> bool:
    """True for a capture of a folder, a storage or a file, by the kinds of its entities
    (FR-VIEW-06)."""
    kinds = kinds_of(capture).keys()
    return bool(kinds & {"file", "folder"}) and kinds <= KINDS


def has_documents(capture: Path) -> bool:
    """True for a site whose saved documents are entities beside its pages (ADR-0047). It is
    best seen as a site, and the file manager can list and show the documents."""
    return has_web(capture) and {"file", "page"} <= kinds_of(capture).keys()


class Files(OpenedCapture):
    """The files of one capture. Safe to use from several threads."""

    def __init__(self, capture: Path, storage: Storage) -> None:
        self._contents = Contents(keep=KEPT_COPIES, stop=lambda: self._closed)
        self._by_address = self._has_addresses(capture)
        super().__init__(capture, storage)

    def close(self) -> None:
        super().close()  # stops what the next line waits for
        self._contents.close()

    def _load(self) -> None:
        db = self.db
        db.execute(
            "CREATE TABLE entries (seq INTEGER PRIMARY KEY, id TEXT UNIQUE, rank INTEGER, "
            "parent TEXT, name TEXT, fold TEXT, s_name TEXT, s_size INTEGER, s_date REAL, "
            "s_type TEXT, saved INTEGER, differs INTEGER, holder TEXT, away INTEGER, "
            "inner INTEGER DEFAULT 0, data TEXT, "
            "depth INTEGER, folders INTEGER DEFAULT 0, files INTEGER DEFAULT 0, "
            "bytes INTEGER DEFAULT 0, type TEXT)"
        )
        # the posts and pages of a site, which its media belong to
        db.execute("CREATE TABLE owners (id TEXT PRIMARY KEY, kind TEXT, name TEXT) WITHOUT ROWID")
        db.executemany(
            "INSERT OR IGNORE INTO entries (id, rank, parent, name, fold, s_name, s_size, "
            "s_date, s_type, type, saved, differs, holder, away, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            self._rows(),
        )
        self._put_in_place()
        db.execute("CREATE INDEX entries_name ON entries (parent, rank, s_name, seq)")
        self._count()

    @staticmethod
    def _has_addresses(capture: Path) -> bool:
        """Whether the address of a file says which folder it is in."""
        return has_documents(capture)

    def _entities(self) -> Iterator[Document]:
        """What the tree is made of."""
        try:
            yield from whole_entities(self.capture)
        except (OSError, *DAMAGED) as exc:
            raise MaruvanError(f"cannot read the entities of {self.capture.name}: {exc}") from None

    def _source(self, entity: Document) -> Source | None:
        """The saved file of an entity, or the place of its content in a WARC file."""
        place, held = place_of(entity), entity.get(HELD)
        root = self.root
        if held is not None:
            if held["folder"] is None:
                return None
            root = Path(held["folder"]).resolve()
        if place is None or not is_there(root, place):
            return None
        return root / place.path if place.record is None else Recorded(root, place)

    @contextmanager
    def _open(self, source: Source) -> Iterator[IO[bytes]]:
        """What a preview reads."""
        if isinstance(source, Path):
            with source.open("rb") as stream:
                yield stream
            return
        try:
            with self._contents.open(*source) as stream:
                yield stream
        except ReadingStopped:
            raise CaptureClosed from None

    def _preview(self, entity: Document, source: Source) -> Preview:
        return preview_of(entity, lambda: self._head(source))

    def _head(self, source: Source) -> bytes | None:
        """Enough of a file to tell a text from anything else; ``None`` when it cannot be
        read."""
        try:
            with self._open(source) as stream:
                data, broken = read_some(stream, HEAD_BYTES)
        except (OSError, MaruvanError):
            return None
        return None if broken and not data else data

    def _rows(self) -> Iterator[tuple[Any, ...]]:
        folders: set[str] = set()
        for entity in self._entities():
            kind = str(entity.get("kind"))
            if kind in OWNERS:
                self.db.execute(
                    "INSERT OR IGNORE INTO owners VALUES (?, ?, ?)",
                    (str(entity.get("id")), kind, entity.get("title")),
                )
            if kind not in KINDS:
                continue
            parent = str(entity.get("parent_id") or TOP)
            if self._by_address and parent == TOP and kind == "file":
                for above in folders_of(entity.get("url")):
                    parent = str(above["id"])
                    if parent not in folders:
                        folders.add(parent)
                        yield self._row(above, str(above["parent_id"] or TOP))
            yield self._row(entity, parent)

    def _row(self, entity: Document, parent: str) -> tuple[Any, ...]:
        folder = entity.get("kind") == "folder"
        name, full = name_of(entity), file_name(entity)
        type_ = type_of(entity)
        file = entity.get("file") or {}
        size = _size(entity)
        moment = moment_of(entity.get("edited_at")) or moment_of(entity.get("created_at"))
        held = entity.get(HELD) or {}
        return (
            str(entity.get("id")),
            0 if folder else 1,
            parent,
            name,
            folded(name if full == name else f"{name} {full}"),
            natural(name),
            -1 if size is None else size,
            -1.0 if moment is None else moment.timestamp(),
            "" if folder else f"{type_} {extension_of(full)}",
            type_,
            int(place_of(entity) is not None),
            int(file.get("checksum_match") is False),
            held.get("capture_id"),
            int(bool(held) and held["folder"] is None),
            json.dumps(entity, ensure_ascii=False, separators=(",", ":")),
        )

    def _put_in_place(self) -> None:
        """Every entity gets a parent that shows it."""
        db = self.db
        db.execute("CREATE INDEX entries_parent ON entries (parent)")
        db.execute("UPDATE entries SET parent = '' WHERE parent NOT IN (SELECT id FROM entries)")
        db.execute("CREATE TABLE folder (id TEXT PRIMARY KEY, depth INTEGER) WITHOUT ROWID")
        # another form of a document, such as the PDF of a Google document, belongs to it
        db.execute(
            "UPDATE entries SET inner = 1 WHERE rank = 1 AND parent IN (SELECT id FROM entries "
            "WHERE rank = 1 AND (parent = '' OR parent IN (SELECT id FROM entries WHERE rank = 0)))"
        )
        db.execute(
            "UPDATE entries SET parent = '' WHERE inner = 0 "
            "AND parent IN (SELECT id FROM entries WHERE rank = 1)"
        )
        walk = (
            "INSERT INTO folder WITH RECURSIVE tree (id, depth) AS ("
            "SELECT id, 0 FROM entries WHERE rank = 0 AND parent = '' UNION ALL "
            "SELECT e.id, tree.depth + 1 FROM entries e JOIN tree ON e.parent = tree.id "
            "WHERE e.rank = 0) SELECT id, depth FROM tree"
        )
        db.execute(walk)
        lost = db.execute(
            "UPDATE entries SET parent = '' WHERE rank = 0 AND id NOT IN (SELECT id FROM folder)"
        )
        if lost.rowcount:  # folders inside each other: nothing leads to them from the top
            db.execute("DELETE FROM folder")
            db.execute(walk)
        db.execute(
            "UPDATE entries SET depth = (SELECT depth FROM folder WHERE folder.id = entries.id) "
            "WHERE rank = 0"
        )
        db.execute("DROP TABLE folder")
        db.execute("DROP INDEX entries_parent")

    def _count(self) -> None:
        """What each folder has in it, and in all folders inside it."""
        db = self.db
        db.execute("CREATE INDEX entries_depth ON entries (depth) WHERE depth IS NOT NULL")
        db.execute(
            "UPDATE entries SET (files, bytes) = (SELECT count(*), "
            "coalesce(sum(CASE WHEN c.saved THEN max(c.s_size, 0) END), 0) "
            "FROM entries c WHERE c.parent = entries.id AND c.rank = 1), "
            "folders = (SELECT count(*) FROM entries c WHERE c.parent = entries.id AND c.rank = 0) "
            "WHERE rank = 0"
        )
        deepest = db.execute("SELECT max(depth) FROM entries").fetchone()[0] or 0
        for depth in range(deepest - 1, -1, -1):
            db.execute(
                "UPDATE entries SET (files, bytes) = (SELECT "
                "entries.files + coalesce(sum(c.files), 0), "
                "entries.bytes + coalesce(sum(c.bytes), 0) FROM entries c "
                "WHERE c.parent = entries.id AND c.rank = 0) WHERE depth = ?",
                (depth,),
            )

    # --- what the pages ask for -----------------------------------------------------------

    def about(self) -> Document:
        """The whole capture: how much there is, and the folder that everything is in."""
        with self._reading():
            top = self.db.execute(
                "SELECT id, rank FROM entries WHERE parent = '' LIMIT 2"
            ).fetchall()
            folders, files, saved, size, differs, unchanged = self.db.execute(
                "SELECT sum(rank = 0), sum(rank = 1 AND NOT inner), "
                "sum(rank = 1 AND NOT inner AND saved), "
                "sum(CASE WHEN saved AND NOT inner THEN max(s_size, 0) END), sum(differs), "
                "sum(rank = 1 AND NOT inner AND holder IS NOT NULL) FROM entries"
            ).fetchone()
            away = self.db.execute(
                "SELECT holder, count(*) FROM entries WHERE away AND rank = 1 AND NOT inner "
                "GROUP BY holder ORDER BY holder"
            ).fetchall()
            types = self.db.execute(
                "SELECT type, count(*) FROM entries WHERE rank = 1 AND NOT inner GROUP BY type"
            ).fetchall()
            return {
                "start": top[0][0] if len(top) == 1 else None,
                "folders": folders or 0,
                "files": files or 0,
                "saved": saved or 0,
                "bytes": size or 0,
                "differ": differs or 0,
                "unchanged": unchanged or 0,
                "away": [{"capture_id": holder, "files": count} for holder, count in away],
                "types": {kind: count for kind, count in types},
            }

    def page(
        self,
        *,
        folder: str = TOP,
        query: str | None = None,
        kind: FileType | None = None,
        sort: Sort = "name",
        reverse: bool = False,
        offset: int = 0,
        limit: int = 50,
    ) -> Document | None:
        """``limit`` entries of a folder from the place ``offset`` on, the folders first. With
        ``query``, what has all its words in the name, in any folder; with ``kind``, only files
        of that type. ``None``: the capture has no such folder."""
        words = folded(query or "").split()
        offset, limit = max(0, offset), max(1, min(limit, MAX_PAGE))
        with self._reading():
            if not words and folder != TOP and not self._is_folder(folder):
                return None
            where, values = self._where(folder, words, kind)
            counts = dict(
                self.db.execute(
                    f"SELECT rank, count(*) FROM entries WHERE {where} GROUP BY rank", values
                )
            )
            order = self._order(sort, reverse)
            rows: list[tuple[Any, ...]] = []
            before = 0
            for rank in (0, 1):
                start = max(0, offset - before)
                if start < counts.get(rank, 0) and len(rows) < limit:
                    rows += self.db.execute(
                        f"SELECT data, parent, folders, files, bytes FROM entries "
                        f"WHERE {where} AND rank = {rank} ORDER BY {order} LIMIT ? OFFSET ?",
                        (*values, limit - len(rows), start),
                    )
                before += counts.get(rank, 0)
            entries = [self._entry(*row) for row in rows]
            if words:
                for entry in entries:
                    entry["path"] = self._path(entry["parent"])
            return {"total": sum(counts.values()), "offset": offset, "entries": entries}

    def folders(self, parent: str = TOP) -> Document:
        """The folders inside one, for the tree."""
        with self._reading():
            total = self.db.execute(
                "SELECT count(*) FROM entries WHERE parent = ? AND rank = 0", (parent,)
            ).fetchone()[0]
            rows = self.db.execute(
                "SELECT id, name, folders FROM entries WHERE parent = ? AND rank = 0 "
                "ORDER BY s_name, seq LIMIT ?",
                (parent, MAX_FOLDERS),
            )
            return {
                "total": total,
                "folders": [{"id": row[0], "name": row[1], "folders": row[2]} for row in rows],
            }

    def item(
        self,
        entity_id: str,
        *,
        kind: FileType | None = None,
        sort: Sort = "name",
        reverse: bool = False,
    ) -> Document | None:
        """Everything that is known of a file or a folder (FR-VIEW-32), and its place in the
        folder, among the files of the type ``kind`` if that is given. ``None``: the capture
        does not have it."""
        with self._reading():
            row = self.db.execute(
                "SELECT data, parent, folders, files, bytes, inner, rank, seq FROM entries "
                "WHERE id = ?",
                (entity_id,),
            ).fetchone()
            if row is None:
                return None
            data, parent, folders, files, size, inner, rank, seq = row
            entity = json.loads(data)
            entry = self._entry(data, parent, folders, files, size)
            about = {
                **entry,
                **self._details(entity, entry),
                "path": self._path(parent),
                "others": [],
                "place": None,
                "previous": None,
                "next": None,
                "entity": {name: value for name, value in entity.items() if name != HELD},
            }
            if rank == 1 and not inner:
                about["others"] = [
                    self._entry(*one)
                    for one in self.db.execute(
                        "SELECT data, parent, folders, files, bytes FROM entries WHERE parent = ? "
                        "ORDER BY s_name, seq",
                        (entity_id,),
                    )
                ]
            if not inner:
                about.update(self._neighbors(parent, rank, seq, sort, reverse, kind))
        # nobody waits for the lock while a WARC file is searched for the record
        source = self._source(entity)
        about["preview"] = "none" if source is None else self._preview(entity, source)
        return about

    def file(self, entity_id: str) -> tuple[Path, str, str] | None:
        """A saved file: its path, its type and its name. The content of a WARC record comes
        as a temporary file."""
        with self._reading():
            entity = self._entity(entity_id)
        source = self._source(entity) if entity is not None else None
        if entity is None or source is None:
            return None
        if isinstance(source, Path):
            return source, file_mime(entity.get("file") or {}), file_name(entity)
        try:
            copy = self._contents.file(*source)
        except ReadingStopped:
            raise CaptureClosed from None
        return copy, mime_of(entity) or "", file_name(entity)

    def content(self, entity_id: str) -> Document | None:
        """The beginning of a text, a Markdown document or a table, as data (FR-VIEW-31).
        ``None``: the capture has no such file, or not what is in it."""
        with self._reading():
            entity = self._entity(entity_id)
            parent = str(self._parent(entity_id) or TOP)
        source = self._source(entity) if entity is not None else None
        if entity is None or source is None:
            return None
        name, kind = file_name(entity), self._preview(entity, source)
        if kind not in ("text", "markdown", "table"):
            raise UsageError(f"{name} is not a text")
        limit = MARKDOWN_BYTES if kind == "markdown" else TEXT_BYTES
        with self._open(source) as stream:
            about = beginning(stream, limit)
        text, cut = about["text"], about["cut"]
        if kind == "markdown":
            nodes = from_markdown(
                text,
                lambda address: self._linked(parent, address),
                lambda address, medium: self._medium(parent, address, medium),
            )
            return {
                **about,
                "kind": "markdown",
                "text": None,
                "nodes": [node_data(one) for one in nodes],
            }
        table = _table(text, name) if kind == "table" else None
        if table is not None:
            rows, more = table
            return {**about, "kind": "table", "text": None, "rows": rows, "cut": cut or more}
        return about

    # --- parts of the answers -------------------------------------------------------------

    def _where(self, folder: str, words: list[str], kind: FileType | None) -> tuple[str, list[Any]]:
        parts, values = ["parent = ?"], [folder]
        if words:
            parts, values = ["NOT inner", *["instr(fold, ?)"] * len(words)], list(words)
        if kind is not None:
            parts.append("type = ?")
            values.append(kind)
        return " AND ".join(parts), values

    def _order(self, sort: Sort, reverse: bool) -> str:
        if sort not in SORTS:
            raise UsageError(f"unknown order {sort!r}: use {', '.join(SORTS)}")
        columns = ["s_name", "seq"] if sort == "name" else [f"s_{sort}", "s_name", "seq"]
        if sort != "name":
            self.db.execute(
                f"CREATE INDEX IF NOT EXISTS entries_{sort} "
                f"ON entries (parent, rank, {', '.join(columns)})"
            )
        return ", ".join(f"{column} DESC" if reverse else column for column in columns)

    def _neighbors(
        self,
        parent: str,
        rank: int,
        seq: int,
        sort: Sort,
        reverse: bool,
        kind: FileType | None,
    ) -> Document:
        """The place of an entry in the list of its folder, and the files next to it."""
        where, values = self._where(parent, [], kind)
        columns = "s_name, seq" if sort == "name" else f"s_{sort}, s_name, seq"
        self._order(sort, reverse)
        mine = f"(SELECT {columns} FROM entries WHERE seq = ?)"

        def beside(before: bool) -> tuple[str, str]:
            smaller = before != reverse
            return ("<", "DESC") if smaller else (">", "ASC")

        sign, _ = beside(True)
        place = self.db.execute(
            f"SELECT count(*) FROM entries WHERE {where} AND rank = ? AND ({columns}) {sign} "
            f"{mine}",
            (*values, rank, seq),
        ).fetchone()[0]
        if rank == 1:
            place += self.db.execute(
                f"SELECT count(*) FROM entries WHERE {where} AND rank = 0", values
            ).fetchone()[0]
        found: Document = {"place": place}
        for name, before in (("previous", True), ("next", False)):
            sign, way = beside(before)
            order = ", ".join(f"{column} {way}" for column in columns.split(", "))
            row = self.db.execute(
                f"SELECT id, name FROM entries WHERE {where} AND rank = ? "
                f"AND ({columns}) {sign} {mine} ORDER BY {order} LIMIT 1",
                (*values, rank, seq),
            ).fetchone()
            found[name] = {"id": row[0], "name": row[1]} if row and rank == 1 else None
        return found

    def _entry(self, data: str, parent: str, folders: int, files: int, size: int) -> Document:
        """A line of the list."""
        entity = json.loads(data)
        folder = entity.get("kind") == "folder"
        file = entity.get("file") or {}
        state, reason = _state(entity)
        held = entity.get(HELD)
        if held is not None and held["folder"] is None:
            state = "away"
        elif state in ("saved", "record") and self._source(entity) is None:
            state = "lost"
        kind = type_of(entity)
        mime = mime_of(entity)
        return {
            "id": str(entity.get("id")),
            "objects": object_of(entity),
            "parent": parent,
            "name": name_of(entity),
            "type": kind,
            "mime": mime,
            "size": size if folder else _size(entity),
            "date": date_text(entity.get("edited_at")) or date_text(entity.get("created_at")),
            "folders": folders if folder else None,
            "files": files if folder else None,
            "state": None if folder and not reason else state,
            "reason": reason,
            "differs": file.get("checksum_match") is False,
            "ending": "" if folder else extension_of(file_name(entity)),
            "program": not folder and is_program(file_name(entity)),
            "picture": state in ("saved", "record") and mime in SHOWN_IMAGES,
            "path": [],
            "role": None,
            "held_by": held["capture_id"] if held is not None else None,
        }

    def _details(self, entity: Document, entry: Document) -> Document:
        file = entity.get("file") or {}
        extra = entity.get("extra") or {}
        listed = _whole(extra.get("listed_size", extra.get("api_size")))
        given = file.get("source_checksums") or {}
        if not isinstance(given, dict):
            given = {}
        author = entity.get("author") or {}
        return {
            "url": web_address(entity.get("url")),
            "description": entity.get("text"),
            "author": author.get("name"),
            "created_at": date_text(entity.get("created_at")),
            "edited_at": date_text(entity.get("edited_at")),
            "address": next(
                (str(extra[key]) for key in ("path", "ftp_path", "key") if extra.get(key)), None
            ),
            "listed_size": listed,
            "saved_as": file.get("path"),
            "sha256": file.get("sha256"),
            "owner": self._owner(entity.get("parent_id")),
            "source_checksums": [
                {"name": str(name).upper(), "value": str(value)} for name, value in given.items()
            ],
            "match": file.get("checksum_match"),
            "record": record_of(entity),
            "format": None,
        }

    def _path(self, parent: str) -> list[Document]:
        """The folders that lead to a place, from the top."""
        path: list[Document] = []
        while parent != TOP and len(path) < MAX_PATH:
            row = self.db.execute(
                "SELECT name, parent FROM entries WHERE id = ?", (parent,)
            ).fetchone()
            if row is None:
                break
            path.append({"id": parent, "name": row[0]})
            parent = row[1]
        return path[::-1]

    def _entity(self, entity_id: str) -> Document | None:
        row = self.db.execute("SELECT data FROM entries WHERE id = ?", (entity_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def _parent(self, entity_id: str) -> str | None:
        row = self.db.execute("SELECT parent FROM entries WHERE id = ?", (entity_id,)).fetchone()
        return str(row[0]) if row else None

    def _owner(self, entity_id: Any) -> Document | None:
        row = self.db.execute(
            "SELECT id, kind, name FROM owners WHERE id = ?", (entity_id,)
        ).fetchone()
        return {"id": row[0], "kind": row[1], "name": row[2]} if row else None

    def _is_folder(self, entity_id: str) -> bool:
        return bool(
            self.db.execute(
                "SELECT 1 FROM entries WHERE id = ? AND rank = 0", (entity_id,)
            ).fetchone()
        )

    def _medium(self, folder: str, address: str, kind: MediumKind) -> str | None:
        """The picture, the film or the sound that an address names."""
        found = self._linked(folder, address)
        if found is None:
            return None
        with self._reading():
            entity = self._entity(found) or {}
        return found if is_shown(entity, kind) else None

    def _linked(self, folder: str, address: str) -> str | None:
        """The file or the folder that a relative address in a document names."""
        try:
            parts = urlsplit(address)
        except ValueError:
            return None
        if parts.scheme or parts.netloc or not parts.path:
            return None
        names = [name for name in unquote(parts.path).split("/") if name not in ("", ".")]
        if len(names) > MAX_PATH:
            return None
        with self._reading():
            if parts.path.startswith("/"):
                path = self._path(folder)
                folder = path[0]["id"] if path else TOP
            for name in names:
                if name == "..":
                    if folder == TOP:
                        return None
                    folder = str(self._parent(folder) or TOP)
                    continue
                row = self.db.execute(
                    "SELECT id FROM entries WHERE parent = ? AND rank IN (0, 1) AND s_name = ? "
                    "AND name = ? LIMIT 1",
                    (folder, natural(name), name),
                ).fetchone()
                if row is None:
                    return None
                folder = str(row[0])
        return folder or None


# --- what the fields of an entity say -------------------------------------------------------


def folders_of(url: Any) -> list[Document]:
    """The folders that the address of a document names, from the site on, in the form of
    entities. The same place over HTTP and HTTPS is one folder."""
    address = web_address(url)
    try:
        parts = urlsplit(address or "")
    except ValueError:
        return []
    if not parts.netloc:
        return []
    host = parts.netloc.rpartition("@")[2].lower()
    found = [{"id": f"//{host}/", "kind": "folder", "title": host, "parent_id": None}]
    for part in [one for one in parts.path.split("/")[:-1] if one][: MAX_PATH - 1]:
        parent = found[-1]["id"]
        name = unquote_to_bytes(part)
        found.append(
            {
                "id": f"{parent}{part}/",
                "kind": "folder",
                "title": decode(name, text_encoding(name)),
                "parent_id": parent,
            }
        )
    return found


def natural(name: str) -> str:
    """A key that puts names in the order people expect: ``2.txt`` before ``10.txt``."""
    return _DIGITS.sub(lambda found: found.group().zfill(20), folded(name))


def folded(text: str) -> str:
    """A text as a search by name compares it."""
    return unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")


def is_shown(entity: Document, kind: MediumKind) -> bool:
    """Whether a browser can show the saved file of an entity as a picture, a film or a
    sound."""
    mime = mime_of(entity) or ""
    if place_of(entity) is None:
        return False
    return mime in SHOWN_IMAGES if kind == "image" else mime.startswith(f"{kind}/")


def preview_of(entity: Document, head: Callable[[], bytes | None]) -> Preview:
    """How the interface shows a saved file, which begins with ``head``. A file of a type that
    nobody knows is a text when it looks like one."""
    kind = type_of(entity)
    mime = mime_of(entity) or ""
    extension = extension_of(file_name(entity))
    if kind == "image":
        return "image" if mime in SHOWN_IMAGES else "none"
    if kind in ("video", "audio"):
        return "video" if mime.startswith("video/") else "audio" if mime else "none"
    if kind == "pdf":
        return "pdf"
    if kind in ("document", "slides", "archive"):
        return "none"
    if not looks_like_text(head()):
        return "none"
    if extension in ("md", "markdown", "mdown") or mime == "text/markdown":
        return "markdown"
    if extension in ("csv", "tsv", "tab") or mime in ("text/csv", "text/tab-separated-values"):
        return "table"
    return "text"


def looks_like_text(head: bytes | None) -> bool:
    if head is None:
        return False
    if head.startswith(_BOM_16):
        return True
    odd = sum(1 for byte in head if byte < 9 or 13 < byte < 27 or 27 < byte < 32)
    return b"\0" not in head and odd * 100 <= len(head)


def _state(entity: Document) -> tuple[str, str | None]:
    """Whether the capture has the content of a file, and why not."""
    extra = entity.get("extra") or {}
    if entity.get("file"):
        return "saved", None
    refused = extra.get("not_saved")
    if refused:
        state, _, reason = str(refused).partition(":")
        return "missing", reason if reason and reason != "None" else state
    if extra.get("state") not in (None, "saved"):
        return "missing", str(extra["state"])
    return ("record" if place_of(entity) else "missing"), None


def _size(entity: Document) -> int | None:
    """Of the saved file, else of the response that has it, else what the source said."""
    file = entity.get("file") or {}
    extra = entity.get("extra") or {}
    found = (file.get("size"), *(extra.get(key) for key in ("size", "listed_size", "api_size")))
    return next((size for size in map(_whole, found) if size is not None), None)


def _whole(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value < 2**63 else None


def record_of(entity: Document) -> Document | None:
    """The WARC record that an entity was made from, as the viewer of a package finds it."""
    origin = entity.get("raw_ref") or {}
    path, record = str(origin.get("artifact") or ""), str(origin.get("locator") or "").strip("<>")
    if not path.endswith(WARC_NAMES) or not record:
        return None
    return {"file": path, "record": record}


# --- content --------------------------------------------------------------------------------


def read_some(stream: IO[bytes], limit: int) -> tuple[bytes, bool]:
    """Up to ``limit`` bytes, and whether the rest cannot be read: of a compressed file that is
    damaged this is all that comes before the damage."""
    read = getattr(stream, "read1", stream.read)  # ``read`` loses what it has at an error
    data = b""
    try:
        while len(data) < limit and (chunk := read(limit - len(data))):
            data += chunk
    except (EOFError, gzip.BadGzipFile, zlib.error):
        return data, True
    return data, False


def beginning(
    stream: IO[bytes], limit: int, encoding_of: Callable[[bytes], str] = text_encoding
) -> Document:
    """The first ``limit`` bytes of a text as :meth:`Files.content` gives them."""
    data, broken = read_some(stream, limit + 1)
    cut = len(data) > limit
    encoding = encoding_of(data)
    if cut:
        data = data[:limit]
        if not encoding.startswith("utf-16"):  # to the end of a line, if there is one
            data = data[: data.rfind(b"\n") + 1 or limit]
    text = decode(data, encoding).replace("\r\n", "\n").replace("\r", "\n")
    return {
        "kind": "text",
        "encoding": encoding,
        "cut": cut or broken,
        "size": len(data),
        "text": text,
        "nodes": [],
        "rows": [],
    }


def node_data(node: Node) -> Document:
    """A node of a document as the API gives it."""
    return {
        "kind": node.kind,
        "runs": [
            {"text": run.text, "marks": list(run.marks), "href": run.href, "item": run.item}
            for run in node.runs
        ],
        "children": [node_data(one) for one in node.children],
        "level": node.level,
        "ordered": node.ordered,
        "start": node.start,
        "header": node.header,
        "columns": node.columns,
        "rows": node.rows,
        "item": node.item,
    }


def _table(text: str, name: str) -> tuple[list[list[str]], bool] | None:
    """The first rows of a table and whether there is more; ``None`` when it is not one."""
    signs = "\t" if extension_of(name) in ("tsv", "tab") else ",;\t|"
    best: tuple[int, str] | None = None
    sample = text[:20000].splitlines()[:20]
    for sign in signs:
        try:
            widths = [len(row) for row in csv.reader(sample, delimiter=sign) if row]
        except csv.Error:
            continue
        # the sign that cuts most lines into the same number of parts
        width = max(set(widths), key=widths.count) if widths else 1
        score = widths.count(width) * (width > 1) * 1000 + width
        if best is None or score > best[0]:
            best = score, sign
    if best is None:
        return None
    rows: list[list[str]] = []
    more = False
    try:
        for row in csv.reader(io.StringIO(text), delimiter=best[1]):
            if len(rows) == MAX_ROWS:
                more = True
                break
            if not row:
                continue
            more = more or len(row) > MAX_COLUMNS or any(len(cell) > MAX_CELL for cell in row)
            rows.append([cell[:MAX_CELL] for cell in row[:MAX_COLUMNS]])
    except csv.Error:
        return None
    return rows, more


__all__ = [
    "HEAD_BYTES",
    "SHOWN_IMAGES",
    "SORTS",
    "TEXT_BYTES",
    "TOP",
    "TYPES",
    "FileType",
    "Files",
    "Preview",
    "Sort",
    "beginning",
    "file_name",
    "folded",
    "is_files",
    "is_shown",
    "looks_like_text",
    "natural",
    "node_data",
    "preview_of",
    "read_some",
    "record_of",
    "type_of",
]
