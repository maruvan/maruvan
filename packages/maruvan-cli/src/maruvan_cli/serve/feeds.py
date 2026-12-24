"""Channels as feeds, which the pages show themselves (FR-VIEW-20..26, ADR-0041).

The text of a feed goes to the pages as data. Its files do not come from the server of the
interface: one of them opened by itself, such as a picture with scripts inside, would run with
the rights of the interface. They have a server of their own (:mod:`.opened`), which only gives
files.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from maruvan_core.feed import Feed, Filters, is_feed
from maruvan_core.storage import Storage

from .failures import ApiError
from .models import (
    FeedAbout,
    FeedDays,
    FeedFilter,
    FeedGallery,
    FeedMediaQuery,
    FeedPage,
    FeedPlace,
    FeedPlaceQuery,
    FeedQuery,
)
from .opened import FilesServer, Opened


class Feeds(Opened[Feed]):
    def __init__(self, storage: Storage, locate: Callable[[str], Path], files: FilesServer) -> None:
        super().__init__(
            storage, locate, files, kind=Feed, fits=is_feed, what="a channel or a chat"
        )
        files.contents["file"] = lambda capture_id, entity_id, _: self.use(
            capture_id, lambda feed: feed.file(entity_id)
        )
        files.contents["image"] = lambda capture_id, _, query: self.use(
            capture_id, lambda feed: feed.image(query.get("url", [""])[0])
        )

    # --- the answers of the API -----------------------------------------------------------

    def about(self, capture_id: str) -> FeedAbout:
        found = dict(self.use(capture_id, Feed.about))
        avatar = found["avatar"]
        if avatar is not None:
            found["avatar"] = (
                self._file(capture_id, avatar["id"], "avatar")
                if avatar["id"]
                else self._image(capture_id, avatar["url"])
            )
        return FeedAbout.model_validate(found)

    def page(self, capture_id: str, query: FeedQuery) -> FeedPage:
        found = self.use(
            capture_id,
            lambda feed: feed.page(
                offset=query.offset,
                limit=query.limit,
                filters=_filters(query),
                thread=query.thread,
                newest=query.newest,
            ),
        )
        for item in found["items"]:
            for media in item["media"]:
                self._add_url(capture_id, media)
            if item["link"] and item["link"]["image"]:
                item["link"]["image"] = self._image(capture_id, item["link"]["image"])
        return FeedPage.model_validate(found)

    def place(self, capture_id: str, query: FeedPlaceQuery) -> FeedPlace:
        found = self.use(
            capture_id,
            lambda feed: feed.place(
                item=query.item,
                day=query.day,
                filters=_filters(query),
                thread=query.thread,
                newest=query.newest,
            ),
        )
        if found is None:
            raise ApiError(404, "not_found", "the capture has no such message")
        return FeedPlace.model_validate(found)

    def days(self, capture_id: str, query: FeedFilter) -> FeedDays:
        days = self.use(capture_id, lambda feed: feed.days(_filters(query), query.thread))
        return FeedDays.model_validate({"days": days})

    def media(self, capture_id: str, query: FeedMediaQuery) -> FeedGallery:
        found = self.use(
            capture_id,
            lambda feed: feed.media(query.kind, offset=query.offset, limit=query.limit),
        )
        for one in found["media"]:
            self._add_url(capture_id, one["media"])
        return FeedGallery.model_validate(found)

    def _add_url(self, capture_id: str, media: dict[str, Any]) -> None:
        media["url"] = (
            self._file(capture_id, media["id"], media["name"] or "file") if media["id"] else None
        )

    def _file(self, capture_id: str, entity_id: str, name: str) -> str:
        return self.files.address(capture_id, "file", entity_id, name)

    def _image(self, capture_id: str, url: str) -> str:
        return f"{self.files.address(capture_id, 'image')}?{urlencode({'url': url})}"


def _filters(query: FeedFilter) -> Filters:
    text = (query.q or "").strip()
    return Filters(query=text or None, kind=query.kind, since=query.since, until=query.until)
