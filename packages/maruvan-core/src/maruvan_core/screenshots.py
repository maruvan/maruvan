"""The pictures of pages that a browser capture took (FR-VIEW-12, FR-DIFF-05, ADR-0071).

``web.page.browser`` writes ``data/screenshots/<n>.png`` and a thumbnail for each page and names
both in the entity of the page. An imported package may say anything there, so a name is only
believed when it is one of those and the file is in the package.
"""

from __future__ import annotations

import filecmp
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .export import has_entities, iter_entities

FOLDER = "data/screenshots"
SCREENSHOT = re.compile(r"data/screenshots/(\d{1,9}\.png)")
THUMBNAIL = re.compile(r"data/screenshots/(\d{1,9}\.thumb\.webp)")
NOT_WHOLE = ("screenshot_cut", "screenshot_viewport_only")
"""Notes of a page whose picture does not show all of it."""
_PNG = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class Screenshot:
    path: Path
    title: str | None
    width: int
    height: int
    whole: bool
    """The picture shows the page down to its end."""


def page_pictures(capture: Path, pattern: re.Pattern[str]) -> Iterator[tuple[dict[str, Any], Path]]:
    """The pages of a capture with their picture: ``SCREENSHOT`` or ``THUMBNAIL``. A capture
    without screenshots, such as a crawl of a million pages, is not read for it."""
    folder = capture / FOLDER
    if folder.is_symlink() or not folder.is_dir() or not has_entities(capture):
        return
    field = "screenshot" if pattern is SCREENSHOT else "thumbnail"
    for entity in iter_entities(capture):
        extra = entity.get("extra")
        name = extra.get(field) if isinstance(extra, dict) else None
        named = pattern.fullmatch(str(name))
        if entity.get("kind") == "page" and entity.get("url") and named:
            path = folder / named[1]
            if path.is_file() and not path.is_symlink():
                yield entity, path


def screenshots(capture: Path) -> dict[str, Screenshot]:
    """The screenshots of a capture by the address that was asked for: where it led may be
    another address in every capture."""
    found: dict[str, Screenshot] = {}
    for entity, path in page_pictures(capture, SCREENSHOT):
        size = _size(path)
        if size is None:
            continue
        extra = entity["extra"]
        notes = extra.get("notes")
        title = entity.get("title")
        found.setdefault(
            str(extra.get("requested_url") or entity["url"]),
            Screenshot(
                path,
                title if isinstance(title, str) else None,
                *size,
                whole=not isinstance(notes, list) or not any(one in NOT_WHOLE for one in notes),
            ),
        )
    return found


def compare_screenshots(before: Path, after: Path) -> list[dict[str, Any]]:
    """The pages that have a screenshot in one of two captures, as the later one lists them, with
    both pictures. ``same``: both files are the same; points are not compared."""
    old, new = screenshots(before), screenshots(after)
    return [
        {
            "url": url,
            "title": next((one.title for one in (new.get(url), old.get(url)) if one), None),
            "same": url in old
            and url in new
            and filecmp.cmp(old[url].path, new[url].path, shallow=False),
            "before": _about(old.get(url)),
            "after": _about(new.get(url)),
        }
        for url in [*new, *(url for url in old if url not in new)]
    ]


def _about(one: Screenshot | None) -> dict[str, Any] | None:
    if one is None:
        return None
    return {"path": str(one.path), "width": one.width, "height": one.height, "whole": one.whole}


def _size(path: Path) -> tuple[int, int] | None:
    """The width and the height that the file says; None for one that is no PNG."""
    try:
        with path.open("rb") as handle:
            head = handle.read(24)
    except OSError:
        return None
    if len(head) < 24 or not head.startswith(_PNG) or head[12:16] != b"IHDR":
        return None
    width, height = int.from_bytes(head[16:20]), int.from_bytes(head[20:24])
    return (width, height) if width and height else None


__all__ = ["SCREENSHOT", "THUMBNAIL", "compare_screenshots", "page_pictures", "screenshots"]
