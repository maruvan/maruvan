"""Pages with the same content under different URLs (FR-CRW-13), as grab-site's dupespotter.

The fingerprint of a page ignores what changes between copies of the same page: its own
URL, comments, scripts and styles, hidden form fields (CSRF tokens), long hexadecimal
strings and all numbers of its text (dates, counters, session ids). A calendar that shows
the same empty month under endless URLs gets one fingerprint.

The numbers in its links count, or the pages of a gallery would be copies of each other:
they differ only in ``/photo/101`` and ``/photo/111``. A link to a neighbour does not
count: the address of the page itself with numbers a little away, as the next day of a
calendar has.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from urllib.parse import SplitResult, unquote, urlsplit

_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_CODE = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>", re.DOTALL | re.IGNORECASE)
_HIDDEN = re.compile(r"<input\b[^>]*\btype\s*=\s*['\"]?hidden\b[^>]*>", re.IGNORECASE)
_HEX = re.compile(r"\b[0-9a-fA-F]{16,}\b")
_DIGITS = re.compile(r"[0-9]+")
_TIME = re.compile(r"\b1[0-9]{9}(?:[0-9]{3})?\b")  # seconds or milliseconds since 1970
_SPACE = re.compile(r"\s+")
NEIGHBOUR = 31  # the days of a month: a calendar links to each of them
# directory listings differ only in names and numbers: never treat them as copies
_LISTING = re.compile(r"<title>\s*Index of /|<h1>\s*Index of /", re.IGNORECASE)


def fingerprint(html: str, url: str, links: Iterable[str] = ()) -> str | None:
    """Hash of the normalized page and of its ``links``; ``None`` for a directory listing."""
    if _LISTING.search(html[:4000]):
        return None
    text = _COMMENT.sub("", html)
    text = _CODE.sub("", text)
    text = _HIDDEN.sub("", text)
    parts = urlsplit(url)
    local = parts.path + (f"?{parts.query}" if parts.query else "")
    for own in sorted(
        {url, local, url.replace("&", "&amp;"), local.replace("&", "&amp;")}, key=len
    )[::-1]:
        if len(own) > 1:
            text = text.replace(own, "")
    text = _HEX.sub("x", text)
    text = _DIGITS.sub("0", text)
    text = _SPACE.sub(" ", text).strip()
    text = "\n".join([text, *sorted(_numbered(parts, links))])
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()


def _numbered(page: SplitResult, links: Iterable[str]) -> set[str]:
    """The links whose numbers tell this page from others: the text has lost them."""
    own = _address(page)
    shape = _DIGITS.sub("0", own)
    found: set[str] = set()
    for link in links:
        if not _DIGITS.search(link):
            continue
        parts = urlsplit(link)
        if parts.netloc != page.netloc:
            # the query of another site is for its counters and "share" buttons
            found.add(parts.netloc + unquote(parts.path, "latin-1"))
            continue
        address = _address(parts)
        if _DIGITS.sub("0", address) == shape and _near(address, own):
            continue
        path, _, query = address.partition("?")
        found.add(f"{path}?{_TIME.sub('0', _HEX.sub('x', query))}")
    return found


def _address(parts: SplitResult) -> str:
    # any encoding of the escapes will do that keeps different bytes apart
    return unquote(f"{parts.path}?{parts.query}", "latin-1")


def _near(address: str, own: str) -> bool:
    """The numbers of two addresses of the same shape are close to each other."""
    return all(
        a == b or (max(len(a), len(b)) <= 18 and abs(int(a) - int(b)) <= NEIGHBOUR)
        for a, b in zip(_DIGITS.findall(address), _DIGITS.findall(own), strict=True)
    )
