"""JSON Schemas of Maruvan formats.

The schemas are contracts shared by the core, the CLI, the MCP server, plugins and
external tools. Loaded schemas are cached; treat the returned dictionaries as read-only.

``extra/<strategy id>`` schemas describe ``extra`` of the entities of each built-in strategy,
one definition per entity kind in ``$defs`` (FR-ENT-09). The manifest names the one that
applies in ``extra_schema`` of the normalized artifact; :func:`by_id` loads it.
"""

from __future__ import annotations

import json
from functools import cache
from importlib import resources
from typing import Any

__all__ = ["SCHEMA_FILES", "by_id", "load", "names"]

_EXTRA_SUFFIX = "-1.0.schema.json"


def _extra_files() -> dict[str, str]:
    folder = resources.files(__package__).joinpath("json", "extra")
    return {
        f"extra/{item.name.removesuffix(_EXTRA_SUFFIX)}": f"extra/{item.name}"
        for item in sorted(folder.iterdir(), key=lambda entry: entry.name)
        if item.name.endswith(_EXTRA_SUFFIX)
    }


SCHEMA_FILES: dict[str, str] = {
    "annotations": "annotations-1.0.schema.json",
    "checked": "checked-1.0.schema.json",
    "describe": "describe-1.0.schema.json",
    "detection": "detection-1.0.schema.json",
    "entity": "entity-1.0.schema.json",
    "event": "event-1.0.schema.json",
    "manifest": "manifest-1.0.schema.json",
    "project": "project-1.0.schema.json",
    "template": "template-1.0.schema.json",
    **_extra_files(),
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
    text = resources.files(__package__).joinpath("json", *filename.split("/"))
    schema: dict[str, Any] = json.loads(text.read_text(encoding="utf-8"))
    return schema


def by_id(schema_id: str) -> dict[str, Any]:
    """Load a bundled schema by its ``$id``, such as the ``schema`` or ``extra_schema`` of an
    artifact in a manifest. A ``#`` fragment is ignored."""
    wanted = schema_id.split("#", 1)[0]
    for name in names():
        if load(name)["$id"] == wanted:
            return load(name)
    raise KeyError(f"no bundled schema with $id {wanted!r}")
