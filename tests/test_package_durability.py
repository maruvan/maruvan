"""A crash loses nothing that was saved: fsync before the final rename (NFR-REL-01)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from maruvan_core import package as package_module
from maruvan_core import warc as warc_module
from maruvan_core.package import REGISTERED_FILE, RESUME_FILE, Artifact, PackageWriter
from maruvan_core.warc import WarcRecorder


def test_fr_job_06_a_resumed_capture_knows_the_files_saved_before(tmp_path: Path) -> None:
    writer = PackageWriter(tmp_path / "capture")
    for name in ("a.pdf", "b.pdf", "c.pdf"):
        writer.path(f"files/{name}").write_bytes(b"x")
        writer.register(f"files/{name}", "raw", None)
        writer.register(f"files/{name}", "file", "application/pdf")
    registered = writer.tmp / REGISTERED_FILE
    registered.write_bytes(registered.read_bytes()[:-9])  # a crash cut the last line

    again = PackageWriter.reopen(writer.root)
    again.register("files/a.pdf", "file", "application/pdf")
    again.path("files/d.txt").write_bytes(b"x")
    again.register("files/d.txt", "file", "text/plain")
    seen: list[Artifact] = []

    def manifest(artifacts: list[Artifact]) -> dict[str, Any]:
        seen.extend(artifacts)
        return {}

    PackageWriter.reopen(writer.root).finalize(
        build_manifest=manifest, project_text="", readme="", bag_info={}
    )
    assert [(a.path.rsplit("/", 1)[1], a.role, a.mime) for a in seen] == [
        ("a.pdf", "file", "application/pdf"),
        ("b.pdf", "file", "application/pdf"),
        ("c.pdf", "raw", None),
        ("d.txt", "file", "text/plain"),
    ]


def test_nfr_rel_01_finalize_syncs_every_file_before_the_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: list[tuple[str, str]] = []
    real_file, real_dir, real_replace = (
        package_module.fsync_file,
        package_module.fsync_dir,
        os.replace,
    )

    def sync_file(path: Path) -> None:
        steps.append(("file", path.name))
        real_file(path)

    def sync_dir(path: Path) -> None:
        steps.append(("dir", path.name))
        real_dir(path)

    def replace(src: Any, dst: Any) -> None:
        steps.append(("replace", Path(src).name))
        real_replace(src, dst)

    monkeypatch.setattr(package_module, "fsync_file", sync_file)
    monkeypatch.setattr(package_module, "fsync_dir", sync_dir)
    monkeypatch.setattr(package_module.os, "replace", replace)
    writer = PackageWriter(tmp_path / "captures" / "20261203T000000Z-cap_x")
    writer.path("files/report.pdf").write_bytes(b"%PDF-1.7")
    final = writer.finalize(
        build_manifest=lambda artifacts: {"artifacts": [a.to_dict() for a in artifacts]},
        project_text="name: x\n",
        readme="readme\n",
        bag_info={},
    )
    rename = steps.index(("replace", f"{final.name}.partial"))
    synced = {name for kind, name in steps[:rename] if kind == "file"}
    assert {p.name for p in final.rglob("*") if p.is_file()} <= synced
    assert ("dir", "captures") in steps[rename:]


def test_nfr_rel_01_windows_syncs_a_file_open_for_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.json"
    path.write_bytes(b"{}")
    synced: list[int] = []
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        os.write(fd, b"")  # as Windows does: EBADF when the file is open only for reading
        real_fsync(fd)
        synced.append(fd)

    with monkeypatch.context() as windows:
        windows.setattr(package_module.os, "name", "nt")
        windows.setattr(package_module.os, "fsync", fsync)
        package_module.fsync_file(path)
    assert synced
    assert path.read_bytes() == b"{}"


def test_nfr_rel_01_windows_leaves_out_only_read_only_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.json"
    path.write_bytes(b"{}")

    def refused(self: Path, mode: str = "r") -> None:
        raise PermissionError(13, "Permission denied", str(self))

    with monkeypatch.context() as windows:
        windows.setattr(package_module.os, "name", "nt")
        windows.setattr(Path, "open", refused)
        with pytest.raises(PermissionError):  # another program holds the file
            package_module.fsync_file(path)
        path.chmod(0o444)
        package_module.fsync_file(path)
    path.chmod(0o644)


def test_nfr_rel_01_a_read_only_file_can_be_synced(tmp_path: Path) -> None:
    path = tmp_path / "a.json"
    path.write_bytes(b"{}")
    path.chmod(0o444)
    package_module.fsync_file(path)
    path.chmod(0o644)


def test_nfr_rel_01_resume_state_is_replaced_atomically(tmp_path: Path) -> None:
    writer = PackageWriter(tmp_path / "cap")
    writer.write_resume_state({"step": 1})
    writer.write_resume_state({"step": 2})
    assert json.loads((writer.root / RESUME_FILE).read_text(encoding="utf-8")) == {"step": 2}
    assert not (writer.root / f"{RESUME_FILE}.tmp").exists()


def test_nfr_rel_01_warc_files_are_synced_when_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        calls.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(warc_module.os, "fsync", fsync)
    recorder = WarcRecorder(tmp_path / "web", "web", {"software": "test"})
    recorder.write_metadata("https://example.org/", {"note": "x"})
    recorder.close()
    assert calls
