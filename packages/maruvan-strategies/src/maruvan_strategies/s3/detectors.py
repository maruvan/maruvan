"""Detector of public S3 buckets: known hosts and any server that answers like S3."""

from __future__ import annotations

from typing import ClassVar
from urllib.parse import urlsplit

from maruvan_core.detect import ProbeContext, make_candidate
from maruvan_core.plugin_api import ResourceCandidate

from .bucket import MAX_LISTING_BYTES, NotAListing, known_style, parse_error, parse_listing, resolve

S3_ERROR_CODES = frozenset({"NoSuchKey", "NoSuchBucket", "AccessDenied", "AllAccessDisabled"})


class S3Detector:
    id: ClassVar[str] = "s3"
    priority: ClassVar[int] = 85
    generic: ClassVar[bool] = False

    def match_url(self, url: str) -> float:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            return 0.0
        # known hosts belong to S3; any other server may be MinIO or Ceph: the answer tells
        return 1.0 if known_style(parts.hostname or "") else 0.2

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        known = known_style(urlsplit(url).hostname or "") is not None
        response = await ctx.try_get(url, max_bytes=MAX_LISTING_BYTES)
        if response is None:
            return []
        looks_like_s3 = False
        try:
            parse_listing(response.body)
            looks_like_s3 = True
        except NotAListing:
            error = parse_error(response.body)
            looks_like_s3 = error is not None and error.code in S3_ERROR_CODES
        # an empty object at a path ending in / is a folder marker made by S3 consoles
        marker = response.status == 200 and not response.body and url.endswith("/")
        if response.status == 200 and not (looks_like_s3 or marker):
            return []  # an object or a web page: other detectors handle it
        if not (looks_like_s3 or marker or known):
            return []

        async def fetch(listing_url: str) -> tuple[int, bytes]:
            fetched = await ctx.get(listing_url, max_bytes=MAX_LISTING_BYTES)
            return fetched.status, fetched.body

        try:
            ref, page = await resolve(url, fetch)
        except NotAListing:
            return []
        title = f"{ref.name}/{ref.prefix}" if ref.prefix else ref.name
        return [
            make_candidate(
                "storage.s3",
                "folder",
                url,
                confidence=0.95,
                title=title,
                platform="s3",
                evidence=[f"public listing of bucket {ref.name} ({ref.style} style)"],
                access={"level": "public"},
                estimate={} if page.truncated or page.objects else {"files": 0},
                attributes={
                    "bucket": ref.name,
                    "prefix": ref.prefix,
                    "style": ref.style,
                    "base": ref.base,
                },
            )
        ]


__all__ = ["S3Detector"]
