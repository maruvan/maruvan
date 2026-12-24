"""The public REST API of Yandex Disk (``cloud-api.yandex.net/v1/disk/public/``).

Public resources need no authorization: the reference of the public methods says the OAuth
token and the ``Authorization`` header are not given in such requests, and ydiskarc sends
none. Maruvan never sends a token of its user for someone else's public resource.

``GET public/resources?public_key=<link>&path=<path>&limit=<n>&offset=<k>`` describes a file
or a folder; a folder lists its items in ``_embedded`` (``items``, ``total``). Paths are
relative to the public resource: ``/`` is the link itself, ``/Docs/a.pdf`` a file inside it.
Every exchange goes to ``data/api/yadisk-api-*.warc.gz``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, ClassVar
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from maruvan_core.context import JobContext
from maruvan_core.errors import AccessDenied, Blocked, MaruvanError, Unavailable, UsageError
from maruvan_core.http import Captured, refusal

from ..detectors import _YANDEX_HOSTS

API_BASE = "https://cloud-api.yandex.net/v1/disk"
PAGE_SIZE = 1000
"""Items asked per listing request; ydiskarc 1.1 asks the same, but only once per folder."""
MAX_RESPONSE_BYTES = 50_000_000
DEFAULT_RPS = 2.0
WARC_PREFIX = "yadisk-api"


def public_link(url: str) -> str:
    """The public link of a resource, as the API takes it in ``public_key``.

    Accepts ``https://disk.yandex.ru/d/<key>``, ``/i/<key>`` (and other Yandex Disk domains,
    ``disk.360.yandex.ru`` of Yandex 360 too) and short ``https://yadi.sk/...`` links. A link
    to a folder inside a public folder (``/d/<key>/<path>``) is refused: ydiskarc saves a whole
    public resource.
    """
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not _YANDEX_HOSTS.match(host):
        raise UsageError(f"not a public link of Yandex Disk (https://disk.yandex.ru/d/...): {url}")
    path = parts.path.rstrip("/")
    segments = [s for s in path.split("/") if s]
    if host != "yadi.sk":
        if len(segments) < 2 or segments[0] not in ("d", "i"):
            raise UsageError(
                f"not a public link of Yandex Disk (https://disk.yandex.ru/d/<key>): {url}"
            )
        if len(segments) > 2:
            raise UsageError(
                f"{url} points to a folder inside a public folder; give the link of the public "
                f"folder itself (https://{host}/{segments[0]}/{segments[1]}): the whole "
                "public resource is saved"
            )
    elif not segments:
        raise UsageError(f"not a public link of Yandex Disk: {url}")
    return urlunsplit(("https", host, path, parts.query, ""))


def item_url(link: str, path: str) -> str:
    """Web address of an item inside a public folder: the link plus its path."""
    if path in ("", "/"):
        return link
    return link + quote(path, safe="/")


@dataclass
class ApiResponse:
    url: str
    status: int
    document: dict[str, Any] | None
    record: dict[str, str]
    """``file`` and ``response`` of the WARC record; empty when not recorded."""

    @property
    def error(self) -> str:
        """``DiskNotFoundError: Resource not found.`` from the error body, or the status."""
        doc = self.document or {}
        name = doc.get("error")
        text = doc.get("description") or doc.get("message")
        if name or text:
            return ": ".join(str(p) for p in (name, text) if p)
        return f"HTTP {self.status}"


class PublicApi:
    """Paced requests to the public API, recorded in WARC when a recorder is open."""

    base: ClassVar[str] = API_BASE
    """Root of the API; tests point it at a local server."""

    def __init__(self, ctx: JobContext, *, record: bool = True) -> None:
        self.ctx = ctx
        self.record_enabled = record
        rps = float(ctx.network.get("per_host_rps") or DEFAULT_RPS)
        self.interval = 1.0 / rps if rps > 0 else 0.0
        self.requests = 0

    async def _turn(self, url: str) -> None:
        """The turn of the host of ``url``, shared with all of Maruvan (FR-NET-15)."""
        await self.ctx.pace(url, self.interval)

    def _record(self, captured: Captured) -> dict[str, str]:
        recorder = self.ctx.recorder
        if recorder is None or not self.record_enabled:
            return {}
        with captured.body_path.open("rb") as payload:
            return recorder.write_exchange(
                method=captured.method,
                url=captured.url,
                request_headers=captured.request_headers,
                status=captured.status,
                reason=captured.reason,
                http_version=captured.http_version,
                response_headers=captured.response_headers,
                payload=payload,
                payload_length=captured.size,
                truncated=captured.truncated,
                ip_address=captured.ip,
            )

    async def get(self, method: str, params: dict[str, str | int]) -> ApiResponse:
        """``GET <base>/public/<method>?<params>`` without an ``Authorization`` header."""
        url = f"{self.base}/public/{method}?{urlencode(params, quote_via=quote)}"
        await self._turn(url)
        self.requests += 1
        captured = await self.ctx.http.capture(
            url, max_bytes=MAX_RESPONSE_BYTES, headers={"Accept": "application/json"}
        )
        try:
            record = self._record(captured)
            with captured.body_path.open("rb") as fh:
                body = fh.read()
        finally:
            captured.body_path.unlink(missing_ok=True)
        document: dict[str, Any] | None = None
        try:
            parsed = json.loads(body.decode("utf-8", errors="replace")) if body else None
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            document = parsed
        if captured.truncated:
            raise MaruvanError(
                f"the API answer for {url} is larger than {MAX_RESPONSE_BYTES} bytes"
            )
        return ApiResponse(captured.url, captured.status, document, record)

    async def resource(
        self, link: str, path: str | None = None, *, limit: int | None = None, offset: int = 0
    ) -> ApiResponse:
        params: dict[str, str | int] = {"public_key": link}
        if path not in (None, "", "/"):
            params["path"] = str(path)
        params["limit"] = limit or PAGE_SIZE
        if offset:
            params["offset"] = offset
        return await self.get("resources", params)


def raise_for(response: ApiResponse, link: str, *, proxied: bool = False) -> dict[str, Any]:
    """The document of a successful answer; otherwise the error of its class (FR-JOB-07)."""
    if response.status == 200 and response.document is not None:
        return response.document
    status = response.status
    if status == 200:
        raise MaruvanError(f"{link}: the API answered with something other than JSON")
    if status == 451 or (status == 403 and response.document is None):
        raise refusal(response.url, status, proxied=proxied)  # not an answer of the API
    if status in (401, 403):
        raise AccessDenied(
            f"{link}: the public API refuses access ({response.error}); the owner may have "
            "forbidden downloads, and Maruvan does not go around it"
        )
    if status in (404, 410):
        raise Unavailable(f"{link}: the resource is not available ({response.error})")
    if status == 429:
        raise Blocked(f"{link}: the API limits requests ({response.error}); try again later")
    raise MaruvanError(f"{link}: the public API answered HTTP {status} ({response.error})")


__all__ = [
    "API_BASE",
    "PAGE_SIZE",
    "WARC_PREFIX",
    "ApiResponse",
    "PublicApi",
    "item_url",
    "public_link",
    "raise_for",
]
