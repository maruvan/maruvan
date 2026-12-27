from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator
from typer.testing import CliRunner

import maruvan_schemas
from maruvan_cli.app import app

runner = CliRunner()


def test_version_json() -> None:
    result = runner.invoke(app, ["version", "--json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["project_formats"] == ["1.0", "1.1", "1.2", "1.3"]


def test_describe_json_matches_schema() -> None:
    result = runner.invoke(app, ["describe", "--json"])
    assert result.exit_code == 0
    Draft202012Validator(maruvan_schemas.load("describe")).validate(json.loads(result.stdout))


def test_validate_valid_file(fixtures: Path) -> None:
    result = runner.invoke(app, ["project", "validate", str(fixtures / "project-example.yaml")])
    assert result.exit_code == 0, result.output


def test_validate_invalid_file_exit_code_5(tmp_path: Path) -> None:
    bad = tmp_path / "project.yaml"
    bad.write_text('maruvan: "1.0"\nkind: project\nname: Bad_Name\n', encoding="utf-8")
    result = runner.invoke(app, ["project", "validate", "--json", str(bad)])
    assert result.exit_code == 5
    report = json.loads(result.stdout)
    assert report["valid"] is False
    assert report["files"][0]["problems"]


def test_validate_missing_file_exit_code_2(tmp_path: Path) -> None:
    result = runner.invoke(app, ["project", "validate", str(tmp_path / "absent.yaml")])
    assert result.exit_code == 2


def test_validate_directory(tmp_path: Path, fixtures: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "project.yaml").write_text(
        (fixtures / "project-example.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    result = runner.invoke(app, ["project", "validate", str(tmp_path)])
    assert result.exit_code == 0, result.output
