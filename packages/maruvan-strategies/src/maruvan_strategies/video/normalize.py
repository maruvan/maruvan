"""The normalizer of ``video.ytdlp``: the entities again from ``raw/yt-dlp/`` (FR-ENT-07)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, ClassVar

from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION

from .entities import VideoEntities
from .state import LISTS, VIDEOS, Video


class VideoNormalizer:
    id: ClassVar[str] = "video"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"video.ytdlp"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        videos = (Video.read(line) for _, line in capture.rows(VIDEOS))
        lists = [line for _, line in capture.rows(LISTS, optional=True)]
        yield from VideoEntities(capture).all(lists, videos)


__all__ = ["VideoNormalizer"]
