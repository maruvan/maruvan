"""Web archives as other programs write them: wget, Heritrix, Browsertrix, ArchiveWeb.page."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import lzma
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from warcio.statusandheaders import StatusAndHeaders
from warcio.warcwriter import WARCWriter

SITE = "https://example.org"
EARLY = "2019-05-04T10:00:00Z"
LATE = "2020-06-01T12:00:00Z"
HTML = "text/html; charset=utf-8"


def chunked(body: bytes, size: int = 7) -> bytes:
    """A body as HTTP/1.1 sends it in pieces; most programs keep them in a WARC file."""
    pieces = [body[at : at + size] for at in range(0, len(body), size)]
    return b"".join(b"%x\r\n%s\r\n" % (len(one), one) for one in pieces) + b"0\r\n\r\n"


class Warc:
    """The records of a WARC file."""

    def __init__(self, *, compressed: bool = True) -> None:
        self.buffer = io.BytesIO()
        self.writer = WARCWriter(self.buffer, gzip=compressed)
        self.starts: list[int] = []
        """Where each record begins."""
        self._write(self.writer.create_warcinfo_record("x.warc.gz", {"software": "Wget/1.21.4"}))

    def _write(self, record: Any) -> Any:
        self.starts.append(self.buffer.tell())
        self.writer.write_record(record)
        return record

    @property
    def data(self) -> bytes:
        return self.buffer.getvalue()

    def response(
        self,
        url: str,
        body: bytes | str,
        mime: str = HTML,
        *,
        status: str = "200 OK",
        date: str = EARLY,
        headers: Iterable[tuple[str, str]] = (),
        pieces: bool = False,
        warc_headers: dict[str, str] | None = None,
    ) -> str:
        """Returns the id of the record."""
        data = body.encode() if isinstance(body, str) else body
        fields = [("Content-Type", mime), *headers]
        if pieces:
            fields.append(("Transfer-Encoding", "chunked"))
            data = chunked(data)
        record = self.writer.create_warc_record(
            url if "://" in url else f"{SITE}{url}",
            "response",
            payload=io.BytesIO(data),
            http_headers=StatusAndHeaders(status, fields, protocol="HTTP/1.1"),
            warc_headers_dict={"WARC-Date": date, **(warc_headers or {})},
        )
        return str(self._write(record).rec_headers.get_header("WARC-Record-ID"))

    def resource(self, url: str, body: bytes, mime: str) -> None:
        """A file without the headers of HTTP."""
        self._write(
            self.writer.create_warc_record(
                url,
                "resource",
                payload=io.BytesIO(body),
                warc_content_type=mime,
                warc_headers_dict={"WARC-Date": EARLY},
            )
        )

    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        body: bytes = b"",
        date: str = EARLY,
        headers: Iterable[tuple[str, str]] = (),
        answer: str | None = None,
    ) -> None:
        link = {"WARC-Concurrent-To": answer} if answer else {}
        self._write(
            self.writer.create_warc_record(
                f"{SITE}{url}",
                "request",
                payload=io.BytesIO(body),
                http_headers=StatusAndHeaders(
                    f"{method} {url} HTTP/1.1",
                    [("Host", "example.org"), *headers],
                    is_http_request=True,
                ),
                warc_headers_dict={"WARC-Date": date, **link},
            )
        )

    def revisit(self, url: str, digest: str, refers_to: str, *, date: str = LATE) -> None:
        """The same content as an earlier record."""
        self._write(
            self.writer.create_revisit_record(
                f"{SITE}{url}",
                digest=digest,
                refers_to_uri=f"{SITE}{refers_to}",
                refers_to_date=EARLY,
                http_headers=StatusAndHeaders(
                    "200 OK", [("Content-Type", HTML)], protocol="HTTP/1.1"
                ),
                warc_headers_dict={"WARC-Date": date},
            )
        )


def site(warc: Warc) -> Warc:
    """A small site, recorded twice."""
    home = warc.response(
        "/", "<title>Home</title><p>The heron of the archive <a href=/a>A</a>", pieces=True
    )
    warc.request("/", answer=home)
    warc.response("/old", "", status="301 Moved Permanently", headers=[("Location", "/a")])
    warc.response("/a", "<title>Страница А</title><p>Текст про цаплю")
    warc.response("/report.pdf", b"%PDF-1.4 report", "application/pdf", pieces=True)
    warc.response("/logo.png", b"\x89PNG", "image/png")
    warc.response("/gone", "<title>Not found</title>", status="404 Not Found")
    warc.response("/robots.txt", "<p>no robots", HTML)
    warc.response("/a", "<title>Страница А, новая</title><p>Новый текст", date=LATE)
    return warc


def write_plain(path: Path, fill: Callable[[Warc], Warc] = site) -> bytes:
    """A WARC file without compression. Returns its content."""
    data = fill(Warc(compressed=False)).data
    path.write_bytes(data)
    return data


def write_whole(path: Path, fill: Callable[[Warc], Warc] = site) -> bytes:
    """A WARC file that somebody gave to ``gzip``. Returns its unpacked content."""
    data = fill(Warc(compressed=False)).data
    path.write_bytes(gzip.compress(data, mtime=0))
    return data


def write_xz(path: Path, fill: Callable[[Warc], Warc] = site) -> bytes:
    """A WARC file that somebody gave to ``xz``. Returns its unpacked content."""
    data = fill(Warc(compressed=False)).data
    path.write_bytes(lzma.compress(data))
    return data


def write_warc(path: Path, fill: Callable[[Warc], Warc] = site) -> Warc:
    """A usual WARC file, compressed record by record."""
    warc = fill(Warc())
    path.write_bytes(warc.data)
    return warc


PAGES = (
    {"url": f"{SITE}/a", "ts": EARLY, "title": "Title of the browser", "text": "shown by it"},
    {"url": f"{SITE}/nowhere", "ts": EARLY, "title": "Not recorded"},
)


def write_wacz(
    path: Path,
    warcs: dict[str, bytes] | None = None,
    *,
    pages: Iterable[dict[str, Any]] = PAGES,
    extra_pages: Iterable[dict[str, Any]] = (),
    others: dict[str, bytes] | None = None,
    package: dict[str, Any] | None = None,
    checksums: dict[str, str] | None = None,
) -> None:
    """A WACZ file. ``checksums`` go into its description instead of the true ones."""
    warcs = warcs if warcs is not None else {"data.warc.gz": site(Warc()).data}
    header = {"format": "json-pages-1.0", "id": "pages", "title": "All pages"}
    described = {
        "profile": "data-package",
        "title": "Herons of the lake",
        "mainPageUrl": f"{SITE}/a",
        "resources": [
            {
                "name": name,
                "path": f"archive/{name}",
                "hash": "sha256:"
                + ((checksums or {}).get(name) or hashlib.sha256(data).hexdigest()),
                "bytes": len(data),
            }
            for name, data in warcs.items()
        ],
        **(package or {}),
    }
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in warcs.items():
            archive.writestr(f"archive/{name}", data)
        for name, rows in (("pages", pages), ("extraPages", extra_pages)):
            lines = [json.dumps(row, ensure_ascii=False) for row in (header, *rows)]
            if len(lines) > 1:
                archive.writestr(f"pages/{name}.jsonl", "\n".join(lines) + "\n")
        archive.writestr("indexes/index.cdx.gz", b"an index that is not read")
        for name, data in (others or {}).items():
            archive.writestr(name, data)
        archive.writestr("datapackage.json", json.dumps(described, ensure_ascii=False))
