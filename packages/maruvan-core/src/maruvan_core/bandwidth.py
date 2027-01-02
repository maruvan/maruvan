"""The bandwidth limit of the user: how fast all of Maruvan downloads together (FR-NET-07).

``bandwidth`` in the settings file or ``MARUVAN_BANDWIDTH`` names the bytes per second. The limit
is of the computer and not of a capture, so every process takes its share from one place: the
file of :mod:`.pacing`, where a batch of bytes holds the line for the time it may take. Who reads
from the network calls :meth:`Bandwidth.take` after each read and is held back there, so that the
other side sends slower.

The requests of :mod:`.http` are counted in its connections. A program that Maruvan runs, and the
browser, go through :mod:`.gate`.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import ByteSize, TypeAdapter, ValidationError

from .errors import UsageError
from .pacing import HostPacer, pacing_path
from .settings import read_settings, settings_path
from .units import human_bytes

log = logging.getLogger(__name__)

BANDWIDTH_ENV = "MARUVAN_BANDWIDTH"
SETTING = "bandwidth"
LOWEST = 1000
"""Bytes per second. ``bandwidth: 5`` is a mistake for ``5MB``, and would stop every capture."""
LINE = "the bandwidth of this computer"
"""The name of the limit among the hosts of the pacing file: no host has spaces in its name."""
BATCH_SECONDS = 0.2
"""A process takes its turn for as many bytes as come in this time: a turn is a transaction."""
LOOK_EVERY = 5.0
"""A running capture looks this often whether the user has changed the limit."""
SMALLEST_READ = 1024
LARGEST_READ = 64 * 1024
_SIZE: TypeAdapter[ByteSize] = TypeAdapter(ByteSize)


class UnreadableSettings(UsageError):
    """The settings file is broken, so it does not say whether there is a limit."""


def configured_bandwidth() -> int | None:
    """Bytes per second that the user allows; ``None`` without a limit. A value that is no speed
    is a :class:`UsageError`, a broken file :class:`UnreadableSettings`."""
    value: Any = os.environ.get(BANDWIDTH_ENV, "").strip()
    where = BANDWIDTH_ENV
    if not value:
        try:
            value = read_settings().get(SETTING)
        except UsageError as exc:
            raise UnreadableSettings(str(exc)) from None
        where = f"{settings_path()}: {SETTING}"
        if value is None:
            return None
    try:
        rate = int(_SIZE.validate_python(value))
    except ValidationError:
        raise UsageError(
            f"{where} is no speed: {value!r}. Write how much may come in a second, such as "
            "5MB or 20Mbit, or 0 for no limit"
        ) from None
    if rate == 0:
        return None
    if rate < LOWEST:
        raise UsageError(
            f"{where} is too low: {value!r} is {rate} bytes in a second. Write a unit, such as "
            "5MB or 20Mbit, or 0 for no limit"
        )
    return rate


def speed(rate: int) -> str:
    """``5.0 MB/s``."""
    return f"{human_bytes(rate)}/s"


class Bandwidth:
    """The limit, and the turns of this process in the line of all."""

    def __init__(
        self,
        pacer: Callable[[], HostPacer] = HostPacer,
        *,
        configured: Callable[[], int | None] = configured_bandwidth,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._make_pacer = pacer
        self._pacer: HostPacer | None = None
        self._configured = configured
        self._clock = clock
        self._lock = threading.Lock()
        self._rate: int | None = None
        self._looked: float | None = None
        self.unreadable: str | None = None
        self._due = 0
        """Bytes that came and have not waited for their turn."""

    def check(self) -> int | None:
        """The limit as the user has it now. Raises :class:`UsageError` when it is not one: for
        the start of a command, before its first request. A file that is broken elsewhere does
        not stop a command that needs nothing of it (FR-STO-14): the limit stays as it was, and
        :attr:`unreadable` says why it is not known."""
        unreadable = None
        try:
            rate = self._configured()
        except UnreadableSettings as exc:
            rate, unreadable = self._rate, str(exc)
        with self._lock:
            self._rate, self._looked, self.unreadable = rate, self._clock(), unreadable
        return rate

    def rate(self) -> int | None:
        """The limit in bytes per second, looked up every few seconds: the user may change it
        while a capture runs. A file that is broken meanwhile leaves the limit as it was."""
        now = self._clock()
        with self._lock:
            if self._looked is not None and now - self._looked < LOOK_EVERY:
                return self._rate
            self._looked = now
        try:
            rate = self._configured()
        except UsageError as exc:
            log.warning("the bandwidth limit stays as it was: %s", exc)
            return self._rate
        with self._lock:
            self._rate = rate
        return rate

    def read_size(self, wanted: int = LARGEST_READ) -> int:
        """How much to read at once, so that a slow line moves in small steps."""
        rate = self.rate()
        if rate is None:
            return wanted
        return min(wanted, max(SMALLEST_READ, min(LARGEST_READ, rate // 10)))

    async def take(self, size: int) -> float:
        """Count ``size`` bytes that came, and wait until they may have come. Returns the
        seconds of the wait."""
        batch = self._batch(size)
        if batch is None:
            return 0.0
        delay = await asyncio.to_thread(self._reserve, *batch)
        if delay > 0:
            await asyncio.sleep(delay)
        return delay

    def take_blocking(self, size: int) -> float:
        """:meth:`take` for a thread of its own."""
        batch = self._batch(size)
        if batch is None:
            return 0.0
        delay = self._reserve(*batch)
        if delay > 0:
            time.sleep(delay)
        return delay

    def close(self) -> None:
        with self._lock:
            if self._pacer is not None:
                self._pacer.close()
                self._pacer = None

    def _batch(self, size: int) -> tuple[int, int] | None:
        """The bytes that are to wait now and the limit, when there are enough of them."""
        rate = self.rate()
        with self._lock:
            if rate is None:
                self._due = 0
                return None
            self._due += size
            if self._due < rate * BATCH_SECONDS:
                return None
            due, self._due = self._due, 0
        return due, rate

    def _reserve(self, size: int, rate: int) -> float:
        with self._lock:
            if self._pacer is None:
                self._pacer = self._make_pacer()
            pacer = self._pacer
        return pacer.reserve(LINE, size / rate)


_shared: tuple[Path | None, Bandwidth] | None = None
_sharing = threading.Lock()


def shared() -> Bandwidth:
    """The limit of this computer, one for the whole process."""
    global _shared
    path = pacing_path()
    with _sharing:
        if _shared is None or _shared[0] != path:
            if _shared is not None:
                _shared[1].close()
            # the runner says it when the file cannot be used: the rate of the hosts is in it too
            _shared = (path, Bandwidth(lambda: HostPacer(path, warn=log.debug)))
        return _shared[1]


__all__ = [
    "BANDWIDTH_ENV",
    "LOWEST",
    "SETTING",
    "Bandwidth",
    "configured_bandwidth",
    "shared",
    "speed",
]
