"""What a strategy that lists folders says it checked (FR-VER-04, ADR-0049).

The history of a project takes a file for deleted when a capture read the list of its folder
and the file is neither among the entities nor among the lines of what was left out. So a
strategy that lists folders has two things to tell besides its entities:

- a line for everything that a list named and that has no entity (:func:`present`): a file over
  the size limit, a folder deeper than the project goes, a download that failed;
- the area that it listed (:func:`area`): the whole resource, without the branches that it did
  not read, or not as a whole.

When it is not certain that a list was read as a whole, its folder is such a branch: a deletion
that is not noticed does less harm than one that did not happen.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from maruvan_core.checked import LISTING, PRESENT, SAME

KINDS = ("file", "folder")
PARTLY_READ = "partly_read"
"""Why a folder that has an entity is a branch that was not read."""
NOTES_UNREAD = "notes_unread"
"""A mark in the state of a capture: it was begun by a version that notes the folders it could
not read as a whole. When it is not there, a resumed capture does not know them."""
MOST_BRANCHES = 20_000
"""The manifest is read again and again, so it does not hold more of them."""
MAX_LOST = 5
"""One file whose answer breaks off is left out; so many in a row are a matter of the server."""


def present(kind: str, native_id: str, reason: str, folder: str | None = None) -> dict[str, Any]:
    """A line about an item that is there and was not saved. ``folder`` is the ``native_id`` of
    the folder that holds it, where its own does not tell."""
    line = {"kind": kind, "native_id": native_id, "state": PRESENT, "reason": reason}
    if folder is None:
        return line
    return {**line, "parent": {"kind": "folder", "native_id": folder}}


def same(
    kind: str,
    native_id: str,
    capture: str,
    parent: tuple[str, str] | None,
    **about: Any,
) -> dict[str, Any]:
    """A line about an item that did not change since the ``capture`` that has its content
    (FR-VER-02). ``parent`` is the kind and the ``native_id`` of what it belongs to; ``about``
    is what the source says of it now: ``title``, ``url``, ``created_at``, ``edited_at``, as in
    its entity, and ``size``."""
    line: dict[str, Any] = {
        "kind": kind,
        "native_id": native_id,
        "state": SAME,
        "capture": capture,
    }
    if parent is not None:
        line["parent"] = {"kind": parent[0], "native_id": parent[1]}
    return {**line, **{name: value for name, value in about.items() if value is not None}}


def area(root: str, unread: Iterable[str]) -> list[dict[str, Any]]:
    """``coverage.checked`` of a list that began at the folder ``root``, without the branches
    ``unread``. All by ``native_id``."""
    branches = sorted(set(unread))
    if root in branches or len(branches) > MOST_BRANCHES:
        return []
    listed: dict[str, Any] = {"kinds": list(KINDS), "by": LISTING, "of": root}
    return [{**listed, "except": branches} if branches else listed]


__all__ = [
    "KINDS",
    "MAX_LOST",
    "MOST_BRANCHES",
    "NOTES_UNREAD",
    "PARTLY_READ",
    "area",
    "present",
    "same",
]
