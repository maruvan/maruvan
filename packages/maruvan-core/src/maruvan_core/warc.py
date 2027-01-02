"""WARC 1.1 recording with secret masking (FR-REC-01, FR-REC-02, FR-STO-04)."""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import os
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import IO, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from warcio.statusandheaders import StatusAndHeaders
from warcio.warcwriter import WARCWriter

from .routes import route_of
from .writing import Writes

MASK = "<masked>"
ALWAYS_MASKED = frozenset({"authorization", "x-api-key", "proxy-authorization"})
COOKIE_HEADERS = frozenset({"cookie", "set-cookie"})
MASKED_HEADERS = ALWAYS_MASKED | COOKIE_HEADERS
SECRET_PARAMS = frozenset({"access_token", "key", "token", "api_key", "apikey"})
DROPPED_RESPONSE_HEADERS = frozenset({"transfer-encoding"})
NOT_MODIFIED = "http://netpreserve.org/warc/1.1/revisit/server-not-modified"
"""The profile of a revisit record when the server did not send the payload again."""
URL_HEADERS = frozenset({"referer", "location", "content-location"})
INVITE_HOSTS = frozenset({"t.me", "telegram.me", "telegram.dog"})
"""Hosts of Telegram links: the hash of an invite link is the key to a chat."""
_INVITE_PATH = re.compile(r"^/(\+|joinchat/)([^/?#]+)")
"""Headers that carry a URL: a secret parameter in it is masked as in the target URI."""
DEFAULT_MAX_FILE_SIZE = 1024**3
_PLACEHOLDER = re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}$")
"""``${VAR}`` of a project file names where a secret comes from and is kept as it is."""
_URL_IN_TEXT = re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]*://(?:\$\{[^}\s]*\}|[^\s'\"<>\[\]{}])+")
_WRITTEN_PASSWORD = re.compile(r"(://[^/?#@:\s]*:)(?!\$\{)[^/@\s]+@")
_WRITTEN_PARAM = re.compile(
    rf"([?&](?:{'|'.join(sorted(SECRET_PARAMS))})=)(?!\$\{{)[^&#\s]+", re.IGNORECASE
)


def has_secret_param(url: str) -> bool:
    parts = urlsplit(url)
    return any(
        name.lower() in SECRET_PARAMS
        for query in (parts.query, _route_query(parts.fragment)[1])
        if query
        for name, _ in parse_qsl(query, keep_blank_values=True)
    )


def _route_query(fragment: str) -> tuple[str, str]:
    """The address after the ``#`` and the query of its own: ``/reset?token=…`` (ADR-0056)."""
    path, _, query = fragment.partition("?")
    return path, query if query and route_of(f"#{fragment}") else ""


def _mask_query(query: str) -> str | None:
    """The query with its secrets masked, or None when it has none."""
    pairs = parse_qsl(query, keep_blank_values=True)
    secret = [
        name.lower() in SECRET_PARAMS and not _PLACEHOLDER.match(value) for name, value in pairs
    ]
    if not any(secret):
        return None
    masked = [
        (name, MASK if hidden else value)
        for (name, value), hidden in zip(pairs, secret, strict=True)
    ]
    return urlencode(masked, safe="<>")


def headers_to_mask(
    *,
    mask_cookies: str,
    credentials: bool,
    urls: Iterable[str],
    extra: Iterable[str] = (),
) -> frozenset[str]:
    """Headers a capture masks in WARC (FR-REC-02, FR-REC-05, ADR-0016), in lower case.

    ``Cookie`` and ``Set-Cookie`` of an anonymous capture are server cookies of the
    crawler's own session and are recorded as they are. With credentials, or a URL that
    carries a secret (a link that works as a login), they are masked, as with
    ``mask_cookies: always``. ``extra`` are the headers the project adds
    (``network.mask_headers``).
    """
    added = frozenset(name.lower() for name in extra)
    if mask_cookies == "always" or credentials or any(has_secret_param(url) for url in urls):
        return MASKED_HEADERS | added
    return ALWAYS_MASKED | added


def mask_headers(
    headers: Iterable[tuple[str, str]], masked: frozenset[str] = MASKED_HEADERS
) -> list[tuple[str, str]]:
    """Secret headers become ``<masked>``; URL headers lose secret parameters (FR-REC-02)."""
    result = []
    for name, value in headers:
        lower = name.lower()
        if lower in masked:
            value = MASK
        elif lower in URL_HEADERS:
            value = mask_url(value)
        result.append((name, value))
    return result


def response_header_fields(
    headers: Iterable[tuple[str, str]], masked: frozenset[str] = MASKED_HEADERS
) -> list[tuple[str, str]]:
    """``response-header-*`` fields of a metadata record that stands for a response.

    Values are masked as in a response record (FR-REC-02); a repeated header, such as
    ``Set-Cookie``, gives one field per value.
    """
    return [
        (f"response-header-{name.lower()}", value) for name, value in mask_headers(headers, masked)
    ]


def mask_url(url: str) -> str:
    """Secret query parameters, also those of an address after the ``#``, the password of
    ``user:password@`` and the hash of a Telegram invite link (``t.me/+…``,
    ``t.me/joinchat/…``) become ``<masked>``."""
    parts = urlsplit(url)
    if parts.password and not _PLACEHOLDER.match(parts.password):
        userinfo, _, hostport = parts.netloc.rpartition("@")
        parts = parts._replace(netloc=f"{userinfo.split(':', 1)[0]}:{MASK}@{hostport}")
        url = urlunsplit(parts)
    if (parts.hostname or "").lower() in INVITE_HOSTS:
        invite = _INVITE_PATH.match(parts.path)
        if invite and not _PLACEHOLDER.match(invite.group(2)):
            path = f"/{invite.group(1)}{MASK}{parts.path[invite.end() :]}"
            parts = parts._replace(path=path)
            url = urlunsplit(parts)
    if parts.query and (query := _mask_query(parts.query)) is not None:
        parts = parts._replace(query=query)
        url = urlunsplit(parts)
    route, own = _route_query(parts.fragment)
    if own and (query := _mask_query(own)) is not None:
        url = urlunsplit(parts._replace(fragment=f"{route}?{query}"))
    return url


def mask_written_url(url: str) -> str:
    """:func:`mask_url` for what looks like an address in a text that Maruvan did not write. It may
    be none, such as an expression in the log of a tool, and can have a secret all the same."""
    try:
        return mask_url(url)
    except ValueError:
        url = _WRITTEN_PASSWORD.sub(rf"\1{MASK}@", url)
        return _WRITTEN_PARAM.sub(rf"\1{MASK}", url)


def header_address(value: Any) -> str:
    """The address in a WARC header, such as ``WARC-Target-URI``. Some programs write it as
    ``<https://…>``: brackets around the whole address are not a part of it. One at its end
    alone is, because a masked secret has it (:data:`MASK`)."""
    url = str(value or "").strip()
    return url[1:-1] if url.startswith("<") and url.endswith(">") else url


def mask_urls_in_text(text: str) -> str:
    """Every URL in a text through :func:`mask_url`: project files, README, titles.

    A comma that ends a URL belongs to a YAML flow list, not to the URL.
    """

    def replace(match: re.Match[str]) -> str:
        url = match.group(0)
        stripped = url.rstrip(",")
        return mask_written_url(stripped) + url[len(stripped) :]

    return _URL_IN_TEXT.sub(replace, text)


def mask_urls(value: Any) -> Any:
    """URLs in all strings of a JSON-like value, such as a manifest (FR-REC-02, FR-AUTH-04)."""
    if isinstance(value, str):
        return mask_urls_in_text(value)
    if isinstance(value, dict):
        return {key: mask_urls(item) for key, item in value.items()}
    if isinstance(value, list):
        return [mask_urls(item) for item in value]
    return value


class WarcRecorder:
    """Writes request, response and metadata records into rotating ``.warc.gz`` files.

    A file that cannot be written raises :class:`~.writing.WriteFailed`, now and for every
    record after it: ``writes.failure`` keeps the reason for the runner."""

    def __init__(
        self,
        directory: Path,
        prefix: str,
        info: dict[str, str],
        *,
        max_file_size: int = DEFAULT_MAX_FILE_SIZE,
        masked_headers: frozenset[str] = MASKED_HEADERS,
        suffix: str | None = None,
        on_close: Callable[[Path], None] | None = None,
    ) -> None:
        self.directory = directory
        self.prefix = prefix
        self.masked_headers = masked_headers
        # IIPC naming is prefix-timestamp-serial-crawlhost; the capture id stands in for
        # the host name, which would tell who made the archive (D3)
        self.suffix = suffix
        self.on_close = on_close
        self.info = {
            "format": "WARC File Format 1.1",
            "conformsTo": "https://iipc.github.io/warc-specifications/specifications/warc-format/warc-1.1/",
            "maruvan-masked-headers": ", ".join(sorted(masked_headers)),
            "maruvan-masked-url-params": ", ".join(sorted(SECRET_PARAMS)),
            "maruvan-notes": (
                "Transfer-Encoding headers are removed; payloads are stored de-chunked"
            ),
            **info,
        }
        self.max_file_size = max_file_size
        self.files: list[Path] = []
        self.writes = Writes()
        # continue numbering after files of an interrupted run (they are never appended to)
        self._first_index = (
            len(list(directory.glob(f"{prefix}-*.warc.gz"))) if directory.exists() else 0
        )
        self._fh: IO[bytes] | None = None
        self._writer: WARCWriter | None = None
        self._stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%d%H%M%S")

    def try_out(self) -> None:
        """Make the first file and take it away again.

        A capture whose WARC files cannot be written stops here, before its first request. Only the
        system knows whether they can: the length of a path, for example, has another limit on
        every one, and on Windows a setting of the user decides."""
        path = self._next_path()
        with self.writes.to(path):
            self.directory.mkdir(parents=True, exist_ok=True)
            path.open("wb").close()
        with contextlib.suppress(OSError):  # a virus scanner may hold it: the first record
            path.unlink()  # goes into this file then

    def _next_path(self) -> Path:
        index = self._first_index + len(self.files)
        # lowercase: WACZ resource names must match ^[-a-z0-9._/]+$ (frictionless)
        tail = f"-{self.suffix.lower()}" if self.suffix else ""
        return self.directory / f"{self.prefix}-{self._stamp}-{index:05d}{tail}.warc.gz"

    def _ensure_open(self) -> WARCWriter:
        if self._fh is not None and self._writer is not None:
            with self.writes.to(self.files[-1]):
                if self._fh.tell() < self.max_file_size:
                    return self._writer
                _sync_close(self._fh)
            self._closed(self.files[-1])
        path = self._next_path()
        with self.writes.to(path):
            self.directory.mkdir(parents=True, exist_ok=True)
            self._fh = path.open("wb")
            self._writer = WARCWriter(self._fh, gzip=True, warc_version="1.1")
            self.files.append(path)
            self._writer.write_record(self._writer.create_warcinfo_record(path.name, self.info))
        return self._writer

    def write_exchange(
        self,
        *,
        method: str,
        url: str,
        request_headers: Iterable[tuple[str, str]],
        status: int,
        reason: str,
        http_version: str,
        response_headers: Iterable[tuple[str, str]],
        payload: IO[bytes] | None,
        payload_length: int,
        truncated: str | None = None,
        ip_address: str | None = None,
        request_body: bytes | None = None,
        date: str | None = None,
    ) -> dict[str, str]:
        """Write a response record (with payload) and its request record.

        ``request_body`` is the payload of a POST or PUT request (a GraphQL or JSON-RPC
        call), kept for replay. ``date`` is the WARC-Date of both records when the answer came
        earlier than they are written. Returns record ids plus ``offset``/``length`` of the response
        record in ``file``, its ``date`` and ``payload_digest`` (for CDXJ indexes).
        """
        writer = self._ensure_open()
        target = mask_url(url)
        headers = [
            (name, value)
            for name, value in mask_headers(response_headers, self.masked_headers)
            if name.lower() not in DROPPED_RESPONSE_HEADERS
        ]
        http_headers = StatusAndHeaders(
            f"{status} {reason}".strip(), headers, protocol=_protocol(http_version)
        )
        extra = {"WARC-Truncated": truncated} if truncated else {}
        if ip_address:
            extra["WARC-IP-Address"] = ip_address
        if date:
            extra["WARC-Date"] = date
        response = writer.create_warc_record(
            target,
            "response",
            payload=payload if payload is not None else io.BytesIO(b""),
            length=payload_length if payload is not None else 0,
            http_headers=http_headers,
            warc_headers_dict=extra or None,
        )
        offset, length = self._write(writer, response)
        response_id = str(response.rec_headers.get_header("WARC-Record-ID"))
        request_id = self._write_request(
            writer, method, target, request_headers, response_id, request_body, date
        )
        return {
            "response": response_id,
            "request": request_id,
            "file": self.files[-1].name,
            "offset": str(offset),
            "length": str(length),
            "date": str(response.rec_headers.get_header("WARC-Date")),
            "payload_digest": str(response.rec_headers.get_header("WARC-Payload-Digest") or ""),
        }

    def write_revisit(
        self,
        *,
        method: str,
        url: str,
        request_headers: Iterable[tuple[str, str]],
        status: int,
        reason: str,
        http_version: str,
        response_headers: Iterable[tuple[str, str]],
        payload_digest: str,
        refers_to_url: str,
        refers_to_date: str,
        refers_to: str | None = None,
        not_modified: bool = False,
        ip_address: str | None = None,
        request_body: bytes | None = None,
        date: str | None = None,
    ) -> dict[str, str]:
        """Identical payload seen before: write a revisit record instead of the body.

        ``refers_to`` is the id of the record that has it. ``not_modified``: the server did not
        send the payload, because the request named the version that was saved before (304);
        ``payload_digest`` is that of the saved one. ``date`` is as for :meth:`write_exchange`.
        """
        writer = self._ensure_open()
        target = mask_url(url)
        headers = [
            (name, value)
            for name, value in mask_headers(response_headers, self.masked_headers)
            if name.lower() not in DROPPED_RESPONSE_HEADERS
        ]
        http_headers = StatusAndHeaders(
            f"{status} {reason}".strip(), headers, protocol=_protocol(http_version)
        )
        extra = {"WARC-IP-Address": ip_address} if ip_address else {}
        if refers_to:
            extra["WARC-Refers-To"] = refers_to
        if date:
            extra["WARC-Date"] = date
        record = writer.create_revisit_record(
            target,
            payload_digest,
            mask_url(refers_to_url),
            refers_to_date,
            http_headers=http_headers,
            warc_headers_dict=extra or None,
        )
        if not_modified:
            record.rec_headers.replace_header("WARC-Profile", NOT_MODIFIED)
        offset, length = self._write(writer, record)
        record_id = str(record.rec_headers.get_header("WARC-Record-ID"))
        request_id = self._write_request(
            writer, method, target, request_headers, record_id, request_body, date
        )
        return {
            "revisit": record_id,
            "request": request_id,
            "file": self.files[-1].name,
            "offset": str(offset),
            "length": str(length),
            "date": str(record.rec_headers.get_header("WARC-Date")),
            "payload_digest": payload_digest,
        }

    def _write(self, writer: WARCWriter, record: object) -> tuple[int, int]:
        assert self._fh is not None
        with self.writes.to(self.files[-1]):
            start = self._fh.tell()
            writer.write_record(record)
            return start, self._fh.tell() - start

    def write_request_and_metadata(
        self,
        *,
        method: str,
        url: str,
        request_headers: Iterable[tuple[str, str]],
        fields: dict[str, Any] | Iterable[tuple[str, Any]],
        date: str | None = None,
    ) -> dict[str, str]:
        """Write a request record and a metadata record instead of a response (FR-REC-04).

        ``date`` is the WARC-Date of both records when the request was made earlier than
        the records are written, as for the parts of a resumed download (AC-11).
        """
        writer = self._ensure_open()
        target = mask_url(url)
        metadata_id = self.write_metadata(target, fields, date=date)
        request_id = self._write_request(
            writer, method, target, request_headers, metadata_id, date=date
        )
        return {"metadata": metadata_id, "request": request_id, "file": self.files[-1].name}

    def write_metadata(
        self,
        url: str,
        fields: dict[str, Any] | Iterable[tuple[str, Any]],
        concurrent_to: str | None = None,
        *,
        date: str | None = None,
    ) -> str:
        """A metadata record in ``application/warc-fields``; a list of pairs may repeat names."""
        writer = self._ensure_open()
        pairs = fields.items() if isinstance(fields, dict) else fields
        body = "".join(f"{key}: {value}\r\n" for key, value in pairs).encode("utf-8")
        headers = {"WARC-Concurrent-To": concurrent_to} if concurrent_to else {}
        if date:
            headers["WARC-Date"] = date
        record = writer.create_warc_record(
            mask_url(url),
            "metadata",
            payload=io.BytesIO(body),
            length=len(body),
            warc_content_type="application/warc-fields",
            warc_headers_dict=headers or None,
        )
        self._write(writer, record)
        return str(record.rec_headers.get_header("WARC-Record-ID"))

    def write_resource(
        self,
        uri: str,
        content_type: str,
        payload: bytes | IO[bytes],
        concurrent_to: str | None = None,
        *,
        length: int | None = None,
        ip_address: str | None = None,
    ) -> dict[str, str]:
        """A resource record: a screenshot made by Maruvan, or a file fetched over a protocol
        without HTTP headers, such as FTP. A stream ``payload`` needs ``length``.

        Returns the record id plus ``file``, ``offset``, ``length``, ``date`` and
        ``payload_digest`` (for CDXJ indexes).
        """
        writer = self._ensure_open()
        if isinstance(payload, bytes):
            length = len(payload)
            payload = io.BytesIO(payload)
        elif length is None:
            raise ValueError("a stream payload needs its length")
        headers = {"WARC-Concurrent-To": concurrent_to} if concurrent_to else {}
        if ip_address:
            headers["WARC-IP-Address"] = ip_address
        record = writer.create_warc_record(
            mask_url(uri),
            "resource",
            payload=payload,
            length=length,
            warc_content_type=content_type,
            warc_headers_dict=headers or None,
        )
        offset, length = self._write(writer, record)
        return {
            "resource": str(record.rec_headers.get_header("WARC-Record-ID")),
            "file": self.files[-1].name,
            "offset": str(offset),
            "length": str(length),
            "date": str(record.rec_headers.get_header("WARC-Date")),
            "payload_digest": str(record.rec_headers.get_header("WARC-Payload-Digest") or ""),
        }

    def _write_request(
        self,
        writer: WARCWriter,
        method: str,
        target: str,
        request_headers: Iterable[tuple[str, str]],
        concurrent_to: str,
        body: bytes | None = None,
        date: str | None = None,
    ) -> str:
        parts = urlsplit(target)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        http_headers = StatusAndHeaders(
            f"{method} {path} HTTP/1.1",
            mask_headers(request_headers, self.masked_headers),
            is_http_request=True,
        )
        record = writer.create_warc_record(
            target,
            "request",
            payload=io.BytesIO(body) if body else None,
            length=len(body) if body else None,
            http_headers=http_headers,
            warc_headers_dict={
                "WARC-Concurrent-To": concurrent_to,
                **({"WARC-Date": date} if date else {}),
            },
        )
        self._write(writer, record)
        return str(record.rec_headers.get_header("WARC-Record-ID"))

    def close(self) -> None:
        if self._fh is None:
            return
        handle, self._fh, self._writer = self._fh, None, None
        if self.writes.failure is not None:
            # the run fails with it already; a resumed one cuts what is broken at the end
            with contextlib.suppress(OSError):
                handle.close()
            return
        with self.writes.to(self.files[-1]):
            _sync_close(handle)
        self._closed(self.files[-1])

    def _closed(self, path: Path) -> None:
        if self.on_close is not None:
            self.on_close(path)


def warc_fields(body: bytes) -> list[tuple[str, str]]:
    """The pairs of ``application/warc-fields`` content; a name may come several times."""
    pairs = []
    for line in body.decode("utf-8", errors="replace").split("\r\n"):
        name, colon, value = line.partition(": ")
        if colon:
            pairs.append((name, value))
    return pairs


def repair_warc(path: Path) -> int:
    """Cut an incomplete last record left by a killed process (NFR-REL-03).

    Returns the number of bytes removed.
    """
    from warcio.archiveiterator import ArchiveIterator

    good_end = 0
    with path.open("rb") as fh:
        iterator = ArchiveIterator(fh)
        try:
            for record in iterator:
                record.content_stream().read()
                good_end = iterator.get_record_offset() + iterator.get_record_length()
        except Exception:
            pass
    size = path.stat().st_size
    if good_end < size:
        with path.open("r+b") as fh:
            fh.truncate(good_end)
    return size - good_end


def _protocol(http_version: str) -> str:
    return http_version if http_version.startswith("HTTP/") else "HTTP/1.1"


def _sync_close(handle: IO[bytes]) -> None:
    """Close a finished WARC file after it is on the disk (NFR-REL-01)."""
    handle.flush()
    os.fsync(handle.fileno())
    handle.close()
