"""Machine-readable self-description for agents and scripts (FR-AGT-01)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import maruvan_schemas

from . import PROJECT_FORMATS, __version__
from .exitcodes import MEANINGS, ExitCode
from .http import DEFAULT_TIMEOUTS
from .plugin_api import (
    OLDEST_PLUGIN_API,
    PLUGIN_API_VERSION,
    Produces,
    adjustable_options_of,
    permissions_of,
    plugin_api_of,
    points_of,
    produces_of,
)
from .registry import StrategyEntry, discover_strategies, plugin_report
from .tools import ToolSpec, ToolStatus, strategy_tools, tool_statuses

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


def describe(
    strategies: list[StrategyEntry] | None = None,
    *,
    tools: Mapping[str, ToolSpec] | None = None,
) -> dict[str, Any]:
    """Build the ``maruvan describe --json`` document (schema ``describe``).

    External tools are looked up on this computer, so a strategy without its tool is
    reported as unavailable with the reason (FR-TOOL-07).
    """
    entries = discover_strategies() if strategies is None else strategies
    statuses = tool_statuses([entry.strategy for entry in entries], registry=tools)
    disabled = plugin_report()[1] if strategies is None else []
    return {
        "schema": "maruvan.describe/1",
        "maruvan_version": __version__,
        "project_formats": list(PROJECT_FORMATS),
        "plugin_api": PLUGIN_API_VERSION,
        "plugin_api_oldest": OLDEST_PLUGIN_API,
        "strategies": [_strategy_info(entry, statuses) for entry in entries],
        "disabled_plugins": [plugin.to_dict() for plugin in disabled],
        "tools": tools_info(statuses, entries),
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


def tools_info(
    statuses: Mapping[str, ToolStatus], entries: list[StrategyEntry]
) -> list[dict[str, Any]]:
    """Tool statuses with the strategies that use each tool."""
    result = []
    for name, status in statuses.items():
        used_by = [
            {"strategy": entry.strategy.id, "required": required}
            for entry in entries
            for tool, required in strategy_tools(entry.strategy)
            if tool == name
        ]
        result.append({**status.describe(), "used_by": used_by})
    return result


def produces_info(produces: Produces) -> dict[str, Any]:
    """``produces`` of a strategy in ``describe`` (FR-ENT-09)."""
    return {
        "kinds": sorted(produces.kinds),
        "platform": produces.platform,
        "entity_schema": maruvan_schemas.load("entity")["$id"],
        "extra_schema": produces.extra_schema,
        "formats": [
            {"pattern": f.pattern, "schema": f.schema, "description": f.description}
            for f in produces.formats
        ],
    }


def _strategy_info(entry: StrategyEntry, statuses: Mapping[str, ToolStatus]) -> dict[str, Any]:
    cls = entry.strategy
    info: dict[str, Any] = {
        "id": cls.id,
        "version": cls.version,
        "title": dict(cls.title),
        "description": dict(cls.description),
        "pros": points_of(cls, "pros"),  # FR-STR-15
        "cons": points_of(cls, "cons"),
        "resource_types": sorted(cls.resource_types),
        "capabilities": sorted(cls.capabilities),
        "experimental": bool(cls.experimental),
        "requires": list(cls.requires),
        "optional_requires": list(getattr(cls, "optional_requires", ()) or ()),
        "options_schema": cls.Options.model_json_schema(),
    }
    produces = produces_of(cls)
    if produces is not None:
        info["produces"] = produces_info(produces)
    missing = [
        statuses[name]
        for name, required in strategy_tools(cls)
        if required and name in statuses and not statuses[name].usable
    ]
    info["available"] = not missing
    if missing:
        info["unavailable_reason"] = "; ".join(status.message for status in missing)
    if entry.distribution:
        info["plugin"] = entry.distribution
    # FR-PLG-02, FR-PLG-03: the API it is written for, what it does, where it comes from
    info["plugin_api"] = plugin_api_of(cls)
    info["permissions"] = sorted(permissions_of(cls))
    # FR-JOB-17: the options an interrupted capture can be resumed with a new value of
    info["adjustable_options"] = sorted(adjustable_options_of(cls))
    if entry.package is not None:
        info["distribution"] = entry.package.to_dict()
    return info
