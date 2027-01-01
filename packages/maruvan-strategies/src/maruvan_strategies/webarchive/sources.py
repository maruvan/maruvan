"""The files that an import reads: WARC files, WACZ files, a folder with them (FR-IMP-02).

A WACZ is a ZIP with WARC files in ``archive/``, lists of pages in ``pages/`` and a description
in ``datapackage.json``. Nothing in it is trusted: a name never leads out of the package, and
what is not as the format says counts as not there.
"""

from __future__ import annotations

import json
import lzma
import os
import re
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Literal, Self

from maruvan_core.errors import MaruvanError, UsageError
from maruvan_core.exitcodes import ExitCode

from ..takeout.archive import safe_member_path
from .records import is_xz, xz_decoder

Kind = Literal["warc", "wacz", "unread"]

WACZ = ".wacz"
_WARC = re.compile(r"\.warc(\.gz)?(\.open)?$", re.IGNORECASE)
"""``.open`` is the file that Heritrix was writing when it stopped."""
_XZ = re.compile(r"\.warc\.xz$", re.IGNORECASE)
"""Compressed once more to take less room; a WACZ has none (FR-IMP-08)."""
_UNREAD = re.compile(r"(\.arc(\.gz)?|\.warc\.(zst|bz2|xz))$", re.IGNORECASE)
"""Web archives in forms that this version does not read."""
_GZIP = b"\x1f\x8b"
_ZIP = b"PK\x03\x04"
MAX_JSON = 16 * 1024 * 1024
"""A longer description of a WACZ is not read."""
MAX_LINE = 64 * 1024 * 1024
"""A longer line of a list of pages is none: a page has its whole text there."""


class DamagedArchive(MaruvanError):
    """A web archive that cannot be read."""

    exit_code = ExitCode.INVALID
    error_class = "invalid"


@dataclass(frozen=True)
class Source:
    """A file to import."""

    path: Path
    name: str
    """Its path in the folder of the import, or its name."""
    kind: Kind


@dataclass(frozen=True)
class ListedPage:
    """A line of a list of pages of a WACZ."""

    url: str
    ts: str
    title: str
    text: str


def kind_of(path: Path) -> Kind | None:
    """What a file is by its name; ``None`` when it is no web archive."""
    name = path.name.lower()
    if _WARC.search(name) or _XZ.search(name):
        return "warc"
    if name.endswith(WACZ):
        return "wacz"
    return "unread" if _UNREAD.search(name) else None


def find_sources(path: Path) -> list[Source]:
    """The web archives at ``path``, in the order of their names. A file is taken by what is in
    it when its name does not say it; a folder is searched at any depth."""
    if path.is_file():
        kind = kind_of(path) or _kind_by_content(path)
        return [Source(path, path.name, kind)] if kind is not None else []
    found = []
    for folder, folders, names in os.walk(path):
        folders[:] = sorted(name for name in folders if not (Path(folder) / name).is_symlink())
        for name in names:
            file = Path(folder) / name
            kind = kind_of(file)
            if kind is None or name.startswith("._") or file.is_symlink() or not file.is_file():
                continue
            found.append(Source(file, file.relative_to(path).as_posix(), kind))
    return sorted(found, key=lambda source: source.name)


def sources_at(path: Path) -> list[Source]:
    """:func:`find_sources`, and an error when nothing there can be read."""
    sources = find_sources(path)
    if all(source.kind == "unread" for source in sources):
        what = "no WARC or WACZ files" if not sources else "no web archive that Maruvan reads"
        raise UsageError(
            f"{path} has {what}: import.warc takes .warc, .warc.gz, .warc.xz and .wacz files, and "
            "folders with them; convert ARC and .warc.zst files to .warc.gz first"
        )
    return sources


def _kind_by_content(path: Path) -> Kind | None:
    with path.open("rb") as file:
        head = file.read(64 * 1024)
    if head.startswith(_ZIP):
        try:
            with Wacz(path) as wacz:
                return "wacz" if wacz.warcs() else None
        except MaruvanError:
            return None
    if head.startswith(_GZIP):
        try:
            head = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(head, 16)
        except zlib.error:
            return None
    elif is_xz(path):
        try:
            head = xz_decoder().decompress(head, 16)
        except lzma.LZMAError:
            return None
    return "warc" if head.startswith(b"WARC/") else None


class Wacz:
    """An open WACZ file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            self.zip = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError, ValueError) as exc:
            raise DamagedArchive(f"{path.name} is not a WACZ file: {exc}") from None
        self.members: dict[str, zipfile.ZipInfo] = {}
        """The files by their safe path."""
        for info in self.zip.infolist():
            name = safe_member_path(info.filename)
            if name is not None and not info.is_dir():
                self.members[name] = info
        self.package = self._object("datapackage.json")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.zip.close()

    def warcs(self) -> list[str]:
        """The WARC files."""
        return sorted(
            name for name in self.members if name.startswith("archive/") and _is_warc(name)
        )

    def others(self) -> list[str]:
        """What else has to stay: all but the WARC files and the index, which is made again."""
        return sorted(
            name
            for name in self.members
            if not (name.startswith("indexes/") or (name.startswith("archive/") and _is_warc(name)))
        )

    @property
    def unread(self) -> list[str]:
        """Web archives inside that are not read: of a collection of several WACZ files."""
        return sorted(
            name
            for name in self.members
            if name.endswith(WACZ) or (name.startswith("archive/") and _UNREAD.search(name))
        )

    @property
    def title(self) -> str:
        return _line(self.package.get("title"))

    @property
    def main_page(self) -> str:
        """The address of the page that the archive opens with."""
        url = _line(self.package.get("mainPageUrl") or self.package.get("mainPageURL"))
        return url if url.startswith(("http://", "https://")) else ""

    def checksum(self, name: str) -> str | None:
        """The SHA-256 that the description has for a file."""
        listed = self.package.get("resources")
        for item in listed if isinstance(listed, list) else []:
            if isinstance(item, dict) and item.get("path") == self.members[name].filename:
                found = re.fullmatch(r"sha256:([0-9a-f]{64})", str(item.get("hash")).lower())
                return found[1] if found else None
        return None

    @contextmanager
    def open(self, name: str) -> Iterator[IO[bytes]]:
        """A file from its beginning. Damage, also later while it is read, is a
        :class:`DamagedArchive`."""
        try:
            with self.zip.open(self.members[name]) as stream:
                yield stream
        except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
            raise DamagedArchive(f"{self.path.name} is damaged at {name}: {exc}") from None
        except (RuntimeError, NotImplementedError) as exc:  # encrypted, unknown compression
            raise DamagedArchive(f"{self.path.name}: {name} cannot be read: {exc}") from None

    def pages(self) -> Iterator[ListedPage]:
        """The pages of its lists: first those that a crawl began with, then the others."""
        for name in ("pages/pages.jsonl", "pages/extraPages.jsonl"):
            if name not in self.members:
                continue
            with self.open(name) as stream:
                while line := stream.readline(MAX_LINE):
                    page = _page(line)
                    if page is not None:
                        yield page

    def _object(self, name: str) -> dict[str, Any]:
        if name not in self.members or self.members[name].file_size > MAX_JSON:
            return {}
        try:
            with self.open(name) as stream:
                found = json.loads(stream.read(MAX_JSON))
        except (MaruvanError, ValueError, RecursionError):
            return {}
        return found if isinstance(found, dict) else {}


def _page(line: bytes) -> ListedPage | None:
    """A line of a list; ``None`` for its header and for what is no page."""
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return None
    url = row.get("url") if isinstance(row, dict) else None
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return None
    text, title = row.get("text"), _line(row.get("title"))
    return ListedPage(
        url=url,
        ts=_line(row.get("ts")),
        title=title if title != url else "",  # py-wacz names a page without a title so
        text=text.strip() if isinstance(text, str) else "",
    )


def _is_warc(name: str) -> bool:
    return _WARC.search(name) is not None


def _line(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


__all__ = [
    "DamagedArchive",
    "Kind",
    "ListedPage",
    "Source",
    "Wacz",
    "find_sources",
    "kind_of",
    "sources_at",
]
