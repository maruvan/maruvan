"""The records of the WARC files of a finished capture by their URL, for a normalizer
(FR-ENT-07).

A strategy that saves files records every exchange in ``data/api/``. The body of a file is in
a response or a resource record, or, by ``payload_policy``, only in ``data/files/``: a metadata
record then has the headers, the digest and the path (FR-REC-04). :class:`WarcIndex` reads the
WARC files once and gives a record of either kind in the same form.

A file that is cut or damaged is an error: entities made from what is left of it would look
as if the rest had never been saved.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from types import TracebackType
from typing import IO, Any, Self
from urllib.parse import urljoin

from warcio.archiveiterator import ArchiveIterator
from warcio.exceptions import ArchiveLoadFailed

from .errors import MaruvanError
from .http import CHUNK, REDIRECT_STATUSES
from .normalize import CaptureReader
from .warc import mask_url

ANSWERS = ("response", "metadata")
"""Records of an HTTP answer: with its body, or with the path of the body."""
SAVED_FILES = ("resource", "metadata")
"""Records of a file that came over something else than HTTP."""
_HEADER = "response-header-"


@dataclass(frozen=True)
class WarcRecord:
    """A response, resource or metadata record."""

    n: int
    """Its place among all records of the capture."""
    type: str
    id: str
    """``WARC-Record-ID``, the ``locator`` of a ``raw_ref``."""
    url: str
    """``WARC-Target-URI`` with masked secrets, as entities have it."""
    file: str
    offset: int
    method: str | None
    """HTTP method of the request it answers."""
    status: int | None
    """HTTP status; ``None`` when it did not come over HTTP."""
    headers: list[tuple[str, str]]
    """HTTP headers of the answer."""
    fields: list[tuple[str, str]]
    """Fields of the metadata record, or of the one that goes with a resource record."""
    truncated: bool
    size: int
    """Bytes of the body, wherever it is."""
    sha256: str
    stored_at: str | None
    """``files/…`` when the body is there and not in the record."""

    @property
    def ok(self) -> bool:
        """An HTTP 200 whose body came whole."""
        return self.status == 200 and not self.truncated

    def header(self, name: str) -> str | None:
        return _value(self.headers, name)

    def field(self, name: str) -> str | None:
        return _value(self.fields, name)


class WarcIndex:
    """The records of ``data/api/`` in a SQLite file: those of a large bucket do not fit in
    memory. Reads the files when it is made; use it as a context manager."""

    def __init__(self, capture: CaptureReader, folder: str = "api") -> None:
        self.capture = capture
        self.folder = folder
        self.db = sqlite3.connect(capture.tmp / f"warc-{folder}.sqlite", isolation_level=None)
        try:
            self.db.execute("PRAGMA journal_mode = OFF")
            self.db.execute("PRAGMA synchronous = OFF")
            self.db.execute(
                "CREATE TABLE records (n INTEGER PRIMARY KEY, type TEXT, id TEXT, url TEXT, "
                "file TEXT, offset INTEGER, method TEXT, status INTEGER, headers TEXT, "
                "fields TEXT, truncated INTEGER, size INTEGER, sha256 TEXT, stored_at TEXT, "
                "sha1 TEXT, md5 TEXT)"
            )
            self.db.execute("CREATE INDEX records_id ON records (id)")
            self.db.execute("BEGIN")
            for path in capture.artifacts(f"{folder}/"):
                if path.endswith(".warc.gz"):
                    self._read(path)
            self.db.execute("CREATE INDEX records_url ON records (url, n)")
            self.db.execute("COMMIT")
        except BaseException:
            self.db.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.db.close()

    # --- asking ------------------------------------------------------------------------

    def last(self, url: str, *types: str, method: str | None = None) -> WarcRecord | None:
        """The last record of ``url``: a capture that was interrupted right after it wrote a
        record fetches the same URL again and goes on with the new one."""
        return self._one("ORDER BY n DESC", url, types, method)

    def answer(self, url: str, method: str = "GET") -> WarcRecord | None:
        """The last answer to a request for ``url``, after its redirects."""
        record = self.last(url, *ANSWERS, method=method)
        return self.follow(record) if record is not None else None

    def follow(self, record: WarcRecord) -> WarcRecord:
        """The answer that the redirects starting with ``record`` led to; ``record`` itself
        when it is no redirect. The next request is recorded after it, so this ends."""
        while record.status in REDIRECT_STATUSES and (location := record.header("location")):
            url = urljoin(record.url, location)
            found = self._one("AND n > ? ORDER BY n", url, ANSWERS, record.method, record.n)
            if found is None:
                break  # the capture stopped here
            record = found
        return record

    def _one(
        self, rest: str, url: str, types: tuple[str, ...], method: str | None, *more: int
    ) -> WarcRecord | None:
        kinds = ", ".join("?" * len(types))
        row = self.db.execute(
            f"SELECT {_COLUMNS} FROM records WHERE url = ? AND type IN ({kinds}) "
            f"AND (? IS NULL OR method = ?) {rest} LIMIT 1",
            (mask_url(url), *types, method, method, *more),
        ).fetchone()
        return _record(row) if row is not None else None

    def records(self, *types: str) -> Iterator[WarcRecord]:
        """All records of these types in the order of the capture."""
        kinds = ", ".join("?" * len(types))
        rows = self.db.execute(
            f"SELECT {_COLUMNS} FROM records WHERE type IN ({kinds}) ORDER BY n", types
        )
        yield from map(_record, rows)

    def body(self, record: WarcRecord) -> bytes:
        """The body of a listing or an API answer: it is read into memory."""
        if record.stored_at is not None:
            return self.capture.path(record.stored_at).read_bytes()
        with self.capture.path(f"{self.folder}/{record.file}").open("rb") as fh:
            fh.seek(record.offset)
            body: bytes = next(iter(ArchiveIterator(fh))).raw_stream.read()
        return body

    def digests(self, record: WarcRecord) -> dict[str, str]:
        """``sha256``, ``sha1`` and ``md5`` of the body, to compare with those of the source."""
        if record.stored_at is None:
            sha1, md5 = self.db.execute(
                "SELECT sha1, md5 FROM records WHERE n = ?", (record.n,)
            ).fetchone()
            return {"sha256": record.sha256, "sha1": sha1, "md5": md5}
        try:
            with self.capture.path(record.stored_at).open("rb") as fh:
                _, digests = _digests(fh)
        except OSError as exc:
            raise MaruvanError(f"cannot read data/{record.stored_at}: {exc}") from None
        if digests["sha256"] != record.sha256:
            raise MaruvanError(f"data/{record.stored_at} is not the file that was saved")
        return digests

    # --- reading -----------------------------------------------------------------------

    def _read(self, name: str) -> None:
        path = self.capture.path(name)
        try:
            if path.stat().st_size != self.capture.file_info(name)["size"]:
                raise MaruvanError(f"data/{name} is damaged: its size is not that of the manifest")
            with path.open("rb") as fh:
                iterator = ArchiveIterator(fh, check_digests="raise")
                for record in iterator:
                    self._add(path.name, iterator, record)
        except (OSError, EOFError, ArchiveLoadFailed) as exc:
            raise MaruvanError(f"cannot read data/{name}: {exc}") from None

    def _add(self, file: str, iterator: Any, record: Any) -> None:
        headers = record.rec_headers
        about = headers.get_header("WARC-Concurrent-To")
        if record.rec_type == "request":
            method = str(record.http_headers.protocol) if record.http_headers else None
            self.db.execute("UPDATE records SET method = ? WHERE id = ?", (method, about))
            return
        if record.rec_type not in ("response", "resource", "metadata"):
            return
        row: dict[str, Any] = {
            "type": str(record.rec_type),
            "id": str(headers.get_header("WARC-Record-ID")),
            # a masked secret is `<masked>` in entities and `%3Cmasked%3E` in WARC
            "url": mask_url(str(headers.get_header("WARC-Target-URI") or "").strip("<>")),
            "file": file,
            "truncated": int(bool(headers.get_header("WARC-Truncated"))),
        }
        if record.rec_type == "metadata":
            fields = _fields(record.raw_stream.read())
            if about and self._describe(str(about), fields):
                return
            row |= _answer_of(fields)
        else:
            if record.http_headers is not None:
                code = str(record.http_headers.statusline or "").partition(" ")[0]
                row["status"] = int(code) if code.isdigit() else None
                row["headers"] = json.dumps(record.http_headers.headers)
            row["size"], digests = _digests(record.raw_stream)
            row |= digests
        # known once the record is read to its end
        row["offset"] = int(iterator.get_record_offset())
        names = ", ".join(row)
        self.db.execute(
            f"INSERT INTO records ({names}) VALUES ({', '.join('?' * len(row))})",
            tuple(row.values()),
        )

    def _describe(self, about: str, fields: list[tuple[str, str]]) -> bool:
        """Fields of a metadata record that goes with another record."""
        cursor = self.db.execute(
            "UPDATE records SET fields = ? WHERE id = ?", (json.dumps(fields), about)
        )
        return cursor.rowcount > 0


_COLUMNS = (
    "n, type, id, url, file, offset, method, status, headers, fields, truncated, size, sha256, "
    "stored_at"
)


def _record(row: tuple[Any, ...]) -> WarcRecord:
    n, kind, record_id, url, file, offset, method, status, headers, fields, *rest = row
    truncated, size, sha256, stored_at = rest
    return WarcRecord(
        n=n,
        type=kind,
        id=record_id,
        url=url,
        file=file,
        offset=offset,
        method=method,
        status=status,
        headers=[(name, value) for name, value in json.loads(headers or "[]")],
        fields=[(name, value) for name, value in json.loads(fields or "[]")],
        truncated=bool(truncated),
        size=int(size or 0),
        sha256=sha256 or "",
        stored_at=stored_at,
    )


def _fields(body: bytes) -> list[tuple[str, str]]:
    """The pairs of ``application/warc-fields`` content; a name may come several times."""
    pairs = []
    for line in body.decode("utf-8", errors="replace").split("\r\n"):
        name, colon, value = line.partition(": ")
        if colon:
            pairs.append((name, value))
    return pairs


def _answer_of(fields: list[tuple[str, str]]) -> dict[str, Any]:
    """What a metadata record says about the answer it stands for (FR-REC-04)."""
    status = (_value(fields, "response-status") or "").partition(" ")[0]
    length = _value(fields, "payload-length") or ""
    headers = [
        (name.removeprefix(_HEADER), value) for name, value in fields if name.startswith(_HEADER)
    ]
    return {
        "status": int(status) if status.isdigit() else None,
        "headers": json.dumps(headers),
        "fields": json.dumps(fields),
        "size": int(length) if length.isdigit() else 0,
        "sha256": _value(fields, "payload-sha256"),
        "stored_at": (_value(fields, "payload-stored-at") or "").removeprefix("data/") or None,
    }


def _value(pairs: list[tuple[str, str]], name: str) -> str | None:
    name = name.lower()
    return next((value for key, value in pairs if key.lower() == name), None)


def _digests(stream: IO[bytes]) -> tuple[int, dict[str, str]]:
    sha256 = hashlib.sha256()
    sha1, md5 = hashlib.sha1(usedforsecurity=False), hashlib.md5(usedforsecurity=False)
    size = 0
    while chunk := stream.read(CHUNK):
        size += len(chunk)
        for digest in (sha256, sha1, md5):
            digest.update(chunk)
    return size, {
        "sha256": sha256.hexdigest(),
        "sha1": sha1.hexdigest(),
        "md5": md5.hexdigest(),
    }


__all__ = ["ANSWERS", "SAVED_FILES", "WarcIndex", "WarcRecord"]
