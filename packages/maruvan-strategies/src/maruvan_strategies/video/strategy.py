"""Strategy ``video.ytdlp``: a video, a channel or a playlist through yt-dlp (ADR-0062).

A queue of addresses that begins with that of the project. An address is asked for once: a list
adds its entries to the queue, a video is downloaded from the document that came. Every document
is cleaned and kept in ``data/raw/yt-dlp/``, the files are in ``data/files/``, and the entities
are made from the raw layer at the end, by the code that the normalizer uses (:mod:`.entities`).

State lives in ``.tmp/videos.sqlite`` and the parts of a download in ``.tmp/videos/``: an
interrupted capture goes on with the video that it stopped at.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import mimetypes
import shutil
import unicodedata
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ByteSize, ConfigDict, Field

from maruvan_core.addresses import names_internal
from maruvan_core.checked import GONE
from maruvan_core.context import JobContext
from maruvan_core.errors import (
    AccessDenied,
    Blocked,
    ConnectionLost,
    MaruvanError,
    Unavailable,
)
from maruvan_core.normalize import CaptureReader
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import (
    NEEDS_INSTALL,
    NEEDS_NOTHING,
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
    Text,
)
from maruvan_core.tools import find_tool
from maruvan_core.warc import mask_url
from maruvan_core.writing import WriteFailed

from ..external_tools import FFMPEG
from ..file_http import safe_filename
from ..formats import VIDEO_FORMATS, extra_schema
from ..listed import MAX_LOST, area, present, same
from ..saved_files import numbered_names
from .addresses import CHANNEL, PLAYLIST, VIDEO
from .entities import PLATFORM, VideoEntities
from .info import (
    Entry,
    address_of,
    cleaned,
    height_of,
    hosts_of,
    is_channel,
    is_list,
    key_of,
    lists_of,
    moment_of,
    rate_of,
    size_of,
    stamp,
    text_of,
    title_of,
    with_texts,
)
from .state import FOLDER, LISTS, VIDEOS, File, Item, Role, Video, VideoState
from .unchanged import Earlier, unchanged
from .ytdlp import DEFAULT_RPS, Answer, Choice, Private, YtDlp, warnings_about

PICTURES = frozenset({".avif", ".gif", ".image", ".jpeg", ".jpg", ".png", ".webp"})
PAUSE = 10
"""Between two videos, in turns of ``per_host_rps``: 5 seconds with the default."""
MAX_DEPTH = 3
"""A channel names its playlists, and a playlist its videos."""
MAX_OLD = 10
"""After so many videos in a row that are older than ``date_from`` the rest of a tab is older."""
COMMENTS = 1000
NOT_GIVEN = frozenset({"drm", "login", "members_only", "private", "upcoming"})
"""The site does not give such a video to this user: a capture without it is complete."""
ODD = frozenset({"failed", "no_format", "tool_outdated", "unsupported"})
"""Failures that often mean that yt-dlp is too old for the site."""
UPDATE = "if other videos fail too, update yt-dlp: `maruvan tools update yt-dlp`"
NO_VIDEOS = f"the list has no videos; if the site shows some, {UPDATE.partition(', ')[2]}"
NAME_BYTES = 120
MIMES = {
    ".jpg": "image/jpeg",
    ".m4a": "audio/mp4",
    ".mka": "audio/x-matroska",
    ".mkv": "video/x-matroska",
    ".mp3": "audio/mpeg",
    ".mp4": "video/mp4",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".srt": "application/x-subrip",
    ".ttml": "application/ttml+xml",
    ".vtt": "text/vtt",
    ".webm": "video/webm",
    ".webp": "image/webp",
}
BYTES_PER_SECOND = {
    "best": 400_000,
    "2160p": 1_800_000,
    "1440p": 900_000,
    "1080p": 350_000,
    "720p": 180_000,
    "480p": 100_000,
    "360p": 65_000,
    "audio": 16_000,
}
"""About how much a second of a video takes: a list gives durations and no sizes."""
Quality = Literal["best", "2160p", "1440p", "1080p", "720p", "480p", "360p", "audio"]


class VideoYtdlpOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quality: Quality = Field(
        default="best",
        description=(
            "The best quality, the best up to this number of lines, or audio: only the sound."
        ),
    )
    subtitles: bool = Field(
        default=True, description="Save the subtitles that somebody made, in all languages."
    )
    auto_subtitles: bool = Field(
        default=True,
        description=(
            "Save the automatic subtitles in the language of the video when it has no others in "
            "that language."
        ),
    )
    max_comments: int | None = Field(
        default=COMMENTS,
        ge=0,
        description="Save up to this many comments of a video; 0 saves none, null saves all.",
    )
    date_from: dt.date | None = Field(
        default=None, description="Only videos published on or after this date (YYYY-MM-DD)."
    )
    date_to: dt.date | None = Field(
        default=None, description="Only videos published on or before this date (YYYY-MM-DD)."
    )
    max_videos: int | None = Field(
        default=None, ge=1, description="Stop after this many videos, in the order of the list."
    )
    max_file_bytes: ByteSize | None = Field(
        default=None, description="Skip videos larger than this."
    )
    max_total_bytes: ByteSize | None = Field(
        default=None, description="Stop before the files take more than this."
    )


class VideoYtdlp:
    id: ClassVar[str] = "video.ytdlp"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Видео, канал или плейлист через yt-dlp",
        "en": "Video, channel or playlist with yt-dlp",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Видео с обложкой, субтитрами, описанием и комментариями: один ролик, канал или "
            "плейлист YouTube, VK Видео, RuTube и других площадок, которые знает yt-dlp. "
            "Продолжает после остановки с того же ролика"
        ),
        "en": (
            "Videos with their cover, subtitles, description and comments: one video, a channel "
            "or a playlist of YouTube, VK Video, RuTube and the other sites that yt-dlp knows. "
            "Goes on after a stop with the same video"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Сохраняет сами видео, а не страницу с проигрывателем",
            "Инкрементальный снимок скачивает только новые ролики",
        ),
        "en": (
            "Saves the videos themselves, not a page with a player",
            "An incremental capture downloads only new videos",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Площадки часто меняются: yt-dlp нужно регулярно обновлять",
            "Каналы занимают много места",
        ),
        "en": (
            "Sites change often: yt-dlp has to be updated regularly",
            "Channels take a lot of space",
        ),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({VIDEO})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"incremental", "resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ("tool:yt-dlp",)
    optional_requires: ClassVar[tuple[str, ...]] = ("tool:ffmpeg",)
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset({"network", "credentials:cookies"})
    adjustable_options: ClassVar[frozenset[str]] = frozenset({"max_videos", "max_total_bytes"})
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"channel", "comment", "media", "playlist", "video"}),
        platform=PLATFORM,
        extra_schema=extra_schema("video.ytdlp"),
        formats=VIDEO_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = VideoYtdlpOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if candidate.resource_type not in (VIDEO, CHANNEL, PLAYLIST):
            return Assessment(applicable=False)
        warnings: list[Text] = []
        status = YtDlp.status()
        if status.message:  # it is missing, or old
            warnings.append(status.message)
        if not find_tool(FFMPEG).usable:
            warnings.append(
                {
                    "ru": (
                        "Нет ffmpeg: YouTube и некоторые другие площадки отдадут видео только в "
                        "низком качестве. Как установить: maruvan tools status ffmpeg"
                    ),
                    "en": (
                        "No ffmpeg: YouTube and some other sites give videos only in low quality. "
                        "How to install it: maruvan tools status ffmpeg"
                    ),
                }
            )
        return Assessment(
            applicable=True,
            rating=Rating(
                completeness=0.9,
                speed=0.6,
                access=NEEDS_NOTHING if status.usable else NEEDS_INSTALL,
                reliability=0.7,
            ),
            warnings=warnings,
            estimate=dict(candidate.estimate),
            requires=list(self.requires),
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = VideoYtdlpOptions.model_validate(options.model_dump())
        tool = YtDlp.require()
        url = candidate.canonical_url
        with Private(ctx.credentials.cookie_logins()) as private:
            answer = await tool.look(ctx, private, url, Choice(opts.quality, tool.joins))
        if answer.info is None:
            raise refused(answer, url, first=True)
        warnings = warnings_about(answer.warnings)
        if not is_list(answer.info):
            size = size_of(answer.info)
            if size is None:
                size = _guess(answer.info, opts.quality)
                warnings.append(
                    "the site does not give the size of the video"
                    + (": it is a guess from the duration" if size is not None else "")
                )
            return {
                "video": {
                    "title": text_of(answer.info.get("title")),
                    "duration": answer.info.get("duration"),
                    "height": height_of(answer.info),
                },
                "estimate": {"videos": 1, "bytes": size},
                "warnings": warnings,
            }
        plan = _estimate_of_list(answer, url, opts)
        return {**plan, "warnings": warnings + _guesses(answer, plan)}

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = VideoYtdlpOptions.model_validate(options.model_dump())
        package = ctx.require_package()
        tool = YtDlp.require()
        with Private(ctx.credentials.cookie_logins()) as private:
            state = VideoState(package.tmp / "videos.sqlite")
            try:
                capture = VideoCapture(ctx, opts, tool, private, state, package)
                return await capture.run(candidate.canonical_url)
            finally:
                state.close()


def _guess(info: Mapping[str, Any], quality: Quality) -> int | None:
    """About how many bytes a video has whose size the site does not give."""
    duration, height = info.get("duration"), height_of(info)
    if not isinstance(duration, int | float):
        return None
    rate = rate_of(info)
    if rate is None:
        sizes = {int(name[:-1]): name for name in BYTES_PER_SECOND if name.endswith("p")}
        if height is not None and quality != "audio":
            near = min((one for one in sizes if one >= height), default=max(sizes))
            rate = BYTES_PER_SECOND[sizes[near]]
        else:
            rate = BYTES_PER_SECOND[quality]
    return int(duration * rate) or None


def _estimate_of_list(answer: Answer, url: str, opts: VideoYtdlpOptions) -> dict[str, Any]:
    entries = {
        entry.key: entry for listed in lists_of(answer.info or {}, url) for entry in listed.entries
    }
    wanted = [entry for entry in entries.values() if _by_date(entry.created_at, opts) is None]
    if opts.max_videos is not None:
        wanted = wanted[: opts.max_videos]
    known = [entry.duration for entry in wanted if entry.duration is not None]
    size = None
    if known:
        # a video without a duration is taken for one of the average length
        seconds = sum(known) * len(wanted) / len(known)
        size = int(seconds * BYTES_PER_SECOND[opts.quality])
        if opts.max_total_bytes is not None:
            size = min(size, int(opts.max_total_bytes))
    return {
        "list": {"title": title_of(answer.info or {}), "videos": len(entries)},
        "estimate": {"videos": len(wanted), "bytes": size},
    }


def _guesses(answer: Answer, plan: Mapping[str, Any]) -> list[str]:
    if not plan["list"]["videos"]:
        return [NO_VIDEOS]
    found = ["the size is a guess from the durations: a list does not give sizes"]
    if plan["estimate"]["bytes"] is None:
        found = ["the size is not known: the list gives neither sizes nor durations"]
    if not answer.whole:
        found.append("the list was not read to its end: there may be more videos")
    return found


def _by_date(created_at: str | None, opts: VideoYtdlpOptions) -> str | None:
    """Why a video of this day is left out."""
    if created_at is None:
        return None
    day = dt.date.fromisoformat(created_at[:10])
    if opts.date_from is not None and day < opts.date_from:
        return "date_from"
    if opts.date_to is not None and day > opts.date_to:
        return "date_to"
    return None


def refused(answer: Answer, url: str, *, first: bool) -> MaruvanError:
    """The error of an address that gave nothing. ``first``: nothing was saved before."""
    reason, said = answer.reason, answer.said
    shown = mask_url(url)
    error: MaruvanError
    if reason == "rate_limited":
        error = Blocked(f"{said}: the site limits requests; try again later")
    elif reason == "bot_check":
        error = Blocked(
            f"{said}. The site takes this computer for a robot: wait some hours, or use another "
            "network. Maruvan does not pass such checks"
        )
    elif reason == "geo_blocked":
        error = Blocked(
            f"{said}. The site does not show it in this country, and Maruvan does not pretend "
            "to be in another one"
        )
    elif reason == "refused":
        error = Blocked(f"{said}: the site refuses {shown}")
    elif reason in ("login", "members_only", "private"):
        error = AccessDenied(
            f"{said}. {shown} is not for everybody: if you may see it, add the cookies of your "
            "login with `maruvan auth add cookies`"
        )
    elif reason == "connection":
        error = ConnectionLost(said)
    elif reason == "drm":
        error = Unavailable(f"{said}. Maruvan does not save videos with such a protection")
    elif reason in ("gone", "unsupported", "upcoming", "no_format"):
        error = Unavailable(f"{said}: there is no video at {shown}")
    else:
        error = MaruvanError(f"{said}; {UPDATE}")
    error.nothing_saved = first
    return error


class VideoCapture:
    """One run of the strategy."""

    def __init__(
        self,
        ctx: JobContext,
        opts: VideoYtdlpOptions,
        tool: YtDlp,
        private: Private,
        state: VideoState,
        package: PackageWriter,
    ) -> None:
        self.ctx = ctx
        self.opts = opts
        self.tool = tool
        self.private = private
        self.state = state
        self.package = package
        self.choice = Choice(opts.quality, tool.joins)
        self.pause = PAUSE / float(ctx.network.get("per_host_rps") or DEFAULT_RPS)
        self.earlier = Earlier(ctx)
        self.url = ""
        self.inside = False
        """The project itself is about an address in the network of the user."""
        self.warned: set[str] = set()
        self.answered = False
        """The site gave an answer in this run."""
        self.lost: list[Item] = []
        """The videos in a row that did not come because of the connection."""
        self.odd = 0
        """The failures in a row that yt-dlp cannot name."""
        self.old: Counter[str] = Counter()
        """By a part of a channel: the videos in a row that are older than ``date_from``."""
        self.names = {_folded(path) for path in self.earlier.paths}
        self.saved_videos = self.saved_files = self.saved_bytes = 0
        for video in state.videos():
            if video.state == "saved":
                self._count(video)

    async def run(self, url: str) -> RunOutput:
        self.url = url
        self.inside = names_internal(_host(url))
        version = self.tool.tool.version
        if self.state.meta("begun") is None:
            shown = mask_url(url)
            self.state.add(Video(shown, shown), url)
            self.state.set_meta("begun", True)
        elif self.state.meta("version") != version:
            self.state.queue_again(ODD)  # another yt-dlp may read them
        self.state.set_meta("version", version)
        stop = await self._go()
        return self._output(stop)

    async def _go(self) -> str | None:
        """Take the queue to its end; the option that stopped it, if one did."""
        while (item := self.state.next()) is not None:
            limit = self.opts.max_videos
            if limit is not None and self.state.taken_before(item) >= limit:
                return "max_videos"
            if item.part is not None and self.old[item.part] >= MAX_OLD:
                self.state.skip_part(item.part, "date_from")
                continue
            if not await self._visit(item):
                return "max_total_bytes"
        return None

    async def _visit(self, item: Item) -> bool:
        """Ask for an address and save what is there. ``False``: there is no room for it."""
        if not self.inside and names_internal(_host(item.url)):
            self._leave(item, item.video, "internal_address")
            return True
        answer = await self._ask(item, 0 if self._dates_first(item) else self.opts.max_comments)
        info = answer.info
        if info is None:
            self._problem(item, item.video, answer)
            return True
        self.answered = True
        if not is_list(info):
            return await self._video(item, info)
        self._settle()
        if item.depth >= MAX_DEPTH:
            self._leave(item, item.video, "too_deep")
        else:
            self._take(item, info, whole=answer.whole)
        return True

    async def _ask(self, item: Item, comments: int | None) -> Answer:
        await self.ctx.pace(item.url, self.pause)
        answer = await self.tool.look(
            *(self.ctx, self.private, item.url, self.choice),
            comments=comments,
            whole_list=not item.depth,
            index=item.index,
        )
        self._warn(warnings_about(answer.warnings))
        if answer.info is None or item.index is None:
            return answer
        # the one entry that was asked for; it has no page of its own
        entries = [one for one in answer.info.get("entries") or () if isinstance(one, dict)]
        return replace(answer, info=entries[0] if entries else None)

    def _dates_first(self, item: Item) -> bool:
        """Whether to ask for a video without its comments until its day is known. YouTube gives
        them in up to 50 requests, and its lists have no dates."""
        return (
            (self.opts.date_from is not None or self.opts.date_to is not None)
            and self.opts.max_comments != 0
            and item.depth > 0
            and item.video.created_at is None
            and item.video.key.startswith("youtube:")
        )

    def _warn(self, warnings: list[str]) -> None:
        for text in warnings:
            if text not in self.warned:
                self.warned.add(text)
                self.ctx.events.warning(text)

    def _settle(self) -> None:
        """An answer came that says what the site has: the failures before it were their own."""
        self.lost.clear()
        self.odd = 0

    # --- lists ------------------------------------------------------------------------------

    def _take(self, item: Item, info: Mapping[str, Any], *, whole: bool) -> None:
        """Keep a list and put its entries into the queue."""
        parent = item.video.listed_in
        listed_before = len(self.state.lists())
        found = [one for one in lists_of(info, item.url) if not self.state.knows_list(one.key)]
        names = []
        for number, listed in enumerate(found, listed_before + 1):
            names.append(f"{FOLDER}/lists/{number:04d}.info.json")
            self._save_json(names[-1], cleaned(listed.info))
        with self.state.together():
            for name, listed in zip(names, found, strict=True):
                channel = is_channel(listed.info)
                line = {
                    "key": listed.key,
                    "kind": "channel" if channel else "playlist",
                    "url": mask_url(listed.url),
                    "info": name,
                    "listed_in": parent if listed is found[0] else found[0].key,
                    "whole": whole,
                    "items": [entry.key for entry in listed.entries],
                }
                self.state.add_list({key: one for key, one in line.items() if one is not None})
                for entry in listed.entries:
                    part = f"{listed.key}#{entry.part}" if channel else None
                    video = self._entry(entry, listed.key)
                    self.state.add(video, entry.url, entry.index, item.depth + 1, part)
            self.state.drop(item)
        if not whole:
            self.ctx.events.warning(
                f"{item.video.url}: the list was not read to its end, some videos may be missing"
            )
        count = sum(len(listed.entries) for listed in found)
        if found and not count:
            self.ctx.events.warning(f"{item.video.url}: {NO_VIDEOS}")
        self.ctx.events.progress(
            "list", done=count, current=item.video.url, message=f"{count} videos"
        )

    def _entry(self, entry: Entry, listed_in: str) -> Video:
        video = Video(
            entry.key,
            mask_url(entry.url),
            title=entry.title,
            created_at=entry.created_at,
            listed_in=listed_in,
        )
        reason = _by_date(entry.created_at, self.opts)
        if reason is not None:
            return video.but("skipped", reason=reason)
        known = self.earlier.video(entry)
        if known is not None:
            return unchanged(video, known, self.earlier.files(entry.key))
        return video

    # --- videos -----------------------------------------------------------------------------

    async def _video(self, item: Item, info: dict[str, Any]) -> bool:
        key = key_of(info, item.video.key)
        if self.state.other(item, key):
            self.state.drop(item)  # two entries of the lists are one video
            return True
        moment = moment_of(info)
        video = replace(
            item.video,
            key=key,
            url=mask_url(address_of(info) or item.url),
            title=text_of(info.get("title")),
            created_at=stamp(moment) if moment else None,
        )
        reason = self._unwanted(info, video)
        if item.part is not None:
            self.old[item.part] = self.old[item.part] + 1 if reason == "date_from" else 0
        if reason is not None:
            self._settle()
            if not item.depth and reason in ("live", "upcoming"):
                raise Unavailable(
                    f"{video.url} is a broadcast that has not ended: capture it when it is over"
                )
            self._leave(item, video, reason)
            return True
        size, limit = size_of(info) or 0, self.opts.max_total_bytes
        picture = self.earlier.picture(key, height_of(info))
        if limit is not None and picture is None and self.saved_bytes + size > limit:
            return False
        if self._dates_first(item) and info.get("comment_count") != 0:
            answer = await self._ask(item, self.opts.max_comments)
            if answer.info is None:
                self._problem(item, video, answer)
                return True
            info = answer.info
        return await self._download(item, video, info, picture)

    def _unwanted(self, info: Mapping[str, Any], video: Video) -> str | None:
        """Why a video is not downloaded."""
        status = info.get("live_status")
        if status == "is_upcoming":
            return "upcoming"
        if status in ("is_live", "post_live") or info.get("is_live"):
            return "live"
        reason = _by_date(video.created_at, self.opts)
        if reason is not None:
            return reason
        if not self.inside and any(names_internal(host) for host in hosts_of(info)):
            return "internal_address"
        limit, size = self.opts.max_file_bytes, size_of(info)
        return "max_file_bytes" if limit is not None and (size or 0) > limit else None

    async def _download(
        self, item: Item, video: Video, info: dict[str, Any], picture: File | None
    ) -> bool:
        wanted = with_texts(info, subtitles=self.opts.subtitles, captions=self.opts.auto_subtitles)
        folder = self.package.tmp / "videos" / str(item.id)
        answer = await self.tool.download(
            *(self.ctx, self.private, wanted, folder, self.choice),
            video.title or video.url,
            picture=picture is None,
        )
        paths = _downloaded(folder)
        if answer.error is None and picture is None and "media" not in paths:
            answer = replace(answer, error="yt-dlp ended without a file")
        if answer.error is not None:
            self._problem(item, video, answer, of_file=True)
            return True
        self._settle()
        limit = self.opts.max_file_bytes
        if limit is not None and "media" in paths and paths["media"].stat().st_size > limit:
            # the site did not say how large it is
            self._leave(item, video, "max_file_bytes")
        else:
            files = await self._files(video, wanted, paths)
            files = [picture, *files] if picture is not None else files
            name = f"{FOLDER}/videos/{item.id:06d}.info.json"
            self._save_json(name, cleaned(info))
            missing = _missing(wanted, files)
            if missing:
                self.ctx.events.warning(f"{video.url}: did not come: {', '.join(missing)}")
            video = video.but("saved", info=name, files=tuple(files), missing=tuple(missing))
            if self.state.set(item, video):
                self._count(video)
            self.ctx.events.progress(
                "download", done=self.saved_videos, bytes_=self.saved_bytes, current=video.url
            )
        shutil.rmtree(folder, ignore_errors=True)
        return True

    async def _files(
        self, video: Video, info: Mapping[str, Any], paths: Mapping[str, Path]
    ) -> list[File]:
        """Move what came into the package."""
        found = []
        made = info.get("subtitles") or {}
        for part, path in paths.items():
            role: Role = "video"
            lang, ending = None, path.suffix.lower()
            if part == "thumb":
                role = "thumbnail"
            elif part != "media":
                lang = part
                role = "subtitles" if lang in made else "captions"
                ending = f".{safe_filename(lang)}{ending}"
            found.append((role, lang, path, ending))
        names = self._names(video, [ending for *_, ending in found])
        files = []
        for (role, lang, path, _), name in zip(found, names, strict=True):
            mime = _mime(path.suffix.lower(), role, info)
            size, sha256 = path.stat().st_size, await asyncio.to_thread(_sha256, path)
            file = File(role, f"files/{name}", name, size, mime, sha256, lang)
            known = self.earlier.same_file(video.key, file)
            if known is None:
                self.package.move_file(file.path, path)
                self.package.register(file.path, "file", mime, sha256=sha256)
            files.append(known or file)
        return files

    def _names(self, video: Video, endings: list[str]) -> list[str]:
        """Names of the files of a video: the same one with different endings."""
        day = f"{video.created_at[:10]} " if video.created_at else ""
        title = " ".join((video.title or "").replace("/", "_").replace("\\", "_").split())
        title = title.encode()[:NAME_BYTES].decode(errors="ignore").rstrip()
        number = video.key.rpartition("/")[2].partition(":")[2] or video.key.rpartition("/")[2]
        stem = safe_filename(f"{day}{title} [{number}]".replace("/", "_"))
        for name in numbered_names(f"{stem}.x"):
            found = [f"{name.removesuffix('.x')}{ending}" for ending in endings]
            if not any(_folded(f"files/{one}") in self.names for one in found):
                return found
        raise AssertionError("names do not end")

    # --- what did not come ------------------------------------------------------------------

    def _leave(self, item: Item, video: Video, reason: str) -> None:
        self.state.set(item, video.but("skipped", reason=reason))

    def _problem(self, item: Item, video: Video, answer: Answer, *, of_file: bool = False) -> None:
        """Note a video that did not come, or end the run when that is not a matter of one
        video. What ends it leaves the video in the queue. ``of_file``: its page was there."""
        reason = answer.reason
        if of_file and reason == "gone":
            reason = "no_file"  # the site still has the video: it is not deleted
        said = answer.said
        if reason == "disk_full":
            raise WriteFailed(f"{said}: free some space and run the same command")
        if not item.depth or reason in ("bot_check", "rate_limited"):
            raise refused(answer, item.url, first=not self.answered)
        if reason == "connection":
            self._lose(item, video, answer)
            return
        self.lost.clear()
        noted = video.but("failed", reason=reason, message=said)
        if reason == "gone":
            self.odd = 0
            self.state.set(item, noted.but("gone"))
            self.ctx.events.warning(f"{video.url}: {said}")
            return
        if reason in NOT_GIVEN:
            self.odd = 0
            self.state.set(item, noted.but("skipped"))
            self.ctx.events.warning(f"{video.url}: {said}; skipped")
            return
        self.state.set(item, noted)
        self.ctx.events.warning(f"{video.url}: {said}; not saved")
        self.odd = self.odd + 1 if reason in ODD else 0
        if self.odd >= MAX_LOST:
            # they stay as they are: the same command goes on after them, and asks for them
            # again when there is another yt-dlp
            error = MaruvanError(
                f"{self.odd} videos in a row failed, the last with: {said}; {UPDATE}"
            )
            error.nothing_saved = False
            raise error

    def _lose(self, item: Item, video: Video, answer: Answer) -> None:
        """Leave out a video whose answer broke off; so many in a row are a matter of the
        connection, and they go back to the queue."""
        self.lost.append(item)
        said = answer.said
        self.state.set(item, video.but("failed", reason="connection", message=said))
        self.ctx.events.warning(f"{video.url}: {said}; not saved")
        if len(self.lost) >= MAX_LOST or not self.answered:
            for one in self.lost:
                self.state.set(one, one.video)
            raise refused(answer, item.url, first=False)

    def _count(self, video: Video) -> None:
        self.saved_videos += 1
        for file in video.files:
            if file.capture is None:
                self.saved_files += 1
                self.saved_bytes += file.bytes
                self.names.add(_folded(file.path))

    # --- the result -------------------------------------------------------------------------

    def _output(self, stop: str | None) -> RunOutput:
        lists, videos = self.state.lists(), list(self.state.videos())
        self._write_rows(VIDEOS, [video.line() for video in videos])
        if lists:
            self._write_rows(LISTS, lists)
        states: Counter[str] = Counter(video.state for video in videos)
        reasons: Counter[str] = Counter()
        for video in videos:
            if video.state in ("gone", "failed", "skipped"):
                failed = "failed:" if video.state == "failed" else ""
                reasons[f"{failed}{video.reason}"] += 1
        incomplete = sum(1 for video in videos if video.missing)
        unread = [one["key"] for one in lists if not one["whole"]]
        problems = []
        if unread:
            problems.append("a list of videos was not read to its end")
        if states["failed"]:
            problems.append(f"{states['failed']} of {len(videos)} videos were not saved")
        if incomplete:
            problems.append(f"subtitles or covers of {incomplete} videos did not come")
        partial = bool(problems) or stop is not None
        coverage: dict[str, Any] = {
            "complete": not partial,
            "videos": {"listed": len(videos), **{k: states[k] for k in sorted(states)}},
            "skipped": [{"reason": name, "count": n} for name, n in sorted(reasons.items())],
            "checked": self._area(lists, videos, unread),
        }
        if stop is not None:
            coverage["stopped_by"] = stop
            coverage["videos_left"] = states["queued"]
        entities = VideoEntities(CaptureReader.running(self.ctx, mask_url(self.url)))
        return RunOutput(
            entities=entities.all(lists, videos),
            checked=self._lines(lists, videos),
            stats={
                "entities": entities.counts,  # filled while the runner writes them
                "files": self.saved_files,
                "bytes": self.saved_bytes,
                "errors": states["failed"] + incomplete + len(unread),
            },
            coverage=coverage,
            status="partial" if partial else "complete",
            message="; ".join(problems) or None,
            robots_policy=None,
            parent_capture_id=self.ctx.previous.parent,
            mode=self.ctx.previous.mode,
        )

    def _area(
        self, lists: list[dict[str, Any]], videos: list[Video], unread: list[str]
    ) -> list[dict[str, Any]]:
        """What was looked through: the first list with the lists in it. An entry that did not
        come may be a list, and nobody knows what it holds; not one of a part of yt-dlp that
        gave videos here. An empty list proves nothing: an old yt-dlp may give one of a channel
        that has videos."""
        if not lists:
            return []
        known = {_service(one) for one in videos if one.state in ("saved", "same")}
        silent = [
            one.key
            for one in videos
            if one.state in ("failed", "queued", "skipped") and _service(one) not in known
        ]
        with_lists = {one.get("listed_in") for one in lists}
        empty = [one["key"] for one in lists if not one["items"] and one["key"] not in with_lists]
        found = area(lists[0]["key"], [*unread, *silent, *empty])
        return [{**one, "kinds": ["playlist", "video"]} for one in found]

    def _lines(self, lists: list[dict[str, Any]], videos: list[Video]) -> Iterator[dict[str, Any]]:
        kinds = {one["key"]: str(one["kind"]) for one in lists}
        for video in videos:
            listed_in = video.listed_in
            parent = (kinds[listed_in], listed_in) if listed_in is not None else None
            if video.state == "same":
                assert video.capture is not None
                yield same(
                    *("video", video.key, video.capture, parent),
                    title=video.title,
                    url=video.url,
                    created_at=video.created_at,
                )
            elif video.state == "gone":
                line = {"kind": "video", "native_id": video.key, "state": GONE}
                yield {**line, "reason": str(video.reason)}
            elif video.state != "saved":
                reason = video.reason or "limit"
                why = f"failed:{reason}" if video.state == "failed" else reason
                yield _with_parent(present("video", video.key, why), parent)
            of_video = ("video", video.key)
            for file in video.files:
                if file.capture is not None:
                    yield same(
                        *("media", file.native_id(video.key), file.capture, of_video),
                        title=file.name,
                        url=video.url,
                        created_at=video.created_at,
                        size=file.bytes,
                    )
            for name in video.missing:
                line = present("media", f"{video.key}/{name}", "failed:not_received")
                yield _with_parent(line, of_video)
        yield from self.earlier.comments({one.key for one in videos if one.state == "same"})

    def _save_json(self, name: str, document: Mapping[str, Any]) -> None:
        self.package.save_file(name, [json.dumps(document, ensure_ascii=False).encode()])
        self.package.register(name, "raw", "application/json")

    def _write_rows(self, name: str, rows: list[dict[str, Any]]) -> None:
        lines = (json.dumps(row, ensure_ascii=False).encode() + b"\n" for row in rows)
        self.package.save_file(name, lines)
        self.package.register(name, "raw", "application/jsonl")


def _service(video: Video) -> str:
    """The part of yt-dlp that reads a video; a list has another one."""
    return video.key.partition(":")[0]


def _with_parent(line: dict[str, Any], parent: tuple[str, str] | None) -> dict[str, Any]:
    if parent is None:
        return line
    return {**line, "parent": {"kind": parent[0], "native_id": parent[1]}}


def _downloaded(folder: Path) -> dict[str, Path]:
    """The whole files of a download: ``media``, ``thumb`` and the languages of the subtitles."""
    found: dict[str, Path] = {}
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        parts = path.name.split(".")
        if path.suffix in (".part", ".ytdl", ".temp") or not path.is_file():
            continue
        if parts[0] in ("media", "thumb") and len(parts) == 2:
            # until the end of a run yt-dlp has the cover as media.webp
            if parts[0] == "thumb" or path.suffix.lower() not in PICTURES:
                found[parts[0]] = path
        elif parts[0] == "sub" and len(parts) > 2:
            found[".".join(parts[1:-1])] = path
    return dict(sorted(found.items(), key=lambda one: one[0] not in ("media", "thumb")))


def _missing(info: Mapping[str, Any], files: list[File]) -> list[str]:
    """What the site names and did not give."""
    there = {(file.role, file.lang) for file in files}
    wanted = [("subtitles", lang) for lang in info.get("subtitles") or {}]
    wanted += [("captions", lang) for lang in info.get("automatic_captions") or {}]
    found = [f"{role}/{lang}" for role, lang in wanted if (role, lang) not in there]
    if (info.get("thumbnail") or info.get("thumbnails")) and ("thumbnail", None) not in there:
        found.insert(0, "thumbnail")
    return found


def _mime(ending: str, role: Role, info: Mapping[str, Any]) -> str | None:
    found = MIMES.get(ending) or mimetypes.guess_type(f"x{ending}")[0]
    if found and role == "video" and info.get("vcodec") == "none":
        return found.replace("video/", "audio/")
    return found


def _sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _host(url: str) -> str:
    return urlsplit(url).hostname or ""


def _folded(path: str) -> str:
    return unicodedata.normalize("NFC", path).casefold()


__all__ = ["VideoCapture", "VideoYtdlp", "VideoYtdlpOptions"]
