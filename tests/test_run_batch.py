"""`maruvan run DIR|NAME` and the confirmation thresholds (FR-PRJ-15, FR-AGT-08, AC-17)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import maruvan_cli.app as cli
import maruvan_core.describe
from http_server import FILE_BODY, serve
from maruvan_cli.app import app
from maruvan_core.batch import aggregate_exit_code
from maruvan_core.runner import RunResult

runner = CliRunner()


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def write_project(directory: Path, name: str, url: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.yaml"
    path.write_text(
        f'maruvan: "1.0"\nkind: project\nname: {name}\ntitle: {name}\n'
        f"description: A file published on the site.\n"
        f"target:\n  url: {url}\n  type: file\n  scope: file\n"
        f"strategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def campaign(tmp_path: Path, base_url: str) -> Path:
    folder = tmp_path / "projects"
    write_project(folder, "first", f"{base_url}/file.bin")
    write_project(folder / "nested", "second", f"{base_url}/file.bin")
    (folder / ".hidden").mkdir()
    (folder / ".hidden" / "skip.yaml").write_text("not a project\n", encoding="utf-8")
    return folder


def run(*args: str, input: str | None = None) -> tuple[int, Any, str]:
    result = runner.invoke(app, ["run", *args], input=input)
    stdout = result.stdout.strip()
    document = json.loads(stdout) if stdout.startswith("{") else None
    return result.exit_code, document, result.stderr


def captures(storage: Path) -> list[Path]:
    return sorted(
        p
        for p in (storage / "collections").glob("*/projects/*/captures/*")
        if not p.name.endswith(".partial")
    )


def test_fr_prj_15_run_folder(campaign: Path, tmp_path: Path) -> None:
    storage = tmp_path / "storage"
    code, document, _ = run(str(campaign), "--storage", str(storage), "--json")
    assert code == 0, document
    assert document["exit_code"] == 0
    assert [Path(r["path"]).name for r in document["runs"]] == ["first.yaml", "second.yaml"]
    assert all(r["exit_code"] == 0 and r["capture"] for r in document["runs"])
    assert len(captures(storage)) == 2


def test_run_folder_human_output(campaign: Path, tmp_path: Path) -> None:
    result = runner.invoke(app, ["run", str(campaign), "--storage", str(tmp_path / "s")])
    assert result.exit_code == 0, result.output
    assert result.stdout.count("saved: ") == 2
    assert "2 of 2 projects passed" in result.stderr


def test_run_registered_project_by_name(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    path = write_project(tmp_path, "report", f"{base_url}/file.bin")
    code, first, _ = run(str(path), "--storage", str(storage), "--json")
    assert code == 0, first
    code, second, _ = run("report", "--storage", str(storage), "--json")
    assert code == 0, second
    assert second["manifest"]["project"]["id"] == first["manifest"]["project"]["id"]
    assert second["capture"] != first["capture"]
    assert len(captures(storage)) == 2


def test_run_unknown_name_or_empty_folder_exits_2(tmp_path: Path) -> None:
    storage = str(tmp_path / "storage")
    assert run("nothing", "--storage", storage)[0] == 2
    empty = tmp_path / "empty"
    empty.mkdir()
    code, document, _ = run(str(empty), "--storage", storage, "--json")
    assert code == 2
    assert "no project files" in document["message"]


def test_run_missing_file_still_exits_2(tmp_path: Path) -> None:
    code, document, _ = run(str(tmp_path / "nope.yaml"), "--json")
    assert code == 2
    assert "cannot read" in document["message"]


def test_folder_exit_code_shared_and_mixed(tmp_path: Path, base_url: str) -> None:
    folder = tmp_path / "projects"
    write_project(folder, "a-good", f"{base_url}/file.bin")
    write_project(folder, "b-gone", f"{base_url}/missing")
    storage = str(tmp_path / "storage")
    code, document, _ = run(str(folder), "--storage", storage, "--json", "--yes")
    codes = [r["exit_code"] for r in document["runs"]]
    assert codes[0] == 0 and codes[1] != 0
    assert code == codes[1] == document["exit_code"]

    (folder / "c-invalid.yaml").write_text('maruvan: "1.0"\nkind: project\n', encoding="utf-8")
    code, document, _ = run(str(folder), "--storage", storage, "--json", "--yes")
    assert [r["exit_code"] for r in document["runs"]][2] == 5
    assert code == 1 == document["exit_code"]


def test_aggregate_exit_code() -> None:
    def results(*codes: int) -> list[RunResult]:
        return [RunResult(code) for code in codes]

    assert aggregate_exit_code(results(0, 0)) == 0
    assert aggregate_exit_code(results(0, 3, 3)) == 3
    assert aggregate_exit_code(results(3, 8)) == 1


def test_ac_17_too_many_projects_need_yes(
    campaign: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(maruvan_core.describe.DEFAULTS, "batch_confirm_projects", 1)
    storage = tmp_path / "storage"
    code, document, _ = run(str(campaign), "--storage", str(storage), "--json")
    assert code == 2
    assert "2 projects, more than the limit of 1" in document["message"]
    assert len(document["projects"]) == 2
    assert document["estimate"] is None and document["runs"] == []
    assert not (storage / "collections").exists()

    code, document, _ = run(str(campaign), "--storage", str(storage), "--json", "--yes")
    assert code == 0, document
    assert len(captures(storage)) == 2


def test_ac_17_big_estimate_needs_yes(
    campaign: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(maruvan_core.describe.DEFAULTS, "batch_confirm_bytes", len(FILE_BODY))
    storage = tmp_path / "storage"
    code, document, _ = run(str(campaign), "--storage", str(storage), "--json")
    assert code == 2
    assert document["estimate"] == {"projects": 2, "bytes": 2 * len(FILE_BODY), "unknown": []}
    assert [plan["plan"]["strategy"] for plan in document["plans"]] == ["file.http"] * 2
    assert not (storage / "collections").exists()

    result = runner.invoke(app, ["run", str(campaign), "--storage", str(storage)])
    assert result.exit_code == 2
    assert "run again with --yes" in result.stderr

    code, document, _ = run(str(campaign), "--storage", str(storage), "--json", "--yes")
    assert code == 0, document


def test_ac_17_small_folder_needs_no_flag(campaign: Path, tmp_path: Path) -> None:
    """Below both default thresholds (20 projects, 50 GiB) a folder runs without --yes."""
    assert run(str(campaign), "--storage", str(tmp_path / "storage"), "--json")[0] == 0


def test_terminal_asks_for_confirmation(
    campaign: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(maruvan_core.describe.DEFAULTS, "batch_confirm_projects", 1)
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    storage = tmp_path / "storage"
    code, _, stderr = run(str(campaign), "--storage", str(storage), input="n\n")
    assert code == 2
    assert "nothing was run" in stderr
    assert not (storage / "collections").exists()

    code, _, stderr = run(str(campaign), "--storage", str(storage), input="y\n")
    assert code == 0, stderr
    assert len(captures(storage)) == 2


def test_json_never_asks(campaign: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FR-CLI-02: with --json the command does not prompt, even at a terminal."""
    monkeypatch.setitem(maruvan_core.describe.DEFAULTS, "batch_confirm_projects", 1)
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    code, document, _ = run(str(campaign), "--storage", str(tmp_path / "s"), "--json")
    assert code == 2 and document["runs"] == []


def test_dry_run_folder(campaign: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(maruvan_core.describe.DEFAULTS, "batch_confirm_projects", 1)
    storage = tmp_path / "storage"
    code, document, _ = run(str(campaign), "--storage", str(storage), "--dry-run", "--json")
    assert code == 0, document
    assert [r["plan"]["estimate"]["bytes"] for r in document["runs"]] == [len(FILE_BODY)] * 2
    assert not (storage / "collections").exists()
