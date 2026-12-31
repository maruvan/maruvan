"""What Windows does otherwise, for tests that are not about it."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

unplugs = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows does not rename a folder with an open file"
)
"""The disk of these tests goes away: its folder gets another name in the middle of a run."""


def make_link(path: Path, target: Path) -> None:
    """A symbolic link, or nothing where that needs a privilege."""
    if sys.platform != "win32":
        path.symlink_to(target)


def set_clock() -> None:
    """The clock of this process follows ``TZ`` from now on."""
    if not hasattr(time, "tzset"):
        pytest.skip("the clock is not set by TZ here")
    time.tzset()
