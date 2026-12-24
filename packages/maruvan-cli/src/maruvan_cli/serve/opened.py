"""The captures that the viewers of the interface have open, and the server of their files
(ADR-0041, ADR-0042, ADR-0043)."""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote

from maruvan_core.errors import MaruvanError, UsageError
from maruvan_core.opened import CaptureClosed, OpenedCapture, entities_stamp
from maruvan_core.storage import Storage
from maruvan_core.viewer import FILE_CSP
from maruvan_core.viewer.server import Answer, LocalServer, Request

from .failures import ApiError

log = logging.getLogger(__name__)

KEPT = 4
"""Captures that a viewer has open at the same time; the one not looked at for the longest time
is closed. It is read again when somebody comes back to it."""
SHOWN = ("image", "video", "audio")
"""What a browser shows in place; everything else is only downloaded (FR-VIEW-33)."""
PDF = "application/pdf"
"""Browsers have a viewer for it, which runs apart from the page that opened it."""

Content = Callable[[str, str, dict[str, list[str]]], tuple[Path, str, str] | None]
"""The file, its type and its name, of what is named in a capture."""


class Opened[T: OpenedCapture]:
    """The captures of one viewer."""

    def __init__(
        self,
        storage: Storage,
        locate: Callable[[str], Path],
        files: FilesServer,
        *,
        kind: type[T],
        fits: Callable[[Path], bool],
        what: str,
    ) -> None:
        self.storage = storage
        self.locate = locate
        """The folder of a capture; an error when there is none."""
        self.files = files
        self.kind = kind
        self.fits = fits
        self.what = what
        """What the captures of this viewer are of, for an error."""
        self._lock = threading.Lock()
        self._open: OrderedDict[str, T] = OrderedDict()
        self._opening: dict[str, threading.Lock] = {}
        self._closed = False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            opened = list(self._open.values())
            self._open.clear()
        for one in opened:
            one.close()

    def use[R](self, capture_id: str, work: Callable[[T], R]) -> R:
        """Do something with a capture, which is opened first when it has to be."""
        for _ in range(3):
            try:
                return work(self._get(capture_id))
            except CaptureClosed:
                continue  # others were opened meanwhile
        raise ApiError(503, "busy", "too many captures are open at once")

    def _get(self, capture_id: str) -> T:
        folder = self.locate(capture_id)
        with self._lock:
            opening = self._opening.setdefault(capture_id, threading.Lock())
        with opening:  # a page asks for several things at once, and one of them opens it
            with self._lock:
                known = self._open.get(capture_id)
                if known and known.capture == folder and known.stamp == entities_stamp(folder):
                    self._open.move_to_end(capture_id)
                    return known
            if not self.fits(folder):
                raise UsageError(f"{folder.name} is not a capture of {self.what}")
            opened = self.kind(folder, self.storage)
            old = []
            with self._lock:
                if capture_id in self._open:
                    old.append(self._open.pop(capture_id))
                self._open[capture_id] = opened
                if not self._closed:
                    self.files.start()
                while len(self._open) > (0 if self._closed else KEPT):
                    old.append(self._open.popitem(last=False)[1])
            for one in old:
                one.close()
            return opened


class FilesServer(LocalServer):
    """The origin of the saved files. It has no pages, and what is opened from it runs nothing.
    Its address is known from the start, because the policy of the pages names it; it answers
    from the first capture on that a viewer opens."""

    def __init__(self) -> None:
        self.contents: dict[str, Content] = {}
        """Who gives what an address names, by its second part."""
        self._starting = threading.Lock()
        self._ended = False
        super().__init__()

    def start(self) -> None:
        with self._starting:
            if not self.running and not self._ended:
                self.running = True
                threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self) -> None:
        with self._starting:
            self._ended = True
        if self.running:
            self.shutdown()
        self.server_close()

    def address(self, capture_id: str, what: str, *path: str) -> str:
        parts = "/".join(quote(part, safe="") for part in (capture_id, what, *path))
        return f"{self.base_url}{parts}"

    @property
    def policy(self) -> str:
        return FILE_CSP

    def answer(self, request: Request) -> Answer | None:
        capture_id, _, rest = request.path.partition("/")
        what, _, rest = rest.partition("/")
        content = self.contents.get(what)
        if content is None:
            return None
        query = parse_qs(request.query, keep_blank_values=True)
        try:
            found = content(capture_id, rest.partition("/")[0], query)
        except (MaruvanError, ApiError) as exc:
            log.warning("a file of a capture was not given: %s", type(exc).__name__)
            return None
        return None if found is None else _answer(*found, download="download" in query)


def _answer(source: Path, mime: str, name: str, *, download: bool) -> Answer:
    place = "inline"
    kind = mime.partition(";")[0].strip().lower()
    if kind != PDF and kind.partition("/")[0] not in SHOWN:
        mime, place = "application/octet-stream", "attachment"
    if download:
        place = "attachment"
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


def add_addresses(nodes: list[dict[str, Any]], address: Callable[[str], str]) -> None:
    """Give the pictures, films and sounds of a document the addresses of their files."""
    for node in nodes:
        if node["item"]:
            node["file_url"] = address(node["item"])
        add_addresses(node["children"], address)


__all__ = ["KEPT", "FilesServer", "Opened", "add_addresses"]
