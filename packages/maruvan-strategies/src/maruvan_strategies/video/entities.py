"""Entities of ``video.ytdlp``, made from the cleaned documents of yt-dlp and ``videos.jsonl``.

A list is a ``channel`` or a ``playlist``, a video is a ``video``, its files are ``media`` and its
comments ``comment``. The strategy makes them after everything was saved, and the normalizer makes
them again from ``raw/yt-dlp/``.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from maruvan_core.normalize import CaptureReader

from .info import moment_of, service_of, stamp, text_of, title_of
from .state import File, Video

PLATFORM = "video"
Key = tuple[str, str]
METRICS = {
    "view_count": "views",
    "like_count": "likes",
    "dislike_count": "dislikes",
    "comment_count": "comments",
    "repost_count": "reposts",
    "channel_follower_count": "followers",
}
WORDS = (
    "availability",
    "live_status",
    "license",
    "location",
    "series",
    "season",
    "episode",
    "track",
    "album",
)
FORMAT = ("format_id", "width", "height", "fps", "vcodec", "acodec", "dynamic_range")
_URL = re.compile(r"https?://[^\s<>\"]+[^\s<>\".,;:!?)\]}']")


def comment_id(video: str, number: object) -> str:
    return f"{video}/comment/{number}"


_OF_A_VIDEO = re.compile(r"/(?:video|thumbnail|(?:subtitles|captions|comment)/[^/]+)$")


def video_of(native_id: str) -> str:
    """The ``native_id`` of the video that a file or a comment belongs to."""
    return _OF_A_VIDEO.sub("", native_id)


class VideoEntities:
    """The entities of one capture."""

    def __init__(self, capture: CaptureReader) -> None:
        self.capture = capture
        self.counts: Counter[str] = Counter()
        self._lists: dict[str, Key] = {}

    def all(
        self, lists: Iterable[Mapping[str, Any]], videos: Iterable[Video]
    ) -> Iterator[dict[str, Any]]:
        lines = list(lists)
        self._lists = {line["key"]: (line["kind"], line["key"]) for line in lines}
        for line in lines:
            yield self._list(line)
        for video in videos:
            if video.state == "saved" and video.info is not None:
                yield from self._video(video, self.capture.json(video.info))

    def _list(self, line: Mapping[str, Any]) -> dict[str, Any]:
        info = self.capture.json(line["info"])
        title = title_of(info)
        text = text_of(info.get("description"))
        extra = {
            "service": service_of(info),
            "items": line["items"],
            "tags": _words(info.get("tags")),
            "availability": text_of(info.get("availability")),
        }
        return self._entity(
            *(line["kind"], line["key"]),
            raw=line["info"],
            content=[title, text, line["items"]],
            url=line["url"],
            parent_id=self._list_id(line.get("listed_in")),
            title=title,
            text=text,
            content_html=_shown(text),
            author=_author(info),
            metrics=_metrics(info),
            extra=_present(extra),
        )

    def _video(self, video: Video, info: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        key: Key = ("video", video.key)
        moment = moment_of(info)
        created = stamp(moment) if moment else None
        title, text = text_of(info.get("title")), text_of(info.get("description"))
        for file in video.files:
            if file.capture is None:
                yield self._file(video, file, created, info)
        extra = {
            "service": service_of(info),
            "duration": _number(info.get("duration")),
            "upload_date": text_of(info.get("upload_date")),
            **{name: text_of(info.get(name)) for name in WORDS},
            "age_limit": info.get("age_limit") or None,
            "tags": _words(info.get("tags")),
            "categories": _words(info.get("categories")),
            "artists": _words(info.get("artists")),
            "chapters": _chapters(info.get("chapters")),
        }
        yield self._entity(
            *key,
            raw=video.info or "",
            content=[title, text, info.get("duration"), extra["chapters"], extra["tags"]],
            url=video.url,
            parent_id=self._list_id(video.listed_in),
            author=_author(info),
            created_at=created,
            title=title,
            text=text,
            content_html=_shown(text),
            lang=text_of(info.get("language")),
            attachments=[
                {"entity_id": self._id(("media", file.native_id(video.key))), "role": file.role}
                for file in video.files
            ],
            metrics=_metrics(info),
            extra=_present(extra),
        )
        yield from self._comments(video, info)

    def _file(
        self, video: Video, file: File, created: str | None, info: Mapping[str, Any]
    ) -> dict[str, Any]:
        extra: dict[str, Any] = {"role": file.role}
        if file.role == "video":
            chosen = {name: info.get(name) for name in FORMAT}
            extra["format"] = {
                name: value for name, value in chosen.items() if value not in (None, "none")
            }
        return self._entity(
            *("media", file.native_id(video.key)),
            raw=video.info or "",
            content=None,
            content_hash=f"sha256:{file.sha256}",
            url=video.url,
            parent_id=self._id(("video", video.key)),
            created_at=created,
            title=file.name,
            lang=file.lang.removesuffix("-orig") if file.lang else None,
            file={
                "path": f"data/{file.path}",
                "size": file.bytes,
                "mime": file.mime,
                "sha256": file.sha256,
            },
            extra=extra,
        )

    def _comments(self, video: Video, info: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        comments = [one for one in info.get("comments") or [] if isinstance(one, dict)]
        named = {str(one["id"]) for one in comments if one.get("id") not in (None, "")}
        made: set[str] = set()
        for one in comments:
            own = _own_id(one)
            if own in made:
                continue
            made.add(own)
            parent = str(one.get("parent") or "root")
            text = text_of(one.get("text"))
            written = one.get("timestamp")
            extra = {
                "pinned": one.get("is_pinned") or None,
                "favorited": one.get("is_favorited") or None,
                "by_uploader": one.get("author_is_uploader") or None,
            }
            yield self._entity(
                *("comment", comment_id(video.key, own)),
                raw=video.info or "",
                content=[text, one.get("author_id") or one.get("author")],
                url=text_of(one.get("url")),
                parent_id=self._id(("video", video.key)),
                reply_to_id=self._id(("comment", comment_id(video.key, parent)))
                if parent in named
                else None,
                author=_person(one.get("author_id"), one.get("author")),
                created_at=_moment(written),
                text=text,
                content_html=_shown(text),
                metrics=_metrics(one),
                extra=_present(extra),
            )

    def _list_id(self, key: str | None) -> str | None:
        known = self._lists.get(key or "")
        return self._id(known) if known is not None else None

    def _id(self, key: Key) -> str:
        return self.capture.ids.of(*key)

    def _entity(
        self,
        kind: str,
        native_id: str,
        *,
        raw: str,
        content: Any,
        content_hash: str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        self.counts[kind] += 1
        return {
            "id": self._id((kind, native_id)),
            "project_id": self.capture.project_id,
            "kind": kind,
            "platform": PLATFORM,
            "native_id": native_id,
            "url": None,
            "parent_id": None,
            "author": None,
            "created_at": None,
            "edited_at": None,
            "title": None,
            "text": None,
            "content_html": None,
            "lang": None,
            "attachments": [],
            "metrics": {},
            "file": None,
            "raw_ref": self.capture.raw_ref(raw, None),
            "first_seen_capture_id": self.capture.capture_id,
            "last_seen_capture_id": self.capture.capture_id,
            "deleted_detected_at": None,
            "content_hash": content_hash or f"sha256:{_digest(content)}",
            **fields,
        }


def _own_id(comment: Mapping[str, Any]) -> str:
    """The id of a comment. A site without ids: the same words of the same person at the same
    time are the same comment."""
    if comment.get("id") not in (None, ""):
        return str(comment["id"])
    return _digest([comment.get(name) for name in ("author", "timestamp", "text")])[:16]


def _digest(content: Any) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def _present(values: Mapping[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in values.items() if value not in (None, [], {})}


def _number(value: Any) -> int | float | None:
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def _metrics(info: Mapping[str, Any]) -> dict[str, int]:
    found = {name: info.get(field) for field, name in METRICS.items()}
    return {
        name: value
        for name, value in found.items()
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
    }


def _words(value: Any) -> list[str]:
    return [one for one in value if isinstance(one, str) and one] if isinstance(value, list) else []


def _chapters(value: Any) -> list[dict[str, Any]]:
    found = []
    for one in value if isinstance(value, list) else []:
        if isinstance(one, dict) and _number(one.get("start_time")) is not None:
            part = {
                "start": one["start_time"],
                "end": _number(one.get("end_time")),
                "title": text_of(one.get("title")),
            }
            found.append(_present(part) | {"start": one["start_time"]})
    return found


def _author(info: Mapping[str, Any]) -> dict[str, Any] | None:
    return _person(
        info.get("channel_id") or info.get("uploader_id"),
        info.get("channel") or info.get("uploader") or info.get("creator"),
    )


def _person(number: Any, name: Any) -> dict[str, Any] | None:
    own = str(number) if number not in (None, "") else None
    shown = text_of(name) or own
    return {"native_id": own, "name": shown, "entity_id": None} if shown else None


def _moment(value: Any) -> str | None:
    if _number(value) is None:
        return None
    try:
        return stamp(dt.datetime.fromtimestamp(int(value), dt.UTC))
    except (OverflowError, OSError, ValueError):
        return None


def _shown(text: str | None) -> str | None:
    """A plain text as safe HTML, with its links."""
    if text is None:
        return None
    parts, end = [], 0
    for match in _URL.finditer(text):
        address = html.escape(match.group(0))
        parts.append(html.escape(text[end : match.start()], quote=False))
        parts.append(f'<a href="{address}" rel="nofollow noopener">{address}</a>')
        end = match.end()
    parts.append(html.escape(text[end:], quote=False))
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", "".join(parts)) if part.strip()]
    return "".join(f"<p>{part.replace(chr(10), '<br>')}</p>" for part in paragraphs) or None


__all__ = ["PLATFORM", "Key", "VideoEntities", "comment_id", "video_of"]
