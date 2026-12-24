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
from typing import Literal

from maruvan_core.errors import UsageError
from maruvan_core.export import has_web
from maruvan_core.feed import is_feed
from maruvan_core.files import is_files
from maruvan_core.posts import is_posts
from maruvan_core.viewer import Viewer, is_website, replay_assets
from maruvan_core.viewer.server import SECRET_BYTES, Answer, Request

from .models import Language, View, ViewMode

KEPT = 8
"""Captures open at the same time; the one not looked at for the longest time is closed."""
PREFIX = "/view/"

Key = tuple[str, bool, Language]


@dataclass
class _Open:
    secret: str
    viewer: Viewer
    view: View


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
    ) -> View:
        """What shows a capture (FR-VIEW-06): the interface itself for a channel, for files and
        for the posts of a site, a page of its own for everything else."""
        web = has_web(capture)
        feed, files, posts = is_feed(capture), is_files(capture), is_posts(capture)
        own: tuple[tuple[ViewMode, bool, str], ...] = (
            ("feed", feed, "a channel or a chat"),
            ("files", files, "a folder or a file"),
            ("posts", posts, "a site through its CMS"),
        )
        for name, fits, what in own:
            if mode == name and not fits:
                raise UsageError(f"{capture.name} is not a capture of {what}")
            if fits and mode in (name, "auto"):
                return View(
                    capture_id=capture_id,
                    url=None,
                    mode=name,
                    can_feed=feed,
                    can_files=files,
                    can_posts=posts,
                    can_replay=web,
                    replay_missing=False,
                )
        replay = mode == "replay" or (mode == "auto" and is_website(capture))
        missing = replay and mode == "auto" and replay_assets() is None
        if missing:
            replay = False  # the text of its pages is better than nothing
        key = (capture_id, replay, language)
        with self._lock:
            found = self._open.get(key)
            if found is not None:
                self._open.move_to_end(key)
                return found.view.model_copy(update={"replay_missing": missing})
        # reads all entities of a capture without a web copy: other requests do not wait for it
        viewer = Viewer(capture, replay=replay, language=language, shell_origin=self.origin)
        viewer.start()
        secret = secrets.token_urlsafe(SECRET_BYTES)
        view = View(
            capture_id=capture_id,
            url=f"{PREFIX}{secret}/",
            mode="replay" if replay else "static",
            can_feed=feed,
            can_files=files,
            can_posts=posts,
            can_replay=web,
            replay_missing=missing,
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
        return view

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
