"""A file that a capture downloads and cannot write ends the run and is named, whatever saves it
(NFR-REL-01); the same command goes on without losing one (FR-JOB-06).

:class:`Disk` is a disk that gets full, or Windows with its limit for the length of a path. The
WARC files have their own tests in ``test_write_failure.py``.
"""

from __future__ import annotations

import builtins
import errno
import gzip
import io
import os
import re
import sys
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import bagit
import pytest

import http_server
import test_file_http_resume as file_http
from blog_fixture import Blog
from chats_fixture import Account, Preview
from folders_fixture import SOURCES, Source
from maruvan_core import writing as writing_module
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import Exchange
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import RunOutput
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.writing import WriteFailed, why_not_written
from maruvan_strategies.file_http import store_body
from test_broken_answers import files_of, lines, run, write_project
from test_write_failure import Careless
from wiki_servers import LOGO, FakeMediaWiki, serve_app
from windows import unplugs

FULL = os.strerror(errno.ENOSPC)
MISSING = os.strerror(errno.ENOENT)


class Disk:
    """What the system does to the files of a capture: those that ``counted`` finds take ``room``
    bytes together, a path has at most ``longest`` characters, and one that ``refused`` finds
    cannot be made."""

    def __init__(self) -> None:
        self.works()
        self.counted = r"\.part$|/data/(files|media)/"

    def works(self) -> None:
        self.room: int | None = None
        self.longest: int | None = None
        self.refused: str | None = None

    def look(self, path: Any) -> None:
        name = Path(path).as_posix()
        too_long = self.longest is not None and len(name) > self.longest
        if too_long or (self.refused is not None and re.search(self.refused, name)):
            raise FileNotFoundError(errno.ENOENT, MISSING, name)

    def write(self, handle: Any, data: Any) -> int:
        if self.room is None:
            return int(handle.write(data))
        data = bytes(data)
        if len(data) > self.room:
            handle.write(data[: self.room])  # a disk takes what fits
            handle.flush()
            self.room = 0
            raise OSError(errno.ENOSPC, FULL)
        self.room -= len(data)
        return int(handle.write(data))


class Handle:
    def __init__(self, handle: Any, disk: Disk) -> None:
        self.handle, self.disk = handle, disk

    def write(self, data: Any) -> int:
        return self.disk.write(self.handle, data)

    def fileno(self) -> int:  # shutil would let the system copy, past this class
        raise io.UnsupportedOperation("fileno")

    def __enter__(self) -> Handle:
        return self

    def __exit__(self, *exc: object) -> None:
        self.handle.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.handle, name)


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> Iterator[Disk]:
    disk = Disk()
    real_open, real_replace, real_mkdir = io.open, os.replace, os.mkdir

    def open_file(file: Any, mode: str = "r", *args: Any, **options: Any) -> Any:
        if not isinstance(file, str | Path) or not set(mode) & set("wax+"):
            return real_open(file, mode, *args, **options)
        disk.look(file)
        handle = real_open(file, mode, *args, **options)
        full = disk.room is not None and re.search(disk.counted, Path(file).as_posix())
        return Handle(handle, disk) if full else handle

    def replace(source: Any, target: Any, **options: Any) -> None:
        disk.look(target)
        real_replace(source, target, **options)

    def mkdir(path: Any, *args: Any, **options: Any) -> None:
        disk.look(path)
        real_mkdir(path, *args, **options)

    with monkeypatch.context() as system:
        system.setattr(io, "open", open_file)
        system.setattr(builtins, "open", open_file)
        system.setattr(os, "replace", replace)
        system.setattr(os, "mkdir", mkdir)
        yield disk


def failed(result: RunResult, name: str, reason: str) -> None:
    """The run says which file it cannot write, and why."""
    assert (result.exit_code, result.error_class) == (ExitCode.ERROR, "error"), result.message
    message = (result.message or "").replace("\\", "/")
    # Windows also says how long the path is, when it is long
    long = r"(\. The path has .+)?" if reason == MISSING else ""
    assert re.search(rf"^cannot write \S*{name}: {reason}{long}$", message), message
    assert result.manifest is None


def whole(result: RunResult) -> Path:
    assert result.exit_code == 0 and result.manifest and result.capture_dir, result.message
    assert result.manifest["status"] == "complete", result.manifest
    assert result.manifest["stats"].get("errors", 0) == 0
    bagit.Bag(str(result.capture_dir)).validate()
    return result.capture_dir


def kept(storage: Path) -> Path:
    [capture] = [path for path in storage.rglob("captures/*") if path.is_dir()]
    assert capture.name.endswith(".partial")
    return capture


def waits(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The run took a failure for one of the network, and tried again later."""
    return [event for event in events if event["event"] == "wait"]


# --- one file ----------------------------------------------------------------------------------

BODY = http_server.RANGE_BODY


@pytest.fixture
def base_url() -> Iterator[str]:
    with http_server.serve() as url:
        yield url


def test_the_part_of_a_file_does_not_fit(tmp_path: Path, disk: Disk, base_url: str) -> None:
    """What came is kept, and the next run asks for the rest only."""
    rule = file_http.serve_file("full")
    project = file_http.write_project(tmp_path, f"{base_url}/range/full/data.bin")
    disk.room = 1_000_000
    events: list[dict[str, Any]] = []
    failed(file_http.run(project, tmp_path / "s", events), r"\.part", FULL)
    assert not waits(events)
    [finished] = [event for event in events if event["event"] == "finished"]
    assert (finished["exit_code"], finished["state"]) == (ExitCode.ERROR, "failed")
    assert (kept(tmp_path / "s") / ".tmp" / "file.http" / "body.part").stat().st_size == 1_000_000

    disk.works()
    capture = whole(file_http.run(project, tmp_path / "s"))
    assert files_of(capture) == {"data.bin": BODY}
    assert [one["range"] for one in rule.seen] == [None, "bytes=1000000-"]


@pytest.mark.parametrize(
    ("policy", "refused", "room", "name"),
    [
        ("files-only", r"/data/files/data\.bin$", None, "/data/files/data.bin"),
        ("both", r"/data/files/data\.bin$", None, "/data/files/data.bin"),
        # room for the part, and not for its copy
        ("both", None, len(BODY) + 1000, "/data/files/data.bin"),
        # the validators and the parts of the body are in a file beside it
        ("both", r"/body\.part\.json", None, r"/body\.part\.json"),
        ("both", r"/registered\.jsonl$", None, r"/registered\.jsonl"),
    ],
)
def test_a_file_that_came_and_cannot_be_saved(
    tmp_path: Path,
    disk: Disk,
    base_url: str,
    policy: str,
    refused: str | None,
    room: int | None,
    name: str,
) -> None:
    file_http.serve_file("named")
    project = file_http.write_project(
        tmp_path, f"{base_url}/range/named/data.bin", f"    payload_policy: {policy}\n"
    )
    whole(file_http.run(project, tmp_path / "before"))  # so that only the last run is refused
    disk.refused, disk.room = refused, room
    if "registered" in name:
        # the first line is of the log of the job, before the strategy runs
        disk.refused = None
        real, written = PackageWriter.register, 0

        def register(self: PackageWriter, *args: Any, **options: Any) -> None:
            nonlocal written
            written += 1
            disk.refused = refused if written > 1 else None
            real(self, *args, **options)

        with pytest.MonkeyPatch.context() as late:
            late.setattr(PackageWriter, "register", register)
            failed(file_http.run(project, tmp_path / "s"), name, MISSING)
    else:
        failed(file_http.run(project, tmp_path / "s"), name, FULL if room else MISSING)
        assert files_of(kept(tmp_path / "s")) == {}  # a file that was cut is no file

    disk.works()
    assert files_of(whole(file_http.run(project, tmp_path / "s"))) == {"data.bin": BODY}


def test_a_saved_file_whose_record_does_not_fit(tmp_path: Path, disk: Disk, base_url: str) -> None:
    """The file is there already when the disk has no room for its record: the next run does not
    save it a second time under another name, and does not ask for it again."""
    rule = file_http.serve_file("record")
    project = file_http.write_project(
        tmp_path, f"{base_url}/range/record/data.bin", "    payload_policy: both\n"
    )
    disk.counted, disk.room = r"\.warc\.gz$", 50_000
    failed(file_http.run(project, tmp_path / "s"), r"\.warc\.gz", FULL)
    assert files_of(kept(tmp_path / "s")) == {"data.bin": BODY}
    disk.works()
    assert files_of(whole(file_http.run(project, tmp_path / "s"))) == {"data.bin": BODY}
    assert len(rule.seen) == 1


# --- folders -----------------------------------------------------------------------------------

LONG = "n" * 190
TREE: dict[str, Any] = {
    "a.txt": b"a" * 3000,
    "docs": {"b.txt": b"b" * 3000, "c.txt": b"c" * 3000, "deep": {"d.txt": b"d" * 3000}},
    "z.txt": b"z" * 3000,
}
SAVED = {
    "a.txt": b"a" * 3000,
    "docs/b.txt": b"b" * 3000,
    "docs/c.txt": b"c" * 3000,
    "docs/deep/d.txt": b"d" * 3000,
    "z.txt": b"z" * 3000,
}
FOLDERS = ("ftp", "s3", "nextcloud", "gdrive")


@contextmanager
def source(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Source]:
    found = SOURCES[name](tmp_path)
    with found.serve(monkeypatch):
        yield found


@pytest.mark.parametrize("room", [0, 1000, 7000, 13_500])
@pytest.mark.parametrize("name", FOLDERS)
def test_a_folder_on_a_disk_that_gets_full(
    tmp_path: Path, disk: Disk, monkeypatch: pytest.MonkeyPatch, name: str, room: int
) -> None:
    """``storage.ftp`` took it for a failure of the network, and gave up one file after another."""
    events: list[dict[str, Any]] = []
    with source(name, tmp_path, monkeypatch) as folder:
        folder.set(TREE)
        folder.sink = events.append
        disk.room = room
        failed(folder.run(), r"\.(txt|part)", FULL)
        assert not waits(events)
        assert files_of(kept(folder.storage)).items() <= SAVED.items()  # none of them is cut
        disk.works()
        assert files_of(whole(folder.run())) == SAVED


@pytest.mark.parametrize("policy", ["files-only", "both"])
@pytest.mark.parametrize("path", [f"{LONG}.txt", f"{LONG}/x.txt"], ids=["file", "folder"])
@pytest.mark.parametrize("name", FOLDERS)
def test_a_name_that_is_too_long_for_windows(
    tmp_path: Path, disk: Disk, monkeypatch: pytest.MonkeyPatch, name: str, path: str, policy: str
) -> None:
    """The path of the WARC file is shorter: the capture has begun when the file comes."""
    long = {LONG: {"x.txt": b"x"}} if "/" in path else {path: b"x"}
    with source(name, tmp_path, monkeypatch) as folder:
        folder.set({"a.txt": b"a" * 3000, **long})
        folder.options["payload_policy"] = policy
        disk.longest = len(str(folder.project_dir)) + 160
        failed(folder.run(), f"/data/files/{path}", MISSING)
        kept(folder.storage)
        disk.works()  # the user turned on long paths
        assert files_of(whole(folder.run())) == {"a.txt": b"a" * 3000, path: b"x"}


@unplugs
def test_the_disk_that_went_away_is_not_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The storage is not there: that is another exit code, and another thing to do (FR-STO-14)."""
    with source("s3", tmp_path, monkeypatch) as folder:
        folder.set(TREE)
        away = tmp_path / "unplugged"
        real = PackageWriter.save_file

        def save_file(self: PackageWriter, relpath: str, content: Any) -> Path:
            if relpath.endswith("c.txt"):
                folder.storage.rename(away)
            return real(self, relpath, content)

        with monkeypatch.context() as unplugged:
            unplugged.setattr(PackageWriter, "save_file", save_file)
            result = folder.run()
    assert result.exit_code == ExitCode.UNAVAILABLE, result.message
    assert not folder.storage.exists()
    kept(away)


# --- a wiki and a blog -------------------------------------------------------------------------


@pytest.mark.parametrize("encoding", [None, "gzip", "deflate"])
def test_a_file_of_a_wiki(tmp_path: Path, disk: Disk, encoding: str | None) -> None:
    wiki = FakeMediaWiki()
    wiki.lag_once = False
    if encoding is not None:
        pack: Callable[[bytes], bytes] = gzip.compress if encoding == "gzip" else zlib.compress
        wiki.files["Logo.png"] = pack(LOGO)
        wiki.file_headers = [("Content-Encoding", encoding)]
    disk.room = len(LOGO) // 2
    with serve_app(wiki) as (url, _):
        wiki.base = url
        project = write_project(tmp_path, "wiki.mediawiki.api", url, "website.mediawiki")
        failed(run(project), r"/data/files/Logo\.png", FULL)
        assert not files_of(kept(tmp_path / "storage"))
        disk.works()
        result = run(project)
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert files_of(result.capture_dir) == {"Logo.png": LOGO}
    rows = lines(result.capture_dir / "data" / "wiki" / "files.jsonl")
    assert {row["name"]: row["status"] for row in rows}["Logo.png"] == "saved"


def test_a_body_that_is_not_packed_is_no_failure_of_the_disk(tmp_path: Path) -> None:
    """``gzip`` tells of it with an ``OSError`` too."""
    body = tmp_path / "body"
    body.write_bytes(b"not packed at all")
    headers = [("Content-Encoding", "gzip")]
    exchange = Exchange("https://e.org/a", 200, "OK", "HTTP/1.1", [], headers, body, 17, "", "")
    package = PackageWriter(tmp_path / "capture")
    with pytest.raises(gzip.BadGzipFile):
        store_body(package, "files/a", exchange)
    assert package.writes.failure is None and not (package.data / "files" / "a").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="the fake wparc is a script")
def test_a_file_of_a_blog(tmp_path: Path, disk: Disk, monkeypatch: pytest.MonkeyPatch) -> None:
    """wparc downloads the files, and they are moved to their names in the capture."""
    blog = Blog(tmp_path)
    with blog.serve(monkeypatch):
        blog.put("posts/1", "media/11", "media/12", "media/13")
        for number in (11, 12, 13):
            blog.upload(f"media/{number}", b"picture %d" % number)
        blog.options |= {"download_media": True}
        disk.refused = r"/data/.*/12\.png$"
        failed(blog.run(), r"/12\.png", MISSING)
        kept(blog.storage)
        disk.works()
        capture = whole(blog.run())
    found = {path.name: path.read_bytes() for path in (capture / "data").rglob("*.png")}
    assert found == {f"{number}.png": b"picture %d" % number for number in (11, 12, 13)}


# --- Telegram ----------------------------------------------------------------------------------


def media_of(capture: Path) -> dict[str, bytes]:
    root = capture / "data" / "media"
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize(("room", "number"), [(0, 1), (12, 3), (20, 4)])
@pytest.mark.parametrize("fault", ["full", "refused"])
@pytest.mark.parametrize("kind", [Preview, Account])
def test_the_media_of_a_channel(
    tmp_path: Path,
    disk: Disk,
    monkeypatch: pytest.MonkeyPatch,
    kind: type[Preview | Account],
    fault: str,
    room: int,
    number: int,
) -> None:
    channel = kind(tmp_path)
    with channel.serve(monkeypatch):
        channel.put(1, 2, 3, 4, 5, 6)
        channel.photos = {1, 2, 3, 4}
        if isinstance(channel, Account):
            channel.show()
        expected = media_of(whole(channel.run()))
        assert len(expected) == 4
        channel.storage = tmp_path / "other"
        if fault == "full":
            disk.room = room
        else:
            disk.refused = f"/data/media/{number}(/|$)"
        failed(channel.run(), r"\S+", FULL if fault == "full" else MISSING)
        assert media_of(kept(channel.storage)).items() <= expected.items()
        disk.works()
        assert media_of(whole(channel.run())) == expected


# --- whatever a strategy makes of it -----------------------------------------------------------


class Hopeful(Careless):
    """A strategy of a plugin that takes it for an error of one file."""

    id = "test.hopeful"

    async def run(self, ctx: Any, candidate: Any, options: Any) -> RunOutput:
        for name in ("a.txt", "b.txt"):
            try:
                ctx.package.save_file(f"files/{name}", [b"first ", b"second"])
            except Exception:
                continue
        return RunOutput()


def test_no_strategy_can_hide_it(tmp_path: Path, disk: Disk) -> None:
    project = tmp_path / "hopeful.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: hopeful\ntitle: T\ndescription: D.\n'
        f"target:\n  url: https://e.org/\n  type: website\nstrategy:\n  id: {Hopeful.id}\n",
        encoding="utf-8",
    )
    disk.room = 8
    result = run_project(
        RunRequest(
            path=project,
            storage_root=tmp_path / "s",
            strategies={Hopeful.id: Hopeful},  # type: ignore[dict-item]
        )
    )
    failed(result, "/data/files/a.txt", FULL)
    assert files_of(kept(tmp_path / "s")) == {}


# --- the package -------------------------------------------------------------------------------


def test_what_ends_the_source_of_a_file_is_no_failure_of_the_disk(tmp_path: Path) -> None:
    def broken() -> Iterator[bytes]:
        yield b"beginning"
        raise ConnectionResetError("the server hung up")

    package = PackageWriter(tmp_path / "capture")
    with pytest.raises(ConnectionResetError):
        package.save_file("files/a.txt", broken())
    assert package.writes.failure is None
    assert not (package.data / "files" / "a.txt").exists()
    assert package.save_file("files/a.txt", [b"it ", b"came"]).read_bytes() == b"it came"


def test_nothing_is_saved_after_the_first_failure(tmp_path: Path, disk: Disk) -> None:
    package = PackageWriter(tmp_path / "capture")
    body = tmp_path / "body"
    body.write_bytes(b"body")
    disk.refused = r"/a\.txt$"
    with pytest.raises(WriteFailed, match=MISSING) as first:
        package.save_file("files/a.txt", body)
    disk.works()
    for save in (package.save_file, package.move_file):
        with pytest.raises(WriteFailed) as again:
            save("files/b.txt", body)
        assert again.value is first.value is package.writes.failure
    assert body.exists() and not list((package.data / "files").iterdir())


def test_a_folder_that_is_too_long_for_windows_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """A folder has a limit of its own, 12 characters below the one of a file."""
    missing = FileNotFoundError(errno.ENOENT, "The filename or extension is too long")
    longest, longer = Path("/" + "a" * 246) / "b.txt", Path("/" + "a" * 247) / "b.txt"
    with monkeypatch.context() as windows:
        windows.setattr(writing_module.os, "name", "nt")
        told = [why_not_written(path, missing) for path in (longest, longer)]
    assert "characters" not in told[0]
    assert "247 for the folder" in told[1] and "LongPathsEnabled" in told[1]
