"""Strategy ``wiki.xwiki.api``: an XWiki wiki through its REST API (catalog, 1.10).

The REST API (``<context>/rest``) answers anonymously within the view rights of the guest:

- ``/wikis/{wiki}/pages?start&number``: every page of the wiki, nested spaces included;
- ``…/pages/{page}``: the page with its source (``content``) and syntax;
- ``…/pages/{page}/history`` and ``…/history/{version}``: old versions;
- ``…/pages/{page}/attachments``: attachments, downloaded by ``xwikiAbsoluteUrl``.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import AsyncIterator
from typing import Any, ClassVar
from urllib.parse import urljoin, urlsplit, urlunsplit

from pydantic import BaseModel, Field

from maruvan_core.context import JobContext
from maruvan_core.errors import AccessDenied, MaruvanError, Unavailable, Unreachable, UsageError
from maruvan_core.http import REFUSALS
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
from .base import (
    NOT_FOUND,
    FileItem,
    PageItem,
    PageResult,
    WikiCapture,
    WikiError,
    WikiOptions,
    WikiState,
    file_path,
    raise_for_status,
)

PAGE_SIZE = 100
"""Items per request: XWiki allows up to 1000 since 16.10.11; 100 suits older versions too."""
EMPTY_WINDOWS = 2
"""Empty answers in a row that end a listing: rights are checked after the limit is applied."""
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

    async def paged(self, url: str, key: str) -> AsyncIterator[dict[str, Any]]:
        """Items of a REST collection, ``number`` at a time.

        The page list is checked for view rights after the limit, so a short or even
        empty window does not mean the end there: it ends after empty windows in a row.
        """
        start, empty = 0, 0
        seen: set[str] = set()
        while True:
            data = await self.json(url, {"start": start, "number": PAGE_SIZE})
            items = [i for i in data.get(key) or [] if isinstance(i, dict)]
            ids = {str(i.get("id") or i.get("version") or i.get("name")) for i in items}
            if items and ids <= seen:
                return  # a server that ignores start: the same window again
            seen |= ids
            for item in items:
                yield item
            if key != "pageSummaries" and len(items) < PAGE_SIZE:
                return
            empty = 0 if items else empty + 1
            if empty >= EMPTY_WINDOWS:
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
            except Unreachable:
                raise  # the server does not answer: not a question of the API address
            except MaruvanError:
                pass
            candidates += [
                c for c in rest_candidates(self.candidate.canonical_url) if c not in candidates
            ]
        version = None
        refused = None
        for rest in candidates:
            try:
                response = await self.api.request(
                    rest.rstrip("/") + "/",
                    {"media": "json"},
                    headers={"Accept": "application/json"},
                )
            except Unreachable:
                raise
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

    async def list_pages(self, state: WikiState) -> bool:
        """Never as a whole: XWiki leaves pages that a guest may not view out of its windows
        without a word, so many closed pages in a row look like the end of the list."""
        async for item in self.paged(f"wikis/{self.wiki}/pages", "pageSummaries"):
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
        return False

    def href(self, item: PageItem) -> str:
        href = item.info.get("href")
        if href:
            return str(href)
        path = "".join(f"/spaces/{s}" for s in space_path(str(item.info.get("space") or "")))
        return f"{self.rest}/wikis/{self.wiki}{path}/pages/{item.info.get('name')}"

    async def capture_pages(self, items: list[PageItem]) -> list[PageResult]:
        return [await self._page(item) for item in items]

    async def _page(self, item: PageItem) -> PageResult:
        href = self.href(item)
        try:
            data = await self.json(href, {"objects": "true"} if self.xw.objects else None)
        except Unavailable:
            row: dict[str, Any] = {"key": item.key, "title": item.title, "status": "missing"}
            return PageResult(item.key, row, state="missing", reason=NOT_FOUND)
        current = str(data.get("version") or "")
        revisions = [self._revision(item.key, data)]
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
        files = await self._attachments(item, href) if self.opts.files else []
        row = {
            "key": item.key,
            "title": data.get("title") or item.info.get("title") or item.title,
            "full_name": data.get("fullName") or item.title,
            "space": data.get("space") or item.info.get("space"),
            "url": data.get("xwikiAbsoluteUrl"),
            "parent": data.get("parentId") or data.get("parent") or None,
            "lang": data.get("language") or None,
            "syntax": data.get("syntax"),
            "hidden": bool(data.get("hidden")),
            "version": current,
            "revisions": len(revisions),
            "history": history,
            "created_at": iso_time(data.get("created")),
            "edited_at": iso_time(data.get("modified")),
            "creator": {"name": data.get("creatorName"), "id": data.get("creator")}
            if data.get("creator")
            else None,
            **({"objects": compact_objects(data.get("objects"))} if self.xw.objects else {}),
            "status": "ok",
        }
        return PageResult(item.key, row, revisions, files)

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

    async def _attachments(self, item: PageItem, href: str) -> list[tuple[str, dict[str, Any]]]:
        found = []
        async for att in self.paged(f"{href}/attachments", "attachments"):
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
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"warc_output", "resumable"})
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
