"""Detection: from a link to resource candidates and strategy assessments (spec section 6)."""

from __future__ import annotations

import asyncio
import re
import ssl
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import USER_AGENT
from .events import utc_now
from .http import Fetched, Head, HttpSession
from .ids import new_id
from .plugin_api import Detector, ResourceCandidate, Strategy
from .registry import discover_detectors, discover_strategies

TRACKING_PARAMS = frozenset({"fbclid", "gclid", "yclid", "_openstat", "mc_cid", "mc_eid"})
MAX_PROBE_REQUESTS = 20
PROBE_DEADLINE_S = 15.0
_TELEGRAM_HANDLE = re.compile(r"^@([A-Za-z][A-Za-z0-9_]{3,31})$")
_BARE_DOMAIN = re.compile(r"^[^\s/:@]+\.[^\s/:@]{2,}(:\d+)?(/.*)?$")
DEFAULT_PORTS = {"http": 80, "https": 443, "ftp": 21}
"""Schemes of links Maruvan accepts, with their default ports."""
WEB_SCHEMES = frozenset({"http", "https"})


class ProbeBudgetExceeded(Exception):
    pass


def normalize_url(value: str) -> str:
    """Normalize user input to an absolute URL (FR-DET-01)."""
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
    return urlunsplit((scheme, netloc, path, urlencode(query, doseq=True), ""))


@dataclass
class ProbeContext:
    """Shared state of one detection: HTTP with a request budget and a response cache."""

    http: HttpSession
    max_requests: int = MAX_PROBE_REQUESTS
    deadline: float = field(default_factory=lambda: time.monotonic() + PROBE_DEADLINE_S)
    requests: int = 0
    _cache: dict[str, Fetched | BaseException] = field(default_factory=dict)

    async def get(self, url: str, *, max_bytes: int = 2_000_000) -> Fetched:
        """GET with caching; raises the original error again on repeated calls."""
        cached = self._cache.get(url)
        if isinstance(cached, BaseException):
            raise cached
        if cached is not None:
            return cached
        if self.requests >= self.max_requests or time.monotonic() > self.deadline:
            raise ProbeBudgetExceeded(f"probe budget exhausted before {url}")
        self.requests += 1
        try:
            response = await self.http.fetch(url, max_bytes=max_bytes)
        except Exception as exc:
            self._cache[url] = exc
            raise
        self._cache[url] = response
        return response

    async def head(self, url: str) -> Head | None:
        """HEAD with identity encoding, so Content-Length is the size of the resource."""
        if self.requests >= self.max_requests or time.monotonic() > self.deadline:
            return None
        self.requests += 1
        try:
            return await self.http.head(url)
        except Exception:
            return None

    async def try_get(self, url: str, *, max_bytes: int = 2_000_000) -> Fetched | None:
        try:
            return await self.get(url, max_bytes=max_bytes)
        except Exception:
            return None


def strategy_applies(strategy_type: str, candidate_type: str) -> bool:
    """A strategy for ``website`` also applies to ``website.wordpress``."""
    return candidate_type == strategy_type or candidate_type.startswith(strategy_type + ".")


async def detect(
    value: str,
    *,
    detectors: Sequence[type[Detector]] | None = None,
    strategies: Mapping[str, type[Strategy]] | None = None,
    http: HttpSession | None = None,
) -> dict[str, Any]:
    """Recognize one link. Returns a document of the ``detection`` schema."""
    detector_classes = list(detectors) if detectors is not None else discover_detectors()
    strategy_classes = (
        dict(strategies)
        if strategies is not None
        else {e.strategy.id: e.strategy for e in discover_strategies()}
    )
    normalized = normalize_url(value)
    own_session = http is None
    session = http or HttpSession(user_agent=USER_AGENT, retries=1, backoff=0.5)
    ctx = ProbeContext(session)
    web = urlsplit(normalized).scheme in WEB_SCHEMES
    try:
        if web:
            availability, final_url = await _availability(ctx, normalized)
        else:
            # other protocols (FTP) are probed by their own detectors, not over HTTP
            availability, final_url = "available", None
        matched = [(cls, cls().match_url(normalized)) for cls in detector_classes]
        specific = [(cls, score) for cls, score in matched if score > 0 and not cls.generic]
        generic = [(cls, score) for cls, score in matched if score > 0 and cls.generic and web]
        candidates: list[ResourceCandidate] = []
        exclusive = False
        for cls, score in sorted(specific, key=lambda item: (-item[1], -item[0].priority)):
            found = await _safe_probe(cls, normalized, ctx)
            candidates.extend(found)
            # a score of 1.0 means the URL belongs to a platform (t.me, disk.yandex.ru, …):
            # generic page and site candidates would be misleading there
            exclusive = exclusive or (score >= 1.0 and bool(found))
        has_site = any(c.scope == "site" for c in candidates)
        for cls, _ in [] if exclusive else generic:
            for candidate in await _safe_probe(cls, normalized, ctx):
                if candidate.scope == "site" and has_site:
                    continue
                candidates.append(candidate)
    finally:
        if own_session:
            await session.aclose()

    if not web and not candidates:
        availability = "unreachable"
    deep = urlsplit(normalized).path not in ("", "/")
    candidates = _dedupe(candidates)
    candidates.sort(
        key=lambda c: (not (deep and c.scope in ("page", "post", "file")), -c.confidence)
    )
    return {
        "input": value,
        "normalized_url": normalized,
        "final_url": final_url,
        "detected_at": utc_now(),
        "availability": availability,
        "candidates": [_candidate_doc(c, strategy_classes) for c in candidates],
    }


def detect_sync(value: str, **kwargs: Any) -> dict[str, Any]:
    return asyncio.run(detect(value, **kwargs))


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
) -> list[dict[str, Any]]:
    """Recognize a list of links in parallel, at most ``per_host`` at a time per host.

    The result keeps the order of ``values``. A link that cannot be recognized gives
    ``{"input": ..., "error": ...}`` instead of a detection document (FR-DET-11).
    """
    if concurrency < 1 or per_host < 1:
        raise ValueError("concurrency and per_host must be at least 1")
    detector_classes = list(detectors) if detectors is not None else discover_detectors()
    strategy_classes = (
        dict(strategies)
        if strategies is not None
        else {e.strategy.id: e.strategy for e in discover_strategies()}
    )
    own_session = http is None
    session = http or HttpSession(user_agent=USER_AGENT, retries=1, backoff=0.5)
    limit = asyncio.Semaphore(concurrency)
    hosts: dict[str, asyncio.Semaphore] = {}

    async def one(value: str) -> dict[str, Any]:
        try:
            host = urlsplit(normalize_url(value)).netloc
        except ValueError as exc:
            return {"input": value, "error": str(exc)}
        host_limit = hosts.setdefault(host, asyncio.Semaphore(per_host))
        async with host_limit, limit:
            try:
                return await detect(
                    value, detectors=detector_classes, strategies=strategy_classes, http=session
                )
            except Exception as exc:  # one link must not stop the list
                return {"input": value, "error": f"{type(exc).__name__}: {exc}"}

    try:
        return list(await asyncio.gather(*(one(value) for value in values)))
    finally:
        if own_session:
            await session.aclose()


def detect_many_sync(values: Sequence[str], **kwargs: Any) -> list[dict[str, Any]]:
    return asyncio.run(detect_many(values, **kwargs))


async def _availability(ctx: ProbeContext, url: str) -> tuple[str, str | None]:
    try:
        response = await ctx.get(url)
    except ProbeBudgetExceeded:
        return "available", None
    except Exception as exc:  # the HTTP layer wraps transport errors (Unreachable)
        return ("tls_error" if _tls_failure(exc) else "unreachable"), None
    if response.status in (404,):
        return "not_found", response.url
    if response.status == 410:
        return "gone", response.url
    # 402: some bot checks answer so; 429: rate limited
    if response.status in (401, 402, 403, 429, 451):
        return "blocked", response.url
    if response.status >= 500:
        return "unreachable", response.url
    if response.redirects:
        return "redirected", response.url
    return "available", response.url


AVAILABILITY_HINTS = {
    "not_found": "the address answers 404: the page does not exist",
    "gone": "the address answers 410: the resource was deleted",
    "blocked": (
        "the site refuses access (HTTP 401, 403, 429 or 451): a login, a bot check or a rate limit"
    ),
    "unreachable": "the server cannot be reached or answers with a server error (HTTP 5xx)",
    "tls_error": (
        "the TLS connection failed: the certificate is not trusted or the handshake broke; "
        "for a private CA set network.ca_bundle in the project"
    ),
}
"""Explanations of availability values for people (FR-DET-08)."""
PROXY_HINT = (
    "if the site blocks your network, try again through a proxy: HTTPS_PROXY for detect, "
    "network.proxy in the project for run"
)


def _tls_failure(exc: BaseException) -> bool:
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        text = str(current).lower()
        if isinstance(current, ssl.SSLError) or "ssl" in text or "certificate" in text:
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


def _dedupe(candidates: list[ResourceCandidate]) -> list[ResourceCandidate]:
    seen: dict[tuple[str, str, str], ResourceCandidate] = {}
    for candidate in candidates:
        key = (candidate.resource_type, candidate.scope, candidate.canonical_url)
        if key not in seen or seen[key].confidence < candidate.confidence:
            seen[key] = candidate
    return list(seen.values())


def _candidate_doc(
    candidate: ResourceCandidate, strategies: Mapping[str, type[Strategy]]
) -> dict[str, Any]:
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
            "pros": result.pros,
            "cons": result.cons,
            "warnings": result.warnings,
            "requires": result.requires,
        }
        if result.estimate:
            doc["estimate"] = result.estimate
        assessments.append(doc)
    if assessments:
        best = max(assessments, key=lambda a: a["score"])
        best["recommended"] = True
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
