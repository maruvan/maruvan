"""Strategy ``import.google.takeout`` and ``target.path`` of project format 1.1."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

import bagit
import pytest
from jsonschema import Draft202012Validator

import maruvan_schemas
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import Storage
from maruvan_strategies.takeout import storage as takeout_storage
from maruvan_strategies.takeout.archive import find_parts, safe_member_path
from maruvan_strategies.takeout.services import (
    is_sidecar_name,
    parse_photo_meta,
    service_of,
    split_path,
)
from takeout_fixture import (
    DOCX,
    JPEG,
    MBOX,
    members,
    sidecar,
    write_folder,
    write_parts,
    write_tgz,
    write_zip,
)

EXPECTED = {
    "archive_browser.html",
    "Google Фото/Фото за 2024 год/IMG_0001.JPG",
    "Google Фото/Фото за 2024 год/IMG_0001.JPG.json",
    "Google Фото/Фото за 2024 год/IMG_0001-edited.JPG",
    "Google Фото/Фото за 2024 год/IMG_0002.MP4",
    "Google Фото/Фото за 2024 год/IMG_0002.MP4.supplemental-metad.json",
    "Google Фото/Поездка/metadata.json",
    "Google Фото/Поездка/IMG_0003.JPG",
    "Диск/Отчёт.docx",
    "Почта/Вся почта.mbox",
    "YouTube и YouTube Music/история/история просмотра.json",
    "Неизвестная служба/data.csv",
}


def write_project(
    directory: Path, path: str, options: str = "", *, version: str = "1.1", name: str = "takeout"
) -> Path:
    project = directory / f"{name}.yaml"
    project.write_text(
        f'maruvan: "{version}"\nkind: project\nname: {name}\ntitle: My Google account\n'
        "description: Export of a Google account.\n"
        f"target:\n  path: {path}\n"
        "strategy:\n  id: import.google.takeout\n" + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return project


def run(path: Path, storage: Path, **kwargs: Any) -> RunResult:
    return run_project(RunRequest(path=path, storage_root=storage, events=Emitter(), **kwargs))


def files_of(capture: Path) -> dict[str, bytes]:
    root = capture / "data" / "files"
    if not root.exists():
        return {}
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def entities(capture: Path) -> list[dict[str, Any]]:
    path = capture / "data" / "normalized" / "entities.jsonl.gz"
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


# --- archives and services ------------------------------------------------------------


def test_safe_member_paths() -> None:
    assert safe_member_path("Takeout/Диск/a.txt") == "Takeout/Диск/a.txt"
    assert safe_member_path("./Takeout//a.txt") == "Takeout/a.txt"
    assert safe_member_path("../evil.txt") is None
    assert safe_member_path("Takeout/../../evil.txt") is None
    assert safe_member_path("/etc/passwd") is None
    assert safe_member_path("C:\\Windows\\evil.txt") is None


def test_find_parts(tmp_path: Path) -> None:
    first, second = write_parts(tmp_path / "parts", members())
    write_zip(tmp_path / "parts" / "takeout-20240101T000000Z-001.zip", {"x": b"other export"})
    assert find_parts(first) == [first, second]
    assert len(find_parts(tmp_path / "parts")) == 3  # a folder brings every archive in it
    single = write_zip(tmp_path / "my-export.zip", members())
    assert find_parts(single) == [single]
    unpacked = write_folder(tmp_path / "unpacked", members())
    assert find_parts(unpacked) == [unpacked]


def test_services_and_sidecars() -> None:
    assert service_of("Google Фото") == service_of("Google Photos") == "photos"
    assert service_of("Диск") == service_of("Drive") == "drive"
    assert service_of("YouTube и YouTube Music") == "youtube"
    assert service_of("Неизвестная служба") == "неизвестная-служба"
    assert split_path("Takeout/Почта/a.mbox") == ("Почта", "a.mbox")
    assert split_path("Takeout/archive_browser.html") == ("", "archive_browser.html")
    assert is_sidecar_name("IMG_1.JPG.json")
    assert is_sidecar_name("IMG_1.JPG.supplemental-metadata.json")
    assert not is_sidecar_name("metadata.json")
    meta = parse_photo_meta(json.loads(sidecar("a.jpg")))
    assert meta is not None and meta.taken_at == "2024-05-01T10:00:00Z"
    assert meta.geo is None  # zeros mean no place
    assert parse_photo_meta({"title": "album"}) is None


# --- import ---------------------------------------------------------------------------


def test_import_zip(tmp_path: Path) -> None:
    archive = write_zip(tmp_path / "exports" / "takeout.zip", members())
    result = run(write_project(tmp_path, "exports/takeout.zip"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None and result.manifest
    bagit.Bag(str(capture)).validate()
    manifest = result.manifest
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    assert manifest["project"]["input_path"] == "exports/takeout.zip"
    assert "input_url" not in manifest["project"]
    assert manifest["stats"]["requests"] == 0  # nothing goes over the network
    [part] = manifest["coverage"]["source"]["parts"]
    assert part == {
        "name": "takeout.zip",
        "bytes": archive.stat().st_size,
        "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
    }
    services = manifest["coverage"]["services"]
    assert services["photos"]["files"] == 7 and services["mail"] == {"files": 1, "bytes": len(MBOX)}
    assert "неизвестная-служба" in services
    assert manifest["coverage"]["photos_with_metadata"] == 3

    saved = files_of(capture)
    assert set(saved) == EXPECTED
    assert saved["Диск/Отчёт.docx"] == DOCX

    found = entities(capture)
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in found:
        validator.validate(entity)
    by_title = {e["title"]: e for e in found}
    photo = by_title["IMG_0001.JPG"]
    assert photo["kind"] == "media"
    assert photo["created_at"] == "2024-05-01T10:00:00Z"
    assert photo["text"] == "Красная площадь"
    assert photo["extra"]["geo"] == {"latitude": 55.7539, "longitude": 37.6208, "altitude": 145.0}
    assert photo["extra"]["people"] == ["Иван"]
    assert photo["native_id"] == photo["url"] == "https://photos.google.com/photo/IMG_0001.JPG"
    assert photo["file"]["sha256"] == hashlib.sha256(JPEG).hexdigest()
    assert by_title["IMG_0001-edited.JPG"]["created_at"] == "2024-05-01T10:00:00Z"
    assert by_title["IMG_0002.MP4"]["extra"]["sidecar"].endswith("supplemental-metad.json")
    assert by_title["IMG_0003.JPG"]["kind"] == "media"
    assert by_title["IMG_0003.JPG"]["created_at"] is None
    assert not any(t.endswith(".JPG.json") for t in by_title)  # sidecars live in their media
    assert by_title["Отчёт.docx"]["kind"] == "file"
    year = by_title["Фото за 2024 год"]
    photos = by_title["Google Фото"]
    root = by_title["Google Takeout"]
    assert photo["parent_id"] == year["id"] and year["parent_id"] == photos["id"]
    assert photos["parent_id"] == root["id"] and root["parent_id"] is None
    assert by_title["archive_browser.html"]["parent_id"] == root["id"]


@pytest.mark.parametrize("layout", ["parts", "folder_of_parts", "tgz", "unpacked"])
def test_other_layouts(tmp_path: Path, layout: str) -> None:
    if layout == "parts":
        first, _ = write_parts(tmp_path / "exports", members())
        target = f"exports/{first.name}"
    elif layout == "folder_of_parts":
        write_parts(tmp_path / "exports", members())
        target = "exports"
    elif layout == "tgz":
        write_tgz(tmp_path / "exports" / "takeout.tgz", members())
        target = "exports/takeout.tgz"
    else:
        write_folder(tmp_path / "exports", members())
        target = "exports"
    result = run(write_project(tmp_path, target), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert set(files_of(result.capture_dir)) == EXPECTED
    parts = result.manifest["coverage"]["source"]["parts"]
    assert len(parts) == (2 if "parts" in layout else 1)


def test_services_and_exclude(tmp_path: Path) -> None:
    write_zip(tmp_path / "takeout.zip", members())
    options = '    services: [photos, drive]\n    exclude: ["Google Фото/Поездка/*"]\n'
    result = run(write_project(tmp_path, "takeout.zip", options), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    saved = set(files_of(result.capture_dir))
    assert "Диск/Отчёт.docx" in saved and "archive_browser.html" in saved
    assert not any(p.startswith(("Почта/", "Google Фото/Поездка/")) for p in saved)
    reasons = {s["reason"]: s["count"] for s in result.manifest["coverage"]["skipped"]}
    assert reasons == {"service": 3, "exclude": 2}


@pytest.mark.parametrize("kind", ["zip", "tgz"])
def test_paths_leaving_the_export_are_skipped(tmp_path: Path, kind: str) -> None:
    if kind == "zip":
        evil = {"../evil.txt": b"evil", "/abs.txt": b"evil"}
        write_zip(tmp_path / "in" / "takeout.zip", members(), evil)
        target = "in/takeout.zip"
    else:
        write_tgz(tmp_path / "in" / "takeout.tgz", members(), link=True)
        target = "in/takeout.tgz"
    result = run(write_project(tmp_path, target), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert not (tmp_path / "evil.txt").exists() and not (tmp_path / "in" / "evil.txt").exists()
    assert set(files_of(result.capture_dir)) == EXPECTED
    assert result.manifest["coverage"]["complete"] is False
    assert result.message and "leave the export" in result.message
    log = (result.capture_dir / "data" / "logs" / "skipped.tsv").read_text(encoding="utf-8")
    assert "skipped:unsafe_path" in log


def test_target_path_needs_format_1_1(tmp_path: Path) -> None:
    write_zip(tmp_path / "takeout.zip", members())
    result = run(write_project(tmp_path, "takeout.zip", version="1.0"), tmp_path / "storage")
    assert result.exit_code == 5
    assert any("1.1" in p.message for p in result.problems)


def test_missing_path(tmp_path: Path) -> None:
    result = run(write_project(tmp_path, "nothing.zip"), tmp_path / "storage")
    assert result.exit_code == 8
    assert result.message and "nothing.zip" in result.message


def test_target_path_needs_a_strategy(tmp_path: Path) -> None:
    write_zip(tmp_path / "takeout.zip", members())
    project = tmp_path / "takeout.yaml"
    project.write_text(
        'maruvan: "1.1"\nkind: project\nname: takeout\ntitle: T\ndescription: D.\n'
        "target:\n  path: takeout.zip\n",
        encoding="utf-8",
    )
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 2
    assert result.message and "strategy.id" in result.message


def test_not_enough_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_zip(tmp_path / "takeout.zip", members())

    class Usage:
        free = 1000

    monkeypatch.setattr(takeout_storage.shutil, "disk_usage", lambda _: Usage())
    result = run(write_project(tmp_path, "takeout.zip"), tmp_path / "storage")
    assert result.exit_code == 2
    assert result.message and "FR-JOB-09" in result.message


def test_interrupted_import_resumes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_zip(tmp_path / "takeout.zip", members())
    project = write_project(tmp_path, "takeout.zip")
    storage = tmp_path / "storage"
    original = takeout_storage._copy
    calls = {"n": 0}

    def failing_copy(stream: Any, target: Path) -> tuple[str, int]:
        calls["n"] += 1
        if calls["n"] == 4:
            target.write_bytes(b"half of a file")  # a copy cut by the stop
            raise RuntimeError("power cut")
        return original(stream, target)

    monkeypatch.setattr(takeout_storage, "_copy", failing_copy)
    with pytest.raises(RuntimeError, match="power cut"):
        run(project, storage)
    monkeypatch.undo()
    captures = Storage(storage).project_dir("default", "takeout") / "captures"
    assert len(list(captures.glob("*.partial"))) == 1

    result = run(project, storage)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    saved = files_of(result.capture_dir)
    assert set(saved) == EXPECTED  # the cut copy was overwritten, not kept beside a -1 copy
    assert saved["Google Фото/Фото за 2024 год/IMG_0001.JPG"] == JPEG
    bagit.Bag(str(result.capture_dir)).validate()


def test_dry_run(tmp_path: Path) -> None:
    write_zip(tmp_path / "takeout.zip", members())
    result = run(write_project(tmp_path, "takeout.zip"), tmp_path / "storage", dry_run=True)
    assert result.exit_code == 0
    assert result.plan is not None
    assert result.plan["parts"] == ["takeout.zip"]
    assert result.plan["services"]["photos"] == 7
    assert result.plan["estimate"]["files"] == len(EXPECTED)
    assert not (tmp_path / "storage").exists()


# --- entities from the raw layer ------------------------------------------------------


def test_fr_ent_07_names_that_were_made_safe(tmp_path: Path) -> None:
    """The names of the export are in ``raw/takeout/``: ``files/`` has safe ones."""
    folder = 'Takeout/Google Фото/Лето: "2024"'
    files = {
        f"{folder}/A?.JPG": JPEG,
        f"{folder}/A?.JPG.json": sidecar("A?.JPG", description="one"),
        f"{folder}/A*.JPG": JPEG + b"2",  # the same safe name
        f"{folder}/A*.JPG.json": sidecar("A*.JPG", description="two"),
        f"{folder}/A?.JPG(1).json": sidecar("other.JPG"),
        f"{folder}/broken.JPG.json": b"{",
    }
    write_zip(tmp_path / "takeout.zip", files)
    result = run(write_project(tmp_path, "takeout.zip"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    path = result.capture_dir / "data" / takeout_storage.FILES
    listed = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    assert [row["path"] for row in listed] == [name.removeprefix("Takeout/") for name in files]
    assert {row["part"] for row in listed} == {"takeout.zip"}
    assert listed[0]["file"] == "data/files/Google Фото/Лето_ _2024_/A_.JPG"
    assert listed[2]["file"] == "data/files/Google Фото/Лето_ _2024_/A_-1.JPG"
    found = {e["title"]: e for e in entities(result.capture_dir)}
    assert (found["A?.JPG"]["text"], found["A*.JPG"]["text"]) == ("one", "two")
    schemas = {a["path"]: a.get("schema") for a in result.manifest["artifacts"]}
    assert schemas[f"data/{takeout_storage.FILES}"] == "urn:maruvan:format:takeout-files:1.0"


def test_fr_ent_07_photos_without_metadata(tmp_path: Path) -> None:
    write_zip(tmp_path / "takeout.zip", members())
    options = "    photos_metadata: false\n"
    result = run(write_project(tmp_path, "takeout.zip", options), tmp_path / "storage")
    assert result.capture_dir, result.message
    photo = next(e for e in entities(result.capture_dir) if e["title"] == "IMG_0001.JPG")
    assert photo["created_at"] is None  # and so it is when they are rebuilt, see conftest.py
