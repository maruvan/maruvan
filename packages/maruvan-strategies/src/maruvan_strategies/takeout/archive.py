"""Reading an account export: ZIP and TGZ archives, multi-part exports, unpacked folders.

Google Takeout splits a large export into ``takeout-<time>-001.zip``, ``-002.zip`` and so on;
pointing at one part, or at the folder that holds them, reads them all. Member names are
checked: absolute paths, ``..`` and links never leave the package (zip slip).
"""

from __future__ import annotations

import os
import re
import tarfile
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO

_PART = re.compile(r"^(?P<stem>.+)-(?P<number>\d{3})\.(?P<ext>zip|tgz|tar\.gz)$", re.IGNORECASE)
ARCHIVE_SUFFIXES = (".zip", ".tgz", ".tar.gz", ".tar")


@dataclass(frozen=True)
class Member:
    """A file inside an export: its path from the export root, size and where it lives."""

    part: str
    """Name of the archive part, or ``.`` for an unpacked folder."""
    path: str
    """``/``-separated path inside the export, such as ``Takeout/Google Photos/a.jpg``."""
    size: int


def is_archive(path: Path) -> bool:
    return path.is_file() and path.name.lower().endswith(ARCHIVE_SUFFIXES)


def find_parts(path: Path) -> list[Path]:
    """The archives of an export, or ``[path]`` for an unpacked folder.

    A part of a multi-part export brings its siblings; a folder with archives brings them
    all; a folder without archives is an unpacked export.
    """
    if path.is_file():
        if not is_archive(path):
            raise ValueError(f"{path.name} is not a ZIP or TGZ archive")
        match = _PART.match(path.name)
        if match is None:
            return [path]
        stem = match["stem"].lower()
        siblings = [
            p
            for p in path.parent.iterdir()
            if (m := _PART.match(p.name)) is not None and m["stem"].lower() == stem
        ]
        return sorted(siblings, key=lambda p: p.name)
    archives = sorted((p for p in path.iterdir() if is_archive(p)), key=lambda p: p.name)
    return archives or [path]


def safe_member_path(name: str) -> str | None:
    """A member name as a relative path, or ``None`` if it would leave the export."""
    name = name.replace("\\", "/")
    pure = PurePosixPath(name)
    if pure.is_absolute() or re.match(r"^[A-Za-z]:", name):
        return None
    parts = [p for p in pure.parts if p not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return "/".join(parts)


class ExportReader:
    """Members of one part, and a way to open each of them."""

    def __init__(self, part: Path) -> None:
        self.part = part
        self.name = part.name if part.is_file() else "."
        self.unsafe: list[str] = []
        """Member names that would leave the export: skipped and reported."""

    def members(self) -> Iterator[Member]:
        if self.part.is_dir():
            yield from self._folder_members()
        elif self.part.name.lower().endswith(".zip"):
            yield from self._zip_members()
        else:
            yield from self._tar_members()

    def iterate(self) -> Iterator[tuple[Member, IO[bytes]]]:
        """Members with an open stream each, in the order of the archive."""
        if self.part.is_dir():
            for member in self._folder_members():
                with (self.part / member.path).open("rb") as fh:
                    yield member, fh
        elif self.part.name.lower().endswith(".zip"):
            with zipfile.ZipFile(self.part) as archive:
                for info in archive.infolist():
                    zipped = self._zip_member(info)
                    if zipped is None:
                        continue
                    with archive.open(info) as fh:
                        yield zipped, fh
        else:
            with tarfile.open(self.part, mode="r:*") as tar:
                for entry in tar:
                    packed = self._tar_member(entry)
                    if packed is None:
                        continue
                    stream = tar.extractfile(entry)
                    if stream is None:
                        continue
                    with stream:
                        yield packed, stream

    def _folder_members(self) -> Iterator[Member]:
        for root, dirs, files in os.walk(self.part):
            dirs.sort()
            for name in sorted(files):
                full = Path(root) / name
                if full.is_symlink():
                    self.unsafe.append(str(full.relative_to(self.part)))
                    continue
                rel = full.relative_to(self.part).as_posix()
                yield Member(self.name, rel, full.stat().st_size)

    def _zip_members(self) -> Iterator[Member]:
        with zipfile.ZipFile(self.part) as archive:
            for info in archive.infolist():
                member = self._zip_member(info)
                if member is not None:
                    yield member

    def _zip_member(self, info: zipfile.ZipInfo) -> Member | None:
        if info.is_dir():
            return None
        path = safe_member_path(info.filename)
        if path is None:
            self.unsafe.append(info.filename)
            return None
        return Member(self.name, path, info.file_size)

    def _tar_members(self) -> Iterator[Member]:
        with tarfile.open(self.part, mode="r:*") as archive:
            for info in archive:
                member = self._tar_member(info)
                if member is not None:
                    yield member

    def _tar_member(self, info: tarfile.TarInfo) -> Member | None:
        if info.isdir():
            return None
        if not info.isfile():
            # links and devices are never followed or created
            self.unsafe.append(info.name)
            return None
        path = safe_member_path(info.name)
        if path is None:
            self.unsafe.append(info.name)
            return None
        return Member(self.name, path, info.size)


def known_size(parts: list[Path]) -> int | None:
    """Bytes the export unpacks to, when known without reading it (ZIP and folders)."""
    total = 0
    for part in parts:
        if part.is_dir() or part.name.lower().endswith(".zip"):
            total += sum(m.size for m in ExportReader(part).members())
        else:
            return None
    return total


__all__ = [
    "ARCHIVE_SUFFIXES",
    "ExportReader",
    "Member",
    "find_parts",
    "is_archive",
    "known_size",
    "safe_member_path",
]
