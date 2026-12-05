"""Filters of crawled URLs by type (FR-CRW-07) and classes of queued URLs (FR-CRW-18).

A rule is a category (``video``, ``audio``, ``archive``, ``disk_image``, ``executable``,
``document``, ``image``, ``stylesheet``, ``font``, ``script``), a MIME type with an optional
wildcard (``image/*``) or an extension (``.pdf``). Categories do not overlap: an extension
or a MIME type belongs to one category at most. The URL extension decides before the
request, or, for a URL without one, the class that the tag linking to it gives
(``<img>`` is ``image``); ``Content-Type`` decides before the body is read. HTML pages
always pass: without them the crawl cannot go on.

The class of a URL is its category, or ``page``, ``frame`` or ``other``; ``priority``
orders the crawl queue by class (ADR-0027).
"""

from __future__ import annotations

import fnmatch
import mimetypes
import posixpath
from urllib.parse import unquote, urlsplit

HTML_TYPES = ("text/html", "application/xhtml+xml")
GENERIC_TYPES = frozenset(
    {
        "application/octet-stream",
        "binary/octet-stream",
        "application/download",
        "application/x-download",
        "application/force-download",
        "application/unknown",
    }
)
"""Types that say nothing about the body: such a response is judged by its URL."""

# MIME patterns and extensions of each category, in the order they are tried: a type of
# two patterns (DjVu is image/vnd.djvu) gets the first category
CATEGORIES: dict[str, tuple[tuple[str, ...], frozenset[str]]] = {
    "document": (
        (
            "application/pdf",
            "application/msword",
            "application/vnd.openxmlformats-officedocument.*",
            "application/vnd.oasis.opendocument.*",
            "application/vnd.ms-excel*",
            "application/vnd.ms-powerpoint*",
            "application/rtf",
            "text/rtf",
            "text/plain",
            "text/markdown",
            "text/csv",
            "text/tab-separated-values",
            "application/epub+zip",
            "application/x-fictionbook+xml",
            "image/vnd.djvu",
            "image/x-djvu",
            "application/json",
            "application/geo+json",
            "application/xml",
            "text/xml",
            "application/rss+xml",
            "application/atom+xml",
            "application/vnd.google-earth.kml+xml",
        ),
        frozenset(
            {
                "pdf",
                "doc",
                "docx",
                "odt",
                "rtf",
                "txt",
                "md",
                "csv",
                "tsv",
                "xls",
                "xlsx",
                "ods",
                "ppt",
                "pptx",
                "odp",
                "epub",
                "fb2",
                "djvu",
                "djv",
                "json",
                "geojson",
                "xml",
                "rss",
                "kml",
            }
        ),
    ),
    "archive": (
        (
            "application/zip",
            "application/x-zip-compressed",
            "application/vnd.rar",
            "application/x-rar-compressed",
            "application/x-7z-compressed",
            "application/x-tar",
            "application/gzip",
            "application/x-gzip",
            "application/x-bzip2",
            "application/x-xz",
            "application/zstd",
        ),
        frozenset({"zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "zst"}),
    ),
    "disk_image": (
        (
            "application/x-iso9660-image",
            "application/x-cd-image",
            "application/x-apple-diskimage",
            "application/x-raw-disk-image",
        ),
        frozenset({"iso", "img", "dmg", "vhd", "vhdx", "vmdk", "qcow2"}),
    ),
    "executable": (
        (
            "application/x-msdownload",
            "application/x-msdos-program",
            "application/x-dosexec",
            "application/vnd.microsoft.portable-executable",
            "application/vnd.android.package-archive",
            "application/x-executable",
            "application/x-debian-package",
            "application/x-rpm",
        ),
        frozenset({"exe", "msi", "apk", "deb", "rpm"}),
    ),
    "video": (
        ("video/*", "application/x-mpegurl", "application/vnd.apple.mpegurl"),
        frozenset({"mp4", "m4v", "mkv", "webm", "avi", "mov", "wmv", "flv", "mpg", "mpeg", "3gp"}),
    ),
    "audio": (
        ("audio/*",),
        frozenset({"mp3", "ogg", "oga", "opus", "flac", "wav", "m4a", "aac", "wma"}),
    ),
    "image": (
        ("image/*",),
        frozenset(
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
                "tif",
                "tiff",
                "heic",
            }
        ),
    ),
    "stylesheet": (("text/css",), frozenset({"css"})),
    "font": (
        (
            "font/*",
            "application/font-woff",
            "application/font-woff2",
            "application/x-font-woff",
            "application/x-font-ttf",
            "application/x-font-otf",
            "application/font-sfnt",
            "application/vnd.ms-fontobject",
        ),
        frozenset({"woff", "woff2", "ttf", "otf", "eot"}),
    ),
    "script": (
        (
            "application/javascript",
            "text/javascript",
            "application/x-javascript",
            "application/ecmascript",
            "text/ecmascript",
            "application/wasm",
        ),
        frozenset({"js", "mjs", "wasm"}),
    ),
}

PAGE = "page"
FRAME = "frame"
OTHER = "other"
URL_CLASSES: tuple[str, ...] = (PAGE, FRAME, *CATEGORIES, OTHER)
"""Classes of queued URLs (FR-CRW-18): ``page``, ``frame``, the categories and ``other``."""

# types the standard table lacks on some systems
_EXTRA_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "odt": "application/vnd.oasis.opendocument.text",
    "ods": "application/vnd.oasis.opendocument.spreadsheet",
    "odp": "application/vnd.oasis.opendocument.presentation",
    "epub": "application/epub+zip",
    "fb2": "application/x-fictionbook+xml",
    "djvu": "image/vnd.djvu",
    "djv": "image/vnd.djvu",
    "geojson": "application/geo+json",
    "kml": "application/vnd.google-earth.kml+xml",
    "rss": "application/rss+xml",
    "woff": "font/woff",
    "woff2": "font/woff2",
    "ttf": "font/ttf",
    "otf": "font/otf",
    "eot": "application/vnd.ms-fontobject",
    "mjs": "text/javascript",
    "wasm": "application/wasm",
}


def check_rule(rule: str) -> str:
    """The rule itself, or ``ValueError`` if it is neither a category, a MIME type nor an
    extension."""
    if rule in CATEGORIES or "/" in rule or (rule.startswith(".") and len(rule) > 1):
        return rule
    raise ValueError(
        f"unknown type {rule!r}: use a category ({', '.join(CATEGORIES)}), "
        "a MIME type such as image/* or an extension such as .pdf"
    )


def extension(url: str) -> str:
    name = posixpath.basename(unquote(urlsplit(url).path))
    return name.rsplit(".", 1)[1].lower() if "." in name else ""


def guess_type(ext: str) -> str | None:
    """MIME type of an extension without the dot, if known."""
    if not ext:
        return None
    return mimetypes.types_map.get("." + ext) or _EXTRA_TYPES.get(ext)


def category_of_ext(ext: str) -> str | None:
    for name, (_, exts) in CATEGORIES.items():
        if ext in exts:
            return name
    return None


def category_of_mime(mime: str) -> str | None:
    mime = mime.lower()
    for name, (patterns, _) in CATEGORIES.items():
        if any(fnmatch.fnmatch(mime, pattern) for pattern in patterns):
            return name
    return None


def url_class(url: str, kind: str, hint: str | None = None) -> str:
    """Class of a queued URL (FR-CRW-18): the category of its extension, else ``hint``
    (the class the linking tag gives), else ``page`` for a link and ``other`` for a
    requisite."""
    category = category_of_ext(extension(url))
    if category:
        return category
    if hint:
        return hint
    return PAGE if kind == "page" else OTHER


def _matches_url(rule: str, ext: str) -> bool:
    if not ext:
        return False
    if rule in CATEGORIES:
        return category_of_ext(ext) == rule
    if rule.startswith("."):
        return ext == rule[1:].lower()
    guessed = guess_type(ext)
    return guessed is not None and fnmatch.fnmatch(guessed, rule.lower())


def _matches_mime(rule: str, mime: str) -> bool:
    if not mime:
        return False
    if rule in CATEGORIES:
        return category_of_mime(mime) == rule
    if rule.startswith("."):
        return guess_type(rule[1:].lower()) == mime
    return fnmatch.fnmatch(mime, rule.lower())


def _covers(rule: str, category: str) -> bool:
    """``rule`` matches every type of ``category``: ``image`` or ``image/*`` for images."""
    if rule in CATEGORIES:
        return rule == category
    if rule.startswith("."):
        return False
    return all(fnmatch.fnmatch(pattern, rule.lower()) for pattern in CATEGORIES[category][0])


def _may_cover(rule: str, category: str) -> bool:
    """``rule`` may match some type of ``category``: the type then waits for its response."""
    if rule in CATEGORIES:
        return rule == category
    if rule.startswith("."):
        return category_of_ext(rule[1:].lower()) == category
    rule = rule.lower()
    if category_of_mime(rule.replace("*", "x")) == category:
        return True
    patterns = CATEGORIES[category][0]
    return any(fnmatch.fnmatch(p, rule) or fnmatch.fnmatch(rule, p) for p in patterns)


class TypeFilter:
    def __init__(self, skip: list[str], accept: list[str]) -> None:
        self.skip = [check_rule(r) for r in skip]
        self.accept = [check_rule(r) for r in accept]

    def by_url(self, url: str, cls: str | None = None) -> str | None:
        """Reason to skip ``url`` without a request, judged by its extension or, without
        a known one, by its class ``cls`` (FR-CRW-18)."""
        ext = extension(url)
        category = category_of_ext(ext) or (cls if cls in CATEGORIES else None)
        for rule in self.skip:
            if _matches_url(rule, ext) or (category and _covers(rule, category)):
                return f"skip_type:{rule}"
        if not self.accept:
            return None
        if ext and any(_matches_url(rule, ext) for rule in self.accept):
            return None
        guessed = guess_type(ext)
        if guessed in HTML_TYPES:
            return None
        if category:
            if not any(_may_cover(rule, category) for rule in self.accept):
                return "accept_types"
        elif guessed:
            return "accept_types"
        return None

    def by_mime(self, mime: str, url: str | None = None) -> str | None:
        """Reason to skip a response by its ``Content-Type``, before the body is read.

        A generic type such as ``application/octet-stream`` is judged by the extension of
        ``url`` when it has a known one.
        """
        if mime in HTML_TYPES:
            return None
        if url is not None and mime in GENERIC_TYPES:
            ext = extension(url)
            if guess_type(ext) or category_of_ext(ext):
                return self.by_url(url)
        for rule in self.skip:
            if _matches_mime(rule, mime):
                return f"skip_type:{rule}"
        if self.accept and not any(_matches_mime(rule, mime) for rule in self.accept):
            return "accept_types"
        return None
