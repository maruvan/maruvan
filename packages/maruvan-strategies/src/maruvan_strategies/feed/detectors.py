"""Detector of RSS and Atom feeds and podcasts (ADR-0058)."""

from __future__ import annotations

from typing import Any, ClassVar
from urllib.parse import urlsplit

from maruvan_core.detect import ProbeContext, make_candidate
from maruvan_core.plugin_api import ResourceCandidate

from .document import NotAFeed, looks_like_feed, parse_feed

PROBE_BYTES = 2_000_000


class FeedDetector:
    id: ClassVar[str] = "feed"
    priority: ClassVar[int] = 84
    generic: ClassVar[bool] = False

    def match_url(self, url: str) -> float:
        # the address of a feed tells nothing: its content does
        return 0.25 if urlsplit(url).scheme in ("http", "https") else 0.0

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        response = await ctx.try_get(url, max_bytes=PROBE_BYTES)
        if response is None or response.status != 200 or not looks_like_feed(response.body):
            return []
        try:
            feed = parse_feed(response.body, response.headers.get("content-type"), response.url)
        except NotAFeed:
            return []
        media = {medium.key: medium for entry in feed.entries for medium in entry.media}
        sizes = [medium.size for medium in media.values()]
        estimate: dict[str, Any] = {}
        # of a longer feed only its beginning was read, or its first page
        if feed.problem is None and feed.older is None:
            estimate = {"posts": len(feed.entries), "files": len(media)}
            if None not in sizes:
                estimate["bytes"] = sum(size or 0 for size in sizes)
        evidence = [f"{feed.format} with {len(feed.entries)} entries in its first page"]
        if media:
            evidence.append(f"{len(media)} attached files")
        if feed.older is not None:
            evidence.append("the feed names a page with older entries")
        return [
            make_candidate(
                "feed.podcast" if feed.podcast else "feed",
                "channel",
                url,
                confidence=0.97,
                title=feed.title,
                platform="feed",
                evidence=evidence,
                access={"level": "public"},
                estimate=estimate,
                attributes={"format": feed.format, **({"site": feed.url} if feed.url else {})},
            )
        ]


__all__ = ["FeedDetector"]
