"""What Browsertrix Crawler is told to do (ADR-0068).

The scope of the crawl, the start URLs and robots.txt are worked out by the crawl of
``web.site.http`` in the way of its dry run (:class:`Planner`), so ``scope``, ``include``, ignore
sets and crawl profiles mean the same in both. What comes of it goes into a settings file of the
crawler, as expressions. Nothing of a project becomes an argument as it is.
"""

from __future__ import annotations

import ipaddress
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from maruvan_core import __version__
from maruvan_core.addresses import names_internal
from maruvan_core.containers import HOST_NAME, HOST_NAMES, NOWHERE
from maruvan_core.context import JobContext
from maruvan_core.diskspace import disk_space
from maruvan_core.errors import UsageError
from maruvan_core.netconfig import host_overrides, per_host_rps
from maruvan_core.plugin_api import ResourceCandidate
from maruvan_core.routes import at_route, route_of
from maruvan_core.units import parse_duration
from maruvan_core.warc import ALWAYS_MASKED, headers_to_mask

from ..ignoresets import SEED_HOST
from ..robots import ROBOTS_AGENT
from ..web_site_http import (
    MAX_CRAWL_DELAY,
    MAX_PATH_DEPTH,
    MAX_URL_LENGTH,
    Crawl,
    WebSiteHttpOptions,
)
from .expressions import any_of, escape, javascript

if TYPE_CHECKING:
    from .strategy import WebSiteBrowsertrixOptions

COLLECTION = "site"
WORK = "/crawls"
"""Where the container sees the working folder."""
SETTINGS = "settings.yaml"
GATE = "maruvan-gate"
"""The name in the container of the computer as the way to the network under a bandwidth limit.
It is none of the names that :func:`resolver_rules` leads nowhere."""
LOCAL_NAMES = ("localhost", "127.0.0.1", "::1", "0.0.0.0")
PROXY_SCHEMES = ("http", "https", "socks5")
COMMON = (
    *("scope", "seeds", "seeds_file", "include", "exclude", "max_depth", "max_pages"),
    *("max_bytes", "max_duration", "use_sitemaps", "ignore_sets", "crawl_profile"),
)
"""The options that mean the same as in ``web.site.http``."""
SAVE_EVERY = 60
"""Seconds between two saved states of the queue: a killed crawl goes on from the last one."""
RATE_LIMITS = (429, 503)
"""The answers after which a page is opened again later. A 403 is none of them: a site has pages
that are closed to everybody, and asking five times does not open them."""
MAX_REFUSALS = 20
"""So many of these answers in five minutes end the run: the site wants no more requests."""
ROBOTS_ORIGINS = 20
"""The robots.txt of so many start URLs is read for its ``Crawl-delay``."""
TRAPS = (
    rf"^.{{{MAX_URL_LENGTH + 1}}}",
    rf"^https?:\/\/[^\/]+(?:\/[^\/?#]+){{{MAX_PATH_DEPTH + 1}}}",
    r"^[^?#]*\/([^\/?#]+)\/\1\/\1(?:[\/?#]|$)",
)
"""Addresses that a site makes without an end: too long, too deep, or repeating a folder."""
QUIET = (
    *("recorderNetwork", "jsError", "screencast"),  # left out by the crawler itself
    *("behavior", "behaviorScript", "behaviorScriptCustom", "text", "writer"),
)
"""Parts of the crawler that write many lines about every page."""


class Planner(Crawl):
    """The crawl of ``web.site.http`` that only says where a crawl goes."""

    def __init__(
        self,
        ctx: JobContext,
        candidate: ResourceCandidate,
        opts: WebSiteHttpOptions,
        *,
        hash_routes: bool,
    ) -> None:
        self.hash_routes = hash_routes or bool(route_of(candidate.canonical_url))
        super().__init__(ctx, candidate, opts, dry_run=True)

    def canonical(self, url: str, *, sessions: bool = True, profile: bool = True) -> str | None:
        found = super().canonical(url, sessions=sessions, profile=profile)
        if found is None or not self.hash_routes:
            return found
        return at_route(found, route_of(url))


def http_options(opts: WebSiteBrowsertrixOptions) -> WebSiteHttpOptions:
    """The options that a :class:`Planner` needs."""
    return WebSiteHttpOptions.model_validate(
        opts.model_dump(include=set(COMMON), exclude_unset=True)
    )


# --- what cannot be done --------------------------------------------------------------------


def refuse(network: Mapping[str, Any], urls: Iterable[str]) -> None:
    """A :class:`UsageError` for what a project asks and this crawler cannot do. A setting that
    is left out without a word would record a secret, or ask a site in a way it forbids."""
    addresses = list(urls)
    reasons = []
    if network.get("robots_policy") == "all":
        reasons.append(
            "robots_policy: all is about the files of pages too, and the crawler asks robots.txt "
            "about pages only"
        )
    if network.get("headers"):
        reasons.append("network.headers: the crawler sends no headers of a project")
    masked = headers_to_mask(
        mask_cookies=str(network.get("mask_cookies") or "auto"),
        credentials=False,
        urls=addresses,
        extra=[str(name) for name in network.get("mask_headers") or ()],
    )
    if masked - ALWAYS_MASKED:
        reasons.append(
            "headers that have to be masked (mask_cookies: always, mask_headers, or a secret in "
            "an address): the crawler writes the WARC files itself, with all headers"
        )
    if network.get("bind_address") or network.get("ip_family") == "ipv6":
        reasons.append("bind_address and ip_family: ipv6: the container has a network of its own")
    proxy = str(network.get("proxy") or "")
    if proxy and urlsplit(proxy).scheme.lower() not in PROXY_SCHEMES:
        reasons.append(f"a proxy of this kind; use one of {', '.join(PROXY_SCHEMES)}")
    if any((urlsplit(url).hostname or "").lower() in LOCAL_NAMES for url in addresses):
        reasons.append(
            "an address of this computer, such as localhost: in the container it is the container "
            f"itself; with Docker Desktop the name {HOST_NAME} leads here"
        )
    if reasons:
        raise UsageError(
            "web.site.browsertrix cannot do what the project asks: "
            + "; ".join(reasons)
            + ". Change the project, or use web.site.browser"
        )


# --- the settings file ----------------------------------------------------------------------


def _host(netloc: str) -> str:
    """A host with ``www.`` and without it: sites write both in their links (FR-CRW-20)."""
    return rf"(?:www\.)?{escape(netloc.removeprefix('www.'))}"


def area(plan: Crawl) -> str:
    """The expression of the addresses inside the scope, before ``include`` and ``exclude``."""
    if plan.scope == "domain":
        names = any_of(escape(name) for name in sorted(plan.domains))
        return rf"^https?:\/\/(?:[^\/?#@]+\.)?(?:{names})(?::\d+)?[\/?#]"
    if plan.scope == "prefix":
        places = any_of(_host(host) + escape(path) for host, path in sorted(plan.prefixes))
        return rf"^https?:\/\/(?:{places})"
    hosts = any_of(_host(host) for host in sorted(plan.scope_netlocs))
    return rf"^https?:\/\/(?:{hosts})[\/?#]"


def included(plan: Crawl) -> list[str]:
    """``include`` narrows the scope here, and widens it in the crawler, so both are one
    expression: first a look ahead for what has to be in the address."""
    place = area(plan)
    if not plan.opts.include:
        return [place]
    wanted = any_of(javascript(pattern) for pattern in plan.opts.include)
    return [f"^(?=.*(?:{wanted})){place.removeprefix('^')}"]


def excluded(plan: Crawl, *, hash_routes: bool) -> list[str]:
    """Few expressions for all rules: the crawler makes them anew for every start URL."""
    hosts = f"(?:{any_of(escape(host) for host in sorted(plan.scope_netlocs))})"
    sets = [*plan.ignore.sets, *([plan.cms.profile.ignore] if plan.cms is not None else [])]
    patterns = [javascript(pattern) for pattern in plan.opts.exclude]
    patterns += [
        javascript(pattern.replace(SEED_HOST, "SEEDHOST")).replace("SEEDHOST", hosts)
        for one in sets
        for pattern in one.patterns
    ]
    patterns += TRAPS
    if hash_routes:
        patterns.append(r"#(?![\/!])")  # a place in a page, and no page of its own
    # the number of a group is another one in a common expression
    alone = [pattern for pattern in patterns if "\\1" in pattern or "\\k<" in pattern]
    joined = [pattern for pattern in patterns if pattern not in alone]
    return [*([any_of(joined)] if joined else []), *alone]


def start_urls(plan: Crawl, end: str) -> list[str | dict[str, Any]]:
    """The start URLs, each once, and where the first one leads. The sitemaps of a site are read
    for the first of its start URLs."""
    sitemaps = plan.opts.use_sitemaps and plan.scope != "page"
    sites: set[str] = set()
    seeds: list[str | dict[str, Any]] = []
    for url in dict.fromkeys([*plan.start_urls(), *([end] if plan.scope != "page" else [])]):
        host = urlsplit(url).netloc.removeprefix("www.")
        first = sitemaps and host not in sites
        sites.add(host)
        seeds.append({"url": url, "sitemap": True} if first else url)
    return seeds


def resolver_rules(proxy: str | None = None) -> str:
    """A page of a public site must not reach the computer and the network of the user
    (FR-CRW-02): the browser does not find the addresses that :mod:`maruvan_core.addresses` calls
    internal, but for its own ``proxy``.

    A name that the DNS leads there is not seen here, and the crawler asks for some files
    without the browser: :func:`.strategy.internal_answers` looks at what was saved."""
    networks = [
        *("0.*.*", "10.*.*", "127.*.*", "169.254.*", "192.168.*"),
        *(f"172.{n}.*" for n in range(16, 32)),
        *(f"100.{n}.*" for n in range(64, 128)),
    ]
    hosts = [
        *("localhost", "*.localhost", "*.internal"),
        # with a digit at the end: 10.media.example.org is a public name
        *(f"{network}.*{digit}" for network in networks for digit in range(10)),
        # with a colon: a name of a host has none
        *("::", "::1", "fc*:*", "fd*:*", "fe8*:*", "fe9*:*", "fea*:*", "feb*:*", "::ffff:*"),
    ]
    rules = [f"MAP {host} ~NOTFOUND" for host in hosts]
    return ",".join([*([f"EXCLUDE {proxy}"] if proxy else []), *rules])


def settings(plan: Planner, opts: WebSiteBrowsertrixOptions, end: str) -> dict[str, Any]:
    """The settings of a crawl that do not change until it ends."""
    page = plan.scope == "page"
    made: dict[str, Any] = {
        "collection": COLLECTION,
        "crawlId": "maruvan",
        "warcPrefix": "browsertrix",
        "scopeType": "page" if page else "custom",
        **({} if page else {"include": included(plan)}),
        "exclude": excluded(plan, hash_routes=plan.hash_routes),
        "allowHashUrls": plan.hash_routes,
        "depth": opts.max_depth or -1,
        "pageLimit": opts.max_pages,
        "useRobots": plan.robots_policy != "ignore",
        "robotsAgent": ROBOTS_AGENT,
        "text": ["to-pages", "final-to-warc"],
        "behaviors": list(opts.behaviors),
        "behaviorTimeout": opts.behavior_timeout,
        "pageLoadTimeout": opts.page_timeout,
        "postLoadDelay": opts.wait_after_load,
        "blockAds": opts.block_ads,
        "saveState": "always",
        "saveStateInterval": SAVE_EVERY,
        "saveStateHistory": 2,
        "rateLimitStatusCodes": list(RATE_LIMITS),
        "rateLimitInterruptCount": MAX_REFUSALS,
        "logExcludeContext": list(QUIET),
        "seeds": start_urls(plan, end),
    }
    if not inside(plan):
        proxy = proxy_of(plan.ctx.network or {})
        host = urlsplit(proxy).hostname if proxy else None
        made["extraChromeArgs"] = [f"--host-resolver-rules={resolver_rules(host)}"]
    return made


def inside(plan: Crawl) -> bool:
    """Whether the site itself is in the network of the user, such as an intranet."""
    return bool(plan.site_internal) or leads_inside(plan.first_seed)


def leads_inside(url: str) -> bool:
    """Whether the address says that it is of this computer or of its network. In a container
    ``host.docker.internal`` is the computer, and clouds keep such names for themselves too."""
    host = (urlsplit(url).hostname or "").rstrip(".")
    return names_internal(host) or host.endswith(".internal")


# --- what may change between two runs of a capture ------------------------------------------


@dataclass(frozen=True)
class Pace:
    """How fast the crawler opens pages (FR-NET-05, ADR-0006)."""

    workers: int
    delay: int
    """Seconds that each window waits after a page. Whole ones: with a fraction the crawler ends
    at its first page, because its queue takes no other time."""

    @classmethod
    def of(cls, network: Mapping[str, Any], concurrency: int, crawl_delay: float) -> Pace:
        interval = 1 / per_host_rps(network)
        if crawl_delay > interval:  # the site names the time between two pages: one window
            return cls(1, math.ceil(min(crawl_delay, MAX_CRAWL_DELAY)))
        return cls(concurrency, math.ceil(round(interval * concurrency, 3)))


def arguments(
    ctx: JobContext,
    opts: WebSiteBrowsertrixOptions,
    pace: Pace,
    settings_file: str,
    *,
    public: bool,
    gate: str | None = None,
) -> tuple[list[str], dict[str, str], list[str]]:
    """The arguments of the crawler, the names that its container gets, and the secrets in the
    arguments. They go before the same settings of a saved state.

    The pages of a ``public`` site do not reach the computer by the names that the engine gives
    it: what the crawler fetches without the browser knows no :func:`resolver_rules`. ``gate``
    is the proxy at :data:`GATE` that counts what the crawler loads (FR-NET-07)."""
    network = ctx.network or {}
    args = [
        "crawl",
        *("--config", settings_file),
        *("--workers", str(pace.workers)),
        *("--pageExtraDelay", str(pace.delay)),
        *("--sizeLimit", str(int(opts.max_bytes))),
        *("--timeLimit", str(math.ceil(parse_duration(opts.max_duration)))),
        *("--diskUtilization", str(disk_share(ctx))),
    ]
    agent = network.get("user_agent")
    if agent:
        args += ["--userAgent", str(agent)]
    else:
        args += ["--userAgentSuffix", f"{ROBOTS_AGENT}/{__version__}"]
    # an address of this computer itself: in the container it would be the container
    hosts = {
        name: "host-gateway" if ipaddress.ip_address(address).is_loopback else address
        for name, address in host_overrides(network).items()
    }
    secrets: list[str] = []
    proxy = gate or proxy_of(network)
    if gate is not None:
        hosts[GATE] = "host-gateway"
    if public:
        own = urlsplit(proxy).hostname if proxy else None
        hosts = {**{name: NOWHERE for name in HOST_NAMES if name != own}, **hosts}
    if proxy is not None:
        parts = urlsplit(proxy)
        if parts.hostname == HOST_NAME:
            hosts[HOST_NAME] = "host-gateway"
        if parts.password:
            secrets.append(parts.password)
        args += ["--proxyServer", proxy]
    return args, hosts, secrets


def proxy_of(network: Mapping[str, Any]) -> str | None:
    """``network.proxy`` as the container reaches it: a program of this computer, such as a
    local VPN client, is at another name there."""
    if not network.get("proxy"):
        return None
    parts = urlsplit(str(network["proxy"]))
    if (parts.hostname or "").lower() not in LOCAL_NAMES:
        return str(network["proxy"])
    account, at, _ = parts.netloc.rpartition("@")
    port = f":{parts.port}" if parts.port else ""
    return parts._replace(netloc=f"{account}{at}{HOST_NAME}{port}").geturl()


def disk_share(ctx: JobContext) -> int:
    """The percentage of the disk after which the crawler stops, for the reserve that every
    capture leaves free (FR-JOB-09); 0 when it is turned off."""
    space = disk_space(ctx.require_package().root)
    if space.reserve <= 0 or space.total <= 0:
        return 0
    return max(1, min(99, math.floor(100 * (1 - space.reserve / space.total))))


__all__ = [
    "COLLECTION",
    "SETTINGS",
    "WORK",
    "Pace",
    "Planner",
    "area",
    "arguments",
    "excluded",
    "http_options",
    "included",
    "inside",
    "proxy_of",
    "refuse",
    "settings",
    "start_urls",
]
