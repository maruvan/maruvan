"""Detector of videos, channels and playlists by their addresses (ADR-0062)."""

from __future__ import annotations

import json
from typing import Any, ClassVar
from urllib.parse import quote

from maruvan_core.detect import ProbeContext, make_candidate
from maruvan_core.plugin_api import ResourceCandidate

from ..detectors import PageInfo
from .addresses import CHANNEL, SCOPES, Place, places_of

OEMBED = "https://www.youtube.com/oembed?format=json&url="
"""The name of a video or a playlist, and whether everybody may see it."""


class VideoDetector:
    id: ClassVar[str] = "video"
    priority: ClassVar[int] = 82
    generic: ClassVar[bool] = False

    def match_url(self, url: str) -> float:
        return 1.0 if places_of(url) else 0.0

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        places = places_of(url)
        found = []
        for number, place in enumerate(places):
            title, access = await _look(place, url, ctx, first=not number)
            found.append(
                make_candidate(
                    place.resource_type,
                    SCOPES[place.resource_type],
                    place.url,
                    confidence=0.97 if not number else 0.7,
                    title=title,
                    platform="video",
                    evidence=[f"an address of {place.title}"],
                    access=access,
                    attributes={"service": place.service},
                )
            )
        return found


async def _look(
    place: Place, url: str, ctx: ProbeContext, *, first: bool
) -> tuple[str | None, dict[str, Any]]:
    """The title and the access, as far as the site tells them without yt-dlp."""
    if place.service == "youtube" and place.resource_type != CHANNEL:
        answer = await ctx.try_get(OEMBED + quote(place.url, safe=""))
        if answer is None or answer.status != 200:
            # it refuses a private video, and also one that other sites may not show
            absent = answer is not None and answer.status == 404
            return None, {"level": "unavailable"} if absent else {}
        try:
            title = json.loads(answer.text).get("title")
        except (AttributeError, ValueError):
            title = None
        return title if isinstance(title, str) else None, {"level": "public"}
    page = await ctx.try_get(url) if first else None
    if page is None or page.status >= 400:
        return None, {}
    info = PageInfo.parse(page.text)
    return info.meta.get("og:title") or info.title, {"level": "public"}


__all__ = ["VideoDetector"]
