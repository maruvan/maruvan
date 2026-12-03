"""What strategies declare they write and how captures name their schemas (FR-ENT-08/09)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

import maruvan_schemas
from conftest import DummyStrategy
from maruvan_core.describe import describe
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import Produces, Strategy, produces_of
from maruvan_core.registry import StrategyEntry, discover_strategies

ROOT = Path(__file__).resolve().parents[1]
STRATEGIES = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
ENTITY_KINDS = set(maruvan_schemas.load("entity")["properties"]["kind"]["enum"])


def _produces(cls: type[Strategy]) -> Produces:
    produces = produces_of(cls)
    assert produces is not None, f"{cls.id} does not declare produces"
    return produces


@pytest.mark.parametrize("strategy_id", sorted(STRATEGIES))
def test_fr_ent_09_builtin_strategy_declares_produces(strategy_id: str) -> None:
    produces = _produces(STRATEGIES[strategy_id])
    assert produces.kinds and produces.kinds <= ENTITY_KINDS
    assert produces.extra_schema == f"urn:maruvan:schema:extra:{strategy_id}:1.0"
    schema = maruvan_schemas.by_id(produces.extra_schema)
    assert schema is maruvan_schemas.load(f"extra/{strategy_id}")
    assert set(schema["$defs"]) == set(produces.kinds)


def test_fr_ent_09_every_extra_schema_belongs_to_a_strategy() -> None:
    extra = {name.removeprefix("extra/") for name in maruvan_schemas.names() if "/" in name}
    assert extra == set(STRATEGIES)


def test_fr_ent_08_formats_are_documented() -> None:
    doc = (ROOT / "docs" / "concepts" / "capture-package.md").read_text(encoding="utf-8")
    for strategy_id, cls in STRATEGIES.items():
        for item in _produces(cls).formats:
            assert item.schema.startswith("urn:maruvan:format:"), item
            assert f"`{item.schema}`" in doc, f"{strategy_id}: {item.schema} is not documented"
            assert f"`{item.pattern}`" in doc, f"{strategy_id}: {item.pattern} is not documented"


def test_fr_ent_09_describe_shows_produces() -> None:
    entries = [StrategyEntry(strategy=cls, distribution=None) for cls in STRATEGIES.values()]
    entries.append(StrategyEntry(strategy=DummyStrategy, distribution=None))  # type: ignore[arg-type]
    document = describe(strategies=entries)
    Draft202012Validator(maruvan_schemas.load("describe")).validate(document)
    by_id = {item["id"]: item for item in document["strategies"]}
    assert "produces" not in by_id[DummyStrategy.id]
    preview = by_id["telegram.channel.preview"]["produces"]
    assert preview["kinds"] == ["channel", "media", "message"]
    assert preview["platform"] == "telegram"
    assert preview["entity_schema"] == "urn:maruvan:schema:entity:1.0"
    assert preview["extra_schema"] == "urn:maruvan:schema:extra:telegram.channel.preview:1.0"
    assert {f["pattern"] for f in preview["formats"]} == {
        "raw/telegram_preview/channel.json",
        "raw/telegram_preview/messages.jsonl",
    }
    assert by_id["web.site.http"]["produces"]["platform"] is None


def test_by_id_finds_bundled_schemas_only() -> None:
    assert maruvan_schemas.by_id("urn:maruvan:schema:entity:1.0#/$defs/entityId")["title"]
    with pytest.raises(KeyError):
        maruvan_schemas.by_id("urn:maruvan:schema:extra:cms.example:1.0")


def test_fr_ent_08_package_names_artifact_schemas(tmp_path: Path) -> None:
    package = PackageWriter(tmp_path / "capture")
    for relpath in ("raw/tool/a.jsonl", "raw/tool/sub/b.jsonl", "raw/other.json", "files/x.bin"):
        package.path(relpath).write_text("{}\n", encoding="utf-8")
    package.register("raw/tool/a.jsonl", "raw", "application/jsonl", schema="urn:example:own")
    package.register("files/x.bin", "file")
    package.set_formats([("raw/tool/*", "urn:example:tool"), ("raw/*", "urn:example:any")])
    final = package.finalize(
        build_manifest=lambda artifacts: {"artifacts": [a.to_dict() for a in artifacts]},
        project_text="",
        readme="",
        bag_info={},
    )
    manifest = json.loads((final / "maruvan.json").read_text(encoding="utf-8"))
    schemas = {a["path"]: a.get("schema") for a in manifest["artifacts"]}
    assert schemas == {
        "data/raw/tool/a.jsonl": "urn:example:own",  # a registered schema wins
        "data/raw/tool/sub/b.jsonl": "urn:example:tool",  # * also matches /
        "data/raw/other.json": "urn:example:any",
        "data/files/x.bin": None,
    }
    assert all("extra_schema" not in a for a in manifest["artifacts"])
