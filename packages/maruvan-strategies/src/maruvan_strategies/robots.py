"""robots.txt as RFC 9309 describes it: what a site asks Maruvan not to open (FR-NET-06, ADR-0006).

``urllib.robotparser`` of Python 3.12 takes ``*`` and ``$`` for letters of a path, and the first
rule that fits for the right one, so it opens pages that a site closes with ``/*/tree/``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import quote

from maruvan_core.encoding import decode

ROBOTS_AGENT = "Maruvan"

_AGENT = re.compile(r"\*(?=\s|$)|[A-Za-z_-]+")
_DELAY = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_ORIGIN = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/?#]*")
_SAME = r"A-Za-z0-9._~/:@!'()+,;\[\]\-"
"""Characters that mean the same with and without a percent escape."""
_ESCAPED = re.compile(rf"%([0-9A-Fa-f]{{2}})|[^{_SAME}?=&]")
_PLAIN = re.compile(rf"[{_SAME}]")


def _one_form(text: str) -> str:
    """A path or a part of a pattern in the one form that both are compared in.

    An escape that is not needed is taken off, and what is not ASCII gets one. ``?``, ``=`` and
    ``&`` divide a query, so they are not the same as their escapes. The form does not depend on
    the place in the address: after a ``*`` nobody knows whether the path or the query goes on.
    """

    def form(match: re.Match[str]) -> str:
        if match[1] is None:
            return quote(match[0], safe="", errors="replace")
        char = chr(int(match[1], 16))
        return char if _PLAIN.fullmatch(char) else match[0].upper()

    return _ESCAPED.sub(form, text)


class _Rule:
    """A line ``Allow`` or ``Disallow``: ``*`` is any text, ``$`` at the end is the end."""

    __slots__ = ("allow", "ends", "first", "last", "length", "middle")

    def __init__(self, pattern: str, allow: bool) -> None:
        self.allow = allow
        self.ends = pattern.endswith("$")
        parts = [_one_form(part) for part in pattern.removesuffix("$").split("*")]
        # as Google counts, whose rules the owners of sites know and test with
        self.length = len("*".join(parts)) + self.ends
        self.first = parts.pop(0)
        self.last = parts.pop() if parts else None
        self.middle = [part for part in parts if part]

    def matches(self, path: str) -> bool:
        """Every part is looked for once, after the one before it: many stars cost no more
        than the length of the path, and the first place that fits is always good enough."""
        if self.last is None:
            return path == self.first if self.ends else path.startswith(self.first)
        if not path.startswith(self.first):
            return False
        at = len(self.first)
        for part in self.middle:
            found = path.find(part, at)
            if found < 0:
                return False
            at = found + len(part)
        if self.ends:
            return path.endswith(self.last) and len(path) - len(self.last) >= at
        return path.find(self.last, at) >= 0


@dataclass
class _Group:
    rules: list[_Rule] = field(default_factory=list)
    crawl_delay: float = 0.0


@dataclass(frozen=True)
class RobotsRules:
    """What one robots.txt says to Maruvan."""

    rules: tuple[_Rule, ...] = ()
    """In the order in which they decide: the first one that matches counts."""
    crawl_delay: float = 0.0
    """Seconds between two requests that the site asks for; 0 when it does not."""
    sitemaps: tuple[str, ...] = ()

    def allows(self, url: str) -> bool:
        """Whether an address of the site may be opened; what no rule names may be."""
        if not self.rules:
            return True
        path = _one_form(_ORIGIN.sub("", url.partition("#")[0], count=1))
        if not path.startswith("/"):
            path = f"/{path}"
        return next((rule.allow for rule in self.rules if rule.matches(path)), True)


CLOSED = RobotsRules((_Rule("/", allow=False),))
"""For a site that refuses its robots.txt itself: nothing may be opened."""
_ITSELF = _Rule("/robots.txt$", allow=True)


def parse_robots(body: bytes) -> RobotsRules:
    """The rules of a robots.txt for Maruvan: of all groups that name it, else of all for ``*``.

    The longest rule that matches decides, and ``Allow`` before a ``Disallow`` of the same
    length. A blank line does not end a group. ``Crawl-delay`` is not in the RFC, but it belongs
    to the agents above it, so an agent named after it begins another group.
    """
    groups: dict[str, _Group] = {}
    sitemaps: list[str] = []
    named: list[_Group] = []
    naming = False  # the line before named an agent: the next one joins the same group
    for line in re.split(r"[\r\n]+", decode(body, "utf-8")):
        key, _, value = line.partition("#")[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if not naming:
                named = []
            naming = True
            agent = _AGENT.match(value)
            named.append(groups.setdefault(agent[0].lower() if agent else "", _Group()))
        elif key in ("allow", "disallow"):
            naming = False
            if value:  # an empty one closes nothing and opens nothing
                rule = _Rule(value, key == "allow")
                for group in named:
                    group.rules.append(rule)
        elif key in ("crawl-delay", "request-rate"):
            naming = False
            if key == "crawl-delay" and _DELAY.fullmatch(value):
                for group in named:
                    group.crawl_delay = max(group.crawl_delay, float(value))
        elif key == "sitemap" and value:
            sitemaps.append(value)
    ours = groups.get(ROBOTS_AGENT.lower()) or groups.get("*") or _Group()
    rules = sorted(ours.rules, key=lambda rule: (-rule.length, not rule.allow))
    return RobotsRules(
        (_ITSELF, *rules) if rules else (), ours.crawl_delay, tuple(dict.fromkeys(sitemaps))
    )


def read_robots(status: int, body: bytes) -> RobotsRules | None:
    """The rules of the answer to a request for robots.txt; ``None`` when the site has none."""
    if status == 200:
        return parse_robots(body)
    return CLOSED if status in (401, 403) else None
