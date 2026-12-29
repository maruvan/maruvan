"""What a capture could not write to the disk (NFR-REL-01).

A strategy goes on after an error of one page, and many take an ``OSError`` for one of the
network. A WARC file that cannot be written concerns every page, and so does a disk that has no
room for a downloaded file: a capture that went on would look complete without what it did not
save. So :class:`Writes` remembers the first failure, nothing is written after it, and the runner
ends the run with it, whatever the strategy made of the error.
"""

from __future__ import annotations

import io
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Literal

WINDOWS_MAX_PATH = 259
"""Characters of a path that Windows opens when long paths are not turned on: ``MAX_PATH`` is 260
with the zero at the end."""
WINDOWS_MAX_FOLDER = 247
"""The same for a folder, which has to leave room for a short name in it."""


class WriteFailed(Exception):
    """A file of the capture cannot be written: a full disk, a path that is too long, a right
    that is missing.

    Neither a :class:`~.errors.MaruvanError` nor an ``OSError``, because strategies take those for
    a failure of one page or of the network. A strategy lets it pass; the runner makes the
    error of the run from it.
    """


class Writes:
    """The writing of one part of a capture: it ends with the first failure."""

    def __init__(self) -> None:
        self.failure: WriteFailed | None = None

    @contextmanager
    def to(self, path: Path) -> Iterator[None]:
        """Whatever writes to ``path``. Its ``OSError`` becomes a :class:`WriteFailed`, and so
        does every later try: after a record that was cut nothing can be read."""
        if self.failure is not None:
            raise self.failure
        try:
            yield
        except OSError as exc:
            self.failure = WriteFailed(why_not_written(path, exc))
            raise self.failure from exc

    @contextmanager
    def opened(
        self, path: Path, mode: Literal["wb", "ab"] = "wb"
    ) -> Iterator[Callable[[bytes], None]]:
        """``path`` open for writing: the function that writes to it. Only the disk is looked at.
        An error of where the data comes from, such as a connection, passes as it is."""
        with self.to(path):
            out = path.open(mode, buffering=0)

        def write(data: bytes) -> None:
            with self.to(path):
                write_all(out, data)

        try:
            yield write
        finally:
            self.close(path, out)

    def close(self, path: Path, out: io.FileIO) -> None:
        """Close a file that was open for writing: some disks fail only then. After a failure it
        is only let go."""
        if self.failure is not None:
            with suppress(OSError):
                out.close()
            return
        with self.to(path):
            out.close()


def write_all(out: io.FileIO, data: bytes) -> None:
    """Write ``data`` without a buffer: the system may take only a part of it at a time, and
    every failure of the disk shows here, not when the file is closed."""
    view = memoryview(data)
    while view:
        view = view[out.write(view) :]


def why_not_written(path: Path, exc: OSError) -> str:
    """The message for the user: the file, the reason of the system, and the length of the path
    when Windows calls a path that is too long one that is not there."""
    message = f"cannot write {path}: {exc.strerror or exc}"
    length, folder = len(str(path)), len(str(path.parent))
    too_long = length > WINDOWS_MAX_PATH or folder > WINDOWS_MAX_FOLDER
    if os.name == "nt" and isinstance(exc, FileNotFoundError) and too_long:
        message += (
            f". The path has {length} characters, and Windows opens files only up to "
            f"{WINDOWS_MAX_PATH} ({WINDOWS_MAX_FOLDER} for the folder) unless long paths are "
            "turned on. Use a storage with a shorter "
            "path (`--storage`, `maruvan storage move`), or turn on long paths in Windows "
            "(LongPathsEnabled)"
        )
    return message
