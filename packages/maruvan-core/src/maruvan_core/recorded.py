"""The content of a saved file, wherever its package keeps it: as a file, or only in a WARC
record (FR-SRCH-02, FR-VIEW-31, ADR-0047).

The documents of a crawled site, and the files of a project with ``payload_policy: warc-only``,
have no copy of their own. Their entities have no ``file``; ``raw_ref`` names the record, and
``content_hash`` is the SHA-256 of what is in it. :func:`place_of` tells where the content of
an entity is, :class:`Contents` reads it from there.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import tempfile
import threading
import zlib
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from warcio.archiveiterator import ArchiveIterator
from warcio.exceptions import ArchiveLoadFailed

from .errors import MaruvanError
from .view import packaged_file
from .warc import header_address, mask_url
from .warcread import body_of

WARC_NAMES = (".warc", ".warc.gz")
API = "data/api"
"""The WARC files of the strategies that save files."""
KEPT_BYTES = 1024**3
"""Copies of records that lie on the disk at once are fewer when they are larger than this."""
MAX_UNPACKED = 1024**3
"""How large a compressed content may become; what is not compressed has no limit."""
CHUNK = 64 * 1024
_HASH = re.compile(r"sha256:([0-9a-f]{64})")
_OFFSET = re.compile(r"offset:(\d{1,18})")
_URL = "url:"


class ReadingStopped(Exception):
    """Somebody stopped the reading of a file."""


class NotKept(MaruvanError):
    """The package does not have the content of an entity."""


@dataclass(frozen=True)
class Place:
    """Where a package has the content of an entity."""

    path: str
    """The file, the WARC file, or the folder of the WARC files."""
    record: str | None
    """Of a WARC file: ``offset:N``, a ``WARC-Record-ID`` or ``url:`` with the address."""
    sha256: str


def place_of(entity: dict[str, Any]) -> Place | None:
    """Where the content of an entity is; ``None`` when it has none or it was not saved."""
    file = entity.get("file") or {}
    if file.get("path"):
        return Place(str(file["path"]), None, str(file.get("sha256") or ""))
    found = _HASH.fullmatch(str(entity.get("content_hash") or ""))
    if entity.get("kind") != "file" or found is None:
        return None  # what a message says of its media is not their content
    extra = entity.get("extra") or {}
    if extra.get("not_saved") or extra.get("state") not in (None, "saved"):
        return None
    origin = entity.get("raw_ref") or {}
    path, record = str(origin.get("artifact") or ""), str(origin.get("locator") or "").strip("<>")
    if path.endswith(WARC_NAMES) and record:
        return Place(path, record, found[1])
    if extra.get("payload_policy") == "warc-only" and entity.get("url"):
        # the files of a wiki: their entities are made from the list of files
        return Place(API, f"{_URL}{entity['url']}", found[1])
    return None


def is_there(root: Path, place: Place) -> bool:
    """Whether the package has the file; its records are not looked at. ``root`` is the
    resolved folder of the capture."""
    if place.path == API:
        return (root / API).is_dir()
    return packaged_file(root, place.path) is not None


class Contents:
    """Reads contents, and copies those of records into files for who needs a file. Safe to
    use from several threads."""

    def __init__(self, *, keep: int = 1, stop: Callable[[], bool] = lambda: False) -> None:
        """``keep`` is how many copies lie on the disk at once; ``stop`` ends the work with
        :class:`ReadingStopped`."""
        self._keep = keep
        self._stop = stop
        self._records = _Records(stop)
        self._copying = threading.Lock()
        self._copies: OrderedDict[tuple[Path, Place], Path] = OrderedDict()
        self._made = 0
        self._tmp: tempfile.TemporaryDirectory[str] | None = None

    def __enter__(self) -> Contents:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._records.close()
        with self._copying:
            self._copies.clear()
            if self._tmp is not None:
                self._tmp.cleanup()
                self._tmp = None

    @contextmanager
    def open(self, root: Path, place: Place) -> Iterator[IO[bytes]]:
        """The content from its beginning. :class:`NotKept`: the package does not have it."""
        if place.record is None:
            with self._packaged(root, place).open("rb") as stream:
                yield stream
            return
        with self._record(root, place) as record:
            yield record.content_stream()

    def file(self, root: Path, place: Place, limit: int | None = None) -> Path:
        """The content as a file, which is there until ``keep`` others were asked for. A
        record is compared with its SHA-256; with ``limit``, a larger content is an error."""
        if place.record is None:
            return self._packaged(root, place)
        key = root, place
        with self._copying:
            copy = self._copies.pop(key, None)
            if copy is None:
                if self._stop():
                    raise ReadingStopped
                if self._tmp is None:
                    self._tmp = tempfile.TemporaryDirectory(prefix="maruvan-record-")
                self._made += 1
                copy = Path(self._tmp.name, str(self._made))
                try:
                    self._copy(root, place, copy, limit)
                except BaseException:
                    copy.unlink(missing_ok=True)
                    raise
            self._copies[key] = copy
            while len(self._copies) > (self._keep if self._size() <= KEPT_BYTES else 1):
                _, old = self._copies.popitem(last=False)
                with suppress(OSError):  # Windows keeps a file that somebody reads
                    old.unlink()
            return copy

    def _size(self) -> int:
        return sum(copy.stat().st_size for copy in self._copies.values())

    def _packaged(self, root: Path, place: Place) -> Path:
        source = packaged_file(root, place.path)
        if source is None:
            raise NotKept(f"the package does not have {place.path}")
        return source

    def _copy(self, root: Path, place: Place, target: Path, limit: int | None) -> None:
        with self._record(root, place) as record, target.open("wb") as out:
            record.raw_stream = raw = _Hashed(body_of(record))
            if record.http_headers is not None:
                record.http_headers.remove_header("transfer-encoding")
            content = record.content_stream()
            written = 0
            try:
                while chunk := content.read(CHUNK):
                    if self._stop():
                        raise ReadingStopped
                    written += len(chunk)
                    if written > (limit or max(MAX_UNPACKED, raw.size)):
                        raise MaruvanError(f"the content of {place.record} is too large")
                    out.write(chunk)
                while raw.read(CHUNK):
                    pass  # what comes after the end of a compressed content
            except (EOFError, zlib.error) as exc:
                raise MaruvanError(f"cannot unpack {place.record}: {exc}") from None
        if raw.sha256.hexdigest() != place.sha256:
            raise MaruvanError(f"{place.record} of {place.path} is not the content that was saved")

    @contextmanager
    def _record(self, root: Path, place: Place) -> Iterator[Any]:
        """The record with the content, which is another one when it repeats an earlier one."""
        path, offset = self._records.find(root, place)
        with path.open("rb") as stream:
            record = _record_at(stream, path, offset)
            if record.rec_type != "revisit":
                yield record
                return
            path, offset = _original(path, record)
        with path.open("rb") as stream:
            yield _record_at(stream, path, offset)


class _Hashed:
    """A stream that counts and hashes what is read of it."""

    def __init__(self, stream: Any) -> None:
        self.stream = stream
        self.size = 0
        self.sha256 = hashlib.sha256()

    def read(self, length: int = CHUNK) -> bytes:
        data: bytes = self.stream.read(length)
        self.size += len(data)
        self.sha256.update(data)
        return data


class _Records:
    """Where records begin. An id says nothing of that, so the WARC file is read for it, only
    as far as the record is: entities come in the order of their records, and the next
    question goes on from there. What was seen is in a temporary file of SQLite."""

    def __init__(self, stop: Callable[[], bool]) -> None:
        self._stop = stop
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def find(self, root: Path, place: Place) -> tuple[Path, int]:
        assert place.record is not None
        if place.record.startswith(_URL):
            return self._by_url(root / place.path, place.record.removeprefix(_URL))
        path = packaged_file(root, place.path)
        if path is None:
            raise NotKept(f"the package does not have {place.path}")
        at = _OFFSET.fullmatch(place.record)
        if at is not None:
            return path, int(at[1])
        with self._lock:
            offset = self._by_id(path, place.record)
        if offset is None:
            raise NotKept(f"{place.path} has no record {place.record}")
        return path, offset

    def _by_id(self, path: Path, record: str) -> int | None:
        def known() -> int | None:
            row = self._tables().execute(
                "SELECT offset FROM records WHERE file = ? AND id = ?", (str(path), record)
            )
            return next((int(one[0]) for one in row), None)

        found = known()
        if found is None:
            self._read_on(path, record)
            found = known()
        return found

    def _by_url(self, folder: Path, url: str) -> tuple[Path, int]:
        """The last record of an address: a capture that was interrupted fetches it again."""
        with self._lock:
            paths = [one for one in sorted(folder.glob("*.warc*")) if not one.is_symlink()]
            for path in paths:
                self._read_on(path, None)
            for path in reversed(paths):
                row = (
                    self._tables()
                    .execute(
                        "SELECT max(offset) FROM records WHERE file = ? AND url = ?",
                        (str(path), url),
                    )
                    .fetchone()
                )
                if row[0] is not None:
                    return path, int(row[0])
        raise NotKept(f"the WARC files have no record of {url}")

    def _tables(self) -> sqlite3.Connection:
        if self._db is None:
            # no name: a file that SQLite makes and deletes itself
            self._db = sqlite3.connect("", isolation_level=None, check_same_thread=False)
            self._db.execute("CREATE TABLE records (file TEXT, id TEXT, url TEXT, offset INTEGER)")
            self._db.execute("CREATE INDEX records_id ON records (id)")
            self._db.execute("CREATE INDEX records_url ON records (url)")
            self._db.execute("CREATE TABLE files (file TEXT PRIMARY KEY, upto INTEGER)")
        return self._db

    def _read_on(self, path: Path, wanted: str | None) -> None:
        """Read a WARC file from where the last question left it to the record ``wanted``, or
        to its end."""
        db, file = self._tables(), str(path)
        row = db.execute("SELECT upto FROM files WHERE file = ?", (file,)).fetchone()
        upto = 0 if row is None else row[0]
        if upto is None:
            return  # all of it was read
        db.execute("BEGIN")
        try:
            with path.open("rb") as stream:
                stream.seek(upto)
                records = ArchiveIterator(stream)
                while True:
                    if self._stop():
                        raise ReadingStopped
                    try:
                        record = next(records)
                        while record.raw_stream.read(CHUNK):
                            if self._stop():
                                raise ReadingStopped
                        # known once the record is read to its end
                        offset = int(records.get_record_offset())
                        end = offset + int(records.get_record_length())
                    except (OSError, ReadingStopped):
                        raise
                    except Exception:  # the end, or damage, for which warcio has any error
                        upto = None
                        break
                    record_id = _bare(record.rec_headers.get_header("WARC-Record-ID"))
                    if _has_content(record):
                        target = record.rec_headers.get_header("WARC-Target-URI")
                        url = mask_url(header_address(target))
                        db.execute(
                            "INSERT INTO records VALUES (?, ?, ?, ?)",
                            (file, record_id, url, offset),
                        )
                    upto = end
                    # a file that is not compressed has empty lines there
                    if record_id == wanted and path.name.endswith(".gz"):
                        break
        finally:
            db.execute("INSERT OR REPLACE INTO files VALUES (?, ?)", (file, upto))
            db.execute("COMMIT")


def _has_content(record: Any) -> bool:
    if record.rec_type == "resource":
        return True
    http = record.http_headers
    return record.rec_type == "response" and str(http.statusline if http else "")[:3] == "200"


def _record_at(stream: IO[bytes], path: Path, offset: int) -> Any:
    stream.seek(offset)
    try:
        record = next(iter(ArchiveIterator(stream)))
    except (ArchiveLoadFailed, StopIteration, EOFError, zlib.error):
        raise MaruvanError(f"cannot read the record at {offset} of {path.name}") from None
    if record.rec_type not in ("response", "resource", "revisit"):
        raise MaruvanError(f"the record at {offset} of {path.name} has no content")
    return record


def _original(path: Path, revisit: Any) -> tuple[Path, int]:
    """The record of a web copy that has the content which another one repeats."""
    from .wacz import original_of  # the process that reads documents does without it

    headers = revisit.rec_headers
    url = mask_url(header_address(headers.get_header("WARC-Refers-To-Target-URI")))
    found = original_of(path.parent.parent, url, str(headers.get_header("WARC-Payload-Digest")))
    if found is None:
        raise NotKept(f"the capture does not have the record of {url} that another one repeats")
    return found


def _bare(value: Any) -> str:
    """A record id without its brackets."""
    return str(value or "").strip().strip("<>")


__all__ = ["Contents", "NotKept", "Place", "ReadingStopped", "is_there", "place_of"]
