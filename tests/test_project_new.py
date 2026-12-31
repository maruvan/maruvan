from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from conftest import DummyStrategy
from http_server import serve
from maruvan_cli.app import app
from maruvan_core.drafts import choose, draft_project, parse_set_options, slugify
from maruvan_core.errors import UsageError
from maruvan_core.project import parse_project_text, validate_project
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.storage import Storage

runner = CliRunner()


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def detection(strategies: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "input": "https://example.org/a.pdf",
        "normalized_url": "https://example.org/a.pdf",
        "candidates": [
            {
                "candidate_id": "cnd_01JDX0A1B2C3D4E5F6G7H8J9KM",
                "resource_type": "file",
                "scope": "file",
                "canonical_url": "https://example.org/a.pdf",
                "title": "Годовой отчёт 2024",
                "confidence": 0.9,
                "strategies": strategies,
            }
        ],
    }


TWO = [
    {"strategy_id": "file.http", "recommended": True, "score": 0.9},
    {"strategy_id": "file.other", "recommended": False, "score": 0.5},
]


def test_choose_single_strategy() -> None:
    assert choose(detection(TWO[:1])).strategy_id == "file.http"


def test_choose_ambiguous_needs_policy() -> None:
    with pytest.raises(UsageError, match="several strategies"):
        choose(detection(TWO))
    assert choose(detection(TWO), policy="recommended").strategy_id == "file.http"
    assert choose(detection(TWO), strategy="file.other").strategy_id == "file.other"


def test_choose_without_strategies() -> None:
    with pytest.raises(UsageError, match="no installed strategy"):
        choose(detection([]))


def test_slugify_transliterates() -> None:
    assert slugify("Годовой отчёт 2024: итоги") == "godovoy-otchet-2024-itogi"
    assert slugify("Объявление") == "obyavlenie"


def test_draft_is_valid_project() -> None:
    det = detection(TWO[:1])
    text = draft_project(
        det, choose(det), options=parse_set_options(["max_bytes=10MB"]), language="ru"
    )
    project = parse_project_text(text)
    assert project.data["name"] == "godovoy-otchet-2024"
    assert project.data["strategy"] == {"id": "file.http", "options": {"max_bytes": "10MB"}}
    assert "Черновик" in project.data["description"]
    assert text.startswith("# Created by `maruvan project new`")
    assert [p for p in validate_project(project) if p.severity == "error"] == []


def test_parse_set_options_types() -> None:
    assert parse_set_options(["a=true", "b=5", "c=[x, y]", "d=text"]) == {
        "a": True,
        "b": 5,
        "c": ["x", "y"],
        "d": "text",
    }
    with pytest.raises(UsageError):
        parse_set_options(["novalue"])


def test_cli_project_new_and_run(tmp_path: Path, base_url: str) -> None:
    out = tmp_path / "report.yaml"
    result = runner.invoke(
        app, ["project", "new", f"{base_url}/file.bin", "-o", str(out), "--json"]
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["strategy"] == "file.http"
    assert out.exists()
    run = runner.invoke(app, ["run", str(out), "--storage", str(tmp_path / "storage"), "--json"])
    assert run.exit_code == 0, run.output
    assert json.loads(run.stdout)["capture"]


def test_cli_project_new_refuses_overwrite(tmp_path: Path, base_url: str) -> None:
    out = tmp_path / "p.yaml"
    out.write_text("x", encoding="utf-8")
    result = runner.invoke(app, ["project", "new", f"{base_url}/file.bin", "-o", str(out)])
    assert result.exit_code == 6


def test_cli_project_new_creates_the_output_folder(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    out = Path("work") / "file" / "project.yaml"
    result = runner.invoke(
        app, ["project", "new", f"{base_url}/file.bin", "--name", "file", "-o", str(out), "--json"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["path"] == str(out)
    assert (tmp_path / out).exists()

    (tmp_path / "blocker").write_text("x", encoding="utf-8")
    result = runner.invoke(
        app, ["project", "new", f"{base_url}/file.bin", "-o", "blocker/project.yaml", "--json"]
    )
    assert result.exit_code == 2, result.output
    refused = f"cannot write {Path('blocker/project.yaml')}"
    assert json.loads(result.stdout)["error"].startswith(refused)


def test_cli_project_name_beside_a_project_folder(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``work/file/project.yaml`` in the current folder does not hide project ``file``."""
    monkeypatch.chdir(tmp_path)
    storage = str(tmp_path / "storage")
    out = Path("file") / "project.yaml"
    new = ["project", "new", f"{base_url}/file.bin", "--name", "file", "-o", str(out)]
    assert runner.invoke(app, new).exit_code == 0
    run = runner.invoke(app, ["run", str(out), "--storage", storage, "--json"])
    assert run.exit_code == 0, run.output
    show = runner.invoke(app, ["captures", "show", "file", "--storage", storage, "--json"])
    assert show.exit_code == 0, show.output
    assert json.loads(show.stdout)["project"]["name"] == "file"
    export = runner.invoke(
        app, ["export", "file", "--format", "jsonl", "--storage", storage, "--json"]
    )
    assert export.exit_code == 0, export.output
    queue = runner.invoke(app, ["captures", "queue", "file", "--storage", storage])
    assert queue.exit_code == 2 and "no running or interrupted crawl" in queue.output


def test_cli_detect_json(base_url: str) -> None:
    result = runner.invoke(app, ["detect", f"{base_url}/file.bin", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["candidates"][0]["resource_type"] == "file"


def write_project_without_strategy(path: Path, url: str) -> Path:
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: auto\ntitle: Auto\ndescription: Auto strategy\n'
        f"target:\n  url: {url}\n",
        encoding="utf-8",
    )
    return path


def test_run_chooses_strategy_and_records_it(tmp_path: Path, base_url: str) -> None:
    project = write_project_without_strategy(tmp_path / "auto.yaml", f"{base_url}/file.bin")
    result = run_project(
        RunRequest(path=project, storage_root=tmp_path / "storage", http_backoff=0)
    )
    assert result.exit_code == 0, result.message
    stored = Storage(tmp_path / "storage").project_dir("default", "auto") / "project.yaml"
    assert "strategy:\n  id: file.http\n" in stored.read_text(encoding="utf-8")
    assert result.manifest and result.manifest["strategy"]["id"] == "file.http"


def test_run_ambiguous_without_policy_exit_2(tmp_path: Path, base_url: str) -> None:
    from maruvan_strategies.file_http import FileHttp

    class OtherFile(DummyStrategy):
        id = "file.other"
        resource_types = frozenset({"file"})

    strategies = {FileHttp.id: FileHttp, OtherFile.id: OtherFile}
    project = write_project_without_strategy(tmp_path / "auto.yaml", f"{base_url}/file.bin")
    request = RunRequest(path=project, storage_root=tmp_path / "storage", strategies=strategies)  # type: ignore[arg-type]
    result = run_project(request)
    assert result.exit_code == 2
    assert result.message and "several strategies" in result.message
