"""What the captures of a project before this one saw at its source (ADR-0049, item 10).

An incremental capture does not save again what did not change (FR-VER-02). ``ctx.previous``
gives its strategy the versions that the captures before it have, with what the source said of
them: the strategy compares this with what the source says now, and writes a line ``same``
instead of asking for the content.

A strategy that cannot prove that its list of the source is whole asks the source about each
object that is not in it. For that it has to know the objects: ``ctx.previous`` gives them from
the history of the project. What follows from an answer is no matter of the strategy; it writes
a line of ``checked`` and the history draws the conclusion.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .chain import Linked, saved_versions
from .checked import GONE
from .history import History, HistoryUnavailable, open_history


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
    chain: tuple[Linked, ...] = ()
    """Of an incremental capture: the captures that have what it does not save again, the newest
    first. Empty for a full one."""

    @property
    def incremental(self) -> bool:
        """Whether this capture leaves out what did not change since the one before."""
        return bool(self.chain)

    @property
    def parent(self) -> str | None:
        """The id of the capture that an incremental one goes on from: ``parent_capture_id``
        of its :class:`~maruvan_core.plugin_api.RunOutput`."""
        return self.chain[0].capture_id if self.chain else None

    @property
    def mode(self) -> Literal["incremental"] | None:
        """``mode`` of the :class:`~maruvan_core.plugin_api.RunOutput`."""
        return "incremental" if self.chain else None

    def saved(self, kinds: Collection[str]) -> Iterator[tuple[str, dict[str, Any], bool]]:
        """The id of the capture, the entity and whether its content is really there, for every
        version of objects of these ``kinds`` that an incremental capture may refer to, the
        newest capture first: the first version of an object is the one to compare with."""
        for one, entity, whole in saved_versions(self.chain, kinds):
            yield one.capture_id, entity, whole

    def known(self) -> Iterator[tuple[str, str]]:
        """``(kind, native_id)`` of every object that the source had when this strategy saw it
        last, at the same address and with no more rights than now. Not those that are known to
        be gone; those that only the capture before did not find are among them.

        The history is brought up to date first, which takes a while after an update of Maruvan.
        :class:`~maruvan_core.history.HistoryUnavailable` when it cannot be read: the strategy
        then does not know what to ask about, and goes on."""
        with self._history() as history:
            if history is not None:
                yield from history.known(self.strategy, self.access, self.source)

    def gone(self) -> Iterator[dict[str, Any]]:
        """What earlier captures found to be gone, as lines of ``checked`` that name the one that
        did not find it first. The runner writes them into a capture of a project that does not
        keep all captures (ADR-0052): nobody asks about these objects again, so without the
        lines they would be there again as soon as that capture is not here."""
        with self._history() as history:
            if history is None:
                return
            for kind, native_id, capture_id, since in history.known_gone(self.access):
                line = {"kind": kind, "native_id": native_id, "state": GONE, "capture": capture_id}
                yield line | ({"since": since} if since else {})

    @contextmanager
    def _history(self) -> Iterator[History | None]:
        if self.root is None or self.project_dir is None:
            yield None
            return
        history, _ = open_history(self.root, self.project_dir)
        with history:
            try:
                yield history
            except sqlite3.Error as exc:
                raise HistoryUnavailable(
                    f"the history of {self.project_dir.name} cannot be read: {exc}"
                ) from exc


__all__ = ["Previous"]
