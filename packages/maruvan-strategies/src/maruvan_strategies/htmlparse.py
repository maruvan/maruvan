"""Link and text extraction from HTML, CSS and sitemaps for crawling."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import urljoin, urlsplit
from xml.sax.saxutils import unescape

from maruvan_core.encoding import decode, encode_url

from .attributes import attributes

LinkKind = Literal["page", "requisite"]

MAX_SITEMAP_BYTES = 20_000_000
"""What is read of one sitemap, after it is unpacked."""

_SKIP_SCHEMES = ("mailto:", "javascript:", "data:", "tel:", "about:", "blob:", "#")
_CSS_URL = re.compile(r"""url\(\s*(['"]?)([^'")]+)\1\s*\)""", re.IGNORECASE)
_CSS_IMPORT = re.compile(r"""@import\s+(?:url\()?\s*['"]([^'"]+)['"]""", re.IGNORECASE)
_REFRESH = re.compile(r"url\s*=\s*['\"]?([^'\";]+)", re.IGNORECASE)
_REQUISITE_RELS = frozenset(
    {
        "stylesheet",
        "icon",
        "shortcut",
        "apple-touch-icon",
        "preload",
        "modulepreload",
        "manifest",
        "prefetch",
    }
)
_PAGE_RELS = frozenset({"next", "prev", "alternate", "canonical"})
_ICON_RELS = frozenset({"icon", "shortcut", "apple-touch-icon"})
# <link rel=preload as=...>: the class of the preloaded URL (FR-CRW-18)
_PRELOAD_AS = {"style": "stylesheet", "script": "script", "font": "font", "image": "image"}
_TEXT_SKIP = frozenset({"script", "style", "noscript", "template", "svg"})
_JS_TYPES = frozenset(
    {
        "",
        "text/javascript",
        "application/javascript",
        "module",
        "text/ecmascript",
        "application/ecmascript",
    }
)
_JS_STRING = re.compile(
    r"""(["'`])((?:https?:)?//[^"'`\s<>\\]{3,2000}|/[^"'`\s<>\\/*][^"'`\s<>\\]{0,2000})\1"""
)
# a path relative to the page, as an event handler names a file: showimg('../img/a.jpg')
_JS_RELATIVE = re.compile(
    r"""(["'])((?:\.{1,2}/)*[\w~%-][\w.~%/-]{0,2000}(?:[?#][^"'\s<>\\]{0,2000})?)\1"""
)
_JS_TEMPLATE_MARKS = ("${", "{{", "}}", "*", "|", "^", "(", ")", "[", "]", "$")
_JS_PAGE_EXTS = frozenset(
    {
        "html",
        "htm",
        "shtml",
        "php",
        "asp",
        "aspx",
        "jsp",
        "do",
        "cfm",
        "xml",
        "json",
        "pdf",
        "doc",
        "docx",
        "xls",
        "xlsx",
        "csv",
        "txt",
        "rss",
        "rtf",
        "odt",
        "ods",
        "odp",
        "ppt",
        "pptx",
        "djvu",
        "djv",
        "epub",
        "fb2",
        "zip",
        "rar",
        "7z",
        "gz",
        "tgz",
    }
)
_JS_REQUISITE_EXTS = frozenset(
    {
        "jpg",
        "jpeg",
        "png",
        "gif",
        "webp",
        "svg",
        "ico",
        "bmp",
        "avif",
        "css",
        "js",
        "mjs",
        "woff",
        "woff2",
        "ttf",
        "otf",
        "eot",
        "mp3",
        "mp4",
        "webm",
        "ogg",
        "wav",
        "m4a",
        "tif",
        "tiff",
        "flac",
        "aac",
        "wma",
        "ra",
        "avi",
        "mov",
        "wmv",
        "mpg",
        "mpeg",
        "mkv",
        "m4v",
        "flv",
        "swf",
    }
)
# attributes of lazy-loading scripts that hold the real URL of an image or a frame
_LAZY_ATTRS = ("data-src", "data-original", "data-lazy-src")
# tags with the background attribute of HTML before CSS
_BACKGROUND_TAGS = frozenset({"body", "table", "tr", "td", "th"})
# attributes that may hold a javascript: URL
_JS_URL_ATTRS = ("href", "src", "action")
MAX_TEXT = 200_000
_LOC = re.compile(r"<(?:[\w.-]+:)?loc\s*>([^<]*(?:<!\[CDATA\[.*?\]\]>[^<]*)?)</", re.DOTALL)
_CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.DOTALL)
_SITEMAP_INDEX = re.compile(r"<(?:[\w.-]+:)?sitemapindex\b")
_SRCSET_URL = re.compile(r"[^\s,]\S*")
_SRCSET_DESCRIPTORS = re.compile(r"[^,(]*(?:\([^)]*\)?[^,(]*)*")


@dataclass
class ParsedPage:
    links: list[tuple[str, LinkKind]] = field(default_factory=list)
    title: str | None = None
    lang: str | None = None
    text: str = ""
    scripts: list[str] = field(default_factory=list)
    """Inline JavaScript, for URL candidates (FR-CRW-14)."""
    handler_links: list[tuple[str, LinkKind]] = field(default_factory=list)
    """URL candidates of event handlers such as ``onclick`` and of ``javascript:`` links,
    resolved against the page (FR-CRW-14)."""
    fragment_meta: bool = False
    """``<meta name="fragment" content="!">`` of the AJAX crawling scheme (FR-CRW-16)."""
    hints: dict[str, str] = field(default_factory=dict)
    """Class of a link by the tag that holds it, such as ``image`` for ``<img>`` (FR-CRW-18).

    The first tag that links to a URL decides; links without a telling tag are absent.
    """


class _Extractor(HTMLParser):
    def __init__(self, base_url: str, encoding: str, routes: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self._places = ("#!", "#/") if routes else ("#!",)
        self.base = base_url
        self.encoding = encoding
        self.page = ParsedPage()
        self._skip_depth = 0
        self._in_title = False
        self._title: list[str] = []
        self._text: list[str] = []
        self._text_len = 0
        self._style: list[str] = []
        self._in_style = False
        self._script: list[str] | None = None
        self._media: str | None = None  # inside <video> or <audio>: the class of <source>

    def _add(
        self,
        value: str | None,
        kind: LinkKind,
        encoding: str | None = None,
        hint: str | None = None,
    ) -> None:
        if not value:
            return
        value = value.strip()
        # "#!state" is a page of an AJAX site, not an anchor (FR-CRW-16)
        place = value.startswith(self._places)
        if not value or (value.lower().startswith(_SKIP_SCHEMES) and not place):
            return
        joined = join(self.base, value)
        if joined is None:
            return
        url = encode_url(joined, encoding or self.encoding)
        self.page.links.append((url, kind))
        if hint:
            self.page.hints.setdefault(url, hint)

    def _add_css(self, text: str) -> None:
        # URLs in CSS are always UTF-8, whatever the encoding of the document
        for url in css_links(text):
            self._add(url, "requisite", "utf-8")

    def _add_handler(self, code: str) -> None:
        """Code that runs in the page: a file it names is relative to the page."""
        for value, kind in js_urls(code, relative=True):
            url = join(self.base, value)
            if url is not None:
                self.page.handler_links.append((encode_url(url, self.encoding), kind))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attributes(self, attrs)}
        if tag in _TEXT_SKIP:
            self._skip_depth += 1
        if tag == "style":
            self._in_style = True
        if tag == "script" and not a.get("src") and a.get("type", "").lower() in _JS_TYPES:
            self._script = []
        if tag == "title":
            self._in_title = True
        if tag == "html" and a.get("lang"):
            self.page.lang = a["lang"].split("-")[0].lower()[:8] or None
        if tag == "base" and a.get("href"):
            self.base = join(self.base, a["href"]) or self.base
        if tag in ("a", "area"):
            self._add(a.get("href"), "page")
        elif tag == "link":
            rels = set(a.get("rel", "").lower().split())
            if rels & _REQUISITE_RELS:
                self._add(a.get("href"), "requisite", hint=_link_hint(rels, a))
            elif rels & _PAGE_RELS:
                self._add(a.get("href"), "page")
        elif tag in ("img", "source"):
            hint = "image"
            if tag == "source":
                media = a.get("type", "").lower().split("/", 1)[0]
                hint = media if media in ("image", "video", "audio") else self._media or "image"
            self._add(a.get("src"), "requisite", hint=hint)
            for url in parse_srcset(a.get("srcset", "")):
                self._add(url, "requisite", hint="image")
        elif tag == "script":
            self._add(a.get("src"), "requisite", hint="script")
        elif tag in ("iframe", "frame"):
            self._add(a.get("src"), "requisite", hint="frame")
        elif tag in ("embed", "track"):
            self._add(a.get("src"), "requisite")
        elif tag in ("video", "audio"):
            self._media = tag
            self._add(a.get("src"), "requisite", hint=tag)
            self._add(a.get("poster"), "requisite", hint="image")
        elif tag == "object":
            self._add(a.get("data"), "requisite")
        elif tag == "input" and a.get("type", "").lower() == "image":
            self._add(a.get("src"), "requisite", hint="image")
        elif tag == "meta" and a.get("name", "").lower() == "fragment":
            self.page.fragment_meta = a.get("content", "").strip() == "!"
        elif tag == "meta" and a.get("http-equiv", "").lower() == "refresh":
            match = _REFRESH.search(a.get("content", ""))
            if match:
                self._add(match.group(1), "page")
        if "style" in a:
            self._add_css(a["style"])
        if tag in _BACKGROUND_TAGS:
            self._add(a.get("background"), "requisite", hint="image")
        for name, value in a.items():
            if name.startswith("on") and value:
                self._add_handler(value)
        for name in _JS_URL_ATTRS:
            value = a.get(name, "").strip()
            if value[:11].lower() == "javascript:":
                self._add_handler(value[11:])
        lazy = "frame" if tag in ("iframe", "frame") else "image"
        for name in _LAZY_ATTRS:
            self._add(a.get(name), "requisite", hint=lazy)
        for url in parse_srcset(a.get("data-srcset", "")):
            self._add(url, "requisite", hint="image")
        background = a.get("data-bg", "")
        if "url(" in background:
            self._add_css(background)
        else:
            self._add(background, "requisite", hint="image")

    def handle_endtag(self, tag: str) -> None:
        if tag in _TEXT_SKIP and self._skip_depth:
            self._skip_depth -= 1
        if tag == self._media:
            self._media = None
        if tag == "script" and self._script is not None:
            self.page.scripts.append("".join(self._script))
            self._script = None
        if tag == "style" and self._in_style:
            self._in_style = False
            self._add_css("".join(self._style))
            self._style = []
        if tag == "title" and self._in_title:
            self._in_title = False
            self.page.title = " ".join("".join(self._title).split()) or None

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title.append(data)
            return
        if self._in_style:
            self._style.append(data)
            return
        if self._script is not None:
            self._script.append(data)
            return
        if self._skip_depth or self._text_len >= MAX_TEXT:
            return
        chunk = data.strip()
        if chunk:
            self._text.append(chunk)
            self._text_len += len(chunk) + 1

    def finish(self) -> ParsedPage:
        if self._title and self.page.title is None:
            self.page.title = " ".join("".join(self._title).split()) or None
        self.page.text = " ".join(" ".join(self._text).split())[:MAX_TEXT]
        return self.page


def _link_hint(rels: set[str], attrs: dict[str, str]) -> str | None:
    """Class of a requisite ``<link>`` by its ``rel`` and ``as`` (FR-CRW-18)."""
    if "stylesheet" in rels:
        return "stylesheet"
    if rels & _ICON_RELS:
        return "image"
    if "modulepreload" in rels:
        return "script"
    if rels & {"preload", "prefetch"}:
        return _PRELOAD_AS.get(attrs.get("as", "").lower())
    return None


def parse_html(
    text: str, base_url: str, encoding: str = "utf-8", *, routes: bool = False
) -> ParsedPage:
    """Links, title, language and text of a page.

    ``encoding`` is the encoding of the document: query strings of its links are
    percent-encoded in it (FR-CRW-03). ``routes``: a link such as ``#/about`` leads to a page
    too, which only a browser can open (ADR-0056).
    """
    extractor = _Extractor(base_url, encoding, routes)
    try:
        extractor.feed(text)
        extractor.close()
    except Exception:  # broken HTML still yields what was parsed
        pass
    return extractor.finish()


def join(base: str, link: str) -> str | None:
    """The address of a link; ``None`` for one that is not an address: ``http://[::1/x``.

    One such link must not cost the other links of its page.
    """
    try:
        url = urljoin(base, link)
        urlsplit(url)
    except ValueError:
        return None
    return url


def css_links(text: str) -> list[str]:
    found = [m.group(2).strip() for m in _CSS_URL.finditer(text)]
    found += [m.group(1).strip() for m in _CSS_IMPORT.finditer(text)]
    return [u for u in found if u and not u.lower().startswith(_SKIP_SCHEMES)]


def parse_css(text: str, base_url: str) -> list[str]:
    joined = (join(base_url, link) for link in css_links(text))
    return [url for url in joined if url is not None]


def js_urls(text: str, *, relative: bool = False) -> list[tuple[str, LinkKind]]:
    """URL-like string literals of JavaScript (FR-CRW-14).

    Only absolute URLs and root-relative paths with a known extension count: strings such
    as API routes or templates are left alone. The crawler keeps those inside the scope.

    ``relative`` is for code that runs in a known page, such as an event handler: there a
    path relative to the page counts too, when it has a known extension. A script file may
    be used by pages of any folder, so its relative paths say nothing.
    """
    text = text.replace("\\/", "/")
    matches = list(_JS_STRING.finditer(text))
    if relative:
        matches += list(_JS_RELATIVE.finditer(text))
        matches.sort(key=lambda match: match.start())
    found: list[tuple[str, LinkKind]] = []
    for match in matches:
        value = match.group(2)
        if any(mark in value for mark in _JS_TEMPLATE_MARKS):
            continue
        absolute = value.startswith(("http://", "https://", "//"))
        name = value.split("?", 1)[0].split("#", 1)[0].rsplit("/", 1)[-1]
        ext = name.rsplit(".", 1)[1].lower() if "." in name else ""
        if not absolute and ext not in _JS_PAGE_EXTS and ext not in _JS_REQUISITE_EXTS:
            continue
        found.append((value, "requisite" if ext in _JS_REQUISITE_EXTS else "page"))
    return found


def parse_srcset(value: str) -> list[str]:
    """The addresses of ``srcset``, split as in the HTML Living Standard.

    An address goes up to a space, so it may have commas: ``w_300,h_200/a.png 2x``. A comma
    ends it only when it comes last; after a space come the descriptors up to a comma.
    """
    urls = []
    at = 0
    while match := _SRCSET_URL.search(value, at):
        url, at = match.group(), match.end()
        if url.endswith(","):
            url = url.rstrip(",")
        elif descriptors := _SRCSET_DESCRIPTORS.match(value, at):
            at = descriptors.end()
        urls.append(url)
    return urls


def parse_sitemap(data: bytes) -> tuple[list[str], list[str]]:
    """``(page_urls, nested_sitemaps)`` from a sitemap or sitemap index, maybe in gzip.

    Of XML with an error, such as a bare ``&`` or a file cut short, every address that is
    whole counts. ``ValueError``: this is not a sitemap.
    """
    if data.startswith(b"\x1f\x8b"):
        try:
            data = zlib.decompressobj(wbits=31).decompress(data, MAX_SITEMAP_BYTES)
        except zlib.error as exc:
            raise ValueError(f"damaged gzip: {exc}") from None
    data = data[:MAX_SITEMAP_BYTES].lstrip()
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        text = decode(data, "utf-8")
        found = [unescape(_CDATA.sub(r"\1", loc)).strip() for loc in _LOC.findall(text)]
        if not found:
            raise ValueError(f"not a sitemap: {exc}") from None
        return ([], found) if _SITEMAP_INDEX.search(text) else (found, [])
    pages: list[str] = []
    sitemaps: list[str] = []
    for element in root.iter():
        if not element.tag.endswith("loc") or not element.text:
            continue
        parent_is_index = root.tag.endswith("sitemapindex")
        (sitemaps if parent_is_index else pages).append(element.text.strip())
    if not (pages or sitemaps or root.tag.endswith(("urlset", "sitemapindex"))):
        raise ValueError(f"not a sitemap: <{root.tag}>")
    return pages, sitemaps
