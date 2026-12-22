"""Discovery of strategies, detectors, normalizers and crawl hooks installed as plugins.

Each plugin is checked against the plugin API of this Maruvan (FR-PLG-02): one written for
an API this Maruvan does not support is left out with the reason, which ``maruvan plugins
list`` and ``maruvan describe`` show. A plugin that fails to load is left out the same way
instead of breaking the CLI (NFR-REL-04).
"""

from __future__ import annotations

import warnings
from collections.abc import Iterator
from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points
from typing import Any, cast

from .plugin_api import (
    CRAWL_HOOK_ENTRY_POINT_GROUP,
    DETECTOR_ENTRY_POINT_GROUP,
    NORMALIZER_ENTRY_POINT_GROUP,
    STRATEGY_ENTRY_POINT_GROUP,
    CrawlHook,
    Detector,
    Normalizer,
    Strategy,
    plugin_api_problem,
)

PLUGIN_GROUPS = (
    STRATEGY_ENTRY_POINT_GROUP,
    DETECTOR_ENTRY_POINT_GROUP,
    NORMALIZER_ENTRY_POINT_GROUP,
    CRAWL_HOOK_ENTRY_POINT_GROUP,
)


@dataclass(frozen=True)
class Distribution:
    """The Python distribution of a plugin (FR-PLG-03), from its package metadata."""

    name: str
    version: str | None = None
    author: str | None = None
    license: str | None = None
    url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "author": self.author,
            "license": self.license,
            "url": self.url,
        }


@dataclass(frozen=True)
class StrategyEntry:
    strategy: type[Strategy]
    distribution: str | None
    package: Distribution | None = None


@dataclass(frozen=True)
class DisabledPlugin:
    """A plugin left out, with the reason (FR-PLG-02)."""

    group: str
    name: str
    distribution: Distribution | None
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "group": self.group,
            "name": self.name,
            "distribution": self.distribution.to_dict() if self.distribution else None,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class _Loaded:
    entry_point: EntryPoint
    obj: Any
    distribution: Distribution | None
    problem: str | None


def distribution_of(ep: EntryPoint) -> Distribution | None:
    dist = getattr(ep, "dist", None)  # entry points of tests may have none
    if dist is None:
        return None
    meta = dist.metadata
    url = meta.get("Home-page")
    if not url:
        for line in meta.get_all("Project-URL") or ():
            label, _, link = line.partition(",")
            if label.strip().lower() in ("homepage", "home", "repository", "source"):
                url = link.strip()
                break
    author = meta.get("Author") or meta.get("Author-email") or meta.get("Maintainer")
    license_ = meta.get("License-Expression") or meta.get("License")
    return Distribution(
        name=dist.name,
        version=dist.version,
        author=author or None,
        license=(license_.splitlines()[0] if license_ else None) or None,
        url=url or None,
    )


def _load(group: str, kind: str, accepts: Any) -> Iterator[_Loaded]:
    for ep in entry_points(group=group):
        distribution = distribution_of(ep)
        try:
            obj: Any = ep.load()
        except Exception as exc:  # a broken plugin must not break the CLI
            yield _Loaded(ep, None, distribution, f"failed to load: {exc}")
            continue
        if not isinstance(obj, type) or not accepts(obj):
            yield _Loaded(ep, None, distribution, f"is not a {kind}")
            continue
        yield _Loaded(ep, obj, distribution, plugin_api_problem(obj))


def _warn(group: str, item: _Loaded) -> None:
    kind = group.removeprefix("maruvan.").rstrip("s").replace("_", " ")
    warnings.warn(f"{kind} plugin {item.entry_point.name!r} {item.problem}", stacklevel=3)


def discover_strategies() -> list[StrategyEntry]:
    """Load the usable strategy classes from entry points, sorted by id.

    A plugin that fails to load, does not satisfy the protocol or is written for another
    plugin API is skipped with a warning (NFR-REL-04, FR-PLG-02).
    """
    found: dict[str, StrategyEntry] = {}
    for item in _load(STRATEGY_ENTRY_POINT_GROUP, "strategy class", _looks_like_strategy):
        if item.problem is not None:
            _warn(STRATEGY_ENTRY_POINT_GROUP, item)
            continue
        cls = cast("type[Strategy]", item.obj)
        if cls.id in found:
            warnings.warn(f"duplicate strategy id {cls.id!r}; keeping the first one", stacklevel=2)
            continue
        dist = item.distribution
        found[cls.id] = StrategyEntry(
            strategy=cls, distribution=dist.name if dist else None, package=dist
        )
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
    "estimate",
    "run",
)


def _looks_like_strategy(cls: type) -> bool:
    return all(hasattr(cls, name) for name in _REQUIRED_ATTRS)


def _looks_like_detector(cls: type) -> bool:
    return all(hasattr(cls, n) for n in ("id", "priority", "generic", "match_url", "probe"))


def _looks_like_normalizer(cls: type) -> bool:
    return all(hasattr(cls, name) for name in ("id", "version", "handles", "normalize"))


def _is_crawl_hook(cls: type) -> bool:
    return issubclass(cls, CrawlHook)


def discover_detectors() -> list[type[Detector]]:
    """Load the usable detector classes from entry points, highest priority first."""
    found: dict[str, type[Detector]] = {}
    for item in _load(DETECTOR_ENTRY_POINT_GROUP, "detector class", _looks_like_detector):
        if item.problem is not None:
            _warn(DETECTOR_ENTRY_POINT_GROUP, item)
            continue
        cls = cast("type[Detector]", item.obj)
        found.setdefault(cls.id, cls)
    return sorted(found.values(), key=lambda c: (-c.priority, c.id))


def discover_normalizers() -> dict[str, type[Normalizer]]:
    """The normalizer of each strategy that has one, by strategy id (FR-ENT-07)."""
    found: dict[str, type[Normalizer]] = {}
    for item in _load(NORMALIZER_ENTRY_POINT_GROUP, "normalizer class", _looks_like_normalizer):
        if item.problem is not None:
            _warn(NORMALIZER_ENTRY_POINT_GROUP, item)
            continue
        cls = cast("type[Normalizer]", item.obj)
        for strategy in cls.handles:
            found.setdefault(strategy, cls)
    return found


def discover_crawl_hooks() -> dict[str, type[CrawlHook]]:
    """Crawl hooks from entry points by name (FR-CRW-15)."""
    found: dict[str, type[CrawlHook]] = {}
    for item in _load(CRAWL_HOOK_ENTRY_POINT_GROUP, "CrawlHook subclass", _is_crawl_hook):
        if item.problem is not None:
            _warn(CRAWL_HOOK_ENTRY_POINT_GROUP, item)
            continue
        found.setdefault(item.entry_point.name, cast("type[CrawlHook]", item.obj))
    return found


def plugin_report() -> tuple[list[dict[str, Any]], list[DisabledPlugin]]:
    """Every plugin of every group: the usable ones as documents, the disabled ones with the
    reason (FR-PLG-02, FR-PLG-03)."""
    from .plugin_api import permissions_of, plugin_api_of

    checks = {
        STRATEGY_ENTRY_POINT_GROUP: ("strategy class", _looks_like_strategy),
        DETECTOR_ENTRY_POINT_GROUP: ("detector class", _looks_like_detector),
        NORMALIZER_ENTRY_POINT_GROUP: ("normalizer class", _looks_like_normalizer),
        CRAWL_HOOK_ENTRY_POINT_GROUP: ("CrawlHook subclass", _is_crawl_hook),
    }
    enabled: list[dict[str, Any]] = []
    disabled: list[DisabledPlugin] = []
    for group, (kind, accepts) in checks.items():
        for item in _load(group, kind, accepts):
            if item.problem is not None:
                disabled.append(
                    DisabledPlugin(group, item.entry_point.name, item.distribution, item.problem)
                )
                continue
            document: dict[str, Any] = {
                "group": group,
                "name": item.entry_point.name,
                "distribution": item.distribution.to_dict() if item.distribution else None,
                "plugin_api": plugin_api_of(item.obj),
            }
            if group == STRATEGY_ENTRY_POINT_GROUP:
                document["id"] = item.obj.id
                document["version"] = item.obj.version
                document["requires"] = list(item.obj.requires)
                document["permissions"] = sorted(permissions_of(item.obj))
            if group == NORMALIZER_ENTRY_POINT_GROUP:
                document["id"] = item.obj.id
                document["version"] = item.obj.version
                document["handles"] = sorted(item.obj.handles)
            enabled.append(document)
    return enabled, disabled
