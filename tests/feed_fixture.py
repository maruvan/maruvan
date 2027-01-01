"""A site with an RSS feed for the tests of ``feed.rss``: the feed is made from its entries, and
every other address answers what a test gave it."""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from warcio.archiveiterator import ArchiveIterator

from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, RunResult, run_project
from wiki_servers import Reply, serve_app

NAMESPACES = (
    'xmlns:content="http://purl.org/rss/1.0/modules/content/" '
    'xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" '
    'xmlns:atom="http://www.w3.org/2005/Atom" xmlns:dc="http://purl.org/dc/elements/1.1/"'
)
MP3 = b"ID3\x04\x00" + bytes(range(256)) * 40
PNG = b"\x89PNG\r\n\x1a\n" + b"cover" * 30


@dataclass
class Item:
    """An entry; ``files`` are the path, the type and the size that the feed gives (``None``: it
    gives none)."""

    guid: str
    title: str = "Entry"
    html: str = "<p>Text</p>"
    files: list[tuple[str, str, int | None]] = field(default_factory=list)
    categories: tuple[str, ...] = ()
    cover: str | None = None
    day: int = 1

    def xml(self, base: str) -> str:
        parts = [
            f"<guid isPermaLink='false'>{escape(self.guid)}</guid>",
            f"<title>{escape(self.title)}</title>",
            f"<link>{base}/posts/{self.guid}</link>",
            f"<pubDate>{self.day:02} Dec 2026 10:00:00 GMT</pubDate>",
            "<dc:creator>Ann Lee</dc:creator>",
            f"<content:encoded><![CDATA[{self.html}]]></content:encoded>",
            *(f"<category>{escape(name)}</category>" for name in self.categories),
        ]
        for path, kind, size in self.files:
            length = "" if size is None else f" length='{size}'"
            url = path if "://" in path else base + path
            parts.append(f"<enclosure url='{escape(url)}' type='{kind}'{length}/>")
        if self.cover:
            parts.append(f"<itunes:image href='{base}{self.cover}'/>")
        return f"<item>{''.join(parts)}</item>"


class FeedSite:
    """``pages`` are the entries of ``/feed.xml``, ``/feed.xml?page=2``…"""

    def __init__(self, *pages: list[Item]) -> None:
        self.pages = list(pages)
        self.url = ""
        self.log: list[tuple[str, str, bytes]] = []
        self.answers: dict[str, Reply] = {}
        self.cover: str | None = None
        self.title = "Night radio"

    def put(self, path: str, body: bytes, kind: str, **headers: str) -> None:
        self.answers[path] = (200, {"Content-Type": kind, **headers}, body)

    def status(self, path: str, status: int, **headers: str) -> None:
        self.answers[path] = (status, {"Content-Type": "text/plain", **headers}, b"no")

    def feed(self, number: int) -> bytes:
        older = ""
        if number < len(self.pages):
            older = f"<atom:link rel='next' href='{self.url}/feed.xml?page={number + 1}'/>"
        cover = f"<itunes:image href='{self.url}{self.cover}'/>" if self.cover else ""
        items = "".join(item.xml(self.url) for item in self.pages[number - 1])
        return (
            f"<?xml version='1.0' encoding='UTF-8'?><rss version='2.0' {NAMESPACES}><channel>"
            f"<title>{escape(self.title)}</title><link>{self.url}/</link>"
            f"<description>Talks at night</description><language>en</language>{older}{cover}"
            f"{items}</channel></rss>"
        ).encode()

    def __call__(self, method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        address = f"{path}?{urlencode(query)}" if query else path
        if address in self.answers:
            return self.answers[address]
        number = int(query.get("page", "1"))
        if path == "/feed.xml" and number <= len(self.pages):
            return 200, {"Content-Type": "application/rss+xml"}, self.feed(number)
        return 404, {"Content-Type": "text/plain"}, b"not here"

    def asked(self) -> list[str]:
        """The addresses that were asked for since the last call."""
        found = [path for _, path, _ in self.log]
        self.log.clear()
        return found

    @contextmanager
    def serve(self) -> Iterator[FeedSite]:
        with serve_app(self) as (self.url, self.log):
            yield self


def write_project(directory: Path, url: str, network: str = "", **options: Any) -> Path:
    directory.mkdir(exist_ok=True)
    path = directory / "radio.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: radio\ntitle: Radio\ndescription: A feed.\n'
        f"target:\n  url: {url}\nnetwork:\n  per_host_rps: 500\n{network}"
        f"strategy:\n  id: feed.rss\n  options: {json.dumps(options)}\n",
        encoding="utf-8",
    )
    return path


def run(
    directory: Path,
    url: str,
    *,
    events: list[dict[str, Any]] | None = None,
    network: str = "",
    request: dict[str, Any] | None = None,
    **options: Any,
) -> RunResult:
    return run_project(
        RunRequest(
            path=write_project(directory, url, network, **options),
            storage_root=directory / "storage",
            events=Emitter(events.append if events is not None else None),
            http_backoff=0.0,
            **(request or {}),
        )
    )


def folder(result: RunResult) -> Path:
    assert result.capture_dir is not None, result.message
    return result.capture_dir


def rows(path: Path) -> list[dict[str, Any]]:
    opener: Any = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def entities(result: RunResult, kind: str | None = None) -> dict[str, dict[str, Any]]:
    """By ``native_id``."""
    found = rows(folder(result) / "data/normalized/entities.jsonl.gz")
    return {one["native_id"]: one for one in found if kind is None or one["kind"] == kind}


def files_of(result: RunResult) -> dict[str, bytes]:
    root = folder(result) / "data/files"
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def warc_records(result: RunResult) -> list[tuple[str, str, int | None, bytes]]:
    """Type, address, status and body."""
    found = []
    for warc in sorted((folder(result) / "data/api").glob("feed-*.warc.gz")):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                status = record.http_headers.get_statuscode() if record.http_headers else None
                code = int(status) if record.rec_type == "response" and status else None
                uri = record.rec_headers.get_header("WARC-Target-URI") or ""
                found.append((record.rec_type, uri, code, record.content_stream().read()))
    return found
