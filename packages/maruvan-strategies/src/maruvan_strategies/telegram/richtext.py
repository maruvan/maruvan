"""Telegram message text with formatting entities as sanitized HTML (FR-ENT-04).

Entity offsets count UTF-16 code units, as in the Telegram API. Entities nest; when two
overlap, the inner one is closed and opened again so that the tags stay balanced. The
result goes through the white-list sanitizer of the web preview, so both Telegram
strategies show messages the same way in the HTML view.
"""

from __future__ import annotations

import html
import itertools

from ..htmltree import parse, sanitize
from .client import PUBLIC_ORIGIN, TextEntity

_TAGS = {
    "bold": "b",
    "italic": "i",
    "underline": "u",
    "strike": "s",
    "code": "code",
    "pre": "pre",
    "blockquote": "blockquote",
}
_LINKS = frozenset({"url", "text_url", "email", "mention"})


def _href(entity: TextEntity, text: str) -> str | None:
    if entity.type == "text_url":
        return entity.url
    if entity.type == "url":
        return text if "://" in text else f"https://{text}"
    if entity.type == "email":
        return f"mailto:{text}"
    if entity.type == "mention":
        return f"{PUBLIC_ORIGIN}/{text.removeprefix('@')}"
    return None


def _open(entity: TextEntity, text: str) -> str:
    if entity.type in _LINKS:
        href = _href(entity, text)
        return f'<a href="{html.escape(href or "")}">'
    return f"<{_TAGS[entity.type]}>"


def _close(entity: TextEntity) -> str:
    return "</a>" if entity.type in _LINKS else f"</{_TAGS[entity.type]}>"


def to_html(text: str, entities: list[TextEntity]) -> str:
    """Safe HTML of a message: formatting and links kept, line breaks as ``<br>``."""
    if not text:
        return ""
    units = text.encode("utf-16-le")
    size = len(units) // 2

    def piece(start: int, end: int) -> str:
        return units[start * 2 : end * 2].decode("utf-16-le", errors="replace")

    shown = [
        e
        for e in entities
        if (e.type in _TAGS or e.type in _LINKS) and e.length > 0 and 0 <= e.offset < size
    ]
    shown.sort(key=lambda e: (e.offset, -e.length))
    edges = {0, size, *(e.offset for e in shown), *(e.offset + e.length for e in shown)}
    boundaries = sorted(edge for edge in edges if edge <= size)
    out: list[str] = []
    stack: list[TextEntity] = []
    for start, end in itertools.pairwise(boundaries):
        ending = [e for e in stack if e.offset + e.length <= start]
        if ending:
            # close down to the deepest ending entity, then reopen the ones still running
            depth = min(stack.index(e) for e in ending)
            reopen = [e for e in stack[depth:] if e not in ending]
            for e in reversed(stack[depth:]):
                out.append(_close(e))
            del stack[depth:]
            for e in reopen:
                out.append(_open(e, piece(e.offset, e.offset + e.length)))
                stack.append(e)
        for e in shown:
            if e.offset == start:
                out.append(_open(e, piece(e.offset, min(size, e.offset + e.length))))
                stack.append(e)
        out.append(html.escape(piece(start, end), quote=False).replace("\n", "<br>"))
    for e in reversed(stack):
        out.append(_close(e))
    return sanitize(parse("".join(out)))


__all__ = ["to_html"]
