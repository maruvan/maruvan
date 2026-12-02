"""Detection of wiki engines: MediaWiki, DokuWiki, Confluence, XWiki, Wiki.js (FR-DET-14).

One detector reads the page once, recognizes the engine by its markers and asks the API
of that engine whether it answers anonymously. Each engine costs one or two requests of
the probe budget.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any, ClassVar
from urllib.parse import urljoin, urlsplit, urlunsplit

from maruvan_core.detect import ProbeContext, make_candidate
from maruvan_core.http import Fetched
from maruvan_core.plugin_api import ResourceCandidate

from ..detectors import PageInfo, is_html, site_root
from .base import with_params
from .confluence import base_candidates, confluence_meta, is_cloud, space_from_url
from .dokuwiki import IndexParser, base_from_html, base_from_url
from .mediawiki import api_candidates, api_from_html, is_wikimedia
from .wikijs import site_config
from .xwiki import rest_candidates, rest_from_html

_SKIP_HOSTS = re.compile(
    r"^(t\.me|telegram\.me|telegram\.dog|drive\.google\.com|docs\.google\.com|"
    r"disk\.yandex\.[a-z.]+|yadi\.sk)$"
)
_WIKI_HOSTS = re.compile(r"(^|\.)(fandom\.com|miraheze\.org|wiki\.gg|atlassian\.net)$")

Probe = Callable[[Fetched, PageInfo, ProbeContext, list[str]], Awaitable[list[ResourceCandidate]]]


def _json(response: Fetched | None) -> Any:
    if response is None or response.status != 200:
        return None
    try:
        return response.json()
    except ValueError:
        return None


# --- MediaWiki ------------------------------------------------------------------------------


def _is_mediawiki(page: Fetched, info: PageInfo) -> list[str]:
    evidence = []
    generator = info.meta.get("generator", "")
    if generator.lower().startswith("mediawiki"):
        evidence.append(f"meta generator: {generator}")
    if any(rel == "edituri" and "api.php" in href for rel, href in info.links):
        evidence.append("link rel=EditURI to api.php")
    if '"wgScriptPath"' in page.text:
        evidence.append("mw.config wgScriptPath")
    return evidence


async def probe_mediawiki(
    page: Fetched, info: PageInfo, ctx: ProbeContext, evidence: list[str]
) -> list[ResourceCandidate]:
    if urlsplit(page.url).path.endswith("api.php"):
        apis = [urlunsplit(urlsplit(page.url)._replace(query="", fragment=""))]
    else:
        found = api_from_html(page.text, page.url)
        apis = [found] if found else api_candidates(page.url)[:2]
    access: dict[str, Any] = {"level": "public", "api": "unknown"}
    for api in apis:
        response = await ctx.try_get(
            with_params(
                api,
                {
                    "action": "query",
                    "meta": "siteinfo",
                    "siprop": "general|statistics",
                    "format": "json",
                    "formatversion": "2",
                },
            )
        )
        data = _json(response)
        if not isinstance(data, dict):
            continue
        error = data.get("error")
        if isinstance(error, dict):
            if error.get("code") == "readapidenied":
                access = {"level": "needs_auth", "api": "private"}
                evidence.append(f"{api}: readapidenied")
            continue
        query = data.get("query") or {}
        general = query.get("general") or {}
        if not isinstance(general, dict) or not general:
            continue
        stats = query.get("statistics") or {}
        evidence.append(f"{api}: siteinfo answered ({general.get('generator', 'MediaWiki')})")
        estimate = {
            name: stats[key]
            for name, key in (
                ("pages", "pages"),
                ("articles", "articles"),
                ("revisions", "edits"),
                ("files", "images"),
            )
            if isinstance(stats.get(key), int)
        }
        base = general.get("base")
        return [
            make_candidate(
                "website.mediawiki",
                "site",
                base if isinstance(base, str) and base.startswith("http") else site_root(page.url),
                confidence=0.98,
                title=general.get("sitename"),
                platform="mediawiki",
                evidence=evidence,
                access={"level": "public", "api": "enabled"},
                estimate=estimate,
                attributes={
                    "api_url": api,
                    "generator": general.get("generator"),
                    "lang": general.get("lang"),
                    "wikimedia": is_wikimedia(page.url),
                },
            )
        ]
    if not evidence:
        return []
    if access["api"] == "unknown":
        access["api"] = "disabled"
    return [
        make_candidate(
            "website.mediawiki",
            "site",
            site_root(page.url),
            confidence=0.7,
            title=info.title,
            platform="mediawiki",
            evidence=evidence,
            access=access,
        )
    ]


# --- DokuWiki -------------------------------------------------------------------------------


def _is_dokuwiki(page: Fetched, info: PageInfo) -> list[str]:
    evidence = []
    generator = info.meta.get("generator", "")
    if generator.lower().startswith("dokuwiki"):
        evidence.append(f"meta generator: {generator}")
    if "doku.php" in page.url or ("doku.php" in page.text and "/lib/exe/" in page.text):
        evidence.append("doku.php and lib/exe/ in the page")
    return evidence


async def probe_dokuwiki(
    page: Fetched, info: PageInfo, ctx: ProbeContext, evidence: list[str]
) -> list[ResourceCandidate]:
    base = base_from_html(page.text, page.url) or base_from_url(page.url)
    index = await ctx.try_get(with_params(urljoin(base, "doku.php"), {"do": "index"}))
    parsed = IndexParser.parse(index.text) if index is not None and index.status == 200 else None
    enabled = parsed is not None and bool(parsed.pages or parsed.namespaces)
    if enabled and parsed is not None:
        evidence.append(
            f"doku.php?do=index: {len(parsed.pages)} pages, {len(parsed.namespaces)} namespaces "
            "at the top"
        )
    return [
        make_candidate(
            "website.dokuwiki",
            "site",
            base,
            confidence=0.95 if enabled else 0.7,
            title=info.title,
            platform="dokuwiki",
            evidence=evidence,
            access={"level": "public", "api": "enabled" if enabled else "unknown"},
            attributes={"base_url": base, "generator": info.meta.get("generator")},
        )
    ]


# --- Confluence -----------------------------------------------------------------------------


def _is_confluence(page: Fetched, info: PageInfo) -> list[str]:
    evidence = []
    meta = confluence_meta(page.text)
    if meta:
        evidence.append("meta " + ", ".join(f"{k}={v}" for k, v in sorted(meta.items())))
    if page.headers.get("x-confluence-request-time"):
        evidence.append("header X-Confluence-Request-Time")
    return evidence


async def probe_confluence(
    page: Fetched, info: PageInfo, ctx: ProbeContext, evidence: list[str]
) -> list[ResourceCandidate]:
    meta = confluence_meta(page.text)
    found = meta.get("confluence-base-url") or meta.get("ajs-base-url")
    base = (found or base_candidates(page.url)[0]).rstrip("/")
    probe = f"{base}/api/v2/spaces" if is_cloud(base) else f"{base}/rest/api/space"
    response = await ctx.try_get(with_params(probe, {"limit": 1}))
    access: dict[str, Any] = {"level": "public", "api": "unknown"}
    data = _json(response)
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        access["api"] = "enabled"
        evidence.append(f"{probe} answered anonymously")
    elif response is not None and response.status in (401, 403):
        access = {"level": "needs_auth", "api": "private"}
        evidence.append(f"{probe}: HTTP {response.status}")
    space = space_from_url(page.url)
    version = meta.get("ajs-version-number")
    return [
        make_candidate(
            "website.confluence",
            "site",
            page.url if space else base,
            confidence=0.95 if access["api"] == "enabled" else 0.7,
            title=info.title,
            platform="confluence",
            evidence=evidence,
            access=access,
            attributes={
                "base_url": base,
                **({"space": space} if space else {}),
                **({"version": version} if version else {}),
            },
        )
    ]


# --- XWiki ----------------------------------------------------------------------------------


def _is_xwiki(page: Fetched, info: PageInfo) -> list[str]:
    evidence = []
    if "data-xwiki-reference=" in page.text:
        evidence.append("data-xwiki-* attributes of the page")
    if page.headers.get("xwiki-version"):
        evidence.append(f"header XWiki-Version: {page.headers['xwiki-version']}")
    return evidence


async def probe_xwiki(
    page: Fetched, info: PageInfo, ctx: ProbeContext, evidence: list[str]
) -> list[ResourceCandidate]:
    found, wiki = rest_from_html(page.text, page.url)
    rest = found or rest_candidates(page.url)[0]
    wiki = wiki or "xwiki"
    access: dict[str, Any] = {"level": "public", "api": "unknown"}
    attributes: dict[str, Any] = {"rest_url": rest, "wiki": wiki}
    root = await ctx.try_get(with_params(rest + "/", {"media": "json"}))
    data = _json(root)
    if isinstance(data, dict) and data.get("version"):
        attributes["version"] = data["version"]
        listing = await ctx.try_get(
            with_params(f"{rest}/wikis/{wiki}/pages", {"media": "json", "number": 1})
        )
        if isinstance(_json(listing), dict):
            access["api"] = "enabled"
            evidence.append(f"{rest}: XWiki {data['version']}, pages listed anonymously")
        elif listing is not None and listing.status in (401, 403):
            access = {"level": "needs_auth", "api": "private"}
    elif root is not None and root.status in (401, 403):
        access = {"level": "needs_auth", "api": "private"}
    parts = urlsplit(rest)
    home = urlunsplit((parts.scheme, parts.netloc, parts.path.removesuffix("/rest") + "/", "", ""))
    return [
        make_candidate(
            "website.xwiki",
            "site",
            home,
            confidence=0.95 if access["api"] == "enabled" else 0.7,
            title=info.title,
            platform="xwiki",
            evidence=evidence,
            access=access,
            attributes=attributes,
        )
    ]


# --- Wiki.js --------------------------------------------------------------------------------


def _is_wikijs(page: Fetched, info: PageInfo) -> list[str]:
    if "siteConfig" in page.text and "/_assets/" in page.text:
        return ["var siteConfig and /_assets/ of Wiki.js"]
    return []


async def probe_wikijs(
    page: Fetched, info: PageInfo, ctx: ProbeContext, evidence: list[str]
) -> list[ResourceCandidate]:
    root = site_root(page.url).rstrip("/")
    config = site_config(page.text)
    response = await ctx.try_get(
        with_params(f"{root}/graphql", {"query": "{pages{list(limit:1){id}}}"})
    )
    data = _json(response)
    access: dict[str, Any] = {"level": "public", "api": "unknown"}
    if isinstance(data, dict) and isinstance((data.get("data") or {}).get("pages"), dict):
        access["api"] = "enabled"
        evidence.append(f"{root}/graphql: pages.list answered anonymously")
    elif isinstance(data, dict) and data.get("errors"):
        access = {"level": "needs_auth", "api": "private"}
        evidence.append(f"{root}/graphql: guests may not list pages")
    return [
        make_candidate(
            "website.wikijs",
            "site",
            root + "/",
            confidence=0.95 if access["api"] == "enabled" else 0.7,
            title=config.get("title") or info.title,
            platform="wikijs",
            evidence=evidence,
            access=access,
            attributes={
                "base_url": root,
                **({"lang": config["lang"]} if config.get("lang") else {}),
            },
        )
    ]


# --- detector -------------------------------------------------------------------------------


class WikiDetector:
    id: ClassVar[str] = "wiki"
    priority: ClassVar[int] = 55
    generic: ClassVar[bool] = False

    def match_url(self, url: str) -> float:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if _SKIP_HOSTS.match(host):
            return 0.0
        path = parts.path.lower()
        if (
            path.endswith(("api.php", "doku.php"))
            or "/wiki/" in path
            or _WIKI_HOSTS.search(host)
            or is_wikimedia(url)
        ):
            return 0.9
        return 0.5

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        page = await ctx.try_get(url)
        if page is None:
            return []
        if urlsplit(page.url).path.endswith("api.php"):
            return await probe_mediawiki(page, PageInfo(), ctx, [f"api.php URL: {page.url}"])
        if page.status >= 400 or not is_html(page):
            if self.match_url(url) < 0.9:
                return []
            # the pages may be closed by a bot check while api.php answers openly (Fandom):
            # the API is used as the site serves it, the check is not bypassed
            found = await probe_mediawiki(
                page, PageInfo(), ctx, [f"start page: HTTP {page.status}, api.php answers"]
            )
            return [c for c in found if c.access.get("api") == "enabled"]
        info = PageInfo.parse(page.text)
        engines: list[tuple[Callable[[Fetched, PageInfo], list[str]], Probe]] = [
            (_is_mediawiki, probe_mediawiki),
            (_is_dokuwiki, probe_dokuwiki),
            (_is_confluence, probe_confluence),
            (_is_xwiki, probe_xwiki),
            (_is_wikijs, probe_wikijs),
        ]
        for markers, probe in engines:
            evidence = markers(page, info)
            if evidence:
                return await probe(page, info, ctx, evidence)
        return []


__all__ = ["WikiDetector"]
