"""Ignore sets: named lists of URL patterns a crawl never fetches (FR-CRW-04).

A set is a YAML file with ``id``, ``description``, ``source``, ``license`` and
``patterns`` (Python regular expressions searched in the canonical URL). The placeholder
``{seed_host}`` stands for the host (with port) of any start URL. Built-in sets live in
the ``ignore_sets`` directory of this package.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Any

from ruamel.yaml import YAML

SEED_HOST = "{seed_host}"
DEFAULT_SETS = ("global", "nosortedindex")


@dataclass(frozen=True)
class IgnoreSet:
    id: str
    description: str
    source: str
    patterns: tuple[str, ...]


def _directory() -> Any:
    return files("maruvan_strategies") / "ignore_sets"


def available() -> list[str]:
    return sorted(
        entry.name.removesuffix(".yaml")
        for entry in _directory().iterdir()
        if entry.name.endswith(".yaml")
    )


@cache
def load(name: str) -> IgnoreSet:
    if name not in available():
        raise KeyError(name)
    data = YAML(typ="safe", pure=True).load((_directory() / f"{name}.yaml").read_text("utf-8"))
    return IgnoreSet(
        id=str(data["id"]),
        description=str(data.get("description", "")),
        source=str(data.get("source", "")),
        patterns=tuple(str(p) for p in data.get("patterns") or ()),
    )


class IgnoreRules:
    """Compiled ignore sets; :meth:`match` names the set that rejects a URL."""

    def __init__(self, names: Iterable[str]) -> None:
        self.sets = [load(name) for name in names]
        self._compiled: list[tuple[str, re.Pattern[str]]] = []

    def compile(self, seed_netlocs: Iterable[str]) -> None:
        """(Re)build the patterns for the given start hosts, e.g. after a seed redirect."""
        hosts = "(?:" + "|".join(re.escape(n) for n in sorted(set(seed_netlocs))) + ")"
        self._compiled = [
            (
                item.id,
                re.compile("|".join(f"(?:{p.replace(SEED_HOST, hosts)})" for p in item.patterns)),
            )
            for item in self.sets
            if item.patterns
        ]

    def match(self, url: str) -> str | None:
        for name, pattern in self._compiled:
            if pattern.search(url):
                return name
        return None


__all__ = ["DEFAULT_SETS", "IgnoreRules", "IgnoreSet", "available", "load"]
