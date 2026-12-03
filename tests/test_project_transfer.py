"""`maruvan project export` and `project import`: moving projects between storages (FR-PRJ-10)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from http_server import serve
from maruvan_cli.app import app
from maruvan_core.storage import read_id

runner = CliRunner()


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def cli(*args: str) -> tuple[int, Any]:
    result = runner.invoke(app, [*args, "--json"])
    output = json.loads(result.stdout) if result.stdout.strip() else None
    return result.exit_code, output


def write_project(path: Path, url: str, name: str = "report", title: str = "Report") -> Path:
    path.write_text(
        f'maruvan: "1.0"\nkind: project\nname: {name}\ntitle: {title}\n'
        f"description: A file published on the site.\n"
        f"target:\n  url: {url}\n  type: file\n  scope: file\n"
        f"strategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    return path


def test_ac_16_project_moves_to_another_storage(tmp_path: Path, base_url: str) -> None:
    storage_a, storage_b = tmp_path / "a", tmp_path / "b"
    source = tmp_path / "report.yaml"
    code, created = cli("project", "new", f"{base_url}/file.bin", "-o", str(source))
    assert code == 0, created
    code, run_a = cli("run", str(source), "--storage", str(storage_a))
    assert code == 0, run_a
    project_id = run_a["manifest"]["project"]["id"]
    name = run_a["manifest"]["project"]["name"]

    moved = tmp_path / "moved" / "project.yaml"
    code, exported = cli("project", "export", name, "-o", str(moved), "--storage", str(storage_a))
    assert code == 0, exported
    assert exported["id"] == project_id
    assert read_id(moved.read_text(encoding="utf-8")) == project_id

    code, imported = cli("project", "import", str(moved), "--storage", str(storage_b))
    assert code == 0, imported
    [item] = imported["files"]
    assert item["valid"] and item["conflict"] is None
    assert item["project"]["id"] == project_id

    code, run_b = cli("run", str(moved), "--storage", str(storage_b))
    assert code == 0, run_b
    assert run_b["manifest"]["project"]["id"] == project_id
    assert run_b["manifest"]["capture_id"] != run_a["manifest"]["capture_id"]
    assert Path(run_b["capture"]).is_relative_to(storage_b)

    code, verified = cli("verify", name, "--storage", str(storage_b))
    assert code == 0, verified
    code, listed = cli("captures", "list", name, "--storage", str(storage_b))
    assert code == 0 and len(listed) == 1


def test_export_prints_the_file_without_output(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    source = write_project(tmp_path / "report.yaml", f"{base_url}/file.bin")
    assert cli("project", "import", str(source), "--storage", str(storage))[0] == 0

    result = runner.invoke(app, ["project", "export", "report", "--storage", str(storage)])
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith('maruvan: "1.0"\nkind: project\nid: prj_')

    code, exported = cli("project", "export", "report", "--storage", str(storage))
    assert code == 0
    assert exported["path"] is None
    assert exported["collection"] == "default"
    assert exported["text"] == result.stdout


def test_export_refuses_to_overwrite(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    source = write_project(tmp_path / "report.yaml", f"{base_url}/file.bin")
    assert cli("project", "import", str(source), "--storage", str(storage))[0] == 0
    out = tmp_path / "out.yaml"
    out.write_text("keep me\n", encoding="utf-8")
    code, _ = cli("project", "export", "report", "-o", str(out), "--storage", str(storage))
    assert code == 6
    assert out.read_text(encoding="utf-8") == "keep me\n"
    args = ("project", "export", "report", "-o", str(out), "--force", "--storage", str(storage))
    assert cli(*args)[0] == 0
    assert read_id(out.read_text(encoding="utf-8"))


def test_export_unknown_project_exits_2(tmp_path: Path) -> None:
    assert cli("project", "export", "nothing", "--storage", str(tmp_path / "s"))[0] == 2


def test_import_keeps_the_id_and_is_repeatable(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    source = write_project(tmp_path / "report.yaml", f"{base_url}/file.bin")
    text = source.read_text(encoding="utf-8").replace(
        "kind: project\n", "kind: project\nid: prj_01M8XD0VM8EYA7FJSX008WZ8Q4\n"
    )
    source.write_text(text, encoding="utf-8")
    for _ in range(2):
        code, imported = cli("project", "import", str(source), "--storage", str(storage))
        assert code == 0, imported
        assert imported["files"][0]["project"]["id"] == "prj_01M8XD0VM8EYA7FJSX008WZ8Q4"
    stored = storage / "collections" / "default" / "projects" / "report" / "project.yaml"
    assert stored.read_text(encoding="utf-8") == text


def test_import_conflict_exits_6(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    url = f"{base_url}/file.bin"
    first = write_project(tmp_path / "first.yaml", url)
    assert cli("project", "import", str(first), "--storage", str(storage))[0] == 0

    other = tmp_path / "other.yaml"
    other.write_text(
        first.read_text(encoding="utf-8").replace(
            "kind: project\n", "kind: project\nid: prj_01M8XD0VM8EYA7FJSX008WZ8Q4\n"
        ),
        encoding="utf-8",
    )
    code, imported = cli("project", "import", str(other), "--storage", str(storage))
    assert code == 6
    assert "belongs to project" in imported["files"][0]["conflict"]
    assert imported["files"][0]["project"] is None


def test_import_changed_stored_copy_needs_force(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    url = f"{base_url}/file.bin"
    source = write_project(tmp_path / "report.yaml", url)
    assert cli("project", "import", str(source), "--storage", str(storage))[0] == 0
    stored = storage / "collections" / "default" / "projects" / "report" / "project.yaml"
    stored.write_text(
        stored.read_text(encoding="utf-8").replace("title: Report", "title: Edited"),
        encoding="utf-8",
    )
    new = write_project(tmp_path / "new.yaml", url, title="Other")
    assert cli("project", "import", str(new), "--storage", str(storage))[0] == 6
    assert cli("project", "import", str(new), "--force", "--storage", str(storage))[0] == 0
    assert "title: Other" in stored.read_text(encoding="utf-8")


def test_import_invalid_file_exits_5_and_adds_nothing(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    good = write_project(tmp_path / "good.yaml", f"{base_url}/file.bin", name="good")
    bad = tmp_path / "bad.yaml"
    bad.write_text('maruvan: "1.0"\nkind: project\nname: bad\n', encoding="utf-8")
    code, imported = cli("project", "import", str(tmp_path), "--storage", str(storage))
    assert code == 5
    by_name = {Path(item["path"]).name: item for item in imported["files"]}
    assert by_name["good.yaml"]["project"]["name"] == "good"
    assert by_name["bad.yaml"]["valid"] is False and by_name["bad.yaml"]["project"] is None
    assert bad.exists() and good.exists()
    assert not (storage / "collections" / "default" / "projects" / "bad").exists()


def test_import_missing_path_exits_2(tmp_path: Path) -> None:
    code, imported = cli(
        "project", "import", str(tmp_path / "nope.yaml"), "--storage", str(tmp_path / "s")
    )
    assert code == 2
    assert imported["files"][0]["problems"][0]["message"] == "file not found"
