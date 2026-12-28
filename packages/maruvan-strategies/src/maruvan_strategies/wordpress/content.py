"""HTML of WordPress records for display: sanitized (FR-ENT-04), media made local (FR-ENT-05).

``content.rendered`` of posts, pages and comments is HTML written by site authors and
plugins. It is rebuilt from a parsed tree with an allow-list of tags and attributes:
scripts, styles, forms, event handlers and frames never survive. Links keep only the
``http``, ``https`` and ``mailto`` schemes. A link or an image that points to a media file
saved in the capture is rewritten to its copy under ``data/files/``; an image that was not
saved becomes a plain link, so that showing the record never makes a request to the site.
"""

from __future__ import annotations

import html
import posixpath
import re
from dataclasses import dataclass
from urllib.parse import quote, unquote, urljoin, urlparse, urlsplit

from maruvan_core.package import fitted

from ..htmlparse import parse_srcset
from ..htmltree import DROPPED as HTMLTREE_DROPPED
from ..htmltree import Node, parse

FILES_DIR = "files"
"""Media files lie under ``data/files/`` in the structure of their URL paths."""
LINK_SCHEMES = frozenset({"http", "https", "mailto"})
SAFE_TAGS = frozenset(
    {"a", "abbr", "b", "blockquote", "br", "caption", "cite", "code", "dd", "del", "div"}
    | {"dl", "dt", "em", "figcaption", "figure", "h1", "h2", "h3", "h4", "h5", "h6", "hr"}
    | {"i", "img", "ins", "kbd", "li", "mark", "ol", "p", "pre", "q", "s", "samp", "small"}
    | {"span", "strong", "sub", "sup", "table", "tbody", "td", "tfoot", "th", "thead", "time"}
    | {"tr", "u", "ul", "var", "audio", "video"}
)
DROPPED = HTMLTREE_DROPPED | frozenset(
    {"form", "input", "button", "select", "option", "textarea", "head", "title", "link"}
    | {"meta", "base", "map", "area", "canvas", "dialog", "frame", "frameset", "applet"}
)
EMBEDS = frozenset({"iframe", "embed", "object"})
"""Frames and plugins become a link to what they embed."""
BLOCKS = frozenset(
    {"p", "div", "li", "dt", "dd", "tr", "blockquote", "pre", "figure", "figcaption", "table"}
    | {"h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "dl", "hr", "br", "caption"}
)
_NUMBER = re.compile(r"\d{1,5}")
_SPACES = re.compile(r"[ \t\r\f\v]+")
_BLANK_LINES = re.compile(r"\n\s*\n+")
_CONTROL = re.compile(r"[\x00-\x20\x7f]+")
_LAZY_SOURCES = ("data-lazy-src", "data-src", "data-orig-file", "src")
"""Lazy loading plugins keep the real address in a data attribute."""


def media_path(url: str) -> str | None:
    """Where a media file of ``url`` lies in the package, relative to ``data/``.

    The URL path as wparc stores it (:func:`wparc_path`), but with a name that a manifest can
    hold (FR-STO-05).
    """
    path = wparc_path(url)
    return None if path is None else fitted(path)


def wparc_path(url: str) -> str | None:
    """The URL path as it is, as wparc stores it (``urlparse(url).path``):
    ``files/wp-content/uploads/2024/05/a.jpg``. None for a URL that is not http(s) or whose
    path could leave the folder.
    """
    try:
        parts = urlparse(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    path = parts.path.lstrip("/")
    segments = path.split("/")
    if (
        not path
        or path.endswith("/")
        or "\\" in path
        or any(ord(char) < 32 for char in path)
        or any(segment in ("", ".", "..") for segment in segments)
    ):
        return None
    return f"{FILES_DIR}/{path}"


def _key(url: str) -> str | None:
    """A media URL without scheme, query and fragment; the path in one percent-encoding."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https", "") or not parts.hostname:
        return None
    host = parts.hostname.lower()
    if port is not None and port not in (80, 443):
        host = f"{host}:{port}"
    return host + quote(unquote(parts.path), safe="/:@!$&'()*+,;=-._~")


class MediaIndex:
    """URLs of media files saved in the capture and their paths (FR-ENT-05).

    Every size of an image (``media_details.sizes``) points to the one saved file: wparc
    keeps the file of ``source_url`` only.
    """

    def __init__(self) -> None:
        self._paths: dict[str, str] = {}

    def __len__(self) -> int:
        return len(self._paths)

    def add(self, url: str, path: str) -> None:
        key = _key(url)
        if key is not None:
            self._paths.setdefault(key, path)

    def local(self, url: str) -> str | None:
        """``data/files/…`` of the saved copy, percent-encoded for an HTML attribute."""
        key = _key(url)
        path = self._paths.get(key) if key is not None else None
        return None if path is None else quote(f"data/{path}", safe="/")


@dataclass(frozen=True)
class Rendered:
    html: str
    """Safe HTML for ``content_html``."""
    text: str
    """Plain text for search."""


def render(source: str, *, base: str, media: MediaIndex) -> Rendered:
    """Sanitize ``source`` and rewrite links of saved media to their copies.

    ``base`` resolves relative links: the address of the record.
    """
    root = parse(source)
    cleaner = _Cleaner(base, media)
    safe = "".join(cleaner.safe(child) for child in root.children).strip()
    return Rendered(safe, plain_text(root))


def plain(source: str) -> str:
    """Text of an HTML fragment such as ``title.rendered``: tags dropped, entities decoded."""
    return plain_text(parse(source))


def plain_text(node: Node) -> str:
    parts: list[str] = []
    _collect(node, parts)
    lines = (_SPACES.sub(" ", line).strip() for line in "".join(parts).split("\n"))
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def _collect(node: Node, parts: list[str]) -> None:
    for child in node.children:
        if isinstance(child, str):
            parts.append(child.replace("\n", " "))
        elif child.tag not in DROPPED:
            if child.tag == "br":
                parts.append("\n")
                continue
            _collect(child, parts)
            if child.tag in BLOCKS:
                parts.append("\n")


def _url(value: str | None, base: str, schemes: frozenset[str] = LINK_SCHEMES) -> str | None:
    """An absolute URL with an allowed scheme, or None."""
    if not value:
        return None
    value = _CONTROL.sub("", value)  # browsers drop them: "java\tscript:" is javascript:
    if not value or value.startswith("#"):
        return None
    try:
        absolute = urljoin(base, value)
        scheme = urlsplit(absolute).scheme.lower()
    except ValueError:
        return None
    return absolute if scheme in schemes else None


def _attr(value: str) -> str:
    return html.escape(value, quote=True)


class _Cleaner:
    def __init__(self, base: str, media: MediaIndex) -> None:
        self.base = base
        self.media = media

    def safe(self, item: Node | str) -> str:
        if isinstance(item, str):
            return html.escape(item, quote=False)
        tag = item.tag
        if tag in DROPPED or tag == "source":
            return ""
        if tag in EMBEDS:
            url = _url(item.get("src") or item.get("data"), self.base, frozenset({"http", "https"}))
            return self.link(url, url or "") if url else ""
        if tag == "img":
            return self.image(item)
        if tag in ("video", "audio"):
            return self.player(item)
        inner = "".join(self.safe(child) for child in item.children)
        if tag not in SAFE_TAGS:
            return inner  # unknown wrappers are unwrapped, their text stays
        if tag in ("br", "hr"):
            return f"<{tag}>"
        if tag == "a":
            return self.anchor(item, inner)
        return f"<{tag}{self.attributes(item)}>{inner}</{tag}>"

    def anchor(self, item: Node, inner: str) -> str:
        url = _url(item.get("href"), self.base)
        if url is None:
            return inner
        local = self.media.local(url)
        if local is not None:
            return f'<a href="{_attr(local)}">{inner}</a>'
        return f'<a href="{_attr(url)}" rel="nofollow noopener noreferrer">{inner}</a>'

    def link(self, url: str, label: str) -> str:
        local = self.media.local(url)
        if local is not None:
            return f'<a href="{_attr(local)}">{html.escape(label, quote=False)}</a>'
        return (
            f'<a href="{_attr(url)}" rel="nofollow noopener noreferrer">'
            f"{html.escape(label, quote=False)}</a>"
        )

    def image(self, item: Node) -> str:
        alt = item.get("alt") or ""
        sources = [item.get(name) for name in _LAZY_SOURCES]
        srcset = item.get("srcset") or item.get("data-srcset") or ""
        sources += parse_srcset(srcset)
        urls = [u for u in (_url(s, self.base, frozenset({"http", "https"})) for s in sources) if u]
        for url in urls:
            local = self.media.local(url)
            if local is not None:
                size = "".join(
                    f' {name}="{item.attrs[name]}"'
                    for name in ("width", "height")
                    if _NUMBER.fullmatch(item.attrs.get(name, ""))
                )
                title = f' title="{_attr(item.attrs["title"])}"' if item.get("title") else ""
                return f'<img src="{_attr(local)}" alt="{_attr(alt)}"{size}{title}>'
        if urls:
            # not saved: a link instead of a request to the site when the record is shown
            label = alt or posixpath.basename(urlsplit(urls[0]).path) or urls[0]
            return self.link(urls[0], f"[{label}]")
        return html.escape(alt, quote=False)

    def player(self, item: Node) -> str:
        sources = [item.get("src")] + [s.get("src") for s in item.find_all("source")]
        urls = [u for u in (_url(s, self.base, frozenset({"http", "https"})) for s in sources) if u]
        for url in urls:
            local = self.media.local(url)
            if local is not None:
                return f'<{item.tag} controls preload="metadata" src="{_attr(local)}"></{item.tag}>'
        if urls:
            name = posixpath.basename(urlsplit(urls[0]).path) or urls[0]
            return self.link(urls[0], f"[{name}]")
        return ""

    def attributes(self, item: Node) -> str:
        found: list[str] = []
        tag = item.tag
        attrs = item.attrs
        if tag in ("td", "th"):
            found += [f' {n}="{attrs[n]}"' for n in ("colspan", "rowspan") if _number(attrs, n)]
            if tag == "th" and attrs.get("scope") in ("row", "col", "rowgroup", "colgroup"):
                found.append(f' scope="{attrs["scope"]}"')
        elif tag == "ol":
            if _number(attrs, "start"):
                found.append(f' start="{attrs["start"]}"')
            if "reversed" in attrs:
                found.append(" reversed")
        elif tag == "li" and _number(attrs, "value"):
            found.append(f' value="{attrs["value"]}"')
        elif tag in ("abbr", "time") and attrs.get("title"):
            found.append(f' title="{_attr(attrs["title"])}"')
        if tag == "time" and attrs.get("datetime"):
            found.append(f' datetime="{_attr(attrs["datetime"])}"')
        return "".join(found)


def _number(attrs: dict[str, str], name: str) -> bool:
    return bool(_NUMBER.fullmatch(attrs.get(name, "")))


__all__ = [
    "FILES_DIR",
    "MediaIndex",
    "Rendered",
    "media_path",
    "plain",
    "plain_text",
    "render",
    "wparc_path",
]
