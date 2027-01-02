"""What Browsertrix Crawler leaves in its working folder, and how it becomes a capture.

The WARC files move to ``data/web/archive/`` as they are. The index is made from their records by
the code of ``import.warc`` (:mod:`..webarchive`), and the pages come from the lists of the
crawler, which also have the title and the text that the browser showed.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from warcio.archiveiterator import ArchiveIterator

from maruvan_core.package import PackageWriter
from maruvan_core.warc import repair_warc

from ..webarchive.records import scan
from ..webarchive.sources import ListedPage
from ..webarchive.state import ImportState
from .settings import leads_inside

SOURCE = "browsertrix"
"""The name of the crawl among the sources of :class:`ImportState`."""
RAW = "raw/browsertrix-crawler"
LISTS = ("pages.jsonl", "extraPages.jsonl")
"""The start pages, and those that the crawl found."""
SKIPPED = "skippedPages.jsonl"
FINAL_TEXT = "urn:textFinal:"
LOST = {
    "Request failed": "failed",
    "Async load headers failed": "failed",
    "Async fetch: skipping, possible response size mismatch": "failed",
    "Failed to load response body": "unfinished",
}
"""What the log says of a file that did not come whole, and so has no record. ``unfinished`` may
also be an answer that never ends, such as that of a chat: the page was closed before."""
"""The address of a record with the text of a page after it was scrolled."""
REASONS = {
    "outOfScope": "scope",
    "outOfScopeUserExclusion": "exclude",
    "pageLimit": "max_pages",
    "robotsTxt": "robots",
    "redirectToExcluded": "redirect_excluded",
    "duplicate": "duplicate",
    "rateLimited": "blocked",
    "failed": "failed",
}
"""Why the crawler left an address out, in the words of the other crawls."""


@dataclass(frozen=True)
class Opened:
    """A page that the crawler opened, or could not open."""

    url: str
    status: int | None
    """Of the answer that the browser showed in the end; ``None`` when no answer came."""
    page: ListedPage


class Site:
    """The folder of the crawl."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def saved_state(self) -> Path | None:
        """The newest state of the queue that was written to its end."""
        for path in sorted((self.folder / "crawls").glob("*.yaml"), reverse=True):
            text = path.read_text(encoding="utf-8", errors="replace")
            if text.endswith("\n") and "\nstate:" in text:
                return path
        return None

    def opened(self) -> Iterator[Opened]:
        """The pages, in the order in which they were opened. One that was opened again after a
        failure has a line for each time."""
        for name in LISTS:
            for row in _rows(self.folder / "pages" / name):
                url = row.get("url")
                if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                    continue  # the header
                status, text = row.get("status"), row.get("text")
                yield Opened(
                    url,
                    status if isinstance(status, int) and status > 0 else None,
                    ListedPage(
                        url=url,
                        ts=str(row.get("ts") or ""),
                        title=" ".join(str(row.get("title") or "").split()),
                        text=text.strip() if isinstance(text, str) else "",
                    ),
                )

    def has_pages(self) -> bool:
        return any(page.status == 200 for page in self.opened())

    def refused_start(self) -> Opened | None:
        """The first page, when not one page came: a list of errors is no copy of a site."""
        first = None
        for page in self.opened():
            if page.status is not None and 200 <= page.status < 300:
                return None
            if first is None or (first.status is None and page.status is not None):
                first = page
        return first

    def skipped(self) -> Iterator[tuple[str, str]]:
        for row in _rows(self.folder / "reports" / SKIPPED):
            url, reason = row.get("url"), str(row.get("reason") or "")
            if isinstance(url, str):
                yield url, REASONS.get(reason, reason or "unknown")

    def lost(self) -> Iterator[tuple[str, str]]:
        """The addresses that a page asked for in vain. Each run has a log of its own, and the
        crawler may have got in one what it did not get in another."""
        for path in sorted((self.folder / "logs").glob("*.log")):
            for row in _rows(path):
                details = row.get("details")
                reason = LOST.get(str(row.get("message")))
                if reason is None or not isinstance(details, dict):
                    continue
                url = details.get("url")
                if isinstance(url, str) and url.startswith(("http://", "https://")):
                    if reason == "failed":
                        reason = f"failed:{details.get('errorText') or 'network'}"
                    yield url, reason

    def warcs(self) -> list[Path]:
        return sorted((self.folder / "archive").glob("*.warc.gz"))


class CrawlState(ImportState):
    """What is known of the records, with the addresses that were left out and the texts."""

    SCHEMA: ClassVar[tuple[str, ...]] = (
        *ImportState.SCHEMA,
        "CREATE TABLE IF NOT EXISTS skipped (url TEXT, reason TEXT, PRIMARY KEY (url, reason))"
        " WITHOUT ROWID",
        "CREATE TABLE IF NOT EXISTS lost (url TEXT PRIMARY KEY, reason TEXT) WITHOUT ROWID",
        "CREATE TABLE IF NOT EXISTS texts (url TEXT PRIMARY KEY, text TEXT) WITHOUT ROWID",
        "CREATE TABLE IF NOT EXISTS opened (url TEXT PRIMARY KEY, status INTEGER) WITHOUT ROWID",
    )

    def take_lists(self, site: Site) -> None:
        """The pages with their texts, and what was left out. Once, before the files move."""
        self.begin(SOURCE, SOURCE)
        for path in site.warcs():
            if "-text-" in path.name:
                self.db.executemany("INSERT OR REPLACE INTO texts VALUES (?, ?)", final_texts(path))
        self.db.executemany("INSERT OR IGNORE INTO skipped VALUES (?, ?)", site.skipped())
        self.db.executemany("INSERT OR IGNORE INTO lost VALUES (?, ?)", site.lost())
        self.db.executemany(
            "INSERT INTO opened VALUES (?, ?) ON CONFLICT (url) DO UPDATE SET status ="
            " coalesce(excluded.status, status)",
            ((page.url, page.status) for page in site.opened()),
        )
        self.add_listed(SOURCE, self._pages(site))
        self.finish(SOURCE, {"name": SOURCE, "kind": "crawl"})

    def _pages(self, site: Site) -> Iterator[ListedPage]:
        """The pages that came, each once, with the text that they had in the end."""
        seen = set()
        for page in site.opened():
            if page.status != 200 or page.url in seen:
                continue
            seen.add(page.url)
            row = self.db.execute("SELECT text FROM texts WHERE url = ?", (page.url,)).fetchone()
            listed = page.page
            yield ListedPage(listed.url, listed.ts, listed.title, row[0] if row else listed.text)

    def skipped_counts(self) -> dict[str, int]:
        """How many addresses were left out for each reason, but for those that came by another
        way: an address may be too deep on one page and not on the next."""
        rows = self.db.execute(
            "SELECT reason, count(*) FROM skipped WHERE url NOT IN (SELECT url FROM opened)"
            " GROUP BY reason"
        )
        return dict(rows.fetchall())

    def lost(self) -> list[tuple[str, str]]:
        """What the pages asked for and the capture does not have, with the reason. A page that
        was not opened is counted with the pages."""
        rows = self.db.execute(
            "SELECT url, reason FROM lost WHERE url NOT IN (SELECT url FROM cdx)"
            " AND url NOT IN (SELECT url FROM opened) ORDER BY url"
        )
        return rows.fetchall()

    def statuses(self) -> Counter[int]:
        """How many pages ended with each status; 0: no answer came."""
        rows = self.db.execute("SELECT coalesce(status, 0), count(*) FROM opened GROUP BY status")
        return Counter(dict(rows.fetchall()))

    def internal_answers(self) -> int:
        """Answers of this computer or of its network in the capture of a public site. The
        browser does not ask for them, but the crawler fetches some files without it."""
        rows = self.db.execute("SELECT url FROM cdx WHERE url LIKE 'http%'")
        return sum(leads_inside(url) for (url,) in rows)


def take_warcs(site: Site, state: CrawlState, package: PackageWriter, *, torn: bool) -> int:
    """Move the WARC files into the package and read their records. Returns the number of
    damaged places. ``torn``: a run that was killed may have left a file without its end."""
    for path in site.warcs():
        relpath = f"web/archive/{path.name}"
        if not state.has_file(SOURCE, path.name):
            if torn:
                repair_warc(path)
            if not path.stat().st_size:
                continue
            with path.open("rb") as stream, state.batch():
                line = {"source": SOURCE, "member": path.name, "file": f"data/{relpath}"}
                file = state.add_file(SOURCE, path.name, path.name, line)
                for one in state.add_records(file, path.name, scan(stream)):
                    state.add_damage(SOURCE, path.name, one.offset, one.reason)
        target = package.path(relpath)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(path, target)
    for target in sorted(package.path("web/archive").glob("*.warc.gz")):
        package.register(f"web/archive/{target.name}", "warc", "application/warc")
    return len(state.damage())


def final_texts(path: Path) -> Iterator[tuple[str, str]]:
    """The texts of the pages after they were scrolled, from a file of the crawler."""
    with path.open("rb") as stream:
        try:
            for record in ArchiveIterator(stream):
                address = str(record.rec_headers.get_header("WARC-Target-URI") or "")
                if address.startswith(FINAL_TEXT):
                    text = record.content_stream().read().decode("utf-8", errors="replace")
                    yield address.removeprefix(FINAL_TEXT), text.strip()
        except Exception:  # a file without its end: what came before is good
            return


def _rows(path: Path) -> Iterator[dict[str, Any]]:
    """The lines of a list; one that was cut by a kill is left out."""
    if not path.is_file():
        return
    with path.open("rb") as lines:
        for line in lines:
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(row, dict):
                yield row


__all__ = ["LISTS", "RAW", "SKIPPED", "SOURCE", "CrawlState", "Site", "take_warcs"]
