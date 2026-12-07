"""Capture processes of the MCP server (ADR-0028): cancel, kill, the end of a job.

Most tests replace ``maruvan run`` with a small fake process that misbehaves on purpose:
it ignores SIGTERM, or leaves a child behind that keeps its pipes open. One test runs the
real ``maruvan run`` against the local HTTP server; nothing leaves the machine.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import anyio
import pytest

from http_server import Handler, RangeRule, serve
from maruvan_cli.mcp.jobs import PIPE_DRAIN, Job, JobManager
from maruvan_core.errors import ConflictError
from maruvan_core.exitcodes import ExitCode

posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals and process groups")

FAKE_RUN = """\
import json, os, signal, subprocess, sys, time
from pathlib import Path

mode = os.environ["FAKE_RUN_MODE"]
project = Path(sys.argv[2])  # argv: run PROJECT --storage ... --json --progress json


def leave_child():
    # a child that inherits stdout and stderr and ignores SIGTERM, like a stuck browser
    code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(600)"
    child = subprocess.Popen([sys.executable, "-c", code])
    project.with_suffix(".child").write_text(str(child.pid))


def event(message):
    line = json.dumps({"event": "log", "level": "info", "message": message})
    print(line, file=sys.stderr, flush=True)


if mode == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    leave_child()
    event("started")
    time.sleep(600)
elif mode == "leave":
    leave_child()
    print(json.dumps({"exit_code": 0, "capture": "done"}), flush=True)
else:
    event("started")
    time.sleep(600)
"""


@pytest.fixture
def fake_run(tmp_path: Path) -> list[str]:
    script = tmp_path / "fake_run.py"
    script.write_text(FAKE_RUN, encoding="utf-8")
    return [sys.executable, str(script)]


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def project_file(directory: Path, name: str) -> Path:
    path = directory / f"{name}.yaml"
    path.write_text("fake project\n", encoding="utf-8")
    return path


def child_of(project: Path) -> int:
    marker = project.with_suffix(".child")
    deadline = time.monotonic() + 10
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return int(marker.read_text())


def gone(pid: int, timeout: float = 10) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


async def started(jobs: JobManager, job: Job) -> None:
    """Wait for the first event of the capture itself (seq 1 is the server's own)."""
    deadline = time.monotonic() + 15
    while job.last_seq < 2 and time.monotonic() < deadline:
        await jobs.wait(job, job.last_seq, 1)


@posix
def test_fr_job_06_cancel_kills_a_stuck_capture_with_its_children(
    tmp_path: Path, fake_run: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capture deaf to SIGTERM is killed with its process group after the grace time,
    even when a child of it keeps stderr open; cancel_job returns."""
    monkeypatch.setenv("FAKE_RUN_MODE", "stubborn")
    project = project_file(tmp_path, "stuck")

    async def scenario() -> Job:
        jobs = JobManager(tmp_path / "storage", cancel_grace=0.5, command=fake_run)
        job = await jobs.start(project, "stuck", "pln_1")
        await started(jobs, job)
        return await asyncio.wait_for(jobs.cancel(job.job_id), 20)

    job = anyio.run(scenario)
    assert job.state == "cancelled" and job.exit_code == 128 + 9, job.status()
    assert any("killing it" in event.get("message", "") for event in job.events)
    assert gone(child_of(project))


@posix
def test_job_ends_with_its_process_when_a_child_keeps_the_pipes(
    tmp_path: Path, fake_run: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The end of ``maruvan run`` ends the job; a child left behind is killed."""
    monkeypatch.setenv("FAKE_RUN_MODE", "leave")
    project = project_file(tmp_path, "leave")

    async def scenario() -> Job:
        jobs = JobManager(tmp_path / "storage", command=fake_run)
        job = await jobs.start(project, "leave", "pln_1")
        await asyncio.wait_for(job.done.wait(), PIPE_DRAIN + 15)
        return job

    job = anyio.run(scenario)
    assert job.state == "completed" and job.result == {"exit_code": 0, "capture": "done"}
    assert gone(child_of(project))


@posix
def test_fr_job_06_cancel_after_the_capture_ended_keeps_its_state(
    tmp_path: Path, fake_run: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel that comes after the process has ended, before the job did, changes
    nothing: a completed capture is not reported as cancelled."""
    monkeypatch.setenv("FAKE_RUN_MODE", "leave")
    project = project_file(tmp_path, "late")

    async def scenario() -> Job:
        jobs = JobManager(tmp_path / "storage", command=fake_run)
        job = await jobs.start(project, "late", "pln_1")
        assert job.process is not None
        while job.process.returncode is None:
            await asyncio.sleep(0.05)
        assert job.running  # the job still drains the pipes the child holds
        return await asyncio.wait_for(jobs.cancel(job.job_id), PIPE_DRAIN + 15)

    job = anyio.run(scenario)
    assert job.state == "completed" and job.exit_code == ExitCode.OK
    assert not job.cancel_requested


def test_fr_job_06_state_after_a_cancel() -> None:
    def finished(code: int, result: dict[str, object] | None) -> str:
        job = Job("job_1", "p", Path("p.yaml"), "pln_1", "2026-12-07T00:00:00Z")
        job.cancel_requested = True
        job.finish(code, result)
        return job.state

    assert finished(130, None) == "cancelled"  # the clean stop of maruvan run
    assert finished(137, None) == "cancelled"  # killed after the grace time
    assert finished(1, None) == "cancelled"  # killed on Windows: no result document
    assert finished(0, {"exit_code": 0}) == "completed"
    assert finished(3, {"exit_code": 3}) == "partial"
    assert finished(1, {"exit_code": 1}) == "failed"


def test_list_jobs_pages_stay_put_while_jobs_start_and_end(tmp_path: Path) -> None:
    """The cursor of list_jobs counts earlier jobs: no job repeats or goes missing."""
    jobs = JobManager(tmp_path / "storage")

    def add(number: int) -> None:
        job = Job(f"job_{number}", "p", Path("p.yaml"), "pln_1", "2026-12-07T00:00:00Z")
        jobs.jobs[job.job_id] = job

    def ids(page: list[Job]) -> list[str]:
        return [job.job_id for job in page]

    for number in range(1, 6):
        add(number)
    page, rest = jobs.newest(2)
    assert ids(page) == ["job_5", "job_4"] and rest == 3
    add(6)  # a new job and an ended one between two calls
    jobs.jobs["job_3"].finish(0, {"exit_code": 0})
    page, rest = jobs.newest(2, before=rest)
    assert ids(page) == ["job_3", "job_2"] and rest == 1
    page, rest = jobs.newest(2, before=rest)
    assert ids(page) == ["job_1"] and rest == 0
    assert ids(jobs.newest(10)[0]) == [f"job_{n}" for n in range(6, 0, -1)]
    assert jobs.newest(2, before=99)[0] == jobs.newest(2)[0]


@posix
def test_fr_prj_14_one_run_per_project_of_a_collection(
    tmp_path: Path, fake_run: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Projects with the same name in two collections run side by side."""
    monkeypatch.setenv("FAKE_RUN_MODE", "sleep")
    first, second, third = (project_file(tmp_path, name) for name in ("a", "b", "c"))

    async def scenario() -> list[Job]:
        jobs = JobManager(tmp_path / "storage", command=fake_run)
        news = await jobs.start(first, "news", "pln_1", collection="default")
        other = await jobs.start(second, "news", "pln_2", collection="ministries")
        with pytest.raises(ConflictError, match="default/news"):
            await jobs.start(third, "news", "pln_3", collection="default")
        with pytest.raises(ConflictError):
            await jobs.start(first, "renamed", "pln_4", collection="default")
        await asyncio.wait_for(jobs.shutdown(), 20)
        return [news, other]

    for job in anyio.run(scenario):
        assert job.state == "cancelled", job.status()


def test_capture_stops_when_the_server_is_gone(tmp_path: Path, base_url: str) -> None:
    """ADR-0028: the end of the stdin pipe, as when the server is killed, stops the real
    ``maruvan run`` like a cancel; the next run continues the download."""
    rule = RangeRule(delay=0.25)
    Handler.range_rules["mcp-orphan"] = rule
    project = tmp_path / "orphan.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: orphan\ntitle: Orphan\n'
        "description: A slow file.\n"
        f"target:\n  url: {base_url}/range/mcp-orphan/data.bin\n  type: file\n"
        "  scope: file\nstrategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    storage = tmp_path / "storage"

    async def scenario() -> tuple[Job, Job]:
        jobs = JobManager(storage)
        job = await jobs.start(project, "orphan", "pln_1")
        deadline = time.monotonic() + 60
        while job.progress is None and job.running and time.monotonic() < deadline:
            await jobs.wait(job, job.last_seq, 1)
        assert job.running and job.process is not None and job.process.stdin is not None
        job.process.stdin.close()  # what the system does when the server dies
        await asyncio.wait_for(job.done.wait(), 60)
        rule.delay = 0.0
        again = await jobs.start(project, "orphan", "pln_1")
        await asyncio.wait_for(again.done.wait(), 60)
        return job, again

    stopped, resumed = anyio.run(scenario)
    assert stopped.exit_code == 130, stopped.status()
    assert resumed.state == "completed", resumed.status()
    assert any(seen["range"] for seen in rule.seen)  # continued with HTTP Range


STUCK_RUN = """\
import signal, sys, time
import maruvan_cli.parent as parent

parent.STOP_GRACE = 0.5
signal.signal(signal.SIGTERM, signal.SIG_IGN)  # a main thread the signal does not stop
assert parent.stop_when_stdin_closes()
print("watching", file=sys.stderr, flush=True)
time.sleep(60)
"""


def test_run_ends_after_the_grace_time_when_the_stop_hangs(tmp_path: Path) -> None:
    """ADR-0028: a run that does not stop after the end of stdin is ended, with exit 130."""
    import subprocess

    env = {**os.environ, "MARUVAN_STOP_ON_STDIN_EOF": "1"}
    process = subprocess.Popen(
        [sys.executable, "-c", STUCK_RUN],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert process.stderr is not None and process.stdin is not None
    assert process.stderr.readline().strip() == b"watching"
    process.stdin.close()
    assert process.wait(timeout=20) == 130
    process.stdout.close()  # type: ignore[union-attr]
    process.stderr.close()


@posix
def test_cancelled_watcher_stops_the_capture(
    tmp_path: Path, fake_run: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the event loop closes under a running job, the capture is stopped like a
    cancel and the job says `cancelled`, not a failure of a capture that runs on."""
    monkeypatch.setenv("FAKE_RUN_MODE", "sleep")
    project = project_file(tmp_path, "loop")

    async def scenario() -> tuple[Job, int]:
        jobs = JobManager(tmp_path / "storage", command=fake_run)
        job = await jobs.start(project, "loop", "pln_1")
        await started(jobs, job)
        assert job.process is not None
        for watcher in list(jobs._watchers):
            watcher.cancel()
        await asyncio.gather(*jobs._watchers, return_exceptions=True)
        await asyncio.wait_for(job.process.wait(), 10)  # the interrupt it was sent
        return job, job.process.pid

    job, pid = anyio.run(scenario)
    assert job.state == "cancelled", job.status()
    assert gone(pid)
