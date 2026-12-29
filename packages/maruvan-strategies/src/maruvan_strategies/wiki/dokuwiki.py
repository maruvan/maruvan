"""Strategy ``wiki.dokuwiki.api``: a DokuWiki wiki through its export actions (catalog, 1.10).

The remote API of DokuWiki (XML-RPC, JSON-RPC) is off by default and closed to anonymous
users, so the strategy uses what every public DokuWiki answers to a reader:

- ``doku.php?do=index&idx=<ns>``: the page tree, one namespace at a time;
- ``doku.php?id=<page>&do=revisions&first=<n>``: the list of old revisions;
- ``doku.php?id=<page>&do=export_raw[&rev=<ts>]``: the source of a revision;
- ``lib/exe/ajax.php`` (POST ``call=medialist&ns=<ns>``, ``call=medians&ns=<ns>``) and
  ``lib/exe/fetch.php?media=<id>``: media.
"""

from __future__ import annotations

import datetime as dt
import re
from html import unescape
from html.parser import HTMLParser
from typing import Any, ClassVar
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlsplit, urlunsplit

from pydantic import BaseModel, Field

from maruvan_core.context import JobContext
from maruvan_core.errors import AccessDenied, MaruvanError, Unreachable, UsageError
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
    FileItem,
    Listing,
    PageItem,
    PageResult,
    Response,
    WikiCapture,
    WikiOptions,
    WikiState,
    file_path,
    raise_for_status,
)

MAX_REVISION_PAGES = 200
"""Pages of ``do=revisions`` read at most per wiki page (20 revisions each by default)."""
_LIB = re.compile(r"""(?:href|src)=["']([^"']*?)lib/(?:exe|tpl|images)/""", re.IGNORECASE)
_REV_VALUE = re.compile(r"""name=["']rev2\[\]["'][^>]*value=["'](\d+)["']""")
_REV_LINK = re.compile(r"""[?&;]rev=(\d+)""")
_FIRST = re.compile(r"""[?&;]first=(-?\d+)""")
_MEDIA_PARAM = re.compile(r"""[?&;]media=([^&"'#\s]+)""")
_MEDIA_ITEM = re.compile(r"""\b(?:id|name)=["']h_:([^"']+)["']""")
"""A file in a list of the media manager; its links have no ``media=`` when the wiki rewrites
addresses."""
_NO_MEDIA = re.compile(r"""<div\b[^>]*\bclass=["']nothing["']""")
_MEDIA_REF = re.compile(r"\{\{\s*([^}|?\s][^}|?]*?)\s*(?:\?[^}|]*)?(?:\|[^}]*)?\}\}")
_ITEM = re.compile(r"<li\b([^>]*)>(.*?)</li>", re.DOTALL | re.IGNORECASE)
_SPAN = re.compile(
    r"""<span\b[^>]*class=["'][^"']*\b(sum|user|date)\b[^"']*["'][^>]*>(.*?)</span>""",
    re.DOTALL | re.IGNORECASE,
)
_TAGS = re.compile(r"<[^>]+>")


class DokuWikiOptions(WikiOptions):
    base_url: str | None = Field(
        default=None,
        description="URL of the wiki folder (where doku.php is); found from the page when empty.",
    )
    namespaces: list[str] = Field(
        default_factory=list,
        description="Namespaces to save, such as wiki or projects:2024; empty: the whole wiki.",
    )


def base_from_html(html: str, page_url: str) -> str | None:
    """The wiki folder: the part of a ``lib/exe/``, ``lib/tpl/`` link before ``lib/``."""
    match = _LIB.search(html)
    if match is None:
        return None
    return urljoin(page_url, str(match.group(1)).replace("&amp;", "&") or "./")


def base_from_url(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path
    if "/doku.php" in path:
        path = path[: path.index("/doku.php") + 1]
    else:
        path = path[: path.rfind("/") + 1] or "/"  # the folder of a rewritten page URL
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def clean_id(value: str) -> str:
    return unquote(value).strip().strip(":").replace(" ", "_").lower()


def media_refs(text: str, page_id: str) -> set[str]:
    """Media ids used in the source of a page: ``{{ns:file.png|title}}``, relative ids too."""
    namespace = page_id.rsplit(":", 1)[0] if ":" in page_id else ""
    found = set()
    for ref in _MEDIA_REF.findall(text):
        ref = ref.strip()
        if "://" in ref or ref.startswith(("\\\\", "#")) or ref.startswith(("~~", "rss>")):
            continue
        if ref.startswith(":"):
            media = ref[1:]
        elif ref.startswith(".:"):
            media = f"{namespace}:{ref[2:]}" if namespace else ref[2:]
        elif ":" in ref:
            media = ref
        else:
            media = f"{namespace}:{ref}" if namespace else ref
        media = clean_id(media)
        if media and "." in media.rsplit(":", 1)[-1]:
            found.add(media)
    return found


class IndexParser(HTMLParser):
    """Pages and namespaces of a ``do=index`` page, inside ``#index__tree`` when present."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pages: dict[str, str] = {}
        self.namespaces: set[str] = set()
        self.opened: set[str] = set()
        """Namespaces whose pages the tree shows."""
        self.understood = True
        """The tree was found, and every link in it is a page or a namespace."""
        self._items: list[bool] = []
        self._depth = 0
        self.tree_found = False
        self._anchor: dict[str, str] | None = None
        self._text: list[str] = []

    @classmethod
    def parse(cls, html: str) -> IndexParser:
        parser = cls()
        parser.feed(html)
        parser.close()
        if not parser.tree_found:  # a template without the tree id: read the whole page
            fallback = cls()
            fallback.understood = False
            fallback.tree_found = True
            fallback._depth = 1
            fallback.feed(html)
            fallback.close()
            return fallback
        return parser

    def shows(self, ns: str) -> bool:
        """Whether the tree has the pages of a namespace, or shows that there is none of this
        name: its place is among the namespaces of the one above it."""
        parts = ns.split(":")
        for name in (":".join(parts[:count]) for count in range(1, len(parts) + 1)):
            if name not in self.namespaces:
                return True
            if name not in self.opened:
                return False
        return True

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k: v or "" for k, v in attrs}
        if tag == "div":
            if self._depth:
                self._depth += 1
            elif values.get("id") == "index__tree":
                self._depth = 1
                self.tree_found = True
        if tag == "li" and self._depth:
            self._items.append("open" in values.get("class", "").split())
        if tag == "a" and self._depth:
            self._anchor = values
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._anchor is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "div" and self._depth:
            self._depth -= 1
        if tag == "li" and self._items:
            self._items.pop()
        if tag != "a" or self._anchor is None:
            return
        anchor, self._anchor = self._anchor, None
        classes = anchor.get("class", "").split()
        href = anchor.get("href", "")
        if "idx_dir" in classes:
            idx = parse_qs(urlsplit(href).query).get("idx")
            if idx:
                self.namespaces.add(clean_id(idx[0]))
                if self._items and self._items[-1]:
                    self.opened.add(clean_id(idx[0]))
                return
        elif "wikilink1" in classes:
            page = anchor.get("data-wiki-id") or anchor.get("title") or ""
            if page:
                self.pages[clean_id(page)] = "".join(self._text).strip()
                return
        self.understood = False


def media_namespaces(html: str) -> set[str] | None:
    """Namespaces in an answer of ``call=medians``; None when it is something else. One without
    namespaces is empty."""
    parser = _MediaTree()
    parser.feed(html)
    parser.close()
    if html.strip() and not parser.found:
        return None
    return parser.found


class _MediaTree(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k: v or "" for k, v in attrs}
        if tag == "a" and "idx_dir" in values.get("class", "").split():
            ns = parse_qs(urlsplit(values.get("href", "")).query).get("ns")
            if ns:  # with rewritten addresses the parts are separated by "/" or ";"
                self.found.add(clean_id(re.sub(r"[/;]", ":", ns[0])))


def media_files(html: str) -> tuple[set[str], bool]:
    """Media ids in an answer of ``call=medialist``, and whether it is a list as DokuWiki makes
    it: with a mark for every file, or the words that there is none."""
    marked = {clean_id(unescape(value)) for value in _MEDIA_ITEM.findall(html)} - {""}
    linked = {clean_id(value) for value in _MEDIA_PARAM.findall(html.replace("&amp;", "&"))}
    linked = {media for media in linked if "." in media.rsplit(":", 1)[-1]}
    understood = bool(marked) or _NO_MEDIA.search(html) is not None
    return marked | linked, understood and linked <= marked


def parse_revisions(html: str) -> list[dict[str, Any]]:
    """Revisions listed by ``do=revisions``: timestamp, summary, user.

    The current revision is marked ``current``: its checkbox has the value ``current``
    (before 2022) or its link has no ``rev=`` (since "Igor"); the first is skipped. The menus of
    some templates have links with the ``rev=`` of the current one too, so only the form counts.
    """
    form = html
    start = html.find("page__revisions")
    if start >= 0:
        form = html[start:].partition("</form>")[0]
    revisions: dict[int, dict[str, Any]] = {}
    for attrs, item in _ITEM.findall(form):
        values = _REV_VALUE.findall(item) or _REV_LINK.findall(item)
        if not values:
            continue
        stamp = int(values[0])
        current = f"rev={stamp}" not in item
        spans = {name.lower(): _strip(text) for name, text in _SPAN.findall(item)}
        summary = spans.get("sum", "").lstrip("–—- ").strip()
        revisions[stamp] = {
            "timestamp": stamp,
            "summary": summary or None,
            "user": spans.get("user") or None,
            "minor": "minor" in attrs,
            "current": current,
        }
    return [revisions[k] for k in sorted(revisions, reverse=True)]


def next_first(html: str, first: int) -> int | None:
    """Offset of the next page of ``do=revisions`` from its navigation links, if any."""
    later = [int(v) for v in _FIRST.findall(html) if int(v) > first]
    return min(later) if later else None


def _strip(text: str) -> str:
    return " ".join(unescape(_TAGS.sub(" ", text)).split())


def iso(stamp: int | None) -> str | None:
    if stamp is None:
        return None
    return dt.datetime.fromtimestamp(stamp, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class DokuWikiCapture(WikiCapture):
    platform: ClassVar[str] = "dokuwiki"
    text_format: ClassVar[str] = "dokuwiki"
    page_options: ClassVar[tuple[str, ...]] = ("history", "max_revisions", "files")

    def __init__(
        self, ctx: JobContext, candidate: ResourceCandidate, opts: DokuWikiOptions
    ) -> None:
        super().__init__(ctx, candidate, opts)
        self.dw = opts
        self.base = opts.base_url or ""

    @property
    def doku(self) -> str:
        return urljoin(self.base, "doku.php")

    async def get(self, url: str, params: dict[str, Any] | None = None) -> Response:
        response = await self.api.request(url, params)
        raise_for_status(response)
        return response

    # --- discovery ------------------------------------------------------------------------------

    async def discover(self) -> dict[str, Any]:
        url = self.candidate.canonical_url
        title = None
        generator = None
        if not self.base:
            try:
                page = await self.get(url)
            except Unreachable:
                raise  # the server does not answer: not a question of the wiki address
            except MaruvanError:
                self.base = base_from_url(url)
            else:
                self.base = base_from_html(page.text, page.url) or base_from_url(page.url)
                title = _title(page.text)
                generator = _generator(page.text)
        index = await self.get(self.doku, {"id": "start", "do": "index"})
        parsed = IndexParser.parse(index.text)
        if not parsed.pages and not parsed.namespaces:
            raise UsageError(
                f"no DokuWiki index at {self.doku}; set the strategy option base_url "
                "to the folder of doku.php"
            )
        return {
            "platform": self.platform,
            "api": self.doku,
            "base": self.base,
            "name": title or _title(index.text) or urlsplit(self.base).hostname,
            "generator": generator or _generator(index.text) or "DokuWiki",
        }

    def restore(self, site: dict[str, Any]) -> None:
        super().restore(site)
        self.base = str(site["base"])

    def page_url(self, page: str) -> str:
        return f"{self.doku}?id={page}"

    # --- pages ----------------------------------------------------------------------------------

    def chosen(self, kind: str) -> dict[str, list[str]]:
        found = super().chosen(kind)
        if self.dw.namespaces:
            found["namespaces"] = sorted({clean_id(ns) for ns in self.dw.namespaces})
        return found

    async def list_pages(self, state: WikiState) -> bool:
        listing = Listing()
        wanted = [clean_id(ns) for ns in self.dw.namespaces]
        queue = list(wanted) or [""]
        seen: set[str] = set()
        namespaces: list[str] = []
        while queue:
            ns = queue.pop(0)
            if ns in seen:
                continue
            seen.add(ns)
            namespaces.append(ns)
            params = {"id": "start", "do": "index", **({"idx": ns} if ns else {})}
            async with self.reading(f"namespace {ns or '(root)'}", listing):
                parsed = IndexParser.parse((await self.get(self.doku, params)).text)
                if not parsed.understood or not parsed.shows(ns):
                    listing.doubt()
                for page, label in parsed.pages.items():
                    if _inside(page, wanted) and not self.queue_page(
                        state, page, page, {"label": label}
                    ):
                        state.put("namespaces", namespaces)
                        return False
                queue += sorted(n for n in parsed.namespaces - seen if _inside(n, wanted, ns=True))
            state.commit()
        state.put("namespaces", namespaces)
        self._log(f"namespaces: {len(namespaces)}", level="debug")
        return listing.whole

    async def capture_pages(self, items: list[PageItem]) -> list[PageResult]:
        return [await self._page(item) for item in items]

    async def _page(self, item: PageItem) -> PageResult:
        row = {
            "key": item.key,
            "title": item.info.get("label") or item.key.rsplit(":", 1)[-1],
            "namespace": item.key.rsplit(":", 1)[0] if ":" in item.key else "",
            "url": self.page_url(item.key),
            "status": "ok",
        }
        old: list[dict[str, Any]] = []
        if self.opts.history:
            # before the text: an edit between the two makes the text newer than the time that is
            # saved with it, and the next capture reads the page again
            newest = await self._revision_list(item.key)
            if same := self._dated_as_before(row, newest):
                return same
            old = await self._old_revisions(item.key, newest)
        current = await self.api.request(self.doku, {"id": item.key, "do": "export_raw"})
        if current.status == 404 or (current.status == 200 and not current.body):
            row = {"key": item.key, "title": item.title, "status": "missing"}
            return PageResult(item.key, row, state="missing", reason="no source")
        raise_for_status(current)
        current_meta = next((r for r in old if r.get("current")), None)
        old = [r for r in old if not r.get("current")]
        if self.opts.max_revisions:
            old = old[: max(0, self.opts.max_revisions - 1)]
        revisions: list[dict[str, Any]] = []
        unread = False
        for meta in reversed(old):
            try:
                raw = await self.get(
                    self.doku, {"id": item.key, "rev": meta["timestamp"], "do": "export_raw"}
                )
            except MaruvanError as exc:
                self.ctx.events.warning(f"{item.key} rev {meta['timestamp']}: {exc}")
                unread = True
                continue
            revisions.append(self._revision(item.key, meta, raw.text))
        latest = {
            **(current_meta or {"timestamp": None, "summary": None, "user": None}),
            "current": True,
        }
        revisions.append(self._revision(item.key, latest, current.text))
        files = []
        if self.opts.files:
            for media in sorted(media_refs(current.text, item.key)):
                files.append((media, {**self._media_info(media), "only_linked": True}))
        stamps = [r["timestamp"] for r in revisions if r["timestamp"]]
        history = "latest"
        if self.opts.history:
            truncated = self.opts.max_revisions and len(revisions) >= self.opts.max_revisions
            history = "truncated" if truncated or unread else "full"
        row.update(
            revisions=len(revisions),
            history=history,
            created_at=stamps[0] if history == "full" and stamps else None,
            edited_at=iso(latest.get("timestamp")),
            media=[key for key, _ in files],
        )
        if old and current_meta is None:
            # DokuWiki before 2022 does not tell when the current text was written: a text that
            # was changed and changed back is known by the version before it
            row["previous_revision"] = iso(old[0]["timestamp"])
        return PageResult(item.key, row, revisions, files)

    def _dated_as_before(self, row: dict[str, Any], newest: str) -> PageResult | None:
        """The answer about a page whose current text has the time that it had in an earlier
        capture. Its text names the same media then."""
        dates = [r["timestamp"] for r in parse_revisions(newest) if r["current"]]
        earlier = self.earlier.page(str(row["key"]))
        if not dates or earlier is None:
            return None
        media = (earlier.fields.get("extra") or {}).get("media") or []
        return self.unchanged(
            {**row, "edited_at": iso(dates[0])},
            unknown=("revisions", "history", "created_at", "media"),
            files=[(one, {**self._media_info(one), "only_linked": True}) for one in media],
        )

    async def _revision_list(self, page: str, first: int | None = None) -> str:
        """A part of the list of revisions; without ``first``, which DokuWiki counts as -1, the
        newest ones."""
        params: dict[str, Any] = {"id": page, "do": "revisions"}
        if first is not None:
            params["first"] = first
        return (await self.get(self.doku, params)).text

    async def _old_revisions(self, page: str, newest: str) -> list[dict[str, Any]]:
        """All that the list has; ``newest`` is its first part."""
        found: dict[int, dict[str, Any]] = {}
        first: int | None = None
        for _ in range(MAX_REVISION_PAGES):
            html = newest if first is None else await self._revision_list(page, first)
            # a too large offset silently shows the first page again
            fresh = [r for r in parse_revisions(html) if r["timestamp"] not in found]
            if not fresh:
                break
            for rev in fresh:
                found[rev["timestamp"]] = rev
            if self.opts.max_revisions and len(found) >= self.opts.max_revisions:
                break
            first = next_first(html, -1 if first is None else first)
            if first is None:
                break
        return [found[k] for k in sorted(found, reverse=True)]

    def _revision(self, page: str, meta: dict[str, Any], text: str) -> dict[str, Any]:
        stamp = meta.get("timestamp")
        return {
            "page": page,
            "revision": str(stamp) if stamp else "current",
            "parent": None,
            "timestamp": iso(stamp),
            "author": {"name": meta["user"], "id": None, "anonymous": False}
            if meta.get("user")
            else None,
            "comment": meta.get("summary"),
            "minor": bool(meta.get("minor")),
            "size": len(text.encode("utf-8")),
            "sha1": None,
            "format": self.text_format,
            "content": text,
            **({"current": True} if meta.get("current") else {}),
        }

    # --- media ----------------------------------------------------------------------------------

    def _media_info(self, media: str) -> dict[str, Any]:
        return {
            "name": media.rsplit(":", 1)[-1],
            "url": f"{urljoin(self.base, 'lib/exe/fetch.php')}?media={media}",
            "extra": {"media_id": media},
        }

    async def _media_manager(self, call: str, ns: str) -> str | None:
        """An answer of the media manager about a namespace, or None when it gives none."""
        try:
            # ajax.php reads ns from the POST body only
            response = await self.api.request(
                urljoin(self.base, "lib/exe/ajax.php"),
                method="POST",
                body=urlencode({"call": call, "ns": ns}).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            raise_for_status(response)
        except AccessDenied:
            return None
        except MaruvanError as exc:
            self.ctx.events.warning(f"media of namespace {ns or '(root)'}: {exc}")
            return None
        return response.text

    async def list_files(self, state: WikiState) -> bool:
        """Media of every namespace from the media manager, also those no page uses. A namespace
        may have files and no pages, so the media manager is asked for its own tree too."""
        listing = Listing()
        wanted = [clean_id(ns) for ns in self.dw.namespaces]
        queue = list(state.get("namespaces") or [""])
        seen: set[str] = set()
        while queue:
            ns = queue.pop(0)
            if ns in seen:
                continue
            seen.add(ns)
            files, understood = media_files(await self._media_manager("medialist", ns) or "")
            tree = await self._media_manager("medians", ns)
            below = None if tree is None else media_namespaces(tree)
            if not understood or below is None:
                listing.doubt()
            queue += sorted(one for one in below or () if _inside(one, wanted))
            for media in sorted(files):
                if not state.add_file(media, self._media_info(media)):
                    state.file_listed(media)
            state.commit()
        # pages of the chosen namespaces show files of others, which these lists do not have
        return listing.whole and not wanted

    def file_target(self, item: FileItem) -> str:
        media = str((item.info.get("extra") or {}).get("media_id") or item.key)
        return file_path(*media.split(":"))


def _inside(name: str, wanted: list[str], *, ns: bool = False) -> bool:
    if not wanted:
        return True
    return any(
        name == w or name.startswith(w + ":") or (ns and w.startswith(name + ":")) for w in wanted
    )


def _title(html: str) -> str | None:
    match = re.search(r"<title>(.*?)</title>", html, re.DOTALL | re.IGNORECASE)
    if match is None:
        return None
    return _strip(match.group(1)) or None


def _generator(html: str) -> str | None:
    match = re.search(
        r"""<meta\b[^>]*name=["']generator["'][^>]*content=["'](DokuWiki[^"']*)["']""",
        html,
        re.IGNORECASE,
    )
    return match.group(1) if match else None


class DokuWikiApi:
    id: ClassVar[str] = "wiki.dokuwiki.api"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Вики на DokuWiki (экспорт исходников)",
        "en": "DokuWiki wiki (source export)",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Исходный текст страниц со старыми версиями и медиафайлы через действия "
            "экспорта DokuWiki, доступные любому читателю"
        ),
        "en": (
            "Page sources with old revisions and media files through the export actions "
            "of DokuWiki that any reader may use"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Исходный текст страниц и их старые версии",
            "Медиафайлы, в том числе не связанные со страницами",
        ),
        "en": (
            "The source of the pages and their old revisions",
            "Media files, also those no page links to",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Оформление страниц не сохраняется: для него есть web.site.http",
            "Скрытые настройкой hidepages и закрытые ACL страницы не видны",
        ),
        "en": (
            "The look of the pages is not saved: web.site.http does that",
            "Pages hidden by hidepages or closed by the ACL are not seen",
        ),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"website.dokuwiki"})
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
        platform="dokuwiki",
        extra_schema=extra_schema("wiki.dokuwiki.api"),
        formats=WIKI_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = DokuWikiOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if candidate.resource_type != "website.dokuwiki":
            return Assessment(applicable=False)
        return Assessment(
            applicable=True, rating=Rating(completeness=0.85, speed=0.5, reliability=0.8)
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = DokuWikiOptions.model_validate(options.model_dump())
        return await DokuWikiCapture(ctx, candidate, opts).plan()

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = DokuWikiOptions.model_validate(options.model_dump())
        return await DokuWikiCapture(ctx, candidate, opts).run()


__all__ = [
    "DokuWikiApi",
    "DokuWikiCapture",
    "DokuWikiOptions",
    "IndexParser",
    "base_from_html",
    "media_refs",
    "next_first",
    "parse_revisions",
]
