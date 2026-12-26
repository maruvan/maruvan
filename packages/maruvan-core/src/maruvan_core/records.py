"""The records of one WARC file, for a person who wants to see what was saved (FR-VIEW-61,
ADR-0044).

:class:`Records` reads the file once and keeps what is said about each record in a temporary
SQLite file. The content of a record is read again from its place in the file when it is asked
for. The file may be damaged or made by another program: what can be read of it is shown.
"""

from __future__ import annotations

import json
import mimetypes
import posixpath
import re
import sqlite3
import threading
import zlib
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from email.message import Message
from pathlib import Path
from typing import IO, Any
from urllib.parse import unquote, urlsplit

from warcio.archiveiterator import ArchiveIterator
from warcio.exceptions import ArchiveLoadFailed

from .encoding import header_charset, html_encoding, text_encoding
from .errors import MaruvanError
from .files import (
    HEAD_BYTES,
    SHOWN_IMAGES,
    TEXT_BYTES,
    Preview,
    beginning,
    folded,
    looks_like_text,
)
from .http import CHUNK
from .opened import CaptureClosed, Document, Tables, date_text, web_address
from .view import is_program
from .warc import header_address, warc_fields

MAX_PAGE = 100
MAX_NAME = 120
KEPT_PAYLOADS = 4
"""Contents of records that lie unpacked for a browser."""
MAX_UNPACKED = 1024**3
"""How large a compressed content may become on the disk; what is not compressed has no limit."""
FIELDS_BYTES = 256 * 1024
"""How much of a metadata record is read to find the file that it stands for."""
_ID = re.compile(r"[<>]")
_STATUS = re.compile(r"\d{3}")
_GZIP = b"\x1f\x8b"
_UNSAFE = re.compile(r"[\x00-\x1f/\\:]+")
_COLUMNS = "n, offset, id, type, url, method, status, mime, size, date"
_ENTRY = 10
"""How many they are."""


class Records(Tables):
    """The records of a WARC file. Safe to use from several threads."""

    def __init__(self, source: Path, workdir: Path, closed: Callable[[], bool]) -> None:
        """``closed`` stops the reading of a large file that nobody waits for any more."""
        self.source = source
        self.workdir = workdir
        self.damaged = False
        """The file could not be read to its end."""
        self._last = (0, 0)
        """Where the last record begins and ends."""
        self._given_up = closed
        self._unpacking = threading.Lock()
        self._payloads: OrderedDict[int, Path] = OrderedDict()
        workdir.mkdir(parents=True, exist_ok=True)
        super().__init__(workdir / "records.sqlite")

    def _load(self) -> None:
        self.db.execute(
            "CREATE TABLE records (n INTEGER PRIMARY KEY, offset INTEGER, id TEXT, type TEXT, "
            "url TEXT, fold TEXT, method TEXT, status INTEGER, mime TEXT, size INTEGER, "
            "date TEXT, goes_with TEXT, stored_at TEXT, again TEXT, again_date TEXT)"
        )
        self._read()
        for column in ("offset", "id", "goes_with", "type"):
            self.db.execute(f"CREATE INDEX records_{column} ON records ({column}, n)")

    # --- reading ---------------------------------------------------------------------------

    def _read(self) -> None:
        with self.source.open("rb") as stream:
            records = ArchiveIterator(stream)
            try:
                for record in records:
                    if self._given_up():
                        raise CaptureClosed
                    self._add(records, record)
                self.damaged = self.damaged or not self._ends_well()
            except (CaptureClosed, sqlite3.Error):
                raise
            except OSError as exc:
                raise MaruvanError(
                    f"cannot read {self.source.name}: {exc.strerror or exc}"
                ) from None
            except Exception:
                # warcio has no error of its own for most kinds of damage
                self.damaged = True

    def _ends_well(self) -> bool:
        """Whether the file ends with its last record: warcio does not say that one was cut."""
        offset, end = self._last
        with self.source.open("rb") as stream:
            stream.seek(offset)
            if stream.read(2) != _GZIP:
                stream.seek(end)
                return not stream.read(CHUNK).strip(b"\r\n")
            stream.seek(offset)
            member = zlib.decompressobj(wbits=31)
            while not member.eof and (chunk := stream.read(CHUNK)):
                member.decompress(chunk)
            return member.eof and not member.unused_data and not stream.read(1)

    def _add(self, records: Any, record: Any) -> None:
        headers, http = record.rec_headers, record.http_headers
        kind = str(record.rec_type or "")
        method = status = stored = None
        if http is not None:
            mime = http.get_header("Content-Type")
            if kind == "request":
                method = str(http.protocol or "")
            elif found := _STATUS.match(str(http.statusline or "")):
                status = int(found.group())
        else:
            mime = headers.get_header("Content-Type")
        body = b""
        size = 0
        while chunk := record.raw_stream.read(CHUNK):
            size += len(chunk)
            if kind == "metadata" and len(body) < FIELDS_BYTES:
                body += chunk
        if getattr(record.raw_stream, "limit", None) != 0:
            self.damaged = True  # the file ends inside the record
        if not kind:
            return
        offset = int(records.get_record_offset())  # known once the record is read to its end
        self._last = offset, offset + int(records.get_record_length())
        if kind == "metadata":
            fields = warc_fields(body)
            stored = _value(fields, "payload-stored-at")
            code = _STATUS.match(_value(fields, "response-status") or "")
            status = int(code.group()) if code else None
        url = header_address(headers.get_header("WARC-Target-URI"))
        self.db.execute(
            "INSERT INTO records (offset, id, type, url, fold, method, status, mime, size, date, "
            "goes_with, stored_at, again, again_date) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                offset,
                _bare(headers.get_header("WARC-Record-ID")),
                kind,
                url,
                folded(f"{url} {unquote(url)}" if "%" in url else url),
                method,
                status,
                (mime or "").partition(";")[0].strip().lower() or None,
                size,
                headers.get_header("WARC-Date"),
                _bare(headers.get_header("WARC-Concurrent-To")),
                stored,
                header_address(headers.get_header("WARC-Refers-To-Target-URI")),
                headers.get_header("WARC-Refers-To-Date"),
            ),
        )

    # --- what the pages ask for ------------------------------------------------------------

    def page(
        self, *, query: str | None = None, kind: str | None = None, offset: int = 0, limit: int = 50
    ) -> Document:
        """``limit`` records from the place ``offset`` on, in the order of the file: those whose
        address has all words of ``query``, or only those of the type ``kind``."""
        offset, limit = max(0, offset), max(1, min(limit, MAX_PAGE))
        where, values = _where(query, kind)
        with self._reading():
            types = self.db.execute(
                "SELECT type, count(*) FROM records GROUP BY type ORDER BY 2 DESC"
            )
            total = self.db.execute(
                f"SELECT count(*) FROM records WHERE {where}", values
            ).fetchone()[0]
            rows = self.db.execute(
                f"SELECT {_COLUMNS} FROM records WHERE {where} ORDER BY n LIMIT ? OFFSET ?",
                (*values, limit, offset),
            )
            return {
                "total": total,
                "offset": offset,
                "types": {name: count for name, count in types},
                "damaged": self.damaged,
                "records": [_entry(row) for row in rows],
            }

    def item(
        self, record: str, *, query: str | None = None, kind: str | None = None
    ) -> Document | None:
        """Everything that a record says, those that go with it, and its place in the list.
        ``record`` is a locator of a ``raw_ref``: its ``WARC-Record-ID`` or ``offset:N``.
        ``None``: the file has no such record."""
        where, values = _where(query, kind)
        with self._reading():
            row = self._find(record)
            if row is None:
                return None
            entry = _entry(row[:_ENTRY])
            n, goes_with, stored = row[0], row[_ENTRY], row[_ENTRY + 1]
            place = self.db.execute(
                f"SELECT count(*) FROM records WHERE {where} AND n < ?", (*values, n)
            ).fetchone()[0]
            near: Document = {}
            for name, sign, way in (("previous", "<", "DESC"), ("next", ">", "ASC")):
                found = self.db.execute(
                    f"SELECT {_COLUMNS} FROM records WHERE {where} AND n {sign} ? "
                    f"ORDER BY n {way} LIMIT 1",
                    (*values, n),
                ).fetchone()
                near[name] = _entry(found) if found else None
            others = self.db.execute(
                f"SELECT {_COLUMNS} FROM records WHERE n <> ? AND (id = ? OR goes_with = ? "
                "OR (goes_with = ? AND goes_with <> '')) ORDER BY n LIMIT 20",
                (n, goes_with or None, row[2] or None, goes_with),
            )
            related = [_entry(one) for one in others]
            again, when = row[-2:]
            same = self.db.execute(
                f"SELECT {_COLUMNS} FROM records WHERE url = ? AND date = ? AND type = 'response' "
                "LIMIT 1",
                (again, when),
            ).fetchone()
        with self._at(row[1]) as content:
            headers, http = content.rec_headers, content.http_headers
            preview = self._preview(entry, content)
        name = _file_name(entry, http)
        return {
            **entry,
            **near,
            "place": place,
            "related": related,
            "headers": _pairs(headers.headers),
            "http_line": _http_line(http),
            "http_headers": _pairs(http.headers) if http else [],
            "name": name,
            "program": is_program(name),
            "stored_at": stored,
            "preview": preview,
            # the content of a revisit is that of another record
            "same_as": {"url": again, "date": date_text(when), "record": same and _entry(same)}
            if again
            else None,
        }

    def content(self, record: str) -> Document | None:
        """The beginning of the content of a record, as :meth:`Files.content` gives it."""
        with self._reading():
            row = self._find(record)
        if row is None:
            return None
        mime = _entry(row[:_ENTRY])["mime"] or ""
        with self._at(row[1]) as found:
            declared = (found.http_headers or found.rec_headers).get_header("Content-Type")

            def encoding_of(data: bytes) -> str:
                if "html" in mime:
                    return html_encoding(data, declared)
                return header_charset(declared) or text_encoding(data)

            about = beginning(found.content_stream(), TEXT_BYTES, encoding_of)
        if not about["cut"] and mime.endswith(("/json", "+json")):
            about["text"] = _in_lines(about["text"])
        return about

    def payload(self, record: str) -> tuple[Path, str, str] | None:
        """The content of a record as a file, its type and its name. It is unpacked first: a
        film is asked for in parts, and a compressed file cannot be opened in the middle."""
        with self._reading():
            row = self._find(record)
        if row is None:
            return None
        entry = _entry(row[:_ENTRY])
        with self._unpacking, self._at(row[1]) as found:
            path = self._payloads.pop(row[0], None)
            if path is None:
                path = self.workdir / f"payload-{row[0]}"
                with path.open("wb") as out:
                    self._unpack(entry, found.content_stream(), out)
            self._payloads[row[0]] = path
            while len(self._payloads) > KEPT_PAYLOADS:
                _, old = self._payloads.popitem(last=False)
                with suppress(OSError):  # Windows keeps a file that somebody reads
                    old.unlink()
            name = _file_name(entry, found.http_headers)
        return path, entry["mime"] or "application/octet-stream", name

    # --- parts of the answers --------------------------------------------------------------

    def _find(self, record: str) -> tuple[Any, ...] | None:
        kind, _, number = record.partition(":")
        column, value = ("id", _bare(record)) if kind != "offset" else ("offset", number)
        if not value or (column == "offset" and not (number.isdigit() and len(number) < 19)):
            return None
        row: tuple[Any, ...] | None = self.db.execute(
            f"SELECT {_COLUMNS}, goes_with, stored_at, again, again_date FROM records "
            f"WHERE {column} = ? "
            "ORDER BY n LIMIT 1",
            (int(value) if column == "offset" else value,),
        ).fetchone()
        return row

    @contextmanager
    def _at(self, offset: int) -> Iterator[Any]:
        """The record that begins there."""
        with self.source.open("rb") as stream:
            stream.seek(offset)
            try:
                record = next(iter(ArchiveIterator(stream)))
            except (ArchiveLoadFailed, StopIteration):
                raise MaruvanError(
                    f"cannot read the record at {offset} of {self.source.name}"
                ) from None
            yield record

    def _unpack(self, entry: Document, content: Any, out: IO[bytes]) -> None:
        written = 0
        try:
            while chunk := content.read(CHUNK):
                written += len(chunk)
                if written > max(MAX_UNPACKED, entry["size"]):
                    raise MaruvanError(f"the content of {entry['record']} is too large")
                out.write(chunk)
        except (EOFError, zlib.error) as exc:
            raise MaruvanError(f"cannot unpack {entry['record']}: {exc}") from None

    def _preview(self, entry: Document, content: Any) -> Preview:
        """By the type that the server gave: an address says little about what it answers."""
        mime = entry["mime"] or ""
        if not entry["size"]:
            return "none"
        if mime in SHOWN_IMAGES:
            return "image"
        if mime.startswith("video/"):
            return "video"
        if mime.startswith("audio/"):
            return "audio"
        if mime == "application/pdf":
            return "pdf"
        try:
            head = content.content_stream().read(HEAD_BYTES)
        except (OSError, EOFError, zlib.error):
            return "none"
        return "text" if looks_like_text(head) else "none"


def _where(query: str | None, kind: str | None) -> tuple[str, list[Any]]:
    words = folded(query or "").split()
    parts, values = ["1"], []
    if words:
        parts += ["instr(fold, ?)"] * len(words)
        values += words
    if kind:
        parts.append("type = ?")
        values.append(kind)
    return " AND ".join(parts), values


def _entry(row: tuple[Any, ...]) -> Document:
    _, offset, record_id, kind, url, method, status, mime, size, date = row
    return {
        # the locator of a raw_ref; one of another program may have no id
        "record": record_id or f"offset:{offset}",
        "offset": offset,
        "type": kind,
        "url": url or None,
        "address": web_address(url),
        "method": method or None,
        "status": status,
        "mime": mime,
        "size": size,
        "date": date_text(date),
    }


def _bare(value: Any) -> str:
    """A record id without its brackets."""
    return _ID.sub("", str(value or "")).strip()


def _pairs(headers: Any) -> list[Document]:
    return [{"name": str(name), "value": str(value)} for name, value in headers]


def _http_line(http: Any) -> str | None:
    """The first line of the HTTP message."""
    if http is None:
        return None
    # warcio takes the method of a request for the protocol
    return f"{http.protocol} {http.statusline}".strip()


def _value(pairs: list[tuple[str, str]], name: str) -> str | None:
    return next((value for key, value in pairs if key.lower() == name), None)


def _file_name(entry: Document, http: Any) -> str:
    """A name for the content of a record: that of the server, else the end of its address."""
    name = None
    if http is not None and entry["type"] != "request":
        about = Message()
        about["Content-Disposition"] = http.get_header("Content-Disposition") or ""
        name = about.get_filename()
    if not name:
        try:
            path = urlsplit(entry["url"] or "").path
        except ValueError:
            path = ""
        name = unquote(posixpath.basename(path.rstrip("/")))
    name = _UNSAFE.sub("_", name).strip(" .")[-MAX_NAME:] or "record"
    ending = mimetypes.guess_extension(entry["mime"] or "", strict=False) or ""
    return name if "." in name or not ending else name + ending


def _in_lines(text: str) -> str:
    """JSON that came in one line, as people read it."""
    try:
        return json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except (ValueError, RecursionError):
        return text


__all__ = ["Records"]
