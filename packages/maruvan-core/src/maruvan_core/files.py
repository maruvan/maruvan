"""The folders and files of a capture as a file manager shows them (FR-VIEW-30..33, ADR-0042).
The media library of a site is the same without folders (FR-VIEW-43, ADR-0043).

:class:`Files` reads the entities of a capture once into a temporary SQLite file
(:mod:`.opened`) and answers from it: a part of a folder at any place, the folders inside one,
everything that is known of a file, and the content of a text, a Markdown document or a table
as data.

The parents of the entities may be wrong: a capture can be made by somebody else (FR-IMP-06).
A file without a folder that exists is shown at the top, and so are folders that are inside
each other.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import posixpath
import re
import unicodedata
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO, Any, Literal
from urllib.parse import unquote, urlsplit

from .document import MediumKind, Node, from_markdown
from .encoding import decode, text_encoding
from .errors import UsageError
from .opened import Document, OpenedCapture, date_text, kinds_of, moment_of, web_address
from .search import readable_entities
from .view import file_mime, is_program, packaged_file

KINDS = frozenset({"file", "folder", "media"})
"""What a capture of files consists of. With anything else in it, such as the pages of a wiki
or the messages of a mail box, it is a capture of something else."""
OWNERS = frozenset({"post", "page"})
"""What the media of a site belong to."""
TOP = ""
"""The parent of what is in no folder."""

FileType = Literal[
    "folder",
    "image",
    "video",
    "audio",
    "pdf",
    "document",
    "table",
    "slides",
    "text",
    "archive",
    "program",
    "other",
]
TYPES: tuple[FileType, ...] = (
    "folder", "image", "video", "audio", "pdf", "document", "table", "slides", "text", "archive",
    "program", "other",
)  # fmt: skip
_EXTENSIONS: dict[FileType, str] = {
    "image": "jpg jpeg png gif webp avif bmp svg ico tif tiff heic heif psd djvu",
    "video": "mp4 m4v mov webm mkv avi wmv flv mpg mpeg 3gp ogv",
    "audio": "mp3 m4a aac ogg oga opus wav flac wma aiff mid midi",
    "pdf": "pdf",
    "document": "doc docx odt rtf epub fb2 pages gdoc",
    "table": "csv tsv tab xls xlsx ods numbers parquet gsheet",
    "slides": "ppt pptx pps ppsx odp key gslides",
    "text": "txt text md markdown mdown log json jsonl ndjson geojson xml yaml yml toml ini cfg "
    "conf html htm css tex bib srt vtt nfo diz sql c h cpp hpp java go rs rb php ts tsx jsx "
    "svelte vue lua r ipynb kml gpx",
    "archive": "zip 7z rar tar gz tgz bz2 tbz xz txz zst lz lzh arj cab wacz warc",
}
BY_EXTENSION = {name: kind for kind, names in _EXTENSIONS.items() for name in names.split()}
_BY_MIME: dict[str, FileType] = {
    "application/pdf": "pdf",
    "msword": "document",
    "wordprocessing": "document",
    "opendocument.text": "document",
    "google-apps.document": "document",
    "application/rtf": "document",
    "ms-excel": "table",
    "spreadsheet": "table",
    "powerpoint": "slides",
    "presentation": "slides",
    "zip": "archive",
    "x-tar": "archive",
    "x-7z": "archive",
    "x-rar": "archive",
    "json": "text",
    "xml": "text",
}
"""Parts of the types of files whose name says nothing."""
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
Sort = Literal["name", "size", "date", "type"]
SORTS: tuple[Sort, ...] = ("name", "size", "date", "type")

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


class Files(OpenedCapture):
    """The files of one capture. Safe to use from several threads."""

    def _load(self) -> None:
        db = self.db
        db.execute(
            "CREATE TABLE entries (seq INTEGER PRIMARY KEY, id TEXT UNIQUE, rank INTEGER, "
            "parent TEXT, name TEXT, fold TEXT, s_name TEXT, s_size INTEGER, s_date REAL, "
            "s_type TEXT, saved INTEGER, differs INTEGER, inner INTEGER DEFAULT 0, data TEXT, "
            "depth INTEGER, folders INTEGER DEFAULT 0, files INTEGER DEFAULT 0, "
            "bytes INTEGER DEFAULT 0, type TEXT)"
        )
        # the posts and pages of a site, which its media belong to
        db.execute("CREATE TABLE owners (id TEXT PRIMARY KEY, kind TEXT, name TEXT) WITHOUT ROWID")
        db.executemany(
            "INSERT OR IGNORE INTO entries (id, rank, parent, name, fold, s_name, s_size, "
            "s_date, s_type, type, saved, differs, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            self._rows(),
        )
        self._put_in_place()
        db.execute("CREATE INDEX entries_name ON entries (parent, rank, s_name, seq)")
        self._count()

    def _entities(self) -> Iterator[Document]:
        """What the tree is made of."""
        return readable_entities(self.capture)

    def _source(self, entity: Document) -> Path | None:
        """The saved file of an entity."""
        return packaged_file(self.root, str((entity.get("file") or {}).get("path") or ""))

    def _open(self, source: Path) -> IO[bytes]:
        """What a preview reads."""
        return source.open("rb")

    def _preview(self, entity: Document, source: Path) -> Preview:
        return preview_of(entity, lambda: self._head(source))

    def _head(self, source: Path) -> bytes | None:
        """Enough of a file to tell a text from anything else; ``None`` when it cannot be
        read."""
        try:
            with self._open(source) as stream:
                data, broken = read_some(stream, HEAD_BYTES)
        except OSError:
            return None
        return None if broken and not data else data

    def _rows(self) -> Iterator[tuple[Any, ...]]:
        for entity in self._entities():
            kind = str(entity.get("kind"))
            if kind in OWNERS:
                self.db.execute(
                    "INSERT OR IGNORE INTO owners VALUES (?, ?, ?)",
                    (str(entity.get("id")), kind, entity.get("title")),
                )
            if kind not in KINDS:
                continue
            folder = kind == "folder"
            name, full = _name(entity), file_name(entity)
            type_ = type_of(entity)
            file = entity.get("file") or {}
            size = _size(entity)
            moment = moment_of(entity.get("edited_at")) or moment_of(entity.get("created_at"))
            yield (
                str(entity.get("id")),
                0 if folder else 1,
                str(entity.get("parent_id") or TOP),
                name,
                folded(name if full == name else f"{name} {full}"),
                natural(name),
                -1 if size is None else size,
                -1.0 if moment is None else moment.timestamp(),
                "" if folder else f"{type_} {_extension(full)}",
                type_,
                int(bool(file)),
                int(file.get("checksum_match") is False),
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
            folders, files, saved, size, differs = self.db.execute(
                "SELECT sum(rank = 0), sum(rank = 1 AND NOT inner), "
                "sum(rank = 1 AND NOT inner AND saved), "
                "sum(CASE WHEN saved AND NOT inner THEN max(s_size, 0) END), sum(differs) "
                "FROM entries"
            ).fetchone()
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
                        f"SELECT data, folders, files, bytes FROM entries "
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
                "SELECT data, folders, files, bytes, parent, inner, rank, seq FROM entries "
                "WHERE id = ?",
                (entity_id,),
            ).fetchone()
            if row is None:
                return None
            data, folders, files, size, parent, inner, rank, seq = row
            entity = json.loads(data)
            entry = self._entry(data, folders, files, size)
            about = {
                **entry,
                **self._details(entity, entry),
                "path": self._path(parent),
                "others": [],
                "place": None,
                "previous": None,
                "next": None,
                "entity": entity,
            }
            if rank == 1 and not inner:
                about["others"] = [
                    self._entry(*one)
                    for one in self.db.execute(
                        "SELECT data, folders, files, bytes FROM entries WHERE parent = ? "
                        "ORDER BY s_name, seq",
                        (entity_id,),
                    )
                ]
            if not inner:
                about.update(self._neighbors(parent, rank, seq, sort, reverse, kind))
            return about

    def file(self, entity_id: str) -> tuple[Path, str, str] | None:
        """A saved file: its path, its type and its name."""
        with self._reading():
            entity = self._entity(entity_id)
        if entity is None:
            return None
        source = self._source(entity)
        if source is None:
            return None
        return source, file_mime(entity.get("file") or {}), file_name(entity)

    def content(self, entity_id: str) -> Document | None:
        """The beginning of a text, a Markdown document or a table, as data (FR-VIEW-31).
        ``None``: the capture has no such file, or not what is in it."""
        found = self.file(entity_id)
        if found is None:
            return None
        source, _, name = found
        with self._reading():
            entity = self._entity(entity_id) or {}
            parent = str(self._parent(entity_id) or TOP)
        kind = self._preview(entity, source)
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

    def _entry(self, data: str, folders: int, files: int, size: int) -> Document:
        """A line of the list."""
        entity = json.loads(data)
        folder = entity.get("kind") == "folder"
        file = entity.get("file") or {}
        state, reason = _state(entity)
        if state == "saved" and self._source(entity) is None:
            state = "lost"
        kind = type_of(entity)
        mime = _mime(entity)
        return {
            "id": str(entity.get("id")),
            "parent": str(entity.get("parent_id") or TOP),
            "name": _name(entity),
            "type": kind,
            "mime": mime,
            "size": size if folder else _size(entity),
            "date": date_text(entity.get("edited_at")) or date_text(entity.get("created_at")),
            "folders": folders if folder else None,
            "files": files if folder else None,
            "state": None if folder and not reason else state,
            "reason": reason,
            "differs": file.get("checksum_match") is False,
            "ending": "" if folder else _extension(file_name(entity)),
            "program": not folder and is_program(file_name(entity)),
            "picture": state == "saved" and mime in SHOWN_IMAGES,
            "path": [],
            "role": None,
        }

    def _details(self, entity: Document, entry: Document) -> Document:
        file = entity.get("file") or {}
        extra = entity.get("extra") or {}
        source = self._source(entity)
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
            "preview": "none" if source is None else self._preview(entity, source),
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


def natural(name: str) -> str:
    """A key that puts names in the order people expect: ``2.txt`` before ``10.txt``."""
    return _DIGITS.sub(lambda found: found.group().zfill(20), folded(name))


def folded(text: str) -> str:
    """A text as a search by name compares it."""
    return unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")


def _name(entity: Document) -> str:
    file = entity.get("file") or {}
    return str(
        entity.get("title")
        or posixpath.basename(str(file.get("path") or ""))
        or entity.get("native_id")
        or entity.get("id")
    )


def file_name(entity: Document) -> str:
    """The name with the ending of the saved file: the title of a picture on a site, or of a
    document that was saved in another format, does not have it."""
    name = _name(entity)
    ending = _extension(posixpath.basename(str((entity.get("file") or {}).get("path") or "")))
    own = _extension(name)
    return name if not ending or own == ending or own in BY_EXTENSION else f"{name}.{ending}"


def _extension(name: str) -> str:
    stem, _, extension = name.rstrip(" .").rpartition(".")
    return extension.lower() if stem and len(extension) <= 10 else ""


def _mime(entity: Document) -> str | None:
    file = entity.get("file") or {}
    if not file:
        file = {"path": _name(entity), "mime": (entity.get("extra") or {}).get("mime_type")}
    return file_mime(file) or None


def type_of(entity: Document) -> FileType:
    """What a file is for people, by its name first: servers are often wrong."""
    if entity.get("kind") == "folder":
        return "folder"
    name = file_name(entity)
    if is_program(name):
        return "program"
    found = BY_EXTENSION.get(_extension(name))
    if found is not None:
        return found
    mime = (_mime(entity) or "").partition(";")[0].strip().lower()
    top = mime.partition("/")[0]
    seen: dict[str, FileType] = {"image": "image", "video": "video", "audio": "audio"}
    if top in seen:
        return seen[top]
    for part, kind in _BY_MIME.items():
        if part in mime:
            return kind
    return "text" if top == "text" else "other"


def is_shown(entity: Document, kind: MediumKind) -> bool:
    """Whether a browser can show the saved file of an entity as a picture, a film or a
    sound."""
    mime = _mime(entity) or ""
    if not entity.get("file"):
        return False
    return mime in SHOWN_IMAGES if kind == "image" else mime.startswith(f"{kind}/")


def preview_of(entity: Document, head: Callable[[], bytes | None]) -> Preview:
    """How the interface shows a saved file, which begins with ``head``. A file of a type that
    nobody knows is a text when it looks like one."""
    kind = type_of(entity)
    mime = _mime(entity) or ""
    extension = _extension(file_name(entity))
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
    artifact = str((entity.get("raw_ref") or {}).get("artifact") or "")
    return ("record", None) if ".warc" in artifact else ("missing", None)


def _size(entity: Document) -> int | None:
    """Of the saved file, else what the source said."""
    file = entity.get("file") or {}
    extra = entity.get("extra") or {}
    found = (file.get("size"), extra.get("listed_size"), extra.get("api_size"))
    return next((size for size in map(_whole, found) if size is not None), None)


def _whole(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value < 2**63 else None


def record_of(entity: Document) -> Document | None:
    """The WARC record that an entity was made from, as the viewer of a package finds it."""
    origin = entity.get("raw_ref") or {}
    path, record = str(origin.get("artifact") or ""), str(origin.get("locator") or "").strip("<>")
    if not path.endswith((".warc", ".warc.gz")) or not record:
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
    signs = "\t" if _extension(name) in ("tsv", "tab") else ",;\t|"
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
