"""Folders that wparc and ydiskarc wrote, known by what is in them (ADR-0061)."""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from maruvan_core.errors import UsageError

from ..yandex_disk.ydiskarc import METADATA_FILE

INDEX = "wp-json.json"
"""The description of the REST API, which wparc saves first."""
MAX_DOCUMENT_BYTES = 50_000_000
"""The largest JSON document that is read whole, as an answer of the API of Yandex Disk."""
SYSTEM_FILES = frozenset({"thumbs.db", "desktop.ini"})

Kind = Literal["wparc", "ydiskarc"]


@dataclass(frozen=True)
class ToolOutput:
    """What one run of a tool wrote."""

    kind: Kind
    folder: Path


def json_object(path: Path) -> dict[str, Any] | None:
    """The object in a JSON file; ``None`` when the file is not there or has none."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_DOCUMENT_BYTES:
            return None
        found = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def is_wparc(folder: Path) -> bool:
    data = folder / "data"
    return (data / INDEX).is_file() or any(data.glob("wp_v2_*.jsonl"))


def is_ydiskarc(folder: Path) -> bool:
    """Whether the folder has an answer of the API of Yandex Disk about a public resource."""
    found = json_object(folder / METADATA_FILE)
    return (
        found is not None
        and found.get("type") in ("dir", "file")
        and ("public_key" in found or "resource_id" in found)
    )


def output_at(folder: Path) -> ToolOutput | None:
    """The output of a tool that ``folder`` is."""
    if not folder.is_dir():
        return None
    if is_wparc(folder):
        return ToolOutput("wparc", folder)
    return ToolOutput("ydiskarc", folder) if is_ydiskarc(folder) else None


def outputs_in(folder: Path) -> list[ToolOutput]:
    """The outputs that lie side by side in ``folder``."""
    if not folder.is_dir():
        return []
    inside = sorted(one for one in folder.iterdir() if one.is_dir() and not one.is_symlink())
    return [found for one in inside if (found := output_at(one)) is not None]


def output_of(path: Path, kind: Kind) -> Path:
    """The folder of the output of a tool that ``target.path`` names: itself, or the only one
    in it."""
    found = output_at(path)
    if found is not None and found.kind == kind:
        return path
    inside = [one.folder for one in outputs_in(path) if one.kind == kind]
    if len(inside) == 1:
        return inside[0]
    if inside:
        names = ", ".join(one.name for one in inside[:10])
        raise UsageError(
            f"{path} has {len(inside)} outputs of {kind} ({names}{', …' if inside[10:] else ''}): "
            "name one of them in target.path"
        )
    wanted = (
        f"data/{INDEX} or data/wp_v2_….jsonl"
        if kind == "wparc"
        else f"{METADATA_FILE} (`ydiskarc sync`, or `ydiskarc full` with -m)"
    )
    raise UsageError(f"{path} is no output of {kind}: it has no {wanted}")


# --- files of a folder by the names that a tool gave them -------------------------------------


def _key(name: str) -> str:
    """A name without what a copy to another disk changes: the form of Unicode, and spaces at
    the ends, which the tools leave out."""
    return unicodedata.normalize("NFC", name).strip()


@dataclass
class Tree:
    """A folder of the user. Only what really lies in it is found: no name from a list leads
    out of it, and no link is followed."""

    root: Path
    _listed: dict[Path, dict[str, Path]] = field(default_factory=dict)

    def names(self, folder: Path) -> dict[str, Path]:
        found = self._listed.get(folder)
        if found is None:
            try:
                entries = sorted(one for one in folder.iterdir() if not one.is_symlink())
            except OSError:
                entries = []
            found = {}
            for entry in entries:
                found.setdefault(_key(entry.name), entry)
            found.update({entry.name: entry for entry in entries})  # the exact name counts first
            self._listed[folder] = found
        return found

    def find(self, segments: Sequence[str]) -> Path | None:
        """The file or folder of these names, one below the other."""
        here = self.root
        for segment in segments:
            names = self.names(here)
            found = names.get(segment) or names.get(_key(segment))
            if found is None:
                return None
            here = found
        return here

    def files(self, folder: Path | None = None) -> Iterator[Path]:
        """Every file, without those that a tool or a system keeps for itself."""
        for entry in sorted(set(self.names(folder or self.root).values())):
            if is_hidden(entry.name):
                continue
            if entry.is_dir():
                yield from self.files(entry)
            elif entry.is_file():
                yield entry


def is_hidden(name: str) -> bool:
    """Files such as ``.ydiskarc``, which has the API key of the user, and ``.DS_Store``."""
    return name.startswith(".") or name.lower() in SYSTEM_FILES


__all__ = [
    "INDEX",
    "Kind",
    "ToolOutput",
    "Tree",
    "is_hidden",
    "json_object",
    "output_at",
    "output_of",
    "outputs_in",
]
