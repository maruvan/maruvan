"""Responses read back from the WARC files of a capture (FR-JOB-08).

A crawl that continues a capture stopped by a limit takes the saved responses from here
instead of the network. Each one comes as the :class:`~maruvan_core.http.Captured` that was
recorded, with its body in a temporary file and the place of its record in the WARC file.
A crawl that looks through its own saved pages again for links (FR-CRW-14) reads them here
too, and leaves the bodies it has no use for where they are.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from collections.abc import Callable, Generator, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from warcio.archiveiterator import ArchiveIterator
from warcio.bufferedreaders import ChunkedDataReader
from warcio.exceptions import ArchiveLoadFailed

from .http import CHUNK, Captured
from .warc import DROPPED_RESPONSE_HEADERS, header_address

HTTP_RECORDS = ("response", "revisit")
NO_BODY = "maruvan-no-body"
"""Name of the body file of a record whose body was not read: the file does not exist."""

BodyFilter = Callable[[str, int, str], bool]
"""Whether the body of a record is wanted, by its URL, HTTP status and MIME type."""


@dataclass
class Saved:
    """A response or revisit record of a WARC file."""

    captured: Captured
    """The response as it was recorded. A revisit record has no body: ``size`` is 0 and
    the body file is empty; the body is in the response record with the same digest."""
    record_type: str
    """``response`` or ``revisit``."""
    file: str
    offset: int
    length: int
    date: str
    """``WARC-Date`` of the record."""
    digest: str
    """``WARC-Payload-Digest``; empty when the record has none."""
    capture_id: str | None
    """The capture that wrote the file: ``isPartOf`` of its warcinfo record."""
    body: bool = True
    """False when the body was left out by the ``bodies`` filter: there is no body file,
    and the size and the digests of the response are not set."""
    refers_to: str = ""
    """For a revisit record, the URL of the response that has the body."""

    @property
    def end(self) -> int:
        """Where the next record of the file starts."""
        return self.offset + self.length

    def ids(self) -> dict[str, str]:
        """The place of the record, as :class:`~maruvan_core.warc.WarcRecorder` returns it."""
        ids = {
            "file": self.file,
            "offset": str(self.offset),
            "length": str(self.length),
            "date": self.date,
            "payload_digest": self.digest,
            "record_type": self.record_type,
        }
        if self.capture_id:
            ids["capture_id"] = self.capture_id
        return ids


def saved_responses(
    path: Path, tmp: Path, *, start: int = 0, bodies: BodyFilter | None = None
) -> Iterator[Saved]:
    """Response and revisit records of a WARC file from byte ``start`` on, in file order.

    ``start`` is the offset of a record, such as :attr:`Saved.end` of the last one read.
    The body of each record goes to a file under ``tmp``; the caller removes it. With
    ``bodies``, only the records it accepts get their body read: the others still come,
    with :attr:`Saved.body` false, so a large file that is not needed is not copied.
    """
    capture_id = warc_capture_id(path) if start else None
    yield from _records(path, tmp, start, capture_id, bodies)


def saved_at(path: Path, offset: int, tmp: Path) -> Saved | None:
    """The response or revisit record that starts at ``offset``, or ``None``."""
    records = _records(path, tmp, offset, None, None)
    try:
        saved = next(records, None)
    except ArchiveLoadFailed:
        return None  # no record starts there
    finally:
        records.close()
    if saved is not None and saved.offset != offset:
        saved.captured.body_path.unlink(missing_ok=True)
        return None
    return saved


@dataclass(frozen=True)
class Head:
    """A response or revisit record without its body."""

    captured: Captured
    """The size and the digests are not set."""
    record_id: str
    date: str
    """``WARC-Date``."""
    refers_to: str
    """For a revisit record, the URL of the response that has the body."""


def read_head(path: Path, offset: int) -> Head | None:
    """The response or revisit record that starts at ``offset``: only its beginning is read."""
    with path.open("rb") as fh:
        fh.seek(offset)
        try:
            record = next(iter(ArchiveIterator(fh)), None)
        except ArchiveLoadFailed:
            return None
        if record is None or record.rec_type not in HTTP_RECORDS or record.http_headers is None:
            return None
        headers = record.rec_headers
        return Head(
            _captured(record, path.parent, lambda *_: False),
            str(headers.get_header("WARC-Record-ID") or ""),
            str(headers.get_header("WARC-Date") or ""),
            header_address(headers.get_header("WARC-Refers-To-Target-URI")),
        )


def head_at(path: Path, offset: int) -> Captured | None:
    """The response of :func:`read_head`."""
    head = read_head(path, offset)
    return head.captured if head is not None else None


def body_of(record: Any) -> Any:
    """The body of a record as a stream, without the chunks of HTTP. Maruvan records a body
    without them; other programs keep them, with their header (ADR-0059)."""
    http = record.http_headers
    coding = str(http.get_header("transfer-encoding") or "") if http is not None else ""
    if "chunked" in coding.lower():
        return ChunkedDataReader(record.raw_stream, decomp_type=None)
    return record.raw_stream


def warc_capture_id(path: Path) -> str | None:
    """``isPartOf`` of the warcinfo record a WARC file starts with."""
    with path.open("rb") as fh:
        for record in ArchiveIterator(fh):
            if record.rec_type != "warcinfo":
                return None
            return _is_part_of(record.raw_stream.read())
    return None


def _records(
    path: Path, tmp: Path, start: int, capture_id: str | None, bodies: BodyFilter | None
) -> Generator[Saved, None, None]:
    with path.open("rb") as fh:
        fh.seek(start)
        iterator = ArchiveIterator(fh)
        for record in iterator:
            if record.rec_type == "warcinfo":
                capture_id = _is_part_of(record.raw_stream.read())
                continue
            if record.rec_type not in HTTP_RECORDS or record.http_headers is None:
                continue
            captured = _captured(record, tmp, bodies)
            headers = record.rec_headers
            # the offset and the length are known once the record is read to its end
            yield Saved(
                body=captured.body_path.name != NO_BODY,
                captured=captured,
                record_type=str(record.rec_type),
                file=path.name,
                offset=int(iterator.get_record_offset()),
                length=int(iterator.get_record_length()),
                date=str(headers.get_header("WARC-Date") or ""),
                digest=str(headers.get_header("WARC-Payload-Digest") or ""),
                capture_id=capture_id,
                refers_to=header_address(headers.get_header("WARC-Refers-To-Target-URI")),
            )


def _captured(record: Any, tmp: Path, bodies: BodyFilter | None) -> Captured:
    """The recorded response; its payload is copied as it is stored (FR-REC-01)."""
    http = record.http_headers
    code, _, reason = str(http.statusline or "").strip().partition(" ")
    headers = record.rec_headers
    captured = Captured(
        url=header_address(headers.get_header("WARC-Target-URI")),
        status=int(code) if code.isdigit() else 0,
        reason=reason,
        http_version=str(http.protocol or "HTTP/1.1"),
        request_headers=[],
        response_headers=[
            (str(key), str(value))
            for key, value in http.headers
            if str(key).lower() not in DROPPED_RESPONSE_HEADERS
        ],
        body_path=tmp / NO_BODY,
        size=0,
        sha256="",
        sha1="",
        ip=headers.get_header("WARC-IP-Address") or None,
        truncated=headers.get_header("WARC-Truncated") or None,
    )
    if bodies is not None and not bodies(captured.url, captured.status, captured.mime):
        return captured
    sha1, sha256 = hashlib.sha1(usedforsecurity=False), hashlib.sha256()
    fd, name = tempfile.mkstemp(prefix="maruvan-", suffix=".body", dir=tmp)
    with os.fdopen(fd, "wb") as body:
        # the payload after the HTTP headers: not decoded, as the crawl got it
        payload = body_of(record)
        while chunk := payload.read(CHUNK):
            body.write(chunk)
            sha1.update(chunk)
            sha256.update(chunk)
            captured.size += len(chunk)
    captured.body_path = Path(name)
    captured.sha1, captured.sha256 = sha1.hexdigest(), sha256.hexdigest()
    return captured


def _is_part_of(fields: bytes) -> str | None:
    """``isPartOf`` of ``application/warc-fields`` content."""
    for line in fields.decode("utf-8", errors="replace").splitlines():
        key, _, value = line.partition(":")
        if key.strip().lower() == "ispartof" and value.strip():
            return value.strip()
    return None


__all__ = [
    "BodyFilter",
    "Head",
    "Saved",
    "body_of",
    "head_at",
    "read_head",
    "saved_at",
    "saved_responses",
    "warc_capture_id",
]
