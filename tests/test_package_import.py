"""Packages exported on another computer come into the storage (FR-IMP-06)."""

from __future__ import annotations

import hashlib
import json
import shutil
import stat
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

import maruvan_core.diskspace as diskspace
from http_server import FILE_BODY, serve
from maruvan_cli.app import app
from maruvan_core.catalog import Catalog
from maruvan_core.catalog.schema import captures
from maruvan_core.events import Emitter
from maruvan_core.export import export_capture
from maruvan_core.package_import import STAGING
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import Storage, read_id
from maruvan_core.verify import verify_capture


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def write_project(folder: Path, url: str, name: str = "report") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.yaml"
    path.write_text(
        f'maruvan: "1.0"\nkind: project\nname: {name}\ncollection: gov\ntitle: Annual report\n'
        "description: A file on the site.\n"
        f"target:\n  url: {url}\n  type: file\n  scope: file\nstrategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    return path


def capture(path: Path, storage: Path) -> RunResult:
    result = run_project(RunRequest(path=path, storage_root=storage, events=Emitter(None)))
    assert result.exit_code == 0, result.message
    return result


class Computer:
    """The first computer: a storage with one capture and its export."""

    def __init__(self, folder: Path, url: str) -> None:
        self.storage = folder / "storage"
        self.file = write_project(folder, url)
        self.result = capture(self.file, self.storage)
        assert self.result.capture_dir is not None and self.result.manifest is not None
        self.capture = self.result.capture_dir
        self.capture_id = str(self.result.manifest["capture_id"])
        self.project_dir = self.capture.parent.parent
        self.zip = export_capture(self.capture, "bagit", folder / "report.zip")

    def project_id(self) -> str:
        found = read_id((self.project_dir / "project.yaml").read_text(encoding="utf-8"))
        assert found is not None
        return found


@pytest.fixture
def first(tmp_path: Path, base_url: str) -> Computer:
    return Computer(tmp_path / "first", f"{base_url}/file.bin")


def import_(storage: Path, *paths: Path) -> tuple[int, dict[str, Any]]:
    result = CliRunner().invoke(
        app, ["import", *map(str, paths), "--json", "--storage", str(storage)]
    )
    return result.exit_code, json.loads(result.stdout)


def nothing_left(storage: Path) -> bool:
    """No capture, no project and no unfinished copy."""
    return not storage.exists() or not [
        p for p in storage.rglob("*") if p.name == "project.yaml" or p.name.startswith(STAGING)
    ]


def rebuilt(source: Path, target: Path, changes: dict[str, bytes], *, sums: bool = True) -> Path:
    """The ZIP with files replaced or added; ``sums`` makes its checksums right again."""
    with zipfile.ZipFile(source) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    top = next(iter(files)).split("/")[0]
    files.update({f"{top}/{name}": body for name, body in changes.items()})
    if sums:
        tags = f"{top}/tagmanifest-sha256.txt"
        lines = []
        for line in files[tags].decode().splitlines():
            name = line.split("  ", 1)[1]
            lines.append(f"{hashlib.sha256(files[f'{top}/{name}']).hexdigest()}  {name}\n")
        files[tags] = "".join(lines).encode()
    with zipfile.ZipFile(target, "w") as archive:
        for name, body in files.items():
            archive.writestr(name, body)
    return target


def test_fr_imp_06_an_export_becomes_a_capture_of_the_other_storage(
    tmp_path: Path, first: Computer
) -> None:
    second = tmp_path / "second"
    code, document = import_(second, first.zip)
    assert code == 0, document
    [item] = document["packages"]
    assert item["state"] == "imported" and item["capture_id"] == first.capture_id
    assert item["project"] == {
        "id": first.project_id(),
        "name": "report",
        "collection": "gov",
        "new": True,
    }
    assert item["warnings"] == [] and item["bytes"] > len(FILE_BODY)
    imported = Path(item["capture"])
    assert imported == (second / "collections/gov/projects/report/captures" / first.capture.name)
    assert verify_capture(imported).valid
    for path in first.capture.rglob("*"):  # the same files, byte for byte
        if path.is_file():
            assert (imported / path.relative_to(first.capture)).read_bytes() == path.read_bytes()
    with Catalog.open(second) as catalog, catalog.read() as conn:
        assert conn.execute(select(captures.c.id)).scalars().all() == [first.capture_id]
    assert not list(second.glob(f"{STAGING}*"))

    code, again = import_(second, first.zip, first.capture)  # the ZIP and the folder itself
    assert code == 0 and [p["state"] for p in again["packages"]] == ["present", "present"]

    # the project goes on here: the next run adds a capture to it
    text = (second / "collections/gov/projects/report/project.yaml").read_text(encoding="utf-8")
    own = tmp_path / "own.yaml"
    own.write_text(text, encoding="utf-8")
    capture(own, second)
    assert len(list((second / "collections/gov/projects/report/captures").iterdir())) == 2


def test_fr_imp_06_captures_go_to_the_project_with_their_id(
    tmp_path: Path, first: Computer
) -> None:
    second = tmp_path / "second"
    assert import_(second, first.zip)[0] == 0
    renamed = CliRunner().invoke(
        app, ["project", "rename", "report", "annual", "--storage", str(second)]
    )
    assert renamed.exit_code == 0, renamed.output

    later = capture(first.file, first.storage)
    assert later.capture_dir is not None
    (first.project_dir / "captures" / "20260101T000000Z-cap_X.partial").mkdir()  # not a package
    code, document = import_(second, first.project_dir)  # the project folder, copied as it is
    assert code == 0, document
    assert sorted(p["state"] for p in document["packages"]) == ["imported", "present"]
    assert {p["project"]["name"] for p in document["packages"]} == {"annual"}
    folder = second / "collections/gov/projects/annual/captures"
    assert {p.name for p in folder.iterdir()} == {first.capture.name, later.capture_dir.name}


def test_fr_imp_06_a_new_project_is_made_from_its_newest_capture(
    tmp_path: Path, first: Computer
) -> None:
    text = first.file.read_text(encoding="utf-8").replace("Annual report", "Annual report 2026")
    first.file.write_text(text, encoding="utf-8")
    manifest = json.loads((first.capture / "maruvan.json").read_text(encoding="utf-8"))
    old = tmp_path / "exports" / "a-old.zip"
    old.parent.mkdir()
    manifest["started_at"] = "2020-01-02T03:04:05Z"
    rebuilt(first.zip, old, {"maruvan.json": json.dumps(manifest).encode()})
    newer = capture(first.file, first.storage)
    assert newer.capture_dir is not None
    export_capture(newer.capture_dir, "bagit", tmp_path / "exports" / "b-new.zip")

    second = tmp_path / "second"
    code, document = import_(second, tmp_path / "exports")
    assert code == 0, document
    project = second / "collections/gov/projects/report"
    assert "title: Annual report 2026" in (project / "project.yaml").read_text(encoding="utf-8")
    names = sorted(p.name for p in (project / "captures").iterdir())
    assert names == [f"20200102T030405Z-{first.capture_id}", newer.capture_dir.name]


def test_fr_imp_06_a_damaged_package_is_not_imported(tmp_path: Path, first: Computer) -> None:
    second = tmp_path / "second"
    body = next(p for p in (first.capture / "data" / "files").iterdir())
    relative = body.relative_to(first.capture).as_posix()
    changed = rebuilt(first.zip, tmp_path / "changed.zip", {relative: b"other"}, sums=False)
    code, document = import_(second, changed)
    [item] = document["packages"]
    assert code == 5 and item["state"] == "failed"
    assert "is damaged" in item["message"] and item["problems"][0]["kind"] == "changed"
    assert nothing_left(second)

    cut = tmp_path / "cut.zip"
    cut.write_bytes(first.zip.read_bytes()[:-2000])
    assert import_(second, cut)[0] == 5
    broken = bytearray(first.zip.read_bytes())
    broken[len(broken) // 2] ^= 0xFF  # inside the stored file: its CRC does not match
    cut.write_bytes(bytes(broken))
    assert import_(second, cut)[0] == 5
    assert nothing_left(second)

    # one bad package does not stop the good one; different outcomes give exit code 1
    code, document = import_(second, changed, first.zip, tmp_path / "missing.zip")
    assert code == 1
    assert sorted(p["state"] for p in document["packages"]) == ["failed", "failed", "imported"]


def with_entry(source: Path, target: Path, name: str, body: bytes, mode: int = 0o644) -> Path:
    shutil.copyfile(source, target)
    info = zipfile.ZipInfo(name)
    info.external_attr = mode << 16
    with zipfile.ZipFile(target, "a") as archive:
        archive.writestr(info, body)
    return target


@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_nfr_sec_05_an_unsafe_package_is_refused(tmp_path: Path, first: Computer) -> None:
    second = tmp_path / "second"
    top = first.capture.name
    bad = tmp_path / "bad.zip"
    for name, mode, message in (
        (f"{top}/../../evil.txt", 0o644, "leaves the package"),
        (f"{top}/data/..\\..\\evil.txt", 0o644, "leaves the package"),
        ("/evil.txt", 0o644, "more than one folder"),
        ("other/evil.txt", 0o644, "more than one folder"),
        (f"{top}/data/files/link", stat.S_IFLNK | 0o777, "is a link"),
        (f"{top}/maruvan.json", 0o644, "more than once"),
        (f"{top}/data/files/unlisted.txt", 0o644, "not in the payload manifest"),
    ):
        code, document = import_(second, with_entry(first.zip, bad, name, b"/etc/passwd", mode))
        assert code == 5, name
        assert message in document["packages"][0]["message"], name
    assert not list(tmp_path.rglob("evil.txt")) and nothing_left(second)

    if sys.platform != "win32":  # links need a privilege there
        copied = tmp_path / "copied"
        shutil.copytree(first.capture, copied)
        (copied / "data" / "files" / "link").symlink_to("/etc/passwd")
        code, document = import_(second, copied)
        assert code == 5 and "is a link" in document["packages"][0]["message"]

    # ids and names become paths: they are checked even when every checksum is right
    manifest = json.loads((first.capture / "maruvan.json").read_text(encoding="utf-8"))
    evil_id = {**manifest, "capture_id": "cap_/../../../evil"}
    text = (first.capture / "project.yaml").read_text(encoding="utf-8")
    for changes in (
        {"maruvan.json": json.dumps(evil_id).encode()},
        {"project.yaml": text.replace("name: report", "name: ../../evil").encode()},
        {"project.yaml": text.replace("collection: gov", "collection: ../evil").encode()},
    ):
        code, document = import_(second, rebuilt(first.zip, bad, changes))
        assert code == 5, changes
        assert "is not valid" in document["packages"][0]["message"]
    assert nothing_left(second) and not list(tmp_path.rglob("*evil*"))


def test_fr_imp_06_files_that_are_not_packages(tmp_path: Path, first: Computer) -> None:
    second = tmp_path / "second"
    text = tmp_path / "notes.txt"
    text.write_text("hello", encoding="utf-8")
    wacz = tmp_path / "site.wacz"
    with zipfile.ZipFile(wacz, "w") as archive:
        archive.writestr("datapackage.json", "{}")
    code, document = import_(second, text, wacz)
    assert code == 5
    for item in document["packages"]:
        assert ("is not a package of Maruvan" in item["message"]) is (item["source"] == str(text))
        assert ("has no WARC records" in item["message"]) is (item["source"] == str(wacz))
    empty = tmp_path / "empty"
    empty.mkdir()
    code, document = import_(second, empty)
    assert code == 2 and "has no Maruvan packages" in document["packages"][0]["message"]
    assert not second.exists()

    # what Finder adds to a copied folder or a ZIP made again does not matter
    copied = tmp_path / "copied"
    shutil.copytree(first.capture, copied)
    (copied / ".DS_Store").write_bytes(b"finder")
    remade = with_entry(first.zip, tmp_path / "remade.zip", "__MACOSX/._report", b"x")
    assert import_(second, copied)[0] == 0
    assert import_(tmp_path / "third", remade)[0] == 0


def test_fr_imp_06_conflicts(tmp_path: Path, first: Computer, base_url: str) -> None:
    second = tmp_path / "second"
    own = write_project(tmp_path / "here", f"{base_url}/file.bin")
    mine = capture(own, second)  # another project of the same name
    code, document = import_(second, first.zip)
    assert code == 6
    assert "maruvan project rename report NEW_NAME" in document["packages"][0]["message"]
    assert mine.capture_dir is not None
    assert [p.name for p in mine.capture_dir.parent.iterdir()] == [mine.capture_dir.name]

    third = tmp_path / "third"
    assert import_(third, first.zip)[0] == 0
    manifest = json.loads((first.capture / "maruvan.json").read_text(encoding="utf-8"))
    manifest["project"]["title"] = "Changed"
    other = rebuilt(first.zip, tmp_path / "o.zip", {"maruvan.json": json.dumps(manifest).encode()})
    code, document = import_(third, other)
    assert code == 6 and "one of them was changed" in document["packages"][0]["message"]

    later = capture(first.file, first.storage)
    assert later.capture_dir is not None
    with Storage.lock(third / "collections/gov/projects/report"):
        code, document = import_(third, later.capture_dir)
    assert code == 6 and "already running" in document["packages"][0]["message"]
    assert not list(third.glob(f"{STAGING}*"))
    assert import_(third, later.capture_dir)[0] == 0


def test_fr_imp_06_the_project_of_a_windows_computer_was_not_edited(
    tmp_path: Path, first: Computer
) -> None:
    """Text files of a package made there end their lines with ``\\r\\n``."""
    text = (first.capture / "project.yaml").read_text(encoding="utf-8")
    lines = text.replace("\n", "\r\n").encode()
    package = rebuilt(first.zip, tmp_path / "windows.zip", {"project.yaml": lines})
    second = tmp_path / "second"
    code, document = import_(second, package)
    assert code == 0, document
    stored = second / "collections/gov/projects/report/project.yaml"
    assert stored.read_text(encoding="utf-8") == text
    own = tmp_path / "own.yaml"
    own.write_text(text.replace("Annual report", "Annual report of 2026"), encoding="utf-8")
    capture(own, second)  # not "was changed since the last run"
    assert "Annual report of 2026" in stored.read_text(encoding="utf-8")


def test_fr_imp_06_masked_secrets_and_a_full_disk(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    computer = Computer(tmp_path / "first", f"{base_url}/file.bin?token=SECRET")
    second = tmp_path / "second"
    monkeypatch.setattr(diskspace, "_usage", lambda path: (1000, 10**12))
    code, document = import_(second, computer.zip)
    assert code == 2 and "FR-JOB-09" in document["packages"][0]["message"]
    assert nothing_left(second)
    monkeypatch.setattr(diskspace, "_usage", lambda path: (10**12, 10**12))

    result = CliRunner().invoke(app, ["import", str(computer.zip), "--storage", str(second)])
    assert result.exit_code == 0, result.output
    assert f"imported into gov/report (new project): {computer.capture_id}" in result.stdout
    assert "secrets replaced with <masked>" in result.stderr
    stored = second / "collections/gov/projects/report/project.yaml"
    assert "token=<masked>" in stored.read_text(encoding="utf-8")
    # the user's own file, with the secret, is the same project: it runs without a conflict
    own = computer.file.read_text(encoding="utf-8").replace(
        "kind: project\n", f"kind: project\nid: {computer.project_id()}\n"
    )
    computer.file.write_text(own, encoding="utf-8")
    capture(computer.file, second)
    assert "token=SECRET" in stored.read_text(encoding="utf-8")
