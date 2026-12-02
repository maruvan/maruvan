"""Pages with the same content under different URLs (FR-CRW-13), as grab-site's dupespotter.

The fingerprint of a page ignores what changes between copies of the same page: its own
URL, comments, scripts and styles, hidden form fields (CSRF tokens), long hexadecimal
strings and all numbers (dates, counters, session ids). A calendar that shows the same
empty month under endless URLs gets one fingerprint.
"""

from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit

_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_CODE = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>", re.DOTALL | re.IGNORECASE)
_HIDDEN = re.compile(r"<input\b[^>]*\btype\s*=\s*['\"]?hidden\b[^>]*>", re.IGNORECASE)
_HEX = re.compile(r"\b[0-9a-fA-F]{16,}\b")
_DIGITS = re.compile(r"[0-9]+")
_SPACE = re.compile(r"\s+")
# directory listings differ only in names and numbers: never treat them as copies
_LISTING = re.compile(r"<title>\s*Index of /|<h1>\s*Index of /", re.IGNORECASE)


def fingerprint(html: str, url: str) -> str | None:
    """Hash of the normalized page; ``None`` for a directory listing."""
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
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()
