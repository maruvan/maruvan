"""Entities rebuilt from the raw layer of a finished capture, beside its package (ADR-0036).

A package never changes after its capture, so ``maruvan normalize`` keeps the entities it
rebuilds in ``<storage>/normalized/<capture_id>/``: ``entities.jsonl.gz`` in the format of
the package, and ``maruvan-normalized.json``, which says who made them. Search, the exports
and the HTML view read them instead of the entities of the package; without the folder they
read the package. The folder can always be made again, so nothing is lost with it.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .ids import CAPTURE_ID
from .package import delete_tree

FOLDER = "normalized"
ENTITIES_FILE = "entities.jsonl.gz"
RECORD = "maruvan-normalized.json"
PACKAGE_ENTITIES = "data/normalized/entities.jsonl.gz"


def storage_of(capture: Path) -> Path | None:
    """The storage of ``<root>/collections/<c>/projects/<p>/captures/<capture>``; ``None``
    for a package that lies somewhere else, such as an exported one."""
    parents = capture.absolute().parents
    if len(parents) < 6:
        return None
    names = (parents[0].name, parents[2].name, parents[4].name)
    return parents[5] if names == ("captures", "projects", "collections") else None


def rebuilt_folder(capture: Path) -> Path | None:
    """Where the rebuilt entities of a capture belong, whether they are there or not."""
    root = storage_of(capture)
    name = CAPTURE_ID.search(capture.name)
    return root / FOLDER / name.group(1) if root is not None and name else None


def entities_path(capture: Path) -> Path:
    """The entities to read: the rebuilt ones when there are any, else the package's."""
    folder = rebuilt_folder(capture)
    if folder is not None and (folder / RECORD).is_file():
        return folder / ENTITIES_FILE
    return capture / PACKAGE_ENTITIES


def rebuilt_info(capture: Path) -> dict[str, Any] | None:
    """The record of the rebuilt entities of a capture, or ``None`` without them."""
    folder = rebuilt_folder(capture)
    if folder is None:
        return None
    try:
        info = json.loads((folder / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return info if isinstance(info, dict) else None


def rebuilt_times(root: Path) -> dict[str, int]:
    """When the entities of each capture were rebuilt last, by capture id (``st_mtime_ns``)."""
    folder = root / FOLDER
    found: dict[str, int] = {}
    if folder.is_dir():
        for record in folder.glob(f"cap_*/{RECORD}"):
            try:
                found[record.parent.name] = record.stat().st_mtime_ns
            except OSError:
                continue  # removed meanwhile
    return found


def forget_rebuilt(root: Path, capture_ids: Iterable[str]) -> None:
    """Delete the rebuilt entities of captures that are deleted for good."""
    for capture_id in capture_ids:
        folder = root / FOLDER / capture_id
        if folder.is_dir():
            delete_tree(folder)


__all__ = [
    "ENTITIES_FILE",
    "FOLDER",
    "PACKAGE_ENTITIES",
    "RECORD",
    "entities_path",
    "forget_rebuilt",
    "rebuilt_folder",
    "rebuilt_info",
    "rebuilt_times",
    "storage_of",
]
