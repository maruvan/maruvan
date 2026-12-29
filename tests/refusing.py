"""A source that begins to refuse: a gate between Maruvan and any test server, and what the tests of
refused requests and lists share."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import bagit
import httpx
import pytest

from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import HttpSession
from maruvan_strategies.wiki.base import WikiCapture
from wikis_fixture import Wiki

PAGES = {"main/home": "Home", "main/guide": "Guide", "main/old": "Old", "talk/home": "Talk"}
FILES = {"main/home/a.png": b"first", "main/guide/b.png": b"second"}
STATUSES = {
    400: {ExitCode.ERROR},
    401: {ExitCode.NEEDS_ACCESS},
    403: {ExitCode.NEEDS_ACCESS, ExitCode.BLOCKED},  # what the answer says decides (FR-JOB-15)
    404: {ExitCode.UNAVAILABLE},
    410: {ExitCode.UNAVAILABLE},
}
FAR = 10**9


class _Page(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"<h1>No</h1>"


class Gate:
    """Between Maruvan and the source. It counts the requests of a run, answers ``status`` itself
    from the request ``refuse`` on, and stops the run at the request ``stop`` as Ctrl+C does."""

    def __init__(self) -> None:
        self.status = 404
        self.found = 0
        """The request that named the first page of a wiki."""
        self.part = ""
        """Only requests whose address has it are refused."""
        self.open()

    def open(self, *, refuse: int = FAR, stop: int = FAR) -> None:
        """For the next run."""
        self.refuse, self.stop, self.count = refuse, stop, 0

    def answer(self, request: httpx.Request) -> httpx.Response | None:
        self.count += 1
        if self.count == self.stop:
            raise KeyboardInterrupt
        if self.count < self.refuse or self.part not in str(request.url):
            return None
        headers = {"Content-Type": "text/html"}
        return httpx.Response(self.status, headers=headers, stream=_Page(), request=request)


def gate_for(monkeypatch: pytest.MonkeyPatch) -> Gate:
    """A gate before every request of the runs that follow."""
    found = Gate()
    send, queue = HttpSession._send_request, WikiCapture.queue_page

    async def through(self: HttpSession, request: httpx.Request, **settings: Any) -> httpx.Response:
        return found.answer(request) or await send(self, request, **settings)

    def queued(self: WikiCapture[Any], *page: Any) -> bool:
        found.found = found.found or found.count
        return queue(self, *page)

    monkeypatch.setattr(HttpSession, "_send_request", through)
    monkeypatch.setattr(WikiCapture, "queue_page", queued)
    return found


def captures(storage: Path) -> list[Path]:
    return sorted(storage.rglob("captures/*"))


def goes_on(wiki: Wiki, gate: Gate, kept: Path) -> None:
    """The same command goes on with the capture that was kept, and saves the whole wiki."""
    gate.open()
    result = wiki.run()
    assert result.exit_code == 0, result.message
    assert result.capture_dir == kept.with_suffix("")
    assert captures(wiki.storage) == [result.capture_dir]
    assert wiki.there() == wiki.there_now()
    bagit.Bag(str(result.capture_dir)).validate()
