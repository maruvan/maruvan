"""Strategy ``wiki.xwiki.api``: an XWiki wiki through its REST API (catalog, 1.10).

The REST API (``<context>/rest``) answers anonymously within the view rights of the guest:

- ``/wikis/{wiki}/pages?start&number``: every page of the wiki, nested spaces included;
- ``…/pages/{page}``: the page with its source (``content``) and syntax;
- ``…/pages/{page}/history`` and ``…/history/{version}``: old versions;
- ``…/pages/{page}?attachments=true``: the page with its attachments, downloaded by
  ``xwikiAbsoluteUrl``; ``…/attachments`` in versions that do not know the parameter.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import re
from collections.abc import AsyncIterator
from typing import Any, ClassVar
from urllib.parse import urljoin, urlsplit, urlunsplit

from pydantic import BaseModel, Field

from maruvan_core.context import JobContext
from maruvan_core.errors import (
    AccessDenied,
    Blocked,
    ConnectionLost,
    MaruvanError,
    StorageUnavailable,
    Unavailable,
    Unreachable,
    UsageError,
)
from maruvan_core.history import HistoryUnavailable
from maruvan_core.http import REFUSALS, describe_error
from maruvan_core.plugin_api import (
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
)

from ..formats import WIKI_FORMATS, extra_schema
from ..listed import PARTLY_READ
from . import xwiki_absent as absent
from .base import (
    MAX_FAILURES,
    NOT_FOUND,
    READ,
    FileItem,
    Listing,
    PageItem,
    PageResult,
    WikiCapture,
    WikiError,
    WikiOptions,
    WikiState,
    file_path,
    raise_for_status,
)
from .xwiki_list import WINDOW, PageList

PAGE_SIZE = 100
"""Versions or attachments per request."""
REL_PAGE = "http://www.xwiki.org/rel/page"
_REST_ATTR = re.compile(r"""data-xwiki-rest-url=["']([^"']+)["']""")
_WIKI_ATTR = re.compile(r"""data-xwiki-wiki=["']([^"']+)["']""")
_SPLIT_SPACE = re.compile(r"(?<!\\)\.")


class XWikiOptions(WikiOptions):
    rest_url: str | None = Field(
        default=None,
        description="REST root such as https://example.org/xwiki/rest; found from the page.",
    )
    wiki: str | None = Field(
        default=None, description="Wiki to save; empty: the wiki of the start page, else xwiki."
    )
    spaces: list[str] = Field(
        default_factory=list,
        description="Spaces to save with their nested spaces, such as Main or Help.Guide.",
    )
    objects: bool = Field(
        default=True,
        description=(
            "Save the objects of the current version of pages: blog posts, comments, tags, "
            "data of applications. Many applications keep their text there, not in the page."
        ),
    )


def rest_from_html(html: str, page_url: str) -> tuple[str | None, str | None]:
    """REST root and wiki name from ``data-xwiki-rest-url`` and ``data-xwiki-wiki``."""
    rest = None
    match = _REST_ATTR.search(html)
    if match is not None:
        href = urljoin(page_url, match.group(1).replace("&amp;", "&"))
        if "/rest/" in href:
            rest = href[: href.index("/rest/") + len("/rest")]
    wiki = _WIKI_ATTR.search(html)
    return rest, (wiki.group(1) if wiki else None)


def rest_candidates(url: str) -> list[str]:
    parts = urlsplit(url)
    origin = urlunsplit((parts.scheme, parts.netloc, "", "", ""))
    return [f"{origin}/xwiki/rest", f"{origin}/rest"]


def iso_time(value: Any) -> str | None:
    """XWiki gives dates as epoch milliseconds; some versions as ISO strings."""
    if isinstance(value, int | float):
        stamp = dt.datetime.fromtimestamp(value / 1000, dt.UTC)
        return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")
    return value if isinstance(value, str) else None


def page_link(item: dict[str, Any]) -> str | None:
    for link in item.get("links") or []:
        if isinstance(link, dict) and link.get("rel") == REL_PAGE and link.get("href"):
            return str(link["href"])
    return None


def compact_objects(raw: Any) -> list[dict[str, Any]]:
    """Objects of a page without the class definitions that REST repeats for each property."""
    summaries = raw.get("objectSummaries") if isinstance(raw, dict) else None
    result = []
    for obj in summaries or []:
        if not isinstance(obj, dict):
            continue
        props = [p for p in obj.get("properties") or [] if isinstance(p, dict) and p.get("name")]
        result.append(
            {
                "class": obj.get("className"),
                "number": obj.get("number"),
                "guid": obj.get("guid"),
                "headline": obj.get("headline"),
                "properties": {str(p["name"]): p.get("value") for p in props},
                "types": {str(p["name"]): p.get("type") for p in props},
            }
        )
    return result


TEXT_TYPES = frozenset({"TextArea", "String"})


def space_path(space: str) -> list[str]:
    """``A.B`` → ``["A", "B"]``; an escaped dot ``A\\.B`` stays in the name."""
    return [part.replace("\\.", ".") for part in _SPLIT_SPACE.split(space) if part]


class XWikiCapture(WikiCapture):
    platform: ClassVar[str] = "xwiki"
    text_format: ClassVar[str] = "xwiki"

    def __init__(self, ctx: JobContext, candidate: ResourceCandidate, opts: XWikiOptions) -> None:
        super().__init__(ctx, candidate, opts)
        self.xw = opts
        self.rest = (opts.rest_url or "").rstrip("/")
        self.wiki = opts.wiki or ""

    async def json(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        data = await self.api.get_json(
            urljoin(self.rest + "/", url), {"media": "json", **(params or {})}
        )
        if not isinstance(data, dict):
            raise WikiError(f"{url}: unexpected answer of the XWiki REST API")
        return data

    async def paged(
        self, url: str, key: str, listing: Listing | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """The versions or the attachments of a page, ``number`` at a time; ``listing`` learns of an
        answer that is not a list. The list of pages has gaps: ``PageList`` reads it."""
        listing = listing or Listing()
        start = 0
        seen: set[str] = set()
        while True:
            data = await self.json(url, {"start": start, "number": PAGE_SIZE})
            items = [i for i in data.get(key) or [] if isinstance(i, dict)]
            if not isinstance(data.get(key), list) or len(items) < len(data[key]):
                listing.doubt()
            ids = {str(i.get("id") or i.get("version") or i.get("name")) for i in items}
            if items and ids <= seen:
                listing.doubt()
                return  # a server that ignores start: the same window again
            seen |= ids
            for item in items:
                yield item
            if len(items) < PAGE_SIZE:
                return
            start += PAGE_SIZE

    # --- discovery ------------------------------------------------------------------------------

    async def discover(self) -> dict[str, Any]:
        candidates = [self.rest] if self.rest else []
        page_wiki = None
        if not self.rest:
            try:
                page = await self.api.request(self.candidate.canonical_url)
                found, page_wiki = rest_from_html(page.text, page.url)
                if found:
                    candidates.append(found)
            except (AccessDenied, Unreachable):
                # the server does not answer, or only a client certificate: not a question of
                # the API address
                raise
            except MaruvanError:
                pass
            candidates += [
                c for c in rest_candidates(self.candidate.canonical_url) if c not in candidates
            ]
        version = None
        refused = None
        lost: ConnectionLost | None = None
        for rest in candidates:
            try:
                response = await self.api.request(
                    rest.rstrip("/") + "/",
                    {"media": "json"},
                    headers={"Accept": "application/json"},
                )
            except (AccessDenied, Unreachable):
                raise
            except ConnectionLost as exc:
                lost = lost or exc
                continue
            except MaruvanError:
                continue
            if response.status == 401:
                raise AccessDenied(f"{rest}: the XWiki REST API needs a login")
            if response.status in REFUSALS:
                refused = refused or response
            if response.status != 200:
                continue
            try:
                data = response.json()
            except WikiError:
                data = None
            header = response.header("xwiki-version")
            if header or (isinstance(data, dict) and "version" in data):
                self.rest = rest.rstrip("/")
                version = header or str(data["version"] if isinstance(data, dict) else "")
                break
        else:
            if refused is not None:
                raise_for_status(refused)
            if lost is not None:
                raise lost  # it may be the right address: not a question of the options
            raise UsageError(
                f"no XWiki REST API found at {self.candidate.canonical_url}; set the strategy "
                "option rest_url, such as https://example.org/xwiki/rest"
            )
        self.wiki = self.wiki or page_wiki or "xwiki"
        return {
            "platform": self.platform,
            "api": self.rest,
            "wiki": self.wiki,
            "name": f"{urlsplit(self.rest).hostname} ({self.wiki})",
            "generator": f"XWiki {version}" if version else "XWiki",
        }

    def restore(self, site: dict[str, Any]) -> None:
        super().restore(site)
        self.rest = str(site["api"])
        self.wiki = str(site["wiki"])

    # --- pages ----------------------------------------------------------------------------------

    def wanted(self, space: str) -> bool:
        if not self.xw.spaces:
            return True
        return any(space == s or space.startswith(s + ".") for s in self.xw.spaces)

    async def page_window(self, start: int, number: int) -> list[dict[str, Any]]:
        data = await self.json(f"wikis/{self.wiki}/pages", {"start": start, "number": number})
        return [row for row in data.get("pageSummaries") or [] if isinstance(row, dict)]

    async def list_pages(self, state: WikiState) -> bool:
        """Never as a whole: XWiki leaves pages that a guest may not view out of its windows
        without a word, so many closed pages in a row look like the end of the list."""
        pages = PageList(self.page_window)
        async with self.reading("pages"):
            async for item in pages.rows():
                key = item.get("id") or item.get("fullName")
                space = str(item.get("space") or "")
                if not key or not self.wanted(space):
                    continue
                if not self.queue_page(
                    state,
                    str(key),
                    str(item.get("fullName") or key),
                    {
                        "href": page_link(item),
                        "space": space,
                        "name": item.get("name"),
                        "title": item.get("title"),
                    },
                ):
                    break
        state.commit()
        if pages.has_gaps:
            self.ctx.events.warning(
                "the wiki leaves closed pages out of its list without a word, here "
                f"{WINDOW} or more in a row; pages after a much longer run of them are not found"
            )
        return False

    def href(self, item: PageItem) -> str:
        href = item.info.get("href")
        if href:
            return str(href)
        spaces = tuple(space_path(str(item.info.get("space") or "")))
        return f"{self.rest}/{absent.PageName(spaces, str(item.info.get('name'))).path(self.wiki)}"

    async def capture_pages(self, items: list[PageItem]) -> list[PageResult]:
        return [await self._page(item) for item in items]

    async def _page(self, item: PageItem) -> PageResult:
        try:
            data = await self._open(item)
        except Unavailable:
            row: dict[str, Any] = {"key": item.key, "title": item.title, "status": "missing"}
            return PageResult(item.key, row, state="missing", reason=NOT_FOUND)
        return await self._opened(item, data)

    async def _open(self, item: PageItem) -> dict[str, Any]:
        """The current version of a page; ``Unavailable`` when XWiki answers 404."""
        parts = {"objects": self.xw.objects, "attachments": self.opts.files}
        return await self.json(
            self.href(item), {name: "true" for name, wanted in parts.items() if wanted}
        )

    async def _opened(self, item: PageItem, data: dict[str, Any]) -> PageResult:
        """The rest of a page that opened: its history and its attachments."""
        href = self.href(item)
        current = str(data.get("version") or "")
        revisions = [self._revision(item.key, data)]
        listing = Listing()
        files = await self._attachments(item, data, listing) if self.opts.files else []
        unread = None if listing.whole else PARTLY_READ
        row = self._row(item, data)
        # everything but the history
        unknown = ("revisions", "history")
        if same := self.unchanged(row, revisions[-1], unknown=unknown, files=files, reason=unread):
            return same
        history = "latest"
        if self.opts.history:
            listed = [h async for h in self.paged(f"{href}/history", "historySummaries")]
            older = [h for h in listed if str(h.get("version")) != current]
            truncated = bool(self.opts.max_revisions) and len(older) >= self.opts.max_revisions
            if self.opts.max_revisions:
                older = older[: self.opts.max_revisions - 1]
            saved = []
            for summary in reversed(older):  # the API lists the newest first
                try:
                    old = await self.json(f"{href}/history/{summary.get('version')}")
                except (Unavailable, AccessDenied):
                    continue
                saved.append(self._revision(item.key, old))
            revisions = saved + revisions
            history = "truncated" if truncated else "full"
        row.update(revisions=len(revisions), history=history)
        return PageResult(item.key, row, revisions, files, reason=unread)

    def _row(self, item: PageItem, data: dict[str, Any]) -> dict[str, Any]:
        """The line of ``pages.jsonl`` without what only the history tells."""
        return {
            "key": item.key,
            "title": data.get("title") or item.info.get("title") or item.title,
            "full_name": data.get("fullName") or item.title,
            "space": data.get("space") or item.info.get("space"),
            "url": data.get("xwikiAbsoluteUrl"),
            "parent": data.get("parentId") or data.get("parent") or None,
            "lang": data.get("language") or None,
            "syntax": data.get("syntax"),
            "hidden": bool(data.get("hidden")),
            "version": str(data.get("version") or ""),
            "created_at": iso_time(data.get("created")),
            "edited_at": iso_time(data.get("modified")),
            "creator": {"name": data.get("creatorName"), "id": data.get("creator")}
            if data.get("creator")
            else None,
            **({"objects": compact_objects(data.get("objects"))} if self.xw.objects else {}),
            "status": "ok",
        }

    @staticmethod
    def page_text(row: dict[str, Any], content: str | None) -> str | None:
        """The source of the page, or the text of its objects when the page itself is empty."""
        if content and content.strip():
            return content
        parts = [
            str(value)
            for obj in row.get("objects") or []
            for name, value in (obj.get("properties") or {}).items()
            if (obj.get("types") or {}).get(name) in TEXT_TYPES and isinstance(value, str) and value
        ]
        return "\n\n".join(parts) or None

    def _revision(self, key: str, data: dict[str, Any]) -> dict[str, Any]:
        content = data.get("content")
        minor = data.get("minorVersion")
        modifier = data.get("modifier") or data.get("author")
        return {
            "page": key,
            "revision": str(data.get("version")),
            "parent": None,
            "timestamp": iso_time(data.get("modified")),
            "author": {
                "name": data.get("modifierName") or data.get("authorName") or modifier,
                "id": modifier,
                "anonymous": modifier in (None, "XWiki.XWikiGuest"),
            }
            if modifier
            else None,
            "comment": data.get("comment") or None,
            "minor": isinstance(minor, int) and minor > 1,
            "size": len(content.encode("utf-8")) if isinstance(content, str) else None,
            "sha1": None,
            "format": str(data.get("syntax") or self.text_format),
            "title": data.get("title"),
            "content": content if isinstance(content, str) else None,
        }

    async def _attachments(
        self, item: PageItem, data: dict[str, Any], listing: Listing
    ) -> list[tuple[str, dict[str, Any]]]:
        """The attachments of a page. They come with the page itself: the list of its own leaves
        out those of hidden pages in newer versions of XWiki, without a word."""
        given = data.get("attachments")
        if isinstance(given, dict):
            items = given.get("attachments")
            if not isinstance(items, list):
                listing.doubt()
        else:  # before 7.3
            url = f"{self.href(item)}/attachments"
            items = [att async for att in self.paged(url, "attachments", listing)]
        found = []
        for att in items or []:
            if not isinstance(att, dict) or not att.get("name"):
                listing.doubt()
                continue
            size = att.get("longSize", att.get("size"))
            found.append(
                (
                    str(att.get("id") or f"{item.key}@{att.get('name')}"),
                    {
                        "name": att.get("name"),
                        "url": att.get("xwikiAbsoluteUrl"),
                        "size": size if isinstance(size, int) else None,
                        "mime": att.get("mimeType"),
                        "timestamp": iso_time(att.get("date")),
                        "author": att.get("authorName") or att.get("author"),
                        "space": item.info.get("space"),
                        "page_name": item.info.get("name"),
                        "extra": {"version": att.get("version")},
                    },
                )
            )
        return found

    # --- what earlier captures had (FR-VER-04, ADR-0049) ------------------------------------

    async def ask_about_known(self, state: WikiState) -> str | None:
        """Ask about the known pages that are not in the list; those that open are saved."""
        if state.get("known") is not None or state.get("pages_whole") is None:
            return None  # a resumed capture: it did this, or an earlier version began it
        if self.truncated or not absent.knows_nested_spaces(str(self.site.get("generator"))):
            return None
        try:
            known = await asyncio.to_thread(lambda: list(self.ctx.previous.known()))
        except HistoryUnavailable as exc:
            self.ctx.events.warning(f"it is not known whether the missing pages are deleted: {exc}")
            return None
        pages = [key for kind, key in known if kind == "page"]
        gone, whole, stop = await self._ask_about_pages(state, pages)
        lines = [absent.page_line(key) for key in gone]
        files = [key for kind, key in known if kind == "file"]
        found = self._judge_files(state, files, pages, set(gone))
        lines += [line for line in found if line is not None]
        state.put("known", {"lines": lines, "whole": whole and None not in found})
        return stop

    async def _ask_about_pages(
        self, state: WikiState, known: list[str]
    ) -> tuple[list[str], bool, str | None]:
        """Those that are gone, whether each is gone or saved, and the limit that ended it."""
        listed = state.page_ends()
        asked = [key for key in known if key not in listed]
        if asked:
            self._log(
                f"{len(asked)} pages of earlier captures are not in the list: "
                "asking the wiki about them"
            )
        gone: list[str] = []
        whole, stop, failures, saved = True, None, 0, 0
        for number, key in enumerate(asked, 1):
            page = absent.page_name(key, self.wiki)
            if page is None or not self.wanted(page.space):
                whole = False
                continue
            stop = self.over_limit()
            if stop is not None:
                whole = False
                break
            href = f"{self.rest}/{page.path(self.wiki)}"
            info = {"href": href, "space": page.space, "name": page.name}
            item = PageItem(key, key.removeprefix(f"{self.wiki}:"), info)
            try:
                answer = await self._ask_about(state, item)
            except (Blocked, StorageUnavailable):
                raise  # the next run goes on with this capture
            except AccessDenied:
                answer = None  # closed: XWiki does not tell whether there is such a page
            except MaruvanError as exc:
                whole = False
                failures += 1
                self.ctx.events.warning(f"{item.title}: {describe_error(exc)}")
                if failures >= MAX_FAILURES:
                    break
                continue
            failures = 0
            if answer == absent.NO_PAGE:
                gone.append(key)
            elif answer == absent.SAVED:
                saved += 1
            else:
                whole = False
            if self.truncated:
                stop = "max_pages"
                break
            self.ctx.events.progress(
                "known pages", done=number, total=len(asked), current=item.title
            )
        if saved:
            self.ctx.events.warning(
                f"the list of the wiki left out {saved} known pages that open; they are saved. "
                "New pages that it left out are not known"
            )
        if gone and not await self._still_answers(state):
            self.ctx.events.warning(
                f"the wiki says that {len(gone)} known pages do not exist, but no saved page has a "
                "history now: this does not count as a deletion, the next capture asks again"
            )
            gone, whole = [], False
        return gone, whole, stop

    async def _ask_about(self, state: WikiState, item: PageItem) -> str | None:
        """``NO_PAGE``, ``SAVED`` for a page that opens, ``None`` when the answer proves nothing."""
        try:
            data = await self._open(item)
        except Unavailable:
            return absent.NO_PAGE if await self._versions(item.info["href"]) == 0 else None
        if str(data.get("id")) != item.key:
            return None  # the answer is about another page
        if state.count_read_pages() >= self.opts.max_pages:
            self.truncated = True
            state.put("listing_truncated", True)
            return None
        result = await self._opened(item, data)
        state.add_page(item.key, item.title, item.info)
        self.finish_page(state, result)
        return absent.SAVED

    async def _versions(self, href: str) -> int | None:
        """How many versions of a page the database has, up to one; ``None`` when the answer is
        not a list."""
        try:
            data = await self.json(f"{href}/history", {"start": 0, "number": 1})
        except Unavailable:
            return None
        found = data.get("historySummaries")
        return len(found) if isinstance(found, list) else None

    async def _still_answers(self, state: WikiState) -> bool:
        """Whether a page of this capture has a history, at an address made like those of the
        pages that were asked about."""
        for key in state.last_pages(absent.WITNESSES):
            page = absent.page_name(key, self.wiki)
            if page is None:
                continue
            try:
                if await self._versions(f"{self.rest}/{page.path(self.wiki)}"):
                    return True
            except (Blocked, StorageUnavailable):
                raise
            except MaruvanError:
                continue
        return False

    def _judge_files(
        self, state: WikiState, known: list[str], pages: list[str], gone: set[str]
    ) -> list[dict[str, Any] | None]:
        """A line for each known attachment that no page has now; ``None`` for one whose page was
        not read."""
        ends, listed = state.page_ends(), state.listed_files()
        found: list[dict[str, Any] | None] = []
        named = {*pages, *ends}
        there = {key for files in listed.values() for key in files}
        for key in known:
            if key in there:
                continue
            page, name = absent.file_of(key, named) or ("", "")
            if page in gone:
                found.append(absent.file_line(key, page, absent.PAGE_GONE))
            elif not self.opts.files or ends.get(page) not in [(state, None) for state in READ]:
                found.append(None)
            elif absent.is_among(name, listed.get(page, {}).values()):
                found.append(absent.file_line(key, page, absent.ELSEWHERE))
            else:
                found.append(absent.file_line(key, page, absent.NOT_ATTACHED))
        return found

    def _checked(
        self, state: WikiState, stop: str | None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        lines, areas = super()._checked(state, stop)
        known = state.get("known") or {"lines": [], "whole": False}
        return lines + known["lines"], [] if known["whole"] else areas

    def file_target(self, item: FileItem) -> str:
        return file_path(
            *space_path(str(item.info.get("space") or "")),
            str(item.info.get("page_name") or ""),
            str(item.info.get("name") or item.key),
        )


class XWikiApi:
    id: ClassVar[str] = "wiki.xwiki.api"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Вики на XWiki (REST API)",
        "en": "XWiki wiki (REST API)",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Страницы с исходным текстом и версиями, вложения и, по параметру, объекты "
            "через REST API XWiki"
        ),
        "en": (
            "Pages with their source and versions, attachments and optionally objects "
            "through the XWiki REST API"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Исходный текст страниц с версиями и авторами",
            "Вложения страниц",
        ),
        "en": (
            "The source of the pages with versions and authors",
            "The attachments of the pages",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Оформление страниц не сохраняется: для него есть web.site.http",
            "Служебные страницы XWiki тоже попадают в выгрузку: параметр spaces её сужает",
        ),
        "en": (
            "The look of the pages is not saved: web.site.http does that",
            "The service pages of XWiki are saved too: the option spaces narrows it",
        ),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"website.xwiki"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {"warc_output", "resumable", "incremental"}
    )
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset(
        {"network", "credentials:client_cert", "credentials:cookies"}
    )
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"file", "page"}),
        platform="xwiki",
        extra_schema=extra_schema("wiki.xwiki.api"),
        formats=WIKI_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = XWikiOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if candidate.resource_type != "website.xwiki" or candidate.access.get("api") in (
            "disabled",
            "private",
        ):
            return Assessment(applicable=False)  # without the API only the web copy is left
        return Assessment(
            applicable=True, rating=Rating(completeness=0.9, speed=0.5, reliability=0.8)
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = XWikiOptions.model_validate(options.model_dump())
        return await XWikiCapture(ctx, candidate, opts).plan()

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = XWikiOptions.model_validate(options.model_dump())
        return await XWikiCapture(ctx, candidate, opts).run()


__all__ = [
    "XWikiApi",
    "XWikiCapture",
    "XWikiOptions",
    "compact_objects",
    "iso_time",
    "rest_candidates",
    "rest_from_html",
    "space_path",
]
