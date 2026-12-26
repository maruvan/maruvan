"""Ignore sets: named lists of URL patterns a crawl never fetches (FR-CRW-04).

A set is a YAML file or a mapping with ``id``, ``description``, ``source``, ``license``
and ``patterns`` (Python regular expressions searched in the canonical URL and in its
percent-decoded form). The placeholder ``{seed_host}`` stands for the host (with port)
of any start URL. Sets come from three places:

* built-in sets in the ``ignore_sets`` directory of this package;
* plugins, through the ``maruvan.ignore_sets`` entry point group;
* the project: an entry of ``ignore_sets`` ending in ``.yaml`` is a file next to
  ``project.yaml``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from importlib.metadata import entry_points
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from ruamel.yaml import YAML

from maruvan_core.errors import UsageError
from maruvan_core.hosts import readable_url
from maruvan_core.plugin_api import IGNORE_SET_ENTRY_POINT_GROUP

log = logging.getLogger(__name__)

SEED_HOST = "{seed_host}"
DEFAULT_SETS = ("global", "nosortedindex")
FILE_SUFFIXES = (".yaml", ".yml")
_GROUP_REFERENCE = re.compile(r"\\[1-9]|\(\?P|\(\?\(")  # \1, (?P<name>…), (?P=name), (?(1)…)


@dataclass(frozen=True)
class IgnoreSet:
    id: str
    description: str
    source: str
    patterns: tuple[str, ...]


def _directory() -> Any:
    return files("maruvan_strategies") / "ignore_sets"


def _parse(data: Mapping[str, Any], origin: str) -> IgnoreSet:
    if not isinstance(data, Mapping) or not data.get("id"):
        raise UsageError(f"ignore set {origin} has no id")
    patterns = tuple(str(p) for p in data.get("patterns") or ())
    for pattern in patterns:
        try:
            re.compile(pattern.replace(SEED_HOST, "host"))
        except re.error as exc:
            raise UsageError(f"ignore set {origin}: bad pattern {pattern!r}: {exc}") from None
    return IgnoreSet(
        id=str(data["id"]),
        description=str(data.get("description", "")),
        source=str(data.get("source", origin)),
        patterns=patterns,
    )


def _builtin() -> list[str]:
    return sorted(
        entry.name.removesuffix(".yaml")
        for entry in _directory().iterdir()
        if entry.name.endswith(".yaml")
    )


@cache
def _plugins() -> dict[str, IgnoreSet]:
    found: dict[str, IgnoreSet] = {}
    for ep in entry_points(group=IGNORE_SET_ENTRY_POINT_GROUP):
        try:
            loaded = ep.load()
            items: Iterable[Mapping[str, Any]] = loaded() if callable(loaded) else loaded
            for data in items:
                item = _parse(data, f"plugin {ep.name}")
                found.setdefault(item.id, item)
        except Exception as exc:  # a broken plugin must not break the crawl
            log.warning("ignore set plugin %r failed to load: %s", ep.name, exc)
    return found


def available() -> list[str]:
    """Ids of built-in and plugin sets; a built-in set wins over a plugin of the same id."""
    return sorted({*_builtin(), *_plugins()})


def is_file(name: str) -> bool:
    return name.lower().endswith(FILE_SUFFIXES)


@cache
def load(name: str) -> IgnoreSet:
    if name in _builtin():
        text = (_directory() / f"{name}.yaml").read_text("utf-8")
        return _parse(YAML(typ="safe", pure=True).load(text), name)
    if name in _plugins():
        return _plugins()[name]
    raise KeyError(name)


def load_file(path: Path) -> IgnoreSet:
    """A set written for one project, from a YAML file."""
    try:
        data = YAML(typ="safe", pure=True).load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise UsageError(f"ignore set {path.name}: {exc}") from None
    return _parse(data, path.name)


class IgnoreRules:
    """Compiled ignore sets; :meth:`match` names the set that rejects a URL."""

    def __init__(self, sets: Iterable[IgnoreSet | str]) -> None:
        self.sets = [load(item) if isinstance(item, str) else item for item in sets]
        self._compiled: list[tuple[str, list[re.Pattern[str]], list[re.Pattern[str]]]] = []

    def compile(self, seed_netlocs: Iterable[str]) -> None:
        """(Re)build the patterns for the given start hosts, e.g. after a seed redirect.

        Most patterns can match only at the start of a URL. They are kept apart from the
        rest: a search would try all of them again at every character of every link.
        """
        hosts = "(?:" + "|".join(re.escape(n) for n in sorted(set(seed_netlocs))) + ")"
        self._compiled = []
        for item in self.sets:
            at_start: list[str] = []
            anywhere: list[str] = []
            for pattern in item.patterns:
                (at_start if _at_start(pattern) else anywhere).append(
                    pattern.replace(SEED_HOST, hosts)
                )
            if item.patterns:
                self._compiled.append((item.id, _any_of(at_start), _any_of(anywhere)))

    def match(self, url: str) -> str | None:
        # patterns written for raw URLs (%25252525) and for readable ones (Служебная:)
        decoded = unquote(url) if "%" in url else url
        if "xn--" in decoded:
            decoded = readable_url(decoded)
        for name, at_start, anywhere in self._compiled:
            for text in (url,) if decoded == url else (url, decoded):
                if any(p.match(text) for p in at_start) or any(p.search(text) for p in anywhere):
                    return name
        return None


def _any_of(patterns: list[str]) -> list[re.Pattern[str]]:
    """One expression for the patterns, and one for each that means something else in it.

    In a common expression the groups get other numbers, so ``\\1`` names the group of
    another pattern, and flags such as ``(?i)`` are an error or would count for all.
    """
    joined: list[str] = []
    alone: list[re.Pattern[str]] = []
    for pattern in patterns:
        compiled = re.compile(pattern)
        if compiled.flags != re.UNICODE or _GROUP_REFERENCE.search(pattern):
            alone.append(compiled)
        else:
            joined.append(f"(?:{pattern})")
    return [re.compile("|".join(joined)), *alone] if joined else alone


def _at_start(pattern: str) -> bool:
    """The pattern matches only at the start: it begins with ``^`` and has no ``|`` outside
    of its groups, because ``^a|b`` finds ``b`` anywhere."""
    if not pattern.startswith("^"):
        return False
    depth, i = 0, 1
    while i < len(pattern):
        char = pattern[i]
        if char == "\\":
            i += 1
        elif char == "[":
            i += 2 if pattern.startswith("^", i + 1) else 1
            i += pattern.startswith("]", i)  # a "]" that comes first belongs to the set
            while i < len(pattern) and pattern[i] != "]":
                i += 2 if pattern[i] == "\\" else 1
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "|" and depth == 0:
            return False
        i += 1
    return True


__all__ = [
    "DEFAULT_SETS",
    "IgnoreRules",
    "IgnoreSet",
    "available",
    "is_file",
    "load",
    "load_file",
]
