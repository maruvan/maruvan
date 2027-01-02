"""Two captures of a project side by side in the interface (FR-DIFF-01…03, FR-DIFF-05, AC-27).

What differs is the document of ``maruvan captures diff`` (:mod:`maruvan_core.compare`), so the
page and the command have the same lists. Here it becomes what a page may get: no paths, only
addresses that may be links, and of a long text only the beginning of what changed. The rest of one
object comes when somebody asks for it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from maruvan_core.compare import CaptureDamaged, CapturesChanged, compare_captures
from maruvan_core.opened import date_text, web_address
from maruvan_core.storage import Storage

from .failures import ApiError, NotFound
from .models import CaptureDiff, DiffQuery, DiffText, DiffTextQuery
from .opened import FilesServer

LISTED_CHARS = 800
"""As much of the changed places of a text goes with the list."""
TEXT_CHARS = 200_000
"""As much of them a page shows of one object."""


class Differences:
    def __init__(self, storage: Storage, locate: Callable[[str], Path], files: FilesServer) -> None:
        self.storage = storage
        self.locate = locate
        self.files = files

    def page(self, capture_id: str, other_id: str, query: DiffQuery) -> CaptureDiff:
        found = self._compare(
            capture_id,
            other_id,
            change=query.change,
            kind=query.kind,
            limit=query.limit,
            cursor=query.cursor,
        )
        return CaptureDiff.model_validate(
            {
                **found,
                "project_id": found["project"]["id"],
                "earlier": found["from"],
                "later": found["to"],
                "items": [_item(item) for item in found["items"]],
                "damaged": len(found["errors"]),
                "screenshots": [self._pictures(found, one) for one in found["screenshots"]],
            }
        )

    def _pictures(self, found: dict[str, Any], one: dict[str, Any]) -> dict[str, Any]:
        """The screenshots as files of the two packages (:mod:`.packages`)."""
        self.files.start()
        sides = {}
        for name, capture in (("before", found["from"]), ("after", found["to"])):
            if (shot := one[name]) is not None:
                path = Path(shot["path"])
                inside = quote(path.relative_to(capture["path"]).as_posix(), safe="")
                address = self.files.address(capture["capture_id"], "package", inside, path.name)
                shot = {**shot, "file_url": address}
            sides[name] = shot
        return {**one, **sides, "url": web_address(one["url"])}

    def text(self, capture_id: str, other_id: str, query: DiffTextQuery) -> DiffText:
        found = self._compare(capture_id, other_id, item=(query.kind, query.native_id))
        if not found["items"]:
            raise NotFound(f"{query.kind} {query.native_id!r} does not differ")
        places, cut = shorten(found["items"][0].get("places", []), TEXT_CHARS)
        return DiffText.model_validate({"places": places, "cut": cut})

    def _compare(self, capture_id: str, other_id: str, **options: Any) -> dict[str, Any]:
        folders = [self.locate(one) for one in (capture_id, other_id)]
        with refusals():
            return compare_captures(
                self.storage,
                folders[0].parent.parent,
                [str(folder) for folder in folders],
                texts=True,
                **options,
            )


@contextmanager
def refusals() -> Iterator[None]:
    """Say why captures cannot be compared in words that the pages know."""
    try:
        yield
    except CaptureDamaged as exc:
        raise ApiError(422, "capture_damaged", str(exc)) from None
    except CapturesChanged as exc:
        raise ApiError(409, "captures_changed", str(exc)) from None


def _item(item: dict[str, Any]) -> dict[str, Any]:
    places, cut = shorten(item.get("places", []), LISTED_CHARS)
    return {
        **item,
        "url": web_address(item["url"]),
        "created_at": date_text(item["created_at"]),
        "places": places,
        "cut": cut,
    }


def shorten(
    places: list[list[dict[str, str]]], limit: int
) -> tuple[list[list[dict[str, str]]], bool]:
    """The places up to so many characters, and whether something was left out."""
    shown: list[list[dict[str, str]]] = []
    for place in places:
        kept: list[dict[str, str]] = []
        for run in place:
            if limit <= 0:
                break
            kept.append({**run, "text": run["text"][:limit]})
            limit -= len(run["text"])
        if kept:
            shown.append(kept)
        if limit <= 0:
            return shown, limit < 0 or place is not places[-1] or len(kept) < len(place)
    return shown, False
