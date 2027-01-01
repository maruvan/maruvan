"""The normalizer of ``feed.rss``: the entities again from ``raw/feed/`` (FR-ENT-07)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, ClassVar

from maruvan_core.checked import CHECKED, read_checked
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION

from .document import parse_feed
from .entities import FeedEntities, Key, Saved
from .pages import MEDIA, PAGES, Reading


class FeedNormalizer:
    id: ClassVar[str] = "feed"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"feed.rss"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        same = _unchanged(capture)

        def leaves(entity: dict[str, Any], parent: Key) -> bool:
            return entity["native_id"] in same

        media = {line["url"]: Saved.read(line) for _, line in capture.rows(MEDIA)}
        entities = FeedEntities(capture, media, leaves)
        limit = capture.options.get("max_entries")
        reading = Reading(limit if isinstance(limit, int) else None)
        for _, page in capture.rows(PAGES):
            if "file" not in page:
                continue  # an answer that was no feed
            data = capture.sound(page["file"]).read_bytes()
            document = parse_feed(data, page.get("content_type"), page["base"])
            entries = reading.add(page["url"], document)
            yield from entities.page(reading.pages, document, entries)


def _unchanged(capture: CaptureReader) -> set[str]:
    """The entries that an incremental capture left to those before it."""
    path = capture.data / CHECKED
    if not path.exists():
        return set()
    lines = read_checked(path)
    return {line.native_id for line in lines if line.kind == "post" and line.capture is not None}


__all__ = ["FeedNormalizer"]
