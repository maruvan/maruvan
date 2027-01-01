"""What a mirror has, before a file is copied (ADR-0065): which files go into the package, under
which names, and at which address each of them was."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

from ..file_http import safe_filename
from ..filetypes import GENERIC_TYPES, HTML_TYPES, extension, guess_type
from ..saved_files import numbered_names
from .addresses import address_of
from .httrack import ZIP, Cached, made_by_httrack, mirrored_from, read_cache, read_log
from .sources import CACHE, TOOL_FILES, Mirror, files_in, is_host

FILES = "raw/mirror/files.jsonl"
ABOUT = "raw/mirror/mirror.json"
CACHE_COPY = f"raw/mirror/{ZIP}"
HEAD_BYTES = 64 * 1024
TAIL_BYTES = 4096
"""The comment of HTTrack is at the beginning of a page or at its end."""
LISTED = 100
LOCK = "hts-in_progress.lock"
OWN_IMAGES = frozenset({"backblue.gif", "fade.gif"})
WGET_FILES = ("wget-log", ".wget", ".netrc", "cookies.txt")
"""How the names begin of what wget and its user keep beside the sites: logs with a command line,
passwords and sessions."""
_HTML = (b"<!doctype html", b"<html")
_HTML_TOO = (
    *(b"<head", b"<title", b"<body", b"<meta", b"<!--", b"<div", b"<h1", b"<p>", b"<p ", b"<table"),
    *(b"<center", b"<font", b"<a ", b"<br", b"<b>", b"<script", b"<style"),
)
"""How a page may begin too. A script may as well, so the name has to leave it open."""

AddressFrom = Literal["cache", "page", "path"]
Role = Literal["file", "original", "tool"]


@dataclass(frozen=True)
class Item:
    """A file of the mirror."""

    path: Path
    source: str
    """Its path in the mirror, with ``/``."""
    local: str
    """``files/…``, relative to ``data/``."""


@dataclass
class Survey:
    mirror: Mirror
    items: list[Item] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)
    """What the tool keeps for itself and is not copied."""
    links: list[str] = field(default_factory=list)
    """Links of the file system: nobody knows where they lead."""
    cached: dict[str, Cached] = field(default_factory=dict)
    """What HTTrack knows of a file, by its path in the mirror."""
    cache: str | None = None
    """The file that says it."""
    asked: int = 0
    failed: int = 0
    """Addresses that the site answered with an error, or not at all."""
    missing: list[str] = field(default_factory=list)
    """Files that HTTrack saved, and the folder does not have."""
    logins: bool = False
    schemes: dict[str, str] = field(default_factory=dict)
    """``https`` or ``http`` of a host, as far as anything says it."""

    @classmethod
    def of(cls, mirror: Mirror, url: str | None) -> Survey:
        found = cls(mirror)
        taken = _Names()
        names = []
        for path in files_in(mirror.folder, found.links):
            source = path.relative_to(mirror.folder).as_posix()
            if found._is_of_the_tool(source):
                found.left_out.append(source)
            else:
                names.append((path, source, taken.folders_of(source)))
        for path, source, wanted in names:
            found.items.append(Item(path, source, taken.free(wanted)))
        if mirror.kind == "httrack":
            found._read_cache()
        if url:
            parts = urlsplit(url)
            found.schemes[parts.netloc.rpartition("@")[2].lower()] = parts.scheme
        return found

    def _is_of_the_tool(self, source: str) -> bool:
        if self.mirror.host is not None:
            return False  # the folder has the files of a site and nothing else
        first, *below = source.split("/")
        if self.mirror.kind == "httrack":
            return first == CACHE or (not below and first.lower() in TOOL_FILES)
        return not below and first.lower().startswith(WGET_FILES)

    def _read_cache(self) -> None:
        entries, self.cache = read_cache(self.mirror.folder)
        self.asked = len(entries)
        places = {_composed(item.source): item.source for item in self.items}
        for one in entries:
            parts = urlsplit(one.url)
            self.schemes.setdefault(parts.netloc.rpartition("@")[2].lower(), parts.scheme)
            self.logins = self.logins or "@" in parts.netloc
            if not 200 <= one.status < 400:
                self.failed += 1
            place = _place(one.saved, places) if one.saved else None
            if place is not None:
                known = self.cached.get(place)
                if known is None or (known.status != 200 and one.status == 200):
                    self.cached[place] = one
            elif one.saved and one.status == 200 and parts.path != "/robots.txt":
                self.missing.append(one.url)

    @property
    def cache_file(self) -> Path | None:
        """The cache with the pages as the site sent them, which goes into the package."""
        path = self.mirror.folder / CACHE / ZIP
        return path if self.mirror.kind == "httrack" and path.is_file() else None

    @property
    def start(self) -> str | None:
        """The address that the mirror is of: the first that HTTrack asked for, or the host with
        the most files."""
        log = read_log(self.mirror.folder) if self.mirror.kind == "httrack" else None
        if log is not None and log.urls:
            return log.urls[0]
        for one in self.cached.values():
            if one.status == 200 and urlsplit(one.url).path != "/robots.txt":
                return one.url
        counts: dict[str, int] = {}
        for item in self.items:
            host = self._host(item)[0]
            if host is not None:
                counts[host] = counts.get(host, 0) + 1
        if not counts:
            return None
        most = max(counts, key=lambda host: counts[host])
        return self._address(most, ["index.html"])

    def warnings(self) -> list[str]:
        found = []
        if (self.mirror.folder / LOCK).exists():
            found.append("HTTrack did not finish this mirror: a part of the site is not there")
        if self.mirror.kind == "httrack" and self.cache is None:
            found.append(
                f"{CACHE} has no list of addresses that can be read: they come from the comments "
                "of HTTrack in the pages and from the names of the files"
            )
        elif self.mirror.kind == "httrack" and self.cache != ZIP:
            found.append(
                f"{CACHE}/{ZIP} is not there or damaged: the addresses come from {self.cache}"
            )
        if self.failed:
            found.append(f"addresses that HTTrack could not save: {self.failed} of {self.asked}")
        if self.missing:
            found.append(
                f"files that HTTrack saved and the folder does not have: {len(self.missing)}, "
                f"such as {self.missing[0]}"
            )
        if self.links:
            found.append(f"links of the file system that are not followed: {len(self.links)}")
        if self.logins:
            found.append(
                f"{CACHE}/{ZIP} has addresses with a login: look at the package before you give "
                "it to somebody"
            )
        return found

    # --- one file ---------------------------------------------------------------------------

    def row(self, item: Item) -> dict[str, Any]:
        """What is known of a file but its size and checksum."""
        head, tail = _ends(item.path)
        known = self.cached.get(item.source)
        role: Role = "file"
        if self.mirror.kind == "httrack" and (
            made_by_httrack(head) or ("/" not in item.source and item.source in OWN_IMAGES)
        ):
            role = "tool"
        elif item.source.endswith(".orig") and item.path.with_suffix("").is_file():
            role = "original"  # `wget -K`: the page before its links were changed
        url, where, recorded = self._where(item, known, head, tail, role)
        # wget puts the query behind the ending
        ending = extension(f"file:///{quote(item.source.partition('?')[0])}")
        if guess_type(ending) is None and url is not None:
            ending = extension(url)
        found: dict[str, Any] = {
            "source": item.source,
            "role": role,
            "url": url,
            "address_from": where,
            "mime": mime_of(known.mime if known else None, ending, head),
        }
        if known is not None:
            found["status"] = known.status
            found["charset"] = known.charset
            found["modified"] = known.modified
        if recorded is not None:
            found["recorded_at"] = recorded
        return {name: value for name, value in found.items() if value is not None}

    def _where(
        self, item: Item, known: Cached | None, head: bytes, tail: bytes, role: Role
    ) -> tuple[str | None, AddressFrom | None, str | None]:
        if role == "tool":
            return None, None, None
        comment = mirrored_from(head) or mirrored_from(tail)
        recorded = comment[1] if comment is not None else None
        if known is not None:
            return known.url, "cache", recorded
        if comment is not None:
            address = comment[0]
            if "://" not in address:
                address = f"{self._scheme(address.partition('/')[0])}://{address}"
            return address, "page", recorded
        host, path = self._host(item)
        if host is None:
            return None, None, recorded
        if role == "original":
            path[-1] = path[-1].removesuffix(".orig")
        return self._address(host, path), "path", recorded

    def _host(self, item: Item) -> tuple[str | None, list[str]]:
        """The folder that names the host of a file, and the names below it."""
        parts = item.source.split("/")
        if self.mirror.host is not None:
            return self.mirror.host, parts
        if len(parts) > 1 and is_host(parts[0]):
            return parts[0], parts[1:]
        return None, parts

    def _address(self, host: str, path: list[str]) -> str:
        return address_of(host, path, self._scheme(host.replace("+", ":")))

    def _scheme(self, host: str) -> str:
        return self.schemes.get(host.lower(), "http")


class _Names:
    """Names for the copies, safe on every computer (FR-STO-12) and each of them once, also on a
    disk that takes upper and lower case for the same."""

    def __init__(self) -> None:
        self.folders: set[str] = set()
        self.files: set[str] = set()

    def folders_of(self, source: str) -> str:
        parts = [safe_filename(part) for part in source.split("/")]
        for n in range(1, len(parts)):
            self.folders.add(_folded("/".join(parts[:n])))
        return "/".join(parts)

    def free(self, wanted: str) -> str:
        for name in numbered_names(wanted):
            folded = _folded(name)
            if folded not in self.files and folded not in self.folders:
                self.files.add(folded)
                return f"files/{name}"
        raise AssertionError


def mime_of(said: str | None, ending: str, head: bytes) -> str | None:
    """The type of a file: what the server said, or what its beginning and its name tell."""
    if said and said not in GENERIC_TYPES:
        return said
    guessed = guess_type(ending)
    start = head.lstrip(b"\xef\xbb\xbf \t\r\n\0").lower()
    known = guessed is not None and not guessed.startswith("application/x-httpd")
    if start.startswith(_HTML) or (not known and start.startswith(_HTML_TOO)):
        return HTML_TYPES[0]
    if not known and head.startswith(b"%PDF-"):
        return "application/pdf"
    return guessed if known else None


def _ends(path: Path) -> tuple[bytes, bytes]:
    try:
        with path.open("rb") as file:
            head = file.read(HEAD_BYTES)
            size = file.seek(0, 2)
            if size <= HEAD_BYTES:
                return head, b""
            file.seek(max(HEAD_BYTES, size - TAIL_BYTES))
            return head, file.read()
    except OSError:  # the copy says what is wrong with it
        return b"", b""


def _place(saved: str, places: dict[str, str]) -> str | None:
    """The file that the cache means. An old HTTrack writes the folders of its computer before
    the path in the mirror; a name alone could be any."""
    parts = _composed(saved).replace("\\", "/").split("/")
    parts = [part for part in parts if part not in ("", ".")]
    for name in _tails(parts):
        if name in places:
            return places[name]
    return None


def _tails(parts: list[str]) -> Iterator[str]:
    yield "/".join(parts)
    for n in range(1, len(parts) - 1):
        yield "/".join(parts[n:])


def _composed(name: str) -> str:
    return unicodedata.normalize("NFC", name)


def _folded(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


__all__ = ["ABOUT", "CACHE_COPY", "FILES", "LISTED", "Item", "Survey", "mime_of"]
