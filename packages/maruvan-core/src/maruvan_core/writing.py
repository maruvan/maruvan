"""What a capture could not write to the disk (NFR-REL-01).

A strategy goes on after an error of one page, and many take an ``OSError`` for one of the
network. A WARC file that cannot be written concerns every page: a capture that went on would look
complete without what it did not save. So :class:`Writes` remembers the first failure, nothing is
written after it, and the runner ends the run with it, whatever the strategy made of the error.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

WINDOWS_MAX_PATH = 259
"""Characters of a path that Windows opens when long paths are not turned on: ``MAX_PATH`` is 260
with the zero at the end."""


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


def why_not_written(path: Path, exc: OSError) -> str:
    """The message for the user: the file, the reason of the system, and the length of the path
    when Windows calls a path that is too long one that is not there."""
    message = f"cannot write {path}: {exc.strerror or exc}"
    length = len(str(path))
    if os.name == "nt" and isinstance(exc, FileNotFoundError) and length > WINDOWS_MAX_PATH:
        message += (
            f". The path has {length} characters, and Windows opens files only up to "
            f"{WINDOWS_MAX_PATH} unless long paths are turned on. Use a storage with a shorter "
            "path (`--storage`, `maruvan storage move`), or turn on long paths in Windows "
            "(LongPathsEnabled)"
        )
    return message
