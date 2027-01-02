"""Captures of pages that a browser recorded, with their pictures (FR-DIFF-05)."""

from __future__ import annotations

from typing import Any

from channel_fixture import png
from history_fixture import SITE, Past, page

Shot = tuple[int, int, int]
"""The colour of a picture."""


def shot_capture(past: Past, shots: dict[str, Shot | None], **fields: dict[str, Any]) -> str:
    """A capture of ``web.page.browser``: the pages by their path, each with the colour of its
    picture or without one. ``fields`` has more of ``extra`` of a page, by its path."""
    pages = [
        page(
            SITE + path,
            f"text of {path}",
            url=SITE + path,
            title=f"Page {path}",
            extra={
                "screenshot": f"data/screenshots/{n}.png" if color else None,
                "thumbnail": f"data/screenshots/{n}.thumb.webp" if color else None,
                **fields.get(path, {}),
            },
        )
        for n, (path, color) in enumerate(shots.items(), 1)
    ]
    capture = past.capture(pages, areas=[], strategy="web.page.browser")
    folder = past.folder(capture) / "data/screenshots"
    folder.mkdir(parents=True)
    for n, color in enumerate(shots.values(), 1):
        if color:
            (folder / f"{n}.png").write_bytes(png(64, 48, color))
            (folder / f"{n}.thumb.webp").write_bytes(b"small")
    return capture
