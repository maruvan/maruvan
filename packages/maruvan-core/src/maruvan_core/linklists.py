"""Lists of links for batch detection and project creation (FR-IMP-01, FR-PRJ-09).

Three formats, chosen by the file suffix, or by the content for a bookmarks export:

- TXT: one link per line; empty lines and lines starting with ``#`` are skipped, and so is
  the rest of a line after `` #``.
- CSV: a header row with a ``url`` column, and optional ``name`` and ``title`` columns.
  Commas, semicolons and tabs are recognized as separators.
- HTML: browser bookmarks (the Netscape bookmark file that browsers export): every
  ``<a href>`` with an ``http``, ``https`` or ``ftp`` link; the link text is the title.

A link that appears twice (after normalization) is kept once, at its first position.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .detect import normalize_url
from .errors import UsageError

LIST_FORMATS = ("txt", "csv", "html")
_BOOKMARK_SCHEMES = ("http://", "https://", "ftp://")
_INLINE_COMMENT = re.compile(r"\s+#.*$")


@dataclass(frozen=True)
class Link:
    url: str
    """The link as written in the list."""
    line: int
    """Line of the list where the link is (1-based)."""
    name: str | None = None
    title: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"url": self.url, "line": self.line, "name": self.name, "title": self.title}


def read_links(path: Path, fmt: str | None = None) -> list[Link]:
    """Links of a TXT, CSV or HTML bookmarks file, without duplicates."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise UsageError(f"cannot read {path}: {exc.strerror or exc}") from exc
    except UnicodeDecodeError as exc:
        raise UsageError(f"{path} is not UTF-8 text: {exc}") from exc
    kind = fmt or list_format(path, text)
    if kind == "csv":
        links = _csv_links(text, path)
    elif kind == "html":
        links = _bookmark_links(text)
    elif kind == "txt":
        links = _txt_links(text)
    else:
        raise UsageError(f"unknown list format {kind!r}: use {', '.join(LIST_FORMATS)}")
    return _unique(links)


def links_of_lines(text: str) -> list[Link]:
    """The links of a text with one in a line, such as the field of the interface (FR-UI-01)."""
    return _unique(_txt_links(text))


def list_format(path: Path, text: str) -> str:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return "csv"
    if suffix in (".html", ".htm"):
        return "html"
    head = text.lstrip()[:200].lower()
    if head.startswith("<!doctype netscape-bookmark-file") or head.startswith("<html"):
        return "html"
    return "txt"


def _txt_links(text: str) -> list[Link]:
    links = []
    for number, line in enumerate(text.splitlines(), 1):
        value = _INLINE_COMMENT.sub("", line).strip()
        if value and not value.startswith("#"):
            links.append(Link(value, number))
    return links


def _csv_links(text: str, path: Path) -> list[Link]:
    try:
        dialect: Any = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    columns = {(c or "").strip().lower(): c for c in reader.fieldnames or []}
    if "url" not in columns:
        raise UsageError(f"{path} has no 'url' column; the first row must name the columns")
    links = []
    for row in reader:
        value = (row.get(columns["url"]) or "").strip()
        if not value:
            continue
        name = (row.get(columns["name"]) or "").strip() if "name" in columns else ""
        title = (row.get(columns["title"]) or "").strip() if "title" in columns else ""
        links.append(Link(value, reader.line_num, name or None, title or None))
    return links


class _Bookmarks(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[Link] = []
        self._href: str | None = None
        self._line = 0
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        href = (dict(attrs).get("href") or "").strip()
        if href.lower().startswith(_BOOKMARK_SCHEMES):
            self._href, self._line, self._text = href, self.getpos()[0], []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            title = " ".join("".join(self._text).split())
            self.links.append(Link(self._href, self._line, title=title or None))
            self._href = None


def _bookmark_links(text: str) -> list[Link]:
    parser = _Bookmarks()
    parser.feed(text)
    parser.close()
    return parser.links


def _unique(links: list[Link]) -> list[Link]:
    seen: set[str] = set()
    result = []
    for link in links:
        try:
            key = normalize_url(link.url)
        except ValueError:
            key = link.url  # reported later, by detection
        if key not in seen:
            seen.add(key)
            result.append(link)
    return result
