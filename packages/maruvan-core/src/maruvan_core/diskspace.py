"""Free disk space of a capture (FR-JOB-09).

A capture keeps a reserve free on the disk of its package: the larger of 5 GB and 5% of the
disk, or the size of ``MARUVAN_MIN_FREE_SPACE`` (``0`` turns the check off). A dry run
compares its size estimate with the free space above the reserve and warns. While a capture
runs, :class:`DiskGuard` looks at the free space before requests and while bodies arrive (at
most once a second); below the reserve the job pauses with a ``wait`` event and the state
``waiting``, looks again every :data:`POLL_SECONDS`, and goes on once space is back. Ctrl+C
or a cancel stops it as usual, and a resumable capture continues later.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import ByteSize, TypeAdapter, ValidationError

from .errors import UsageError
from .events import Emitter

RESERVE_ENV = "MARUVAN_MIN_FREE_SPACE"
RESERVE_BYTES = 5 * 1000**3
RESERVE_SHARE = 0.05
POLL_SECONDS = 30.0
"""How often a paused capture looks at the disk again."""
CHECK_EVERY = 1.0
"""A running capture looks at the disk at most this often."""
REMIND_EVERY = 600.0
_SIZE: TypeAdapter[ByteSize] = TypeAdapter(ByteSize)


def configured_reserve() -> int | None:
    """The size of ``MARUVAN_MIN_FREE_SPACE``, or ``None`` when it is not set."""
    value = os.environ.get(RESERVE_ENV, "").strip()
    if not value:
        return None
    try:
        return int(_SIZE.validate_python(value))
    except ValidationError:
        raise UsageError(
            f"{RESERVE_ENV}={value!r} is not a size: write bytes or a size such as 2GB"
        ) from None


def reserve_for(total: int) -> int:
    """Bytes to keep free on a disk of ``total`` bytes: max(5 GB, 5%), or the size of
    ``MARUVAN_MIN_FREE_SPACE`` (``0`` turns the check off)."""
    configured = configured_reserve()
    if configured is not None:
        return configured
    return max(RESERVE_BYTES, int(total * RESERVE_SHARE))


def gigabytes(size: int | float) -> str:
    return f"{size / 1000**3:.1f} GB"


@dataclass(frozen=True)
class DiskSpace:
    path: Path
    free: int
    total: int

    @property
    def reserve(self) -> int:
        return reserve_for(self.total)

    @property
    def usable(self) -> int:
        """Free bytes above the reserve; negative when the reserve is not there."""
        return self.free - self.reserve

    @property
    def short(self) -> bool:
        return self.reserve > 0 and self.free < self.reserve


def _usage(path: Path) -> tuple[int, int]:
    """``(free, total)`` bytes of the disk of ``path``; tests replace it."""
    usage = shutil.disk_usage(path)
    return usage.free, usage.total


def disk_space(path: Path) -> DiskSpace:
    """The disk of ``path``, or of its nearest folder that exists."""
    folder = path
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    free, total = _usage(folder)
    return DiskSpace(folder, free, total)


def estimate_warning(space: DiskSpace, size: object) -> str | None:
    """The warning of a dry run whose estimate does not fit above the reserve."""
    if not isinstance(size, int) or isinstance(size, bool) or size <= space.usable:
        return None
    return (
        f"the capture is estimated at {gigabytes(size)}, but the disk of {space.path} has "
        f"{gigabytes(space.free)} free and keeps {gigabytes(space.reserve)} free (FR-JOB-09): "
        "the capture will pause when the disk runs low; free space or use another storage"
    )


class DiskGuard:
    """Pauses a job while the disk of its package is below the reserve."""

    def __init__(
        self,
        path: Path,
        events: Emitter,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.path = path
        self.events = events
        self._clock = clock
        self._checked: float | None = None
        self.pauses = 0

    async def wait(self, *, now: bool = False) -> None:
        """Return at once while there is space; otherwise wait until there is.

        Looks at the disk at most once every :data:`CHECK_EVERY` seconds, or now."""
        if configured_reserve() == 0:
            return  # the check is off: the disk is not even asked
        moment = self._clock()
        if not now and self._checked is not None and moment - self._checked < CHECK_EVERY:
            return
        self._checked = moment
        space = disk_space(self.path)
        if not space.short:
            return
        self.pauses += 1
        message = (
            f"free disk space {gigabytes(space.free)} is below the reserve "
            f"{gigabytes(space.reserve)} (the larger of 5 GB and 5% of the disk of "
            f"{space.path}): the capture pauses until there is space; free some, or stop it "
            "and run the same command later"
        )
        self.events.wait(POLL_SECONDS, message)
        self.events.state("waiting")
        waited = 0.0
        reminded = 0.0
        while space.short:
            await asyncio.sleep(POLL_SECONDS)
            waited += POLL_SECONDS
            space = disk_space(self.path)
            if space.short and waited - reminded >= REMIND_EVERY:
                reminded = waited
                self.events.wait(POLL_SECONDS, message)
        self._checked = self._clock()
        self.events.emit(
            "log",
            level="info",
            message=f"free disk space is back ({gigabytes(space.free)}): the capture goes on",
        )
        self.events.state("running")
