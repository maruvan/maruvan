"""Open captures: the page around each is a part of the main server, the saved content has a
server of its own (NFR-SEC-02, ADR-0038, ADR-0039).

Captures do not share an origin with each other either: a saved page could read the service
workers and the storage of the origin, and find other captures there.
"""

from __future__ import annotations

import hmac
import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode

from maruvan_core.errors import UsageError
from maruvan_core.export import has_web
from maruvan_core.feed import is_feed
from maruvan_core.files import has_documents, is_files
from maruvan_core.languages import Language
from maruvan_core.posts import is_posts
from maruvan_core.videos import is_videos
from maruvan_core.viewer import Viewer, is_website, replay_assets
from maruvan_core.viewer.server import SECRET_BYTES, Answer, Request
from maruvan_core.wacz import saved_address

from .models import View, ViewMode

KEPT = 8
"""Captures open at the same time; the one not looked at for the longest time is closed."""
PREFIX = "/view/"

Key = tuple[str, bool, Language]
SHOWN: dict[ViewMode, tuple[str, ...]] = {
    "feed": ("message", "comment", "media"),
    "files": ("file", "folder", "media"),
    "posts": ("post", "page", "comment", "media"),
    "videos": ("video", "channel", "playlist", "comment", "media"),
}
"""The kinds of entities that a viewer of the interface opens at."""


@dataclass
class _Open:
    secret: str
    viewer: Viewer
    view: View


def _at(view: View, place: str, item: str | None, missing: bool, not_installed: bool) -> View:
    """An open capture at the place that was asked for."""
    return view.model_copy(
        update={
            "url": f"{view.url}{place}",
            "item": item,
            "missing": missing,
            "replay_missing": not_installed,
        }
    )


class Views:
    def __init__(self, origin: str) -> None:
        self.origin = origin
        self._lock = threading.Lock()
        self._open: OrderedDict[Key, _Open] = OrderedDict()
        self._closed = False

    def open(
        self,
        capture_id: str,
        capture: Path,
        mode: ViewMode | Literal["auto"],
        language: Language,
        *,
        item: str | None = None,
        entity: dict[str, Any] | None = None,
        page: str | None = None,
    ) -> View:
        """What shows a capture (FR-VIEW-06): the interface itself for a channel, for files,
        for the posts of a site and for videos, a page of its own for everything else. A site
        with saved documents opens as the site, and a document of it as a file.

        ``item`` is an entity to open it at (FR-SRCH-05) and ``entity`` what is known of it:
        nothing when the capture does not have it. A viewer that would not show it gives way to
        the plain pages, which have every entity. ``page`` is an address to open the saved site
        at instead; only a web copy knows addresses."""
        missing = entity == {}
        found = None if missing else item
        kind = entity["kind"] if entity else None
        web = has_web(capture)
        feed, files, posts = is_feed(capture), is_files(capture), is_posts(capture)
        videos = is_videos(capture)
        documents = has_documents(capture)
        own: tuple[tuple[ViewMode, bool, str], ...] = (
            ("feed", feed, "a channel or a chat"),
            ("files", files or documents, "a folder or a file"),
            ("posts", posts, "a site through its CMS"),
            ("videos", videos, "videos"),
        )
        for name, fits, what in own:
            if mode == name and not fits:
                raise UsageError(f"{capture.name} is not a capture of {what}")
            shown = kind in SHOWN[name] or (kind is None and not (name == "files" and documents))
            if fits and (mode == name or (mode == "auto" and shown)):
                return View(
                    capture_id=capture_id,
                    url=None,
                    mode=name,
                    item=found,
                    missing=missing,
                    can_feed=feed,
                    can_files=files or documents,
                    can_posts=posts,
                    can_videos=videos,
                    can_replay=web,
                    replay_missing=False,
                )
        replay = mode == "replay" or (mode == "auto" and is_website(capture))
        not_installed = replay and mode == "auto" and replay_assets() is None
        if not_installed:
            replay = False  # the text of its pages is better than nothing
        place = ""
        if entity and item is not None:
            address = str(entity["url"] or "")
            saved = saved_address(capture / "data" / "web", address) if replay else None
            if saved is not None:
                place = f"?{urlencode({'page': saved})}"
            elif mode != "replay":
                replay, place = False, f"?{urlencode({'item': item})}"
            else:
                missing = True
        elif item is None and page is not None and replay:
            saved = saved_address(capture / "data" / "web", page)
            missing = saved is None
            place = f"?{urlencode({'page': saved})}" if saved is not None else ""
        key = (capture_id, replay, language)
        with self._lock:
            known = self._open.get(key)
            if known is not None:
                self._open.move_to_end(key)
                return _at(known.view, place, found, missing, not_installed)
        # reads all entities of a capture without a web copy: other requests do not wait for it
        viewer = Viewer(capture, replay=replay, language=language, shell_origin=self.origin)
        viewer.start()
        secret = secrets.token_urlsafe(SECRET_BYTES)
        view = View(
            capture_id=capture_id,
            url=f"{PREFIX}{secret}/",
            mode="replay" if replay else "static",
            item=None,
            missing=False,
            can_feed=feed,
            can_files=files or documents,
            can_posts=posts,
            can_videos=videos,
            can_replay=web,
            replay_missing=False,
        )
        extra = []
        with self._lock:
            if key in self._open:  # another request was faster
                extra.append(viewer)
                view = self._open[key].view
            else:
                self._open[key] = _Open(secret, viewer, view)
                while len(self._open) > (0 if self._closed else KEPT):
                    extra.append(self._open.popitem(last=False)[1].viewer)
        for old in extra:
            old.close()
        return _at(view, place, found, missing, not_installed)

    def answer(self, path: str, request: Request) -> tuple[Answer | None, str] | None:
        """The answer of the page of a capture and its policy; None for a wrong secret."""
        secret = path.removeprefix(PREFIX).partition("/")[0]
        with self._lock:
            for key, item in self._open.items():
                if hmac.compare_digest(secret.encode(), item.secret.encode()):
                    self._open.move_to_end(key)
                    break
            else:
                return None
        return item.viewer.shell.answer(request), item.viewer.shell.policy("'self'")

    def close(self) -> None:
        with self._lock:
            self._closed = True
            items = list(self._open.values())
            self._open.clear()
        for item in items:
            item.viewer.close()
