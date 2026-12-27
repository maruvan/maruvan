"""Web capture layout in WACZ 1.1.1 form inside ``data/web/`` (spec section 9.2, FR-VIEW-11).

``archive/*.warc.gz``, ``indexes/index.cdxj``, ``pages/pages.jsonl`` and ``datapackage.json``
are laid out so that ``data/web`` can be served or zipped as WACZ without repacking.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus, urlencode, urlsplit

from . import __version__
from .events import utc_now
from .package import is_companion, sha256_file

WACZ_VERSION = "1.1.1"
MAX_REQUEST_QUERY = 4096
"""Longest request body query in an index key, as in cdxj-indexer."""


def surt(url: str) -> str:
    """SURT key as used in CDXJ: ``org,example)/path?query``, lowercased, without ``www.``.

    Query arguments are sorted, as the SURT of cdxj-indexer and pywb does. A URI that is
    not HTTP, such as ``urn:maruvan:screenshot:…``, is its own key.
    """
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https"):
        return url
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    reversed_host = ",".join(reversed(host.split("."))) if host else ""
    port = f":{parts.port}" if parts.port and parts.port not in (80, 443) else ""
    path = (parts.path or "/").lower()
    query = _sorted_query(parts.query.lower())
    return f"{reversed_host}{port}){path}" + (f"?{query}" if query else "")


def _sorted_query(query: str) -> str:
    if len(query) <= 1:
        return query
    pairs = sorted(tuple(arg.split("=", 1)) for arg in query.split("&"))
    return "&".join("=".join(pair) for pair in pairs)


def request_query(method: str, content_type: str | None, body: bytes | None) -> str:
    """The body of a POST or PUT request as a query string for its index key.

    Follows cdxj-indexer and the Webrecorder request body canonicalization, so that
    replay tools find the response: form data as it is, JSON as its flattened values,
    anything else as ``__wb_post_data=<base64>``.
    """
    if method.upper() not in ("POST", "PUT"):
        return ""
    data = body or b""
    mime = (content_type or "").lower()

    def binary() -> str:
        return "__wb_post_data=" + base64.b64encode(data).decode("ascii")

    query: str
    if mime.startswith("application/x-www-form-urlencoded"):
        try:
            query = unquote_plus(data.decode("utf-8"))
        except UnicodeDecodeError:
            query = binary()
    elif mime.startswith("application/json"):
        try:
            query = _json_query(data)
        except ValueError:
            query = ""
    elif mime.startswith("text/plain"):
        try:
            query = _json_query(data)
        except ValueError:
            query = binary()
    else:
        query = binary()
    return query[:MAX_REQUEST_QUERY]


def _json_query(data: bytes) -> str:
    values: dict[str, str] = {}
    dupes: dict[str, int] = {}

    def key(name: str) -> str:
        if name not in values:
            return name
        dupes[name] = dupes.get(name, 1) + 1
        return f"{name}.{dupes[name]}_"

    def walk(value: Any, name: str = "") -> None:
        if isinstance(value, dict):
            for child_name, child in value.items():
                walk(child, child_name)
        elif isinstance(value, list):
            for child in value:
                walk(child, name)
        elif name:
            values[key(name)] = str(value)

    try:
        walk(json.loads(data))
    except json.JSONDecodeError:
        if b"\n" not in data:
            raise
        for line in data.split(b"\n"):
            walk(json.loads(line))
    return urlencode(values)


def warc_date_to_timestamp(warc_date: str) -> str:
    """``2026-11-28T17:27:47.780473Z`` → ``20261128172747``."""
    digits = "".join(ch for ch in warc_date[:19] if ch.isdigit())
    return digits.ljust(14, "0")


def index_entry(
    *,
    url: str,
    warc_date: str,
    mime: str,
    status: int,
    digest: str,
    length: str,
    offset: str,
    filename: str,
    record_type: str = "response",
    method: str = "GET",
    request_type: str | None = None,
    request_body: bytes | None = None,
    earlier: dict[str, Any] | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """One CDXJ entry: ``(surt, timestamp, data)``.

    A POST or PUT gets the key of cdxj-indexer with ``--post-append``: the URL with
    ``__wb_method`` and the request body as query arguments (:func:`request_query`).
    A resource record has no HTTP status: ``status`` 0 leaves it out. ``earlier`` says where the
    content of a revisit is that another capture has (:mod:`.webchain`).
    """
    data: dict[str, Any] = {
        "url": url,
        "mime": "warc/revisit" if record_type == "revisit" else (mime or "unk"),
        "status": str(status),
        "digest": digest,
        "length": length,
        "offset": offset,
        "filename": filename,
    }
    if not status:
        del data["status"]
    key_url = url
    if method.upper() in ("POST", "PUT"):
        query = request_query(method, request_type, request_body)
        key_url += ("&" if "?" in url else "?") + "__wb_method=" + method.upper()
        key_url += f"&{query}" if query else ""
        data["requestBody"] = query
        data["method"] = method.upper()
    if earlier is not None:
        data["earlier"] = earlier
    return surt(key_url), warc_date_to_timestamp(warc_date), data


def page_entry(*, url: str, warc_date: str, title: str | None, status: int) -> dict[str, Any]:
    """One line of ``pages.jsonl``.

    ``id`` is always present: validators read pages.jsonl as a table with the columns of the
    header line (format, id, title), and a page without them would look like a blank row.
    """
    page: dict[str, Any] = {"id": uuid.uuid4().hex, "url": url, "ts": warc_date[:19] + "Z"}
    if title:
        page["title"] = title
    if status != 200:
        page["status"] = status
    return page


def index_entries(index: Path, key: str) -> Iterator[dict[str, Any]]:
    """The records of a key, found by halving the file: its lines are in order."""
    wanted = f"{key} ".encode()
    with index.open("rb") as file:

        def line_after(position: int) -> bytes:
            file.seek(position)
            if position:
                file.readline()
            return file.readline()

        low, high = 0, index.stat().st_size
        while low < high:
            middle = (low + high) // 2
            line = line_after(middle)
            if line and line < wanted:
                low = middle + 1
            else:
                high = middle
        line = line_after(low)
        while line.startswith(wanted):
            try:
                entry = json.loads(line.split(b" ", 2)[2])
            except (IndexError, ValueError):
                entry = None
            if isinstance(entry, dict):
                yield entry
            line = file.readline()


@dataclass
class WebIndex:
    """Collects index entries and pages during a crawl and writes the WACZ layout."""

    web_dir: Path
    entries: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)
    pages: list[dict[str, Any]] = field(default_factory=list)

    def add_record(
        self,
        *,
        url: str,
        warc_date: str,
        mime: str,
        status: int,
        digest: str,
        length: str,
        offset: str,
        filename: str,
        record_type: str = "response",
    ) -> None:
        self.entries.append(
            index_entry(
                url=url,
                warc_date=warc_date,
                mime=mime,
                status=status,
                digest=digest,
                length=length,
                offset=offset,
                filename=filename,
                record_type=record_type,
            )
        )

    def add_page(self, *, url: str, warc_date: str, title: str | None, status: int) -> None:
        self.pages.append(page_entry(url=url, warc_date=warc_date, title=title, status=status))

    def write(
        self,
        *,
        title: str,
        main_page: str | None,
        entries: Iterable[tuple[str, str, dict[str, Any]]] | None = None,
        pages: Iterable[dict[str, Any]] | None = None,
    ) -> list[Path]:
        """Write index, pages and datapackage. Returns the written files.

        A crawl keeps the index of a large site on the disk (NFR-PERF-06): it gives
        ``entries``, in the order of the index (key, then time), and ``pages`` instead of the
        collected lists, and they are written as they come.
        """
        if entries is None:
            entries = sorted(self.entries, key=lambda e: (e[0], e[1]))
        indexes = self.web_dir / "indexes"
        pages_dir = self.web_dir / "pages"
        indexes.mkdir(parents=True, exist_ok=True)
        pages_dir.mkdir(parents=True, exist_ok=True)
        index_path = indexes / "index.cdxj"
        with index_path.open("w", encoding="utf-8") as fh:
            for key, ts, data in entries:
                fh.write(
                    f"{key} {ts} {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n"
                )
        first: dict[str, Any] | None = None
        pages_path = pages_dir / "pages.jsonl"
        with pages_path.open("w", encoding="utf-8") as fh:
            header = {"format": "json-pages-1.0", "id": "pages", "title": "All Pages"}
            fh.write(json.dumps(header) + "\n")
            for page in self.pages if pages is None else pages:
                fh.write(json.dumps(page, ensure_ascii=False) + "\n")
                if first is None and page["url"] == main_page:
                    first = page

        resources = []
        for path in sorted(p for p in self.web_dir.rglob("*") if p.is_file()):
            rel = path.relative_to(self.web_dir).as_posix()
            if rel in ("datapackage.json", "datapackage-digest.json") or is_companion(path):
                continue
            resources.append(
                {
                    "name": path.name.lower(),  # data package names are lowercase
                    "path": rel,
                    "hash": f"sha256:{sha256_file(path)}",
                    "bytes": path.stat().st_size,
                }
            )
        package: dict[str, Any] = {
            "profile": "data-package",
            "wacz_version": WACZ_VERSION,
            "title": title,
            "created": utc_now(),
            "modified": utc_now(),
            "software": f"Maruvan/{__version__}",
            "resources": resources,
        }
        if main_page:
            package["mainPageUrl"] = main_page
            if first:
                package["mainPageDate"] = first["ts"]
        datapackage = self.web_dir / "datapackage.json"
        datapackage.write_text(
            json.dumps(package, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        digest = self.web_dir / "datapackage-digest.json"
        digest.write_text(
            json.dumps(
                {"path": "datapackage.json", "hash": f"sha256:{sha256_file(datapackage)}"}, indent=2
            )
            + "\n",
            encoding="utf-8",
        )
        return [index_path, pages_path, datapackage, digest]
