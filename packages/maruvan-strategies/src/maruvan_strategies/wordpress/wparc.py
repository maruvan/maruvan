"""wparc, the WordPress REST API archiver of Ruarxive, as a separate process (ADR-0009).

wparc takes a domain, reads ``https://DOMAIN/wp-json/`` and writes ``DOMAIN/data/*.jsonl``
into its working folder; ``getfiles`` downloads the files of
``DOMAIN/data/wp_v2_media.jsonl`` to ``DOMAIN/files/<URL path>``. 1.0.8 has no flags for a
request rate, a login or an index; 1.0.9 adds ``--rate-limit``, ``-w``, ``--index`` and
``getfiles -w``, and they are passed only to a version that has them. 1.0.9 itself is not
supported: it sends the login ``None:None`` in every request and ignores the netrc file.

Up to 1.0.9 wparc never leaves a route that gives the same list for every page and does not
count its pages, such as ``/pll/v1/languages`` of the plugin Polylang: ``find_endless``
notices it while wparc runs. 1.0.10 ends such a route by itself.

Up to 1.0.10 wparc leaves a route at the first empty page and does not say so, although the
site counts more pages: WordPress gives an empty page when the visitor may read none of its
records. ``RouteLog.cut_short`` finds such routes by the pages that wparc names in its log.

A login goes to wparc through a netrc file in a private temporary folder outside the
capture (the ``NETRC`` variable, read by requests): never in the arguments, which other
users of the computer can see, and never in a file of the package (FR-AUTH-04). Without a
login ``NETRC`` names an empty file, so a ``~/.netrc`` of the user is not used either.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from maruvan_core.context import JobContext
from maruvan_core.credentials import AppPassword
from maruvan_core.errors import AccessDenied, Blocked, MaruvanError, Unavailable, UsageError
from maruvan_core.http import proxy_hint, refusal
from maruvan_core.tools import (
    Tool,
    ToolMissing,
    ToolResult,
    ToolStatus,
    find_tool,
    version_matches,
)
from maruvan_core.warc import mask_url

from ..external_tools import WPARC

NEWER = ">=1.0.9"
"""Versions with ``--rate-limit``, ``--workers``, ``--index`` and ``getfiles -w``."""
ENDS_REPEATS = ">=1.0.10"
"""Versions that end a route which gives the same list for every page."""
SUSPECT_PAGE = 3
"""The page of a route without a page count at which its paging is checked."""
MAX_UNCOUNTED_PAGES = 1000
"""Pages an older wparc may read from a route without a page count, as in wparc 1.0.10."""
GETFILES_WORKERS = 5
"""Parallel downloads of ``getfiles`` in wparc 1.0.8: not configurable there."""
USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 6.0; Nexus 5 Build/MRA58N) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/67.0.3396.99 Mobile Safari/537.36"
)
"""The User-Agent wparc 1.0.x sends; it cannot be changed (FR-TOOL-05: recorded as is)."""
RATE_WARNING = (
    "wparc {version} cannot limit the request rate (network.per_host_rps): it reads the API "
    "one request at a time without pauses and downloads media in 5 parallel streams; "
    "wparc 1.0.10 or later follows per_host_rps"
)
_LEVEL = re.compile(r" - (DEBUG|INFO|WARNING|ERROR|CRITICAL) - (.*)$")
_STATUS = re.compile(r"\(HTTP (\d{3})\)|\b(\d{3}) (?:Client|Server) Error\b")
_FOR_URL = re.compile(r"for url: (\S+)")
_PAGE = re.compile(r"Processing page (\d+)(?: of (\d+) for| of) (/\S*)$")


@dataclass(frozen=True)
class Site:
    """The WordPress site of a target URL, as wparc addresses it."""

    url: str
    scheme: str
    host: str
    """The domain argument of wparc: lower case, international names in punycode."""
    port: int | None
    path: str

    @classmethod
    def from_url(cls, url: str) -> Site:
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            raise UsageError(f"not a site address: {mask_url(url)}") from None
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise UsageError(f"cms.wordpress.api needs an http(s) site address: {mask_url(url)}")
        if parts.username or parts.password:
            raise UsageError("the site address must not hold a login: use app_password")
        try:
            host = parts.hostname.encode("idna").decode("ascii")
        except UnicodeError:
            raise UsageError(f"not a valid domain: {parts.hostname}") from None
        return cls(url, parts.scheme, host.lower(), port, parts.path or "/")

    @property
    def https(self) -> bool:
        return self.scheme == "https"

    @property
    def origin(self) -> str:
        default = 443 if self.https else 80
        port = f":{self.port}" if self.port is not None and self.port != default else ""
        return f"{self.scheme}://{self.host}{port}"

    @property
    def api_root(self) -> str:
        return f"{self.origin}/wp-json/"

    def problems(self) -> list[str]:
        """What wparc 1.0.x cannot read at this address."""
        found = []
        default = 443 if self.https else 80
        if self.port is not None and self.port != default:
            found.append(
                f"the site listens on port {self.port}: wparc reads only "
                f"{self.scheme}://DOMAIN/wp-json/ on the default port"
            )
        if self.path.strip("/"):
            found.append(
                f"the target is {self.path}, not the site root: wparc reads the whole site "
                f"at {self.origin}/wp-json/ and cannot read WordPress in a subdirectory; set "
                f"target.url to {self.origin}/"
            )
        return found


@dataclass(frozen=True)
class Wparc:
    tool: Tool

    @staticmethod
    def status() -> ToolStatus:
        return find_tool(WPARC)

    @property
    def version(self) -> str:
        return self.tool.version or "unknown"

    @property
    def newer(self) -> bool:
        """The version has the flags of 1.0.9; an unknown version is taken as 1.0.8."""
        return self.tool.version is not None and version_matches(self.tool.version, NEWER)

    @property
    def ends_repeats(self) -> bool:
        return self.tool.version is not None and version_matches(self.tool.version, ENDS_REPEATS)

    def warnings(self) -> list[str]:
        if self.newer:
            return []
        return [RATE_WARNING.format(version=self.version)]

    def common(self, site: Site, network: dict[str, object], timeout: int) -> list[str]:
        args = [site.host]
        if not site.https:
            args.append("--no-https")
        if network.get("tls_verify") is False:
            args.append("--no-verify-ssl")
        args += ["--timeout", str(timeout)]
        if self.newer:
            args += ["--rate-limit", f"{request_interval(network):g}"]
        return args

    def getfiles_workers(self, network: dict[str, object]) -> int:
        if not self.newer:
            return GETFILES_WORKERS
        return max(1, int(_number(network.get("per_host_connections"), 2.0)))


def _number(value: object, default: float) -> float:
    if isinstance(value, int | float) and not isinstance(value, bool) and value > 0:
        return float(value)
    return default


def request_interval(network: dict[str, object]) -> float:
    """Seconds between two requests to the site (``network.per_host_rps``)."""
    return 1 / _number(network.get("per_host_rps"), 2.0)


def compact_password(login: AppPassword) -> str:
    """The application password without spaces: WordPress shows it in groups of four and
    drops everything but letters and digits when it checks it."""
    return "".join(login.password.split())


@contextmanager
def netrc_file(login: AppPassword | None, host: str) -> Iterator[str]:
    """The value of ``NETRC`` for wparc: a private file with the login, or an empty file.

    The file lives in a temporary folder that only the OS user can open, outside the
    capture, and is removed when wparc is done.
    """
    if login is None:
        yield os.devnull
        return
    password = compact_password(login)
    for value in (login.login, password):
        if any(char.isspace() or char in "\"'#\\" for char in value):
            # a netrc token ends at a space; WordPress also accepts the e-mail address of
            # an account in place of a login with spaces
            raise UsageError(
                f"{login.ref}: the login and the password must not contain spaces, quotes, "
                "'#' or '\\'; for a login with spaces use the e-mail address of the account"
            )
    folder = tempfile.mkdtemp(prefix="maruvan-wparc-")  # mode 0700
    path = Path(folder) / "netrc"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"machine {host}\nlogin {login.login}\npassword {password}\n")
        yield str(path)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@dataclass
class RouteLog:
    """What wparc said about API routes while dumping, from its log lines."""

    total: int | None = None
    started: list[str] = field(default_factory=list)
    closed: dict[str, int] = field(default_factory=dict)
    """Routes that answered 401 or 403: not public, skipped (catalog 1.3). One that gave a
    page before is public, and such an answer is a failure."""
    failed: dict[str, str] = field(default_factory=dict)
    downloads: dict[str, int] = field(default_factory=dict)
    pages: dict[str, tuple[int, int]] = field(default_factory=dict)
    """The last page read and the page count of every route that has one."""
    uncounted: asyncio.Queue[tuple[str, int]] = field(default_factory=asyncio.Queue)
    """``(route, page)`` of the routes without a page count that may never end."""

    @property
    def cut_short(self) -> dict[str, tuple[int, int]]:
        """The routes that wparc left before their last page without an error, with the last
        page read and the page count: the records after it are lost. A last page that is empty
        loses nothing."""
        return {
            route: (last, count)
            for route, (last, count) in self.pages.items()
            if last < count and route not in self.failed
        }

    def handler(self, ctx: JobContext) -> Callable[[str, str], None]:
        def on_line(stream: str, line: str) -> None:
            self.feed(ctx, line)

        return on_line

    def feed(self, ctx: JobContext, line: str) -> None:
        if line.startswith("✓ File download complete:"):
            for count, name in re.findall(r"(\d+) (downloaded|failed|skipped)", line):
                self.downloads[name] = int(count)
            return
        match = _LEVEL.search(line)
        if match is None:
            return
        level, message = match.groups()
        if message.startswith("Total routes "):
            number = message.removeprefix("Total routes ").strip()
            self.total = int(number) if number.isdigit() else None
        elif message.startswith(("Dump objects route ", "Dump dict route ")):
            self.progress(ctx, message.split(" route ", 1)[1].strip())
        elif page := _PAGE.match(message):
            number, pages, route = int(page[1]), page[2], page[3]
            self.progress(ctx, route, number)
            if pages is not None:
                self.pages[route] = (number, int(pages))
            elif number in (SUSPECT_PAGE, MAX_UNCOUNTED_PAGES):
                self.uncounted.put_nowait((route, number))
        elif level in ("ERROR", "CRITICAL"):
            self.error(ctx, message)

    def progress(self, ctx: JobContext, route: str, page: int | None = None) -> None:
        """A long route shows its pages: a route count that stands still looks like a hang."""
        if route not in self.started:  # wparc 1.0.9 names a known route only by its pages
            self.started.append(route)
        ctx.events.progress(
            "api",
            done=len(self.started),
            total=self.total,
            current=route if page is None else f"{route}?page={page}",
            message="routes",
        )

    def error(self, ctx: JobContext, message: str) -> None:
        route = None
        if message.startswith("Error processing route "):
            route = message.removeprefix("Error processing route ").split(":", 1)[0].strip()
        else:
            url = _FOR_URL.search(message)
            if url is not None:
                route = _route_of(url.group(1))
            elif self.started:
                route = self.started[-1]
        status = _status(message)
        if route is None:
            return
        if status in (401, 403) and route not in self.pages:
            self.closed[route] = status
            ctx.events.emit(
                "log", level="info", message=f"wparc: {route} is not public (HTTP {status})"
            )
        else:
            self.failed[route] = mask_url(message)[:300]
            ctx.events.warning(f"wparc: {route}: {mask_url(message)[:300]}")


def _route_of(url: str) -> str | None:
    path = urlsplit(url).path
    marker = "/wp-json"
    if marker not in path:
        return None
    return path.split(marker, 1)[1] or "/"


def _status(text: str) -> int | None:
    match = _STATUS.search(text)
    if match is None:
        return None
    return int(match.group(1) or match.group(2))


async def find_endless(
    ctx: JobContext, wparc: Wparc, site: Site, routes: RouteLog, page_size: int
) -> None:
    """Raise when wparc reads a route that never ends; runs beside ``wparc dump``.

    A route without a page count is asked for two pages: the same list twice means that it
    ignores ``page``, so the empty page wparc waits for never comes. A route whose answers
    cannot be compared is stopped after :data:`MAX_UNCOUNTED_PAGES` pages.
    """
    while True:
        route, page = await routes.uncounted.get()
        if page < MAX_UNCOUNTED_PAGES and not await _ignores_pages(ctx, site, route, page_size):
            continue
        reason = (
            f"gave {page} pages and does not say how many it has"
            if page >= MAX_UNCOUNTED_PAGES
            else "gives the same list for every page"
        )
        raise ToolMissing(  # a person has to install a newer version
            f"wparc {wparc.version} cannot finish {site.origin}: the route {route} {reason}, "
            "and this version of wparc would read it forever. Update wparc to 1.0.10 or later "
            "(maruvan tools update wparc) and run the project again",
            tool="wparc",
        )


async def _ignores_pages(ctx: JobContext, site: Site, route: str, page_size: int) -> bool:
    lists = []
    interval = request_interval(ctx.network)
    for page in (1, 2):
        query = f"page={page}&order=asc&orderby=id&per_page={page_size}"  # as wparc asks
        await ctx.pace(site.api_root, interval)
        try:
            answer = await ctx.http.fetch(f"{site.api_root}{route.lstrip('/')}?{query}")
            lists.append(answer.json() if answer.status == 200 else None)
        except (MaruvanError, ValueError):
            return False
    return isinstance(lists[0], list) and bool(lists[0]) and lists[0] == lists[1]


def failure(
    result: ToolResult, site: Site, step: str, *, login: bool = False, proxied: bool = False
) -> MaruvanError:
    """A clear error for a failed ``ping`` or ``dump``: wparc exits 1 for everything."""
    text = "\n".join(result.tail)
    last = next((line for line in reversed(result.tail) if line.strip()), "")
    status = _status(text)
    where = f"{site.api_root}"
    if status == 451:
        return refusal(where, status, proxied=proxied)
    if status == 403 and not login:
        # WordPress answers 401 to a visitor without rights: a 403 comes from a security
        # plugin or from the network protection of the site (FR-JOB-15)
        return Blocked(
            f"the REST API of {site.origin} refuses requests (HTTP 403): a security plugin "
            "closes it, or the site blocks this network or country; the web copy "
            f"(web.site.http) may still work, or {proxy_hint(proxied)}"
        )
    if status in (401, 403):
        return AccessDenied(
            f"the REST API of {site.origin} is closed (HTTP {status}): a security plugin or "
            "the site settings forbid it; the web copy (web.site.http) may still work"
        )
    if status in (404, 410):
        return Unavailable(
            f"no WordPress REST API at {where} (HTTP {status}): it is disabled, or WordPress "
            "does not live at the site root"
        )
    if status == 429:
        return Blocked(f"{site.origin} limits requests (HTTP 429); try again later")
    if "Invalid domain" in text:
        return UsageError(f"wparc does not accept the domain {site.host}: {last}")
    if "SSL verification failed" in text:
        return MaruvanError(
            f"the TLS certificate of {site.origin} cannot be verified; if the site uses its "
            "own CA, set network.ca_bundle; see " + result.log
        )
    error = result.error()
    if error is not None:
        return error
    return MaruvanError(f"wparc {step} failed: {last}; see {result.log}")


__all__ = [
    "ENDS_REPEATS",
    "GETFILES_WORKERS",
    "MAX_UNCOUNTED_PAGES",
    "NEWER",
    "USER_AGENT",
    "RouteLog",
    "Site",
    "Wparc",
    "compact_password",
    "failure",
    "find_endless",
    "netrc_file",
    "request_interval",
]
