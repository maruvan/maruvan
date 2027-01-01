"""What HTTrack notes of the files of a mirror (ADR-0065).

``hts-cache/new.zip`` has an entry for every address that was asked for. Its name is the address;
what the server said and the name of the saved file are lines of text in the extra field of the
local header, which the list at the end of the ZIP file does not repeat. Pages are in the entry as
the server sent them, before HTTrack changed their links. Older versions have ``new.dat``, which
is not read, and all of them ``new.txt``, a table of the same addresses.
"""

from __future__ import annotations

import re
import struct
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import IO

from .sources import CACHE, LOG

ZIP = "new.zip"
TABLE = "new.txt"
_LOCAL = struct.Struct("<4s5H3L2H")
_LOCAL_SIGNATURE = b"PK\x03\x04"
_LAUNCHED = re.compile(r"HTTrack\s*/?(\d[\w.\-]*)\S* launched on (.+?) at (.+)")
_URL = re.compile(r"https?://[^\s\"']+")
_MIRRORED = re.compile(
    rb"<!--\s*Mirrored from (\S+) by HTTrack Website Copier/[^,>]*(?:,\s*([^>]*?))?\s*-->"
)
_MADE = re.compile(
    rb"<!--\s*Created by HTTrack|<meta\s+name=.generator.\s+content=.HTTrack", re.IGNORECASE
)
NOT_MODIFIED = 304


@dataclass(frozen=True)
class Cached:
    """An address that HTTrack asked for."""

    url: str
    status: int
    saved: str
    """The saved file as HTTrack names it, often with folders of its own computer before it."""
    mime: str | None = None
    charset: str | None = None
    modified: str | None = None
    """``Last-Modified`` of the server."""


@dataclass(frozen=True)
class Launched:
    """The first line of the log."""

    version: str
    date: str
    urls: list[str]


def read_cache(folder: Path) -> tuple[list[Cached], str | None]:
    """The addresses of a mirror, and what they were read from: ``None`` when nothing was."""
    path = folder / CACHE / ZIP
    if path.is_file():
        try:
            with zipfile.ZipFile(path) as archive, path.open("rb") as stream:
                return list(_entries(archive, stream)), ZIP
        except (zipfile.BadZipFile, OSError):
            pass  # a mirror that was stopped has a ZIP file without its end
    path = folder / CACHE / TABLE
    if path.is_file():
        with path.open(encoding="utf-8", errors="replace") as lines:
            found = [one for line in lines if (one := _line(line)) is not None]
        if found:
            return found, TABLE
    return [], None


def _entries(archive: zipfile.ZipFile, stream: IO[bytes]) -> Iterator[Cached]:
    for info in archive.infolist():
        stream.seek(info.header_offset)
        head = stream.read(_LOCAL.size)
        if len(head) < _LOCAL.size or not head.startswith(_LOCAL_SIGNATURE):
            continue
        name, extra = _LOCAL.unpack(head)[-2:]
        stream.seek(name, 1)
        fields = _fields(stream.read(extra))
        status = fields.get("x-statuscode", "")
        if not status.lstrip("-").isdigit():
            continue
        address, path = fields.get("x-addr"), fields.get("x-fil")
        url = f"{address}{path}" if address and path else info.filename
        yield Cached(
            url=_with_scheme(url),
            status=int(status),
            saved=fields.get("x-save", ""),
            mime=(fields.get("content-type") or "").partition(";")[0].strip().lower() or None,
            charset=fields.get("x-charset") or None,
            modified=moment(fields.get("last-modified")),
        )


def _fields(extra: bytes) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in extra.decode("utf-8", "replace").splitlines():
        name, colon, value = line.partition(":")
        if colon and " " not in name:
            found.setdefault(name.lower(), value.strip())
    return found


def _line(line: str) -> Cached | None:
    """A line of ``new.txt``: time, sizes, flags, status, what was done, type, tag, address,
    file, and the page with the link."""
    cells = line.rstrip("\r\n").split("\t")
    if len(cells) < 9 or not cells[3].lstrip("-").isdigit() or "/" not in cells[7]:
        return None
    status = int(cells[3])
    date = cells[6].removeprefix("date:") if cells[6].startswith("date:") else None
    return Cached(
        url=_with_scheme(cells[7]),
        # the file of the run before is the one that the server still has
        status=200 if status == NOT_MODIFIED else status,
        saved=cells[8],
        mime=cells[5].partition(";")[0].strip().lower() or None,
        modified=moment((date or "").replace("%20", " ")),
    )


def _with_scheme(url: str) -> str:
    return url if "://" in url else f"http://{url}"


def moment(value: str | None) -> str | None:
    """A date of HTTP as the package writes times."""
    try:
        found = parsedate_to_datetime(value or "")
    except (ValueError, TypeError, IndexError):
        return None
    return found.strftime("%Y-%m-%dT%H:%M:%SZ") if found.year > 1970 else None


def read_log(folder: Path) -> Launched | None:
    """Which HTTrack made the mirror, and when. The rest of the log is not read: it has the
    command line, where a password may be."""
    try:
        with (folder / LOG).open(encoding="utf-8", errors="replace") as lines:
            for line, _ in zip(lines, range(20), strict=False):
                found = _LAUNCHED.search(line)
                if found:
                    return Launched(found[1], found[2].strip(), _URL.findall(found[3]))
    except OSError:
        pass
    return None


def mirrored_from(part: bytes) -> tuple[str, str | None] | None:
    """The address in the comment that HTTrack puts into a page, often without ``http://``, and
    when the page was saved."""
    found = _MIRRORED.search(part)
    if found is None:
        return None
    address = found[1].decode("utf-8", "replace")
    return address, moment((found[2] or b"").decode("ascii", "replace"))


def made_by_httrack(part: bytes) -> bool:
    """A page that no site had: the list of the mirrored sites, or «Page has moved»."""
    return _MADE.search(part) is not None


__all__ = [
    "TABLE",
    "ZIP",
    "Cached",
    "Launched",
    "made_by_httrack",
    "mirrored_from",
    "moment",
    "read_cache",
    "read_log",
]
