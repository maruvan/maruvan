"""Filters of crawled URLs by type: ``skip_types`` and ``accept_types`` (FR-CRW-07).

A rule is a category (``video``, ``audio``, ``archive``, ``disk_image``, ``executable``),
a MIME type with an optional wildcard (``image/*``) or an extension (``.pdf``). The URL
extension decides before the request, ``Content-Type`` before the body is read. HTML
pages always pass: without them the crawl cannot go on.
"""

from __future__ import annotations

import fnmatch
import mimetypes
import posixpath
from urllib.parse import unquote, urlsplit

HTML_TYPES = ("text/html", "application/xhtml+xml")

CATEGORIES: dict[str, tuple[tuple[str, ...], frozenset[str]]] = {
    "video": (
        ("video/*", "application/x-mpegurl", "application/vnd.apple.mpegurl"),
        frozenset({"mp4", "m4v", "mkv", "webm", "avi", "mov", "wmv", "flv", "mpg", "mpeg", "3gp"}),
    ),
    "audio": (
        ("audio/*",),
        frozenset({"mp3", "ogg", "oga", "opus", "flac", "wav", "m4a", "aac", "wma"}),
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


def _matches_url(rule: str, ext: str) -> bool:
    if not ext:
        return False
    if rule in CATEGORIES:
        return ext in CATEGORIES[rule][1]
    if rule.startswith("."):
        return ext == rule[1:].lower()
    guessed = mimetypes.types_map.get("." + ext)
    return guessed is not None and fnmatch.fnmatch(guessed, rule.lower())


def _matches_mime(rule: str, mime: str) -> bool:
    if not mime:
        return False
    if rule in CATEGORIES:
        return any(fnmatch.fnmatch(mime, pattern) for pattern in CATEGORIES[rule][0])
    if rule.startswith("."):
        guessed = mimetypes.types_map.get(rule.lower())
        return guessed == mime
    return fnmatch.fnmatch(mime, rule.lower())


class TypeFilter:
    def __init__(self, skip: list[str], accept: list[str]) -> None:
        self.skip = [check_rule(r) for r in skip]
        self.accept = [check_rule(r) for r in accept]

    def by_url(self, url: str) -> str | None:
        """Reason to skip ``url`` without a request, judged by its extension."""
        ext = extension(url)
        for rule in self.skip:
            if _matches_url(rule, ext):
                return f"skip_type:{rule}"
        if self.accept and ext:
            guessed = mimetypes.types_map.get("." + ext)
            accepted = any(_matches_url(rule, ext) for rule in self.accept)
            if guessed and guessed not in HTML_TYPES and not accepted:
                return "accept_types"
        return None

    def by_mime(self, mime: str) -> str | None:
        """Reason to skip a response by its ``Content-Type``, before the body is read."""
        if mime in HTML_TYPES:
            return None
        for rule in self.skip:
            if _matches_mime(rule, mime):
                return f"skip_type:{rule}"
        if self.accept and not any(_matches_mime(rule, mime) for rule in self.accept):
            return "accept_types"
        return None
