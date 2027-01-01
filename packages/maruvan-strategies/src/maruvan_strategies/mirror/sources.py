"""Mirrors of websites on the disk of the user, known by what is in them (ADR-0065).

HTTrack leaves ``hts-cache/`` and ``hts-log.txt`` beside the folders of the sites. wget leaves
nothing of its own: its mirror is one or more folders with the names of hosts and pages in them.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from maruvan_core.errors import UsageError

CACHE = "hts-cache"
LOG = "hts-log.txt"
SYSTEM_FILES = frozenset({".ds_store", "thumbs.db", "desktop.ini"})
PAGE_NAMES = (".html", ".htm", ".xhtml", ".shtml")
TOOL_FILES = frozenset(
    {
        *("cookies.txt", "hts-in_progress.lock", "hts-stop.lock", "hts-nohup.out"),
        *("hts-ioinfo.txt", "hts-paused.lock", LOG, "winprofile.ini"),
    }
)
"""What HTTrack writes for itself into the folder of a mirror. ``cookies.txt`` has sessions, the
log has the command line, where a password of a proxy may be: none of them is copied."""
_HOST = re.compile(
    r"(?:(?:[\w-]+\.)+(?:[^\W\d_]{2,}|xn--[a-z0-9-]+)|\d{1,3}(?:\.\d{1,3}){3}|localhost)(?:[:+]\d+)?",
    re.IGNORECASE,
)

Kind = Literal["httrack", "files"]


@dataclass(frozen=True)
class Mirror:
    kind: Kind
    folder: Path
    host: str | None = None
    """The host whose files are in ``folder`` itself; ``None`` when its folders are named so."""


def is_host(name: str) -> bool:
    return _HOST.fullmatch(name) is not None


def is_httrack(folder: Path) -> bool:
    return (folder / CACHE).is_dir() or (folder / LOG).is_file()


def folders_in(folder: Path) -> list[Path]:
    try:
        found = [one for one in folder.iterdir() if one.is_dir() and not one.is_symlink()]
    except OSError:
        return []
    return sorted(one for one in found if not one.name.startswith("."))


def httrack_in(path: Path) -> list[Mirror]:
    """The mirrors of HTTrack at ``path``: itself, or those that lie side by side in it."""
    if not path.is_dir():
        return []
    found = [path] if is_httrack(path) else [one for one in folders_in(path) if is_httrack(one)]
    return [Mirror("httrack", one) for one in found]


def mirror_at(path: Path) -> Mirror | None:
    """A mirror that nothing but the names of its folders tells: every folder in it has the name
    of a host and one of them has pages, or it is the folder of a host itself."""
    if not path.is_dir():
        return None
    inside = folders_in(path)
    if inside and all(is_host(one.name) for one in inside) and any(map(has_pages, inside)):
        return Mirror("files", path)
    if is_host(path.name) and has_pages(path):
        return Mirror("files", path, path.name)
    return None


def mirror_of(path: Path, host: str | None) -> Mirror:
    """The mirror that ``target.path`` names. ``host``: that of ``target.url``, for a folder that
    does not say whose files it has."""
    if not path.exists():
        raise UsageError(f"{path} is not there")
    found = httrack_in(path)
    if len(found) == 1:
        return found[0]
    if found:
        names = ", ".join(one.folder.name for one in found[:10])
        raise UsageError(
            f"{path} has {len(found)} mirrors of HTTrack ({names}{', …' if found[10:] else ''}): "
            "name one of them in target.path"
        )
    known = mirror_at(path)
    if known is not None:
        return known
    if path.is_dir() and has_pages(path):
        inside = any(is_host(one.name) for one in folders_in(path))
        return Mirror("files", path, None if inside else host)
    raise UsageError(
        f"{path} is no mirror of a website: import.mirror takes the folder that HTTrack or wget "
        "wrote, unpacked, with the pages of the site"
    )


def has_pages(folder: Path) -> bool:
    return any(path.suffix.lower() in PAGE_NAMES for path in files_in(folder))


def files_in(folder: Path, links: list[str] | None = None) -> Iterator[Path]:
    """Every file below a folder, in the order of their names, without those that a system keeps
    for itself. No link is followed; ``links`` gets their paths."""
    for here, folders, names in os.walk(folder):
        place = Path(here)
        for name in sorted([*folders, *names]):
            path = place / name
            if path.is_symlink():
                if links is not None:
                    links.append(path.relative_to(folder).as_posix())
                if name in folders:
                    folders.remove(name)
        folders.sort()
        for name in sorted(names):
            path = place / name
            hidden = name.lower() in SYSTEM_FILES or name.startswith("._")
            if not hidden and not path.is_symlink() and path.is_file():
                yield path


__all__ = [
    "CACHE",
    "LOG",
    "PAGE_NAMES",
    "TOOL_FILES",
    "Kind",
    "Mirror",
    "files_in",
    "has_pages",
    "httrack_in",
    "is_host",
    "is_httrack",
    "mirror_at",
    "mirror_of",
]
