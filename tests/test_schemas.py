from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

import maruvan_schemas
from maruvan_core.project import load_project


@pytest.mark.parametrize("name", maruvan_schemas.names())
def test_schema_is_valid_draft_2020_12(name: str) -> None:
    schema = maruvan_schemas.load(name)
    Draft202012Validator.check_schema(schema)
    assert schema["$id"].startswith("urn:maruvan:schema:")


def test_the_kinds_of_a_checked_object_are_those_of_an_entity() -> None:
    """Written out in each schema: a validator without a registry knows only one of them."""
    kinds = maruvan_schemas.load("entity")["properties"]["kind"]["enum"]
    assert maruvan_schemas.load("checked")["properties"]["kind"]["enum"] == kinds
    area = maruvan_schemas.load("manifest")["$defs"]["checkedArea"]
    assert area["properties"]["kinds"]["items"]["enum"] == kinds


def test_unknown_schema_name() -> None:
    with pytest.raises(KeyError):
        maruvan_schemas.load("nope")


@pytest.mark.parametrize(
    ("schema_name", "fixture"),
    [
        ("manifest", "manifest-example.json"),
        ("entity", "entity-example.json"),
        ("detection", "detection-example.json"),
        ("annotations", "annotations-example.json"),
    ],
)
def test_json_examples_validate(schema_name: str, fixture: str, fixtures: Path) -> None:
    document = json.loads((fixtures / fixture).read_text(encoding="utf-8"))
    Draft202012Validator(maruvan_schemas.load(schema_name)).validate(document)


def test_project_example_validates(fixtures: Path) -> None:
    project = load_project(fixtures / "project-example.yaml")
    Draft202012Validator(maruvan_schemas.load("project")).validate(project.data)


def test_event_examples_validate(fixtures: Path) -> None:
    validator = Draft202012Validator(maruvan_schemas.load("event"))
    for line in (fixtures / "event-examples.jsonl").read_text(encoding="utf-8").splitlines():
        validator.validate(json.loads(line))


def test_wait_event_requires_seconds() -> None:
    validator = Draft202012Validator(maruvan_schemas.load("event"))
    assert not validator.is_valid({"ts": "2026-11-28T10:00:06Z", "event": "wait"})


def test_entity_rejects_unknown_kind(fixtures: Path) -> None:
    document = json.loads((fixtures / "entity-example.json").read_text(encoding="utf-8"))
    document["kind"] = "tweet"
    assert not Draft202012Validator(maruvan_schemas.load("entity")).is_valid(document)
