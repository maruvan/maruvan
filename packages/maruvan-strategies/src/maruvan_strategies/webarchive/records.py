"""The records of a WARC file that another program made.

An index needs a file where every record is compressed on its own. :func:`per_record` makes one
of a WARC file that is not compressed, or as a whole: what comes out is the same bytes,
compressed in other pieces. :func:`scan` reads such a file to its end, over its damaged places.
"""

from __future__ import annotations

import hashlib
import io
import lzma
import re
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from warcio.archiveiterator import ArchiveIterator

from maruvan_core.warc import header_address

CHUNK = 1 << 20
PIECE = 1 << 14
"""A damaged place of a compressed file costs at most so many bytes before it."""
MAX_HEADER = 1 << 20
MAX_BODY = 1 << 20
"""As much of the body of a request is kept for its key in the index."""
LEVEL = 6
_GZIP = b"\x1f\x8b\x08"
_XZ = b"\xfd7zXZ\x00"
XZ_MEMORY = 1 << 30
"""A file that needs more memory to be unpacked is refused: a foreign one can ask for any."""
_START = re.compile(rb"WARC/\d")


class NotByRecord(Exception):
    """A gzip file with several records in one piece."""


class Hashing(io.RawIOBase):
    """A stream that hashes what is read of it."""

    def __init__(self, stream: IO[bytes]) -> None:
        self.stream = stream
        self.size = 0
        self._sha256 = hashlib.sha256()

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        data = self.stream.read(len(buffer))
        self._sha256.update(data)
        self.size += len(data)
        buffer[: len(data)] = data
        return len(data)

    def chunks(self) -> Iterator[bytes]:
        while data := self.read(CHUNK):
            yield data

    def to_end(self) -> None:
        for _ in self.chunks():
            pass

    @property
    def sha256(self) -> str:
        return self._sha256.hexdigest()


def is_gzip(path: Path) -> bool:
    with path.open("rb") as file:
        return file.read(3) == _GZIP


def is_xz(path: Path) -> bool:
    with path.open("rb") as file:
        return file.read(len(_XZ)) == _XZ


class Unxz(io.RawIOBase):
    """The content of an XZ file, up to its first damaged place (FR-IMP-08)."""

    def __init__(self, stream: IO[bytes]) -> None:
        self.stream = stream
        self.problem = ""
        """What is wrong with the file; empty for one that was read to its end."""
        self._decoder = xz_decoder()
        self._ahead = b""

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        try:
            while not self.problem and (not self._decoder.eof or self._next_part()):
                packed = b""
                if self._decoder.needs_input:
                    packed = self._ahead or self.stream.read(PIECE)
                    self._ahead = b""
                    if not packed:
                        raise lzma.LZMAError("the file ends early")
                data = self._decoder.decompress(packed, len(buffer))
                if data:
                    buffer[: len(data)] = data
                    return len(data)
        except lzma.LZMAError as exc:
            self.problem = str(exc)
        return 0

    def _next_part(self) -> bool:
        """Whether something follows a part that ended, other than the zeros that fill it up."""
        rest = self._decoder.unused_data
        while not (rest := rest.lstrip(b"\0")):
            if not (rest := self.stream.read(PIECE)):
                return False
        self._ahead = rest
        self._decoder = xz_decoder()
        return True


def xz_decoder() -> lzma.LZMADecompressor:
    return lzma.LZMADecompressor(lzma.FORMAT_XZ, memlimit=XZ_MEMORY)


class Unpacked(io.RawIOBase):
    """The content of a file that is compressed as a whole, up to its first damaged place."""

    def __init__(self, stream: IO[bytes]) -> None:
        self.stream = stream
        self.broken = False
        """The file is damaged, ends early, or has something else after its content."""
        self._decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        self._ahead = b""

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        while not self.broken:
            packed = self._ahead or self.stream.read(PIECE)
            self._ahead = b""
            if self._decoder.eof:  # another part, or the zeros that fill a block of a tape
                packed = packed.lstrip(b"\0")
                if packed:
                    self._decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
                elif not (packed := self.stream.read(PIECE)):
                    return 0
                else:
                    self._ahead = packed
                    continue
            if not packed:
                self.broken = True
                return 0
            try:
                data = self._decoder.decompress(packed, len(buffer))
            except zlib.error:
                self.broken = True
                return 0
            self._ahead = self._decoder.unconsumed_tail or self._decoder.unused_data
            if data:
                buffer[: len(data)] = data
                return len(data)
        return 0


def per_record(content: Hashing) -> Iterator[bytes]:
    """The same bytes with every record compressed on its own. What is between two records, or
    after a damaged one, is a piece without a record."""
    lines = io.BufferedReader(content, CHUNK)
    line = lines.readline(MAX_HEADER)
    while line:
        pack = zlib.compressobj(LEVEL, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
        if _START.match(line):
            length = 0
            while line and line.strip():
                name, _, value = line.partition(b":")
                if name.strip().lower() == b"content-length" and value.strip().isdigit():
                    length = int(value)
                yield pack.compress(line)
                line = lines.readline(MAX_HEADER)
            yield pack.compress(line)
            while length and (data := lines.read(min(length, CHUNK))):
                length -= len(data)
                yield pack.compress(data)
            line = lines.readline(MAX_HEADER)
            while line and not line.strip():  # the empty lines at the end of a record
                yield pack.compress(line)
                line = lines.readline(MAX_HEADER)
        else:
            while line and not _START.match(line):
                yield pack.compress(line)
                line = lines.readline(MAX_HEADER)
        yield pack.flush()


@dataclass
class Record:
    """A record of a WARC file, without its content."""

    type: str
    id: str
    url: str
    date: str
    offset: int
    length: int
    concurrent: list[str] = field(default_factory=list)
    """The records of the same exchange."""
    mime: str = ""
    status: int = 0
    digest: str = ""
    refers_to: str = ""
    """Of a revisit record: the address of the record that has the content."""
    method: str = ""
    """Of a request, like the next fields."""
    request_type: str = ""
    body: bytes = b""
    destination: str = ""
    """What a browser asked for: ``document``, ``iframe``, ``script``…"""
    private: bool = False
    """It has a cookie or a login."""


@dataclass(frozen=True)
class Damage:
    """A place that cannot be read as it was written."""

    offset: int
    reason: str
    """``damaged``: no record starts there, ``cut``: the record is not whole, ``digest``: the
    record is there and its checksum is another."""


class Member(io.RawIOBase):
    """The content of one piece of a compressed file. Damage is a ``zlib.error``, and a file that
    ends before the piece does an ``EOFError``."""

    def __init__(self, file: IO[bytes], start: int) -> None:
        file.seek(start)
        self.file = file
        self.end = start
        """Where the piece ends, once it is read."""
        self._decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        self._ahead = b""

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        while not self._decoder.eof:
            packed = self._ahead or self.file.read(PIECE)
            if not packed:
                raise EOFError("the file ends in a record")
            data = self._decoder.decompress(packed, len(buffer))
            self._ahead = self._decoder.unconsumed_tail
            if self._decoder.eof:
                self.end = self.file.tell() - len(self._decoder.unused_data)
            if data:
                buffer[: len(data)] = data
                return len(data)
        return 0


def scan(file: IO[bytes]) -> Iterator[Record | Damage]:
    """The records of a file with every record in a piece of its own, and its damaged places.
    :class:`NotByRecord`: it is no such file.

    The pieces are found here, and not by warcio: it may take a damaged file for one without
    compression and read its place again and again. It gets one piece at a time."""
    size = file.seek(0, 2)
    if not size:
        yield Damage(0, "cut")
    start: int | None = 0
    while start is not None and start < size:
        member = Member(file, start)
        try:
            record, problem = _only_record(member)
        except NotByRecord:
            raise
        except EOFError:
            record, problem = None, "cut"
        except OSError:
            raise
        except Exception:  # warcio has any error for what is no record
            record, problem = None, "damaged"
        if problem:
            yield Damage(start, problem)
        if record is None:
            start = _next_start(file, start + 1)
            continue
        record.offset, record.length = start, member.end - start
        yield record
        start = member.end


def _only_record(member: Member) -> tuple[Record | None, str]:
    """The record of a piece, and what is wrong with it."""
    records = ArchiveIterator(member, check_digests=True)
    found = next(records, None)
    if found is None:
        return None, "damaged"
    record = _record(found)
    while found.raw_stream.read(CHUNK):
        pass
    missing = getattr(found.raw_stream, "limit", 0)
    # a few bytes first: of a file that ends early, more would be an error before this is seen
    if _START.match(records.reader.read(64).lstrip()):
        raise NotByRecord
    while records.reader.read(CHUNK):
        pass
    if missing:
        return None, "cut"
    wrong = any("block digest failed" in problem for problem in _problems(found))
    return record, "digest" if wrong else ""


def _problems(found: Any) -> list[str]:
    checker = getattr(found, "digest_checker", None)
    return [str(problem) for problem in getattr(checker, "problems", None) or []]


def _next_start(file: IO[bytes], after: int) -> int | None:
    """Where the next record begins that can be unpacked."""
    place = after
    while True:
        file.seek(place)
        window = file.read(CHUNK)
        at = window.find(_GZIP)
        if at < 0:
            if len(window) < CHUNK:
                return None
            place += len(window) - len(_GZIP) + 1
            continue
        place += at
        file.seek(place)
        try:
            head = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(file.read(4096), 16)
        except zlib.error:
            head = b""
        if _START.match(head):
            return place
        place += 1


def _record(found: Any) -> Record:
    headers, http = found.rec_headers, found.http_headers
    record = Record(
        type=str(found.rec_type or ""),
        id=_bare(headers.get_header("WARC-Record-ID")),
        url=header_address(headers.get_header("WARC-Target-URI")),
        date=str(headers.get_header("WARC-Date") or ""),
        offset=0,
        length=0,
        concurrent=[
            _bare(value) for name, value in headers.headers if name.lower() == "warc-concurrent-to"
        ],
        digest=str(headers.get_header("WARC-Payload-Digest") or ""),
        refers_to=header_address(headers.get_header("WARC-Refers-To-Target-URI")),
    )
    if record.type == "request" and http is not None:
        record.method = str(http.protocol or "").upper()
        record.request_type = str(http.get_header("Content-Type") or "")
        record.destination = str(http.get_header("Sec-Fetch-Dest") or "").strip().lower()
        record.private = any(
            (value := http.get_header(name)) and "<masked>" not in value
            for name in ("Cookie", "Authorization", "Proxy-Authorization")
        )
        if record.method in ("POST", "PUT"):
            record.body = found.raw_stream.read(MAX_BODY)
    elif http is not None:
        code = str(http.statusline or "").strip().partition(" ")[0]
        record.status = int(code) if code.isdigit() and len(code) == 3 else 0
        record.mime = _mime(http.get_header("Content-Type"))
    elif record.type == "resource":
        record.mime = _mime(headers.get_header("Content-Type"))
    return record


def _mime(value: Any) -> str:
    return str(value or "").partition(";")[0].strip().lower()


def _bare(value: Any) -> str:
    return str(value or "").strip().strip("<>")


__all__ = [
    "Damage",
    "Hashing",
    "NotByRecord",
    "Record",
    "Unpacked",
    "Unxz",
    "is_gzip",
    "is_xz",
    "per_record",
    "scan",
    "xz_decoder",
]
