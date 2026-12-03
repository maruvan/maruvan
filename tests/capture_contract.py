"""Contract of a finished capture with its strategy (FR-ENT-08, FR-ENT-09).

``conftest.py`` runs :func:`check_capture` on every capture a test finalizes, so a strategy
that writes an entity kind, an ``extra`` field or a raw format it does not declare fails
its own tests, and the schemas in ``maruvan-schemas`` stay true to the code.
"""

from __future__ import annotations

import fnmatch
import gzip
import json
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

import maruvan_schemas
from maruvan_core.plugin_api import Produces, produces_of
from maruvan_core.registry import discover_strategies


@cache
def _builtin_produces() -> dict[str, Produces | None]:
    return {entry.strategy.id: produces_of(entry.strategy) for entry in discover_strategies()}


@cache
def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(maruvan_schemas.load(name))


@cache
def _extra_validator(schema_id: str, kind: str) -> Draft202012Validator:
    schema = maruvan_schemas.by_id(schema_id)
    assert kind in schema["$defs"], f"{schema_id} has no definition for kind {kind!r}"
    return Draft202012Validator({**schema, "$ref": f"#/$defs/{kind}"})


def check_capture(capture: Path) -> None:
    """Fail when a capture of a built-in strategy breaks what the strategy declares."""
    manifest_path = capture / "maruvan.json"
    if not manifest_path.is_file():
        return
    manifest: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
    strategy_id = (manifest.get("strategy") or {}).get("id")
    if strategy_id not in _builtin_produces():
        return  # a stand-in strategy of a test
    _validator("manifest").validate(manifest)
    produces = _builtin_produces()[strategy_id]
    assert produces is not None, f"{strategy_id} does not declare produces"
    entity_schema = maruvan_schemas.load("entity")["$id"]
    allowed = {entity_schema} | {f.schema for f in produces.formats}
    normalized = None
    for artifact in manifest["artifacts"]:
        schema = artifact.get("schema")
        assert schema is None or schema in allowed, (
            f"{strategy_id}: {artifact['path']} has schema {schema} it does not declare"
        )
        inner = artifact["path"].removeprefix("data/")
        declared = next(
            (f.schema for f in produces.formats if fnmatch.fnmatchcase(inner, f.pattern)), None
        )
        if declared is not None:
            assert schema == declared, f"{strategy_id}: {artifact['path']} lacks {declared}"
        if artifact["role"] == "normalized":
            normalized = artifact
    if normalized is None:
        return
    assert normalized["schema"] == entity_schema
    assert normalized.get("extra_schema") == produces.extra_schema
    with gzip.open(capture / normalized["path"], "rt", encoding="utf-8") as fh:
        for line in fh:
            entity = json.loads(line)
            _validator("entity").validate(entity)
            kind = entity["kind"]
            assert kind in produces.kinds, f"{strategy_id} writes undeclared kind {kind!r}"
            assert entity.get("platform") == produces.platform, (
                f"{strategy_id}: platform {entity.get('platform')!r}, "
                f"declared {produces.platform!r}"
            )
            if produces.extra_schema is not None and entity.get("extra") is not None:
                _extra_validator(produces.extra_schema, kind).validate(entity["extra"])
