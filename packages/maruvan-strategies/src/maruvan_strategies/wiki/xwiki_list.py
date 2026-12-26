"""The list of pages of an XWiki, which hides its gaps and its end (catalog, 1.10).

``/wikis/{wiki}/pages`` cuts a window of rows first and leaves out those that the user may not view
afterwards, without a word and without a total. Since XWIKI-24643 (July 2026) the rows are in the
order of names, so the closed pages of a space stand next to each other and whole windows are empty
in the middle of the list. The other lists of the REST API (spaces, search, modifications, children)
do the same and leave out more.

So an empty window is no end. After one the list is read further ahead, in larger windows and with
growing steps, and everything before a window that has rows is read too. The end is where nothing is
found; it is never proven.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from maruvan_core.errors import AccessDenied, Blocked, MaruvanError, StorageUnavailable

Row = dict[str, Any]
Read = Callable[[int, int], Awaitable[list[Row]]]
"""Gives the rows of the window that begins at a row and has so many of them."""

WINDOW = 100
"""Rows of a window where the list has pages; 100 suits older versions too."""
LARGE_WINDOW = 1000
"""Rows of a window after an empty one: the most that XWiki gives by default since 16.10.11."""
STEPS = (0, 1, 2, 4, 8, 16, 32, 64)
"""Which windows after an empty one are tried, counted in windows."""
PAGES_PER_STEP = 100
"""Pages listed for each window that is tried in a row: a large wiki is worth a longer look, and
each of its pages costs a request or more anyway."""
MOST_REPEATS = 3
"""Windows in a row with nothing new that end the list: the server ignores ``start``. One such
window may have only the translation of a page of the window before."""


class PageList:
    """Reads the list to the last row that it finds."""

    def __init__(self, read: Read) -> None:
        self._read = read
        self._size = LARGE_WINDOW
        self._seen: set[str] = set()
        self.has_gaps = False
        """Whether rows came after a window without any: so many closed pages stand together."""

    async def rows(self) -> AsyncIterator[Row]:
        repeats, empty = 0, False
        async for rows in self._windows():
            if not rows:
                empty = True
                continue
            self.has_gaps = empty
            ids = {str(row.get("id") or row.get("fullName")) for row in rows}
            repeats = repeats + 1 if ids <= self._seen else 0
            if repeats >= MOST_REPEATS:
                return
            self._seen |= ids
            for row in rows:
                yield row

    async def _windows(self) -> AsyncIterator[list[Row]]:
        """The windows of the list in its order."""
        start = 0
        while True:
            rows = await self._read(start, WINDOW)
            yield rows
            start += WINDOW
            if rows:
                continue
            ahead = await self._look_ahead(start)
            if not ahead:
                return
            last = max(ahead)
            while start <= last:
                size, rows = ahead.get(start) or await self._large(start)
                yield rows
                start += size

    async def _look_ahead(self, start: int) -> dict[int, tuple[int, list[Row]]]:
        """The windows that were tried with their sizes, up to the first with rows; nothing when
        none has any."""
        tried: dict[int, tuple[int, list[Row]]] = {}
        for step in sorted({*STEPS, *range(len(self._seen) // PAGES_PER_STEP)}):
            at = start + step * self._size
            tried[at] = await self._large(at)
            if tried[at][1]:
                return tried
        return {}

    async def _large(self, start: int) -> tuple[int, list[Row]]:
        """A large window, or a small one from a server that does not give a large one."""
        if self._size > WINDOW:
            try:
                return self._size, await self._read(start, self._size)
            except (AccessDenied, Blocked, StorageUnavailable):
                raise
            except MaruvanError:  # a lower limit of the administrator, a timeout
                self._size = WINDOW
        return WINDOW, await self._read(start, WINDOW)


__all__ = ["LARGE_WINDOW", "STEPS", "WINDOW", "PageList"]
