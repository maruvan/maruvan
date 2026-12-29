"""Strategy ``wiki.mediawiki.api``: a MediaWiki wiki through its Action API (catalog, 1.10).

Works with MediaWiki 1.16 and newer: the answers of old versions (``formatversion=1``,
``query-continue``, content without slots) are read as well as the current ones.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import re
from collections.abc import AsyncIterator, Iterator, Mapping
from typing import Any, ClassVar
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from xml.sax.saxutils import escape, quoteattr

from pydantic import BaseModel, Field

from maruvan_core.context import JobContext
from maruvan_core.errors import AccessDenied, Blocked, ConnectionLost, MaruvanError, UsageError
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import (
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
    Text,
)

from ..formats import MEDIAWIKI_FORMATS, extra_schema
from .base import (
    DELETED,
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

API_PATHS = ("w/api.php", "api.php", "wiki/api.php", "mediawiki/api.php", "wiki/w/api.php")
RVPROP = "ids|timestamp|user|userid|comment|content|sha1|size|flags|contentmodel|tags"
SIPROP = "general|namespaces|namespacealiases|statistics|rightsinfo"
MAXLAG = 5
MAXLAG_RETRIES = 10
MULTI_PAGE_BATCH = 50
"""Pages per request when only the current revisions are saved (the API allows 50)."""
WIKIMEDIA = re.compile(
    r"(^|\.)(wikipedia|wiktionary|wikibooks|wikinews|wikiquote|wikisource|wikiversity|"
    r"wikivoyage|wikimedia|wikidata|mediawiki|wikifunctions)\.org$"
)
_EDIT_URI = re.compile(r"""<link\b[^>]*\brel=["']EditURI["'][^>]*>""", re.IGNORECASE)
_HREF = re.compile(r"""\bhref=["']([^"']+)["']""", re.IGNORECASE)
_SCRIPT_PATH = re.compile(r'"wgScriptPath"\s*:\s*"([^"]*)"')
_INVALID_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_HIDDEN = ("texthidden", "userhidden", "commenthidden", "sha1hidden", "suppressed")


class MediaWikiOptions(WikiOptions):
    api_url: str | None = Field(
        default=None, description="URL of api.php; found from the start page when empty."
    )
    namespaces: list[int] = Field(
        default_factory=list, description="Numbers of namespaces to save; empty: all of them."
    )
    xml_dump: bool = Field(
        default=True,
        description="Also write the pages as a MediaWiki XML dump that importDump.php loads.",
    )
    logs: bool = Field(
        default=False, description="Save the public log: moves, deletions, uploads, blocks."
    )


def is_wikimedia(url: str) -> bool:
    return bool(WIKIMEDIA.search((urlsplit(url).hostname or "").lower()))


def api_from_html(html: str, page_url: str) -> str | None:
    """``api.php`` from the EditURI link or ``wgScriptPath`` of a MediaWiki page."""
    for tag in _EDIT_URI.findall(html):
        href = _HREF.search(tag)
        if href:
            parts = urlsplit(urljoin(page_url, str(href.group(1)).replace("&amp;", "&")))
            return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    script = _SCRIPT_PATH.search(html)
    if script is not None:
        parts = urlsplit(page_url)
        path = script.group(1).replace("\\/", "/").rstrip("/")
        return urlunsplit((parts.scheme, parts.netloc, f"{path}/api.php", "", ""))
    return None


def api_candidates(url: str) -> list[str]:
    parts = urlsplit(url)
    origin = urlunsplit((parts.scheme, parts.netloc, "/", "", ""))
    return [urljoin(origin, path) for path in API_PATHS]


def query_pages(data: dict[str, Any]) -> list[dict[str, Any]]:
    """``query.pages`` as a list: a list in ``formatversion=2``, a map before."""
    pages = (data.get("query") or {}).get("pages") or []
    if isinstance(pages, dict):
        return [p for p in pages.values() if isinstance(p, dict)]
    return [p for p in pages if isinstance(p, dict)]


def query_list(data: dict[str, Any], name: str) -> list[dict[str, Any]]:
    items = (data.get("query") or {}).get(name) or []
    if isinstance(items, dict):
        items = list(items.values())
    return [i for i in items if isinstance(i, dict)]


def has_list(data: dict[str, Any], name: str) -> bool:
    """Whether the answer has the list, which may be empty. One without it is no answer."""
    query = data.get("query")
    items = query.get(name) if isinstance(query, dict) else None
    return isinstance(items, list | dict) and len(items) == len(query_list(data, name))


def has_more(data: dict[str, Any]) -> bool:
    return bool(data.get("continue") or data.get("query-continue"))


def flag(item: dict[str, Any], name: str) -> bool:
    """A boolean of the API: ``true`` in ``formatversion=2``, an empty string before."""
    value = item.get(name)
    return value is True or value == ""


def namespaces_of(raw: Any) -> list[dict[str, Any]]:
    items = raw.values() if isinstance(raw, dict) else (raw or [])
    result = []
    for ns in items:
        if not isinstance(ns, dict) or "id" not in ns:
            continue
        result.append(
            {
                "id": int(ns["id"]),
                "name": ns.get("name", ns.get("*", "")),
                "canonical": ns.get("canonical"),
                "case": ns.get("case"),
                "content": flag(ns, "content"),
            }
        )
    return sorted(result, key=lambda n: n["id"])


def revision_content(rev: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    """Text, content model and format of a revision in any answer layout."""
    slot = (rev.get("slots") or {}).get("main")
    source = slot if isinstance(slot, dict) else rev
    text = source.get("content", source.get("*"))
    model = source.get("contentmodel") or rev.get("contentmodel")
    fmt = source.get("contentformat") or rev.get("contentformat")
    return (text if isinstance(text, str) else None), model, fmt


def revision_row(page: str, rev: dict[str, Any]) -> dict[str, Any]:
    content, model, fmt = revision_content(rev)
    userid = rev.get("userid")
    hidden = [name for name in _HIDDEN if flag(rev, name)]
    author = None
    if "userhidden" not in hidden:
        anonymous = flag(rev, "anon") or userid == 0
        author = {
            "name": rev.get("user"),
            "id": str(userid) if userid else None,
            "anonymous": anonymous,
        }
    parent = rev.get("parentid")
    return {
        "page": page,
        "revision": str(rev.get("revid")),
        "parent": str(parent) if parent else None,
        "timestamp": rev.get("timestamp"),
        "author": author,
        "comment": None if "commenthidden" in hidden else rev.get("comment"),
        "minor": flag(rev, "minor"),
        "size": rev.get("size"),
        "sha1": None if "sha1hidden" in hidden else rev.get("sha1"),
        "format": model or "wikitext",
        "content_format": fmt,
        "content": None if "texthidden" in hidden else content,
        "tags": rev.get("tags") or [],
        "hidden": hidden,
    }


def next_request(
    request: dict[str, Any], data: dict[str, Any], base: dict[str, Any]
) -> dict[str, Any] | None:
    """The request that continues a query, or None at the end (new and old continuation)."""
    if isinstance(data.get("continue"), dict):
        follow = {**base, **data["continue"]}
    elif isinstance(data.get("query-continue"), dict):
        follow = dict(request)
        for values in data["query-continue"].values():
            if isinstance(values, dict):
                follow.update(values)
    else:
        return None
    return None if follow == request else follow


def count_requests(
    estimate: Mapping[str, Any], opts: WikiOptions, namespaces: int = 0
) -> int | None:
    """Requests for the pages, revisions and files of a wiki, or ``None`` when the number of
    pages is unknown."""
    pages = estimate.get("pages")
    if not isinstance(pages, int):
        return None
    pages = min(pages, opts.max_pages)
    revisions = estimate.get("revisions")
    listing = pages // 500 + namespaces
    if opts.history:
        extra = revisions // 50 if isinstance(revisions, int) else 0
        content = pages + min(extra, pages * 20)
    else:
        content = pages // MULTI_PAGE_BATCH + 1
    files = estimate.get("files") if opts.files else 0
    return listing + content + (files if isinstance(files, int) else 0)


class MediaWikiCapture(WikiCapture):
    platform: ClassVar[str] = "mediawiki"
    text_format: ClassVar[str] = "wikitext"
    check_batch: ClassVar[int] = MULTI_PAGE_BATCH

    def __init__(
        self, ctx: JobContext, candidate: ResourceCandidate, opts: MediaWikiOptions
    ) -> None:
        super().__init__(ctx, candidate, opts)
        self.mw = opts
        self.api_url = opts.api_url or ""
        self.page_batch = 1 if opts.history else MULTI_PAGE_BATCH

    # --- API --------------------------------------------------------------------------------

    async def call(self, params: dict[str, Any], *, api_url: str | None = None) -> dict[str, Any]:
        query = {"format": "json", "formatversion": "2", "maxlag": str(MAXLAG), **params}
        url = api_url or self.api_url
        for _ in range(MAXLAG_RETRIES):
            response = await self.api.request(url, query)
            if response.status == 503 and response.header("retry-after"):
                await self._lag(response.header("retry-after"))
                continue
            raise_for_status(response)
            data = response.json()
            if not isinstance(data, dict):
                raise WikiError(f"{response.url}: unexpected answer of the API")
            error = data.get("error")
            if isinstance(error, dict):
                code = str(error.get("code", ""))
                info = str(error.get("info", error.get("*", "")))
                if code == "maxlag":
                    await self._lag(response.header("retry-after"))
                    continue
                if code in ("readapidenied", "permissiondenied", "mwoauth-invalid-authorization"):
                    raise AccessDenied(f"MediaWiki API: {code}: {info}; the wiki is private")
                if code == "ratelimited" or code.startswith("internal_api_error"):
                    raise MaruvanError(f"MediaWiki API error {code}: {info}")  # it may pass
                raise WikiError(f"MediaWiki API error {code}: {info}")
            return data
        raise MaruvanError("the wiki database lags behind for too long; try again later")

    async def _lag(self, retry_after: str | None) -> None:
        try:
            seconds = float(retry_after) if retry_after else float(MAXLAG)
        except ValueError:
            seconds = float(MAXLAG)
        seconds = min(max(seconds, 1.0), 60.0)
        self.ctx.events.wait(seconds, "the wiki database lags (maxlag); waiting")
        await asyncio.sleep(seconds)

    async def query_all(self, params: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        base = {"action": "query", "continue": "", **params}
        request: dict[str, Any] | None = base
        while request is not None:
            data = await self.call(request)
            yield data
            request = next_request(request, data, base)

    # --- discovery ------------------------------------------------------------------------------

    async def find_api(self) -> str:
        url = self.candidate.canonical_url
        if urlsplit(url).path.endswith("api.php"):
            parts = urlsplit(url)
            return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        tried: list[str] = []
        try:
            page = await self.api.request(url)
            found = api_from_html(page.text, page.url) if page.status < 400 else None
            if found:
                tried.append(found)
        except WikiError:
            pass
        tried += [c for c in api_candidates(url) if c not in tried]
        lost: ConnectionLost | None = None
        for candidate in tried:
            try:
                data = await self.call({"action": "query", "meta": "siteinfo"}, api_url=candidate)
            except (AccessDenied, Blocked):
                raise
            except ConnectionLost as exc:
                lost = lost or exc
                continue
            except Exception:
                continue
            if isinstance((data.get("query") or {}).get("general"), dict):
                return candidate
        if lost is not None:
            raise lost  # it may be the right address: not a question of the options
        raise UsageError(
            f"no MediaWiki API found at {url}; set the strategy option api_url "
            "to the address of api.php"
        )

    async def discover(self) -> dict[str, Any]:
        if not self.api_url:
            self.api_url = await self.find_api()
        data = await self.call({"action": "query", "meta": "siteinfo", "siprop": SIPROP})
        query = data.get("query") or {}
        general = query.get("general") or {}
        return {
            "platform": self.platform,
            "api": self.api_url,
            "name": general.get("sitename"),
            "generator": general.get("generator"),
            "lang": general.get("lang"),
            "base": general.get("base"),
            "server": general.get("server"),
            "articlepath": general.get("articlepath"),
            "case": general.get("case"),
            "dbname": general.get("wikiid") or general.get("dbname"),
            "namespaces": namespaces_of(query.get("namespaces")),
            "statistics": query.get("statistics") or {},
            "rights": query.get("rightsinfo") or {},
            "general": general,
        }

    def restore(self, site: dict[str, Any]) -> None:
        super().restore(site)
        self.api_url = str(site["api"])

    def summary(self) -> str:
        stats = self.site.get("statistics") or {}
        counts = ", ".join(
            f"{stats[k]} {k}" for k in ("pages", "edits", "images") if isinstance(stats.get(k), int)
        )
        name = self.site.get("name") or "MediaWiki"
        return (
            f"{name} ({self.site.get('generator') or 'MediaWiki'}{'; ' + counts if counts else ''})"
        )

    def estimate_from(self, site: dict[str, Any]) -> dict[str, Any]:
        stats = site.get("statistics") or {}
        return {
            "pages": stats.get("pages"),
            "revisions": stats.get("edits") if self.opts.history else stats.get("pages"),
            "files": stats.get("images"),
        }

    def estimate_requests(self, estimate: dict[str, Any]) -> int | None:
        return count_requests(estimate, self.opts, len(self.site.get("namespaces") or []))

    # --- pages ----------------------------------------------------------------------------------

    def namespace_ids(self) -> list[int]:
        if self.mw.namespaces:
            return list(self.mw.namespaces)
        return [ns["id"] for ns in self.site.get("namespaces") or [] if ns["id"] >= 0] or [0]

    def page_url(self, title: str) -> str | None:
        server = str(self.site.get("server") or "")
        path = str(self.site.get("articlepath") or "")
        if not path:
            return None
        if server.startswith("//"):
            server = f"{urlsplit(self.api_url).scheme}:{server}"
        return server + path.replace("$1", quote(title.replace(" ", "_"), safe="/:"))

    def chosen(self, kind: str) -> dict[str, list[str]]:
        found = super().chosen(kind)
        if kind == "page" and self.mw.namespaces:  # files are listed for the whole wiki
            found["namespaces"] = [str(ns) for ns in sorted(set(self.mw.namespaces))]
        return found

    async def list_pages(self, state: WikiState) -> bool:
        listing = Listing()
        if not self.mw.namespaces and not self.site.get("namespaces"):
            listing.doubt()  # the wiki did not tell its namespaces: only the main one is read
        for ns in self.namespace_ids():
            count, more = 0, False
            pages = self.query_all({"list": "allpages", "apnamespace": ns, "aplimit": "max"})
            async with self.reading(f"namespace {ns}", listing):
                async for data in pages:
                    more = has_more(data)
                    if not has_list(data, "allpages"):
                        listing.doubt()
                    for page in query_list(data, "allpages"):
                        if "pageid" not in page or "title" not in page:
                            listing.doubt()
                            continue
                        key, title = str(page["pageid"]), str(page["title"])
                        if not self.queue_page(state, key, title, {"ns": page.get("ns", ns)}):
                            return False
                        count += 1
                    state.commit()
            if more:  # the continuation led back to the same request
                listing.doubt()
            self._log(f"namespace {ns}: {count} pages", level="debug")
        return listing.whole

    async def capture_pages(self, items: list[PageItem]) -> list[PageResult]:
        if self.opts.history:
            return [await self._history(item) for item in items]
        return await self._current(items)

    async def find_unchanged(self, items: list[PageItem]) -> list[PageResult]:
        """By the number of the last revision: ``prop=info`` has it for many pages at once."""
        params = {
            "prop": "info",
            "inprop": "url",
            "pageids": "|".join(item.key for item in items),
        }
        info: dict[str, dict[str, Any]] = {}
        async for data in self.query_all(params):
            for page in query_pages(data):
                info.setdefault(str(page.get("pageid", "")), {}).update(page)
        found = []
        for item in items:
            result = self._result(item, info.get(item.key), [], "")
            if result.state == "done" and result.row["latest_revision"]:
                unknown = ("touched", "revisions", "history", "created_at", "edited_at")
                found.append(self.unchanged(result.row, unknown=unknown))
        return [one for one in found if one is not None]

    async def _current(self, items: list[PageItem]) -> list[PageResult]:
        params = {
            "prop": "info|revisions",
            "inprop": "url",
            "pageids": "|".join(item.key for item in items),
            "rvprop": RVPROP,
            "rvslots": "main",
        }
        info: dict[str, dict[str, Any]] = {}
        revisions: dict[str, list[dict[str, Any]]] = {item.key: [] for item in items}
        async for data in self.query_all(params):
            for page in query_pages(data):
                key = str(page.get("pageid", ""))
                if key not in revisions:
                    continue
                info.setdefault(key, {}).update({k: v for k, v in page.items() if k != "revisions"})
                revisions[key] += [revision_row(key, r) for r in page.get("revisions") or []]
        return [
            self._result(item, info.get(item.key), revisions[item.key], "latest") for item in items
        ]

    async def _history(self, item: PageItem) -> PageResult:
        newest_first = self.opts.max_revisions > 0
        params = {
            "prop": "info|revisions",
            "inprop": "url",
            "pageids": item.key,
            "rvprop": RVPROP,
            "rvslots": "main",
            "rvlimit": "max",
            "rvdir": "older" if newest_first else "newer",
        }
        page_info: dict[str, Any] | None = None
        revisions: list[dict[str, Any]] = []
        truncated = False
        async for data in self.query_all(params):
            for page in query_pages(data):
                if str(page.get("pageid", "")) != item.key and not flag(page, "missing"):
                    continue
                page_info = {
                    **(page_info or {}),
                    **{k: v for k, v in page.items() if k != "revisions"},
                }
                revisions += [revision_row(item.key, r) for r in page.get("revisions") or []]
            if newest_first and len(revisions) >= self.opts.max_revisions:
                truncated = True
                break
        if newest_first:
            revisions = list(reversed(revisions[: self.opts.max_revisions]))
        return self._result(item, page_info, revisions, "truncated" if truncated else "full")

    def _result(
        self,
        item: PageItem,
        page: dict[str, Any] | None,
        revisions: list[dict[str, Any]],
        history: str,
    ) -> PageResult:
        if page is None or flag(page, "missing") or flag(page, "invalid"):
            row: dict[str, Any] = {"key": item.key, "title": item.title, "status": "missing"}
            gone = page is not None and flag(page, "missing")
            reason = DELETED if gone else "not_in_the_answer"
            return PageResult(item.key, row, state="missing", reason=reason)
        title = str(page.get("title") or item.title)
        timestamps = [r["timestamp"] for r in revisions if r.get("timestamp")]
        # the page may be edited while its revisions are read: the row tells what was saved
        latest = revisions[-1]["revision"] if revisions else page.get("lastrevid")
        row = {
            "key": item.key,
            "id": page.get("pageid"),
            "title": title,
            "namespace": page.get("ns", item.info.get("ns")),
            "url": page.get("fullurl") or self.page_url(title),
            "redirect": flag(page, "redirect"),
            "content_model": page.get("contentmodel"),
            "lang": page.get("pagelanguage"),
            "length": page.get("length"),
            "touched": page.get("touched"),
            "latest_revision": str(latest) if latest else None,
            "revisions": len(revisions),
            "history": history,
            "created_at": timestamps[0] if history == "full" and timestamps else None,
            "edited_at": timestamps[-1] if timestamps else None,
            "status": "ok",
        }
        return PageResult(item.key, row, revisions)

    # --- files and log ----------------------------------------------------------------------

    async def list_files(self, state: WikiState) -> bool:
        listing, more = Listing(), False
        images = self.query_all(
            {
                "list": "allimages",
                "aiprop": "url|size|sha1|mime|timestamp|user|comment",
                "ailimit": "max",
            }
        )
        async with self.reading("files", listing):
            async for data in images:
                more = has_more(data)
                if not has_list(data, "allimages"):
                    listing.doubt()
                for image in query_list(data, "allimages"):
                    name = image.get("name") or image.get("title")
                    if not name:
                        listing.doubt()
                        continue
                    state.add_file(
                        str(name),
                        {
                            "name": str(name),
                            "url": image.get("url"),
                            "size": image.get("size"),
                            "sha1": image.get("sha1"),
                            "mime": image.get("mime"),
                            "timestamp": image.get("timestamp"),
                            "author": image.get("user"),
                            "extra": {
                                "description_url": image.get("descriptionurl"),
                                "comment": image.get("comment"),
                            },
                        },
                    )
                state.commit()
        self._log(f"files listed: {state.count_files()}")
        return listing.whole and not more

    def file_target(self, item: FileItem) -> str:
        return file_path(str(item.info.get("name") or item.key))

    async def capture_extras(self, package: PackageWriter, state: WikiState) -> None:
        if not self.mw.logs:
            return
        relpath = "wiki/logs.jsonl.gz"
        count = 0
        events = self.query_all(
            {
                "list": "logevents",
                "leprop": "ids|title|type|user|userid|timestamp|comment|details|tags",
                "lelimit": "max",
                "ledir": "newer",
            }
        )
        with gzip.open(package.path(relpath), "wt", encoding="utf-8") as out:
            async with self.reading("log"):
                async for data in events:
                    for event in query_list(data, "logevents"):
                        out.write(json.dumps(event, ensure_ascii=False) + "\n")
                        count += 1
                    if limit := self.over_limit():
                        self.ctx.events.warning(f"the log is cut by {limit} after {count} events")
                        break
        package.register(relpath, "raw", "application/gzip")
        self._log(f"log events saved: {count}")

    # --- XML dump -------------------------------------------------------------------------------

    def write_native(self, package: PackageWriter, state: WikiState) -> None:
        if not self.mw.xml_dump:
            return
        relpath = "wiki/dump.xml.gz"
        with gzip.open(package.path(relpath), "wt", encoding="utf-8") as out:
            for chunk in xml_dump(self.site, _pages_with_revisions(state)):
                out.write(chunk)
        package.register(relpath, "raw", "application/gzip")


def _pages_with_revisions(
    state: WikiState,
) -> Iterator[tuple[dict[str, Any], list[dict[str, Any]]]]:
    for key, row in state.page_rows():
        if row.get("status") == "ok":
            yield row, state.revisions(key)


# --- XML export format ------------------------------------------------------------------------

EXPORT_NS = "http://www.mediawiki.org/xml/export-0.11/"


def _xml_text(value: Any) -> str:
    return escape(_INVALID_XML.sub("�", str(value)))


def base36_sha1(hex_digest: str | None) -> str:
    """SHA-1 as the XML dump writes it: base 36, 31 digits."""
    if not hex_digest:
        return ""
    try:
        value = int(hex_digest, 16)
    except ValueError:
        return ""
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while value:
        value, rest = divmod(value, 36)
        out = digits[rest] + out
    return out.rjust(31, "0")


def xml_dump(
    site: dict[str, Any], pages: Iterator[tuple[dict[str, Any], list[dict[str, Any]]]]
) -> Iterator[str]:
    """A dump in the MediaWiki export format 0.11, as ``Special:Export`` writes it."""
    lang = str(site.get("lang") or "en")
    yield (
        f'<mediawiki xmlns="{EXPORT_NS}" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        f'xsi:schemaLocation="{EXPORT_NS} http://www.mediawiki.org/xml/export-0.11.xsd" '
        f'version="0.11" xml:lang={quoteattr(lang)}>\n'
    )
    yield "  <siteinfo>\n"
    for tag, key in (
        ("sitename", "name"),
        ("dbname", "dbname"),
        ("base", "base"),
        ("generator", "generator"),
        ("case", "case"),
    ):
        if site.get(key):
            yield f"    <{tag}>{_xml_text(site[key])}</{tag}>\n"
    yield "    <namespaces>\n"
    for ns in site.get("namespaces") or []:
        case = f" case={quoteattr(str(ns['case']))}" if ns.get("case") else ""
        name = str(ns.get("name") or "")
        if name:
            yield f'      <namespace key="{ns["id"]}"{case}>{_xml_text(name)}</namespace>\n'
        else:
            yield f'      <namespace key="{ns["id"]}"{case} />\n'
    yield "    </namespaces>\n  </siteinfo>\n"
    for row, revisions in pages:
        if not revisions:
            continue
        yield "  <page>\n"
        yield f"    <title>{_xml_text(row['title'])}</title>\n"
        yield f"    <ns>{int(row.get('namespace') or 0)}</ns>\n"
        yield f"    <id>{int(row.get('id') or row['key'])}</id>\n"
        for rev in revisions:
            yield from _xml_revision(rev)
        yield "  </page>\n"
    yield "</mediawiki>\n"


def _xml_revision(rev: dict[str, Any]) -> Iterator[str]:
    yield "    <revision>\n"
    yield f"      <id>{_xml_text(rev['revision'])}</id>\n"
    if rev.get("parent"):
        yield f"      <parentid>{_xml_text(rev['parent'])}</parentid>\n"
    yield f"      <timestamp>{_xml_text(rev.get('timestamp') or '')}</timestamp>\n"
    author = rev.get("author")
    if not isinstance(author, dict):
        yield '      <contributor deleted="deleted" />\n'
    elif author.get("anonymous"):
        yield f"      <contributor>\n        <ip>{_xml_text(author.get('name') or '')}</ip>\n"
        yield "      </contributor>\n"
    else:
        yield f"      <contributor>\n        <username>{_xml_text(author.get('name') or '')}"
        yield "</username>\n"
        if author.get("id"):
            yield f"        <id>{_xml_text(author['id'])}</id>\n"
        yield "      </contributor>\n"
    if rev.get("minor"):
        yield "      <minor />\n"
    if "commenthidden" in (rev.get("hidden") or []):
        yield '      <comment deleted="deleted" />\n'
    elif rev.get("comment"):
        yield f"      <comment>{_xml_text(rev['comment'])}</comment>\n"
    yield f"      <origin>{_xml_text(rev['revision'])}</origin>\n"
    yield f"      <model>{_xml_text(rev.get('format') or 'wikitext')}</model>\n"
    yield f"      <format>{_xml_text(rev.get('content_format') or 'text/x-wiki')}</format>\n"
    content = rev.get("content")
    if content is None:
        yield '      <text deleted="deleted" />\n'
    else:
        size = rev.get("size")
        size = size if isinstance(size, int) else len(content.encode("utf-8"))
        yield f'      <text bytes="{size}" xml:space="preserve">{_xml_text(content)}</text>\n'
    yield f"      <sha1>{base36_sha1(rev.get('sha1'))}</sha1>\n"
    yield "    </revision>\n"


# --- strategy ---------------------------------------------------------------------------------


class MediaWikiApi:
    id: ClassVar[str] = "wiki.mediawiki.api"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Вики на MediaWiki (API)",
        "en": "MediaWiki wiki (API)",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Страницы с историей правок, загруженные файлы и, по параметру, журнал через "
            "Action API; XML-дамп, который загружается в MediaWiki"
        ),
        "en": (
            "Pages with their history, uploaded files and optionally the log through the "
            "Action API; an XML dump that MediaWiki can import"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "История правок, авторы и комментарии к правкам",
            "Исходный вики-текст и загруженные файлы с проверкой sha1",
            "XML-дамп загружается в другую MediaWiki (importDump.php)",
        ),
        "en": (
            "The history of edits, their authors and comments",
            "The wikitext and the uploaded files with sha1 checked",
            "The XML dump loads into another MediaWiki (importDump.php)",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Оформление страниц не сохраняется: для него есть web.site.http",),
        "en": ("The look of the pages is not saved: web.site.http does that",),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"website.mediawiki"})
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
        platform="mediawiki",
        extra_schema=extra_schema("wiki.mediawiki.api"),
        formats=MEDIAWIKI_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = MediaWikiOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if (
            candidate.resource_type != "website.mediawiki"
            or candidate.access.get("api") == "disabled"  # only the web copy is left
        ):
            return Assessment(applicable=False)
        warnings: list[Text] = []
        if is_wikimedia(candidate.canonical_url):
            warnings.append(
                {
                    "ru": (
                        "Это проект Викимедиа: для него есть официальные дампы "
                        "dumps.wikimedia.org, выгрузка через API большого проекта займёт дни"
                    ),
                    "en": (
                        "this is a Wikimedia project: it has official dumps at "
                        "dumps.wikimedia.org, and a big project takes days through the API"
                    ),
                }
            )
        defaults = MediaWikiOptions()
        estimate = {k: v for k, v in candidate.estimate.items() if isinstance(v, int)}
        pages = estimate.get("pages")
        if pages is not None and pages > defaults.max_pages:
            warnings.append(
                {
                    "ru": (
                        f"В вики около {pages} страниц, больше лимита по умолчанию "
                        f"max_pages={defaults.max_pages}"
                    ),
                    "en": (
                        f"the wiki has about {pages} pages, more than the default limit "
                        f"max_pages={defaults.max_pages}"
                    ),
                }
            )
        requests = count_requests(estimate, defaults)
        if requests is not None:
            estimate["requests"] = requests
        return Assessment(
            applicable=True,
            rating=Rating(completeness=0.95, speed=0.8, reliability=0.9),
            warnings=warnings,
            estimate=estimate,
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = MediaWikiOptions.model_validate(options.model_dump())
        capture = MediaWikiCapture(ctx, candidate, opts)
        plan = await capture.plan()
        if is_wikimedia(candidate.canonical_url):
            plan["warnings"].append(
                "Wikimedia project: prefer the official dumps at https://dumps.wikimedia.org/"
            )
        return plan

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = MediaWikiOptions.model_validate(options.model_dump())
        output = await MediaWikiCapture(ctx, candidate, opts).run()
        return output


__all__ = ["MediaWikiApi", "MediaWikiCapture", "MediaWikiOptions", "api_from_html", "xml_dump"]
