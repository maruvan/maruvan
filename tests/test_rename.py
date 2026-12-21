"""Renaming a project: the name changes, the id and the captures stay (FR-PRJ-12)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from http_server import serve
from maruvan_cli.app import app
from maruvan_core.catalog import Catalog
from maruvan_core.catalog.schema import captures, jobs, projects
from maruvan_core.events import Emitter
from maruvan_core.rename import set_name
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import Storage, read_id


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture
def project_file(tmp_path: Path, base_url: str) -> Path:
    path = tmp_path / "report.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: report  # the annual one\ntitle: Annual report\n'
        "description: A file on the site.\n"
        f"target:\n  url: {base_url}/file.bin\n  type: file\n  scope: file\n"
        "strategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    return path


def run(path: Path, storage: Path, **kwargs: Any) -> RunResult:
    return run_project(RunRequest(path=path, storage_root=storage, events=Emitter(None), **kwargs))


def cli(*args: str, storage: Path) -> Any:
    return CliRunner().invoke(app, [*args, "--storage", str(storage)])


def projects_dir(storage: Path) -> Path:
    return storage / "collections" / "default" / "projects"


def catalog_rows(storage: Path) -> tuple[list[str], int, set[str]]:
    with Catalog.open(storage) as catalog, catalog.engine.connect() as conn:
        names = sorted(row[0] for row in conn.execute(select(projects.c.name)))
        count = len(conn.execute(select(captures.c.id)).all())
        job_names = {row[0] for row in conn.execute(select(jobs.c.project_name))}
    return names, count, job_names


def test_fr_prj_12_rename_keeps_the_id_and_the_captures(tmp_path: Path, project_file: Path) -> None:
    storage = tmp_path / "storage"
    assert run(project_file, storage).exit_code == 0
    old_dir = projects_dir(storage) / "report"
    project_id = read_id((old_dir / "project.yaml").read_text(encoding="utf-8"))

    renamed = cli(
        "project",
        "rename",
        "report",
        "annual-report",
        "--file",
        str(project_file),
        "--json",
        storage=storage,
    )
    assert renamed.exit_code == 0, renamed.output
    document = json.loads(renamed.stdout)
    assert document["project_id"] == project_id and document["old_name"] == "report"
    new_dir = projects_dir(storage) / "annual-report"
    assert not old_dir.exists() and len(list((new_dir / "captures").iterdir())) == 1
    stored = (new_dir / "project.yaml").read_text(encoding="utf-8")
    assert "name: annual-report  # the annual one" in stored  # the comment is kept
    assert read_id(stored) == project_id
    assert "name: annual-report  # the annual one" in project_file.read_text(encoding="utf-8")
    assert not (new_dir / ".lock").exists()
    assert catalog_rows(storage) == (["annual-report"], 1, {"annual-report"})

    # the renamed file runs into the same project: a second capture, no conflict
    second = run(project_file, storage)
    assert second.exit_code == 0, second.message
    assert len(list((new_dir / "captures").iterdir())) == 2
    assert not (projects_dir(storage) / "report").exists()


def test_fr_prj_12_a_file_with_the_old_name_is_stopped(tmp_path: Path, project_file: Path) -> None:
    storage = tmp_path / "storage"
    assert run(project_file, storage).exit_code == 0
    assert cli("project", "rename", "report", "annual-report", storage=storage).exit_code == 0

    stopped = run(project_file, storage)  # the file still says report
    assert stopped.exit_code == 6
    assert stopped.message and "was renamed to annual-report" in stopped.message
    assert not (projects_dir(storage) / "report").exists()

    forced = run(project_file, storage, force=True)  # a new project of that name, on purpose
    assert forced.exit_code == 0, forced.message
    assert (projects_dir(storage) / "report").is_dir()
    assert run(project_file, storage).exit_code == 0  # the old name is free again


def test_fr_prj_12_what_rename_refuses(tmp_path: Path, project_file: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    assert run(project_file, storage).exit_code == 0
    other = tmp_path / "other.yaml"
    other.write_text(
        project_file.read_text(encoding="utf-8").replace("name: report", "name: other"),
        encoding="utf-8",
    )
    assert run(other, storage).exit_code == 0

    taken = cli("project", "rename", "report", "other", storage=storage)
    assert taken.exit_code == 6 and "already has a project other" in taken.stderr
    bad = cli("project", "rename", "report", "Annual Report", storage=storage)
    assert bad.exit_code == 2 and "is not a project name" in bad.stderr
    wrong_file = cli("project", "rename", "report", "x", "--file", str(other), storage=storage)
    assert wrong_file.exit_code == 2 and "names project 'other'" in wrong_file.stderr
    with Storage.lock(projects_dir(storage) / "report"):
        running = cli("project", "rename", "report", "x", storage=storage)
        assert running.exit_code == 6 and "already running" in running.stderr
    assert (projects_dir(storage) / "report").is_dir()


def test_fr_prj_12_the_trash_follows(tmp_path: Path, project_file: Path) -> None:
    storage = tmp_path / "storage"
    assert run(project_file, storage).exit_code == 0
    capture = next((projects_dir(storage) / "report" / "captures").iterdir())
    assert cli("captures", "delete", str(capture), storage=storage).exit_code == 0
    renamed = cli("project", "rename", "report", "annual-report", "--json", storage=storage)
    assert json.loads(renamed.stdout)["trash_items"] == 1
    assert cli("trash", "restore", capture.name.split("-", 1)[1], storage=storage).exit_code == 0
    assert (projects_dir(storage) / "annual-report" / "captures" / capture.name).is_dir()


def test_set_name_keeps_the_rest() -> None:
    assert set_name("kind: project\nname: 'a'\ntitle: name: x\n", "b") == (
        "kind: project\nname: 'b'\ntitle: name: x\n"
    )
    assert json.loads(set_name('{"kind": "project", "name": "a"}', "b"))["name"] == "b"
