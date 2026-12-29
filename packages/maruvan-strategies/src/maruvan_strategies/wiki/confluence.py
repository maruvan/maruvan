"""Strategy ``wiki.confluence.api``: public spaces of Confluence through REST (catalog, 1.10).

Confluence Server and Data Center answer through REST v1 (``<base>/rest/api/``),
Confluence Cloud (``https://<site>.atlassian.net/wiki``) through REST v2
(``<base>/api/v2/``): its v1 content endpoints are deprecated. Both answer anonymously
for spaces open to anonymous users. Pages and blog posts are saved in the storage format
(XHTML), with their versions, comments, labels and attachments.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from typing import Any, ClassVar, Literal
from urllib.parse import urljoin, urlsplit, urlunsplit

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
from ..listed import PARTLY_READ
from .base import (
    NOT_FOUND,
    FileItem,
    Listing,
    PageItem,
    PageResult,
    WikiCapture,
    WikiError,
    WikiOptions,
    WikiState,
    file_path,
    plain_text,
)

V1_LIMIT = 100
"""Items per request in v1: Data Center caps content with bodies at 100."""
V2_LIMIT = 250
"""Items per request in v2: the maximum Cloud allows."""
_META = re.compile(
    r"""<meta\b[^>]*\bname=["'](ajs-base-url|confluence-base-url|ajs-version-number)["']"""
    r"""[^>]*\bcontent=["']([^"']*)["']""",
    re.IGNORECASE,
)
_SPACE_IN_URL = re.compile(r"/(?:display|spaces)/([A-Za-z0-9_~-]+)")


class ConfluenceOptions(WikiOptions):
    base_url: str | None = Field(
        default=None,
        description=(
            "Base URL of Confluence with its context path, such as "
            "https://example.atlassian.net/wiki; found from the start page when empty."
        ),
    )
    spaces: list[str] = Field(
        default_factory=list,
        description="Keys of spaces to save; empty: the space of the start URL, else all.",
    )
    blog_posts: bool = Field(default=True, description="Also save blog posts of the spaces.")
    comments: bool = Field(default=True, description="Save comments of pages and blog posts.")
    api_version: Literal["auto", "v1", "v2"] = Field(
        default="auto", description="REST API to use; auto: v2 for Atlassian Cloud, else v1."
    )


def confluence_meta(html: str) -> dict[str, str]:
    """``ajs-base-url``, ``confluence-base-url`` and ``ajs-version-number`` of a page."""
    return {name.lower(): value for name, value in _META.findall(html)}


def is_cloud(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower().endswith(".atlassian.net")


def base_candidates(url: str) -> list[str]:
    parts = urlsplit(url)
    origin = urlunsplit((parts.scheme, parts.netloc, "", "", ""))
    first = next((s for s in parts.path.split("/") if s), "")
    found = [f"{origin}/wiki"] if is_cloud(url) else []
    if first and first not in ("display", "spaces", "pages", "rest", "wiki"):
        found.append(f"{origin}/{first}")  # a context path such as /confluence
    return list(dict.fromkeys([*found, origin, f"{origin}/wiki", f"{origin}/confluence"]))


def space_from_url(url: str) -> str | None:
    match = _SPACE_IN_URL.search(urlsplit(url).path)
    return match.group(1) if match else None


def next_url(base: str, following: str) -> str:
    """``_links.next``: v1 gives it relative to the base, v2 with the context path."""
    if not following.startswith("/"):
        return following
    parts = urlsplit(base.rstrip("/"))
    context = parts.path.rstrip("/")
    if context and (following == context or following.startswith(context + "/")):
        return urlunsplit((parts.scheme, parts.netloc, "", "", "")) + following
    return base.rstrip("/") + following


def _author(user: Any) -> dict[str, Any] | None:
    if not isinstance(user, dict):
        return None
    native = user.get("accountId") or user.get("userKey") or user.get("username")
    return {
        "name": user.get("displayName") or user.get("publicName") or user.get("username"),
        "id": str(native) if native else None,
        "anonymous": user.get("type") == "anonymous",
    }


def _account(account_id: Any) -> dict[str, Any] | None:
    """v2 gives only the account id of an author."""
    if not account_id:
        return None
    return {"name": None, "id": str(account_id), "anonymous": False}


def _storage(data: dict[str, Any]) -> str | None:
    value = ((data.get("body") or {}).get("storage") or {}).get("value")
    return value if isinstance(value, str) else None


class ConfluenceCapture(WikiCapture):
    platform: ClassVar[str] = "confluence"
    text_format: ClassVar[str] = "confluence-storage"
    attachments: ClassVar[bool] = True

    def __init__(
        self, ctx: JobContext, candidate: ResourceCandidate, opts: ConfluenceOptions
    ) -> None:
        super().__init__(ctx, candidate, opts)
        self.cf = opts
        self.base = (opts.base_url or "").rstrip("/")
        self.version: str = opts.api_version

    @property
    def cloud(self) -> bool:
        return self.version == "v2"

    @property
    def rest(self) -> str:
        return f"{self.base}/api/v2/" if self.cloud else f"{self.base}/rest/api/"

    def _choose_version(self) -> None:
        if self.cf.api_version == "auto":
            self.version = "v2" if is_cloud(self.base or self.candidate.canonical_url) else "v1"

    async def paged(
        self, path: str, params: dict[str, Any], listing: Listing | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Items of a paged REST collection, following ``_links.next``. ``listing`` learns
        whether all answers were understood."""
        listing = listing or Listing()
        limit = V2_LIMIT if self.cloud else V1_LIMIT
        url: str | None = urljoin(self.rest, path)
        query: dict[str, Any] | None = {"limit": limit, **params}
        start = 0
        while url is not None:
            data = await self.api.get_json(url, query)
            if not isinstance(data, dict):
                raise WikiError(f"{url}: unexpected answer of the Confluence API")
            items = data.get("results")
            results = [r for r in items or [] if isinstance(r, dict)]
            if not isinstance(items, list) or not all(r.get("id") for r in results):
                listing.doubt()
            if isinstance(items, list) and len(results) < len(items):
                listing.doubt()
            for item in results:
                yield item
            links = data.get("_links") or {}
            following = links.get("next")
            if isinstance(following, str) and following:
                url, query = next_url(str(links.get("base") or self.base), following), None
            elif not self.cloud and query and len(results) >= int(data.get("limit") or limit):
                start += len(results)  # an old server without _links.next
                query = {**query, "start": start}
            else:
                url = None

    # --- discovery ------------------------------------------------------------------------------

    async def find_base(self) -> tuple[str, dict[str, str]]:
        url = self.candidate.canonical_url
        meta: dict[str, str] = {}
        if not is_cloud(url):  # Cloud: the base is known from the host, its pages are heavy
            try:
                page = await self.api.request(url)
                if page.status < 400:
                    meta = confluence_meta(page.text)
            except Unreachable:
                raise  # the server does not answer: not a question of the API address
            except MaruvanError:
                pass
        found = meta.get("confluence-base-url") or meta.get("ajs-base-url")
        candidates = [found] if found else []
        candidates += [c for c in base_candidates(url) if c not in candidates]
        lost: ConnectionLost | None = None
        for base in candidates:
            base = base.rstrip("/")
            v2 = self.cf.api_version == "v2" or (self.cf.api_version == "auto" and is_cloud(base))
            probe = f"{base}/api/v2/spaces" if v2 else f"{base}/rest/api/space"
            try:
                data = await self.api.get_json(probe, {"limit": 1})
            except (AccessDenied, Blocked, Unreachable):
                raise
            except ConnectionLost as exc:
                lost = lost or exc
                continue
            except MaruvanError:
                continue
            if isinstance(data, dict) and isinstance(data.get("results"), list):
                return base, meta
        if lost is not None:
            raise lost  # it may be the right address: not a question of the options
        raise UsageError(
            f"no Confluence REST API found at {url}; set the strategy option base_url "
            "to the base address of Confluence"
        )

    def wanted(self) -> list[str]:
        """Keys of the spaces that the project names, by an option or by its address."""
        if self.cf.spaces:
            return list(self.cf.spaces)
        key = space_from_url(self.candidate.canonical_url)
        return [key] if key else []

    async def discover(self) -> dict[str, Any]:
        meta: dict[str, str] = {}
        if not self.base:
            self.base, meta = await self.find_base()
        self._choose_version()
        wanted = self.wanted()
        spaces = []
        path = "spaces" if self.cloud else "space"
        listing = Listing()
        async for space in self.paged(path, {"status": "current"}, listing):
            if not wanted or space.get("key") in wanted:
                spaces.append(
                    {
                        "key": space.get("key"),
                        "id": space.get("id"),
                        "name": space.get("name"),
                        "type": space.get("type"),
                    }
                )
        missing = sorted(set(wanted) - {str(s["key"]) for s in spaces})
        if missing and not spaces:
            raise Unavailable(f"spaces {missing} are not visible anonymously at {self.base}")
        version = meta.get("ajs-version-number")
        host = urlsplit(self.base).hostname or self.base
        return {
            "platform": self.platform,
            "api": self.rest,
            "api_version": self.version,
            "base": self.base,
            "name": spaces[0]["name"] if len(spaces) == 1 else host,
            "generator": f"Confluence {version}" if version else "Confluence",
            "spaces": spaces,
            "spaces_whole": listing.whole,
            "missing_spaces": missing,
        }

    def restore(self, site: dict[str, Any]) -> None:
        super().restore(site)
        self.base = str(site["base"])
        self.version = str(site.get("api_version") or "v1")

    def summary(self) -> str:
        spaces = self.site.get("spaces") or []
        return f"{self.site.get('generator')}: {len(spaces)} spaces, REST {self.version}"

    def estimate_from(self, site: dict[str, Any]) -> dict[str, Any]:
        return {"spaces": len(site.get("spaces") or [])}

    # --- pages ----------------------------------------------------------------------------------

    def chosen(self, kind: str) -> dict[str, list[str]]:
        found = super().chosen(kind)
        if self.wanted():  # those that were read: one of them may not be there any more
            found["spaces"] = sorted(str(s["key"]) for s in self.site.get("spaces") or [])
        if not self.cf.blog_posts:
            found["types"] = ["page"]
        return found

    async def still_answers(self) -> None:
        """One space is enough: a large Confluence lists thousands."""
        await self.api.get_json(
            urljoin(self.rest, "spaces" if self.cloud else "space"), {"limit": 1}
        )

    async def list_pages(self, state: WikiState) -> bool:
        listing = Listing()
        if not self.wanted() and not self.site.get("spaces_whole"):
            listing.doubt()
        kinds = ["page", "blogpost"] if self.cf.blog_posts else ["page"]
        for space in self.site.get("spaces") or []:
            count = 0
            for kind in kinds:
                if self.cloud:
                    path, params = f"spaces/{space['id']}/{kind}s", {"status": "current"}
                else:
                    path = "content"
                    params = {"spaceKey": space["key"], "type": kind, "status": "current"}
                items = self.paged(path, params, listing)
                async with self.reading(f"space {space['key']}: {kind}s", listing):
                    async for item in items:
                        if not item.get("id"):
                            continue
                        if not self.queue_page(
                            state,
                            str(item["id"]),
                            str(item.get("title") or item["id"]),
                            {"space": space["key"], "type": kind},
                        ):
                            return False
                        count += 1
                state.commit()
            self._log(f"space {space['key']}: {count} pages", level="debug")
        return listing.whole

    async def capture_pages(self, items: list[PageItem]) -> list[PageResult]:
        return [await self._page(item) for item in items]

    async def _get(self, item: PageItem, version: int | None = None) -> dict[str, Any]:
        """A page or blog post, the current version or an older one, with its body."""
        if self.cloud:
            kind = "blogposts" if item.info.get("type") == "blogpost" else "pages"
            params: dict[str, Any] = {"body-format": "storage"}
            if version is None:
                params["include-labels"] = "true"
            else:
                params["version"] = version
            data = await self.api.get_json(urljoin(self.rest, f"{kind}/{item.key}"), params)
        else:
            if version is None:
                expand = "body.storage,version,history,ancestors,space,metadata.labels"
                params = {"expand": expand}
            else:
                params = {
                    "status": "historical",
                    "version": version,
                    "expand": "body.storage,version",
                }
            data = await self.api.get_json(urljoin(self.rest, f"content/{item.key}"), params)
        if not isinstance(data, dict):
            raise WikiError(f"{item.key}: unexpected answer of the Confluence API")
        return data

    async def _page(self, item: PageItem) -> PageResult:
        try:
            data = await self._get(item)
        except Unavailable:
            row: dict[str, Any] = {"key": item.key, "title": item.title, "status": "missing"}
            return PageResult(item.key, row, state="missing", reason=NOT_FOUND)
        current = int((data.get("version") or {}).get("number") or 1)
        revisions = [self._revision(item.key, data)]
        listing = Listing()
        files = await self._attachments(item, listing) if self.opts.files else []
        unread = None if listing.whole else PARTLY_READ
        links = data.get("_links") or {}
        webui = links.get("webui")
        row = {
            "key": item.key,
            "title": data.get("title") or item.title,
            "space": item.info.get("space"),
            "type": item.info.get("type"),
            "url": str(links.get("base") or self.base) + webui if isinstance(webui, str) else None,
            **self._tree_and_labels(data),
            "version": current,
            "comments": await self._comments(item) if self.cf.comments else [],
            "status": "ok",
        }
        # everything but the old versions, each of which is a request of its own
        unknown = ("revisions", "history")
        if same := self.unchanged(row, revisions[-1], unknown=unknown, files=files, reason=unread):
            return same
        history = "latest"
        if self.opts.history and current > 1:
            oldest = 1
            if self.opts.max_revisions:
                oldest = max(1, current - self.opts.max_revisions + 1)
            older = []
            for number in range(oldest, current):
                try:
                    older.append(self._revision(item.key, await self._get(item, number)))
                except (Unavailable, AccessDenied):
                    continue  # a version removed by an administrator
            revisions = older + revisions
            history = "full" if oldest == 1 else "truncated"
        row.update(revisions=len(revisions), history=history)
        return PageResult(item.key, row, revisions, files, reason=unread)

    def _tree_and_labels(self, data: dict[str, Any]) -> dict[str, Any]:
        if self.cloud:
            labels = (data.get("labels") or {}).get("results") or []
            parent = data.get("parentId")
            return {
                "parent": str(parent) if parent else None,
                "ancestors": [str(parent)] if parent else [],
                "labels": [lb.get("name") for lb in labels if isinstance(lb, dict)],
                "created_at": data.get("createdAt"),
                "edited_at": (data.get("version") or {}).get("createdAt"),
                "creator": _account(data.get("authorId")),
            }
        history = data.get("history") or {}
        ancestors = [str(a.get("id")) for a in data.get("ancestors") or [] if isinstance(a, dict)]
        labels = ((data.get("metadata") or {}).get("labels") or {}).get("results") or []
        return {
            "parent": ancestors[-1] if ancestors else None,
            "ancestors": ancestors,
            "labels": [lb.get("name") for lb in labels if isinstance(lb, dict)],
            "created_at": history.get("createdDate"),
            "edited_at": (data.get("version") or {}).get("when"),
            "creator": _author(history.get("createdBy")),
        }

    def _revision(self, key: str, data: dict[str, Any]) -> dict[str, Any]:
        version = data.get("version") or {}
        number = int(version.get("number") or 1)
        body = _storage(data)
        if self.cloud:
            when, author = version.get("createdAt"), _account(version.get("authorId"))
        else:
            when, author = version.get("when"), _author(version.get("by"))
        return {
            "page": key,
            "revision": str(number),
            "parent": str(number - 1) if number > 1 else None,
            "timestamp": when,
            "author": author,
            "comment": version.get("message") or None,
            "minor": bool(version.get("minorEdit")),
            "size": len(body.encode("utf-8")) if body is not None else None,
            "sha1": None,
            "format": self.text_format,
            "title": data.get("title"),
            "content": body,
        }

    async def _attachments(
        self, item: PageItem, whole: Listing
    ) -> list[tuple[str, dict[str, Any]]]:
        found = []
        if self.cloud:
            kind = "blogposts" if item.info.get("type") == "blogpost" else "pages"
            listing = self.paged(f"{kind}/{item.key}/attachments", {}, whole)
        else:
            path = f"content/{item.key}/child/attachment"
            listing = self.paged(path, {"expand": "version"}, whole)
        async for att in listing:
            version = att.get("version") or {}
            if self.cloud:
                download = att.get("downloadLink") or (att.get("_links") or {}).get("download")
                size, mime, comment = att.get("fileSize"), att.get("mediaType"), att.get("comment")
                when, author = version.get("createdAt"), None
            else:
                download = (att.get("_links") or {}).get("download")
                extensions = att.get("extensions") or {}
                size, mime = extensions.get("fileSize"), extensions.get("mediaType")
                comment, when = extensions.get("comment"), version.get("when")
                author = (_author(version.get("by")) or {}).get("name")
            found.append(
                (
                    str(att.get("id")),
                    {
                        "name": att.get("title"),
                        "url": self.base + download if isinstance(download, str) else None,
                        "size": size,
                        "mime": mime,
                        "timestamp": when,
                        "author": author,
                        "space": item.info.get("space"),
                        "extra": {"comment": comment, "version": version.get("number")},
                    },
                )
            )
        return found

    async def _comments(self, item: PageItem) -> list[dict[str, Any]]:
        comments = []
        if self.cloud:
            kind = "blogposts" if item.info.get("type") == "blogpost" else "pages"
            async for comment in self.paged(
                f"{kind}/{item.key}/footer-comments", {"body-format": "storage"}
            ):
                version = comment.get("version") or {}
                comments.append(
                    {
                        "id": str(comment.get("id")),
                        "parent": None,
                        "author": _account(version.get("authorId")),
                        "created_at": version.get("createdAt"),
                        "content": _storage(comment),
                    }
                )
            return comments
        async for comment in self.paged(
            f"content/{item.key}/child/comment",
            {"expand": "body.storage,version,history,ancestors", "depth": "all"},
        ):
            ancestors = [a.get("id") for a in comment.get("ancestors") or [] if isinstance(a, dict)]
            history = comment.get("history") or {}
            comments.append(
                {
                    "id": str(comment.get("id")),
                    "parent": str(ancestors[-1]) if ancestors else None,
                    "author": _author(history.get("createdBy")),
                    "created_at": history.get("createdDate"),
                    "content": _storage(comment),
                }
            )
        return comments

    @staticmethod
    def page_text(row: dict[str, Any], content: str | None) -> str | None:
        return plain_text(content) if content else None

    def file_target(self, item: FileItem) -> str:
        return file_path(
            str(item.info.get("space") or ""),
            str(item.page or ""),
            str(item.info.get("name") or item.key),
        )


class ConfluenceApi:
    id: ClassVar[str] = "wiki.confluence.api"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Confluence: публичные пространства (API)",
        "en": "Confluence public spaces (API)",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Страницы и записи блогов с версиями, комментарии и вложения через REST API "
            "Confluence Server, Data Center и Cloud"
        ),
        "en": (
            "Pages and blog posts with versions, comments and attachments through the REST "
            "API of Confluence Server, Data Center and Cloud"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Страницы в исходном формате хранения с версиями и авторами",
            "Комментарии, метки и вложения",
        ),
        "en": (
            "Pages in their storage format with versions and authors",
            "Comments, labels and attachments",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Оформление страниц не сохраняется: для него есть web.site.http",),
        "en": ("The look of the pages is not saved: web.site.http does that",),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"website.confluence"})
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
        platform="confluence",
        extra_schema=extra_schema("wiki.confluence.api"),
        formats=WIKI_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = ConfluenceOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if candidate.resource_type != "website.confluence" or candidate.access.get("api") in (
            "disabled",
            "private",
        ):
            return Assessment(applicable=False)  # without the API only the web copy is left
        return Assessment(
            applicable=True,
            rating=Rating(completeness=0.9, speed=0.5, reliability=0.9),
            warnings=[
                {
                    "ru": (
                        "Каждая старая версия страницы — отдельный запрос: history: false ускоряет"
                    ),
                    "en": (
                        "every old version of a page is a request of its own: "
                        "history: false is faster"
                    ),
                }
            ],
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = ConfluenceOptions.model_validate(options.model_dump())
        return await ConfluenceCapture(ctx, candidate, opts).plan()

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = ConfluenceOptions.model_validate(options.model_dump())
        return await ConfluenceCapture(ctx, candidate, opts).run()


__all__ = [
    "ConfluenceApi",
    "ConfluenceCapture",
    "ConfluenceOptions",
    "base_candidates",
    "confluence_meta",
    "next_url",
    "space_from_url",
]
