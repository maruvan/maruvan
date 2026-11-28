"""JSON Schemas of Maruvan formats.

The schemas are contracts shared by the core, the CLI, the MCP server, plugins and
external tools. Loaded schemas are cached; treat the returned dictionaries as read-only.
"""

from __future__ import annotations

import json
from functools import cache
from importlib import resources
from typing import Any

__all__ = ["SCHEMA_FILES", "load", "names"]

SCHEMA_FILES: dict[str, str] = {
    "describe": "describe-1.0.schema.json",
    "detection": "detection-1.0.schema.json",
    "entity": "entity-1.0.schema.json",
    "event": "event-1.0.schema.json",
    "manifest": "manifest-1.0.schema.json",
    "project": "project-1.0.schema.json",
}


def names() -> list[str]:
    """Return the names of all bundled schemas."""
    return sorted(SCHEMA_FILES)


@cache
def load(name: str) -> dict[str, Any]:
    """Load a bundled schema by name, for example ``load("project")``."""
    try:
        filename = SCHEMA_FILES[name]
    except KeyError:
        raise KeyError(f"unknown schema: {name!r}; known: {', '.join(names())}") from None
    text = resources.files(__package__).joinpath("json", filename).read_text(encoding="utf-8")
    schema: dict[str, Any] = json.loads(text)
    return schema
