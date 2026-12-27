"""Changing one part of a project file and keeping the rest as the user wrote it (FR-PRJ-03)."""

from __future__ import annotations

import io
import json
from collections.abc import Callable, Mapping
from typing import Any

from ruamel.yaml import YAML


def rewrite(text: str, change: Callable[[Any], None]) -> str:
    """The text of a project file after ``change`` to its document: YAML with the comments and
    the order of its keys, or JSON."""
    if text.lstrip().startswith("{"):
        document = json.loads(text)
        change(document)
        return json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    yaml = YAML(typ="rt")
    yaml.width = 4096
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    document = yaml.load(text)
    change(document)
    buffer = io.StringIO()
    yaml.dump(document, buffer)
    return buffer.getvalue()


def put_section(document: Any, name: str, wanted: Mapping[str, Any] | None) -> None:
    """Give a document another section ``name``, or none. What stays the same keeps its comments,
    and fields of extensions (``x-…``) stay."""
    if wanted is None:
        document.pop(name, None)
        return
    current = document.get(name)
    if not isinstance(current, dict):
        current = document[name] = {}
    for key in [key for key in current if key not in wanted and not key.startswith("x-")]:
        del current[key]
    for key, value in wanted.items():
        if current.get(key) != value:
            current[key] = value


def need_format(document: Any, version: str) -> None:
    """Raise the version of the format to the one that a new field needs."""
    if _version(document.get("maruvan")) < _version(version):
        document["maruvan"] = version


def _version(text: Any) -> tuple[int, ...]:
    return tuple(int(part) for part in str(text).split("."))
