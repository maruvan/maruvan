"""Open feeds: channels that the pages show themselves, and the server of their media
(FR-VIEW-20..26, ADR-0041).

The text of a feed goes to the pages as data. Its files do not come from the server of the
interface: one of them opened by itself, such as a picture with scripts inside, would run with
the rights of the interface. They have a server of their own, which only gives files.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote

from maruvan_core.errors import MaruvanError, UsageError
from maruvan_core.feed import Feed, FeedClosed, Filters, feed_stamp, is_feed
from maruvan_core.storage import Storage
from maruvan_core.viewer import FILE_CSP
from maruvan_core.viewer.server import Answer, LocalServer, Request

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

log = logging.getLogger(__name__)

KEPT = 4
"""Feeds open at the same time; the one not looked at for the longest time is closed. It is
read again when somebody comes back to it."""
SHOWN = ("image", "video", "audio")
"""What a browser shows in place; everything else is only downloaded (FR-VIEW-33)."""


class Feeds:
    def __init__(self, storage: Storage, locate: Callable[[str], Path]) -> None:
        self.storage = storage
        self.locate = locate
        """The folder of a capture; an error when there is none."""
        self.files = FilesServer(self)
        self._lock = threading.Lock()
        self._open: OrderedDict[str, Feed] = OrderedDict()
        self._opening: dict[str, threading.Lock] = {}
        self._closed = False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            feeds = list(self._open.values())
            self._open.clear()
        if self.files.running:
            self.files.shutdown()
        self.files.server_close()
        for feed in feeds:
            feed.close()

    def use[T](self, capture_id: str, work: Callable[[Feed], T]) -> T:
        """Do something with the feed of a capture, which is opened first when it has to be."""
        for _ in range(3):
            try:
                return work(self._feed(capture_id))
            except FeedClosed:
                continue  # others were opened meanwhile
        raise ApiError(503, "busy", "too many captures are open at once")

    def _feed(self, capture_id: str) -> Feed:
        folder = self.locate(capture_id)
        with self._lock:
            opening = self._opening.setdefault(capture_id, threading.Lock())
        with opening:  # a page asks for several things at once, and one of them opens it
            with self._lock:
                feed = self._open.get(capture_id)
                if feed is not None and feed.capture == folder and feed.stamp == feed_stamp(folder):
                    self._open.move_to_end(capture_id)
                    return feed
            if not is_feed(folder):
                raise UsageError(f"{folder.name} is not a capture of a channel or a chat")
            feed = Feed(folder, self.storage)
            old = []
            with self._lock:
                if capture_id in self._open:
                    old.append(self._open.pop(capture_id))
                self._open[capture_id] = feed
                if not self.files.running and not self._closed:
                    # its address is known from the start: the policy of the pages names it
                    self.files.running = True
                    threading.Thread(target=self.files.serve_forever, daemon=True).start()
                while len(self._open) > (0 if self._closed else KEPT):
                    old.append(self._open.popitem(last=False)[1])
            for one in old:
                one.close()
            return feed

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
        path = "/".join(quote(part, safe="") for part in (capture_id, "file", entity_id, name))
        return f"{self.files.base_url}{path}"

    def _image(self, capture_id: str, url: str) -> str:
        return f"{self.files.base_url}{quote(capture_id)}/image?url={quote(url, safe='')}"


class FilesServer(LocalServer):
    """The origin of the media. It has no pages, and what is opened from it runs nothing."""

    def __init__(self, feeds: Feeds) -> None:
        self.feeds = feeds
        super().__init__()

    @property
    def policy(self) -> str:
        return FILE_CSP

    def answer(self, request: Request) -> Answer | None:
        capture_id, _, rest = request.path.partition("/")
        what, _, rest = rest.partition("/")
        try:
            if what == "file":
                entity_id = rest.partition("/")[0]
                found = self.feeds.use(capture_id, lambda feed: feed.file(entity_id))
                return None if found is None else _answer(*found)
            if what == "image":
                url = parse_qs(request.query).get("url", [""])[0]
                image = self.feeds.use(capture_id, lambda feed: feed.image(url))
                return None if image is None else _answer(*image, "image")
        except (MaruvanError, ApiError) as exc:
            log.warning("a file of a capture was not given: %s", type(exc).__name__)
        return None


def _answer(source: Path, mime: str, name: str) -> Answer:
    place = "inline"
    if mime.partition("/")[0] not in SHOWN:
        mime, place = "application/octet-stream", "attachment"
    return Answer(
        source,
        mime,
        {
            "Content-Disposition": f"{place}; filename*=UTF-8''{quote(name, safe='')}",
            # The interface shows it and is another origin. Browsers take no two addresses of
            # 127.0.0.1 for one site; that no other page has the address is the secret in it.
            "Cross-Origin-Resource-Policy": "cross-origin",
        },
    )


def _filters(query: FeedFilter) -> Filters:
    text = (query.q or "").strip()
    return Filters(query=text or None, kind=query.kind, since=query.since, until=query.until)
