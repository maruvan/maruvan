"""What the captures of a project before this one saw at its source (ADR-0049, item 10).

A strategy that cannot prove that its list of the source is whole asks the source about each
object that is not in it. For that it has to know the objects: ``ctx.previous`` gives them from
the history of the project. What follows from an answer is no matter of the strategy; it writes
a line of ``checked`` and the history draws the conclusion.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .history import HistoryUnavailable, open_history


@dataclass(frozen=True)
class Previous:
    """The captures before the one that runs; without a project in a storage there are none."""

    root: Path | None = None
    """The storage."""
    project_dir: Path | None = None
    strategy: str = ""
    access: str = ""
    """The credentials of this run, as the history compares them."""
    source: str = ""
    """The address of the project, as the history compares it."""

    def known(self) -> Iterator[tuple[str, str]]:
        """``(kind, native_id)`` of every object that the source had when this strategy saw it
        last, at the same address and with no more rights than now. Not those that are known to
        be gone; those that only the capture before did not find are among them.

        The history is brought up to date first, which takes a while after an update of Maruvan.
        :class:`~maruvan_core.history.HistoryUnavailable` when it cannot be read: the strategy
        then does not know what to ask about, and goes on."""
        if self.root is None or self.project_dir is None:
            return
        history, _ = open_history(self.root, self.project_dir)
        with history:
            try:
                yield from history.known(self.strategy, self.access, self.source)
            except sqlite3.Error as exc:
                raise HistoryUnavailable(
                    f"the history of {self.project_dir.name} cannot be read: {exc}"
                ) from exc


__all__ = ["Previous"]
