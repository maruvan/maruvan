"""Attributes of a tag with their character references read as browsers read them.

``&section=2`` in a link is a parameter of its query. ``HTMLParser`` of Python 3.12 takes
the start of it for ``&sect`` and gives ``§ion=2``; later versions follow the HTML Living
Standard: in an attribute a reference without ``;`` counts only when no letter, digit or
``=`` comes after it.
"""

from __future__ import annotations

import re
from html.entities import html5
from html.parser import HTMLParser

Attributes = list[tuple[str, str | None]]
_REFERENCE = re.compile(r"&([A-Za-z][A-Za-z0-9]*)([=;]?)")


class _Tag(HTMLParser):
    found: Attributes | None = None

    def handle_starttag(self, tag: str, attrs: Attributes) -> None:
        self.found = attrs


def _spelled_out(match: re.Match[str]) -> str:
    name, after = match.groups()
    if after != "=" and name + after in html5:
        return match.group()  # a reference: &amp; or &copy at the end of a word
    return f"&amp;{name}{after}"


def attributes(parser: HTMLParser, attrs: Attributes) -> Attributes:
    """``attrs`` of the start tag that ``parser`` handles now, read again when needed."""
    raw = parser.get_starttag_text() or ""
    if "&" not in raw:
        return attrs
    spelled = _REFERENCE.sub(_spelled_out, raw)
    if spelled == raw:
        return attrs
    tag = _Tag()
    tag.feed(spelled)
    return attrs if tag.found is None else tag.found
