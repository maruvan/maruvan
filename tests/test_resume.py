from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, ClassVar

import bagit
import pytest
from pydantic import BaseModel
from warcio.archiveiterator import ArchiveIterator

from http_server import serve
from maruvan_core.diskspace import DiskGuard
from maruvan_core.errors import Blocked
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import Assessment, Capability, ResourceCandidate, RunOutput
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.storage import Storage
from maruvan_core.warc import WarcRecorder, repair_warc

pytestmark_signals = pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX signals (SIGKILL, SIGTERM handling)"
)

SLOW = "network:\n  per_host_rps: 12\n  per_host_connections: 1\n"
OPTIONS = "    max_query_variants: 2\n    concurrency: 1\n"


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def write_project(tmp_path: Path, url: str, options: str = OPTIONS) -> Path:
    path = tmp_path / "site.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: resumable\ntitle: Resumable\n'
        f"description: Resume test.\ntarget:\n  url: {url}/site/\n{SLOW}"
        f"strategy:\n  id: web.site.http\n  options:\n{options}",
        encoding="utf-8",
    )
    return path


def captures(storage: Path) -> Path:
    return Storage(storage).project_dir("default", "resumable") / "captures"


def start_and_stop(
    project: Path, storage: Path, sig: int, preexec_fn: Callable[[], object] | None = None
) -> subprocess.CompletedProcess[str] | int:
    """Start `maruvan run` in a subprocess and stop it once it has written some WARC data."""
    process = subprocess.Popen(
        [sys.executable, "-m", "maruvan_cli", "run", str(project), "--storage", str(storage)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        preexec_fn=preexec_fn,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        warcs = list(captures(storage).glob("*.partial/data/web/archive/*.warc.gz"))
        if warcs and warcs[0].stat().st_size > 3000:
            break
        time.sleep(0.05)
    else:
        process.kill()
        pytest.fail("the crawl did not start in time")
    os.kill(process.pid, sig)
    return process.wait(timeout=20)


def crawled_paths(capture: Path) -> set[str]:
    lines = (capture / "data/web/indexes/index.cdxj").read_text(encoding="utf-8").splitlines()
    return {json.loads(line.split(" ", 2)[2])["url"].split("/", 3)[3] for line in lines}


@pytestmark_signals
def test_kill_9_then_resume(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    storage = tmp_path / "storage"
    start_and_stop(project, storage, signal.SIGKILL)
    partials = list(captures(storage).glob("*.partial"))
    assert len(partials) == 1

    result = run_project(RunRequest(path=project, storage_root=storage, http_backoff=0))
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.capture_dir.name == partials[0].name.removesuffix(
        ".partial"
    )
    assert not list(captures(storage).glob("*.partial"))
    bagit.Bag(str(result.capture_dir)).validate()
    paths = crawled_paths(result.capture_dir)
    for page in ["site/", "site/page1", "site/page5", "site/from-sitemap", "site/style.css"]:
        assert page in paths
    warcs = sorted((result.capture_dir / "data/web/archive").glob("*.warc.gz"))
    assert len(warcs) >= 2  # the resumed run writes a new file, the old one is repaired
    for warc in warcs:
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                record.content_stream().read()


@pytestmark_signals
def test_sigterm_keeps_state(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    storage = tmp_path / "storage"
    code = start_and_stop(project, storage, signal.SIGTERM)
    assert code == 130
    [partial] = captures(storage).glob("*.partial")
    assert (partial / "maruvan-resume.json").exists()
    result = run_project(RunRequest(path=project, storage_root=storage, http_backoff=0))
    assert result.exit_code == 0, result.message


@pytestmark_signals
def test_sigterm_stops_a_run_that_ignores_sigint(tmp_path: Path, base_url: str) -> None:
    # background jobs of shell scripts start with SIGINT ignored
    project = write_project(tmp_path, base_url)
    storage = tmp_path / "storage"
    code = start_and_stop(
        project,
        storage,
        signal.SIGTERM,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN),
    )
    assert code == 130
    assert len(list(captures(storage).glob("*.partial"))) == 1


@pytestmark_signals
def test_fresh_starts_over(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    storage = tmp_path / "storage"
    start_and_stop(project, storage, signal.SIGKILL)
    result = run_project(RunRequest(path=project, storage_root=storage, http_backoff=0, fresh=True))
    assert result.exit_code == 0
    assert len(list(captures(storage).glob("*.abandoned"))) == 1


@pytestmark_signals
def test_changed_options_do_not_resume(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    storage = tmp_path / "storage"
    start_and_stop(project, storage, signal.SIGKILL)
    write_project(tmp_path, base_url, OPTIONS + "    max_pages: 50\n")
    result = run_project(RunRequest(path=project, storage_root=storage, http_backoff=0))
    assert result.exit_code == 0
    assert len(list(captures(storage).glob("*.abandoned"))) == 1


def test_repair_warc_cuts_broken_tail(tmp_path: Path) -> None:
    recorder = WarcRecorder(tmp_path, "t", {"software": "test"})
    for name in ("a", "b"):
        recorder.write_exchange(
            method="GET",
            url=f"http://example.org/{name}",
            request_headers=[],
            status=200,
            reason="OK",
            http_version="HTTP/1.1",
            response_headers=[("Content-Type", "text/plain")],
            payload=io.BytesIO(b"x" * 1000),
            payload_length=1000,
        )
    recorder.close()
    [path] = recorder.files
    data = path.read_bytes()
    path.write_bytes(data[: len(data) - 200])  # simulate a kill in the middle of the last record
    removed = repair_warc(path)
    assert removed > 0
    with path.open("rb") as fh:
        uris = [r.rec_headers.get_header("WARC-Target-URI") for r in ArchiveIterator(fh)]
    assert uris[-1] == "http://example.org/b" or uris[-1] == "http://example.org/a"
    assert repair_warc(path) == 0


class NoOptions(BaseModel):
    pass


class BlockedOnce:
    """Saves one file, then is blocked; the next run, if it resumes, saves the second one."""

    id: ClassVar[str] = "test.blocked_once"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {"en": "Blocked once"}
    description: ClassVar[dict[str, str]] = {"en": "Test strategy"}
    resource_types: ClassVar[frozenset[str]] = frozenset({"website"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    Options: ClassVar[type[BaseModel]] = NoOptions
    blocked: ClassVar[bool] = True

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        return Assessment(applicable=True, score=0.9)

    async def estimate(self, ctx: Any, candidate: ResourceCandidate, options: Any) -> Any:
        return {}

    async def run(self, ctx: Any, candidate: ResourceCandidate, options: Any) -> RunOutput:
        package = ctx.require_package()
        if type(self).blocked:
            package.path("files/first.txt").write_text("1", encoding="utf-8")
            raise Blocked("HTTP 429: the source limits requests; try again later")
        package.path("files/second.txt").write_text("2", encoding="utf-8")
        return RunOutput()


class BlockedOnceOnly(BlockedOnce):
    id: ClassVar[str] = "test.blocked_once_only"
    capabilities: ClassVar[frozenset[Capability]] = frozenset()


@pytest.mark.parametrize("cls", [BlockedOnce, BlockedOnceOnly])
def test_fr_job_07_blocked_keeps_state_of_resumable_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cls: type[BlockedOnce]
) -> None:
    project = tmp_path / "blocked.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: resumable\ntitle: Blocked\n'
        "description: Test.\ntarget:\n  url: https://example.org/\n"
        f"strategy:\n  id: {cls.id}\n",
        encoding="utf-8",
    )
    storage = tmp_path / "storage"
    logs: list[str] = []

    def run() -> Any:
        return run_project(
            RunRequest(
                path=project,
                storage_root=storage,
                events=Emitter(lambda event: logs.append(str(event.get("message")))),
                strategies={cls.id: cls},  # type: ignore[dict-item]
            )
        )

    result = run()
    assert result.exit_code == ExitCode.BLOCKED
    partials = list(captures(storage).glob("*.partial"))
    resumable = "resumable" in cls.capabilities
    # only a resumable strategy can continue: the others keep nothing (FR-JOB-06)
    assert len(partials) == int(resumable)
    assert any("again later to resume" in line for line in logs) == resumable

    monkeypatch.setattr(cls, "blocked", False)
    result = run()
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert (result.capture_dir / "data/files/second.txt").exists()
    # the resumed capture keeps what the blocked run saved; a new one starts afresh
    assert (result.capture_dir / "data/files/first.txt").exists() == resumable
    if resumable:
        assert result.capture_dir.name == partials[0].name.removesuffix(".partial")


def test_ac_04_a_capture_that_only_was_not_closed_is_closed_by_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also for a strategy that cannot resume: it does not run again."""
    runs: list[str] = []

    class Once(BlockedOnceOnly):
        async def run(self, ctx: Any, candidate: ResourceCandidate, options: Any) -> RunOutput:
            runs.append(ctx.capture_id)
            package = ctx.require_package()
            package.path("files/first.txt").write_text("1", encoding="utf-8")
            package.register("files/first.txt", "file", "text/plain")
            return RunOutput(
                stats={"files": 1, "requests": 3},
                coverage={"complete": True, "source": "https://example.org/?token=SECRET"},
                message="done",
                software=[{"name": "tool", "version": "1.0"}],
            )

    project = tmp_path / "once.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: resumable\ntitle: Once\n'
        "description: Test.\ntarget:\n  url: https://example.org/\n"
        f"strategy:\n  id: {Once.id}\n",
        encoding="utf-8",
    )
    storage = tmp_path / "storage"
    request = RunRequest(path=project, storage_root=storage, strategies={Once.id: Once})

    class Killed(BaseException):
        pass

    def killed(self: PackageWriter, **kwargs: Any) -> Path:
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(PackageWriter, "finalize", killed)
        with pytest.raises(Killed):
            run_project(request)
    [partial] = captures(storage).iterdir()
    assert "SECRET" not in (partial / "maruvan-resume.json").read_text(encoding="utf-8")

    async def stopped(self: DiskGuard, *, now: bool = False) -> None:
        raise Killed

    with monkeypatch.context() as patch:  # stopped again, before it closes the package
        patch.setattr(DiskGuard, "wait", stopped)
        with pytest.raises(Killed):
            run_project(request)
    assert (partial / "data/files/first.txt").is_file()
    result = run_project(request)
    assert result.exit_code == 0 and result.message == "done"
    assert [result.capture_dir] == list(captures(storage).iterdir()) and len(runs) == 1
    assert result.manifest is not None
    assert result.manifest["capture_id"] == runs[0]
    assert result.manifest["stats"] == {"files": 1, "requests": 3}
    assert {"name": "tool", "version": "1.0"} in result.manifest["software"]
    [file] = [a for a in result.manifest["artifacts"] if a["path"].startswith("data/files/")]
    assert (file["role"], file["mime"]) == ("file", "text/plain")
