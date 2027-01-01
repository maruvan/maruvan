"""Addresses of video sites: what one names, and how it is written (ADR-0062, item 1).

Only the sites that Maruvan recognises by the address alone. yt-dlp reads many more: a project of
the type ``video`` with the strategy ``video.ytdlp`` can have any address that it knows.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, urlsplit

VIDEO, CHANNEL, PLAYLIST = "video", "video.channel", "video.playlist"
SCOPES = {VIDEO: "file", CHANNEL: "channel", PLAYLIST: "playlist"}


@dataclass(frozen=True)
class Place:
    """What an address of a video site names."""

    resource_type: str
    url: str
    """Without what only tracks or plays, such as ``si`` and ``t``."""
    service: str
    title: str
    """The name of the service."""


Parts = tuple[str, ...]
Query = dict[str, str]
Found = tuple[str, str] | None
"""The resource type and the address."""

YOUTUBE_TABS = frozenset({"videos", "shorts", "streams", "podcasts", "playlists"})
MIXES = ("RD", "UL", "WL", "LL", "LM")
"""Lists that YouTube makes for the one who looks at them."""
_YOUTUBE_ID = re.compile(r"[\w-]{11}")
_VK_VIDEO = re.compile(r"(?:video|clip)(-?\d+_\d+)")
_VK_LIST = re.compile(r"-?\d+_-?\d+")
_HEX = re.compile(r"[0-9a-f]{32}")
_TWITCH_PAGES = frozenset({"directory", "downloads", "jobs", "p", "search", "settings", "turbo"})
_VIMEO_PAGES = frozenset(
    [
        "about",
        "blog",
        "categories",
        "create",
        "enterprise",
        "features",
        "for-hire",
        "help",
        "join",
        "log_in",
        "login",
        "manage",
        "ondemand",
        "ott",
        "search",
        "settings",
        "solutions",
        "stock",
        "upgrade",
        "upload",
        "watch",
        "watchlater",
    ]
)
_DAILYMOTION_PAGES = frozenset({"embed", "explore", "feed", "legal", "search", "signin", "upload"})


def _youtube(parts: Parts, query: Query) -> Found:
    base = "https://www.youtube.com"
    first, second = (*parts, "", "")[:2]
    video = second if first in ("shorts", "live", "embed", "v", "e") else ""
    if first == "watch":
        video = query.get("v", "")
    if _YOUTUBE_ID.fullmatch(video) and video != "videoseries":
        return VIDEO, f"{base}/watch?v={video}"
    if first in ("playlist", "embed") and query.get("list"):
        return PLAYLIST, f"{base}/playlist?list={quote(query['list'])}"
    if first.startswith("@") and len(first) > 1:
        name, tab = first, second
    elif first in ("channel", "c", "user") and second:
        name, tab = f"{first}/{second}", (*parts, "")[2] if len(parts) > 2 else ""
    else:
        return None
    return CHANNEL, f"{base}/{name}" + (f"/{tab}" if tab in YOUTUBE_TABS else "")


def _short_youtube(parts: Parts, query: Query) -> Found:
    return _youtube(("watch",), {"v": parts[0]}) if parts else None


def _vk_video(parts: Parts, query: Query) -> Found:
    """vkvideo.ru: all of it is about videos."""
    base = "https://vkvideo.ru"
    if (found := _vk(parts, query)) is not None:
        return found
    if parts and parts[0] == "playlist" and len(parts) > 1 and _VK_LIST.fullmatch(parts[1]):
        return PLAYLIST, f"{base}/playlist/{parts[1]}"
    if parts and parts[0].startswith("@") and len(parts[0]) > 1:
        return CHANNEL, f"{base}/{parts[0]}"
    return None


def _vk(parts: Parts, query: Query) -> Found:
    """vk.com: a video, and nothing else of the network."""
    last = parts[-1] if parts else ""
    found = _VK_VIDEO.fullmatch(last) or _VK_VIDEO.match(query.get("z", ""))
    if found is None:
        return None
    # the key of a video that only its link opens
    key = f"?list={quote(query['list'])}" if query.get("list") and "z" not in query else ""
    return VIDEO, f"https://vkvideo.ru/video{found[1]}{key}"


def _rutube(parts: Parts, query: Query) -> Found:
    base = "https://rutube.ru"
    hashes = [part for part in parts if _HEX.fullmatch(part)]
    if hashes and parts[0] in ("video", "shorts", "play", "embed"):
        if "private" in parts:
            key = f"?p={quote(query['p'])}" if query.get("p") else ""
            return VIDEO, f"{base}/video/private/{hashes[0]}/{key}"
        return VIDEO, f"{base}/video/{hashes[0]}/"
    if len(parts) < 2:
        return None
    if parts[0] in ("channel", "u"):
        return CHANNEL, f"{base}/{parts[0]}/{parts[1]}/"
    if parts[0] == "plst" and parts[1].isdigit():
        return PLAYLIST, f"{base}/plst/{parts[1]}/"
    return None


def _ok(parts: Parts, query: Query) -> Found:
    if len(parts) > 1 and parts[0] in ("video", "videoembed", "live") and parts[1].isdigit():
        return VIDEO, f"https://ok.ru/video/{parts[1]}"
    return None


def _vimeo(parts: Parts, query: Query) -> Found:
    base = "https://vimeo.com"
    if not parts:
        return None
    if parts[0] == "video" and len(parts) > 1 and parts[1].isdigit():  # player.vimeo.com
        key = query.get("h")
        return VIDEO, f"{base}/{parts[1]}" + (f"/{quote(key)}" if key else "")
    if parts[0].isdigit():
        # the second part is the key of a video that only its link opens
        key = parts[1] if len(parts) > 1 and re.fullmatch(r"[0-9a-f]{6,}", parts[1]) else None
        return VIDEO, f"{base}/{parts[0]}" + (f"/{key}" if key else "")
    if parts[0] in ("channels", "groups", "album", "showcase") and len(parts) > 1:
        if parts[-1].isdigit() and len(parts) > 2:
            return VIDEO, f"{base}/{parts[-1]}"
        kind = CHANNEL if parts[0] in ("channels", "groups") else PLAYLIST
        return kind, f"{base}/{parts[0]}/{parts[1]}"
    if parts[0] in _VIMEO_PAGES or (len(parts) > 1 and parts[1] != "videos"):
        return None
    return CHANNEL, f"{base}/{parts[0]}/videos"


def _dailymotion(parts: Parts, query: Query) -> Found:
    base = "https://www.dailymotion.com"
    if not parts:
        return None
    if "video" in parts[:-1]:
        name = parts[parts.index("video") + 1].partition("_")[0]
        return VIDEO, f"{base}/video/{name}"
    if parts[0] == "playlist" and len(parts) > 1:
        return PLAYLIST, f"{base}/playlist/{parts[1]}"
    if len(parts) == 1 and parts[0] not in _DAILYMOTION_PAGES and len(parts[0]) > 2:
        return CHANNEL, f"{base}/{parts[0]}"
    return None


def _short_dailymotion(parts: Parts, query: Query) -> Found:
    return _dailymotion(("video", parts[0]), query) if parts else None


def _twitch(parts: Parts, query: Query) -> Found:
    base = "https://www.twitch.tv"
    if not parts or parts[0] in _TWITCH_PAGES:
        return None
    if parts[0] == "videos":
        return (VIDEO, f"{base}/videos/{parts[1]}") if len(parts) > 1 else None
    if len(parts) > 2 and parts[1] == "clip":
        return VIDEO, f"https://clips.twitch.tv/{parts[2]}"
    return CHANNEL, f"{base}/{parts[0]}/videos"


def _twitch_clip(parts: Parts, query: Query) -> Found:
    return (VIDEO, f"https://clips.twitch.tv/{parts[0]}") if parts else None


Reader = Callable[[Parts, Query], Found]
_SITES: tuple[tuple[str, str, Reader, tuple[str, ...]], ...] = (
    (
        *("youtube", "YouTube", _youtube),
        ("youtube.com", "m.youtube.com", "music.youtube.com", "youtube-nocookie.com"),
    ),
    ("youtube", "YouTube", _short_youtube, ("youtu.be",)),
    ("vk", "VK Video", _vk_video, ("vkvideo.ru", "m.vkvideo.ru")),
    ("vk", "VK Video", _vk, ("vk.com", "m.vk.com", "vk.ru", "m.vk.ru")),
    ("rutube", "RuTube", _rutube, ("rutube.ru",)),
    ("ok", "OK.ru", _ok, ("ok.ru", "m.ok.ru")),
    ("vimeo", "Vimeo", _vimeo, ("vimeo.com", "player.vimeo.com")),
    ("dailymotion", "Dailymotion", _dailymotion, ("dailymotion.com", "geo.dailymotion.com")),
    ("dailymotion", "Dailymotion", _short_dailymotion, ("dai.ly",)),
    ("twitch", "Twitch", _twitch, ("twitch.tv", "m.twitch.tv")),
    ("twitch", "Twitch", _twitch_clip, ("clips.twitch.tv",)),
)
_HOSTS = {host: (service, title, read) for service, title, read, hosts in _SITES for host in hosts}


def places_of(url: str) -> list[Place]:
    """What an address names, the likeliest first; nothing for an address of another site, or of a
    page of a video site that has no videos of its own."""
    try:
        split = urlsplit(url)
        host = (split.hostname or "").rstrip(".").lower().removeprefix("www.")
        query = {name: values[0] for name, values in parse_qs(split.query).items()}
    except ValueError:
        return []
    known = _HOSTS.get(host)
    if known is None or split.scheme not in ("http", "https"):
        return []
    service, title, read = known
    parts = tuple(part for part in split.path.split("/") if part)
    found = [read(parts, query)]
    listed = query.get("list", "")
    of_video = service == "youtube" and found[0] is not None and found[0][0] == VIDEO
    if of_video and listed and not listed.startswith(MIXES):
        # the video was opened from a list
        found.append(_youtube(("playlist",), {"list": listed}))
    return [Place(one[0], one[1], service, title) for one in found if one is not None]


__all__ = ["CHANNEL", "PLAYLIST", "SCOPES", "VIDEO", "Place", "places_of"]
