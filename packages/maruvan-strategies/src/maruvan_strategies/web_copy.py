"""A web copy of listed pages: a step of a combined strategy (FR-STR-10, ADR-0064).

A strategy that reads the records of a site through its API knows the address of each of them.
The crawl of ``web.site.http`` or ``web.site.browser`` then saves these pages into the same
capture, with their pictures and styles, and follows no other links: the archives by date, by
tag and by page number only show the same records again.

The records stay the objects of the capture. A page of the web copy is how a record looks, so it
has no entity of its own, and the pages that earlier captures had are not asked about: the
records are.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, ClassVar, Literal
from urllib.parse import urldefrag, urlsplit, urlunsplit

from maruvan_core.context import JobContext
from maruvan_core.encoding import encode_url
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import ResourceCandidate, RunOutput
from maruvan_core.wacz import saved_page
from maruvan_core.warc import mask_url

from . import site_unchanged as unchanged
from .web_site_browser import BrowserCrawl, WebSiteBrowserOptions
from .web_site_http import DEFAULT_STRIP, Crawl, Frontier, WebSiteHttpOptions

Renderer = Literal["http", "browser"]
Pages = Callable[[], Iterable[str]]
"""The addresses of the pages. They are read several times, so a long list stays in a file."""

ROBOTS = "robots.txt"
"""The reason of a page that robots.txt does not let the crawl open."""
QUEUE = "frontier.sqlite"

_NUMBER = re.compile(r"^(?P<first>.*/)page/[0-9]+/?$")
_QUERY_NUMBER = re.compile(r"^paged=[0-9]+$")


class ListedCrawl(Crawl):
    """The crawl over HTTP for the pages that a strategy lists."""

    makes_entities: ClassVar[bool] = False

    def __init__(
        self,
        ctx: JobContext,
        candidate: ResourceCandidate,
        opts: WebSiteHttpOptions,
        *,
        pages: Pages,
        next_pages: bool = False,
        dry_run: bool = False,
    ) -> None:
        """``next_pages``: the pages ``page/2/`` and so on of a listed archive are saved too."""
        self._pages = pages
        self._next_pages = next_pages
        super().__init__(ctx, candidate, opts, dry_run=dry_run)
        # the user named the site and no other host, whatever its API lists (FR-CRW-02)
        bare = (urlsplit(candidate.canonical_url).hostname or "").removeprefix("www.")
        named = {bare, f"www.{bare}"}
        if self.site_internal is None and not self.start_hosts & named:
            self.site_internal = False  # the site itself is not asked, so it does not tell
        self.start_hosts = named

    def _seed_lines(self) -> Iterator[str]:
        yield from ()  # a range such as {1..9} in an address of the API is no range

    def start_urls(self) -> Iterator[str]:
        for page in self._pages():
            if (url := self.canonical(page, profile=False)) is not None:
                yield url

    def in_area(self, url: str) -> bool:
        if super().in_area(url):
            return True
        return self._next_pages and any(map(self.frontier.is_seed, first_pages(self.home(url))))

    def _disallowed_start(self, frontier: Frontier, seed: str) -> None:
        frontier.skip(seed, "page", 0, None, ROBOTS)  # one record of many: the others are saved

    async def _learn(self, package: PackageWriter) -> bool:
        return False

    async def _know_earlier(self, package: PackageWriter) -> None:
        self.earlier = unchanged.EarlierSite(
            self.ctx.previous, self.frontier.db, package.tmp, entities=False
        )

    def _next_run(self) -> str:
        return "the next run starts from the beginning"


class ListedBrowserCrawl(ListedCrawl, BrowserCrawl):
    """The same crawl that opens the pages in a browser."""

    opts: WebSiteBrowserOptions

    def _write_raw(self, frontier: Frontier, package: PackageWriter) -> None:
        """The text that the browser showed belongs to entities of pages: there are none."""

    async def _know_earlier(self, package: PackageWriter) -> None:
        """A page that a browser makes has no version that the site could name."""


def first_pages(url: str) -> list[str]:
    """The addresses that the first page of an archive may have, by that of a page with a number:
    ``/tag/lamp/page/2/`` or ``/?cat=3&paged=2``. Not for the list of all posts of the site."""
    parts = urlsplit(url)
    arguments = parts.query.split("&") if parts.query else []
    left = [one for one in arguments if not _QUERY_NUMBER.match(one)]
    paths = [parts.path]
    if (found := _NUMBER.match(parts.path)) is not None:
        first = found["first"]
        paths = [first, first.rstrip("/")] if first != "/" else []
    elif len(left) == len(arguments) or not left:
        return []
    return [urlunsplit((parts.scheme, parts.netloc, path, "&".join(left), "")) for path in paths]


def listed_crawl(
    ctx: JobContext,
    candidate: ResourceCandidate,
    pages: Pages,
    *,
    renderer: Renderer = "http",
    options: Mapping[str, Any],
    next_pages: bool = False,
    dry_run: bool = False,
) -> ListedCrawl:
    """The crawl of ``pages``; ``options`` are those of the strategy that the crawl is from."""
    if renderer == "browser":
        opts = WebSiteBrowserOptions(**options, scope="page")
        return ListedBrowserCrawl(
            ctx, candidate, opts, pages=pages, next_pages=next_pages, dry_run=dry_run
        )
    return ListedCrawl(
        ctx,
        candidate,
        WebSiteHttpOptions(**options, scope="page"),
        pages=pages,
        next_pages=next_pages,
        dry_run=dry_run,
    )


def web_copy_of(web: Path, url: str) -> str | None:
    """The address in the web copy that shows the page of a record, by the one that the API gives.
    ``None`` when the copy has no such page."""
    try:
        address = urldefrag(encode_url(url)).url
    except ValueError:  # not an address
        return None
    return saved_page(web, mask_url(address), dropped=DEFAULT_STRIP)


class Results:
    """What became of the pages of a finished crawl, for those that have no page in the copy."""

    def __init__(self, package: PackageWriter) -> None:
        self._db = sqlite3.connect(package.tmp / QUEUE)

    def __enter__(self) -> Results:
        return self

    def __exit__(self, *_: object) -> None:
        self._db.close()

    def reason(self, url: str) -> str:
        """Why the page of this address, as the crawl writes it, was not saved."""
        row = self._db.execute("SELECT state, reason FROM urls WHERE url = ?", (url,)).fetchone()
        if row is None or row[0] == "queued":
            return "limit"
        state, reason = row
        if state == "done":
            status = self._db.execute(
                "SELECT status FROM results WHERE url = ? ORDER BY id DESC LIMIT 1", (url,)
            ).fetchone()
            return f"http_{status[0]}" if status is not None else "error"
        return str(reason or "error")


def joined(first: RunOutput, second: RunOutput, *, name: str, about: dict[str, Any]) -> RunOutput:
    """One output of two steps. The coverage is that of the first step; what the second one says
    goes under ``name`` of it, together with ``about``. The entities stay those of the first."""
    stats = dict(first.stats)  # the counts of entities are filled while they are written
    for key, value in second.stats.items():
        if key == "entities":
            continue
        known = stats.get(key)
        both = isinstance(known, int) and isinstance(value, int)
        stats[key] = known + value if both else value
    own = dict(second.coverage or {})
    for key in ("checked", "scope"):
        own.pop(key, None)
    coverage = dict(first.coverage or {})
    complete = bool(coverage.get("complete")) and bool(own.get("complete"))
    # these say what the next run can do about it, and the runner reads the limit
    stopped: dict[str, Any] = {key: own[key] for key in ("stopped_by", "queued_left") if key in own}
    coverage |= stopped
    coverage |= {"complete": complete, name: {**about, **own}}
    partial = "partial" in (first.status, second.status)
    messages = [one.message for one in (first, second) if one.message]
    return RunOutput(
        entities=first.entities,
        checked=first.checked,
        stats=stats,
        coverage=coverage,
        status="partial" if partial else "complete",
        exit_code=first.exit_code or second.exit_code,
        message="; ".join(messages) or None,
        robots_policy=second.robots_policy or first.robots_policy,
        software=[*first.software, *second.software],
        environment={**first.environment, **second.environment},
        parent_capture_id=first.parent_capture_id,
        mode=first.mode,
    )


def reasons(counts: Counter[str]) -> list[dict[str, Any]]:
    """Counted reasons as the coverage has them."""
    return [{"reason": reason, "count": count} for reason, count in sorted(counts.items())]


__all__ = [
    "ROBOTS",
    "ListedBrowserCrawl",
    "ListedCrawl",
    "Pages",
    "Renderer",
    "Results",
    "first_pages",
    "joined",
    "listed_crawl",
    "reasons",
    "web_copy_of",
]
