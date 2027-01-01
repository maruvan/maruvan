"""A capture whose files cannot be written fails, and never looks complete (NFR-REL-01).

On Windows a path of more than 259 characters gives ``FileNotFoundError``; ``Disk`` does the same to
the WARC files on every system, or lets them take only so many bytes.
"""

from __future__ import annotations

import asyncio
import errno
import os
import re
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import bagit
import pytest

from breaking_server import serve_front
from browser_fixture import browser_available
from conftest import DummyStrategy
from ftp_server import FtpConfig, serve_ftp
from maruvan_core import writing as writing_module
from maruvan_core.catalog.db import Catalog
from maruvan_core.catalog.jobs import list_jobs
from maruvan_core.exitcodes import ExitCode
from maruvan_core.plugin_api import RunOutput
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.warc import WarcRecorder
from maruvan_core.warcread import saved_responses
from maruvan_core.writing import WriteFailed, why_not_written
from s3_server import S3Config, serve_s3
from test_blocks import PAGES, Site, index, serve_site
from test_blocks import run as run_site
from test_blocks import write_project as write_site
from test_broken_answers import BUCKET, answer, captures, files_of, lines, partial, run
from test_broken_answers import write_project as write_broken
from wiki_servers import FakeMediaWiki, serve_app


class Disk:
    """What the system does to the WARC files: ``closed`` ones cannot be made, and all of them
    together take ``room`` bytes."""

    def __init__(self) -> None:
        self.closed = False
        self.room: int | None = None
        self.opened = 0

    def write(self, handle: Any, data: bytes) -> int:
        if self.room is not None and len(data) > self.room:
            handle.write(data[: self.room])  # a disk takes what fits: the record is cut
            self.room = 0
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        if self.room is not None:
            self.room -= len(data)
        return int(handle.write(data))


class Handle:
    def __init__(self, handle: Any, disk: Disk) -> None:
        self.handle, self.disk = handle, disk

    def write(self, data: bytes) -> int:
        return self.disk.write(self.handle, data)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.handle, name)


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> Disk:
    disk = Disk()
    real = Path.open

    def open_file(self: Path, mode: str = "r", *args: Any, **options: Any) -> Any:
        if not self.name.endswith(".warc.gz") or "w" not in mode:
            return real(self, mode, *args, **options)
        disk.opened += 1
        if disk.closed:
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(self))
        return Handle(real(self, mode, *args, **options), disk)

    monkeypatch.setattr(Path, "open", open_file)
    return disk


# --- before the first request --------------------------------------------------------------


@pytest.mark.parametrize(
    ("strategy", "path", "kind"),
    [
        ("web.site.http", "/", "website"),
        ("web.site.browser", "/", "website"),
        ("web.page.browser", "/", "web.page"),
        ("file.http", "/report.pdf", "file"),
        ("feed.rss", "/feed.xml", "feed"),
        ("storage.s3.public", "/bucket/", "storage.s3"),
        ("cloud.nextcloud.public", "/s/Token1234567", "cloud.nextcloud"),
        ("wiki.mediawiki.api", "/", "website.mediawiki"),
        ("wiki.dokuwiki.api", "/doku.php", "website.dokuwiki"),
        ("wiki.confluence.api", "/", "website.confluence"),
        ("wiki.wikijs.graphql", "/", "website.wikijs"),
        ("wiki.xwiki.api", "/", "website.xwiki"),
        ("telegram.channel.preview", "/somechannel", "telegram.channel"),
    ],
)
def test_nothing_is_asked_when_the_warc_file_cannot_be_made(
    tmp_path: Path, disk: Disk, strategy: str, path: str, kind: str
) -> None:
    if ".browser" in strategy and not browser_available():
        pytest.skip("no browser")
    disk.closed = True
    events: list[dict[str, Any]] = []
    with serve_app(answer) as (url, _), serve_front(url) as front:
        project = write_broken(tmp_path, strategy, front.url + path, kind)
        result = run(project, events)
    assert (result.exit_code, result.error_class) == (ExitCode.ERROR, "error"), result.message
    message = result.message or ""
    # Windows also says how long the path is, when it is long
    reason = r"^cannot write .+\.warc\.gz: No such file or directory(\. The path has .+)?$"
    assert re.search(reason, message), message
    assert disk.opened == 1 and not front.requests
    assert not captures(project)  # nothing was saved: there is nothing to continue
    [finished] = [event for event in events if event["event"] == "finished"]
    assert (finished["exit_code"], finished["state"]) == (ExitCode.ERROR, "failed")
    with Catalog.open(tmp_path / "storage") as catalog:
        [job] = list_jobs(catalog)
    assert (job["state"], job["message"]) == ("failed", message)


def test_an_ftp_server_is_not_blamed(tmp_path: Path, disk: Disk) -> None:
    """The strategy takes an ``OSError`` for one of the network."""
    disk.closed = True
    with serve_ftp(FtpConfig({"pub": {"a.txt": b"a"}})) as url:
        project = write_broken(tmp_path, "storage.ftp", f"{url}/pub/", "storage.ftp")
        result = run(project)
    assert result.exit_code == ExitCode.ERROR
    assert (result.message or "").startswith("cannot write ")
    assert not captures(project)


@pytest.mark.parametrize("held", [False, True])
def test_a_capture_that_can_be_written_has_no_file_of_the_trial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    def refused(self: Path) -> None:
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(self))

    recorder = WarcRecorder(tmp_path / "archive", "test", {})
    with monkeypatch.context() as scanner:
        if held:  # another program has the new file open: Windows does not delete it then
            scanner.setattr(Path, "unlink", refused)
        recorder.try_out()
    assert len(list((tmp_path / "archive").iterdir())) == held and not recorder.files
    recorder.write_metadata("https://example.org/", {"a": "b"})
    recorder.close()
    assert [path.name[-14:] for path in recorder.files] == ["-00000.warc.gz"]
    assert list((tmp_path / "archive").iterdir()) == recorder.files


# --- in the middle -------------------------------------------------------------------------


@pytest.mark.parametrize("room", [0, 700, 6_000, 20_000])
def test_a_site_on_a_disk_that_gets_full(tmp_path: Path, disk: Disk, room: int) -> None:
    """The crawl took each page for one that it cannot read, and ended as complete. Here it stops,
    and goes on when there is room: no page is given up."""
    disk.room = room
    events: list[dict[str, Any]] = []
    with serve_site(Site()) as url:
        project = write_site(tmp_path, url)
        result = run_site(project, tmp_path, events)
        assert (result.exit_code, result.manifest) == (ExitCode.ERROR, None)
        assert (result.message or "").endswith(".warc.gz: No space left on device")
        assert any("partial capture kept" in event.get("message", "") for event in events)
        assert not [event for event in events if "No space" in event.get("message", "")][2:]

        disk.room = None
        result = run_site(project, tmp_path)
    assert (result.exit_code, (result.manifest or {})["status"]) == (0, "complete")
    assert result.capture_dir and result.manifest
    assert result.manifest["stats"]["errors"] == 0
    found = index(result.capture_dir)
    pages = {"/", *(f"/{n}" for n in range(1, PAGES))}
    assert {path for path, statuses in found.items() if statuses == ["200"]} == pages
    archive = result.capture_dir / "data" / "web" / "archive"
    saved = [
        answer.captured.url.removeprefix(url)
        for warc in sorted(archive.iterdir())
        for answer in saved_responses(warc, tmp_path)
    ]
    assert pages <= set(saved)
    bagit.Bag(str(result.capture_dir)).validate()


def test_a_wiki_on_a_disk_that_gets_full(tmp_path: Path, disk: Disk) -> None:
    disk.room = 6_000
    wiki = FakeMediaWiki()
    wiki.lag_once = False
    with serve_app(wiki) as (url, _):
        wiki.base = url
        project = write_broken(tmp_path, "wiki.mediawiki.api", url, "website.mediawiki")
        result = run(project)
        assert result.exit_code == ExitCode.ERROR
        assert "No space left on device" in (result.message or "")
        partial(project)
        disk.room = None
        result = run(project)
    assert result.exit_code == 0 and result.capture_dir, result.message
    pages = lines(result.capture_dir / "data" / "wiki" / "pages.jsonl")
    assert len(pages) == 4 and {page["status"] for page in pages} == {"ok"}


@pytest.mark.parametrize("room", [1_500, 4_000])
def test_a_folder_on_a_disk_that_gets_full(tmp_path: Path, disk: Disk, room: int) -> None:
    tree = {name: one.body for name, one in BUCKET.items()}
    with (
        serve_ftp(FtpConfig({"pub": dict(tree)})) as ftp,
        serve_s3(S3Config({"open": BUCKET})) as s3,
    ):
        for name, strategy, url in (
            ("ftp", "storage.ftp", f"{ftp}/pub/"),
            ("s3", "storage.s3.public", f"{s3}/open/"),
        ):
            disk.room = room
            (tmp_path / name).mkdir()
            project = write_broken(tmp_path / name, strategy, url, strategy.removesuffix(".public"))
            result = run(project)
            assert result.exit_code == ExitCode.ERROR
            assert "No space left on device" in (result.message or "")
            partial(project)
            disk.room = None
            result = run(project)
            assert result.exit_code == 0 and result.capture_dir, result.message
            saved = files_of(result.capture_dir)
            assert {path.rsplit("/", 1)[-1]: body for path, body in saved.items()} == tree


def test_an_answer_that_does_not_fit_on_the_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The body goes into a temporary file first. A page whose body is not there was taken for one
    that did not come."""
    real, made = tempfile.mkstemp, 0

    def mkstemp(*args: Any, **options: Any) -> tuple[int, str]:
        nonlocal made
        made += str(options.get("suffix")) == ".body"
        if made > 9:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return real(*args, **options)

    with serve_site(Site()) as url:
        project = write_site(tmp_path, url)
        with monkeypatch.context() as full:
            full.setattr(tempfile, "mkstemp", mkstemp)
            result = run_site(project, tmp_path)
        assert result.exit_code == ExitCode.ERROR
        assert (result.message or "").endswith("No space left on device")
        result = run_site(project, tmp_path)
    assert result.exit_code == 0 and result.capture_dir
    assert len([one for one in index(result.capture_dir).values() if one == ["200"]]) == PAGES


# --- whatever a strategy makes of it ---------------------------------------------------------


class Careless(DummyStrategy):
    """A strategy of a plugin that goes on after every error."""

    id = "test.careless"
    resource_types = frozenset({"website"})
    requires = ()
    rounds = 1

    async def run(self, ctx: Any, candidate: Any, options: Any) -> RunOutput:
        for _ in range(self.rounds):
            try:
                ctx.start_warc("api", prefix="t").write_metadata("https://e.org/", {"a": "b"})
            except Exception:
                await asyncio.sleep(0.01)
        return RunOutput()


class Endless(Careless):
    id = "test.endless"
    rounds = 10**9


class Misled(Careless):
    """It ends with an error of its own that came of the first one."""

    id = "test.misled"

    async def run(self, ctx: Any, candidate: Any, options: Any) -> RunOutput:
        await super().run(ctx, candidate, options)
        raise ConnectionError("the site does not answer")


@pytest.mark.parametrize("strategy", [Careless, Endless, Misled])
@pytest.mark.parametrize("room", [None, 0])
def test_no_strategy_can_hide_it(
    tmp_path: Path, disk: Disk, strategy: type[Careless], room: int | None
) -> None:
    disk.closed, disk.room = room is None, room
    project = tmp_path / "careless.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: careless\ntitle: T\ndescription: D.\n'
        f"target:\n  url: https://e.org/\n  type: website\nstrategy:\n  id: {strategy.id}\n",
        encoding="utf-8",
    )
    started = time.monotonic()
    result = run_project(
        RunRequest(
            path=project,
            storage_root=tmp_path / "storage",
            strategies={strategy.id: strategy},  # type: ignore[dict-item]
        )
    )
    assert time.monotonic() - started < 20
    assert (result.exit_code, result.manifest) == (ExitCode.ERROR, None)
    assert (result.message or "").startswith("cannot write ")


# --- the recorder ----------------------------------------------------------------------------


def record(recorder: WarcRecorder) -> None:
    recorder.write_metadata("https://example.org/", {"text": os.urandom(2_000).hex()})


def test_nothing_is_written_after_a_record_that_was_cut(tmp_path: Path, disk: Disk) -> None:
    recorder = WarcRecorder(tmp_path, "test", {})
    record(recorder)
    [path] = recorder.files
    size, disk.room = path.stat().st_size, 100
    with pytest.raises(WriteFailed, match="No space left on device") as first:
        record(recorder)
    assert isinstance(first.value.__cause__, OSError) and str(path) in str(first.value)
    disk.room = None
    with pytest.raises(WriteFailed) as again:
        record(recorder)
    assert again.value is first.value is recorder.writes.failure
    recorder.close()
    assert recorder.files == [path] and path.stat().st_size == size + 100


@pytest.mark.parametrize("end", ["close", "next file"])
def test_a_file_that_does_not_reach_the_disk_is_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    def fsync(fd: int) -> None:
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    closed: list[Path] = []
    recorder = WarcRecorder(tmp_path, "test", {}, max_file_size=1, on_close=closed.append)
    record(recorder)
    last: Callable[[], None] = recorder.close if end == "close" else lambda: record(recorder)
    with monkeypatch.context() as broken:
        broken.setattr(os, "fsync", fsync)
        with pytest.raises(WriteFailed, match="Input/output error"):
            last()
    recorder.close()
    assert not closed  # nobody is told of a finished file


# --- the message -------------------------------------------------------------------------------


def test_a_path_that_is_too_long_for_windows_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    missing = FileNotFoundError(errno.ENOENT, "No such file or directory")
    full = OSError(errno.ENOSPC, "No space left on device")
    longest, longer = Path("/" + "a" * 258), Path("/" + "a" * 259)
    if os.name != "nt":
        named = f"cannot write {longer}: No such file or directory"
        assert why_not_written(longer, missing) == named
    with monkeypatch.context() as windows:
        windows.setattr(writing_module.os, "name", "nt")
        told = [
            why_not_written(path, error)
            for path, error in ((longer, missing), (longest, missing), (longer, full))
        ]
    assert "has 260 characters" in told[0] and "up to 259" in told[0]
    assert "maruvan storage move" in told[0] and "LongPathsEnabled" in told[0]
    assert "characters" not in told[1] + told[2]
