"""The web copy of an incremental capture together with those it stands on (FR-VER-08, ADR-0049).

An incremental capture of a website has a record of every answer of the site, but of a page that
did not change it is a *revisit*: a record without the content, which an earlier capture has.
The WARC record names the earlier one by its address and date, and the line of the index says
where it is::

    {"url": …, "mime": "warc/revisit", "status": "304", …,
     "earlier": {"capture_id": "cap_…", "records": [{"timestamp": …, "url": …, …}]}}

``records`` are lines of the index of that capture. The first one is the record of the same
address. When that one only repeats another address of its capture, the second one is the record
that has the content.

A player looks for contents in the index of the file that it was given. So :class:`WholeIndex`
makes the index of all: a line with ``earlier`` gives way to the lines that it names, and the
WARC files of those captures go along. The packages stay as they are.

A player shows a picture or a style as it was at the time of the page that has it, and a page that
did not change has the time of its earlier record. So the index has no version of an address
besides that of the capture: when a picture repeated another one, which is a different one now, it
gets a record of its own with the content (:meth:`WholeIndex.write_repeats`).
"""

from __future__ import annotations

import hashlib
import heapq
import itertools
import json
import re
import sqlite3
import tempfile
import zlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from functools import lru_cache
from pathlib import Path, PurePosixPath
from types import TracebackType
from typing import IO, Any

from warcio.archiveiterator import ArchiveIterator
from warcio.exceptions import ArchiveLoadFailed
from warcio.statusandheaders import StatusAndHeaders
from warcio.warcwriter import WARCWriter

from . import __version__
from .chain import is_incremental, parent_folder
from .errors import MaruvanError
from .ids import is_capture_id
from .warcread import Head, read_head, saved_at
from .web import index_entries, surt

INDEX = "indexes/index.cdxj"
MANIFEST = "maruvan.json"
EARLIER = "earlier"
CHUNK = 256 * 1024

_NUMBER = re.compile(r"[0-9]{1,18}")
"""It fits in a column of SQLite."""

REPEATS = "repeated.warc.gz"
SCHEMA = (
    # the records of earlier captures: listed, the capture has the address; replaced, the index
    # has another version of it; moved, where it is in a copy of the file; written, it is in the
    # file of the repeats
    "CREATE TABLE records (path TEXT, offset INTEGER, length INTEGER, key TEXT, ts TEXT, url TEXT,"
    " data TEXT, listed INTEGER, replaced INTEGER NOT NULL DEFAULT 0, moved INTEGER,"
    " written INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (path, offset)) WITHOUT ROWID",
    "CREATE TABLE repeats (path TEXT, offset INTEGER, of_path TEXT, of_offset INTEGER,"
    " PRIMARY KEY (path, offset)) WITHOUT ROWID",
)
NEEDED = "NOT written AND (listed OR NOT replaced)"

Create = Callable[[str], AbstractContextManager[IO[bytes]]]
Line = tuple[str, str, str]
"""A line of an index: its key, the time, and the rest as text."""


def earlier_line(capture_id: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    """What a line of the index says of a content that the capture ``capture_id`` has."""
    return {"capture_id": capture_id, "records": records}


def earlier_of(entry: Mapping[str, Any]) -> tuple[str, list[dict[str, Any]]] | None:
    """The capture that has the content of a line and the records to read there. ``None`` for a
    line that has its content itself, or one that does not say it as it should: a package may
    come from anybody, so the names in it lead to no other folder."""
    told = entry.get(EARLIER)
    if not isinstance(told, dict) or not is_capture_id(told.get("capture_id")):
        return None
    records = told.get("records")
    if not isinstance(records, list) or not 1 <= len(records) <= 2:
        return None
    if not all(isinstance(one, dict) and _is_record(one) for one in records):
        return None
    return str(told["capture_id"]), records


def _is_record(record: dict[str, Any]) -> bool:
    name = record.get("filename")
    numbers = [record.get(one) for one in ("timestamp", "offset", "length")]
    return (
        isinstance(name, str)
        and PurePosixPath(name).name == name
        and "\\" not in name
        and all(isinstance(one, str) and _NUMBER.fullmatch(one) for one in numbers)
        and _key(record) is not None
    )


def _key(record: Mapping[str, Any]) -> str | None:
    url = record.get("url")
    return _key_of(url) if isinstance(url, str) else None


@lru_cache(maxsize=64)
def _key_of(url: str) -> str | None:
    """Of the same few addresses again and again, for a site that has many."""
    try:
        return surt(url)
    except ValueError:  # not an address
        return None


def index_lines(index: Path) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """The lines of an index: the key, the time and what they say."""
    with index.open(encoding="utf-8") as lines:
        for line in lines:
            parts = line.rstrip("\n").split(" ", 2)
            data = json.loads(parts[2]) if len(parts) == 3 else None
            if not isinstance(data, dict):
                raise ValueError(f"{index.name}: a line is not an entry")
            yield parts[0], parts[1], data


def holders(capture: Path) -> set[str]:
    """The captures that have contents of the web copy of this one."""
    index = capture / "data" / "web" / INDEX
    if not index.is_file():
        return set()
    return {found[0] for *_, data in index_lines(index) if (found := earlier_of(data)) is not None}


def whole_index(web: Path) -> WholeIndex | None:
    """The index of the web copy ``web`` with those of the captures that it stands on, or
    ``None`` when the capture has everything itself. :class:`MaruvanError` when its index is
    damaged."""
    try:
        manifest = json.loads((web.parent.parent / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or not is_incremental(manifest):
        return None
    if not (web / INDEX).is_file():
        return None
    try:
        whole = WholeIndex(web)
    except ValueError as exc:
        raise MaruvanError(f"the index of {web.parent.parent.name} is damaged: {exc}") from exc
    if whole.empty:
        whole.close()
        return None
    return whole


class WholeIndex:
    """See the module. What a missing capture had is not in it, so a player says that it is not
    in the archive: of a repeat without its original it shows an empty page and waits.
    :meth:`write_repeats` comes before the other methods."""

    def __init__(self, web: Path) -> None:
        self._index = web / INDEX
        self._captures = web.parent.parent.parent
        self._files: dict[tuple[str, str], str | None] = {}
        self._taken = {path.name for path in (web / "archive").glob("*")}
        self._names: dict[Path, str] = {}
        self.empty = True
        """No line is about an earlier capture."""
        # on the disk when it grows: a site may have a million addresses
        self._db = sqlite3.connect("")
        try:
            for statement in SCHEMA:
                self._db.execute(statement)
            self._collect()
            self._find_replaced()
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> WholeIndex:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    def _collect(self) -> None:
        for *_, data in index_lines(self._index):
            if (told := earlier_of(data)) is None:
                continue
            self.empty = False
            places: list[Any] = []
            for number, (path, record) in enumerate(self._records(told) or ()):
                places += [path, int(record["offset"])]
                self._db.execute(
                    "INSERT INTO records (path, offset, length, key, ts, url, data, listed) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE "
                    "SET listed = max(listed, excluded.listed)",
                    (
                        *(*places[-2:], int(record["length"])),
                        *(_key(record), record["timestamp"], record["url"], _text(record)),
                        number == 0,
                    ),
                )
            if len(places) == 4:
                self._db.execute("INSERT OR IGNORE INTO repeats VALUES (?, ?, ?, ?)", places)

    def _find_replaced(self) -> None:
        """The records whose address has another version in the index too."""
        originals = self._db.execute(
            "SELECT DISTINCT r.path, r.offset, r.key, r.url FROM repeats s "
            "JOIN records r ON r.path = s.of_path AND r.offset = s.of_offset"
        ).fetchall()
        if originals:
            self._db.execute("CREATE INDEX records_url ON records (url)")
        for path, offset, key, url in originals:
            others = self._db.execute(
                "SELECT 1 FROM records WHERE url = ? AND (path != ? OR offset != ?)",
                (url, path, offset),
            ).fetchone()
            if others or any(
                one.get("url") == url and earlier_of(one) is None
                for one in index_entries(self._index, key)
            ):
                self._db.execute(
                    "UPDATE records SET replaced = 1 WHERE path = ? AND offset = ?", (path, offset)
                )

    def _records(
        self, told: tuple[str, list[dict[str, Any]]]
    ) -> list[tuple[str, dict[str, Any]]] | None:
        """The records that a line names, with the paths of their files; ``None`` when one is not
        there."""
        capture_id, records = told
        found = []
        for record in records:
            path = self._file(capture_id, record["filename"])
            if path is None:
                return None
            found.append((path, record))
        return found

    def _file(self, capture_id: str, name: str) -> str | None:
        """A WARC file of an earlier capture, if it is there."""
        key = capture_id, name
        if key not in self._files:
            folder = parent_folder(self._captures, capture_id)
            path = folder / "data" / "web" / "archive" / name if folder is not None else None
            there = path is not None and path.is_file() and not path.is_symlink()
            self._files[key] = str(path) if there else None
        return self._files[key]

    def _name(self, path: Path) -> str:
        """How the WARC file of an earlier capture is called beside those of this one."""
        name = self._names.get(path)
        if name is None:
            name, number = path.name, 1
            while name in self._taken:  # a capture that continued another one has its files
                number += 1
                name = f"{number}-{path.name}"
            self._names[path] = name
            self._taken.add(name)
        return name

    # --- the WARC files --------------------------------------------------------------------

    def write_repeats(self, create: Create) -> dict[str, tuple[str, int]]:
        """Write the records that repeat a replaced one, each with the content, into a file that
        ``create`` opens by its name. The SHA-256 and the size of the file, if there is one."""
        rows = self._db.execute(
            "SELECT s.path, s.offset, s.of_path, s.of_offset FROM repeats s JOIN records r "
            "ON r.path = s.of_path AND r.offset = s.of_offset WHERE r.replaced "
            "ORDER BY s.of_path, s.of_offset"
        ).fetchall()
        if not rows:
            return {}
        name = self._name(Path(REPEATS))
        with create(name) as file, tempfile.TemporaryDirectory(prefix="maruvan-") as tmp:
            out = _Counted(file)
            writer = WARCWriter(out, gzip=True, warc_version="1.1")
            about = {"software": f"maruvan/{__version__}", "format": "WARC File Format 1.1"}
            writer.write_record(writer.create_warcinfo_record(name, about))
            for path, offset, of_path, of_offset in rows:
                start = out.size
                head = _with_content(writer, (path, offset), (of_path, of_offset), Path(tmp))
                if head is None:
                    continue  # it stays a repeat of what a player does not find
                (text,) = self._db.execute(
                    "SELECT data FROM records WHERE path = ? AND offset = ?", (path, offset)
                ).fetchone()
                place = {"offset": str(start), "length": str(out.size - start), "filename": name}
                line = json.loads(text) | {"mime": head.captured.mime or "unk"} | place
                self._db.execute(
                    "UPDATE records SET written = 1, data = ? WHERE path = ? AND offset = ?",
                    (_text(line), path, offset),
                )
        return {name: out.told}

    def files(self) -> dict[str, Path]:
        """The WARC files of the earlier captures by their names in the index."""
        rows = self._db.execute(
            f"SELECT DISTINCT path FROM records WHERE {NEEDED} ORDER BY path"
        ).fetchall()
        return {self._name(Path(path)): Path(path) for (path,) in rows}

    def copy_records(self, create: Create) -> dict[str, tuple[str, int]]:
        """Write only the records that this capture needs into files that ``create`` opens by
        their names, and lead the index to them. The SHA-256 and the size of every file."""
        copied = {}
        for name, path in self.files().items():
            with path.open("rb") as source, create(name) as file:
                out = _Counted(file)
                _copy(source, out, 0, _first_record(path))  # who made the file, and with what
                for offset, length in self._db.execute(
                    f"SELECT offset, length FROM records WHERE path = ? AND {NEEDED} "
                    "ORDER BY offset",
                    (str(path),),
                ).fetchall():
                    self._db.execute(
                        "UPDATE records SET moved = ? WHERE path = ? AND offset = ?",
                        (out.size, str(path), offset),
                    )
                    _copy(source, out, offset, length)
            copied[name] = out.told
        return copied

    # --- the index -------------------------------------------------------------------------

    def lines(self) -> Iterator[str]:
        """The lines of the whole index, in its order."""
        # a content that is known here under other addresses only: the site may not have its
        # own one now, but those that repeat it look for it there
        others = (
            (key, ts, self._line(path, offset))
            for path, offset, key, ts in self._db.execute(
                "SELECT path, offset, key, ts FROM records WHERE NOT listed AND NOT replaced "
                "ORDER BY key, ts"
            )
        )
        last = None
        for line in heapq.merge(self._own(), others):
            if line != last:  # two addresses in the index that differ in a masked part only
                yield " ".join(line) + "\n"
            last = line

    def _own(self) -> Iterator[Line]:
        """The lines of the capture. What did not change has the time when it was saved."""
        for _, group in itertools.groupby(index_lines(self._index), lambda line: line[0]):
            found = []
            for key, ts, data in group:
                if (told := earlier_of(data)) is None:
                    found.append((key, ts, _text(data)))
                elif (records := self._records(told)) is not None:
                    path, record = records[0]
                    text = self._line(path, int(record["offset"]))
                    found.append((key, record["timestamp"], text))
            yield from sorted(found)

    def _line(self, path: str, offset: int) -> str:
        text, written, moved = self._db.execute(
            "SELECT data, written, moved FROM records WHERE path = ? AND offset = ?",
            (path, offset),
        ).fetchone()
        if written:
            return str(text)
        data = json.loads(text)
        data["filename"] = self._name(Path(path))
        if moved is not None:
            data["offset"] = str(moved)
        return _text(data)


class _Counted:
    """A file that is written, with its size and its SHA-256."""

    def __init__(self, file: IO[bytes]) -> None:
        self.file, self.sha256, self.size = file, hashlib.sha256(), 0

    def write(self, data: bytes) -> int:
        self.file.write(data)
        self.sha256.update(data)
        self.size += len(data)
        return len(data)

    def flush(self) -> None:
        self.file.flush()

    @property
    def told(self) -> tuple[str, int]:
        return self.sha256.hexdigest(), self.size


def _copy(source: IO[bytes], out: _Counted, start: int, length: int) -> None:
    """A record on its way from one WARC file to another. It is a gzip member of its own, so its
    bytes stay as they are."""
    source.seek(start)
    while length:
        data = source.read(min(CHUNK, length))
        if not data:
            raise MaruvanError(f"{source.name} is shorter than its index says")
        out.write(data)
        length -= len(data)


def _with_content(
    writer: WARCWriter, repeat: tuple[str, int], original: tuple[str, int], tmp: Path
) -> Head | None:
    """Write a revisit record as the response that it stands for, with the content of
    ``original``; ``None`` when one of them cannot be read."""
    try:
        head = read_head(Path(repeat[0]), repeat[1])
        content = saved_at(Path(original[0]), original[1], tmp)
    except (ArchiveLoadFailed, EOFError, zlib.error):
        return None
    if head is None or content is None:
        return None
    body = content.captured.body_path
    try:
        with body.open("rb") as payload:
            said = head.captured
            record = writer.create_warc_record(
                said.url,
                "response",
                payload=payload,
                length=content.captured.size,
                http_headers=StatusAndHeaders(
                    f"{said.status} {said.reason}".strip(),
                    said.response_headers,
                    protocol=said.http_version,
                ),
                warc_headers_dict={"WARC-Date": head.date},
            )
            writer.write_record(record)
    finally:
        body.unlink(missing_ok=True)
    return head


def _text(data: Mapping[str, Any]) -> str:
    """As :meth:`~maruvan_core.web.WebIndex.write` has it; the time is not a part of it."""
    said = {name: value for name, value in data.items() if name != "timestamp"}
    return json.dumps(said, ensure_ascii=False, separators=(",", ":"))


def _first_record(path: Path) -> int:
    """The length of the ``warcinfo`` record that a WARC file begins with; 0 without one."""
    with path.open("rb") as file:
        records = ArchiveIterator(file)
        try:
            record = next(records, None)
            if record is None or record.rec_type != "warcinfo":
                return 0
            while record.raw_stream.read(CHUNK):
                pass
            return int(records.get_record_length())
        except (ArchiveLoadFailed, EOFError, zlib.error):
            return 0  # damaged at its beginning; the records that are needed may not be


__all__ = [
    "EARLIER",
    "WholeIndex",
    "earlier_line",
    "earlier_of",
    "holders",
    "index_lines",
    "whole_index",
]
