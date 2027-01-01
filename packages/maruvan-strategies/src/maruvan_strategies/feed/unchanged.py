"""What did not change in a feed since the captures before (FR-VER-02, ADR-0058, item 7).

The pages of a feed are saved as a whole in every capture, also in an incremental one. What an
incremental capture leaves to those before it:

- an entry that a reader could not tell from the last version of it: it has a line ``same`` and
  no entity;
- a file of which the feed says what it said when the file was saved: its address, its type and
  its size. Without a size the feed proves nothing, and the server is asked with the validators
  of the saved file; a 304 means the same.
"""

from __future__ import annotations

import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from maruvan_core.context import JobContext

from ..listed import same
from ..wordpress.unchanged import mark_of
from .document import Medium
from .entities import Key, Saved, mark_of_medium


@dataclass(frozen=True)
class EarlierFile:
    capture: str
    path: str
    name: str | None
    bytes: int
    declared: tuple[Any, ...]
    etag: str | None
    last_modified: str | None

    def proved_by(self, medium: Medium) -> bool:
        return medium.size is not None and self.declared == (medium.type, medium.size)

    def same(self, saved: Saved) -> Saved:
        """What becomes of a file that did not change."""
        return saved.but(
            "same", capture=self.capture, path=self.path, name=self.name, bytes=self.bytes
        )

    @property
    def condition(self) -> dict[str, str]:
        """Headers of a request that gets a 304 when the file is the same."""
        named = {"If-None-Match": self.etag, "If-Modified-Since": self.last_modified}
        return {name: value for name, value in named.items() if value}


class Earlier:
    """The entries and the files that the captures before an incremental one have. A full capture
    has none."""

    def __init__(self, ctx: JobContext) -> None:
        self._posts: dict[str, tuple[str, str]] = {}
        self._files: dict[str, EarlierFile | None] = {}
        self.lines: list[dict[str, Any]] = []
        """About the entries that were left to earlier captures."""
        if not ctx.previous.incremental:
            return
        try:
            for capture, entity, whole in ctx.previous.saved(("post", "media")):
                # the newest version is the one to compare with, whatever came before it
                native_id = str(entity.get("native_id"))
                if entity.get("kind") == "post":
                    self._posts.setdefault(native_id, (capture, mark_of(entity)))
                else:
                    self._files.setdefault(native_id, _file(capture, entity) if whole else None)
        except (EOFError, OSError, ValueError, zlib.error) as exc:
            # what was read is right; what is not known is saved again
            ctx.events.warning(f"an earlier capture cannot be read to its end: {exc}")

    @property
    def paths(self) -> set[str]:
        """``files/…`` of the earlier captures: a new file gets another name, because a text
        names a file by its path."""
        return {found.path for found in self._files.values() if found is not None}

    def file(self, medium: Medium) -> EarlierFile | None:
        return self._files.get(medium.key)

    def leaves(self, entity: dict[str, Any], parent: Key) -> bool:
        """Whether an entry is left to an earlier capture. Also notes the line about it."""
        capture, mark = self._posts.get(entity["native_id"], (None, None))
        if capture is None or mark != mark_of(entity):
            return False
        about = {name: entity[name] for name in ("title", "url", "created_at", "edited_at")}
        self.lines.append(same("post", entity["native_id"], capture, parent, **about))
        return True


def _file(capture: str, entity: Mapping[str, Any]) -> EarlierFile | None:
    file, extra = entity.get("file") or {}, entity.get("extra") or {}
    path = str(file.get("path") or "").removeprefix("data/")
    if not path:
        return None
    return EarlierFile(
        capture=capture,
        path=path,
        name=entity.get("title"),
        bytes=int(file.get("size") or 0),
        declared=mark_of_medium(entity),
        etag=extra.get("etag"),
        last_modified=extra.get("last_modified"),
    )


def line_of(saved: Saved, parent: Key) -> dict[str, Any]:
    """The line about a file that did not change."""
    assert saved.capture is not None
    return same(
        *("media", saved.url, saved.capture, parent),
        title=saved.title or saved.name,
        url=saved.url,
        created_at=saved.created_at,
        size=saved.bytes,
    )


__all__ = ["Earlier", "EarlierFile", "line_of"]
