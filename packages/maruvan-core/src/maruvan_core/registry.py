"""Discovery of strategies installed as plugins."""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import Any, cast

from .plugin_api import STRATEGY_ENTRY_POINT_GROUP, Strategy


@dataclass(frozen=True)
class StrategyEntry:
    strategy: type[Strategy]
    distribution: str | None


def discover_strategies() -> list[StrategyEntry]:
    """Load strategy classes from entry points, sorted by id.

    A plugin that fails to load or does not satisfy the protocol is skipped with a
    warning instead of breaking the CLI (NFR-REL-04).
    """
    found: dict[str, StrategyEntry] = {}
    for ep in entry_points(group=STRATEGY_ENTRY_POINT_GROUP):
        try:
            obj: Any = ep.load()
        except Exception as exc:  # a broken plugin must not break the CLI
            warnings.warn(f"strategy plugin {ep.name!r} failed to load: {exc}", stacklevel=2)
            continue
        if not isinstance(obj, type) or not _looks_like_strategy(obj):
            warnings.warn(f"entry point {ep.name!r} is not a strategy class", stacklevel=2)
            continue
        cls = cast("type[Strategy]", obj)
        dist = ep.dist.name if ep.dist is not None else None
        if cls.id in found:
            warnings.warn(f"duplicate strategy id {cls.id!r}; keeping the first one", stacklevel=2)
            continue
        found[cls.id] = StrategyEntry(strategy=cls, distribution=dist)
    return [found[key] for key in sorted(found)]


_REQUIRED_ATTRS = (
    "id",
    "version",
    "title",
    "description",
    "resource_types",
    "capabilities",
    "experimental",
    "requires",
    "Options",
    "assess",
    "run",
)


def _looks_like_strategy(cls: type) -> bool:
    return all(hasattr(cls, name) for name in _REQUIRED_ATTRS)
