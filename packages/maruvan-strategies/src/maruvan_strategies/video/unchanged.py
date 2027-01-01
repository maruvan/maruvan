"""What did not change in a list of videos since the captures before (FR-VER-02, ADR-0062,
item 9).

A list is read as a whole in every capture. What an incremental capture leaves to those before it:

- a video whose title in the list is the one that was saved: nobody asks for its page again, and
  it has a line ``same``, and so have its files and its comments;
- a file of a video that is asked for again, because its title changed or because it is the
  address of the project: the picture when its size in pixels is the same, a subtitle and the
  cover when their bytes are.
"""

from __future__ import annotations

import zlib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any, get_args

from maruvan_core.context import JobContext

from ..listed import same
from .entities import video_of
from .info import Entry
from .state import File, Role, Video


@dataclass(frozen=True)
class EarlierVideo:
    capture: str
    title: str | None
    url: str | None
    created_at: str | None


class Earlier:
    """The videos that the captures before an incremental one have. A full capture has none."""

    def __init__(self, ctx: JobContext) -> None:
        self.ctx = ctx
        self._videos: dict[str, EarlierVideo] = {}
        self._files: dict[str, dict[str, tuple[File, int | None] | None]] = {}
        if not ctx.previous.incremental:
            return
        try:
            for capture, entity, whole in ctx.previous.saved(("video", "media")):
                # the newest version is the one to compare with, whatever came before it
                native_id = str(entity.get("native_id"))
                if entity.get("kind") == "video":
                    self._videos.setdefault(
                        native_id,
                        EarlierVideo(
                            capture,
                            *(entity.get(name) for name in ("title", "url", "created_at")),
                        ),
                    )
                else:
                    files = self._files.setdefault(video_of(native_id), {})
                    files.setdefault(native_id, _file(capture, entity) if whole else None)
        except (EOFError, OSError, ValueError, zlib.error) as exc:
            # what was read is right; what is not known is saved again
            ctx.events.warning(f"an earlier capture cannot be read to its end: {exc}")

    @property
    def paths(self) -> set[str]:
        """``files/…`` of the earlier captures: a new file gets another name."""
        files = (found for known in self._files.values() for found in known.values())
        return {found[0].path for found in files if found is not None}

    def video(self, entry: Entry) -> EarlierVideo | None:
        """The video of an entry when the list says nothing new of it and all its files are
        there."""
        known, files = self._videos.get(entry.key), self._files.get(entry.key, {})
        if known is None or entry.title is None or known.title != entry.title:
            return None
        return known if files.get(f"{entry.key}/video") and all(files.values()) else None

    def files(self, video: str) -> tuple[File, ...]:
        known = self._files.get(video, {}).values()
        return tuple(found[0] for found in known if found is not None)

    def picture(self, video: str, height: int | None) -> File | None:
        """The saved video, when it has as many lines as the site gives now."""
        found = self._files.get(video, {}).get(f"{video}/video")
        return found[0] if found is not None and found[1] == height else None

    def same_file(self, video: str, file: File) -> File | None:
        """The same bytes of an earlier capture."""
        found = self._files.get(video, {}).get(file.native_id(video))
        return found[0] if found is not None and found[0].sha256 == file.sha256 else None

    def comments(self, videos: set[str]) -> Iterator[dict[str, Any]]:
        """The lines about the comments of videos that nobody asked about."""
        if not videos or not self.ctx.previous.incremental:
            return
        seen: set[str] = set()
        try:
            for capture, entity, _ in self.ctx.previous.saved(("comment",)):
                native_id = str(entity.get("native_id"))
                video = video_of(native_id)
                if video in videos and native_id not in seen:
                    seen.add(native_id)
                    yield same("comment", native_id, capture, ("video", video))
        except (EOFError, OSError, ValueError, zlib.error):
            return  # it was told when the videos were read


def _file(capture: str, entity: Mapping[str, Any]) -> tuple[File, int | None] | None:
    """A saved file, and the height of its picture."""
    file, extra = entity.get("file") or {}, entity.get("extra") or {}
    path = str(file.get("path") or "").removeprefix("data/")
    role: Role | None = next((one for one in get_args(Role) if one == extra.get("role")), None)
    if not path or role is None:
        return None
    native_id = str(entity["native_id"])
    text = role in ("subtitles", "captions")
    saved = File(
        role=role,
        path=path,
        name=str(entity.get("title") or path.rpartition("/")[2]),
        bytes=int(file.get("size") or 0),
        mime=file.get("mime"),
        sha256=str(file.get("sha256")),
        lang=native_id.rpartition("/")[2] if text else None,
        capture=capture,
    )
    return saved, (extra.get("format") or {}).get("height")


def unchanged(video: Video, known: EarlierVideo, files: tuple[File, ...]) -> Video:
    """A video that is left to an earlier capture."""
    return replace(
        video,
        state="same",
        capture=known.capture,
        created_at=video.created_at or known.created_at,
        files=files,
    )


__all__ = ["Earlier", "EarlierVideo", "unchanged"]
