"""Detection: from a link to resource candidates and strategy assessments (spec section 6)."""

from __future__ import annotations

import asyncio
import math
import re
import ssl
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import parse_qsl, urldefrag, urlencode, urlsplit, urlunsplit

from . import USER_AGENT
from .errors import UsageError
from .events import utc_now
from .http import (
    Fetched,
    Head,
    HttpSession,
    certificate_problem,
    connection_broke,
    retry_after,
)
from .ids import new_id
from .netconfig import extra_headers, host_overrides, local_address, per_host_rps, request_timeout
from .plugin_api import Detector, ResourceCandidate, Strategy, Text, localized, points_of
from .registry import discover_detectors, discover_strategies
from .routes import at_route, route_of

TRACKING_PARAMS = frozenset({"fbclid", "gclid", "yclid", "_openstat", "mc_cid", "mc_eid"})
MAX_PROBE_REQUESTS = 20
PROBE_DEADLINE_S = 15.0
PROBE_BURST = 4
"""Requests to a host that go at once before ``per_host_rps`` paces them (FR-DET-17)."""
PROBE_RETRY_WAIT = 2.0
"""The longest wait of detection before asking again after HTTP 429 or 503."""
TRANSFER_RATE = 5_000_000
"""Bytes per second assumed for the time of an assessment (FR-STR-16): detection does not
measure the connection, and without a guess a big file would seem to take a second."""
PLATFORM_MATCH = 1.0
"""A static score that says the URL belongs to a platform (t.me, disk.yandex.ru, …)."""
_TELEGRAM_HANDLE = re.compile(r"^@([A-Za-z][A-Za-z0-9_]{3,31})$")
_BARE_DOMAIN = re.compile(r"^[^\s/:@]+\.[^\s/:@]{2,}(:\d+)?(/.*)?$")
DEFAULT_PORTS = {"http": 80, "https": 443, "ftp": 21}
"""Schemes of links Maruvan accepts, with their default ports."""
WEB_SCHEMES = frozenset({"http", "https"})


class ProbeBudgetExceeded(Exception):
    pass


class HostBusy(ProbeBudgetExceeded):
    """The host asked to wait (429 or 503 with ``Retry-After``) past the time of detection."""


def normalize_url(value: str) -> str:
    """Normalize user input to an absolute URL (FR-DET-01).

    An anchor such as ``#team`` is dropped. A route such as ``#/about`` names another page and
    stays (:mod:`.routes`): who sends a request takes the address without it.
    """
    raw = value.strip()
    handle = _TELEGRAM_HANDLE.match(raw)
    if handle:
        return f"https://t.me/{handle.group(1)}"
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw):
        if not _BARE_DOMAIN.match(raw):
            raise ValueError(f"not a link: {value!r}")
        raw = "https://" + raw
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise ValueError(f"unsupported scheme: {parts.scheme}")
    host = (parts.hostname or "").rstrip(".")
    if not host:
        raise ValueError(f"no host in {value!r}")
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError(f"invalid host in {value!r}") from exc
    netloc = host
    if parts.port and parts.port != DEFAULT_PORTS[scheme]:
        netloc += f":{parts.port}"
    if parts.username:
        raise ValueError("links with credentials are not accepted")
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not (k.lower().startswith("utm_") or k.lower() in TRACKING_PARAMS)
    ]
    path = parts.path or "/"
    if scheme not in WEB_SCHEMES:
        # an FTP path is a file name: a query or a fragment is part of nothing
        return urlunsplit((scheme, netloc, path, "", ""))
    return urlunsplit((scheme, netloc, path, urlencode(query, doseq=True), route_of(raw)))


class HostPacer:
    """Turns of detection requests to each host (FR-DET-17, FR-NET-05).

    A token bucket: ``burst`` requests go at once, then ``rps`` a second. A host that
    answered 429 or 503 with ``Retry-After`` gets no request before that time. One pacer
    serves all the links of a detection, so a list of links of one site keeps the rate.
    """

    def __init__(self, rps: float, burst: int = PROBE_BURST) -> None:
        self.interval = 1.0 / rps
        self.tolerance = (max(burst, 1) - 1) * self.interval
        self._due: dict[str, float] = {}
        self._not_before: dict[str, float] = {}

    def reserve(self, host: str, deadline: float) -> float | None:
        """Book a request: seconds to wait for it, or ``None`` past the deadline."""
        now = time.monotonic()
        due = max(self._due.get(host, now), now)
        at = max(now, due - self.tolerance, self._not_before.get(host, now))
        if at > deadline:
            return None
        self._due[host] = max(due, at) + self.interval
        return at - now

    def hold(self, host: str, seconds: float) -> None:
        """No request to ``host`` for ``seconds``: it asked so with ``Retry-After``."""
        until = time.monotonic() + seconds
        self._not_before[host] = max(self._not_before.get(host, until), until)

    def busy_until(self, host: str) -> float:
        """The time before which ``host`` asked for no request; 0 if it did not."""
        return self._not_before.get(host, 0.0)


def _host(url: str) -> str:
    return urlsplit(url).netloc.lower()


@dataclass
class ProbeContext:
    """Shared state of one detection: HTTP with a request budget and a response cache.

    Requests wait for their turn at the host (``pacer``) as long as the time of the
    detection allows; a request that would come later is not sent (FR-DET-17).
    """

    http: HttpSession
    max_requests: int = MAX_PROBE_REQUESTS
    deadline: float = field(default_factory=lambda: time.monotonic() + PROBE_DEADLINE_S)
    requests: int = 0
    pacer: HostPacer | None = None
    route: str = ""
    """What the link has after the ``#`` when that is the address of a page (:mod:`.routes`).
    Detectors get the link without it, because only a browser can open such a page."""
    _cache: dict[str, Fetched | BaseException] = field(default_factory=dict)

    async def _turn(self, url: str) -> None:
        """Wait for the turn of a request; raise when the budget does not allow it."""
        if self.requests >= self.max_requests or time.monotonic() > self.deadline:
            raise ProbeBudgetExceeded(f"probe budget exhausted before {url}")
        if self.pacer is not None:
            host = _host(url)
            if self.pacer.busy_until(host) > self.deadline:
                raise HostBusy(f"{host} asked to wait; not asked again for {url}")
            wait = self.pacer.reserve(host, self.deadline)
            if wait is None:
                raise ProbeBudgetExceeded(f"no turn at {host} in time for {url}")
            if wait > 0:
                await asyncio.sleep(wait)
        self.requests += 1

    def _slow_down(self, url: str, status: int, headers: Mapping[str, str]) -> None:
        if self.pacer is not None and status in (429, 503):
            seconds = retry_after(headers)
            if seconds:
                self.pacer.hold(_host(url), seconds)

    async def get(self, url: str, *, max_bytes: int = 2_000_000) -> Fetched:
        """GET with caching; raises the original error again on repeated calls."""
        cached = self._cache.get(url)
        if isinstance(cached, BaseException):
            raise cached
        if cached is not None:
            return cached
        await self._turn(url)
        # a slow site may take its time for the first answer, without which nothing is known;
        # what is asked after that only adds to it, and ends with the time of the detection
        ends = None if self.requests == 1 else max(self.deadline - time.monotonic(), 0.0)
        try:
            async with asyncio.timeout(ends):
                response = await self.http.fetch(url, max_bytes=max_bytes)
        except Exception as exc:
            self._cache[url] = exc
            raise
        self._cache[url] = response
        # the address it led to answers the same: no second request for it (FR-DET-18)
        self._cache.setdefault(response.url, response)
        self._slow_down(response.url, response.status, response.headers)
        return response

    async def head(self, url: str) -> Head | None:
        """HEAD with identity encoding, so Content-Length is the size of the resource."""
        try:
            await self._turn(url)
            head = await self.http.head(url)
        except Exception:
            return None
        self._slow_down(head.url, head.status, head.headers)
        return head

    async def try_get(self, url: str, *, max_bytes: int = 2_000_000) -> Fetched | None:
        try:
            return await self.get(url, max_bytes=max_bytes)
        except Exception:
            return None


def strategy_applies(strategy_type: str, candidate_type: str) -> bool:
    """A strategy for ``website`` also applies to ``website.wordpress``."""
    return candidate_type == strategy_type or candidate_type.startswith(strategy_type + ".")


class _Sessions:
    """HTTP sessions of detection: the usual one, and one without the certificate check.

    The second is made only when needed: when the caller allows going on without the check
    and a site fails it (FR-NET-03). Both use the ``network`` settings of the capture: its
    proxy, User-Agent, CA bundle, headers, addresses and per-host rate (FR-DET-17).
    """

    def __init__(
        self,
        http: HttpSession | None,
        unverified: HttpSession | None,
        network: Mapping[str, Any] | None = None,
    ) -> None:
        self._own: list[HttpSession] = []
        self.network: Mapping[str, Any] = network or {}
        # settings are checked first: a wrong one is a usage error before any request
        self._settings: dict[str, Any] = {
            "user_agent": self.network.get("user_agent") or USER_AGENT,
            "proxy": self.network.get("proxy") or None,
            "headers": extra_headers(self.network),
            "host_overrides": host_overrides(self.network),
            "local_address": local_address(self.network),
        }
        self.pacer = HostPacer(per_host_rps(self.network))
        self.verified = http or self._make(verify=self.network.get("ca_bundle") or True)
        self._unverified = unverified

    def _make(self, *, verify: bool | str) -> HttpSession:
        session = HttpSession(
            **self._settings,
            retries=1,
            backoff=0.5,
            verify=verify,
            timeout=request_timeout(self.network),
            max_retry_wait=PROBE_RETRY_WAIT,
        )
        self._own.append(session)
        return session

    @property
    def unverified(self) -> HttpSession:
        if self._unverified is None:
            self._unverified = self._make(verify=False)
        return self._unverified

    async def aclose(self) -> None:
        for session in self._own:
            await session.aclose()


async def detect(
    value: str,
    *,
    detectors: Sequence[type[Detector]] | None = None,
    strategies: Mapping[str, type[Strategy]] | None = None,
    http: HttpSession | None = None,
    tls_verify: bool = True,
    unverified_http: HttpSession | None = None,
    network: Mapping[str, Any] | None = None,
    language: str = "en",
) -> dict[str, Any]:
    """Recognize one link. Returns a document of the ``detection`` schema.

    With ``tls_verify=False`` a site whose certificate fails the check (expired,
    self-signed, issued for another name) is detected again without the check, with
    ``unverified_http`` or a session of its own; the result then has ``tls_verify: false``,
    and a project drafted from it turns the check off (FR-NET-03). A site with a valid
    certificate is checked as usual.

    ``network`` is the ``network`` section of a project, or ``{"proxy": URL}``: detection
    goes through its proxy with its User-Agent and per-host rate, as the capture would; the
    result then has ``proxy: configured`` (FR-DET-17).

    ``language`` (``en`` or ``ru``) is the language of the pros, cons and warnings of the
    strategies (FR-STR-15).
    """
    documents = await detect_in(
        value,
        (language,),
        detectors=detectors,
        strategies=strategies,
        http=http,
        tls_verify=tls_verify,
        unverified_http=unverified_http,
        network=network,
    )
    return documents[language]


async def detect_in(
    value: str,
    languages: Sequence[str],
    *,
    detectors: Sequence[type[Detector]] | None = None,
    strategies: Mapping[str, type[Strategy]] | None = None,
    http: HttpSession | None = None,
    tls_verify: bool = True,
    unverified_http: HttpSession | None = None,
    network: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Recognize one link once, with a document for each language (FR-UI-06): they differ
    only in the texts of the strategies. The other arguments are those of :func:`detect`."""
    sessions = _Sessions(http, unverified_http, network)
    try:
        return await _detect(
            value,
            detectors=detectors,
            strategies=strategies,
            sessions=sessions,
            tls_verify=tls_verify,
            languages=languages,
        )
    finally:
        await sessions.aclose()


async def _detect(
    value: str,
    *,
    detectors: Sequence[type[Detector]] | None,
    strategies: Mapping[str, type[Strategy]] | None,
    sessions: _Sessions,
    tls_verify: bool,
    languages: Sequence[str],
) -> dict[str, dict[str, Any]]:
    detector_classes = list(detectors) if detectors is not None else discover_detectors()
    strategy_classes = (
        dict(strategies)
        if strategies is not None
        else {e.strategy.id: e.strategy for e in discover_strategies()}
    )
    normalized = normalize_url(value)
    address, route = urldefrag(normalized)[0], route_of(normalized)
    ctx = ProbeContext(sessions.verified, pacer=sessions.pacer)
    web = urlsplit(normalized).scheme in WEB_SCHEMES
    tls: dict[str, Any] = {}
    if web:
        availability, final_url, problem, lost = await _availability(ctx, address)
        if problem:
            tls["tls_problem"] = problem
        if problem and not tls_verify:
            # the user allowed it: probe again without the check. The requests count on, so
            # the site gets no more of them; the time starts again, as a slow handshake may
            # have used it up (FR-DET-03)
            ctx = ProbeContext(sessions.unverified, requests=ctx.requests, pacer=sessions.pacer)
            availability, final_url, _, lost = await _availability(ctx, address)
            tls["tls_verify"] = False
        if lost:
            tls["connection_lost"] = True
    else:
        # other protocols (FTP) are probed by their own detectors, not over HTTP
        availability, final_url = "available", None
    target = _redirect_target(address, final_url)
    if final_url:
        # a browser keeps the route through a redirect that has no # itself
        shown = route_of(final_url) if urldefrag(final_url)[1] else route
        final_url, route = at_route(final_url, shown), shown if route else ""
    ctx.route = route
    matched = _match(detector_classes, address, target)
    specific = [m for m in matched if m[1] > 0 and not m[0].generic]
    generic = [m for m in matched if m[1] > 0 and m[0].generic and web]
    candidates: list[ResourceCandidate] = []
    exclusive = False
    for cls, score, url in sorted(specific, key=lambda item: (-item[1], -item[0].priority)):
        found = await _safe_probe(cls, url, ctx)
        if url != address:
            for candidate in found:
                candidate.evidence.append(f"the link leads to {url}")
        candidates.extend(found)
        # a score of 1.0 means the URL belongs to a platform (t.me, disk.yandex.ru, …):
        # generic page and site candidates would be misleading there
        exclusive = exclusive or (score >= PLATFORM_MATCH and bool(found))
    has_site = any(c.scope == "site" for c in candidates)
    for cls, _, url in [] if exclusive else generic:
        for candidate in await _safe_probe(cls, url, ctx):
            if candidate.scope == "site" and has_site:
                continue
            candidates.append(candidate)

    if not web and not candidates:
        availability = "unreachable"
    candidates = _merge(candidates)
    # a link with a route names a page, also when a redirect drops the route
    links = [target or address] if route_of(normalized) else [address, target or address]
    deep = bool(route) or not _is_site(links, candidates)
    one = ("page", "post", "file")
    candidates.sort(
        key=lambda c: ((c.scope not in one) if deep else c.scope == "page", -c.confidence)
    )
    facts = {
        "input": value,
        "normalized_url": normalized,
        "final_url": final_url,
        "detected_at": utc_now(),
        "availability": availability,
        **tls,
        **({"proxy": "configured"} if sessions.network.get("proxy") else {}),
    }
    rps = per_host_rps(sessions.network)
    return {
        language: {
            **facts,
            "language": language,
            "candidates": [_candidate_doc(c, strategy_classes, language, rps) for c in candidates],
        }
        for language in languages
    }


def _is_site(links: Sequence[str], candidates: Sequence[ResourceCandidate]) -> bool:
    """Whether the link, as given or where it leads, is that of a whole site, not of a page in it.

    The home page of a site is, also when it leads to a page below (``/`` to ``/en/``), and so is
    the address that a detector of a platform gives its site: WordPress in ``/blog/``, a wiki in
    ``/wiki/``. A short link is what it leads to.
    """
    if any(urlsplit(url).path in ("", "/") for url in links):
        return True
    # Confluence keeps the address of a page, which names the space, and its own one apart
    sites = {
        str(c.attributes.get("base_url") or c.canonical_url).rstrip("/")
        for c in candidates
        if c.scope == "site" and c.platform
    }
    return any(url.rstrip("/") in sites for url in links)


def _redirect_target(address: str, final_url: str | None) -> str | None:
    """Where the link leads after redirects, if that is another address (FR-DET-18)."""
    if not final_url:
        return None
    try:
        target = urldefrag(normalize_url(final_url))[0]
    except ValueError:
        return None
    return target if target != address else None


def _match(
    detectors: Sequence[type[Detector]], url: str, target: str | None
) -> list[tuple[type[Detector], float, str]]:
    """Score of each detector and the address it probes (FR-DET-02, FR-DET-18).

    The static rules see the link and, after redirects, the address it leads to: a short
    link to t.me is a Telegram link, probed at t.me. Only a platform match counts there:
    a link that leads to a sign-in page is still the link of its platform.
    """
    matched = []
    for cls in detectors:
        detector = cls()
        score, probed = detector.match_url(url), url
        if target is not None:
            again = detector.match_url(target)
            if again >= PLATFORM_MATCH and again > score:
                score, probed = again, target
        matched.append((cls, score, probed))
    return matched


def detect_sync(value: str, **kwargs: Any) -> dict[str, Any]:
    return asyncio.run(detect(value, **kwargs))


class NotALink(UsageError):
    """A line of a list that is no link."""


DETECT_CONCURRENCY = 8
DETECT_PER_HOST = 2


async def detect_many(
    values: Sequence[str],
    *,
    concurrency: int = DETECT_CONCURRENCY,
    per_host: int = DETECT_PER_HOST,
    detectors: Sequence[type[Detector]] | None = None,
    strategies: Mapping[str, type[Strategy]] | None = None,
    http: HttpSession | None = None,
    tls_verify: bool = True,
    unverified_http: HttpSession | None = None,
    network: Mapping[str, Any] | None = None,
    language: str = "en",
) -> list[dict[str, Any]]:
    """Recognize a list of links in parallel, at most ``per_host`` at a time per host.

    The result keeps the order of ``values``. A link that cannot be recognized gives
    ``{"input": ..., "error": ...}`` instead of a detection document (FR-DET-11).
    ``tls_verify``, ``network`` and ``language`` work as in :func:`detect`, for each link;
    the per-host rate is shared by all the links (FR-DET-17).
    """
    found: dict[int, dict[str, Any]] = {}

    def done(place: int, result: dict[str, dict[str, Any]] | Exception) -> None:
        if isinstance(result, NotALink):
            found[place] = {"input": values[place], "error": str(result)}
        elif isinstance(result, Exception):
            error = f"{type(result).__name__}: {result}"
            found[place] = {"input": values[place], "error": error}
        else:
            found[place] = result[language]

    await detect_each(
        values,
        (language,),
        done,
        concurrency=concurrency,
        per_host=per_host,
        detectors=detectors,
        strategies=strategies,
        http=http,
        tls_verify=tls_verify,
        unverified_http=unverified_http,
        network=network,
    )
    return [found[place] for place in range(len(values))]


async def detect_each(
    values: Sequence[str],
    languages: Sequence[str],
    done: Callable[[int, dict[str, dict[str, Any]] | Exception], None],
    *,
    concurrency: int = DETECT_CONCURRENCY,
    per_host: int = DETECT_PER_HOST,
    detectors: Sequence[type[Detector]] | None = None,
    strategies: Mapping[str, type[Strategy]] | None = None,
    http: HttpSession | None = None,
    tls_verify: bool = True,
    unverified_http: HttpSession | None = None,
    network: Mapping[str, Any] | None = None,
) -> None:
    """Recognize a list of links as :func:`detect_many` does, and call ``done`` for each of them
    as soon as it is ready: with its place in ``values`` and its documents by language, or with
    what went wrong (:class:`NotALink` for what is none)."""
    if concurrency < 1 or per_host < 1:
        raise ValueError("concurrency and per_host must be at least 1")
    detector_classes = list(detectors) if detectors is not None else discover_detectors()
    strategy_classes = (
        dict(strategies)
        if strategies is not None
        else {e.strategy.id: e.strategy for e in discover_strategies()}
    )
    sessions = _Sessions(http, unverified_http, network)
    limit = asyncio.Semaphore(concurrency)
    hosts: dict[str, asyncio.Semaphore] = {}

    async def one(value: str) -> dict[str, dict[str, Any]] | Exception:
        try:
            host = urlsplit(normalize_url(value)).netloc
        except ValueError as exc:
            return NotALink(str(exc))
        host_limit = hosts.setdefault(host, asyncio.Semaphore(per_host))
        async with host_limit, limit:
            try:
                return await _detect(
                    value,
                    detectors=detector_classes,
                    strategies=strategy_classes,
                    sessions=sessions,
                    tls_verify=tls_verify,
                    languages=languages,
                )
            except Exception as exc:  # one link must not stop the list
                return exc

    async def tell(place: int, value: str) -> None:
        done(place, await one(value))

    try:
        await asyncio.gather(*(tell(place, value) for place, value in enumerate(values)))
    finally:
        await sessions.aclose()


def detect_many_sync(values: Sequence[str], **kwargs: Any) -> list[dict[str, Any]]:
    return asyncio.run(detect_many(values, **kwargs))


async def _availability(ctx: ProbeContext, url: str) -> tuple[str, str | None, str | None, bool]:
    """Availability, the final URL, why the certificate failed the check if it did, and
    whether the site dropped the connection, also when it was asked again (FR-DET-08)."""
    try:
        response = await ctx.get(url)
    except HostBusy:
        return "blocked", None, None, False  # it answered 429 or 503 to an earlier link
    except ProbeBudgetExceeded:
        return "available", None, None, False
    except Exception as exc:  # the HTTP layer wraps transport errors (Unreachable)
        problem = certificate_problem(exc)
        if problem is None and connection_broke(exc):
            return "unreachable", None, None, True
        if problem is not None or _tls_failure(exc):
            return "tls_error", None, problem, False
        return "unreachable", None, None, False
    if response.status in (404,):
        return "not_found", response.url, None, False
    if response.status == 410:
        return "gone", response.url, None, False
    # 402: some bot checks answer so; 429: rate limited
    if response.status in (401, 402, 403, 429, 451):
        return "blocked", response.url, None, False
    if response.status >= 500:
        return "unreachable", response.url, None, False
    if is_bot_check(response.text):
        return "blocked", response.url, None, False
    if response.redirects:
        return "redirected", response.url, None, False
    return "available", response.url, None, False


def is_bot_check(text: str) -> bool:
    """The page is the check of Anubis, which answers 200 in place of the site and lets a browser
    through. Its text says nothing about the site, and a capture would save only that."""
    return 'id="anubis_challenge"' in text


AVAILABILITY_HINTS = {
    "not_found": "the address answers 404: the page does not exist",
    "gone": "the address answers 410: the resource was deleted",
    "blocked": (
        "the site refuses access (HTTP 401, 403, 429 or 451, or a page that checks for bots): "
        "a login, a bot check or a rate limit"
    ),
    "unreachable": "the server cannot be reached or answers with a server error (HTTP 5xx)",
    "tls_error": (
        "the TLS connection failed: the certificate is not trusted or the handshake broke; "
        "for a private CA set network.ca_bundle in the project"
    ),
}
"""Explanations of availability values for people (FR-DET-08)."""
CONNECTION_LOST_HINT = (
    "the connection broke off before the site answered, twice in a row: this is often "
    "temporary, so try again"
)
"""What to say about ``connection_lost`` in place of the hint of ``unreachable`` (FR-DET-08)."""
TLS_VERIFY_HINT = (
    "to save the site anyway, detect it again with --no-tls-verify: its project then turns "
    "the certificate check off (network.tls_verify: false, recorded in the manifest)"
)
"""What to do about a certificate that failed the check (FR-DET-08, FR-NET-03)."""
PROXY_HINT = (
    "if the site blocks your network, try again through a proxy: maruvan detect --proxy URL; "
    "a project made with project new --proxy URL keeps it in network.proxy"
)
PROXY_FAILED_HINT = (
    "detection went through the proxy: the site may refuse the proxy too, or the proxy "
    "fails; try another one"
)


def _tls_failure(exc: BaseException) -> bool:
    """TLS failed. The messages of Maruvan name the URL, so only the mark of OpenSSL counts in
    a text: ``ssl.example.org`` that does not resolve is not a TLS error."""
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        # a handshake that waits for the other side raises these two: not failures
        waits = isinstance(current, ssl.SSLWantReadError | ssl.SSLWantWriteError)
        if (isinstance(current, ssl.SSLError) and not waits) or "[ssl:" in str(current).lower():
            return True
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        pending.extend(e for e in (current.__cause__, current.__context__) if e is not None)
    return False


async def _safe_probe(cls: type[Detector], url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
    try:
        return await cls().probe(url, ctx)
    except ProbeBudgetExceeded:
        return []
    except Exception:  # one detector must not break detection
        return []


def _merge(candidates: list[ResourceCandidate]) -> list[ResourceCandidate]:
    """One candidate per resource, type and scope (FR-DET-19).

    The same candidate from several detectors keeps the highest confidence and the
    evidence of all of them; what only one of them found (title, estimate, attributes)
    is kept too.
    """
    merged: dict[tuple[str, str, str], ResourceCandidate] = {}
    for candidate in candidates:
        key = (candidate.resource_type, candidate.scope, candidate.canonical_url)
        kept = merged.get(key)
        if kept is None:
            merged[key] = candidate
        elif candidate.confidence > kept.confidence:
            merged[key] = _combine(candidate, kept)
        else:
            merged[key] = _combine(kept, candidate)
    return list(merged.values())


def _combine(main: ResourceCandidate, other: ResourceCandidate) -> ResourceCandidate:
    """``main`` with the evidence of ``other`` and what only ``other`` knows."""
    estimate = dict(main.estimate)
    for key, value in other.estimate.items():
        if estimate.get(key) is None:
            estimate[key] = value
    return main.model_copy(
        update={
            "evidence": list(dict.fromkeys([*main.evidence, *other.evidence])),
            "title": main.title or other.title,
            "platform": main.platform or other.platform,
            "access": {**other.access, **main.access},
            "estimate": estimate,
            "attributes": {**other.attributes, **main.attributes},
        }
    )


def page_candidate(
    url: str, title: str | None, language: str, attributes: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The page at an address as a candidate of its own, with the strategies that apply: for
    an address where detection found only the site or the post around it."""
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    candidate = make_candidate(
        "web.page",
        "page",
        url,
        confidence=0.5,
        title=title,
        evidence=["the page at this address"],
        access={"level": "public"},
        attributes=attributes,
    )
    return _candidate_doc(candidate, strategies, language, per_host_rps({}))


SECTION_STRATEGIES = ("web.site.http", "web.site.browser", "web.site.browsertrix")
"""The crawls that can stay in a part of a site; the other strategies save a page or all of it."""


def section_candidate(
    url: str, title: str | None, language: str, attributes: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The section of a website at an address (FR-CRW-22)."""
    strategies = {
        entry.strategy.id: entry.strategy
        for entry in discover_strategies()
        if entry.strategy.id in SECTION_STRATEGIES
    }
    candidate = make_candidate(
        "website",
        "site",
        url,
        confidence=0.5,
        title=title,
        evidence=["the section of the site at this address"],
        access={"level": "public"},
        attributes=attributes,
    )
    return _candidate_doc(candidate, strategies, language, per_host_rps({}))


def _candidate_doc(
    candidate: ResourceCandidate,
    strategies: Mapping[str, type[Strategy]],
    language: str,
    rps: float,
) -> dict[str, Any]:
    """A candidate with the strategies that apply, the best one first and recommended
    (FR-STR-04)."""
    assessments = []
    for strategy_id, cls in sorted(strategies.items()):
        if not any(strategy_applies(t, candidate.resource_type) for t in cls.resource_types):
            continue
        result = cls().assess(candidate)
        if not result.applicable:
            continue
        doc: dict[str, Any] = {
            "strategy_id": strategy_id,
            "recommended": False,
            "score": result.score,
            "applicable": True,
            "pros": _points(cls, "pros", result.pros, language),
            "cons": _points(cls, "cons", result.cons, language),
            "warnings": [localized(text, language) for text in result.warnings],
            "requires": result.requires,
        }
        if result.rating is not None:
            doc["rating"] = result.rating.model_dump()
        if result.estimate:
            doc["estimate"] = _with_duration(result.estimate, rps)
        assessments.append(doc)
    assessments.sort(key=lambda a: (-a["score"], a["strategy_id"]))
    if assessments:
        assessments[0]["recommended"] = True
    if not candidate.candidate_id:
        candidate.candidate_id = new_id("cnd")
    return {
        "candidate_id": candidate.candidate_id,
        "resource_type": candidate.resource_type,
        "scope": candidate.scope,
        "canonical_url": candidate.canonical_url,
        "platform": candidate.platform,
        "title": candidate.title,
        "confidence": candidate.confidence,
        "evidence": candidate.evidence,
        "access": candidate.access,
        "estimate": candidate.estimate,
        "attributes": candidate.attributes,
        "strategies": assessments,
    }


def _points(
    cls: type[Strategy], name: Literal["pros", "cons"], own: Sequence[Text], language: str
) -> list[str]:
    """The pros or cons of a strategy, then those of the candidate, in one language."""
    always = points_of(cls, name)
    texts = always.get(language)
    if not texts and always.get("en"):
        texts = [localized({"en": text}, language) for text in always["en"]]
    texts = texts or next(iter(always.values()), [])
    return list(dict.fromkeys([*texts, *(localized(text, language) for text in own)]))


def _with_duration(estimate: dict[str, Any], rps: float) -> dict[str, Any]:
    """Add ``duration_s`` when the strategy gave none (FR-STR-16): the requests at the
    per-host rate and the known bytes at :data:`TRANSFER_RATE`."""
    requests = estimate.get("requests")
    if "duration_s" in estimate or not isinstance(requests, int) or isinstance(requests, bool):
        return estimate
    size = estimate.get("bytes")
    transfer = size / TRANSFER_RATE if isinstance(size, int) else 0.0
    return {**estimate, "duration_s": math.ceil(requests / rps + transfer)}


def make_candidate(
    resource_type: str,
    scope: str,
    url: str,
    *,
    confidence: float,
    title: str | None = None,
    platform: str | None = None,
    evidence: list[str] | None = None,
    access: dict[str, Any] | None = None,
    estimate: dict[str, Any] | None = None,
    attributes: dict[str, Any] | None = None,
) -> ResourceCandidate:
    """Helper for detectors."""
    return ResourceCandidate(
        candidate_id=new_id("cnd"),
        resource_type=resource_type,
        scope=scope,
        canonical_url=url,
        confidence=confidence,
        title=title,
        platform=platform,
        evidence=evidence or [],
        access=access or {},
        estimate=estimate or {},
        attributes=attributes or {},
    )
