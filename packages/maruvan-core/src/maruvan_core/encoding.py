"""Character encodings of crawled documents and URLs found in them (FR-CRW-03).

HTML follows the encoding sniffing order of the HTML Living Standard: byte order mark,
``charset`` of the ``Content-Type`` header, ``<meta>`` in the first 1024 bytes, a guess.
URLs follow the WHATWG URL Standard: the path is percent-encoded as UTF-8, the query in
the encoding of the document, as a browser sends it.
"""

from __future__ import annotations

import codecs
import re
from itertools import pairwise
from urllib.parse import urlsplit, urlunsplit

PRESCAN_BYTES = 1024
GUESS_BYTES = 65_536
_BOMS = (
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_BE, "utf-16"),
    (codecs.BOM_UTF16_LE, "utf-16"),
)
_META = re.compile(rb"""<meta\b[^>]*?charset\s*=\s*["']?\s*([A-Za-z0-9_:.+-]+)""", re.IGNORECASE)
_CSS_CHARSET = re.compile(rb'@charset "([A-Za-z0-9_:.+-]+)";')
# WHATWG Encoding Standard labels that Python spells differently or decodes differently
_ALIASES = {
    "ascii": "cp1252",
    "us-ascii": "cp1252",
    "iso-8859-1": "cp1252",
    "iso8859-1": "cp1252",
    "iso_8859-1": "cp1252",
    "latin1": "cp1252",
    "l1": "cp1252",
    "x-cp1251": "cp1251",
    "x-user-defined": "cp1252",
    "unicode-1-1-utf-8": "utf-8",
    "x-unicode20utf8": "utf-8",
}
# the most frequent lowercase letters of Russian text
_RUSSIAN = frozenset("оеаинтсрвлкмдпуяыьгзбчйхжшюцщэфъё")


def normalize(label: str | None) -> str | None:
    """Python codec name for an encoding label, or ``None`` if it is unknown."""
    if not label:
        return None
    name = label.strip().strip("\"'").lower()
    name = _ALIASES.get(name, name)
    try:
        return codecs.lookup(name).name
    except LookupError:
        return None


def header_charset(content_type: str | None) -> str | None:
    for param in (content_type or "").split(";")[1:]:
        key, _, value = param.partition("=")
        if key.strip().lower() == "charset":
            return normalize(value)
    return None


def _bom(data: bytes) -> str | None:
    for bom, name in _BOMS:
        if data.startswith(bom):
            return name
    return None


def guess(data: bytes) -> str:
    """UTF-8 if the bytes decode as UTF-8, else a Cyrillic or Western single-byte encoding."""
    sample = data[:GUESS_BYTES]
    try:
        sample.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError as exc:
        if exc.start >= len(sample) - 3 and exc.reason == "unexpected end of data":
            return "utf-8"  # a multibyte character cut at the end of the sample
    high = sum(1 for byte in sample if byte >= 0x80)
    runs = sum(1 for a, b in pairwise(sample) if a >= 0x80 and b >= 0x80)
    if runs * 2 < high:
        # isolated non-ASCII letters between ASCII ones: accents of a Latin script
        return "cp1252"
    scores = {
        name: sum(1 for char in sample.decode(name, errors="replace") if char in _RUSSIAN)
        for name in ("cp1251", "koi8_r")
    }
    best = max(scores, key=lambda name: scores[name])
    return best if scores[best] else "cp1252"


def text_encoding(data: bytes) -> str:
    """Encoding of a plain text, which says nothing about it itself."""
    return _bom(data) or guess(data)


def html_encoding(data: bytes, content_type: str | None, override: str | None = None) -> str:
    """Encoding of an HTML document; ``override`` is the ``remote_encoding`` option."""
    if override and (forced := normalize(override)):
        return forced
    found = _bom(data) or header_charset(content_type)
    if found:
        return found
    match = _META.search(data[:PRESCAN_BYTES])
    meta = normalize(match.group(1).decode("ascii")) if match else None
    if meta:
        # a document that declares UTF-16 in ASCII bytes is not UTF-16
        return "utf-8" if meta.startswith("utf-16") else meta
    return guess(data)


def css_encoding(data: bytes, content_type: str | None) -> str:
    """Encoding of a style sheet: byte order mark, header, ``@charset``, UTF-8."""
    found = _bom(data) or header_charset(content_type)
    if found:
        return found
    match = _CSS_CHARSET.match(data)
    declared = normalize(match.group(1).decode("ascii")) if match else None
    if declared and not declared.startswith("utf-16"):
        return declared
    return "utf-8"


def decode(data: bytes, encoding: str) -> str:
    return data.decode(encoding, errors="replace").lstrip("﻿")


def _quote(text: str, encoding: str) -> str:
    out: list[str] = []
    for char in text:
        if " " < char < "\x7f" and char not in '"<>':
            out.append(char)
            continue
        try:
            data = char.encode(encoding)
        except UnicodeEncodeError:
            # the URL Standard turns a character the encoding lacks into "&#NNNN;"
            out.append(f"%26%23{ord(char)}%3B")
            continue
        out.append("".join(f"%{byte:02X}" for byte in data))
    return "".join(out)


def encode_url(url: str, encoding: str = "utf-8") -> str:
    """Percent-encode spaces, controls and non-ASCII characters of ``url`` like a browser.

    The path is encoded as UTF-8 and the query in ``encoding``, the encoding of the
    document the URL comes from. Existing percent escapes are kept.
    """
    if url.isascii() and all(" " < char < "\x7f" and char not in '"<>' for char in url):
        return url
    parts = urlsplit(url)
    query_encoding = "utf-8" if encoding.startswith("utf-16") else encoding
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            _quote(parts.path, "utf-8"),
            _quote(parts.query, query_encoding),
            _quote(parts.fragment, "utf-8"),
        )
    )
