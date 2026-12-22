"""Annotations beside the captures, and packages that are read-only (FR-STO-15)."""

from __future__ import annotations

import json
import os
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import Result
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

import maruvan_schemas
import search_fixture
from http_server import serve
from maruvan_cli.app import app
from maruvan_core.annotations import find_target
from maruvan_core.catalog import CATALOG_FILE, Catalog, CatalogUnavailable, add_annotation
from maruvan_core.catalog.backup import backups_of
from maruvan_core.export import export_bagit
from maruvan_core.package import make_read_only
from maruvan_core.package_import import import_package
from maruvan_core.registry import discover_strategies
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.storage import Storage
from maruvan_core.verify import verify_capture

TEXT = "Table 3 differs from the version of March."


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture
def report(tmp_path: Path, base_url: str) -> Path:
    """A capture of the project ``report`` in ``<tmp>/storage``."""
    project = tmp_path / "report.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: report\ntitle: Annual report\n'
        "description: A file on the site.\n"
        f"target:\n  url: {base_url}/file.bin\n  type: file\n  scope: file\n"
        "strategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    result = run_project(RunRequest(path=project, storage_root=tmp_path / "storage"))
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    return result.capture_dir


@pytest.fixture
def storage(tmp_path: Path) -> Path:
    return tmp_path / "storage"


def cli(storage: Path, *args: str) -> Result:
    return CliRunner().invoke(app, [*args, "--storage", str(storage)])


def document(storage: Path, *args: str, code: int = 0) -> Any:
    result = cli(storage, *args, "--json")
    assert result.exit_code == code, result.output
    return json.loads(result.stdout)


def add(storage: Path, target: str, text: str = TEXT, *args: str) -> dict[str, Any]:
    added: dict[str, Any] = document(storage, "annotations", "add", target, text, *args)
    return dict(added["annotation"])


def listed(storage: Path, *args: str) -> list[str]:
    items = document(storage, "annotations", "list", *args)["annotations"]
    return [item["text"] for item in items]


def capture_id(path: Path) -> str:
    return str(json.loads((path / "maruvan.json").read_text(encoding="utf-8"))["capture_id"])


def snapshot(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()
    }


# --- read-only packages -------------------------------------------------------------------


def writable_files(folder: Path) -> list[str]:
    return [
        p.relative_to(folder).as_posix()
        for p in sorted(folder.rglob("*"))
        if p.is_file() and stat.S_IMODE(p.stat().st_mode) & 0o222
    ]


def test_fr_sto_15_a_finished_package_is_read_only(report: Path) -> None:
    assert writable_files(report) == []
    folders = [report, *(p for p in report.rglob("*") if p.is_dir())]
    assert all(stat.S_IMODE(p.stat().st_mode) & stat.S_IWUSR for p in folders)
    assert verify_capture(report).valid


def test_fr_sto_15_an_imported_package_is_read_only(report: Path, tmp_path: Path) -> None:
    archive = export_bagit(report, tmp_path / "report.zip")
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    imported = import_package(Storage(tmp_path / "other"), archive, strategies=strategies)
    assert writable_files(imported.directory) == []


def test_a_read_only_package_still_goes_to_the_trash_and_is_deleted(
    report: Path, storage: Path
) -> None:
    ref = capture_id(report)
    assert cli(storage, "captures", "delete", ref).exit_code == 0
    assert not report.exists()
    assert cli(storage, "trash", "restore", ref).exit_code == 0
    assert writable_files(report) == []
    assert cli(storage, "captures", "delete", ref).exit_code == 0
    assert cli(storage, "trash", "empty", "--yes").exit_code == 0
    assert list((storage / "trash").iterdir()) == []


def test_a_file_system_without_the_attribute_is_not_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "one.txt").write_text("1", encoding="utf-8")

    def refuse(self: Path, mode: int) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(Path, "chmod", refuse)
    make_read_only(tmp_path)
    assert writable_files(tmp_path) == ["one.txt"]


@pytest.mark.skipif(os.name == "nt", reason="links need a privilege on Windows")
def test_a_link_out_of_the_package_keeps_the_mode_of_its_target(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("not ours", encoding="utf-8")
    package = tmp_path / "package"
    package.mkdir()
    (package / "link.txt").symlink_to(outside)
    make_read_only(package)
    assert stat.S_IMODE(outside.stat().st_mode) & stat.S_IWUSR


# --- annotations --------------------------------------------------------------------------


def test_fr_sto_15_annotations_stay_out_of_the_package(report: Path, storage: Path) -> None:
    before = snapshot(report)
    ref = capture_id(report)
    item = add(storage, ref, TEXT, "--tag", "to-check", "--tag", "to-check", "--author", "Ann")
    assert item["target"]["kind"] == "capture"
    assert item["target"]["id"] == item["target"]["capture_id"] == ref
    assert item["target"]["title"] == "Annual report"
    assert item["target"]["project_name"] == "report"
    assert item["tags"] == ["to-check"]
    assert item["author"] == "Ann"
    assert item["in_storage"] is True
    assert snapshot(report) == before
    assert verify_capture(report).valid
    shown = cli(storage, "captures", "show", ref)
    assert item["id"] in shown.stdout
    assert TEXT in shown.stdout
    # --json stays the manifest of the package
    assert "annotations" not in document(storage, "captures", "show", ref)


def test_the_target_is_a_project_a_capture_or_an_entity(storage: Path) -> None:
    first = search_fixture.capture(storage, "channel", [search_fixture.entity("10", "one")])
    second = search_fixture.capture(
        storage,
        "channel",
        [search_fixture.entity("10", "one", title="A post"), search_fixture.entity("11", "two")],
        started="2026-02-02T03:04:05Z",
    )
    found = document(storage, "search", "two")["results"][0]
    entity = add(storage, found["entity_id"], "about the entity")
    assert entity["target"]["kind"] == "entity"
    assert entity["target"]["capture_id"] == capture_id(second)
    assert entity["target"]["native_id"] == "11"
    assert entity["target"]["url"] == "https://t.me/example/11"
    assert entity["author"] is None  # the name of the OS user is not taken
    add(storage, str(second), "about the capture")  # by its folder
    add(storage, capture_id(first), "about the first capture")
    add(storage, "channel", "about the project")
    add(storage, search_fixture.PROJECT_ID, "by the project id")

    everything = [
        "about the entity",
        "about the capture",
        "about the first capture",
        "about the project",
        "by the project id",
    ]
    assert sorted(listed(storage)) == sorted(everything)
    assert sorted(listed(storage, "channel")) == sorted(everything)
    assert sorted(listed(storage, capture_id(second))) == ["about the capture", "about the entity"]
    assert listed(storage, found["entity_id"]) == ["about the entity"]
    text = cli(storage, "annotations", "list", "channel").stdout
    assert "https://t.me/example/11" in text


def test_a_target_that_is_not_there_is_refused(report: Path, storage: Path) -> None:
    for target in ("nothing", "cap_01M8XD0VM8EYA7FJSX008WZ8Q4", "prj_01M8XD0VM8EYA7FJSX008WZ8Q4"):
        assert cli(storage, "annotations", "add", target, TEXT).exit_code == 2
    assert cli(storage, "annotations", "add", "report", "   ").exit_code == 2
    assert cli(storage, "annotations", "add", "report", TEXT, "--tag", " ").exit_code == 2
    refused = cli(storage, "annotations", "add", "report", TEXT, "--capture", capture_id(report))
    assert refused.exit_code == 2
    assert listed(storage) == []


def test_a_capture_outside_the_storage_is_refused(report: Path, tmp_path: Path) -> None:
    copy = tmp_path / "copy" / report.name
    shutil.copytree(report, copy)
    result = cli(tmp_path / "storage", "annotations", "add", str(copy), TEXT)
    assert result.exit_code == 2
    assert "is not a capture of the storage" in result.output


def test_annotations_are_changed_and_deleted(report: Path, storage: Path) -> None:
    item = add(storage, "report", TEXT, "--tag", "a")
    ref = item["id"]
    changed = document(storage, "annotations", "edit", ref, "A new text.")["annotation"]
    assert (changed["text"], changed["tags"]) == ("A new text.", ["a"])
    assert changed["created_at"] == item["created_at"]
    assert changed["updated_at"] is not None
    changed = document(storage, "annotations", "edit", ref, "--tag", "b", "--tag", "c")
    assert changed["annotation"]["tags"] == ["b", "c"]
    assert changed["annotation"]["text"] == "A new text."
    assert listed(storage, "--tag", "b") == ["A new text."]
    assert listed(storage, "--tag", "a") == []
    assert document(storage, "annotations", "edit", ref, "--no-tags")["annotation"]["tags"] == []
    assert cli(storage, "annotations", "edit", ref).exit_code == 2
    assert cli(storage, "annotations", "edit", "ann_NONE", "x").exit_code == 2

    # FR-AGT-08: without a terminal nothing is deleted until --yes
    refused = document(storage, "annotations", "delete", ref, code=2)
    assert [a["id"] for a in refused["annotations"]] == [ref]
    assert cli(storage, "annotations", "delete", ref).exit_code == 2
    assert cli(storage, "annotations", "delete", ref, "ann_NONE", "--yes").exit_code == 2
    assert listed(storage) == ["A new text."]
    assert document(storage, "annotations", "delete", ref, "--yes")["deleted"] == [ref]
    assert listed(storage) == []


def test_fr_sto_15_annotations_are_exported_to_their_own_file(
    report: Path, storage: Path, tmp_path: Path
) -> None:
    out = tmp_path / "notes" / "annotations.json"
    assert cli(storage, "annotations", "export", "-o", str(out)).exit_code == 2  # none yet
    add(storage, "report", "Отчёт за год")
    add(storage, capture_id(report), TEXT, "--tag", "to-check")
    done = document(storage, "annotations", "export", "report", "-o", str(out))
    assert (done["path"], done["annotations"]) == (str(out), 2)
    exported = json.loads(out.read_text(encoding="utf-8"))
    Draft202012Validator(maruvan_schemas.load("annotations")).validate(exported)
    assert [a["text"] for a in exported["annotations"]] == ["Отчёт за год", TEXT]
    assert "in_storage" not in exported["annotations"][0]
    document(storage, "annotations", "export", "--tag", "to-check", "-o", str(out))
    assert len(json.loads(out.read_text(encoding="utf-8"))["annotations"]) == 1
    # never into a package
    inside = report / "data" / "annotations.json"
    refused = cli(storage, "annotations", "export", "-o", str(inside))
    assert refused.exit_code == 2
    assert not inside.exists()
    assert verify_capture(report).valid


def test_annotations_outlive_reindex_rename_and_deletion(report: Path, storage: Path) -> None:
    ref = capture_id(report)
    add(storage, ref)
    assert cli(storage, "reindex").exit_code == 0
    assert cli(storage, "project", "rename", "report", "yearly").exit_code == 0
    item = document(storage, "annotations", "list", "yearly")["annotations"][0]
    assert item["target"]["project_name"] == "yearly"
    assert item["in_storage"] is True

    assert cli(storage, "captures", "delete", ref).exit_code == 0
    item = document(storage, "annotations", "list", ref)["annotations"][0]
    assert item["in_storage"] is False
    assert "not in the storage" in cli(storage, "annotations", "list").stdout
    assert cli(storage, "trash", "restore", ref).exit_code == 0
    assert document(storage, "annotations", "list", ref)["annotations"][0]["in_storage"] is True


def test_nfr_rel_02_a_catalog_with_annotations_alone_is_backed_up(storage: Path) -> None:
    path = search_fixture.capture(storage, "channel", [search_fixture.entity("10", "one")])
    with Catalog.open(storage) as catalog:
        assert backups_of(storage / CATALOG_FILE) == []  # nothing the folders do not hold
        target = find_target(Storage(storage), catalog, capture_id(path))
        add_annotation(catalog, target, TEXT)
    with Catalog.open(storage):
        assert len(backups_of(storage / CATALOG_FILE)) == 1


def test_annotations_are_not_kept_in_the_cache(storage: Path) -> None:
    search_fixture.capture(storage, "channel", [search_fixture.entity("10", "one")])
    with Catalog.open(storage) as catalog:
        target = find_target(Storage(storage), catalog, "channel")
        catalog.in_cache = True  # as for a storage on a read-only disk
        with pytest.raises(CatalogUnavailable, match="annotations are not written there"):
            add_annotation(catalog, target, TEXT)
