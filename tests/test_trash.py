"""The trash of a storage: delete, list, restore and empty (FR-STO-09)."""

from __future__ import annotations

import datetime as dt
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from http_server import serve
from maruvan_cli.app import app
from maruvan_core.catalog import Catalog
from maruvan_core.catalog.schema import captures, projects
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.storage import Storage
from maruvan_core.trash import RECORD


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture
def storage(tmp_path: Path, base_url: str) -> Path:
    """A storage with the project ``report`` and two captures of it."""
    project = tmp_path / "report.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: report\ntitle: Annual report\n'
        "description: A file on the site.\n"
        f"target:\n  url: {base_url}/file.bin\n  type: file\n  scope: file\n"
        "strategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    root = tmp_path / "storage"
    for _ in range(2):
        result = run_project(RunRequest(path=project, storage_root=root, events=Emitter(None)))
        assert result.exit_code == 0, result.message
    return root


def cli(*args: str, storage: Path, input: str | None = None) -> Any:
    return CliRunner().invoke(app, [*args, "--storage", str(storage)], input=input)


def project_dir(storage: Path) -> Path:
    return storage / "collections" / "default" / "projects" / "report"


def capture_ids(storage: Path) -> list[str]:
    folder = project_dir(storage) / "captures"
    return sorted(
        json.loads((p / "maruvan.json").read_text(encoding="utf-8"))["capture_id"]
        for p in folder.iterdir()
        if (p / "maruvan.json").exists()
    )


def catalog_captures(storage: Path) -> list[str]:
    with Catalog.open(storage) as catalog, catalog.engine.connect() as conn:
        return sorted(row[0] for row in conn.execute(select(captures.c.id)))


def catalog_projects(storage: Path) -> list[str]:
    with Catalog.open(storage) as catalog, catalog.engine.connect() as conn:
        return sorted(row[0] for row in conn.execute(select(projects.c.name)))


def test_fr_sto_09_delete_list_restore_a_capture(storage: Path) -> None:
    first, second = capture_ids(storage)
    assert catalog_captures(storage) == [first, second]

    deleted = cli("captures", "delete", first, "--json", storage=storage)
    assert deleted.exit_code == 0, deleted.output
    [item] = json.loads(deleted.stdout)["trashed"]
    assert item["kind"] == "capture" and item["capture_id"] == first
    assert item["bytes"] > 200_000 and item["files"] > 5
    assert capture_ids(storage) == [second]
    assert catalog_captures(storage) == [second]  # the catalog follows the move
    content = Path(item["path"])
    assert (content / "maruvan.json").exists() and (content.parent / RECORD).exists()

    listed = json.loads(cli("trash", "list", "--json", storage=storage).stdout)
    [entry] = listed["items"]
    assert entry["id"] == item["id"] and not entry["expired"]
    deleted_at = dt.datetime.fromisoformat(entry["deleted_at"].replace("Z", "+00:00"))
    expires_at = dt.datetime.fromisoformat(entry["expires_at"].replace("Z", "+00:00"))
    assert expires_at - deleted_at == dt.timedelta(days=30)
    assert listed["bytes"] == item["bytes"]

    restored = cli("trash", "restore", first, storage=storage)  # by the capture id
    assert restored.exit_code == 0, restored.output
    assert capture_ids(storage) == [first, second]
    assert catalog_captures(storage) == [first, second]
    assert json.loads(cli("trash", "list", "--json", storage=storage).stdout)["items"] == []


def test_fr_sto_09_emptying_needs_a_confirmation(storage: Path) -> None:
    first, second = capture_ids(storage)
    assert cli("captures", "delete", first, second, storage=storage).exit_code == 0
    trash = storage / "trash"
    assert len(list(trash.iterdir())) == 2

    refused = cli("trash", "empty", "--json", storage=storage)  # no terminal, no --yes
    assert refused.exit_code == 2
    document = json.loads(refused.stdout)
    assert "run again with --yes" in document["message"] and len(document["items"]) == 2
    assert len(list(trash.iterdir())) == 2  # nothing was deleted

    old = next(trash.iterdir())  # one item kept longer than 30 days
    record = json.loads((old / RECORD).read_text(encoding="utf-8"))
    record["deleted_at"] = "2026-01-01T00:00:00Z"
    (old / RECORD).write_text(json.dumps(record), encoding="utf-8")
    (old / "locked").mkdir()  # a read-only folder inside does not stop the deletion
    (old / "locked" / "file").write_text("x", encoding="utf-8")
    os.chmod(old / "locked", 0o555)

    expired = cli("trash", "empty", "--expired", "--yes", "--json", storage=storage)
    assert expired.exit_code == 0, expired.output
    assert json.loads(expired.stdout)["deleted"] == [old.name]
    assert not old.exists() and len(list(trash.iterdir())) == 1

    emptied = cli("trash", "empty", "--yes", storage=storage)
    assert emptied.exit_code == 0 and "deleted for good: 1 items" in emptied.stdout
    assert list(trash.iterdir()) == []


def test_fr_sto_09_delete_and_restore_a_project(storage: Path, base_url: str) -> None:
    deleted = cli("project", "delete", "report", "--json", storage=storage)
    assert deleted.exit_code == 0, deleted.output
    [item] = json.loads(deleted.stdout)["trashed"]
    assert item["kind"] == "project" and item["project_name"] == "report"
    assert not project_dir(storage).exists()
    assert not (Path(item["path"]) / ".lock").exists()
    assert catalog_projects(storage) == [] and catalog_captures(storage) == []

    assert cli("trash", "restore", "report", storage=storage).exit_code == 0  # by its name
    assert len(capture_ids(storage)) == 2
    assert catalog_projects(storage) == ["report"] and len(catalog_captures(storage)) == 2

    # a project made again under the same name takes the place: restoring is refused
    assert cli("project", "delete", "report", storage=storage).exit_code == 0
    project = storage.parent / "report.yaml"
    assert run_project(RunRequest(path=project, storage_root=storage)).exit_code == 0
    taken = cli("trash", "restore", "report", storage=storage)
    assert taken.exit_code == 6 and "exists again" in taken.stderr


def test_fr_sto_09_a_running_project_is_not_touched(storage: Path) -> None:
    first, _ = capture_ids(storage)
    with Storage.lock(project_dir(storage)):
        refused = cli("captures", "delete", first, storage=storage)
        assert refused.exit_code == 6 and "already running" in refused.stderr
        assert cli("project", "delete", "report", storage=storage).exit_code == 6
    assert len(capture_ids(storage)) == 2


def test_fr_sto_09_an_interrupted_capture_and_what_is_refused(storage: Path) -> None:
    partial = project_dir(storage) / "captures" / "20260101T000000Z-cap_PARTIAL.partial"
    partial.mkdir()
    (partial / "maruvan-resume.json").write_text('{"capture_id": "cap_PARTIAL"}', "utf-8")
    deleted = cli("captures", "delete", str(partial), "--json", storage=storage)
    assert deleted.exit_code == 0, deleted.output
    assert json.loads(deleted.stdout)["trashed"][0]["capture_id"] == "cap_PARTIAL"
    assert not partial.exists()

    by_name = cli("captures", "delete", "report", storage=storage)  # not a capture
    assert by_name.exit_code == 2 and "maruvan project delete" in by_name.stderr
    outside = cli("captures", "delete", str(storage.parent), storage=storage)
    assert outside.exit_code == 2 and "is not a capture of the storage" in outside.stderr
    unknown = cli("trash", "restore", "cap_NOTHING", storage=storage)
    assert unknown.exit_code == 2 and "is not in the trash" in unknown.stderr
