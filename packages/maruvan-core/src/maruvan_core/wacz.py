"""The web copy of a capture as one WACZ file, made while it is read (FR-VIEW-11, ADR-0038).

ReplayWeb.page reads a WACZ with HTTP ranges: the list of files at the end, the index, then
single WARC records. :class:`VirtualWacz` answers those reads from ``data/web`` itself. The
files stay where they are, a ZIP around them exists only as headers between them, so a site
of any size opens at once and takes no space.

ReplayWeb.page copies a plain index and the list of pages into the browser before it shows
anything, about 0.1 ms per line. For a large site both are given in the forms WACZ has for
that, kept in a temporary folder: the index compressed in blocks that are read on demand
(``index.cdx.gz`` with ``index.idx``), and only the main page in ``pages.jsonl`` with the
whole list in ``extraPages.jsonl``.

The checksums of the files are zero in the ZIP headers: ReplayWeb.page does not look at them,
and counting them would mean reading the whole site first. A WACZ to keep is made by
:func:`maruvan_core.export.write_wacz`, with checksums.
"""

from __future__ import annotations

import fnmatch
import gzip
import hashlib
import json
import re
import struct
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote

from .detect import TRACKING_PARAMS
from .package import is_companion
from .sessionids import is_session_param
from .warcread import saved_at
from .web import surt

INDEX = "indexes/index.cdxj"
PAGES = "pages/pages.jsonl"
EXTRA_PAGES = "pages/extraPages.jsonl"
DATAPACKAGE = "datapackage.json"
DIGEST = "datapackage-digest.json"
REVISIT = "warc/revisit"
"""The type in the index of a response that was saved before under another address."""

PLAIN_INDEX = 2 * 1024 * 1024
"""A larger index is compressed in blocks for the viewer: about 7,000 records."""
PLAIN_PAGES = 1024 * 1024
"""A larger list of pages is given as extra pages: about 7,000 pages."""
INDEX_BLOCK = 1024
"""Lines of the index in one compressed block, as py-wacz writes them."""

CHUNK = 256 * 1024
_MAX32 = 0xFFFFFFFF
_UTF8 = 0x800
_VERSION = 45
"""ZIP 4.5: the first version with 64-bit sizes and offsets."""
_DATE = 0x21
"""1980-01-01, the zero of ZIP dates."""

_CACHE_PARAM = re.compile(r"(?:_|cb|_ga|\w*cache\w*)=[\d.-]*", re.IGNORECASE)
"""A number that only makes the address new for a cache; the rule of wabac.js."""
_KNOWN_BY_PATH = re.compile(
    r"//(?:www\.)?youtube(?:-nocookie)?\.com/(?:embed/|@)|//player\.vimeo\.com/video/"
    r"|//(?:www\.)?(?:twitter|x)\.com/[^/]+/status/"
    r"|\.(?:js|css|json|gif|jpe?g|png|webp|svg|webm|mp4|mp3|m3u8|pdf)$",
    re.IGNORECASE,
)
"""Addresses whose query does not choose the page: embedded players, posts and plain files.
wabac.js has rules for most of them."""
_LOST = "\ufffd"
"""What a letter becomes that is read in the wrong encoding."""


@dataclass(frozen=True)
class _Part:
    """A stretch of the file: a header, or a file of the capture."""

    start: int
    size: int
    source: bytes | Path


class VirtualWacz:
    """``data/web`` of a capture as a WACZ of ``size`` bytes; ``read`` gives any range of it."""

    def __init__(self, web: Path, workdir: Path) -> None:
        files = {
            path.relative_to(web).as_posix(): path
            for path in sorted(web.rglob("*"))
            if path.is_file() and not path.is_symlink() and not is_companion(path)
        }
        self.names = sorted(files := _for_viewer(files, workdir))
        self._parts: list[_Part] = []
        offset = 0
        directory = b""
        for name in self.names:
            size = files[name].stat().st_size
            header = _local_header(name, size)
            directory += _directory_entry(name, size, offset)
            self._parts.append(_Part(offset, len(header), header))
            self._parts.append(_Part(offset + len(header), size, files[name]))
            offset += len(header) + size
        end = directory + _end_of_directory(len(files), len(directory), offset)
        self._parts.append(_Part(offset, len(end), end))
        self._starts = [part.start for part in self._parts]
        self.size = offset + len(end)

    def read(self, start: int, end: int) -> Iterator[bytes]:
        """The bytes from ``start`` up to, not including, ``end``."""
        end = min(end, self.size)
        for part in self._parts[max(0, bisect_right(self._starts, start) - 1) :]:
            if part.start >= end:
                return
            first = max(start, part.start) - part.start
            last = min(end, part.start + part.size) - part.start
            if first >= last:
                continue
            if isinstance(part.source, bytes):
                yield part.source[first:last]
            else:
                yield from read_range(part.source, first, last)


def read_range(path: Path, start: int, end: int) -> Iterator[bytes]:
    """A stretch of a file in pieces. A file that became shorter raises ``OSError``."""
    with path.open("rb") as file:
        file.seek(start)
        left = end - start
        while left > 0:
            data = file.read(min(CHUNK, left))
            if not data:
                raise OSError(f"{path} is shorter than it was")
            left -= len(data)
            yield data


def main_page(web: Path) -> tuple[str, str]:
    """URL and 14-digit time of the page to open first; empty when the capture has no pages."""
    package = _json(web / DATAPACKAGE)
    url = package.get("mainPageUrl")
    found = _first_page(web / PAGES, url if isinstance(url, str) else None)
    if found is None:
        return (url, "") if isinstance(url, str) else ("", "")
    return str(found["url"]), _timestamp(found.get("ts"))


def search_pages(web: Path, query: str = "", *, offset: int = 0, limit: int = 50) -> dict[str, Any]:
    """Pages whose URL or title has all words of ``query``, in the order of the crawl
    (FR-VIEW-12). ``more`` says whether there are others after them."""
    words = query.casefold().split()
    pages: list[dict[str, str]] = []
    skipped = 0
    for line in _page_lines(web):
        plain = "%" not in line and "\\" not in line
        if words and plain:
            folded = line.casefold()
            if not all(word in folded for word in words):
                continue
        page = _page(line)
        if page is None:
            continue
        url, title = str(page["url"]), str(page.get("title") or "")
        if words:
            text = f"{url}\n{unquote(url)}\n{title}".casefold()
            if not all(word in text for word in words):
                continue
        if skipped < offset:
            skipped += 1
            continue
        if len(pages) == limit:
            return {"pages": pages, "more": True}
        pages.append({"url": url, "title": title, "ts": _timestamp(page.get("ts"))})
    return {"pages": pages, "more": False}


def saved_address(
    web: Path, url: str, near: str = "", *, dropped: Sequence[str] = ()
) -> str | None:
    """Where the page of ``url`` is in the capture, or None when it is not saved.

    It is the address itself or else the same one with ``http`` for ``https`` or the other way
    round, because pages of a site that has both link to both and a crawl may have only one;
    or else one of the two without the parameters that a crawl removes from the links it
    follows: ``dropped``, its ``strip_params``, and those of :func:`_arguments`.

    ``near`` is the address wabac.js took for a query that it did not find: the one most alike,
    whatever page that is. It stands for ``url`` only when both name the same page.
    """
    index = web / INDEX
    if not index.is_file():
        return None
    page, question, query = url.partition("?")
    arguments = _arguments(query, dropped)
    short = page + (question if arguments else "") + "&".join(arguments)
    try:
        for address in dict.fromkeys((url, short)):
            scheme, separator, rest = address.partition("://")
            other = {"http": "https", "https": "http"}.get(scheme)
            if other is None:
                return None
            found = {entry.get("url") for entry in _index_entries(index, surt(address))}
            for candidate in (address, f"{other}{separator}{rest}"):
                if candidate in found:
                    return candidate
        if _LOST in unquote(query):
            return _with_letters(index, page, unquote(short.partition("?")[2]))
    except ValueError:  # not an address
        return None
    if near and (_KNOWN_BY_PATH.search(page) or _same_page(url, near, dropped)):
        return url
    return None


def saved_image(
    web: Path, url: str, tmp: Path, *, repeated: bool = True
) -> tuple[Path, str] | None:
    """A picture of the web copy by its address: a file made under ``tmp`` and its type. An
    entity may name a picture that the capture has only among the records of its pages.
    ``repeated``: a record may say that another address gave the same picture."""
    index = web / INDEX
    if not index.is_file():
        return None
    try:
        key = surt(url)
    except ValueError:  # not an address
        return None
    for entry in _index_entries(index, key):
        name, offset = str(entry.get("filename")), str(entry.get("offset"))
        mime = str(entry.get("mime")).lower()
        if (
            entry.get("url") != url
            or entry.get("status") != "200"
            or not (mime.startswith("image/") or (mime == REVISIT and repeated))
            or PurePosixPath(name).name != name
            or not offset.isdecimal()
        ):
            continue
        records = web / "archive" / name
        saved = None if records.is_symlink() else saved_at(records, int(offset), tmp)
        if saved is None:
            continue
        if mime == REVISIT:
            saved.captured.body_path.unlink(missing_ok=True)
            found = saved_image(web, saved.refers_to, tmp, repeated=False)
            if found is not None:
                return found
            continue
        if saved.captured.size and not saved.captured.header("content-encoding"):
            return saved.captured.body_path, mime
        saved.captured.body_path.unlink(missing_ok=True)
    return None


def original_of(web: Path, url: str, digest: str) -> tuple[Path, int] | None:
    """The WARC file and the place in it of the answer that ``url`` gave with this payload: a
    revisit record names it and has no content of its own."""
    index = web / INDEX
    if not index.is_file():
        return None
    try:
        key = surt(url)
    except ValueError:  # not an address
        return None
    for entry in _index_entries(index, key):
        name, offset = str(entry.get("filename")), str(entry.get("offset"))
        records = web / "archive" / name
        if (
            entry.get("digest") == digest
            and entry.get("mime") != REVISIT
            and PurePosixPath(name).name == name
            and offset.isdecimal()
            and records.is_file()
            and not records.is_symlink()
        ):
            return records, int(offset)
    return None


def _with_letters(index: Path, page: str, query: str) -> str | None:
    """The saved address whose query wabac.js has turned into this one: it reads the links of a
    page as UTF-8, and in a page of another encoding every other letter becomes ``U+FFFD``.
    None when several fit, such as words of the same length: it cannot be said which it was."""
    fitting: dict[str, str] = {}
    for entry in _index_entries(index, f"{surt(page)}?", start=True):
        address = str(entry.get("url"))
        saved, _, letters = address.partition("?")
        rest = saved.partition("://")[2]
        if rest == page.partition("://")[2] and unquote(letters) == query:
            if saved == page or letters not in fitting:
                fitting[letters] = address
            if len(fitting) > 1:
                return None
    return next(iter(fitting.values()), None)


def _same_page(url: str, near: str, dropped: Sequence[str]) -> bool:
    """The queries have the same arguments, but for a number against caches."""

    def essence(address: str) -> tuple[str, list[str]]:
        page, _, query = address.partition("://")[2].partition("?")
        return page, sorted(
            unquote(argument, "latin-1")
            for argument in _arguments(query, dropped)
            if not _CACHE_PARAM.fullmatch(argument)
        )

    return essence(url) == essence(near)


def _arguments(query: str, dropped: Sequence[str]) -> list[str]:
    """The arguments of a query without those for tracking and sessions."""
    ignored = ("utm_*", *TRACKING_PARAMS, *dropped)
    kept = []
    for argument in filter(None, query.split("&")):
        name, _, value = argument.partition("=")
        name = unquote(name).lower()
        known = any(fnmatch.fnmatchcase(name, pattern) for pattern in ignored)
        if not known and not is_session_param(name, unquote(value)):
            kept.append(argument)
    return kept


def _index_entries(index: Path, key: str, *, start: bool = False) -> Iterator[dict[str, Any]]:
    """The records of a key, or with ``start`` of every key that starts so, found by halving
    the file: its lines are in order."""
    wanted = (key if start else f"{key} ").encode()
    with index.open("rb") as file:

        def line_after(position: int) -> bytes:
            file.seek(position)
            if position:
                file.readline()
            return file.readline()

        low, high = 0, index.stat().st_size
        while low < high:
            middle = (low + high) // 2
            line = line_after(middle)
            if line and line < wanted:
                low = middle + 1
            else:
                high = middle
        line = line_after(low)
        while line.startswith(wanted):
            try:
                entry = json.loads(line.split(b" ", 2)[2])
            except (IndexError, ValueError):
                entry = None
            if isinstance(entry, dict):
                yield entry
            line = file.readline()


# --- forms of a large site ------------------------------------------------------------------


def _for_viewer(files: dict[str, Path], workdir: Path) -> dict[str, Path]:
    """The files the viewer gets: those of the capture, a large index and a large list of
    pages in the forms that are read on demand."""
    changed: dict[str, Path] = {}
    removed: set[str] = set()
    index, pages = files.get(INDEX), files.get(PAGES)
    if index is not None and index.stat().st_size > PLAIN_INDEX:
        removed.add(INDEX)
        blocks = workdir / "index.cdx.gz"
        changed["indexes/index.idx"] = _compress_index(index, blocks)
        changed["indexes/index.cdx.gz"] = blocks
    if pages is not None and EXTRA_PAGES not in files and pages.stat().st_size > PLAIN_PAGES:
        package = _json(files[DATAPACKAGE]) if DATAPACKAGE in files else {}
        first = _first_page(pages, package.get("mainPageUrl"))
        short = workdir / "pages.jsonl"
        header = {"format": "json-pages-1.0", "id": "pages", "title": "All Pages"}
        lines = [header] if first is None else [header, first]
        short.write_text(
            "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines),
            encoding="utf-8",
        )
        changed[PAGES] = short
        changed[EXTRA_PAGES] = pages
    if not changed:
        return files
    result = {name: path for name, path in files.items() if name not in removed} | changed
    if DATAPACKAGE in files:
        result |= _describe(files[DATAPACKAGE], changed, removed, workdir)
    return result


def _compress_index(index: Path, blocks: Path) -> Path:
    """Write the index as gzip blocks to ``blocks``; return the list of the blocks."""
    listing = blocks.with_name("index.idx")
    offset = 0
    with (
        index.open(encoding="utf-8") as lines,
        blocks.open("wb") as out,
        listing.open("w", encoding="utf-8") as idx,
    ):
        meta = {"format": "cdxj-gzip-1.0", "filename": blocks.name}
        idx.write(f"!meta 0 {json.dumps(meta)}\n")
        block: list[str] = []

        def flush() -> None:
            nonlocal offset
            data = gzip.compress("".join(block).encode(), compresslevel=6, mtime=0)
            out.write(data)
            entry = {
                "offset": offset,
                "length": len(data),
                "digest": f"sha256:{hashlib.sha256(data).hexdigest()}",
                "filename": blocks.name,
            }
            idx.write(f"{' '.join(block[0].split(' ', 2)[:2])} {json.dumps(entry)}\n")
            offset += len(data)
            block.clear()

        for line in lines:
            block.append(line)
            if len(block) == INDEX_BLOCK:
                flush()
        if block:
            flush()
    return listing


def _describe(
    datapackage: Path, changed: dict[str, Path], removed: set[str], workdir: Path
) -> dict[str, Path]:
    """``datapackage.json`` for the changed files, and its digest."""
    package = _json(datapackage)
    resources = [
        resource
        for resource in package.get("resources") or []
        if isinstance(resource, dict)
        and resource.get("path") not in removed
        and resource.get("path") not in changed
    ]
    for name, path in sorted(changed.items()):
        with path.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        resources.append(
            {
                "name": name.rpartition("/")[2].lower(),
                "path": name,
                "hash": f"sha256:{digest}",
                "bytes": path.stat().st_size,
            }
        )
    text = json.dumps({**package, "resources": resources}, ensure_ascii=False, indent=2) + "\n"
    result = {DATAPACKAGE: workdir / DATAPACKAGE, DIGEST: workdir / DIGEST}
    result[DATAPACKAGE].write_text(text, encoding="utf-8")
    signed = {
        "path": DATAPACKAGE,
        "hash": f"sha256:{hashlib.sha256(text.encode()).hexdigest()}",
    }
    result[DIGEST].write_text(json.dumps(signed, indent=2) + "\n", encoding="utf-8")
    return result


# --- pages ----------------------------------------------------------------------------------


def _page_lines(web: Path) -> Iterator[str]:
    for name in (PAGES, EXTRA_PAGES):
        path = web / name
        if path.is_file():
            with path.open(encoding="utf-8", errors="replace") as lines:
                yield from lines


def _page(line: str) -> dict[str, Any] | None:
    """A line of the list as a page; the header and what is not a page give None."""
    try:
        page = json.loads(line)
    except ValueError:
        return None
    return page if isinstance(page, dict) and isinstance(page.get("url"), str) else None


def _first_page(pages: Path, url: str | None) -> dict[str, Any] | None:
    """The page with this URL, or else the first one."""
    first: dict[str, Any] | None = None
    if pages.is_file():
        with pages.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                page = _page(line)
                if page is None:
                    continue
                if url is None or page["url"] == url:
                    return page
                first = first or page
    return first


def _timestamp(value: Any) -> str:
    """``2026-12-23T09:18:58Z`` as ``20261223091858``."""
    return "".join(c for c in str(value or "") if c in "0123456789")[:14]


def _json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# --- ZIP structures -------------------------------------------------------------------------


def _local_header(name: str, size: int) -> bytes:
    encoded = name.encode()
    extra = struct.pack("<HHQQ", 1, 16, size, size) if size >= _MAX32 else b""
    short = min(size, _MAX32)
    return (
        struct.pack(
            "<IHHHHHIIIHH",
            0x04034B50,
            _VERSION,
            _UTF8,
            0,  # stored
            0,
            _DATE,
            0,
            short,
            short,
            len(encoded),
            len(extra),
        )
        + encoded
        + extra
    )


def _directory_entry(name: str, size: int, offset: int) -> bytes:
    encoded = name.encode()
    large = b""
    if size >= _MAX32:
        large += struct.pack("<QQ", size, size)
    if offset >= _MAX32:
        large += struct.pack("<Q", offset)
    extra = struct.pack("<HH", 1, len(large)) + large if large else b""
    short = min(size, _MAX32)
    return (
        struct.pack(
            "<IHHHHHHIIIHHHHHII",
            0x02014B50,
            _VERSION,
            _VERSION,
            _UTF8,
            0,
            0,
            _DATE,
            0,
            short,
            short,
            len(encoded),
            len(extra),
            0,
            0,
            0,
            0o644 << 16,
            min(offset, _MAX32),
        )
        + encoded
        + extra
    )


def _end_of_directory(count: int, size: int, offset: int) -> bytes:
    end = b""
    if offset >= _MAX32 or size >= _MAX32 or count >= 0xFFFF:
        end += struct.pack(
            "<IQHHIIQQQQ", 0x06064B50, 44, _VERSION, _VERSION, 0, 0, count, count, size, offset
        )
        end += struct.pack("<IIQI", 0x07064B50, 0, offset + size, 1)
    short = min(count, 0xFFFF)
    return end + struct.pack(
        "<IHHHHIIH", 0x06054B50, 0, 0, short, short, min(size, _MAX32), min(offset, _MAX32), 0
    )
