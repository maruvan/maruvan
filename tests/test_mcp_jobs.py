"""Capture processes of the MCP server (ADR-0028) and its jobs in the catalog (ADR-0032):
cancel, kill, the end of a job, the queue it shares with ``maruvan worker``.

Most tests replace ``maruvan run`` with a small fake process that misbehaves on purpose:
it ignores SIGTERM, or leaves a child behind that keeps its pipes open. The fake never
writes to the catalog, so the server ends its jobs there itself. One test runs the real
``maruvan run`` against the local HTTP server; nothing leaves the machine.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest

from http_server import Handler, RangeRule, serve
from maruvan_cli.mcp.jobs import PIPE_DRAIN, Job, JobManager, _state_of, _wait
from maruvan_core.catalog import Catalog, enqueue, request_cancel
from maruvan_core.errors import ConflictError, UsageError
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.runner import RunRequest, run_project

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
    print("a warning of a library: https://example.org/x?token=SECRET", file=sys.stderr)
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


def queued(jobs: JobManager, name: str, collection: str = "default") -> str:
    """A job that the server ``jobs`` queued for itself, as ``run_project`` does."""
    jobs.storage_root.mkdir(parents=True, exist_ok=True)
    with Catalog.open(jobs.storage_root) as catalog:
        job = enqueue(
            catalog,
            project_id=f"prj_{collection}_{name}",
            project_name=name,
            collection=collection,
            options={"target": f"/nowhere/{name}.yaml", "plan_id": "pln_1"},
            holder=jobs.holder,
        )
    return str(job["job_id"])


async def begin(jobs: JobManager, path: Path, name: str, collection: str = "default") -> Job:
    job_id = await asyncio.to_thread(queued, jobs, name, collection)
    return await jobs.start(job_id, path, name, "pln_1", collection=collection)


async def started(job: Job) -> None:
    """Wait for the first event of the capture itself (the first change is the start)."""
    deadline = time.monotonic() + 15
    while job.changes < 2 and time.monotonic() < deadline:
        await _wait(job.changed, 1)


def messages(document: dict[str, Any]) -> list[str]:
    return [str(event.get("message", "")) for event in document["events"]]


@posix
def test_fr_job_06_cancel_kills_a_stuck_capture_with_its_children(
    tmp_path: Path, fake_run: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capture deaf to SIGTERM is killed with its process group after the grace time,
    even when a child of it keeps stderr open; cancel_job returns."""
    monkeypatch.setenv("FAKE_RUN_MODE", "stubborn")
    project = project_file(tmp_path, "stuck")

    async def scenario() -> tuple[Job, dict[str, Any]]:
        jobs = JobManager(tmp_path / "storage", cancel_grace=0.5, command=fake_run)
        job = await begin(jobs, project, "stuck")
        await started(job)
        await asyncio.wait_for(jobs.cancel(job.job_id), 20)
        return job, await jobs.status(job.job_id)

    job, status = anyio.run(scenario)
    assert job.state == "cancelled" and job.exit_code == 128 + 9, status
    assert status["state"] == "cancelled" and status["exit_code"] == 128 + 9
    assert any("killing it" in message for message in messages(status))
    assert gone(child_of(project))


@posix
def test_job_ends_with_its_process_when_a_child_keeps_the_pipes(
    tmp_path: Path, fake_run: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The end of ``maruvan run`` ends the job; a child left behind is killed. A plain
    stderr line is kept in the catalog with URL secrets masked."""
    monkeypatch.setenv("FAKE_RUN_MODE", "leave")
    project = project_file(tmp_path, "leave")

    async def scenario() -> tuple[Job, dict[str, Any]]:
        jobs = JobManager(tmp_path / "storage", command=fake_run)
        job = await begin(jobs, project, "leave")
        await asyncio.wait_for(job.done.wait(), PIPE_DRAIN + 15)
        return job, await jobs.status(job.job_id)

    job, status = anyio.run(scenario)
    assert job.state == "completed" and job.result == {"exit_code": 0, "capture": "done"}
    assert status["state"] == "completed" and status["exit_code"] == 0
    assert status["result"] == job.result and status["origin"] == "mcp"
    warning = [m for m in messages(status) if "a warning of a library" in m]
    assert warning and "SECRET" not in warning[0]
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
        job = await begin(jobs, project, "late")
        assert job.process is not None
        while job.process.returncode is None:
            await asyncio.sleep(0.05)
        assert job.running  # the job still drains the pipes the child holds
        await asyncio.wait_for(jobs.cancel(job.job_id), PIPE_DRAIN + 15)
        return job

    job = anyio.run(scenario)
    assert job.state == "completed" and job.exit_code == ExitCode.OK
    assert not job.cancel_requested


def test_fr_job_06_state_after_a_cancel() -> None:
    """The state of an ended capture when the catalog cannot give it."""
    assert _state_of(130, None, True) == "cancelled"  # the clean stop of maruvan run
    assert _state_of(137, None, True) == "cancelled"  # killed after the grace time
    assert _state_of(1, None, True) == "cancelled"  # killed on Windows: no result document
    assert _state_of(0, {"exit_code": 0}, True) == "completed"
    assert _state_of(3, {"exit_code": 3}, True) == "partial"
    assert _state_of(1, {"exit_code": 1}, False) == "failed"


def test_list_jobs_pages_stay_put_while_jobs_start_and_end(tmp_path: Path) -> None:
    """The cursor of list_jobs is a job: no job repeats or goes missing."""
    jobs = JobManager(tmp_path / "storage")

    async def scenario() -> None:
        empty = await jobs.page(2, None)
        assert empty == {"total": 0, "running": 0, "items": [], "next_cursor": None}
        for number in range(1, 6):
            await asyncio.to_thread(queued, jobs, f"p{number}")
        everything = [item["job_id"] for item in (await jobs.page(10, None))["items"]]
        first = await jobs.page(2, None)
        assert first["total"] == 5 and first["next_cursor"] == everything[1]
        await asyncio.to_thread(queued, jobs, "p6")  # a new job and an ended one
        await jobs.db(request_cancel, everything[2])
        second = await jobs.page(2, first["next_cursor"])
        third = await jobs.page(2, second["next_cursor"])
        assert third["next_cursor"] is None and second["total"] == 6
        pages = first["items"] + second["items"] + third["items"]
        assert [item["job_id"] for item in pages] == everything
        assert pages[2]["state"] == "cancelled"
        with pytest.raises(UsageError, match="invalid cursor"):
            await jobs.page(2, "-1")
        await jobs.shutdown()

    anyio.run(scenario)


@posix
def test_fr_prj_14_and_fr_job_03_one_run_per_project_under_one_limit(
    tmp_path: Path, fake_run: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Projects with the same name in two collections run side by side; a project that
    runs is not queued again; a capture over the limit waits and starts by itself."""
    monkeypatch.setenv("FAKE_RUN_MODE", "sleep")
    first, second, third = (project_file(tmp_path, name) for name in ("a", "b", "c"))

    async def scenario() -> list[Job]:
        jobs = JobManager(tmp_path / "storage", command=fake_run, max_jobs=2, poll=0.1)
        news = await begin(jobs, first, "news", "default")
        other = await begin(jobs, second, "news", "ministries")
        assert news.running and other.running
        with pytest.raises(ConflictError, match="already running"):
            await asyncio.to_thread(queued, jobs, "news", "default")
        waiting = await begin(jobs, third, "later")
        assert waiting.state == "queued"  # two captures run: the limit of the server
        listed = await jobs.page(10, None)
        assert {item["job_id"]: item["state"] for item in listed["items"]} == {
            news.job_id: "running",
            other.job_id: "running",
            waiting.job_id: "queued",
        }
        await asyncio.wait_for(jobs.cancel(news.job_id), 20)
        deadline = time.monotonic() + 10
        while waiting.state == "queued" and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert waiting.running  # a place was free: it started by itself
        await asyncio.wait_for(jobs.shutdown(), 20)
        return [news, other, waiting]

    for job in anyio.run(scenario):
        assert job.state == "cancelled", job


@posix
def test_a_job_cancelled_elsewhere_stops_here(
    tmp_path: Path, fake_run: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`maruvan jobs cancel` of a waiting capture of the server: the server lets it go.
    cancel_job of a job of another process asks its owner through the catalog."""
    monkeypatch.setenv("FAKE_RUN_MODE", "sleep")
    project = project_file(tmp_path, "w")

    async def scenario() -> tuple[Job, dict[str, Any]]:
        jobs = JobManager(tmp_path / "storage", command=fake_run, max_jobs=0, poll=0.1)
        waiting = await begin(jobs, project, "waiting")
        assert waiting.state == "queued"  # no place at all
        await jobs.db(request_cancel, waiting.job_id)  # as `maruvan jobs cancel` does
        await asyncio.wait_for(waiting.done.wait(), 10)
        elsewhere = await asyncio.to_thread(queued, JobManager(jobs.storage_root), "x")
        await jobs.cancel(elsewhere)  # queued by another server: cancelled at once
        status = await jobs.status(elsewhere)
        await jobs.shutdown()
        return waiting, status

    waiting, status = anyio.run(scenario)
    assert waiting.state == "cancelled"
    assert status["state"] == "cancelled" and status["path"] == "/nowhere/x.yaml"


def test_capture_stops_when_the_server_is_gone(tmp_path: Path, base_url: str) -> None:
    """ADR-0028: the end of the stdin pipe, as when the server is killed, stops the real
    ``maruvan run`` like a cancel; the next run continues the download. The run records
    the job the server queued, under the server's lease (ADR-0032)."""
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

    async def queue_and_start(jobs: JobManager) -> Job:
        result = await asyncio.to_thread(
            run_project,
            RunRequest(
                path=project,
                storage_root=storage,
                queue={"target": str(project), "plan_id": "pln_1"},
                queue_for=jobs.holder,
                events=Emitter(),
            ),
        )
        assert result.exit_code == ExitCode.OK and result.job_id, result.message
        return await jobs.start(result.job_id, project, "orphan", "pln_1")

    async def scenario() -> tuple[Job, Job, dict[str, Any]]:
        jobs = JobManager(storage)
        job = await queue_and_start(jobs)
        deadline = time.monotonic() + 60
        while job.progress is None and job.running and time.monotonic() < deadline:
            await _wait(job.changed, 1)
        assert job.running and job.process is not None and job.process.stdin is not None
        job.process.stdin.close()  # what the system does when the server dies
        await asyncio.wait_for(job.done.wait(), 60)
        rule.delay = 0.0
        again = await queue_and_start(jobs)
        await asyncio.wait_for(again.done.wait(), 60)
        status = await jobs.status(again.job_id)
        await jobs.shutdown()
        return job, again, status

    stopped, resumed, status = anyio.run(scenario)
    assert stopped.exit_code == 130 and stopped.state == "cancelled", stopped
    assert resumed.state == "completed", resumed
    assert status["capture"] and Path(status["capture"]).is_dir()
    assert any("run started in process" in message for message in messages(status))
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
        job = await begin(jobs, project, "loop")
        await started(job)
        assert job.process is not None
        for watcher in list(jobs._watchers):
            watcher.cancel()
        await asyncio.gather(*jobs._watchers, return_exceptions=True)
        await asyncio.wait_for(job.process.wait(), 10)  # the interrupt it was sent
        return job, job.process.pid

    job, pid = anyio.run(scenario)
    assert job.state == "cancelled", job
    assert gone(pid)
