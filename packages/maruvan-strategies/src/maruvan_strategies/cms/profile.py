"""The files of the crawl profiles."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cache
from importlib.metadata import entry_points
from importlib.resources import files
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from maruvan_core.errors import UsageError
from maruvan_core.plugin_api import CRAWL_PROFILE_ENTRY_POINT_GROUP

from ..ignoresets import SEED_HOST, IgnoreSet, is_file
from ..ignoresets import available as available_sets
from ..ignoresets import load as load_set

log = logging.getLogger(__name__)

SIGNS = ("host", "header", "cookie", "generator", "script", "file", "html")
"""Where a sign may be, see :mod:`.signs`."""
FIELDS = frozenset(
    {"id", "name", "source", "signs", "sitemaps", "ignore_sets", "ignore", "ignore_params"}
    | {"strip_params", "max_query_variants"}
)


@dataclass(frozen=True)
class Profile:
    id: str
    name: str
    source: str
    signs: Mapping[str, tuple[re.Pattern[str], ...]] = field(default_factory=dict)
    sitemaps: tuple[str, ...] = ()
    """Paths that are asked for when ``robots.txt`` names no sitemap."""
    ignore: IgnoreSet = field(default_factory=lambda: IgnoreSet("", "", "", ()))
    """What links of the site are not followed."""
    strip_params: tuple[str, ...] = ()
    max_query_variants: int | None = None
    """Of a system that serves all its pages from one path."""


def _of_site(pattern: str) -> str:
    """A pattern of a path and its query as one of an address of the site. It may be anywhere in
    them; with ``^`` the path begins with it."""
    between = "" if pattern.startswith("^") else ".*?"
    return f"^https?://{SEED_HOST}{between}(?:{pattern.removeprefix('^')})"


def _of_param(name: str) -> str:
    """The pattern of a query parameter; ``*`` stands for any letters of its name."""
    return rf"[?&;]{re.escape(name).replace(re.escape('*'), '[^=&;]*')}(?:[=&;]|$)"


def _texts(data: Mapping[str, Any], name: str, origin: str) -> tuple[str, ...]:
    value = data.get(name) or ()
    if not isinstance(value, list | tuple) or not all(isinstance(one, str) for one in value):
        raise UsageError(f"crawl profile {origin}: {name} is not a list of texts")
    return tuple(value)


def _compiled(pattern: str, origin: str, flags: int = 0) -> re.Pattern[str]:
    try:
        return re.compile(pattern, flags)
    except re.error as exc:
        raise UsageError(f"crawl profile {origin}: bad pattern {pattern!r}: {exc}") from None


def parse(data: Any, origin: str) -> Profile:
    if not isinstance(data, Mapping) or not data.get("id"):
        raise UsageError(f"crawl profile {origin} has no id")
    if unknown := sorted(set(data) - FIELDS):
        raise UsageError(f"crawl profile {origin}: unknown fields {unknown}")
    number, source = str(data["id"]), str(data.get("source", origin))
    signs = data.get("signs") or {}
    if not isinstance(signs, Mapping) or (unknown := sorted(set(signs) - set(SIGNS))):
        raise UsageError(f"crawl profile {origin}: signs are lists under {list(SIGNS)}")
    sets = _texts(data, "ignore_sets", origin)
    if unknown := sorted(set(sets) - set(available_sets())):
        raise UsageError(f"crawl profile {origin}: unknown ignore sets {unknown}")
    patterns = [_of_site(one) for one in _texts(data, "ignore", origin)]
    patterns += [_of_site(_of_param(one)) for one in _texts(data, "ignore_params", origin)]
    for pattern in patterns:
        _compiled(pattern.replace(SEED_HOST, "host"), origin)
    for name in sets:
        patterns += load_set(name).patterns
    variants = data.get("max_query_variants")
    if variants is not None and (not isinstance(variants, int) or variants < 1):
        raise UsageError(f"crawl profile {origin}: max_query_variants is not a number")
    sitemaps = _texts(data, "sitemaps", origin)
    if not all(path.startswith("/") for path in sitemaps):
        raise UsageError(f"crawl profile {origin}: a sitemap is a path that begins with /")
    return Profile(
        id=number,
        name=str(data.get("name", number)),
        source=source,
        signs={
            kind: tuple(
                _compiled(one, origin, re.IGNORECASE) for one in _texts(signs, kind, origin)
            )
            for kind in SIGNS
            if kind in signs
        },
        sitemaps=sitemaps,
        ignore=IgnoreSet(number, f"Crawl profile {number}", source, tuple(patterns)),
        strip_params=tuple(one.lower() for one in _texts(data, "strip_params", origin)),
        max_query_variants=variants,
    )


def _directory() -> Any:
    return files("maruvan_strategies") / "cms" / "profiles"


def _read(text: str) -> Any:
    return YAML(typ="safe", pure=True).load(text)


@cache
def _known() -> dict[str, Profile]:
    found: dict[str, Profile] = {}
    for entry in sorted(_directory().iterdir(), key=lambda one: str(one.name)):
        if entry.name.endswith(".yaml"):
            profile = parse(_read(entry.read_text("utf-8")), entry.name)
            found[profile.id] = profile
    for ep in entry_points(group=CRAWL_PROFILE_ENTRY_POINT_GROUP):
        try:
            loaded = ep.load()
            items: Iterable[Mapping[str, Any]] = loaded() if callable(loaded) else loaded
            for data in items:
                profile = parse(data, f"plugin {ep.name}")
                found.setdefault(profile.id, profile)
        except Exception as exc:  # a broken plugin must not break the crawl
            log.warning("crawl profile plugin %r failed to load: %s", ep.name, exc)
    return found


def available() -> list[str]:
    """Ids of the built-in profiles and those of plugins; a built-in one wins."""
    return sorted(_known())


def load(name: str) -> Profile:
    return _known()[name]


def load_file(path: Path) -> Profile:
    """A profile written for one project."""
    try:
        data = _read(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise UsageError(f"crawl profile {path.name}: {exc}") from None
    return parse(data, path.name)


__all__ = ["SIGNS", "Profile", "available", "is_file", "load", "load_file", "parse"]
