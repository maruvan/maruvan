"""Machine-readable self-description for agents and scripts (FR-AGT-01)."""

from __future__ import annotations

from typing import Any

import maruvan_schemas

from . import PROJECT_FORMATS, __version__
from .exitcodes import MEANINGS, ExitCode
from .http import DEFAULT_TIMEOUTS
from .plugin_api import PLUGIN_API_VERSION
from .registry import StrategyEntry, discover_strategies

EVENT_TYPES: tuple[str, ...] = (
    "progress",
    "warning",
    "error",
    "wait",
    "blocked",
    "awaiting_input",
    "state",
    "log",
    "finished",
)

DEFAULTS: dict[str, Any] = {
    "robots_policy": "pages",
    "per_host_rps": 2.0,
    "per_host_connections": 2,
    "mask_cookies": "auto",
    "timeouts": dict(DEFAULT_TIMEOUTS),
    "batch_confirm_projects": 20,
    "batch_confirm_bytes": 50 * 1024**3,
}


def describe(strategies: list[StrategyEntry] | None = None) -> dict[str, Any]:
    """Build the ``maruvan describe --json`` document (schema ``describe``)."""
    entries = discover_strategies() if strategies is None else strategies
    return {
        "schema": "maruvan.describe/1",
        "maruvan_version": __version__,
        "project_formats": list(PROJECT_FORMATS),
        "plugin_api": PLUGIN_API_VERSION,
        "strategies": [_strategy_info(entry) for entry in entries],
        "exit_codes": [
            {"code": int(code), "name": code.name.lower(), "meaning": MEANINGS[code]}
            for code in ExitCode
        ],
        "events": list(EVENT_TYPES),
        "defaults": dict(DEFAULTS),
        "schemas": [
            {"name": name, "id": maruvan_schemas.load(name)["$id"]}
            for name in maruvan_schemas.names()
        ],
    }


def _strategy_info(entry: StrategyEntry) -> dict[str, Any]:
    cls = entry.strategy
    info: dict[str, Any] = {
        "id": cls.id,
        "version": cls.version,
        "title": dict(cls.title),
        "description": dict(cls.description),
        "resource_types": sorted(cls.resource_types),
        "capabilities": sorted(cls.capabilities),
        "experimental": bool(cls.experimental),
        "requires": list(cls.requires),
        "options_schema": cls.Options.model_json_schema(),
    }
    if entry.distribution:
        info["plugin"] = entry.distribution
    return info
