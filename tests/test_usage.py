"""What the storage takes on the disk (FR-STO-10, ADR-0070): the count, ``maruvan storage usage``
and the API of ``maruvan serve``."""

from __future__ import annotations

import errno
import json
import os
import shutil
import struct
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import Result
from typer.testing import CliRunner

from library_fixture import write_library
from maruvan_cli import app as cli_app
from maruvan_cli.serve import Interface, usages
from maruvan_core import location, usage
from maruvan_core.errors import StorageUnavailable
from maruvan_core.sharing import SharedFiles
from maruvan_core.storage import Storage
from maruvan_core.usage import kind_of, measure
from test_serve import ask, wait_for
from windows import make_link

PROJECT = "prj_01HZZZZZZZZZZZZZZZZZZZZZZZ"
FIRST, SECOND = "20270101T000000Z-cap_1", "20270102T000000Z-cap_2"
CLONES = sys.platform == "darwin"
"""The disk of the tests makes clones there, and hard links everywhere."""


def write(path: Path, size: int = 40_000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(os.urandom(size))
    return path


def takes(*paths: Path) -> int:
    return sum(usage.on_disk(path.lstat()) for path in paths)


def project(root: Path, name: str = "blog", collection: str = "default") -> Path:
    folder = root / "collections" / collection / "projects" / name
    folder.mkdir(parents=True)
    (folder / "project.yaml").write_text(f"kind: project\nid: {PROJECT}\n", encoding="utf-8")
    return folder


def count(root: Path) -> usage.Usage:
    found = measure(Storage(root))
    assert found is not None
    assert found.total.bytes == sum(one.bytes for one in found.parts.values())
    assert found.total.files == sum(one.files for one in found.parts.values())
    for group in (found.kinds.values(), found.collections.values()):
        assert sum(one.bytes for one in group) == found.parts["captures"].bytes
        assert sum(one.files for one in group) == found.parts["captures"].files
    return found


# --- what the files are ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("data/web/archive/site-00001.warc.gz", "web"),
        ("data/web/pages/pages.jsonl", "web"),
        ("data/api/requests.warc.gz", "web"),
        ("data/raw/warc/old.warc.gz", "web"),
        ("data/raw/warc/old.WACZ", "web"),
        ("data/media/film.mp4", "video"),
        ("data/media/talk.ogg", "audio"),
        ("data/files/a/b/photo.JPG", "image"),
        ("data/screenshots/page.png", "image"),
        ("data/files/report.pdf", "document"),
        ("data/files/table.csv", "document"),
        ("data/raw/mirror/paper.docx", "document"),
        ("data/files/all.zip", "archive"),
        ("data/files/all.tar.gz", "archive"),
        ("data/files/README", "other"),
        ("data/files/setup.exe", "other"),
        ("data/raw/telegram/messages.jsonl", "data"),
        ("data/raw/yt-dlp/state", "data"),
        ("data/normalized/entities.jsonl.gz", "data"),
        ("data/wiki/pages.jsonl", "data"),
        ("data/logs/job.jsonl", "data"),
        ("manifest-sha256.txt", "data"),
        (".tmp/queue.sqlite", "data"),
    ],
)
def test_fr_sto_10_the_kind_of_a_file(path: str, kind: str) -> None:
    assert kind_of(("captures", FIRST, *path.split("/"))) == kind


def test_fr_sto_10_the_kind_of_what_is_no_capture() -> None:
    assert kind_of(("project.yaml",)) == kind_of(("derived", "films", "a.mp4")) == "data"


# --- the count --------------------------------------------------------------------------------


def test_fr_sto_10_parts_kinds_collections_and_projects(tmp_path: Path) -> None:
    root = tmp_path / "storage"
    blog, wiki = project(root), project(root, "wiki", "work")
    film = write(blog / "captures" / FIRST / "data/media/film.mp4", 300_000)
    page = write(blog / "captures" / FIRST / "data/web/archive/a.warc.gz")
    half = write(wiki / "captures" / f"{SECOND}.partial" / "data/files/a.pdf")
    gone = write(root / "trash/20270101-cap_3/cap_3/data/files/a.pdf")
    index = write(root / "search/index.sqlite")
    history = write(root / f"history/{PROJECT}.sqlite")
    catalog = [write(root / name) for name in ("maruvan.db", "maruvan.db-wal", "backups/a.db")]
    mine = write(root / "notes.txt")
    make_link(blog / "captures" / "link", tmp_path)  # it leads out of the storage
    links = [path for path in [blog / "captures" / "link"] if path.is_symlink()]
    files = [path for path in root.rglob("*") if path.is_file() and not path.is_symlink()]

    found = count(root)

    assert found.total.bytes == takes(*files, *links)
    assert found.total.files == len(files) + len(links)
    assert (found.shared, found.unread) == (0, 0)
    assert found.parts["trash"].bytes == takes(gone)
    assert found.parts["derived"].bytes == takes(index, history)
    assert found.parts["catalog"].bytes == takes(*catalog)
    assert found.parts["other"].bytes == takes(mine)
    assert found.kinds["video"].bytes == takes(film)
    assert found.kinds["web"].bytes == takes(page)
    assert found.kinds["document"].bytes == takes(half)
    assert [(one.collection, one.name) for one in found.projects] == [
        ("default", "blog"),
        ("work", "wiki"),
    ]
    one, other = found.projects
    assert one.project_id == PROJECT and one.unfinished == 0
    assert other.unfinished == takes(half) < other.bytes
    assert found.disk.total > 0 and found.counted_at.endswith("Z")


def test_fr_sto_10_files_of_the_system_beside_the_folders(tmp_path: Path) -> None:
    """macOS puts ``.DS_Store`` everywhere, and ``._name`` for each name on a disk with exFAT."""
    root = tmp_path / "storage"
    blog = project(root)
    beside = write(root / "collections/.DS_Store")
    inside = [write(blog.parent / name) for name in (".DS_Store", "._blog")]
    inside.append(write(root / "collections/default/._projects"))
    found = count(root)
    assert found.unread == 0
    assert list(found.collections) == ["default"] and [one.name for one in found.projects] == [
        "blog"
    ]
    assert found.parts["other"].bytes == takes(beside)
    assert found.kinds["data"].bytes == takes(blog / "project.yaml", *inside)


@pytest.mark.parametrize("way", ["clone", "link"] if CLONES else ["link"])
def test_fr_sto_10_a_shared_file_counts_once(tmp_path: Path, way: str) -> None:
    """Captures of a project share what did not change (FR-STO-07)."""
    root = tmp_path / "storage"
    captures = project(root) / "captures"
    there = write(captures / FIRST / "data/files/a.pdf", 200_000)
    shared = SharedFiles(ways=(way,))
    shared.add(there.parent, there.name, "ab" * 32)
    half = captures / f"{SECOND}.partial" / "data/files/a.pdf"
    gone = root / "trash/20270101-cap_3/cap_3/data/files/a.pdf"
    for path in (half, gone):
        path.parent.mkdir(parents=True)
        shutil.copyfile(there, path)
    assert count(root).shared == 0  # copies
    before = count(root)
    for path in (half, gone):
        assert shared.share(path, "ab" * 32, tmp_path / "spare")

    found = count(root)

    assert found.shared == 2 * takes(there)
    assert found.total.bytes == before.total.bytes - found.shared
    assert found.total.files == before.total.files
    # emptying the trash, or dropping the interrupted capture, would give nothing back
    assert found.parts["trash"].bytes == 0 and found.projects[0].unfinished == 0
    assert found.kinds["document"].bytes == takes(there)
    there.unlink()
    found = count(root)
    assert found.projects[0].unfinished == found.kinds["document"].bytes == takes(half)
    assert found.parts["trash"].bytes == 0


@pytest.mark.skipif(not CLONES, reason="the disk of the tests has no clones")
def test_fr_sto_10_a_clone_that_was_changed_is_a_file_of_its_own(tmp_path: Path) -> None:
    root = tmp_path / "storage"
    there = write(project(root) / "captures" / FIRST / "data/files/a.pdf", 200_000)
    other = there.with_name("b.pdf")
    usage_of = count(root).total.bytes
    shared = SharedFiles(ways=("clone",))
    shared.add(there.parent, there.name, "ab" * 32)
    shutil.copyfile(there, other)
    assert shared.share(other, "ab" * 32, tmp_path / "spare")
    assert count(root).total.bytes == usage_of
    other.write_bytes(os.urandom(200_000))
    assert count(root).total.bytes == usage_of + takes(other)


def test_fr_sto_10_a_disk_without_clones_is_asked_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "storage"
    captures = project(root) / "captures"
    files = [write(captures / FIRST / f"data/files/{n}.pdf") for n in range(5)]
    os.link(files[0], captures / FIRST / "data/files/again.pdf")
    asked: list[str] = []

    def no_clones(path: str) -> int | None:
        asked.append(path)
        raise OSError(errno.ENOTSUP, "not here", path)

    monkeypatch.setattr(usage, "clone_id", no_clones)
    found = count(root)
    assert len(asked) == 1
    assert found.kinds["document"].bytes == takes(*files) and found.shared == takes(files[0])


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no fcntl")
@pytest.mark.parametrize(
    ("extents", "flags", "clone"),
    [(1, 0x2000, 7_000), (1, 0x2001, 7_000), (1, 1, None), (0, 0, None)],
)
def test_fr_sto_10_clones_of_linux(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extents: int, flags: int, clone: int | None
) -> None:
    """FIEMAP says where a file begins and whether others lie there too (linux/fiemap.h)."""
    import fcntl

    def answer(_: Any, request: int, asked: bytes) -> bytes:
        assert request == 0xC020660B and len(asked) == 32 + 56
        head = struct.pack("=QQLLLL", 0, 2**64 - 1, 0, extents, 1, 0)
        return head + struct.pack("=QQQQQLLLL", 0, 7_000, 4_096, 0, 0, flags, 0, 0, 0)

    monkeypatch.setattr(fcntl, "ioctl", answer)
    monkeypatch.setattr(sys, "platform", "linux")
    assert usage.clone_id(str(write(tmp_path / "a", 10))) == clone


def test_fr_sto_10_what_goes_away_or_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "storage"
    captures = project(root) / "captures"
    for name in ("a", "b", "c"):
        write(captures / FIRST / f"data/files/{name}/x.pdf")
    real = os.scandir

    def scan(path: Any) -> Any:
        name = Path(path).name
        if name == "a":
            raise PermissionError(errno.EACCES, "denied", str(path))
        if name == "b":  # deleted meanwhile
            raise FileNotFoundError(errno.ENOENT, "gone", str(path))
        return real(path)

    monkeypatch.setattr(usage.os, "scandir", scan)
    found = count(root)
    assert found.unread == 1 and found.kinds["document"].files == 1


def test_fr_sto_10_a_storage_that_is_new_or_goes_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "storage").mkdir()
    assert count(tmp_path / "storage").total.files == 0
    write(project(tmp_path / "storage") / "captures" / FIRST / "data/files/a.pdf")
    monkeypatch.setattr(
        usage, "StorageWatch", lambda root: _Away([None, StorageUnavailable("the disk is gone")])
    )
    with pytest.raises(StorageUnavailable, match="the disk is gone"):
        measure(Storage(tmp_path / "storage"))


class _Away:
    def __init__(self, answers: list[StorageUnavailable | None]) -> None:
        self.answers = answers

    def problem(self) -> StorageUnavailable | None:
        return self.answers.pop(0)


def test_fr_sto_10_progress_and_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(usage, "TELL_EVERY", 2)
    root = tmp_path / "storage"
    for number in range(5):
        write(root / f"trash/{number}.bin", 10)
    told: list[int] = []
    assert measure(Storage(root), progress=told.append) is not None
    assert told == [0, 2, 4]
    assert measure(Storage(root), stop=lambda: True) is None


# --- the command ------------------------------------------------------------------------------


def cli(*args: str) -> Result:
    return CliRunner().invoke(cli_app.app, list(args))


def test_fr_sto_10_the_command(tmp_path: Path) -> None:
    root = tmp_path / "storage"
    write_library(root)
    half = f"collections/work/projects/folder/captures/{SECOND}.partial/data/files/a.mp4"
    write(root / half, 3_000_000)
    result = cli("storage", "usage", "--storage", str(root), "--json")
    assert result.exit_code == 0, result.output
    found = json.loads(result.stdout)
    assert found["exit_code"] == 0 and found["storage"] == str(root)
    assert found["bytes"] == sum(one["bytes"] for one in found["parts"])
    assert found["projects"][0]["name"] == "folder"
    assert found["projects"][0]["unfinished"] == takes(root / half)
    assert {one["name"] for one in found["collections"]} == {"default", "work"}
    assert len(found["projects"]) == 4 and found["disk"]["total"] > 0

    said = cli("storage", "usage", "--storage", str(root), "--limit", "1")
    assert said.exit_code == 0
    assert "work/folder  (3.0 MB in interrupted captures)" in said.output
    assert "and 3 more" in said.output and "default/blog" not in said.output


def test_fr_sto_10_the_command_without_the_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    away = StorageUnavailable("the disk is not connected")
    monkeypatch.setattr(location, "storage_problem", lambda *_, **__: away)
    result = cli("storage", "usage", "--storage", str(tmp_path / "storage"), "--json")
    assert result.exit_code == 8 and "not connected" in json.loads(result.stdout)["message"]


# --- the API ----------------------------------------------------------------------------------


@pytest.fixture
def interface(tmp_path: Path) -> Iterator[Interface]:
    write_library(tmp_path / "storage")
    with Interface(tmp_path / "storage", verify_every=0) as running:
        yield running


def counted(interface: Interface) -> dict[str, Any]:
    def ready() -> dict[str, Any] | None:
        found = ask(interface, "GET", "/storage/usage")[1]
        return found if found["state"] in ("ready", "failed") else None

    return wait_for(ready, "the count")


def test_fr_sto_10_the_api_counts_when_something_changed(
    interface: Interface, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Semaphore(0)
    real = usages.measure

    def watched(*args: Any, **more: Any) -> Any:
        started.release()
        return real(*args, **more)

    def starts() -> bool:
        return started.acquire(blocking=False)

    monkeypatch.setattr(usages, "measure", watched)
    none = ask(interface, "GET", "/storage/usage")[1]
    assert (none["state"], none["usage"]) == ("none", None) and not starts()
    # the projects get into the catalog when the interface starts
    wait_for(lambda: len(ask(interface, "GET", "/projects")[1]["projects"]) == 4, "the projects")

    status, first = ask(interface, "POST", "/storage/usage", {})
    assert status == 202 and first["state"] in ("counting", "ready")
    found = counted(interface)
    assert found["state"] == "ready" and found["files_seen"] == found["usage"]["files"]
    assert starts()
    projects = {one["name"]: one for one in found["usage"]["projects"]}
    assert set(projects) == {"channel", "blog", "folder", "pages"}
    assert all(one["listed"] for one in projects.values())
    listed = ask(interface, "GET", f"/projects/{projects['blog']['project_id']}")[1]
    assert projects["blog"]["title"] == listed["title"]

    ask(interface, "POST", "/storage/usage", {})
    assert counted(interface)["state"] == "ready" and not starts()  # nothing changed
    ask(interface, "POST", "/storage/usage", {"again": True})
    counted(interface)
    assert starts()
    text = ask(interface, "GET", f"/projects/{projects['blog']['project_id']}/yaml")[1]
    change = {"change": {"title": "The logbook"}, "sha256": text["sha256"]}
    path = f"/projects/{projects['blog']['project_id']}"
    assert ask(interface, "PATCH", path, change)[0] == 200
    ask(interface, "POST", "/storage/usage", {})
    usage_of = counted(interface)["usage"]
    assert starts()
    assert "The logbook" in {one["title"] for one in usage_of["projects"]}
    monkeypatch.setattr(usages.time, "monotonic", lambda: 1e12)  # long after
    ask(interface, "POST", "/storage/usage", {})
    assert wait_for(starts, "another count")


def test_fr_sto_10_a_count_that_fails_keeps_the_last_one(
    interface: Interface, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask(interface, "POST", "/storage/usage", {})
    before = counted(interface)["usage"]

    def broken(*_: Any, **__: Any) -> Any:
        raise StorageUnavailable("the disk is gone")

    monkeypatch.setattr(usages, "measure", broken)
    ask(interface, "POST", "/storage/usage", {"again": True})
    found = counted(interface)
    assert found["state"] == "failed" and found["error"]["code"] == "storage"
    assert found["usage"]["counted_at"] == before["counted_at"]
    monkeypatch.undo()
    ask(interface, "POST", "/storage/usage", {})  # a failed one never holds
    assert counted(interface)["state"] == "ready"


def test_fr_sto_10_the_interface_closes_during_a_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    begun = threading.Event()

    def slow(storage: Storage, *, stop: Any, progress: Any) -> None:
        begun.set()
        while not stop():
            stopped.wait(0.01)

    stopped = threading.Event()
    monkeypatch.setattr(usages, "measure", slow)
    with Interface(tmp_path / "storage", verify_every=0) as running:
        ask(running, "POST", "/storage/usage", {})
        assert begun.wait(10)
        assert ask(running, "POST", "/storage/usage", {"again": True})[1]["state"] == "counting"
        thread = running.usages._thread
    assert thread is not None and not thread.is_alive()
