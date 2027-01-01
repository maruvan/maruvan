"""The documents of yt-dlp: what of them goes into a capture, and what a list names (ADR-0062).

``info.json`` of yt-dlp has more than an archive may keep: signed addresses of the formats, which
have the IP address of the user in them and stop working after hours, the headers of the requests
and, with a login, cookies. :func:`cleaned` takes them out.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from maruvan_core.warc import mask_url

LISTS = frozenset({"playlist", "multi_video"})
"""``_type`` of a document that names videos."""
MOST_OF_DAILYMOTION = 1000
"""Its API gives no more entries of a list, also of a user with 150,000 videos."""
SECRET = frozenset({"cookies", "http_headers", "http_post_data", "downloader_options"})
OF_THE_RUN = frozenset(
    {
        "requested_downloads",
        "requested_formats",
        "requested_subtitles",
        "requested_entries",
        "filepath",
        "_filename",
        "filename",
        "infojson_filename",
        "original_url",
    }
)
"""What yt-dlp notes about its own run; some of it names folders of the user."""
SHORT_LIVED = frozenset(
    {"url", "urls", "manifest_url", "fragments", "fragment_base_url", "player_url", "data"}
)
"""Of a format or a subtitle: addresses that stop working soon."""
FILES = frozenset({"formats", "subtitles", "automatic_captions"})
NOT_SPOKEN = frozenset({"live_chat", "danmaku", "rechat"})
"""What yt-dlp gives among the subtitles and is none: the chat of a broadcast."""


def is_list(info: Mapping[str, Any]) -> bool:
    return info.get("_type") in LISTS


def cleaned(info: Mapping[str, Any]) -> dict[str, Any]:
    """The document as it goes into the package."""
    # a video with one format has the address of the file itself
    dropped = SHORT_LIVED if "formats" in info and not is_list(info) else frozenset()
    return {
        key: _clean(value, short_lived=key in FILES)
        for key, value in info.items()
        if key not in dropped and _stays(key)
    }


def _stays(key: str) -> bool:
    return not key.startswith("__") and key not in SECRET and key not in OF_THE_RUN


def _clean(value: Any, *, short_lived: bool = False) -> Any:
    if isinstance(value, dict):
        if value.get("_type") == "video" or "formats" in value:
            return cleaned(value)
        return {
            key: _clean(part, short_lived=short_lived)
            for key, part in value.items()
            if _stays(key) and not (short_lived and key in SHORT_LIVED)
        }
    if isinstance(value, list):
        return [_clean(part, short_lived=short_lived) for part in value]
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        return mask_url(value)
    return value


def service_of(info: Mapping[str, Any]) -> str | None:
    """The part of yt-dlp that read it, such as ``Youtube``: it names the site."""
    found = info.get("extractor_key") or info.get("ie_key")
    return str(found) if found else None


def key_of(info: Mapping[str, Any], other: str) -> str:
    """The ``native_id`` of a video or a list: ``youtube:ID``, as the download archive of yt-dlp
    names it; ``other`` when the document has no id."""
    service, number = service_of(info), info.get("id")
    if service and number not in (None, ""):
        return f"{service.lower()}:{number}"
    return other


def _number_of(info: Mapping[str, Any]) -> Any:
    """The id of a list. YouTube names a channel by its handle, and every tab in it by the id of the
    channel: the id, because the owner can change the handle."""
    number, channel = info.get("id"), info.get("channel_id")
    return channel if channel and number == info.get("uploader_id") else number


def cut_short(info: Mapping[str, Any]) -> bool:
    """Whether a list has as many entries as the site gives at most, without a word about more."""
    if not (service_of(info) or "").lower().startswith("dailymotion"):
        return False
    return len(info.get("entries") or ()) >= MOST_OF_DAILYMOTION


def address_of(info: Mapping[str, Any]) -> str | None:
    """The page of a video or of a list: http(s), or nothing. Of an entry that is only named it is
    ``url``; of one with formats ``url`` is a file."""
    named = str(info.get("_type") or "").startswith("url")
    for name in ("url", "webpage_url") if named else ("webpage_url", "original_url"):
        value = info.get(name)
        if isinstance(value, str) and _scheme(value) in ("http", "https"):
            return value
    return None


def _scheme(url: str) -> str:
    try:
        return urlsplit(url).scheme
    except ValueError:
        return ""


def moment_of(info: Mapping[str, Any]) -> dt.datetime | None:
    """When a video was published: to the second when the site says so, else the day."""
    for name in ("timestamp", "release_timestamp"):
        value = info.get(name)
        if isinstance(value, int | float) and not isinstance(value, bool):
            try:
                return dt.datetime.fromtimestamp(int(value), dt.UTC)
            except (OverflowError, OSError, ValueError):
                continue
    for name in ("upload_date", "release_date"):
        value = info.get(name)
        if isinstance(value, str) and len(value) == 8 and value.isdigit():
            try:
                return dt.datetime.strptime(value, "%Y%m%d").replace(tzinfo=dt.UTC)
            except ValueError:
                continue
    return None


def text_of(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


@dataclass(frozen=True)
class Entry:
    """A video, or another list, that a list names."""

    key: str
    url: str
    title: str | None
    created_at: str | None
    duration: float | None
    index: int | None
    """Its number, when only the list has it: the entry has no page of its own."""
    part: int
    """The list inside the list that it came from, such as a tab of a channel: each has its own
    order."""


@dataclass(frozen=True)
class Listed:
    """A list of a document: the one at the address, or one inside it."""

    key: str
    url: str
    info: Mapping[str, Any]
    entries: tuple[Entry, ...]


def lists_of(info: Mapping[str, Any], url: str) -> Iterator[Listed]:
    """The list, and the lists in it that are not a part of it. The tabs of a channel, which are
    lists with the id of the channel, are a part."""
    page = address_of(info) or url
    number_of_all = _number_of(info)
    key = key_of({**info, "id": number_of_all}, mask_url(page))
    entries: list[Entry] = []
    inner: list[Listed] = []
    seen: set[str] = set()

    def take(listed: Mapping[str, Any], part: int) -> None:
        for number, entry in enumerate(listed.get("entries") or [], 1):
            if not isinstance(entry, dict):
                continue
            if is_list(entry) and isinstance(entry.get("entries"), list):
                if _number_of(entry) == number_of_all:
                    take(entry, part * 100 + number)
                else:
                    inner.extend(lists_of(entry, address_of(entry) or page))
                continue
            found = _entry(entry, page, number if listed is info else None, part)
            if found is not None and found.key not in seen:
                seen.add(found.key)
                entries.append(found)

    take(info, 0)
    yield Listed(key, page, info, tuple(entries))
    yield from inner


def _entry(entry: Mapping[str, Any], page: str, number: int | None, part: int) -> Entry | None:
    address = address_of(entry)
    index = None
    if address is None or address == page:
        # its files are on the page of the list: only its number tells it apart
        if number is None:
            return None
        address, index = page, number
    moment = moment_of(entry)
    duration = entry.get("duration")
    shown = mask_url(address)
    key = key_of(entry, shown if index is None else f"{shown}#{index}")
    return Entry(
        key=key,
        url=address,
        title=text_of(entry.get("title")),
        created_at=stamp(moment) if moment else None,
        duration=float(duration) if isinstance(duration, int | float) else None,
        index=index,
        part=part,
    )


def is_channel(info: Mapping[str, Any]) -> bool:
    """Whether a list is all that somebody published, the newest first, and not a playlist."""
    number = info.get("id")
    own = (info.get("channel_id"), info.get("uploader_id"))
    service = (service_of(info) or "").lower()
    if service == "vkuservideos":  # one name for both
        return "_playlist_" not in str(number)
    return (number is not None and number in own) or service.endswith(
        ("user", "channel", "twitchvideos")
    )


def title_of(info: Mapping[str, Any]) -> str | None:
    """The title of a list, else whose it is: of a channel some sites name the author only, in every
    entry, and others only the name in its address."""
    found = text_of(info.get("title")) or text_of(info.get("channel"))
    if found is not None or not is_channel(info):
        return found
    entries = [one for one in info.get("entries") or () if isinstance(one, dict)]
    authors = {text_of(one.get("uploader")) or text_of(one.get("channel")) for one in entries}
    if len(authors) == 1 and None not in authors:
        return authors.pop()
    name = text_of(info.get("id"))
    return name if name is not None and name[0].isalpha() else None


def height_of(info: Mapping[str, Any]) -> int | None:
    """The height of the picture of the chosen formats."""
    found = [one.get("height") for one in chosen_formats(info)]
    return max((one for one in found if isinstance(one, int)), default=None)


def hosts_of(info: Mapping[str, Any]) -> set[str]:
    """The hosts that the files of a video come from."""
    texts = [*(info.get("subtitles") or {}).values()]
    texts += (info.get("automatic_captions") or {}).values()
    places = [*chosen_formats(info), *(one for text in texts for one in text or ())]
    places += [one for one in info.get("thumbnails") or () if isinstance(one, dict)]
    found = set()
    for place in places:
        for name in ("url", "manifest_url"):
            with suppress(ValueError):
                found.add(urlsplit(str(place.get(name) or "")).hostname or "")
    return found - {""}


def stamp(moment: dt.datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def chosen_formats(info: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The formats that yt-dlp chose: one, or the picture and the sound."""
    requested = info.get("requested_formats")
    if isinstance(requested, list) and requested:
        return [one for one in requested if isinstance(one, dict)]
    return [dict(info)] if info.get("format_id") else []


def size_of(info: Mapping[str, Any]) -> int | None:
    """About how many bytes the chosen formats have; ``None`` when the site does not say."""
    total = 0
    for one in chosen_formats(info):
        size = one.get("filesize") or one.get("filesize_approx")
        if not isinstance(size, int | float):
            return None
        total += int(size)
    return total or None


def rate_of(info: Mapping[str, Any]) -> float | None:
    """The bytes per second of the chosen formats; ``None`` when the site does not say."""
    rates = [one.get("tbr") for one in chosen_formats(info)]
    known = [rate for rate in rates if isinstance(rate, int | float) and rate > 0]
    return sum(known) * 1000 / 8 if known and len(known) == len(rates) else None


def own_captions(info: Mapping[str, Any]) -> str | None:
    """The language of the automatic captions in the language of the video. A site has them in a
    hundred more, as translations."""
    captions = info.get("automatic_captions")
    if not isinstance(captions, dict) or not captions:
        return None
    original = [name for name in captions if str(name).endswith("-orig")]
    if original:
        return str(original[0])
    language = str(info.get("language") or "")
    if language in captions:
        return language
    return str(next(iter(captions))) if len(captions) == 1 and not language else None


def with_texts(info: dict[str, Any], *, subtitles: bool, captions: bool) -> dict[str, Any]:
    """The document with the texts that are wanted: ``subtitles`` that somebody made, and the
    automatic ``captions`` when there are none in the language of the video."""
    given = info.get("subtitles") if subtitles else None
    made = {
        name: value
        for name, value in (given or {}).items()
        if str(name) not in NOT_SPOKEN and value
    }
    own = own_captions(info) if captions else None
    spoken = own.removesuffix("-orig").partition("-")[0] if own else ""
    if own is not None and any(str(name).partition("-")[0] == spoken for name in made):
        own = None
    automatic = {own: info["automatic_captions"][own]} if own is not None else {}
    return {**info, "subtitles": made, "automatic_captions": automatic}


__all__ = [
    "Entry",
    "Listed",
    "address_of",
    "chosen_formats",
    "cleaned",
    "cut_short",
    "height_of",
    "hosts_of",
    "is_channel",
    "is_list",
    "key_of",
    "lists_of",
    "moment_of",
    "service_of",
    "size_of",
    "stamp",
    "text_of",
    "with_texts",
]
