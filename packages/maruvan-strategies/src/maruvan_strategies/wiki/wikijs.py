"""Strategy ``wiki.wikijs.graphql``: a Wiki.js 2.x wiki through GraphQL (catalog, 1.10).

What a guest may read depends on the rights of the Guests group. By default it has
``read:pages``, ``read:assets`` and ``read:comments``, not ``read:source`` or
``read:history``, and ``pages.single`` needs ``manage:pages``. So the strategy takes:

- the page list from ``pages.list`` (one request, the whole wiki);
- the source from ``/s/{locale}/{path}`` when ``read:source`` is granted, else the
  rendered HTML of ``/{locale}/{path}``;
- old versions from ``pages.history`` and ``pages.version`` when ``read:history`` is granted;
- comments from ``comments.list`` and assets from ``assets.folders`` and ``assets.list``.

A right the guest lacks is noted once in ``site.json`` and not asked for again.
"""

from __future__ import annotations

import json
import re
from html import unescape
from typing import Any, ClassVar
from urllib.parse import quote, urlsplit, urlunsplit

from pydantic import BaseModel, Field

from maruvan_core.context import JobContext
from maruvan_core.errors import (
    AccessDenied,
    Blocked,
    ConnectionLost,
    MaruvanError,
    Unavailable,
    Unreachable,
    UsageError,
)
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
    Listing,
    PageItem,
    PageResult,
    WikiCapture,
    WikiError,
    WikiOptions,
    WikiRefused,
    WikiState,
    file_path,
    plain_text,
    raise_for_status,
)

LIST = (
    "query { pages { list(orderBy: ID) { id path locale title description contentType "
    "isPublished isPrivate privateNS createdAt updatedAt tags } } }"
)
HISTORY = (
    "query ($id: Int!, $offset: Int) { pages { history(id: $id, offsetPage: $offset, "
    "offsetSize: 100) { trail { versionId authorId authorName actionType versionDate } "
    "total } } }"
)
VERSION = (
    "query ($pageId: Int!, $versionId: Int!) { pages { version(pageId: $pageId, "
    "versionId: $versionId) { action authorId authorName content contentType createdAt "
    "versionDate description editor isPublished locale path tags title versionId } } }"
)
COMMENTS = (
    "query ($locale: String!, $path: String!) { comments { list(locale: $locale, "
    "path: $path) { id render authorName createdAt updatedAt } } }"
)
FOLDERS = "query ($parent: Int!) { assets { folders(parentFolderId: $parent) { id slug name } } }"
ASSETS = (
    "query ($folder: Int!) { assets { list(folderId: $folder, kind: ALL) { id filename ext "
    "kind mime fileSize createdAt updatedAt } } }"
)
PAGE_EXTENSIONS = frozenset({"md", "html", "txt"})
"""Wiki.js serves a path with these extensions as a page, not as an asset."""
MAX_FOLDERS = 10_000
_SITE_CONFIG = re.compile(r"siteConfig\s*=\s*(\{.*?\})\s*[;\n<]", re.DOTALL)
_SOURCE = re.compile(r"<code v-pre>(.*?)</code>", re.DOTALL)
_PAGE_TAG = re.compile(r"<page\b([^>]*)>", re.DOTALL)
_CONTENTS = re.compile(r"""<template\s+slot=["']contents["']>(.*?)</template>""", re.DOTALL)
_ATTR = re.compile(r"""([\w:-]+)=["']([^"']*)["']""")
_DENIED = ("forbidden", "unauthorized", "not authorized", "permission")


class WikiJsOptions(WikiOptions):
    base_url: str | None = Field(
        default=None, description="Root URL of the wiki; the origin of the start URL when empty."
    )
    comments: bool = Field(default=True, description="Save comments of pages.")
    rendered: bool = Field(
        default=False,
        description=(
            "Also save the rendered HTML of each page when the source is available; "
            "without read:source the rendered HTML is saved anyway."
        ),
    )


def site_config(html: str) -> dict[str, Any]:
    """``var siteConfig = {…}`` of a Wiki.js page: title, language, theme."""
    match = _SITE_CONFIG.search(html)
    if match is None:
        return {}
    try:
        value = json.loads(match.group(1))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def source_from_html(html: str) -> str | None:
    """The source of a page from ``/s/{locale}/{path}``: escaped inside ``<code v-pre>``."""
    match = _SOURCE.search(html)
    return unescape(match.group(1)) if match else None


def rendered_from_html(html: str) -> tuple[str | None, dict[str, str]]:
    """The rendered content and the attributes of the ``<page>`` element of a page."""
    tag = _PAGE_TAG.search(html)
    attrs = {k: unescape(v) for k, v in _ATTR.findall(tag.group(1))} if tag else {}
    contents = _CONTENTS.search(html)
    return (contents.group(1).strip() if contents else None), attrs


def _listed(data: dict[str, Any], of: str, name: str, listing: Listing) -> list[dict[str, Any]]:
    """The items of a list in an answer of the API; one without the list is no answer."""
    items = (data.get(of) or {}).get(name)
    if not isinstance(items, list):
        listing.doubt()
        return []
    found = [one for one in items if isinstance(one, dict)]
    if len(found) < len(items):
        listing.doubt()
    return found


def _denied(error: Any) -> bool:
    if not isinstance(error, dict):
        return False
    code = str((error.get("extensions") or {}).get("code") or "").upper()
    message = str(error.get("message") or "").lower()
    return code in ("FORBIDDEN", "UNAUTHENTICATED") or any(w in message for w in _DENIED)


class WikiJsCapture(WikiCapture):
    platform: ClassVar[str] = "wikijs"
    text_format: ClassVar[str] = "markdown"
    page_options: ClassVar[tuple[str, ...]] = ("history", "max_revisions", "rendered")

    def __init__(self, ctx: JobContext, candidate: ResourceCandidate, opts: WikiJsOptions) -> None:
        super().__init__(ctx, candidate, opts)
        self.wj = opts
        parts = urlsplit(opts.base_url or candidate.canonical_url)
        self.base = urlunsplit(
            (parts.scheme, parts.netloc, parts.path if opts.base_url else "", "", "")
        )
        self.base = self.base.rstrip("/")
        self.rights: dict[str, bool | None] = {"source": None, "history": None, "comments": None}

    async def gql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        response = await self.api.request(
            f"{self.base}/graphql",
            method="POST",
            body=json.dumps({"query": query, "variables": variables or {}}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        if response.status in (401, 403, 451):
            raise_for_status(response)
        try:
            data = response.json()
        except WikiError:
            raise_for_status(response)
            raise
        if not isinstance(data, dict):
            raise WikiError(f"{response.url}: unexpected answer of the Wiki.js GraphQL API")
        errors = [e for e in data.get("errors") or [] if isinstance(e, dict)]
        if errors:
            text = "; ".join(str(e.get("message")) for e in errors)
            if any(_denied(e) for e in errors):
                raise AccessDenied(f"Wiki.js: {text}")
            raise WikiError(f"Wiki.js GraphQL: {text}")
        raise_for_status(response)
        result = data.get("data")
        return result if isinstance(result, dict) else {}

    # --- discovery ------------------------------------------------------------------------------

    async def discover(self) -> dict[str, Any]:
        config: dict[str, Any] = {}
        try:
            page = await self.api.request(self.candidate.canonical_url)
            if page.status < 400:
                config = site_config(page.text)
        except (AccessDenied, Unreachable):
            # the server does not answer, or only a client certificate: not a question of
            # the API address
            raise
        except MaruvanError:
            pass
        try:
            data = await self.gql("query { pages { list(limit: 1) { id } } }")
        except WikiRefused:
            raise
        except AccessDenied as exc:
            raise AccessDenied(f"{exc}; guests may not read the pages of this wiki") from exc
        except (Blocked, ConnectionLost, Unreachable):
            raise
        except MaruvanError as exc:
            raise UsageError(
                f"no Wiki.js 2 GraphQL API at {self.base}/graphql ({exc}); set the strategy "
                "option base_url to the root of the wiki"
            ) from exc
        if not isinstance((data.get("pages") or {}).get("list"), list):
            raise UsageError(f"{self.base}/graphql does not answer like Wiki.js 2")
        return {
            "platform": self.platform,
            "api": f"{self.base}/graphql",
            "base": self.base,
            "name": config.get("title") or urlsplit(self.base).hostname,
            "generator": "Wiki.js 2",
            "lang": config.get("lang"),
            "rights": dict(self.rights),
        }

    def restore(self, site: dict[str, Any]) -> None:
        super().restore(site)
        self.base = str(site["base"])

    # --- pages ----------------------------------------------------------------------------------

    async def list_pages(self, state: WikiState) -> bool:
        """One answer has all pages that a guest may read: Wiki.js limits nothing by itself."""
        listing = Listing()
        for page in _listed(await self.gql(LIST), "pages", "list", listing):
            if page.get("id") is None:
                listing.doubt()
                continue
            info = {k: page.get(k) for k in page if k != "id"}
            title = str(page.get("title") or page.get("path") or page["id"])
            if not self.queue_page(state, str(page["id"]), title, info):
                return False
        return listing.whole

    def page_url(self, info: dict[str, Any], prefix: str = "") -> str:
        path = quote(str(info.get("path") or ""), safe="/")
        return f"{self.base}{prefix}/{info.get('locale') or 'en'}/{path}"

    async def capture_pages(self, items: list[PageItem]) -> list[PageResult]:
        results = [await self._page(item) for item in items]
        self.site["rights"] = dict(self.rights)
        return results

    def _dated_as_before(self, item: PageItem, row: dict[str, Any]) -> PageResult | None:
        """The answer about a page that the list of pages describes as before, with the time of its
        last change. What a guest may read of a page is not in the list: the first page that is
        read tells whether that is as it was."""
        source, history = self.rights["source"], self.rights["history"]
        earlier = self.earlier.page(item.key)
        if earlier is None or source is None or (self.opts.history and history is None):
            return None
        if not row["edited_at"]:
            return None
        extra = earlier.fields.get("extra") or {}
        if (extra.get("history") != "latest") != (self.opts.history and history):
            return None
        row = {**row, "source": "source" if source else "rendered"}
        return self.unchanged(row, unknown=("revisions", "history"))

    async def _page(self, item: PageItem) -> PageResult:
        info = item.info
        row: dict[str, Any] = {
            "key": item.key,
            "id": int(item.key) if item.key.isdigit() else item.key,
            "title": info.get("title") or item.title,
            "path": info.get("path"),
            "url": self.page_url(info),
            "lang": info.get("locale"),
            "description": info.get("description"),
            "tags": info.get("tags") or [],
            "content_type": info.get("contentType"),
            "published": info.get("isPublished"),
            "created_at": info.get("createdAt"),
            "edited_at": info.get("updatedAt"),
            "comments": await self._comments(info) if self.wj.comments else [],
            "status": "ok",
        }
        if same := self._dated_as_before(item, row):
            return same
        source = await self._source(item) if self.rights["source"] is not False else None
        rendered: str | None = None
        attrs: dict[str, str] = {}
        if source is None or self.wj.rendered:
            response = await self.api.request(self.page_url(info))
            if response.status == 404:
                row = {"key": item.key, "title": item.title, "status": "missing"}
                return PageResult(item.key, row, state="missing", reason=NOT_FOUND)
            raise_for_status(response)
            rendered, attrs = rendered_from_html(response.text)
        author = attrs.get("author-name")
        current = {
            "page": item.key,
            "revision": "current",
            "parent": None,
            "timestamp": info.get("updatedAt"),
            "author": {"name": author, "id": attrs.get("author-id"), "anonymous": False}
            if author
            else None,
            "comment": None,
            "minor": False,
            "size": None,
            "sha1": None,
            "format": str(info.get("contentType") or self.text_format)
            if source is not None
            else "html-rendered",
            "title": info.get("title"),
            "content": source if source is not None else rendered,
            **({"rendered": rendered} if source is not None and rendered is not None else {}),
        }
        if isinstance(current["content"], str):
            current["size"] = len(current["content"].encode("utf-8"))
        revisions = [current]
        history = "latest"
        if self.opts.history and self.rights["history"] is not False:
            older, complete = await self._history(item)
            if older is not None:
                revisions = older + revisions
                history = "full" if complete else "truncated"
        row.update(
            source="source" if source is not None else "rendered",
            revisions=len(revisions),
            history=history,
        )
        return PageResult(item.key, row, revisions)

    async def _source(self, item: PageItem) -> str | None:
        response = await self.api.request(self.page_url(item.info, "/s"))
        if response.status in (401, 403):
            self._lacks("source", "read:source")
            return None
        if response.status >= 400:
            return None
        source = source_from_html(response.text)
        if source is not None:
            self.rights["source"] = True
        return source

    async def _history(self, item: PageItem) -> tuple[list[dict[str, Any]] | None, bool]:
        """Old versions, oldest first, and whether all of them were saved."""
        if not item.key.isdigit():
            return None, False
        page_id = int(item.key)
        trail: list[dict[str, Any]] = []
        offset = 0
        try:
            while True:
                data = await self.gql(HISTORY, {"id": page_id, "offset": offset})
                block = (data.get("pages") or {}).get("history") or {}
                rows = [r for r in block.get("trail") or [] if isinstance(r, dict)]
                trail += rows
                total = block.get("total")
                if not rows or not isinstance(total, int) or len(trail) >= total:
                    break
                offset += 1
        except AccessDenied:
            self._lacks("history", "read:history")
            return None, False
        self.rights["history"] = True
        versions = sorted(
            {int(r["versionId"]): r for r in trail if r.get("versionId") is not None}.items()
        )
        complete = True
        if self.opts.max_revisions:
            keep = max(0, self.opts.max_revisions - 1)
            complete = len(versions) <= keep
            versions = versions[len(versions) - keep :] if keep else []
        saved = []
        for version_id, summary in versions:
            try:
                data = await self.gql(VERSION, {"pageId": page_id, "versionId": version_id})
            except (AccessDenied, Unavailable):
                complete = False
                continue
            version = (data.get("pages") or {}).get("version") or {}
            content = version.get("content")
            name = version.get("authorName") or summary.get("authorName")
            author_id = version.get("authorId") or summary.get("authorId")
            saved.append(
                {
                    "page": item.key,
                    "revision": str(version_id),
                    "parent": None,
                    "timestamp": version.get("versionDate") or summary.get("versionDate"),
                    "author": {
                        "name": name,
                        "id": str(author_id) if author_id else None,
                        "anonymous": False,
                    }
                    if name
                    else None,
                    "comment": None,
                    "minor": False,
                    "size": len(content.encode("utf-8")) if isinstance(content, str) else None,
                    "sha1": None,
                    "format": str(version.get("contentType") or self.text_format),
                    "title": version.get("title"),
                    "action": version.get("action") or summary.get("actionType"),
                    "content": content if isinstance(content, str) else None,
                }
            )
        return saved, complete

    async def _comments(self, info: dict[str, Any]) -> list[dict[str, Any]]:
        if self.rights["comments"] is False:
            return []
        try:
            data = await self.gql(
                COMMENTS, {"locale": info.get("locale") or "en", "path": info.get("path") or ""}
            )
        except AccessDenied:
            self._lacks("comments", "read:comments")
            return []
        self.rights["comments"] = True
        return [
            {
                "id": str(c.get("id")),
                "author": {"name": c.get("authorName"), "id": None, "anonymous": False}
                if c.get("authorName")
                else None,
                "created_at": c.get("createdAt"),
                "edited_at": c.get("updatedAt"),
                "content_html": c.get("render"),
            }
            for c in (data.get("comments") or {}).get("list") or []
            if isinstance(c, dict)
        ]

    def _lacks(self, right: str, scope: str) -> None:
        if self.rights[right] is None:
            what = {
                "source": "the rendered HTML is saved instead of the source",
                "history": "only the current versions are saved",
                "comments": "comments are not saved",
            }[right]
            self.ctx.events.warning(f"guests of this wiki have no {scope}: {what}")
        self.rights[right] = False

    @staticmethod
    def page_text(row: dict[str, Any], content: str | None) -> str | None:
        if not content:
            return None
        return plain_text(content) if row.get("source") == "rendered" else content

    # --- assets ---------------------------------------------------------------------------------

    async def list_files(self, state: WikiState) -> bool:
        listing = Listing()
        queue: list[tuple[int, list[str]]] = [(0, [])]
        visited = 0
        while queue and visited < MAX_FOLDERS:
            folder, slugs = queue.pop(0)
            visited += 1
            listed: dict[str, Any] = {}
            children: dict[str, Any] = {}
            async with self.reading(f"assets of {'/'.join(slugs) or '(root)'}", listing):
                try:
                    listed = await self.gql(ASSETS, {"folder": folder})
                    children = await self.gql(FOLDERS, {"parent": folder})
                except AccessDenied:  # a right that guests do not have in the whole wiki
                    self.ctx.events.warning(
                        "guests of this wiki have no read:assets: no assets saved"
                    )
                    return False
            for asset in _listed(listed, "assets", "list", listing):
                if asset.get("id") is None or not asset.get("filename"):
                    listing.doubt()
                if not asset.get("filename"):
                    continue
                name = str(asset["filename"])
                url: str | None = "/".join([self.base, *(quote(s) for s in slugs), quote(name)])
                if name.rsplit(".", 1)[-1].lower() in PAGE_EXTENSIONS:
                    url = None  # Wiki.js would answer with a page of that path, not the asset
                state.add_file(
                    f"asset:{asset.get('id')}",
                    {
                        "name": name,
                        "url": url,
                        "size": asset.get("fileSize"),
                        "mime": asset.get("mime"),
                        "timestamp": asset.get("updatedAt") or asset.get("createdAt"),
                        "folder": slugs,
                        "extra": {"kind": asset.get("kind"), "id": asset.get("id")},
                    },
                )
            for child in _listed(children, "assets", "folders", listing):
                if child.get("id") is None:
                    listing.doubt()
                    continue
                queue.append((int(child["id"]), [*slugs, str(child.get("slug") or "")]))
            state.commit()
        return listing.whole and not queue

    def file_target(self, item: FileItem) -> str:
        return file_path(*[str(s) for s in item.info.get("folder") or []], str(item.info["name"]))


class WikiJsGraphql:
    id: ClassVar[str] = "wiki.wikijs.graphql"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Вики на Wiki.js (GraphQL)",
        "en": "Wiki.js wiki (GraphQL)",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Страницы, комментарии и файлы Wiki.js 2.x через GraphQL; исходный текст и "
            "история — если гостям разрешены read:source и read:history, иначе отрисованный HTML"
        ),
        "en": (
            "Pages, comments and assets of Wiki.js 2.x through GraphQL; the source and history "
            "when guests have read:source and read:history, else the rendered HTML"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Список всех страниц с метками и датами",
            "Комментарии и файлы (ассеты)",
        ),
        "en": (
            "The list of all pages with tags and dates",
            "Comments and files (assets)",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            (
                "Исходный текст и история — только если администратор дал гостям read:source и "
                "read:history; иначе сохраняется отрисованный HTML"
            ),
            "Оформление страниц не сохраняется: для него есть web.site.http",
        ),
        "en": (
            (
                "The source and the history only when the administrator gave guests read:source "
                "and read:history; else the rendered HTML"
            ),
            "The look of the pages is not saved: web.site.http does that",
        ),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"website.wikijs"})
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
        platform="wikijs",
        extra_schema=extra_schema("wiki.wikijs.graphql"),
        formats=WIKI_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = WikiJsOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if candidate.resource_type != "website.wikijs" or candidate.access.get("api") in (
            "disabled",
            "private",
        ):
            return Assessment(applicable=False)  # without the API only the web copy is left
        return Assessment(
            applicable=True, rating=Rating(completeness=0.7, speed=0.8, reliability=0.7)
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = WikiJsOptions.model_validate(options.model_dump())
        return await WikiJsCapture(ctx, candidate, opts).plan()

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = WikiJsOptions.model_validate(options.model_dump())
        return await WikiJsCapture(ctx, candidate, opts).run()


__all__ = [
    "WikiJsCapture",
    "WikiJsGraphql",
    "WikiJsOptions",
    "rendered_from_html",
    "site_config",
    "source_from_html",
]
