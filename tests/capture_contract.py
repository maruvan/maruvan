"""Contract of a finished capture with its strategy (FR-ENT-08, FR-ENT-09, FR-ENT-07).

``conftest.py`` runs :func:`check_capture` on every capture a test finalizes, so a strategy
that writes an entity kind, an ``extra`` field or a raw format it does not declare fails
its own tests, and the schemas in ``maruvan-schemas`` stay true to the code. A strategy
with a normalizer gets the same entities from it again, from the files of the package.
"""

from __future__ import annotations

import fnmatch
import gzip
import json
import shutil
import tempfile
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

import maruvan_schemas
from maruvan_core.ids import new_id
from maruvan_core.normalize import normalize_capture
from maruvan_core.plugin_api import Normalizer, Produces, produces_of
from maruvan_core.recorded import Contents, is_there, place_of
from maruvan_core.registry import discover_normalizers, discover_strategies

ENTITIES = "data/normalized/entities.jsonl.gz"
NEW_FILES = {
    "web.page.browser": ("raw/browser/pages.jsonl",),
    "import.google.takeout": ("raw/takeout/files.jsonl",),
    "import.mail": ("raw/mail/folders.jsonl", "raw/mail/messages.jsonl"),
}
"""Raw files that captures of Maruvan 0.1 do not have: their normalizers do without."""


@cache
def _builtin_produces() -> dict[str, Produces | None]:
    return {entry.strategy.id: produces_of(entry.strategy) for entry in discover_strategies()}


@cache
def _normalizers() -> dict[str, type[Normalizer]]:
    return discover_normalizers()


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
    checked_schema = maruvan_schemas.load("checked")["$id"]
    allowed = {entity_schema, checked_schema} | {f.schema for f in produces.formats}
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
        if schema == checked_schema:
            check_lines(capture / artifact["path"], produces.kinds)
        elif artifact["role"] == "normalized":
            normalized = artifact
    check_normalizer(capture, strategy_id)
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
    check_contents(capture, normalized["path"])


def check_lines(path: Path, kinds: Iterable[str]) -> None:
    """What the capture checked and did not save is of the kinds it saves (ADR-0049)."""
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for text in fh:
            line = json.loads(text)
            _validator("checked").validate(line)
            assert line["kind"] in kinds, f"{path}: undeclared kind {line['kind']!r}"


def check_contents(capture: Path, entities: str) -> None:
    """What an entity says of its content is true, also when only a WARC record has it: the
    reader compares it with the SHA-256 (ADR-0047)."""
    root = capture.resolve()
    with gzip.open(capture / entities, "rt", encoding="utf-8") as fh, Contents() as contents:
        for line in fh:
            place = place_of(json.loads(line))
            if place is not None and place.record is not None:
                assert is_there(root, place), place
                contents.file(root, place)


def check_normalizer(capture: Path, strategy_id: str) -> None:
    """The normalizer makes the entities of the package again, with the ids they have there
    (FR-ENT-03): here random ones, as those of a capture made by an older version."""
    if strategy_id not in _normalizers():
        return
    with tempfile.TemporaryDirectory(prefix="maruvan-contract-") as folder:
        copy = Path(folder) / "collections/c/projects/p/captures" / capture.name
        shutil.copytree(capture, copy, copy_function=shutil.copyfile)
        if (copy / ENTITIES).is_file():
            give_random_ids(copy / ENTITIES)
        result = normalize_capture(copy, _normalizers(), dry_run=True)
        assert result.status == "same", f"{strategy_id}: {result}"
        if strategy_id in NEW_FILES:
            for name in NEW_FILES[strategy_id]:
                (copy / "data" / name).unlink()
            result = normalize_capture(copy, _normalizers(), dry_run=True)
            assert result.status == "same", f"{strategy_id} of an older version: {result}"


def give_random_ids(path: Path) -> dict[str, str]:
    """Replace the ids of the entities in a file, links between them included; returns the
    new id of each old one."""
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        text = fh.read()
    ids = {json.loads(line)["id"]: new_id("ent") for line in text.split("\n") if line}
    for old, new in ids.items():
        text = text.replace(old, new)
    path.chmod(0o644)
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.write(text)
    return ids
