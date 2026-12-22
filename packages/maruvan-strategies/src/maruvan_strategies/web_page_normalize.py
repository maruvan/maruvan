"""The normalizer of ``web.page.browser``: pages from what the browser showed (FR-ENT-07).

``raw/browser/pages.jsonl`` has the title, the language and the text of each page as they were
on the screen. Captures of Maruvan 0.1 do not have the file: for them the lines come from the
entities of the package, the only place with the text.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from typing import Any, ClassVar

from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION

from .web_page_browser import FILE_FIELDS, PAGES, page_entity


class WebPageNormalizer:
    id: ClassVar[str] = "web.page"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"web.page.browser"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        browser = str(capture.manifest["environment"]["browser"])
        # two addresses may lead to the same page
        seen: Counter[str] = Counter()
        for row in _rows(capture):
            if row["record"] is None:
                continue  # it did not open
            url = row["final_url"]
            yield page_entity(capture, capture.ids.of("page", url, seen[url]), row, browser)
            seen[url] += 1


def _rows(capture: CaptureReader) -> Iterator[dict[str, Any]]:
    if capture.path(PAGES).is_file():
        yield from (row for _, row in capture.rows(PAGES))
        return
    for entity in capture.package_entities():
        extra, place = entity["extra"], entity["raw_ref"]
        yield {
            "url": extra.get("requested_url") or entity["url"],
            "final_url": entity["url"],
            "status": extra["status"],
            "mime": extra["mime"],
            "notes": extra.get("notes") or [],
            "title": entity["title"],
            "lang": entity["lang"],
            "text": entity["text"] or "",
            "files": {kind: extra[name] for kind, name in FILE_FIELDS.items() if name in extra},
            "record": {
                "file": place["artifact"].removeprefix("data/web/archive/"),
                "offset": place["locator"].removeprefix("offset:"),
            },
        }


__all__ = ["WebPageNormalizer"]
