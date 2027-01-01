"""Addresses of video sites and their detection (ADR-0062)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from maruvan_core.detect import ProbeContext
from maruvan_core.drafts import choose
from maruvan_strategies.video.addresses import places_of
from maruvan_strategies.video.detectors import VideoDetector

YT = "https://www.youtube.com"
HASH = "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize(
    ("url", "kind", "canonical"),
    [
        (f"{YT}/watch?v=dQw4w9WgXcQ&t=42&si=abc", "video", f"{YT}/watch?v=dQw4w9WgXcQ"),
        ("https://youtu.be/dQw4w9WgXcQ?si=abc", "video", f"{YT}/watch?v=dQw4w9WgXcQ"),
        ("https://m.youtube.com/shorts/dQw4w9WgXcQ", "video", f"{YT}/watch?v=dQw4w9WgXcQ"),
        (f"{YT}/live/dQw4w9WgXcQ", "video", f"{YT}/watch?v=dQw4w9WgXcQ"),
        (
            "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ",
            "video",
            f"{YT}/watch?v=dQw4w9WgXcQ",
        ),
        (f"{YT}/@night", "video.channel", f"{YT}/@night"),
        (f"{YT}/@night/featured", "video.channel", f"{YT}/@night"),
        (f"{YT}/@night/shorts", "video.channel", f"{YT}/@night/shorts"),
        (f"{YT}/channel/UC123/videos?x=1", "video.channel", f"{YT}/channel/UC123/videos"),
        (f"{YT}/playlist?list=PL1&si=2", "video.playlist", f"{YT}/playlist?list=PL1"),
        ("https://vk.com/video-22_456", "video", "https://vkvideo.ru/video-22_456"),
        ("https://vk.com/wall-1_2?z=video-22_456%2Fab", "video", "https://vkvideo.ru/video-22_456"),
        (
            "https://vk.com/video-22_456?list=ln-Ab1",
            "video",
            "https://vkvideo.ru/video-22_456?list=ln-Ab1",
        ),
        ("https://vkvideo.ru/@night", "video.channel", "https://vkvideo.ru/@night"),
        ("https://vkvideo.ru/playlist/-2_3", "video.playlist", "https://vkvideo.ru/playlist/-2_3"),
        (f"https://rutube.ru/video/{HASH}/?r=a", "video", f"https://rutube.ru/video/{HASH}/"),
        (
            f"https://rutube.ru/video/private/{HASH}/?p=key",
            "video",
            f"https://rutube.ru/video/private/{HASH}/?p=key",
        ),
        ("https://rutube.ru/channel/23/videos/", "video.channel", "https://rutube.ru/channel/23/"),
        ("https://rutube.ru/plst/77/", "video.playlist", "https://rutube.ru/plst/77/"),
        ("https://ok.ru/video/1234", "video", "https://ok.ru/video/1234"),
        ("https://vimeo.com/76979871", "video", "https://vimeo.com/76979871"),
        ("https://player.vimeo.com/video/7?h=ab12cd34", "video", "https://vimeo.com/7/ab12cd34"),
        ("https://vimeo.com/channels/staffpicks/7", "video", "https://vimeo.com/7"),
        ("https://vimeo.com/showcase/5", "video.playlist", "https://vimeo.com/showcase/5"),
        ("https://vimeo.com/night", "video.channel", "https://vimeo.com/night/videos"),
        ("https://dai.ly/x8abc", "video", "https://www.dailymotion.com/video/x8abc"),
        ("https://www.twitch.tv/videos/12", "video", "https://www.twitch.tv/videos/12"),
        ("https://www.twitch.tv/night", "video.channel", "https://www.twitch.tv/night/videos"),
        ("https://clips.twitch.tv/Slug", "video", "https://clips.twitch.tv/Slug"),
    ],
)
def test_fr_det_01_what_an_address_names(url: str, kind: str, canonical: str) -> None:
    place = places_of(url)[0]
    assert (place.resource_type, place.url) == (kind, canonical)
    assert places_of(canonical)[0] == place  # the address of a project means the same


@pytest.mark.parametrize(
    "url",
    [
        f"{YT}/",
        f"{YT}/feed/trending",
        f"{YT}/watch?v=short",
        "https://vk.com/night",
        "https://ok.ru/group/12",
        "https://vimeo.com/blog/post/x",
        "https://rutube.ru/info/about",
        "https://www.twitch.tv/directory/game",
        "https://notyoutube.com/watch?v=dQw4w9WgXcQ",
        "ftp://youtube.com/@night",
        "https://[broken/watch",
    ],
)
def test_other_pages_are_no_videos(url: str) -> None:
    assert places_of(url) == [] and VideoDetector().match_url(url) == 0.0


def test_a_video_that_was_opened_from_a_list() -> None:
    url = f"{YT}/watch?v=dQw4w9WgXcQ&list="
    assert [one.resource_type for one in places_of(f"{url}PL1")] == ["video", "video.playlist"]
    assert len(places_of(f"{url}RDdQw4w9WgXcQ")) == 1  # YouTube makes it for who looks at it


class Site:
    """The answers of a probe."""

    def __init__(self, answers: dict[str, tuple[int, str]]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    async def try_get(self, url: str, **_: Any) -> Any:
        self.asked.append(url)
        found = self.answers.get(httpx.URL(url).host)
        if found is None:
            return None

        class Answer:
            status, text = found

        return Answer()


async def _probe(url: str, **answers: tuple[int, str]) -> list[Any]:
    site = Site({name.replace("_", "."): value for name, value in answers.items()})
    context: ProbeContext = site  # type: ignore[assignment]
    return await VideoDetector().probe(url, context)


def probe(url: str, **answers: tuple[int, str]) -> list[Any]:
    return asyncio.run(_probe(url, **answers))


def test_fr_det_02_the_title_and_the_access() -> None:
    url = f"{YT}/watch?v=dQw4w9WgXcQ"
    [found] = probe(url, www_youtube_com=(200, '{"title": "A talk"}'))
    assert (found.title, found.scope, found.platform) == ("A talk", "file", "video")
    assert found.access == {"level": "public"} and found.attributes == {"service": "youtube"}
    [found] = probe(url, www_youtube_com=(404, "Not Found"))
    assert found.access == {"level": "unavailable"}
    [found] = probe(url, www_youtube_com=(401, "Unauthorized"))
    assert found.title is None and found.access == {}
    page = "<title>x</title><meta property='og:title' content='Night talks'>"
    [found] = probe(f"{YT}/@night", www_youtube_com=(200, page))
    assert (found.title, found.resource_type) == ("Night talks", "video.channel")
    [found] = probe("https://ok.ru/video/12")
    assert found.title is None and found.confidence == 0.97


def test_the_scope_page_is_the_video() -> None:
    [found] = probe("https://ok.ru/video/12")
    strategies = [{"strategy_id": "video.ytdlp", "score": 0.9}]
    candidate = {**found.model_dump(), "strategies": strategies}
    detection = {"candidates": [candidate], "normalized_url": "https://ok.ru/video/12"}
    assert choose(detection, scope="page").strategy_id == "video.ytdlp"
