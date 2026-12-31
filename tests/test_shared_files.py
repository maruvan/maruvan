"""What an earlier capture has too takes no new space (FR-STO-07, AC-28, ADR-0053)."""

from __future__ import annotations

import errno
import logging
import os
import random
import sqlite3
import struct
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import bagit
import pytest

import maruvan_core.relocate as relocate
import maruvan_core.sharing as sharing
from folders_fixture import S3, SOURCES, Source
from http_server import serve
from maruvan_core.diskspace import DiskSpace
from maruvan_core.errors import MaruvanError, UsageError
from maruvan_core.events import Emitter
from maruvan_core.export import capture_dirs, export_capture, iter_entities
from maruvan_core.package import PackageWriter, delete_tree
from maruvan_core.package_import import import_package
from maruvan_core.recorded import place_of
from maruvan_core.registry import discover_strategies
from maruvan_core.relocate import move_storage, plan_move
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.sharing import SHARE_ENV, SharedFiles, can_share
from maruvan_core.storage import Storage
from maruvan_core.trash import list_trash, purge, trash_capture
from maruvan_core.verify import payload_checksums, verify_capture
from windows import make_link

HERE = ["clone", "link"] if sys.platform == "darwin" else ["link"]
"""What the disk of the tests can do, and the tests can see."""
F_LOG2PHYS_EXT = 65


def place(path: Path) -> int:
    """Where the content of a file begins on the disk: two files with one place share it."""
    if not path.stat().st_size:
        return -path.stat().st_ino  # nowhere
    if sys.platform == "darwin":
        import fcntl

        with path.open("rb") as handle:
            os.fsync(handle.fileno())
            asked = struct.pack("=Iqq", 0, 4096, 0)
            return int(struct.unpack("=Iqq", fcntl.fcntl(handle, F_LOG2PHYS_EXT, asked))[2])
    return path.stat().st_ino


def payload(capture: Path) -> dict[str, Path]:
    return {path: capture / path for path, _ in payload_checksums(capture)}


def new_space(capture: Path, *earlier: Path) -> int:
    """The bytes on the disk that a capture takes and the earlier ones do not."""
    taken = {place(path) for one in earlier for path in payload(one).values()}
    files = [path for path in capture.rglob("*") if path.is_file()]
    return sum(on_disk(path) for path in files if place(path) not in taken)


def on_disk(path: Path) -> int:
    """Windows does not say how many blocks a file has."""
    found = path.stat()
    return found.st_size if sys.platform == "win32" else found.st_blocks * 512


def whole(capture: Path) -> bool:
    report = verify_capture(capture)
    assert report.valid, report.problems
    logging.getLogger("bagit").setLevel(logging.CRITICAL)
    return bool(bagit.Bag(str(capture)).validate())


def contents(capture: Path) -> dict[str, bytes]:
    """The files of the source that a capture has, by their address."""
    return {
        str(entity["native_id"]): (capture / entity["file"]["path"]).read_bytes()
        for entity in iter_entities(capture)
        if entity["kind"] == "file"
    }


def text_of(size: int, seed: int) -> bytes:
    return random.Random(seed).randbytes(size)


TREE = {
    "a.bin": text_of(3_000_000, 1),
    "b.bin": text_of(2_000_000, 2),
    "docs": {f"{n}.txt": text_of(5_000 + n, n) for n in range(20)},
    "empty.txt": b"",
}


@pytest.fixture(params=HERE)
def way(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv(SHARE_ENV, request.param)
    return str(request.param)


@pytest.fixture
def no_way(monkeypatch: pytest.MonkeyPatch) -> None:
    """A disk such as ExFAT, that has no clones and no hard links."""

    def refuse(source: Path, target: Path) -> None:
        raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP))

    monkeypatch.setattr(sharing, "_MAKE", {"clone": refuse, "link": refuse})


@pytest.fixture
def s3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[S3]:
    source = S3(tmp_path)
    with source.serve(monkeypatch):
        source.set(TREE)
        yield source


def run(source: Source, **options: Any) -> Path:
    result = source.run(**options)
    assert result.exit_code == 0 and result.capture_dir is not None, result.message
    return result.capture_dir


# --- captures -----------------------------------------------------------------------------


def test_ac_28_a_full_capture_of_an_unchanged_folder(s3: S3, way: str) -> None:
    first, second = run(s3), run(s3)
    size = sum(len(body) for body in contents(first).values())
    assert size > 5_000_000 and contents(second) == contents(first)
    assert new_space(second, first) <= size * 0.05
    assert whole(first) and whole(second)

    storage = Storage(s3.storage)
    trash_capture(storage, first)
    purge(list_trash(storage))
    assert not first.exists() and whole(second)
    # and the one that is left gives its files to the next
    third = run(s3)
    assert new_space(third, second) <= size * 0.05 and whole(third)


def test_ac_28_a_disk_without_links_has_copies(s3: S3, no_way: None) -> None:
    first, second = run(s3), run(s3)
    files = [path for path in payload(second) if path.startswith("data/files/")]
    taken = {place(path) for path in payload(first).values()}
    assert len(files) == 23
    assert not {place(second / path) for path in files if "empty" not in path} & taken
    assert contents(second) == contents(first) and whole(first) and whole(second)


@pytest.mark.parametrize("name", SOURCES)
def test_fr_sto_07_every_strategy_with_folders(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    source = SOURCES[name](tmp_path)
    with source.serve(monkeypatch):
        source.set({"a.txt": text_of(60_000, 1), "docs": {"b.txt": text_of(50_000, 2)}})
        first = run(source)
        source.set({"a.txt": text_of(60_000, 1), "docs": {"b.txt": text_of(50_000, 3)}})
        second = run(source)
    shared = {place(path) for path in payload(first).values()}
    same, other = second / "data/files/a.txt", second / "data/files/docs/b.txt"
    assert place(same) in shared and place(other) not in shared
    records = b"".join(path.read_bytes() for path in second.rglob("*.warc.gz"))
    # the file that changed is in WARC too, the other one only in files/
    assert 50_000 < len(records) < 60_000 + 50_000
    assert whole(first) and whole(second)
    assert [e["file"]["path"] for e in iter_entities(second) if e["kind"] == "file"]


def test_fr_sto_07_one_file_by_its_address(tmp_path: Path, way: str) -> None:
    file, storage = tmp_path / "project.yaml", tmp_path / "storage"
    with serve() as url:
        file.write_text(
            'maruvan: "1.0"\nkind: project\nname: file\ntitle: A file\ndescription: Test.\n'
            f"target:\n  url: {url}/file.bin\nstrategy:\n  id: file.http\n",
            encoding="utf-8",
        )
        request = RunRequest(path=file, storage_root=storage, events=Emitter(None))
        first, second = run_project(request), run_project(request)
    assert first.manifest is not None and second.manifest is not None
    assert first.capture_dir is not None and second.capture_dir is not None
    assert first.manifest["coverage"]["payload_policy"] == "both"
    assert second.manifest["coverage"]["payload_policy"] == "files-only"
    [one], [other] = (list((made.capture_dir / "data/files").iterdir()) for made in (first, second))
    assert one.name == other.name and place(one) == place(other)
    assert whole(first.capture_dir) and whole(second.capture_dir)


def test_fr_rec_04_a_policy_of_the_project_is_kept(s3: S3, way: str) -> None:
    run(s3)
    both = run(s3, payload_policy="both")
    warcs = sum(path.stat().st_size for path in both.rglob("*.warc.gz"))
    assert warcs > 5_000_000
    only = run(s3, payload_policy="warc-only")
    places = [place_of(e) for e in iter_entities(only) if e["kind"] == "file"]
    assert not (only / "data/files").exists() and all(p is not None for p in places)


def test_fr_sto_07_the_user_may_want_copies(s3: S3, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SHARE_ENV, "off")
    first, second = run(s3), run(s3)
    big = [name for name in payload(second) if name.endswith((".bin", ".warc.gz"))]
    taken = {place(path) for path in payload(first).values()}
    assert len(big) == 3 and not {place(second / name) for name in big} & taken
    assert sum(path.stat().st_size for path in second.rglob("*.warc.gz")) > 5_000_000
    assert not can_share(s3.storage)

    monkeypatch.setenv(SHARE_ENV, "copy")
    with pytest.raises(UsageError, match="auto, clone, link, off"):
        SharedFiles()


def test_fr_sto_07_a_damaged_file_is_not_given_away(s3: S3, way: str) -> None:
    first = run(s3)
    damaged = first / "data/files/a.bin"
    damaged.chmod(0o644)
    with damaged.open("r+b") as handle:
        handle.seek(300_000)
        handle.write(b"broken")
    second = run(s3)
    assert not verify_capture(first).valid and whole(second)
    assert place(second / "data/files/a.bin") != place(damaged)
    assert place(second / "data/files/b.bin") == place(first / "data/files/b.bin")
    # the newest one that has it is asked first
    third = run(s3)
    assert place(third / "data/files/a.bin") == place(second / "data/files/a.bin")
    assert whole(third)


def test_fr_sto_07_a_damaged_manifest_does_not_stop_a_capture(s3: S3, way: str) -> None:
    first = run(s3)
    manifest = first / "manifest-sha256.txt"
    manifest.chmod(0o644)
    lines = manifest.read_text(encoding="utf-8").splitlines()
    lines[:0] = ["z" * 64 + "  data/files/a.bin", "half a line"]
    manifest.write_text("\n".join(lines), encoding="utf-8")
    second = run(s3)
    assert whole(second)
    assert place(second / "data/files/a.bin") == place(first / "data/files/a.bin")
    manifest.write_bytes(b"\xff\xfe broken")
    delete_tree(second)
    assert whole(run(s3))


def test_fr_sto_07_a_full_temporary_folder_does_not_stop_a_capture(
    s3: S3, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(s3)

    def full(self: SharedFiles, folder: Path, path: str, sha256: str) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(SharedFiles, "add", full)
    second = run(s3)
    assert whole(second)
    assert sum(path.stat().st_size for path in second.rglob("*.warc.gz")) > 5_000_000


def test_fr_sto_07_the_run_says_it(s3: S3, way: str) -> None:
    told: list[str] = []
    s3.sink = lambda event: told.append(str(event.get("message")))
    run(s3)
    assert not [line for line in told if "no new space" in line]
    run(s3)
    assert [line for line in told if "no new space" in line] == [
        "an earlier capture has 22 files of this one too (5.1 MB): no new space is taken for that"
    ]


# --- files --------------------------------------------------------------------------------


def package(folder: Path, files: dict[str, bytes], earlier: SharedFiles | None = None) -> Path:
    writer = PackageWriter(folder)
    writer.earlier = earlier
    for name, body in files.items():
        writer.path(name).write_bytes(body)
    return writer.finalize(
        build_manifest=lambda artifacts: {}, project_text="", readme="", bag_info={}
    )


def test_fr_sto_07_what_is_written_into_a_file_stays_there(tmp_path: Path, way: str) -> None:
    first = package(tmp_path / "1", {"files/a": b"one" * 9000})
    writer = PackageWriter(tmp_path / "2")
    writer.earlier = SharedFiles([first])
    file = writer.path("files/a")
    file.write_bytes(b"one" * 9000)
    os.utime(file, (1_700_000_000, 1_700_000_000))
    source = first / "data/files/a"
    sha256 = dict(payload_checksums(first))["data/files/a"]
    writer.register("files/a", "file", sha256=sha256)
    # a clone at once: a large capture does not need twice its space. A link only when nobody
    # writes into the file any more
    assert (place(file) == place(source)) == (way == "clone")
    assert file.stat().st_mtime == 1_700_000_000
    with file.open("ab") as handle:
        handle.write(b"more")
    assert source.read_bytes() == b"one" * 9000 and whole(first)
    file.write_bytes(b"one" * 9000)
    writer.register("files/a", "file", sha256=sha256)
    assert (place(file) == place(source)) == (way == "clone")
    done = writer.finalize(
        build_manifest=lambda artifacts: {}, project_text="", readme="", bag_info={}
    )
    assert (done / "data/files/a").stat().st_mode & 0o777 == source.stat().st_mode & 0o777
    assert not list(done.rglob("spare")) and whole(done)
    delete_tree(first)
    assert whole(done)


def test_fr_sto_07_the_same_file_under_another_name(tmp_path: Path, way: str) -> None:
    first = package(tmp_path / "1", {"files/a": b"one" * 9000, "files/b": b"two" * 9000})
    second = package(tmp_path / "2", {"files/moved/b": b"two" * 9000}, SharedFiles([first]))
    assert place(second / "data/files/moved/b") == place(first / "data/files/b")
    # what is not there any more, or is a link to somewhere, is not taken
    for name in ("a", "b"):
        (first / "data/files" / name).chmod(0o644)  # Windows does not delete a read-only file
        (first / "data/files" / name).unlink()
    make_link(first / "data/files/a", second / "data/files/moved/b")
    third = package(
        tmp_path / "3", {"files/a": b"one" * 9000, "files/b": b"two" * 9000}, SharedFiles([first])
    )
    assert not {place(path) for path in payload(third).values()} & {
        place(second / "data/files/moved/b")
    }
    assert whole(third)


def test_fr_sto_07_only_so_many_files_are_looked_at(
    tmp_path: Path, way: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = package(tmp_path / "1", {"files/a": b"one" * 9000})
    new = package(tmp_path / "2", {"files/b": b"two" * 9000})
    monkeypatch.setattr(sharing, "MAX_FILES", 1)
    known = SharedFiles([new, old])
    sums = {**dict(payload_checksums(old)), **dict(payload_checksums(new))}
    assert known.find(sums["data/files/b"], 27_000) == new / "data/files/b"
    assert known.find(sums["data/files/a"], 27_000) is None


def test_fr_sto_07_an_error_leaves_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = package(tmp_path / "1", {"files/a": b"one" * 9000, "files/b": b"two" * 9000})
    tried: list[str] = []

    def fail(source: Path, target: Path) -> None:
        tried.append(source.name)
        target.write_bytes(b"half")
        raise OSError(errno.EMLINK, os.strerror(errno.EMLINK))  # too many links of one file

    monkeypatch.setattr(sharing, "_MAKE", {"link": fail})
    known = SharedFiles([first], ("link",))
    second = package(tmp_path / "2", {"files/a": b"one" * 9000, "files/b": b"two" * 9000}, known)
    assert whole(second) and tried == ["a", "b"]  # one that cannot be linked says nothing of others
    assert not list(tmp_path.rglob("spare"))


# --- packages that come from elsewhere ----------------------------------------------------


def test_fr_sto_07_an_imported_package(s3: S3, tmp_path: Path, way: str) -> None:
    first, second = run(s3), run(s3)
    exported = [
        export_capture(capture, "bagit", tmp_path / f"{n}.zip")
        for n, capture in enumerate((first, second))
    ]
    other = Storage(tmp_path / "other")
    strategies = {e.strategy.id: e.strategy for e in discover_strategies()}
    came = [import_package(other, path, strategies).directory for path in exported]
    size = sum(len(body) for body in contents(came[0]).values())
    assert new_space(came[1], came[0]) <= size * 0.05
    assert whole(came[0]) and whole(came[1])


def test_fr_sto_14_a_storage_on_another_disk(
    s3: S3, tmp_path: Path, way: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    captures = [run(s3), run(s3), run(s3)]
    trash_capture(Storage(s3.storage), captures.pop())
    monkeypatch.setattr(relocate, "_rename", lambda source, target: False)
    new = tmp_path / "disk" / "new"
    plan = plan_move(s3.storage, new)
    # there is room for one copy of the files, not for three
    monkeypatch.setattr(relocate, "disk_space", lambda path: DiskSpace(tmp_path, 12_000_000, 10**9))
    assert plan.bytes > 20_000_000
    monkeypatch.setenv(SHARE_ENV, "off")
    with pytest.raises(MaruvanError, match="free some space"):
        move_storage(plan)
    monkeypatch.setenv(SHARE_ENV, way)
    move_storage(plan)
    [project] = (new / "collections").glob("*/projects/*")
    first, second = capture_dirs(project)
    [thrown] = (new / "trash").glob("*/*/data")
    size = sum(len(body) for body in contents(first).values())
    assert new_space(second, first) <= size * 0.05
    assert place(thrown / "files/a.bin") == place(first / "data/files/a.bin")
    assert whole(first) and whole(second) and not list(new.rglob(f"*{relocate.PART}"))
