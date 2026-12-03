"""HTTP fetching with WARC recording of every exchange, including redirects."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import socket
import ssl
import tempfile
import time
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from http.cookiejar import LWPCookieJar
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import certifi
import httpcore
import httpx

from .credentials import ClientCertificate
from .errors import AccessDenied, Blocked, MaruvanError, Unavailable, Unreachable, UsageError
from .events import Emitter
from .warc import WarcRecorder, mask_url

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_REDIRECTS = 10
DEFAULT_TIMEOUTS = {"connect": "10s", "read": "30s", "response": "30m"}
"""``network.timeouts`` defaults (FR-NET-09): ``response`` limits one crawl response."""
MAX_RETRY_AFTER = 600.0
CHUNK = 64 * 1024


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
        return urljoin(self.url, value) if value else None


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
        charset = "utf-8"
        content_type = self.headers.get("content-type", "")
        if "charset=" in content_type:
            charset = content_type.split("charset=", 1)[1].split(";", 1)[0].strip() or "utf-8"
        try:
            return self.body.decode(charset, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")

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
    ) -> None:
        self.recorder = recorder
        self.events = events or Emitter()
        self.retries = retries
        self.backoff = backoff
        self.temp_dir = temp_dir
        self.requests = 0
        self.response_timeout = response_timeout
        """Limit of a whole crawl response in seconds (FR-NET-09); ``None``: no limit."""
        self.proxy = proxy or None
        self.host_overrides = {k.lower(): v for k, v in (host_overrides or {}).items()}
        self.local_address = local_address
        """Local address to connect from; ``0.0.0.0`` or ``::`` picks IPv4 or IPv6 (FR-NET-13)."""
        # a CA bundle path becomes a TLS context: httpx no longer takes a path in verify
        tls: bool | ssl.SSLContext = _tls_context(verify) if isinstance(verify, str) else verify
        if self.host_overrides and transport is None:
            if self.proxy:
                raise UsageError("network.host_overrides cannot be used with a proxy")
            transport = _override_transport(tls, self.host_overrides, local_address)
        elif local_address and transport is None:
            transport = httpx.AsyncHTTPTransport(verify=tls, local_address=local_address)
        self.client_certs = list(client_certs or [])
        self._client = httpx.AsyncClient(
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
                    mounts[f"https://{host}"] = httpx.AsyncHTTPTransport(
                        verify=context,
                        local_address=local_address,
                        proxy=self._proxy_for(host.removeprefix("*.")),
                        trust_env=False,
                    )
        return mounts

    def _proxy_for(self, host: str) -> str | None:
        """The proxy the client would use for ``https://host``, so a mount keeps it."""
        if self.proxy:
            return self.proxy
        proxies = urllib.request.getproxies()
        found = proxies.get("https") or proxies.get("all")
        return found if found and not urllib.request.proxy_bypass(host) else None

    @property
    def cookies(self) -> httpx.Cookies:
        """The cookie jar of the job: server cookies are sent back (FR-NET-11)."""
        return self._client.cookies

    def save_cookies(self, path: Path) -> None:
        jar = LWPCookieJar(str(path))
        for cookie in self._client.cookies.jar:
            jar.set_cookie(cookie)
        jar.save(ignore_discard=True, ignore_expires=True)

    def load_cookies(self, path: Path) -> int:
        if not path.exists():
            return 0
        jar = LWPCookieJar(str(path))
        jar.load(ignore_discard=True, ignore_expires=True)
        count = 0
        for cookie in jar:
            self._client.cookies.jar.set_cookie(cookie)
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
            request = self._client.build_request("GET", current)
            response = await self._send_request(request, stream=True)
            try:
                if response.status_code in REDIRECT_STATUSES and "location" in response.headers:
                    redirects.append(current)
                    current = urljoin(current, response.headers["location"])
                    continue
                body = bytearray()
                async for chunk in response.aiter_bytes(CHUNK):
                    body.extend(chunk)
                    if len(body) >= max_bytes:
                        break
                return Fetched(
                    current,
                    response.status_code,
                    response.headers,
                    bytes(body[:max_bytes]),
                    redirects,
                )
            finally:
                await response.aclose()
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
    ) -> Captured:
        """One request for crawling: any status is a result, redirects are not followed.

        The body is saved to a temporary file. A body over ``max_bytes`` is cut and marked
        truncated (WARC-Truncated: length); a body that takes longer than the response
        timeout, or a stream (:attr:`Captured.is_stream`) longer than ``stream_limit``
        seconds, is cut by time (WARC-Truncated: time). ``check`` sees the response
        headers before the body: a returned reason rejects the response unread.
        ``method``, ``content`` and ``headers`` serve API calls (a GraphQL or JSON-RPC
        POST); the request body is kept in :attr:`Captured.request_body` for the WARC.
        """
        request = self._client.build_request(
            method,
            url,
            content=content,
            headers={"Accept-Encoding": "identity", **(headers or {})},
            timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
        )
        response = await self._send_request(request, stream=True, retries=retries)
        sha256 = hashlib.sha256()
        sha1 = hashlib.sha1()
        fd, name = tempfile.mkstemp(prefix="maruvan-", suffix=".body", dir=self.temp_dir)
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
            method=method,
            request_body=content,
        )
        try:
            captured.rejected = check(captured) if check is not None else None
            limit = stream_limit if stream_limit is not None and captured.is_stream else None
            limit = limit if limit is not None else self.response_timeout
            deadline = time.monotonic() + limit if limit is not None else None
            with open(fd, "wb") as out:
                if captured.rejected is None:
                    async for chunk in response.aiter_raw(CHUNK):
                        if max_bytes is not None and captured.size + len(chunk) > max_bytes:
                            chunk = chunk[: max_bytes - captured.size]
                            captured.truncated = "length"
                        captured.size += len(chunk)
                        sha256.update(chunk)
                        sha1.update(chunk)
                        out.write(chunk)
                        if captured.truncated is None and deadline and time.monotonic() > deadline:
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

    async def download(self, url: str, *, max_bytes: int | None = None) -> Exchange:
        """GET ``url`` following redirects. Redirect hops are recorded immediately."""
        redirects: list[str] = []
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            request = self._client.build_request(
                "GET", current, headers={"Accept-Encoding": "identity"}
            )
            response = await self._send_request(request, stream=True)
            try:
                if response.status_code in REDIRECT_STATUSES and "location" in response.headers:
                    body = await response.aread()
                    self._record_small(request, response, body)
                    redirects.append(current)
                    current = urljoin(current, response.headers["location"])
                    continue
                _raise_for_status(response, current)
                exchange = await self._save_body(request, response, max_bytes)
                exchange.redirects = redirects
                return exchange
            finally:
                await response.aclose()
        raise MaruvanError(f"too many redirects starting at {mask_url(url)}")

    async def _send(self, method: str, url: str) -> httpx.Response:
        # identity: sizes and digests must describe the file, not a compressed transfer
        request = self._client.build_request(method, url, headers={"Accept-Encoding": "identity"})
        response = await self._send_request(request, stream=False)
        return response

    async def _send_request(
        self, request: httpx.Request, *, stream: bool, retries: int | None = None
    ) -> httpx.Response:
        max_retries = self.retries if retries is None else retries
        attempt = 0
        while True:
            attempt += 1
            self.requests += 1
            try:
                response = await self._client.send(request, stream=stream)
            except httpx.TransportError as exc:
                if attempt > max_retries:
                    raise transport_failure(str(request.url), exc) from exc
                await self._pause(
                    self.backoff * 2 ** (attempt - 1),
                    f"network error for {mask_url(str(request.url))}: {describe_error(exc)}",
                )
                continue
            if response.status_code in RETRY_STATUSES and attempt <= max_retries:
                delay = _retry_after(response) or self.backoff * 2 ** (attempt - 1)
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

    async def _save_body(
        self, request: httpx.Request, response: httpx.Response, max_bytes: int | None
    ) -> Exchange:
        shown = mask_url(str(request.url))  # for messages and events (FR-REC-02)
        declared = response.headers.get("content-length")
        if (
            max_bytes is not None
            and declared is not None
            and declared.isdigit()
            and int(declared) > max_bytes
        ):
            raise UsageError(
                f"{shown} is {int(declared)} bytes, more than max_bytes={max_bytes}; "
                "raise the limit in the project options"
            )
        sha256 = hashlib.sha256()
        sha1 = hashlib.sha1()  # WARC-Payload-Digest style checks
        size = 0
        fd, name = tempfile.mkstemp(prefix="maruvan-", suffix=".body", dir=self.temp_dir)
        path = Path(name)
        try:
            with open(fd, "wb") as out:
                async for chunk in response.aiter_raw(CHUNK):
                    size += len(chunk)
                    if max_bytes is not None and size > max_bytes:
                        raise UsageError(
                            f"{shown} exceeds max_bytes={max_bytes}; "
                            "raise the limit in the project options"
                        )
                    sha256.update(chunk)
                    sha1.update(chunk)
                    out.write(chunk)
                    self.events.progress("download", bytes_=size, current=shown)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return Exchange(
            url=str(request.url),
            status=response.status_code,
            reason=response.reason_phrase,
            http_version=response.http_version,
            request_headers=raw_headers(request.headers),
            response_headers=raw_headers(response.headers),
            body_path=path,
            size=size,
            sha256=sha256.hexdigest(),
            sha1=sha1.hexdigest(),
            ip=self._server_ip(request, response),
        )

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


def raw_headers(headers: httpx.Headers) -> list[tuple[str, str]]:
    """Headers with their original names and order, as sent on the wire."""
    return [(name.decode("latin-1"), value.decode("latin-1")) for name, value in headers.raw]


def _raise_for_status(response: httpx.Response, url: str) -> None:
    status = response.status_code
    if status < 400:
        return
    shown = mask_url(url)  # messages reach events and logs (FR-REC-02)
    if status in (401, 403):
        raise AccessDenied(f"HTTP {status} for {shown}: access denied; check access or use a proxy")
    if status in (404, 410):
        raise Unavailable(f"HTTP {status} for {shown}: the resource is not available")
    if status == 429:
        raise Blocked(f"HTTP 429 for {shown}: the source limits requests; try again later")
    raise MaruvanError(f"HTTP {status} for {shown}")


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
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
    server cannot be reached: :class:`Unreachable`, exit code 8. A timeout or a connection
    that broke during the exchange stays a temporary network error (FR-JOB-07).
    """
    shown = mask_url(url)  # messages reach events and logs (FR-REC-02)
    if isinstance(exc, httpx.ConnectError):
        hint = (
            "; the server certificate is not trusted: set network.ca_bundle to the CA file "
            "of the site"
            if untrusted_certificate(exc)
            else ""
        )
        cause = CONNECT_CAUSES.get(error_class(exc), "")
        return Unreachable(f"cannot connect to {shown}{cause}: {describe_error(exc)}{hint}")
    return MaruvanError(f"network error for {shown}: {describe_error(exc)}")


def untrusted_certificate(exc: BaseException) -> bool:
    """The request failed because the server certificate did not verify."""
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError):
            return True
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        pending.extend(e for e in (current.__cause__, current.__context__) if e is not None)
    return False


def describe_error(exc: BaseException) -> str:
    """Text of an exception for messages; timeouts of httpx have an empty text."""
    text = str(exc).strip()
    name = type(exc).__name__
    if isinstance(exc, MaruvanError):
        return text or name
    return f"{name}: {text}" if text else name
