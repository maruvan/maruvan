"""The normalizer of the wiki strategies (FR-ENT-07)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, ClassVar

from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION

from .base import WikiCapture
from .confluence import ConfluenceApi, ConfluenceCapture
from .dokuwiki import DokuWikiApi, DokuWikiCapture
from .entities import wiki_entities
from .mediawiki import MediaWikiApi, MediaWikiCapture
from .wikijs import WikiJsCapture, WikiJsGraphql
from .xwiki import XWikiApi, XWikiCapture

ENGINES: dict[str, type[WikiCapture]] = {
    MediaWikiApi.id: MediaWikiCapture,
    ConfluenceApi.id: ConfluenceCapture,
    DokuWikiApi.id: DokuWikiCapture,
    XWikiApi.id: XWikiCapture,
    WikiJsGraphql.id: WikiJsCapture,
}


class WikiNormalizer:
    """Pages and files of a wiki from ``data/wiki/``, one layout for all engines."""

    id: ClassVar[str] = "wiki"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset(ENGINES)

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        engine = ENGINES[capture.strategy]
        yield from wiki_entities(capture, engine.platform, engine.page_text)


__all__ = ["ENGINES", "WikiNormalizer"]
