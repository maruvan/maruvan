"""Which system made a page, by the signs in the profiles.

A link to another site is no sign, and neither is a picture from one: of ``file`` only scripts,
styles and pictures of the site itself count. One page is enough, no request is made.

- ``host``: the host of the page;
- ``header``: a header of the answer as ``name: value``;
- ``cookie``: the name of a cookie that the answer sets;
- ``generator``: ``<meta name="generator">``;
- ``script``: the whole address of a script or a style, at any host;
- ``file``: the path of a script, a style or a picture of the site;
- ``html``: the text of the page.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from .profile import Profile, available, load

WEIGHTS: Mapping[str, int] = {
    **dict.fromkeys(("host", "header", "cookie", "generator"), 3),
    **dict.fromkeys(("script", "file", "html"), 2),
}
"""What the system says of itself counts more than what its pages look like."""
READ = 1_000_000
"""Characters of a page that are looked at."""
SHOWN = 120


@dataclass(frozen=True)
class Found:
    profile: Profile
    evidence: tuple[str, ...]


class _Head(HTMLParser):
    """The generators of a page, and the addresses of its scripts, styles and pictures."""

    def __init__(self, url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base = url
        self.generators: list[str] = []
        self.scripts: list[str] = []
        self.pictures: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "meta" and values.get("name", "").lower() == "generator":
            self.generators.append(values.get("content", ""))
        elif tag == "base" and values.get("href"):
            self.base = self._whole(values["href"]) or self.base
        elif tag in ("script", "img") and (address := self._whole(values.get("src", ""))):
            (self.scripts if tag == "script" else self.pictures).append(address)
        elif tag == "link" and {"stylesheet", "preload", "icon"} & set(
            values.get("rel", "").lower().split()
        ):
            self.scripts += filter(None, [self._whole(values.get("href", ""))])

    def _whole(self, address: str) -> str | None:
        with suppress(ValueError):
            return urljoin(self.base, address.strip()) if address.strip() else None
        return None


def _host(url: str) -> str:
    with suppress(ValueError):
        return (urlsplit(url).hostname or "").lower().removeprefix("www.")
    return ""


def _path(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}" if parts.query else parts.path


def recognize(url: str, headers: Iterable[tuple[str, str]], text: str) -> Found | None:
    """The system of a page with the strongest signs; of equal ones the first by id."""
    text = text[:READ]
    head = _Head(url)
    with suppress(Exception):  # a broken page still gives what was read before
        head.feed(text)
        head.close()
    headers = list(headers)
    own = _host(url)
    texts: dict[str, list[str]] = {
        "host": [own],
        "header": [f"{name}: {value}" for name, value in headers],
        "cookie": [
            one.split("=", 1)[0].strip()
            for name, value in headers
            if name.lower() == "set-cookie"
            for one in [value]
        ],
        "generator": head.generators,
        "script": head.scripts,
        "file": [_path(one) for one in (*head.scripts, *head.pictures) if _host(one) == own],
        "html": [text],
    }
    best: tuple[int, Found] | None = None
    for name in available():
        profile, weight, evidence = load(name), 0, []
        for kind, patterns in profile.signs.items():
            found = next(
                (match for one in patterns for part in texts[kind] if (match := one.search(part))),
                None,
            )
            if found is not None:
                weight += WEIGHTS[kind]
                short = kind in ("header", "cookie", "html")  # the rest of a header may be long
                shown = found.group(0) if short else found.string
                evidence.append(f"{kind}: {' '.join(shown.split())[:SHOWN]}")
        if weight and (best is None or weight > best[0]):
            best = weight, Found(profile, tuple(evidence))
    return best[1] if best else None


__all__ = ["Found", "recognize"]
