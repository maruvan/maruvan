"""Changing one part of a project file and keeping the rest as the user wrote it (FR-PRJ-03)."""

from __future__ import annotations

import io
import json
from collections.abc import Callable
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
