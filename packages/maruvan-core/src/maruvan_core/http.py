"""HTTP fetching with WARC recording of every exchange, including redirects."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import re
import socket
import ssl
import tempfile
import time
import urllib.request
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field
from http.cookiejar import CookieJar, DefaultCookiePolicy, LWPCookieJar
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import certifi
import httpcore
import httpx

from .addresses import is_internal
from .bandwidth import Bandwidth, shared
from .cookies import LoginCookieJar, StoredCookie
from .credentials import ClientCertificate, CookieLogin
from .diskspace import DiskGuard
from .encoding import decode, header_charset, html_encoding
from .errors import (
    AccessDenied,
    Blocked,
    BrokenOff,
    ConnectionLost,
    InternalAddress,
    MaruvanError,
    Unavailable,
    Unreachable,
    UsageError,
)
from .events import Emitter
from .hosts import ascii_host, host_allowed
from .warc import MASKED_HEADERS, WarcRecorder, mask_headers, mask_url, response_header_fields
from .writing import Writes, write_all

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_REDIRECTS = 10
DEFAULT_TIMEOUTS = {"connect": "10s", "read": "30s", "response": "30m"}
"""``network.timeouts`` defaults (FR-NET-09): ``response`` limits one crawl response."""
MAX_RETRY_AFTER = 600.0
ANY_IPV4 = "0.0.0.0"
"""The local address that makes a connection an IPv4 one."""
CHUNK = 64 * 1024
PART_STATE_VERSION = 1
_CONTENT_RANGE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)
_HTML_TYPES = ("text/html", "application/xhtml+xml")


@dataclass
class Exchange:
    """A completed GET with its body saved to a temporary file (not yet recorded)."""

    url: str
    status: int
    reason: str
    http_version: str
    request_headers: list[tuple[str, str]]
    response_headers: list[tuple[str, str]]
    body_path: Path
    size: int
    sha256: str
    sha1: str
    redirects: list[str] = field(default_factory=list)
    ip: str | None = None
    """Address of the server; ``None`` behind a proxy (WARC-IP-Address, FR-REC-01)."""
    parts: list[dict[str, Any]] = field(default_factory=list)
    """Responses a body continued with ``Range`` was joined from (AC-11), in byte order:
    ``offset``, ``length``, ``status`` and ``metadata``, the id of the WARC metadata
    record of that response. Empty when the body came in one response: then the status
    and headers above are of that response and nothing of it is recorded yet."""

    def header(self, name: str) -> str | None:
        lower = name.lower()
        for key, value in self.response_headers:
            if key.lower() == lower:
                return value
        return None


@dataclass
class Captured(Exchange):
    """A crawl response: any status, possibly truncated.

    ``truncated`` is the WARC-Truncated reason (``length`` or ``time``). ``rejected``
    is set when the ``check`` of :meth:`HttpSession.capture` refused the response by its
    headers: the body was not read.
    """

    truncated: str | None = None
    rejected: str | None = None
    method: str = "GET"
    request_body: bytes | None = None
    """Body of a POST (API calls such as GraphQL or JSON-RPC), recorded in the WARC request."""
    date: str | None = None
    """When the answer came, for one that is recorded much later; ``None``: now."""

    @property
    def is_stream(self) -> bool:
        """An endless response: audio or video without a length, or an Icecast stream."""
        if self.header("content-length") is not None:
            return False
        if any(name.lower().startswith("icy-") for name, _ in self.response_headers):
            return True
        return self.mime.startswith(("audio/", "video/"))

    @property
    def mime(self) -> str:
        value = self.header("content-type") or ""
        return value.split(";", 1)[0].strip().lower()

    @property
    def location(self) -> str | None:
        value = self.header("location")
        try:
            return urljoin(self.url, value) if value else None
        except ValueError:
            return None  # not an address, such as http://[::1/x


@dataclass
class Fetched:
    """A bounded GET response used by detection."""

    url: str
    status: int
    headers: httpx.Headers
    body: bytes
    redirects: list[str]

    @property
    def text(self) -> str:
        """The body decoded: HTML by the encoding sniffing of browsers, the rest by header."""
        content_type = self.headers.get("content-type", "")
        if any(kind in content_type.lower() for kind in _HTML_TYPES):
            encoding = html_encoding(self.body, content_type)
        else:
            encoding = header_charset(content_type) or "utf-8"
        return decode(self.body, encoding)

    def json(self) -> object:
        return json.loads(self.body.decode("utf-8", errors="replace"))


@dataclass
class Head:
    url: str
    status: int
    headers: dict[str, str]
    redirects: list[str]


class HttpSession:
    """Shared HTTP layer of strategies: retries, redirects, size limits, WARC recording."""

    def __init__(
        self,
        *,
        user_agent: str,
        recorder: WarcRecorder | None = None,
        events: Emitter | None = None,
        proxy: str | None = None,
        verify: bool | str = True,
        timeout: float | httpx.Timeout = 60.0,
        response_timeout: float | None = None,
        headers: dict[str, str] | None = None,
        retries: int = 3,
        backoff: float = 1.0,
        temp_dir: Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        host_overrides: dict[str, str] | None = None,
        local_address: str | None = None,
        client_certs: Sequence[ClientCertificate] | None = None,
        cookie_logins: Sequence[CookieLogin] | None = None,
        max_retry_wait: float = MAX_RETRY_AFTER,
    ) -> None:
        self.recorder = recorder
        self.events = events or Emitter()
        self.retries = retries
        self.backoff = backoff
        self.max_retry_wait = max_retry_wait
        """A 429 or 503 that asks to wait longer is returned instead of retried: detection
        cannot wait, and does not ask again before the time either (FR-DET-17)."""
        self.temp_dir = temp_dir
        self.writes = Writes()
        """The answers of :meth:`capture` and :meth:`download`, which go to the disk before they
        are recorded."""
        self.requests = 0
        self.answered = False
        """An answer to save came whole: a later failure leaves something to continue."""
        self.response_timeout = response_timeout
        """Limit of a whole crawl response in seconds (FR-NET-09); ``None``: no limit."""
        self.proxy = proxy or None
        self.host_overrides = {ascii_host(k): v for k, v in (host_overrides or {}).items()}
        self.local_address = local_address
        """Local address to connect from; ``0.0.0.0`` or ``::`` picks IPv4 or IPv6 (FR-NET-13)."""
        self.bandwidth = shared()
        """The limit of the user, for all of Maruvan together (FR-NET-07)."""
        self.bandwidth.check()
        # a CA bundle path becomes a TLS context: httpx no longer takes a path in verify
        tls: bool | ssl.SSLContext = _tls_context(verify) if isinstance(verify, str) else verify
        if self.host_overrides and transport is None:
            if self.proxy:
                raise UsageError("network.host_overrides cannot be used with a proxy")
            transport = _override_transport(tls, self.host_overrides, local_address)
        elif local_address and transport is None:
            transport = httpx.AsyncHTTPTransport(verify=tls, local_address=local_address)
        self.client_certs = list(client_certs or [])
        self.disk_guard: DiskGuard | None = None
        """Pauses requests while the disk of the capture is low (FR-JOB-09)."""
        self._jar = LoginCookieJar(
            [(login.hosts, login.cookies()) for login in cookie_logins or ()],
            # without TLS the proxy or the address the project names would read them
            https_only=bool(self.proxy or self.host_overrides),
        )
        self.cookies = httpx.Cookies(self._jar)
        """The cookie jar of the job: server cookies are sent back (FR-NET-11).

        Cookies of a login are not listed in it, so they are not saved with a capture."""
        self._client = httpx.AsyncClient(
            # the client keeps no cookies: it would copy them out of the jar and forget whose
            # they are, and it cannot send a value that is not ASCII
            cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
            headers={"User-Agent": user_agent, **(headers or {})},
            proxy=self.proxy,
            verify=tls,
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
            mounts=self._certificate_mounts(verify, local_address) or None,
            # with fixed addresses the environment's proxy would get the request instead
            trust_env=not self.host_overrides,
        )
        if transport is None and not self.proxy and not local_address:
            _try_ipv4_too(self._client._transport)
        for used in (self._client._transport, *self._client._mounts.values()):
            _hold_back(used, self.bandwidth)

    def _certificate_mounts(
        self, verify: bool | str, local_address: str | None
    ) -> dict[str, httpx.AsyncBaseTransport]:
        """A transport with the client certificate for each of its hosts, and only them.

        A server that asks for a certificate gets it only if it is one of the hosts the
        certificate is bound to (ADR-0021). Proxies and fixed addresses still apply.
        """
        mounts: dict[str, httpx.AsyncBaseTransport] = {}
        for cert in self.client_certs:
            context = _tls_context(verify)
            cert.load_into(context)
            for host in cert.hosts:
                if self.host_overrides:
                    mounts[f"https://{host}"] = _override_transport(
                        context, self.host_overrides, local_address
                    )
                else:
                    proxy = self._proxy_for(host.removeprefix("*."))
                    mount = httpx.AsyncHTTPTransport(
                        verify=context, local_address=local_address, proxy=proxy, trust_env=False
                    )
                    if not proxy and not local_address:
                        _try_ipv4_too(mount)
                    mounts[f"https://{host}"] = mount
        return mounts

    def _proxy_for(self, host: str) -> str | None:
        """The proxy the client would use for ``https://host``, so a mount keeps it."""
        if self.proxy:
            return self.proxy
        proxies = urllib.request.getproxies()
        found = proxies.get("https") or proxies.get("all")
        return found if found and not urllib.request.proxy_bypass(host) else None

    def has_login(self, url: str) -> bool:
        """A request for ``url`` carries the imported cookies of a login (FR-AUTH-12)."""
        return self._jar.login_for(url) is not None

    def refusal(self, url: str, status: int) -> MaruvanError:
        """The error of a 401, 403, 429 or 451 without a reason, for this session."""
        parts = httpx.URL(url)
        certificate = any(host_allowed(parts.host, cert.hosts) for cert in self.client_certs)
        return refusal(
            url,
            status,
            login=certificate or self.has_login(url),
            proxied=self.proxied(url),
        )

    def _raise_for_status(self, response: httpx.Response, *, first: bool) -> None:
        status, url = response.status_code, str(response.request.url)
        if status < 400:
            return
        if status == 401 or status in REFUSALS:
            error = self.refusal(url, status)
        elif status in (404, 410):
            error = Unavailable(f"HTTP {status} for {mask_url(url)}: the resource is not available")
        else:
            error = MaruvanError(f"HTTP {status} for {mask_url(url)}")
        error.nothing_saved = first  # else there is the beginning of the file (FR-JOB-06)
        raise error

    def _build_request(self, method: str, url: str, **options: Any) -> httpx.Request:
        request = self._client.build_request(method, url, **options)
        request.headers.encoding = "utf-8"
        self.cookies.set_cookie_header(request)
        return request

    def follow_browser(self, hosts: Sequence[str] | None, cookies: Iterable[StoredCookie]) -> None:
        """Send the cookies that a browser has now, so that a file of the site comes as it would
        in the browser. With ``hosts`` they are a login: only these hosts get them, and
        :meth:`save_cookies` leaves them out (FR-AUTH-12)."""
        if hosts is not None:
            self._jar.follow_browser(hosts, cookies)
            return
        for cookie in cookies:
            self._jar.set_cookie(cookie.cookie())

    def save_cookies(self, path: Path) -> None:
        jar = LWPCookieJar(str(path))
        for cookie in self._jar:
            jar.set_cookie(cookie)
        jar.save(ignore_discard=True, ignore_expires=True)

    def load_cookies(self, path: Path) -> int:
        if not path.exists():
            return 0
        jar = LWPCookieJar(str(path))
        jar.load(ignore_discard=True, ignore_expires=True)
        count = 0
        for cookie in jar:
            self._jar.set_cookie(cookie)
            count += 1
        return count

    def _server_ip(self, request: httpx.Request, response: httpx.Response) -> str | None:
        if self._proxied(request.url.host, request.url.scheme):
            return None  # the address would be the proxy's
        stream = response.extensions.get("network_stream")
        if stream is None:
            return None
        try:
            address = stream.get_extra_info("server_addr")
        except Exception:
            return None
        return str(address[0]) if isinstance(address, tuple) and address else None

    def proxied(self, url: str) -> bool:
        """Requests for ``url`` go through a proxy, of the project or of the environment."""
        parts = httpx.URL(url)
        return self._proxied(parts.host, parts.scheme)

    def _proxied(self, host: str, scheme: str) -> bool:
        if self.proxy:
            return True
        if self.host_overrides:
            return False  # trust_env is off: the connection goes to the fixed address
        proxies = urllib.request.getproxies()
        return bool(proxies.get(scheme) or proxies.get("all")) and not urllib.request.proxy_bypass(
            host
        )

    async def __aenter__(self) -> HttpSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def head(self, url: str) -> Head:
        """HEAD with manual redirects. Not recorded: used for estimates only."""
        redirects: list[str] = []
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            response = await self._send("HEAD", current)
            if response.status_code in REDIRECT_STATUSES and "location" in response.headers:
                redirects.append(current)
                current = urljoin(current, response.headers["location"])
                continue
            return Head(current, response.status_code, dict(response.headers), redirects)
        raise MaruvanError(f"too many redirects starting at {mask_url(url)}")

    async def fetch(self, url: str, *, max_bytes: int = 2_000_000) -> Fetched:
        """GET for detection: follows redirects, reads at most ``max_bytes``, not recorded."""
        redirects: list[str] = []
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            request = self._build_request("GET", current)
            response, body = await self._read(request, lambda answer: _beginning(answer, max_bytes))
            if _redirects(response):
                redirects.append(current)
                current = urljoin(current, response.headers["location"])
                continue
            return Fetched(current, response.status_code, response.headers, body, redirects)
        raise MaruvanError(f"too many redirects starting at {mask_url(url)}")

    async def capture(
        self,
        url: str,
        *,
        max_bytes: int | None = None,
        timeout: httpx.Timeout | None = None,
        retries: int | None = None,
        check: Callable[[Captured], str | None] | None = None,
        stream_limit: float | None = None,
        method: str = "GET",
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
        internal: bool = True,
    ) -> Captured:
        """One request for crawling: any status is a result, redirects are not followed.

        The body is saved to a temporary file. A body over ``max_bytes`` is cut and marked
        truncated (WARC-Truncated: length); a body that takes longer than the response
        timeout, or a stream (:attr:`Captured.is_stream`) longer than ``stream_limit``
        seconds, is cut by time (WARC-Truncated: time). ``check`` sees the response
        headers before the body: a returned reason rejects the response unread.
        ``method``, ``content`` and ``headers`` serve API calls (a GraphQL or JSON-RPC
        POST); the request body is kept in :attr:`Captured.request_body` for the WARC.
        Without ``internal`` a host whose address is of this computer or of its network is
        not asked: :class:`InternalAddress`. Behind a proxy the address is not known.

        A body that breaks off is not a result: the request is sent again, whatever its
        method, up to ``retries`` times, and then :class:`ConnectionLost` is raised.
        """
        request = self._build_request(
            method,
            url,
            content=content,
            headers={"Accept-Encoding": "identity", **(headers or {})},
            timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
        )
        host = request.url.raw_host.decode("ascii")
        if not (internal or host in self.host_overrides or self.proxied(url)):
            request.extensions = {**request.extensions, "trace": _refuse_internal}
        _, captured = await self._read(
            request,
            lambda response: self._save_answer(
                request,
                response,
                max_bytes=max_bytes,
                check=check,
                stream_limit=stream_limit,
                content=content,
            ),
            retries=retries,
        )
        self.answered = True
        return captured

    async def _save_answer(
        self,
        request: httpx.Request,
        response: httpx.Response,
        *,
        max_bytes: int | None,
        check: Callable[[Captured], str | None] | None,
        stream_limit: float | None,
        content: bytes | None,
    ) -> Captured:
        """The answer of :meth:`capture` with its body in a temporary file; none is left when
        the body breaks off."""
        sha256 = hashlib.sha256()
        sha1 = hashlib.sha1()
        try:
            with self.writes.to(self.temp_dir or Path(tempfile.gettempdir())):
                fd, name = tempfile.mkstemp(prefix="maruvan-", suffix=".body", dir=self.temp_dir)
        except BaseException:
            await response.aclose()
            raise
        captured = Captured(
            url=str(request.url),
            status=response.status_code,
            reason=response.reason_phrase,
            http_version=response.http_version,
            request_headers=raw_headers(request.headers),
            response_headers=raw_headers(response.headers),
            body_path=Path(name),
            size=0,
            sha256="",
            sha1="",
            ip=self._server_ip(request, response),
            method=request.method,
            request_body=content,
        )
        try:
            captured.rejected = check(captured) if check is not None else None
            limit = stream_limit if stream_limit is not None and captured.is_stream else None
            limit = limit if limit is not None else self.response_timeout
            held = _held_back(response)
            deadline = time.monotonic() + limit - held if limit is not None else None
            # no buffer: every failure of the disk shows at the chunk, not when it is closed
            with open(fd, "wb", buffering=0) as out:
                if captured.rejected is None:
                    async for chunk in response.aiter_raw(CHUNK):
                        if max_bytes is not None and captured.size + len(chunk) > max_bytes:
                            chunk = chunk[: max_bytes - captured.size]
                            captured.truncated = "length"
                        captured.size += len(chunk)
                        sha256.update(chunk)
                        sha1.update(chunk)
                        with self.writes.to(captured.body_path):
                            write_all(out, chunk)
                        # the server did not make us wait for our own limit (FR-NET-07)
                        now = time.monotonic() - _held_back(response)
                        if captured.truncated is None and deadline and now > deadline:
                            captured.truncated = "time"
                        if captured.truncated:
                            break
        except BaseException:
            captured.body_path.unlink(missing_ok=True)
            raise
        finally:
            await response.aclose()
        captured.sha256 = sha256.hexdigest()
        captured.sha1 = sha1.hexdigest()
        return captured

    async def download(
        self, url: str, *, max_bytes: int | None = None, part: Path | None = None
    ) -> Exchange:
        """GET ``url`` following redirects. Redirect hops are recorded immediately.

        A body that breaks off is continued with ``Range: bytes=N-`` and ``If-Range`` when
        its first response allowed it: ``Accept-Ranges: bytes``, a strong ``ETag`` or a
        ``Last-Modified``, no content coding. Only a ``206`` whose ``Content-Range`` starts
        at the received size and whose validators match continues the body; a ``200``, a
        ``416`` or another validator starts it again from byte 0 (AC-11). Retries in a
        row that bring no new bytes count against ``retries``.

        A body that came in one response is returned with its headers and no WARC record,
        as before. A body joined from several responses is not one HTTP response: each of
        its responses is recorded as a request and a metadata record with its byte range
        as it ends, and listed in :attr:`Exchange.parts`; the caller records the result.

        ``part`` keeps the body between runs (FR-JOB-06): the bytes go there and
        :func:`part_state_path` keeps its validators and parts. A later call with the same
        ``part`` continues from its size. When the retries run out on a body that can be
        continued, :class:`ConnectionLost` is raised and ``part`` is kept.
        """
        shown = mask_url(url)  # for messages and events (FR-REC-02)
        masked = self.recorder.masked_headers if self.recorder is not None else MASKED_HEADERS
        body = _Body(part, self.temp_dir, masked, self.writes)
        try:
            if body.interrupted is not None:
                self.events.emit(
                    "log",
                    level="info",
                    message=f"{shown}: {body.size} bytes kept from the interrupted run",
                )
                self._record_part(body, body.interrupted, "interrupted: the run stopped")
            best, failures = body.size, 0
            while True:
                offset = body.size if body.can_continue() else 0
                if offset and body.total is not None and offset >= body.total:
                    return body.exchange()  # all bytes came before the last run stopped
                if offset == 0 and body.size:
                    body.reset()
                headers = {"Accept-Encoding": "identity"}
                if offset:
                    headers |= {"Range": f"bytes={offset}-", "If-Range": body.validator()}
                    self.events.emit(
                        "log", level="info", message=f"{shown}: continuing from byte {offset}"
                    )
                try:
                    request, response, redirects = await self._open(url, headers)
                except MaruvanError as exc:
                    if offset and type(exc) in (MaruvanError, ConnectionLost, Unreachable):
                        raise body.lost(shown, describe_error(exc)) from exc
                    raise
                try:
                    start = self._part_start(response, body, offset, shown)
                    if start is None:  # not a continuation of this body: start again
                        body.reset()
                        continue
                    if start == 0:
                        body.reset()
                        body.begin(request, response, self._server_ip(request, response), redirects)
                        _check_size(body.total, max_bytes, shown)
                    body.start_part(request, response, start, self._server_ip(request, response))
                    error = await self._receive(response, body, max_bytes, shown)
                finally:
                    await response.aclose()
                current = body.close_part()
                self.answered = self.answered or error is None
                if error is None and start == 0 and response.status_code != 206:
                    exchange = body.single(request, response, current)
                    exchange.redirects = redirects
                    return exchange
                self._record_part(body, current, error)
                if error is None and (body.total is None or body.size >= body.total):
                    return body.exchange()
                if body.size > best:
                    best, failures = body.size, 0
                else:
                    failures += 1
                reason = error or f"the response ended at byte {body.size} of {body.total}"
                if failures > self.retries:
                    if body.can_continue():
                        raise body.lost(shown, reason)
                    raise MaruvanError(f"network error for {shown}: {reason}")
                again = "continuing" if body.can_continue() else "starting again from byte 0"
                await self._pause(
                    self.backoff * 2 ** max(failures - 1, 0),
                    f"download of {shown} broke off at byte {body.size} ({reason}); {again}",
                )
        except BaseException:
            body.close_part()
            if not body.keep:
                body.path.unlink(missing_ok=True)
            raise

    async def _open(
        self, url: str, headers: dict[str, str]
    ) -> tuple[httpx.Request, httpx.Response, list[str]]:
        """Send a GET following redirects; returns the final request and its open response."""
        redirects: list[str] = []
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            request = self._build_request("GET", current, headers=headers)
            response, body = await self._read(request, _redirect_body)
            if body is not None:
                self._record_small(request, response, body)
                redirects.append(current)
                current = urljoin(current, response.headers["location"])
                continue
            return request, response, redirects
        raise MaruvanError(f"too many redirects starting at {mask_url(url)}")

    def _part_start(
        self, response: httpx.Response, body: _Body, offset: int, shown: str
    ) -> int | None:
        """Where the body of ``response`` goes: 0, ``offset``, or ``None`` to start again."""
        status = response.status_code
        if status == 416 and offset:
            self.events.warning(
                f"{shown}: the server cannot send the rest from byte {offset} (HTTP 416); "
                "starting again from byte 0"
            )
            return None
        try:
            self._raise_for_status(response, first=not offset)
        except MaruvanError as exc:
            if offset and type(exc) is MaruvanError:  # 5xx after the retries: try later
                raise body.lost(shown, str(exc)) from exc
            raise
        if status != 206:
            if offset:
                self.events.warning(
                    f"{shown}: the server sent the whole file instead of the rest "
                    f"(HTTP {status}); starting again from byte 0"
                )
            return 0
        found = _CONTENT_RANGE.match(response.headers.get("content-range", "").strip())
        if found is None:
            raise MaruvanError(f"HTTP 206 for {shown} without a byte Content-Range")
        first, total = int(found.group(1)), found.group(3)
        if not offset:
            if first:
                raise MaruvanError(f"HTTP 206 for {shown} starts at byte {first}, not at 0")
            return 0
        if first == offset and body.accepts(response, None if total == "*" else int(total)):
            return offset
        self.events.warning(
            f"{shown}: the server sent another part or another version of the file; "
            "starting again from byte 0"
        )
        return None

    async def _receive(
        self, response: httpx.Response, body: _Body, max_bytes: int | None, shown: str
    ) -> str | None:
        """Stream the body of ``response`` into ``body``; the error text if it broke off."""
        try:
            # no chunk size: a chunker would drop the bytes it holds when the stream breaks
            async for chunk in response.aiter_raw():
                if max_bytes is not None and body.size + len(chunk) > max_bytes:
                    raise UsageError(
                        f"{shown} exceeds max_bytes={max_bytes}; "
                        "raise the limit in the project options"
                    )
                body.write(chunk)
                self.events.progress("download", bytes_=body.size, total=body.total, current=shown)
                if self.disk_guard is not None:
                    await self.disk_guard.wait()  # a large file pauses on a low disk
        except httpx.TransportError as exc:
            if certificate_required(exc):  # asking for the rest gives the same
                raise transport_failure(str(response.request.url), exc) from exc
            return describe_error(exc)
        return None

    def _record_part(self, body: _Body, current: dict[str, Any], error: str | None) -> None:
        """Record one response of a joined body: a request and a metadata record (AC-11)."""
        length = body.size - int(current["offset"])
        metadata = None
        if self.recorder is not None:
            ids = self.recorder.write_request_and_metadata(
                method="GET",
                url=current["url"],
                request_headers=_pairs(current["request_headers"]),
                fields=[
                    ("response-status", f"{current['status']} {current['reason']}".strip()),
                    *response_header_fields(
                        _pairs(current["response_headers"]), self.recorder.masked_headers
                    ),
                    *([("server-ip-address", current["ip"])] if current.get("ip") else []),
                    ("transfer-offset", current["offset"]),
                    ("transfer-length", length),
                    *([("transfer-error", error)] if error else []),
                ],
                date=current["started_at"],
            )
            metadata = ids["metadata"]
        body.add_part(
            {
                "offset": current["offset"],
                "length": length,
                "status": current["status"],
                "metadata": metadata,
                **({"error": error} if error else {}),
            }
        )

    async def _send(self, method: str, url: str) -> httpx.Response:
        # identity: sizes and digests must describe the file, not a compressed transfer
        request = self._build_request(method, url, headers={"Accept-Encoding": "identity"})
        response = await self._send_request(request, stream=False)
        return response

    async def _read[T](
        self,
        request: httpx.Request,
        receive: Callable[[httpx.Response], Awaitable[T]],
        *,
        retries: int | None = None,
    ) -> tuple[httpx.Response, T]:
        """Send ``request`` and read its answer with ``receive``, which also closes it.

        A body that breaks off has no use, so the request is sent again, each time with one
        retry less. As in :meth:`_send_request` the method does not matter: Maruvan only
        reads, and its POST and PROPFIND are questions too (GraphQL, WebDAV).

        A body that is not in the ``Content-Encoding`` it names came whole: the server would
        send the same again, so that is an error at once, and not one of the network.
        """
        left = self.retries if retries is None else retries
        attempt = 0
        while True:
            response = await self._send_request(request, stream=True, retries=left)
            try:
                return response, await receive(response)
            except httpx.DecodingError as exc:
                named = response.headers.get("content-encoding", "")
                raise MaruvanError(
                    f"cannot read the answer of {mask_url(str(request.url))}: its body is not "
                    f"in the Content-Encoding it names ({named}): {describe_error(exc)}"
                ) from exc
            except httpx.TransportError as exc:
                if left <= 0 or certificate_required(exc):
                    raise self._broken_off(request, exc) from exc
                left -= 1
                attempt += 1
                await self._pause(
                    self.backoff * 2 ** (attempt - 1),
                    f"the answer of {mask_url(str(request.url))} broke off: {describe_error(exc)}",
                )

    def _failure(self, request: httpx.Request, exc: httpx.TransportError) -> MaruvanError:
        """:func:`transport_failure` that tells whether an answer came before."""
        error = transport_failure(str(request.url), exc)
        if isinstance(error, ConnectionLost | Unreachable):
            error.nothing_saved = not self.answered
        return error

    def _broken_off(self, request: httpx.Request, exc: httpx.TransportError) -> MaruvanError:
        """:meth:`_failure` of a request whose answer had begun."""
        error = self._failure(request, exc)
        if type(error) is not ConnectionLost:
            return error
        broken = BrokenOff(*error.args)
        broken.nothing_saved = error.nothing_saved
        return broken

    async def _send_request(
        self, request: httpx.Request, *, stream: bool, retries: int | None = None
    ) -> httpx.Response:
        max_retries = self.retries if retries is None else retries
        if self.disk_guard is not None:
            await self.disk_guard.wait()
        attempt = 0
        while True:
            attempt += 1
            self.requests += 1
            try:
                with _tls_errors(request):
                    response = await self._client.send(request, stream=stream)
                if stream:
                    response.stream = _TlsErrorStream(response)
                self.cookies.extract_cookies(response)
            except httpx.TransportError as exc:
                # a certificate that fails the check, or is not there, fails again: no
                # point in waiting
                if attempt > max_retries or untrusted_certificate(exc) or certificate_required(exc):
                    raise self._failure(request, exc) from exc
                await self._pause(
                    self.backoff * 2 ** (attempt - 1),
                    f"network error for {mask_url(str(request.url))}: {describe_error(exc)}",
                )
                continue
            if response.status_code in RETRY_STATUSES and attempt <= max_retries:
                delay = _retry_after(response) or self.backoff * 2 ** (attempt - 1)
                if delay > self.max_retry_wait:
                    return response
                await response.aclose()
                await self._pause(
                    delay, f"HTTP {response.status_code} for {mask_url(str(request.url))}"
                )
                continue
            return response

    async def _pause(self, seconds: float, message: str) -> None:
        seconds = min(seconds, MAX_RETRY_AFTER)
        self.events.wait(seconds, message)
        await asyncio.sleep(seconds)

    def _record_small(self, request: httpx.Request, response: httpx.Response, body: bytes) -> None:
        if self.recorder is None:
            return
        self.recorder.write_exchange(
            method=request.method,
            url=str(request.url),
            request_headers=raw_headers(request.headers),
            status=response.status_code,
            reason=response.reason_phrase,
            http_version=response.http_version,
            response_headers=raw_headers(response.headers),
            payload=io.BytesIO(body),
            payload_length=len(body),
            ip_address=self._server_ip(request, response),
        )


def _redirects(response: httpx.Response) -> bool:
    return response.status_code in REDIRECT_STATUSES and "location" in response.headers


async def _beginning(response: httpx.Response, max_bytes: int) -> bytes:
    """At most ``max_bytes`` of the body; the body of a redirect is not read."""
    body = bytearray()
    try:
        if not _redirects(response):
            async for chunk in response.aiter_bytes(CHUNK):
                body.extend(chunk)
                if len(body) >= max_bytes:
                    break
    finally:
        await response.aclose()
    return bytes(body[:max_bytes])


async def _redirect_body(response: httpx.Response) -> bytes | None:
    """The body of a redirect as it came, for its WARC record (FR-REC-01); ``None`` for any
    other answer, which stays open."""
    if not _redirects(response):
        return None
    try:
        return b"".join([chunk async for chunk in response.aiter_raw()])
    finally:
        await response.aclose()


def part_state_path(part: Path) -> Path:
    """The file with the validators and parts of a partial body kept in ``part`` (AC-11)."""
    return part.with_name(part.name + ".json")


class _Body:
    """A body being received, maybe joined from several responses with ``Range`` (AC-11).

    With a ``part`` of the caller the bytes stay there between runs, and
    :func:`part_state_path` keeps what a later run needs: the validators of the first
    response, the parts already recorded and the response that was being received.
    Header values there are masked as in WARC (FR-REC-02).

    What cannot be written is a failure of ``writes``. The bytes that came before it stay in the
    part, and the state was the one before or is the one after, so a later run continues.
    """

    def __init__(
        self, part: Path | None, temp_dir: Path | None, masked: frozenset[str], writes: Writes
    ) -> None:
        self.keep = part is not None
        self.writes = writes
        if part is None:
            with writes.to(temp_dir or Path(tempfile.gettempdir())):
                fd, name = tempfile.mkstemp(prefix="maruvan-", suffix=".body", dir=temp_dir)
                os.close(fd)
            part = Path(name)
        self.path = part
        self.state_path = part_state_path(part)
        self.masked = masked
        self.sha256 = hashlib.sha256()
        self.sha1 = hashlib.sha1()  # WARC-Payload-Digest style checks
        self.size = 0
        self.state: dict[str, Any] = {"version": PART_STATE_VERSION}
        self.interrupted: dict[str, Any] | None = None
        """The response a stopped run was receiving: its bytes are in the part."""
        self._out: io.FileIO | None = None
        if self.keep:
            self._load()

    def _load(self) -> None:
        state: Any = None
        if self.path.exists() and self.state_path.exists():
            try:
                state = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                state = None
        if (
            not isinstance(state, dict)
            or state.get("version") != PART_STATE_VERSION
            or not isinstance(state.get("first"), dict)
        ):
            self.reset()  # nothing that can be continued
            return
        size = self.path.stat().st_size
        received = sum(int(part["length"]) for part in state.get("parts", []))
        current = state.get("current")
        if size < received or (current is not None and size < int(current["offset"])):
            self.reset()  # bytes were lost: the part does not match its state
            return
        if current is None and size > received:
            with self.writes.to(self.path), self.path.open("r+b") as fh:
                fh.truncate(received)
            size = received
        with self.path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                self.sha256.update(chunk)
                self.sha1.update(chunk)
        self.size = size
        self.state = state
        self.interrupted = current

    @property
    def total(self) -> int | None:
        value = self.state.get("total")
        return int(value) if value is not None else None

    def validator(self) -> str:
        """The ``If-Range`` value: a strong ``ETag``, else ``Last-Modified``."""
        return str(self.state.get("etag") or self.state.get("last_modified") or "")

    def can_continue(self) -> bool:
        return bool(self.size and self.state.get("ranges") and self.validator())

    def accepts(self, response: httpx.Response, total: int | None) -> bool:
        """A ``206`` is a part of this body: same validators and the same full size."""
        etag = response.headers.get("etag")
        modified = response.headers.get("last-modified")
        if self.state.get("etag") and etag is not None and etag != self.state["etag"]:
            return False
        known = self.state.get("last_modified")
        if known and modified is not None and modified != known:
            return False
        if total is not None and self.total is not None and total != self.total:
            return False
        if total is not None and self.total is None:
            self.state["total"] = total
        return True

    def reset(self) -> None:
        """Start the body again from byte 0."""
        self.close_part()
        with self.writes.to(self.path):
            self.path.write_bytes(b"")
        self.sha256 = hashlib.sha256()
        self.sha1 = hashlib.sha1()
        self.size = 0
        self.state = {"version": PART_STATE_VERSION}
        self.interrupted = None
        self._save()

    def begin(
        self,
        request: httpx.Request,
        response: httpx.Response,
        ip: str | None,
        redirects: list[str],
    ) -> None:
        """The response the body starts with: its headers and validators."""
        headers = response.headers
        etag = headers.get("etag")
        encoding = (headers.get("content-encoding") or "identity").strip().lower()
        accept = [value.strip().lower() for value in headers.get("accept-ranges", "").split(",")]
        self.state.update(
            first={
                "url": mask_url(str(request.url)),
                "status": response.status_code,
                "reason": response.reason_phrase,
                "http_version": response.http_version,
                "request_headers": self._masked(request.headers),
                "response_headers": self._masked(headers),
                "ip": ip,
                "redirects": [mask_url(url) for url in redirects],
            },
            # a weak ETag cannot go into If-Range (RFC 9110, 13.1.5)
            etag=etag if etag and not etag.startswith("W/") else None,
            last_modified=headers.get("last-modified"),
            # parts of a coded body would not be parts of the file
            ranges="bytes" in accept and encoding in ("identity", ""),
            total=_total_size(response),
            parts=[],
        )
        self._save()

    def start_part(
        self, request: httpx.Request, response: httpx.Response, offset: int, ip: str | None
    ) -> None:
        self.state["current"] = {
            "offset": offset,
            "started_at": _warc_date(),
            "url": mask_url(str(request.url)),
            "status": response.status_code,
            "reason": response.reason_phrase,
            "http_version": response.http_version,
            "request_headers": self._masked(request.headers),
            "response_headers": self._masked(response.headers),
            "ip": ip,
        }
        self._save()
        with self.writes.to(self.path):
            self._out = self.path.open("ab", buffering=0)

    def write(self, chunk: bytes) -> None:
        assert self._out is not None
        with self.writes.to(self.path):
            write_all(self._out, chunk)
        self.sha256.update(chunk)
        self.sha1.update(chunk)
        self.size += len(chunk)

    def close_part(self) -> dict[str, Any]:
        """End the bytes of the current response; returns what is known of it."""
        if self._out is not None:
            out, self._out = self._out, None
            self.writes.close(self.path, out)
        current = self.state.get("current")
        return current if isinstance(current, dict) else {}

    def add_part(self, part: dict[str, Any]) -> None:
        self.state.setdefault("parts", []).append(part)
        self.state["current"] = None
        self.interrupted = None
        self._save()

    def single(
        self, request: httpx.Request, response: httpx.Response, current: dict[str, Any]
    ) -> Exchange:
        """The body came in one response: an exchange to record as a response."""
        return Exchange(
            url=str(request.url),
            status=response.status_code,
            reason=response.reason_phrase,
            http_version=response.http_version,
            request_headers=raw_headers(request.headers),
            response_headers=raw_headers(response.headers),
            body_path=self.path,
            size=self.size,
            sha256=self.sha256.hexdigest(),
            sha1=self.sha1.hexdigest(),
            ip=current.get("ip"),
        )

    def exchange(self) -> Exchange:
        """The joined body with the headers of its first response and its parts."""
        first = self.state["first"]
        return Exchange(
            url=first["url"],
            status=first["status"],
            reason=first["reason"],
            http_version=first["http_version"],
            request_headers=_pairs(first["request_headers"]),
            response_headers=_pairs(first["response_headers"]),
            body_path=self.path,
            size=self.size,
            sha256=self.sha256.hexdigest(),
            sha1=self.sha1.hexdigest(),
            redirects=list(first.get("redirects", [])),
            ip=first.get("ip"),
            parts=[dict(part) for part in self.state.get("parts", [])],
        )

    def lost(self, shown: str, reason: str) -> MaruvanError:
        """The error when the retries ran out: :class:`ConnectionLost` with a kept part."""
        if not self.keep:
            return MaruvanError(f"network error for {shown}: {reason}")
        total = f" of {self.total}" if self.total is not None else ""
        return ConnectionLost(
            f"the download of {shown} broke off at byte {self.size}{total}: {reason}; "
            "the received part is kept, run the same command again to continue it"
        )

    def _masked(self, headers: httpx.Headers) -> list[list[str]]:
        return [[name, value] for name, value in mask_headers(raw_headers(headers), self.masked)]

    def _save(self) -> None:
        if not self.keep:
            return
        temporary = self.state_path.with_name(self.state_path.name + ".tmp")
        with self.writes.to(self.state_path):
            temporary.write_text(json.dumps(self.state), encoding="utf-8")
            os.replace(temporary, self.state_path)


def _pairs(items: list[list[str]]) -> list[tuple[str, str]]:
    return [(str(name), str(value)) for name, value in items]


def _total_size(response: httpx.Response) -> int | None:
    """The full size of the file: ``Content-Range`` of a 206, else ``Content-Length``."""
    if response.status_code == 206:
        found = _CONTENT_RANGE.match(response.headers.get("content-range", "").strip())
        return int(found.group(3)) if found and found.group(3) != "*" else None
    declared = response.headers.get("content-length")
    return int(declared) if declared and declared.isdigit() else None


def _check_size(total: int | None, max_bytes: int | None, shown: str) -> None:
    if max_bytes is not None and total is not None and total > max_bytes:
        raise UsageError(
            f"{shown} is {total} bytes, more than max_bytes={max_bytes}; "
            "raise the limit in the project options"
        )


def _warc_date() -> str:
    """Now as a WARC-Date with microseconds, as warcio writes it (WARC 1.1)."""
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@contextlib.contextmanager
def _tls_errors(request: httpx.Request) -> Iterator[None]:
    """Give a TLS failure after the handshake as an ``httpx.ReadError``.

    In TLS 1.3 a server checks the client after the client ended its handshake, so its alert
    comes with the answer. httpcore 1.0 maps ``ssl.SSLError`` in the handshake only: later it
    would pass every ``except httpx.TransportError``.
    """
    try:
        yield
    except ssl.SSLError as exc:
        raise httpx.ReadError(str(exc), request=request) from exc


class _TlsErrorStream(httpx.AsyncByteStream):
    """The body of an open response, with :func:`_tls_errors` while it is read."""

    def __init__(self, response: httpx.Response) -> None:
        assert isinstance(response.stream, httpx.AsyncByteStream)
        self._inner = response.stream
        self._request = response.request

    async def __aiter__(self) -> AsyncIterator[bytes]:
        with _tls_errors(self._request):
            async for chunk in self._inner:
                yield chunk

    async def aclose(self) -> None:
        await self._inner.aclose()


class _FixedAddresses(httpcore.AsyncNetworkBackend):
    """Connects to a fixed address for some hosts (FR-NET-12).

    Only the TCP connection changes: the URL, ``Host``, TLS server name and certificate
    check, and cookies keep the host name, so the WARC looks as if DNS still answered.
    """

    def __init__(self, inner: httpcore.AsyncNetworkBackend, addresses: dict[str, str]) -> None:
        self._inner = inner
        self._addresses = addresses

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        return await self._inner.connect_tcp(
            self._addresses.get(host.lower(), host),
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Any = None
    ) -> httpcore.AsyncNetworkStream:
        return await self._inner.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options
        )

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _EitherFamily(httpcore.AsyncNetworkBackend):
    """Goes on over IPv4 when the TLS handshake over IPv6 breaks (FR-NET-13).

    The connection library takes the address that accepts first, and prefers IPv6. A VPN or a
    router without a way out over IPv6 may accept every connection and drop it then, so each
    site with an IPv6 address would look dead while a browser opens it. Only an end of the
    connection counts: a certificate that fails the check fails it over IPv4 too.
    """

    def __init__(self, inner: httpcore.AsyncNetworkBackend) -> None:
        self._inner = inner
        self._ipv4: set[str] = set()
        """Hosts that answered over IPv4 only: the next connection does not try the other."""

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        async def connect(source: str | None) -> httpcore.AsyncNetworkStream:
            return await self._inner.connect_tcp(
                host,
                port,
                timeout=timeout,
                local_address=source,
                socket_options=socket_options,
            )

        if local_address is not None or host in self._ipv4:
            return await connect(local_address or ANY_IPV4)
        stream = await connect(None)
        address = _peer(stream)
        if address is None or ":" not in address or host == address:
            return stream

        async def over_ipv4() -> httpcore.AsyncNetworkStream:
            other = await connect(ANY_IPV4)
            found = _peer(other)
            # the caller has checked the first address only (`_refuse_internal`)
            if found is None or (is_internal(found) and not is_internal(address)):
                await other.aclose()
                raise httpcore.ConnectError("the name leads to an internal address over IPv4")
            return other

        return _SecondTry(stream, over_ipv4, lambda: self._ipv4.add(host))

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Any = None
    ) -> httpcore.AsyncNetworkStream:
        return await self._inner.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options
        )

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _SecondTry(httpcore.AsyncNetworkStream):
    """An open connection whose TLS handshake may go on over another one."""

    def __init__(
        self,
        inner: httpcore.AsyncNetworkStream,
        again: Callable[[], Awaitable[httpcore.AsyncNetworkStream]],
        worked: Callable[[], None],
    ) -> None:
        self._inner = inner
        self._again = again
        self._worked = worked

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self._inner.read(max_bytes, timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self._inner.write(buffer, timeout)

    async def aclose(self) -> None:
        await self._inner.aclose()

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        try:
            return await self._inner.start_tls(ssl_context, server_hostname, timeout)
        except httpcore.ConnectError as exc:
            if not connection_broke(exc):
                raise
            try:
                other = await self._again()
                stream = await other.start_tls(ssl_context, server_hostname, timeout)
            except (httpcore.ConnectError, httpcore.ConnectTimeout):
                raise exc from exc.__cause__  # there is no IPv4, or it is no better
        self._worked()
        return stream


def _peer(stream: httpcore.AsyncNetworkStream) -> str | None:
    """The address that a connection leads to."""
    address = stream.get_extra_info("server_addr")
    return str(address[0]) if isinstance(address, tuple) and address else None


def _try_ipv4_too(transport: httpx.AsyncBaseTransport) -> None:
    """Let a transport that connects directly use :class:`_EitherFamily`."""
    if isinstance(transport, httpx.AsyncHTTPTransport):
        pool = transport._pool  # httpx has no option for the network backend of its pool
        pool._network_backend = _EitherFamily(pool._network_backend)


HELD_BACK = "maruvan_held_back"
"""What a connection tells besides the addresses: the seconds it waited for the limit."""


class _HeldBack(httpcore.AsyncNetworkBackend):
    """Connections that receive no faster than the user allows (FR-NET-07).

    The wait comes after a read and outside its timeout: the other side is not slow."""

    def __init__(self, inner: httpcore.AsyncNetworkBackend, bandwidth: Bandwidth) -> None:
        self._inner = inner
        self._bandwidth = bandwidth

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        stream = await self._inner.connect_tcp(
            host,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )
        return _HeldBackStream(stream, self._bandwidth)

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Any = None
    ) -> httpcore.AsyncNetworkStream:
        return await self._inner.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options
        )

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _HeldBackStream(httpcore.AsyncNetworkStream):
    def __init__(self, inner: httpcore.AsyncNetworkStream, bandwidth: Bandwidth) -> None:
        self._inner = inner
        self._bandwidth = bandwidth
        self._held = 0.0

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        data = await self._inner.read(self._bandwidth.read_size(max_bytes), timeout)
        self._held += await self._bandwidth.take(len(data))
        return data

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self._inner.write(buffer, timeout)

    async def aclose(self) -> None:
        await self._inner.aclose()

    def get_extra_info(self, info: str) -> Any:
        return self._held if info == HELD_BACK else self._inner.get_extra_info(info)

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        stream = await self._inner.start_tls(ssl_context, server_hostname, timeout)
        return _HeldBackStream(stream, self._bandwidth)


def _hold_back(transport: httpx.AsyncBaseTransport | None, bandwidth: Bandwidth) -> None:
    """Let a transport, with a proxy or without, use :class:`_HeldBack`: as the last change of
    its network backend, for it has to see what every other one connects."""
    if isinstance(transport, httpx.AsyncHTTPTransport):
        pool = transport._pool  # httpx has no option for the network backend of its pool
        pool._network_backend = _HeldBack(pool._network_backend, bandwidth)


def _held_back(response: httpx.Response) -> float:
    """The seconds that the connection of an answer has waited for the limit."""
    stream = response.extensions.get("network_stream")
    held = stream.get_extra_info(HELD_BACK) if stream is not None else None
    return held if isinstance(held, float) else 0.0


def _tls_context(verify: bool | str) -> ssl.SSLContext:
    """The TLS context httpx would build from ``verify``, to add a client certificate to."""
    if verify is False:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context
    return ssl.create_default_context(cafile=verify if isinstance(verify, str) else certifi.where())


def _override_transport(
    verify: bool | str | ssl.SSLContext,
    addresses: dict[str, str],
    local_address: str | None = None,
) -> httpx.AsyncHTTPTransport:
    transport = httpx.AsyncHTTPTransport(
        verify=verify, trust_env=False, local_address=local_address
    )
    pool = transport._pool  # httpx has no option for the network backend of its pool
    pool._network_backend = _FixedAddresses(pool._network_backend, addresses)
    return transport


async def _refuse_internal(event: str, info: Mapping[str, Any]) -> None:
    """Close a new connection to an internal address before the request goes out."""
    if event != "connection.connect_tcp.complete":
        return
    stream = info["return_value"]
    address = stream.get_extra_info("server_addr")
    if isinstance(address, tuple) and address and is_internal(str(address[0])):
        await stream.aclose()
        raise InternalAddress(f"the name leads to the internal address {address[0]}")


def raw_headers(headers: httpx.Headers) -> list[tuple[str, str]]:
    """Headers with their original names and order, as sent on the wire."""
    return [(name.decode("latin-1"), value.decode("latin-1")) for name, value in headers.raw]


REFUSALS = frozenset({403, 429, 451})
"""Statuses of a server that refuses this client (FR-JOB-15); 401 asks for a login."""


def proxy_hint(proxied: bool) -> str:
    """What to try when the network or the country may be the reason (FR-JOB-15)."""
    if proxied:
        return "the request went through a proxy, which the site may refuse too: try another one"
    return "try again through a proxy: network.proxy in the project file, or HTTPS_PROXY"


def refusal(url: str, status: int, *, login: bool = False, proxied: bool = False) -> MaruvanError:
    """The error of a 401, 403, 429 or 451 that says nothing about its reason (FR-JOB-15).

    A 403 is taken for a block of the network, because the web gives no other sign of one,
    unless the request carried a ``login``: then the login is the first thing to check. An
    API that names a missing right in its answer is an :class:`AccessDenied` instead.
    """
    shown = mask_url(url)  # messages reach events and logs (FR-REC-02)
    if status == 401:
        return AccessDenied(f"HTTP 401 for {shown}: the server asks for a login")
    if status == 429:
        return Blocked(f"HTTP 429 for {shown}: the source limits requests; try again later")
    if status == 403 and login:
        return AccessDenied(
            f"HTTP 403 for {shown}: the login used has no right to it or has ended; "
            "check it in a browser and renew it"
        )
    reason = (
        "closed for legal reasons, often only in some countries"
        if status == 451
        else "the site refuses it: it may block this network or country, or want a login"
    )
    return Blocked(f"HTTP {status} for {shown}: {reason}; {proxy_hint(proxied)}")


def _retry_after(response: httpx.Response) -> float | None:
    return retry_after(response.headers)


def retry_after(headers: Mapping[str, str]) -> float | None:
    """Seconds of a ``Retry-After`` header in seconds; ``None`` if absent or a date."""
    value = headers.get("retry-after")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


def error_class(exc: BaseException) -> str:
    """``dns``, ``refused``, ``timeout`` or ``network`` for a failed request (FR-CRW-09)."""
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    found: set[str] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, socket.gaierror):
            found.add("dns")
        elif isinstance(current, ConnectionRefusedError):
            found.add("refused")
        elif isinstance(current, httpx.TimeoutException | TimeoutError):
            found.add("timeout")
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        pending.extend(e for e in (current.__cause__, current.__context__) if e is not None)
    for name in ("dns", "refused", "timeout"):
        if name in found:
            return name
    return "network"


CONNECT_CAUSES = {"dns": " (the name does not resolve)", "refused": " (connection refused)"}


def transport_failure(url: str, exc: httpx.TransportError) -> MaruvanError:
    """The error of a request that failed after its retries.

    No connection at all (DNS, refused, unreachable network, TLS handshake) means the
    server cannot be reached: :class:`Unreachable`, exit code 8. A server that wants a client
    certificate wants a login: :class:`AccessDenied`, exit code 4 (FR-AUTH-10). A timeout or a
    connection that broke during the exchange is a temporary network error:
    :class:`ConnectionLost`, exit code 1 (FR-JOB-07).
    """
    shown = mask_url(url)  # messages reach events and logs (FR-REC-02)
    if certificate_required(exc):
        return AccessDenied(
            f"the server of {shown} requires a TLS client certificate and got none: add yours "
            "with `maruvan auth add client_cert --label NAME --cert FILE --key FILE --host "
            f"{httpx.URL(url).host}` and list client_cert:NAME in credentials of the project"
        )
    if isinstance(exc, httpx.ConnectError):
        problem = certificate_problem(exc)
        hint = certificate_hint(problem) if problem else ""
        cause = CONNECT_CAUSES.get(error_class(exc), "")
        return Unreachable(f"cannot connect to {shown}{cause}: {describe_error(exc)}{hint}")
    return ConnectionLost(f"network error for {shown}: {describe_error(exc)}")


def certificate_problem(exc: BaseException) -> str | None:
    """Why the server certificate failed the check, in the words of OpenSSL.

    ``certificate has expired``, ``self-signed certificate``, ``Hostname mismatch, …``;
    ``None`` if the request did not fail on the certificate.
    """
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError):
            return str(current.verify_message or current.reason or "certificate verify failed")
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        pending.extend(e for e in (current.__cause__, current.__context__) if e is not None)
    return None


def untrusted_certificate(exc: BaseException) -> bool:
    """The request failed because the server certificate did not verify."""
    return certificate_problem(exc) is not None


def certificate_required(exc: BaseException) -> bool:
    """The server wants a client certificate and got none (the alert of TLS 1.3).

    TLS 1.2 has no alert of its own for this: its servers answer with a failed handshake,
    which may have other reasons.
    """
    current: BaseException | None = exc
    while current is not None:
        if isinstance(current, ssl.SSLError) and "ALERT_CERTIFICATE_REQUIRED" in str(current):
            return True
        current = current.__cause__ or current.__context__
    return False


def connection_broke(exc: BaseException) -> bool:
    """The other side dropped the connection: a reset, or its end inside the TLS handshake.

    Nothing is known about the certificate then, and the next request may go through.
    """
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(
            current,
            ConnectionResetError
            | ConnectionAbortedError
            | BrokenPipeError
            | ssl.SSLEOFError
            | ssl.SSLZeroReturnError,
        ):
            return True
        # OpenSSL 3 gives some of these ends as a plain SSLError with this reason
        if isinstance(current, ssl.SSLError) and "UNEXPECTED_EOF_WHILE_READING" in str(current):
            return True
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        pending.extend(e for e in (current.__cause__, current.__context__) if e is not None)
    return False


def certificate_hint(problem: str) -> str:
    """The end of an error message for a certificate that failed the check (FR-NET-03)."""
    return (
        f"; the server certificate is not trusted ({problem}): to save the site anyway set "
        "network.tls_verify: false (recorded in the manifest), or set network.ca_bundle to "
        "the CA file of a private CA"
    )


def describe_error(exc: BaseException) -> str:
    """Text of an exception for messages; timeouts of httpx have an empty text."""
    text = str(exc).strip()
    name = type(exc).__name__
    if isinstance(exc, MaruvanError):
        return text or name
    return f"{name}: {text}" if text else name
