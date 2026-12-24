"""The job queue: maruvan run --queue, maruvan worker, maruvan jobs watch (ADR-0032, item 9).

FR-JOB-01 (the queue in the catalog), FR-JOB-03 (one limit over all workers), FR-JOB-04
(priorities), FR-JOB-07 (at most three attempts), FR-JOB-13 (an expired lease puts the job
back in the queue).
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text
from typer.testing import CliRunner

from http_server import serve
from maruvan_cli.app import app
from maruvan_core.catalog import (
    MAX_ATTEMPTS,
    Catalog,
    JobRecorder,
    claim,
    enqueue,
    get_job,
    hold,
    list_jobs,
    request_cancel,
    settle,
)
from maruvan_core.catalog import db as catalog_db
from maruvan_core.catalog.schema import jobs
from maruvan_core.errors import ConflictError
from maruvan_core.exitcodes import ExitCode

runner = CliRunner()
WORKER = "host:1"


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def write_project(directory: Path, url: str, name: str = "report") -> Path:
    path = directory / f"{name}.yaml"
    path.write_text(
        f'maruvan: "1.0"\nkind: project\nname: {name}\ntitle: Annual report\n'
        "description: A file.\n"
        f"target:\n  url: {url}\n  type: file\n  scope: file\nstrategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    return path


def cli(*args: str) -> Any:
    return runner.invoke(app, list(args))


def queue(catalog: Catalog, name: str, priority: int = 0) -> dict[str, Any]:
    return enqueue(
        catalog,
        project_id=f"prj_{name}",
        project_name=name,
        collection="default",
        options={"target": f"/nowhere/{name}.yaml"},
        priority=priority,
    )


# --- maruvan run --queue ------------------------------------------------------------------


def test_fr_job_01_run_queue_registers_and_queues(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    path = write_project(tmp_path, f"{base_url}/file.bin")
    result = cli("run", str(path), "--queue", "--fresh", "--storage", str(storage), "--json")
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["capture"] is None and document["job_id"].startswith("job_")
    assert (Path(document["project_dir"]) / "project.yaml").is_file()
    assert not (Path(document["project_dir"]) / "captures").exists()  # nothing downloaded
    with Catalog.open(storage) as catalog:
        job = get_job(catalog, document["job_id"])
    assert job["state"] == "queued" and job["origin"] == "queue"
    assert job["options"] == {"target": str(path.resolve()), "fresh": True}
    assert job["attempts"] == 0 and job["priority"] == 0

    again = cli("run", str(path), "--queue", "--storage", str(storage), "--json")
    assert again.exit_code == ExitCode.CONFLICT  # queued once
    assert "already in the queue" in json.loads(again.stdout)["message"]

    text_output = cli("run", "report", "--queue", "--storage", str(storage))
    assert text_output.exit_code == ExitCode.CONFLICT


def test_run_queue_refuses_options_of_a_direct_run(tmp_path: Path, base_url: str) -> None:
    path = write_project(tmp_path, f"{base_url}/file.bin")
    storage = str(tmp_path / "storage")
    for extra in (["--dry-run"], ["--no-register", "--output", str(tmp_path / "out")]):
        result = cli("run", str(path), "--queue", "--storage", storage, *extra)
        assert result.exit_code == ExitCode.USAGE, extra
    assert cli("run", str(path), "--priority", "3", "--storage", storage).exit_code == 2
    assert not (tmp_path / "storage").exists()


def test_run_queue_checks_the_project_first(tmp_path: Path, base_url: str) -> None:
    path = write_project(tmp_path, f"{base_url}/file.bin")
    path.write_text(path.read_text(encoding="utf-8").replace("file.http", "no.such"))
    result = cli("run", str(path), "--queue", "--storage", str(tmp_path / "storage"))
    assert result.exit_code == ExitCode.USAGE  # as a direct run would say
    assert "not installed" in result.output
    assert not (tmp_path / "storage" / "maruvan.db").exists()


# --- taking jobs --------------------------------------------------------------------------


def test_fr_job_04_priority_then_order_and_fr_job_03_one_limit(tmp_path: Path) -> None:
    with Catalog.open(tmp_path) as catalog:
        low = queue(catalog, "low")
        high = queue(catalog, "high", priority=5)
        later = queue(catalog, "later")
        first = claim(catalog, WORKER, limit=2)
        second = claim(catalog, "other:2", limit=2)  # another worker shares the limit
        assert first is not None and second is not None
        assert [first["job_id"], second["job_id"]] == [high["job_id"], low["job_id"]]
        assert first["state"] == "running" and first["attempts"] == 1
        assert first["lease_owner"] == WORKER
        assert claim(catalog, WORKER, limit=2) is None
        settle(catalog, high["job_id"], WORKER, exit_code=0, message=None)
        third = claim(catalog, WORKER, limit=2)
        assert third is not None and third["job_id"] == later["job_id"]


def test_a_job_waits_while_its_project_runs(tmp_path: Path) -> None:
    with Catalog.open(tmp_path) as catalog:
        direct = JobRecorder.start(
            catalog, project_id="prj_busy", project_name="busy", collection="default"
        )
        queue(catalog, "busy")
        assert claim(catalog, WORKER, limit=2) is None
        direct.finish("completed", exit_code=0)
        assert claim(catalog, WORKER, limit=2) is not None


def test_fr_job_05_a_queued_job_is_cancelled_at_once(tmp_path: Path) -> None:
    with Catalog.open(tmp_path) as catalog:
        job = queue(catalog, "waiting")
        document = request_cancel(catalog, job["job_id"])
        assert document["state"] == "cancelled" and document["finished_at"]
        assert claim(catalog, WORKER, limit=2) is None
        with pytest.raises(ConflictError):
            request_cancel(catalog, job["job_id"])
    result = cli("run", "--help")
    assert "--queue" in result.output


def test_fr_job_13_an_expired_lease_puts_the_job_back(tmp_path: Path) -> None:
    with Catalog.open(tmp_path) as catalog:
        job = enqueue(
            catalog,
            project_id="prj_flaky",
            project_name="flaky",
            collection="default",
            options={"target": "/nowhere/flaky.yaml", "fresh": True},
        )
        for attempt in range(1, MAX_ATTEMPTS + 1):
            claimed = claim(catalog, WORKER, limit=2, lease=0.2)
            assert claimed is not None and claimed["attempts"] == attempt
            time.sleep(1.2)  # the worker and its run are gone
            (listed,) = list_jobs(catalog)
            if attempt < MAX_ATTEMPTS:
                assert listed["state"] == "queued", attempt
                assert "back in the queue" in listed["message"]
                # the next start continues the capture instead of starting it again
                assert listed["options"] == {"target": "/nowhere/flaky.yaml"}
        assert listed["state"] == "failed"
        assert f"{MAX_ATTEMPTS} times" in listed["message"]
        assert claim(catalog, WORKER, limit=2) is None
        assert get_job(catalog, job["job_id"])["lease_owner"] is None


@pytest.mark.parametrize("taken", [False, True])
def test_fr_job_13_a_run_and_its_job_back_in_the_queue(tmp_path: Path, taken: bool) -> None:
    """The run takes the job back, unless another worker has it already."""
    with Catalog.open(tmp_path) as catalog:
        job_id = queue(catalog, "slow")["job_id"]
        assert claim(catalog, WORKER, limit=2, lease=0.2) is not None
        recorder = JobRecorder.start(
            catalog,
            project_id="prj_slow",
            project_name="slow",
            collection="default",
            job_id=job_id,
            claimed_by=WORKER,
            lease=0.2,
            heartbeat=3.0,
        )
        time.sleep(1.2)
        assert get_job(catalog, job_id)["state"] == "queued"
        if taken:
            assert claim(catalog, "host:2", limit=2) is not None
        time.sleep(3.0)
        with catalog.read() as conn:
            row = conn.execute(select(jobs).where(jobs.c.id == job_id)).one()
        assert (row.state, row.lease_owner) == ("running", "host:2" if taken else WORKER)
        recorder.finish("completed", exit_code=0)
        assert get_job(catalog, job_id)["state"] == ("running" if taken else "completed")


def test_settle_covers_runs_that_did_not_record_their_end(tmp_path: Path) -> None:
    with Catalog.open(tmp_path) as catalog:
        for name in ("invalid", "stopped", "killed"):
            queue(catalog, name)
        jobs_by_name = {}
        for _ in range(3):
            job = claim(catalog, WORKER, limit=3)
            assert job is not None
            jobs_by_name[job["project"]] = job["job_id"]
        failed = settle(
            catalog, jobs_by_name["invalid"], WORKER, exit_code=5, message="invalid project file"
        )
        assert failed is not None and failed["state"] == "failed" and failed["exit_code"] == 5
        stopped = settle(
            catalog, jobs_by_name["stopped"], WORKER, exit_code=130, message=None, stopped=True
        )
        assert stopped is not None and stopped["state"] == "queued"
        assert stopped["attempts"] == 0  # a stop of the worker does not count
        killed = settle(
            catalog, jobs_by_name["killed"], WORKER, exit_code=None, message=None, signalled=True
        )
        assert killed is not None and killed["state"] == "queued" and killed["attempts"] == 1


def test_the_run_records_a_claimed_job_under_the_lease_of_the_worker(tmp_path: Path) -> None:
    with Catalog.open(tmp_path) as catalog:
        job = queue(catalog, "adopted")
        assert claim(catalog, WORKER, limit=1) is not None
        with pytest.raises(ConflictError, match="no longer held"):
            JobRecorder.start(
                catalog,
                project_id="prj_adopted",
                project_name="adopted",
                collection="default",
                job_id=job["job_id"],
                claimed_by="someone:9",
            )
        recorder = JobRecorder.start(
            catalog,
            project_id="prj_adopted",
            project_name="adopted",
            collection="default",
            job_id=job["job_id"],
            claimed_by=WORKER,
        )
        assert recorder.owner == WORKER
        recorder.finish("completed", exit_code=0, capture_id="cap_x")
        done = get_job(catalog, job["job_id"], events=50)
    assert done["state"] == "completed" and done["capture_id"] == "cap_x"
    assert any("run started in process" in str(e.get("message")) for e in done["events"])
    # the worker finds the job finished and leaves it as it is
    with Catalog.open(tmp_path) as catalog:
        after = settle(catalog, job["job_id"], WORKER, exit_code=0, message=None)
    assert after is not None and after["state"] == "completed"


def test_captures_of_an_mcp_server_are_its_own(tmp_path: Path) -> None:
    """ADR-0032: an MCP server holds the jobs it queues, waiting ones too; a worker never
    takes them, the server takes each by id under the limit it shares with workers."""
    server = "host:7:mcp-1"
    with Catalog.open(tmp_path) as catalog:
        mine = enqueue(
            catalog,
            project_id="prj_mine",
            project_name="mine",
            collection="default",
            options={"target": "/nowhere/mine.yaml"},
            holder=server,
        )
        assert mine["origin"] == "mcp" and mine["lease_owner"] == server
        assert claim(catalog, WORKER, limit=2) is None  # not for workers
        assert claim(catalog, "host:8:mcp-2", limit=2, job_id=mine["job_id"]) is None
        busy = queue(catalog, "busy")
        assert claim(catalog, WORKER, limit=1) is not None  # the shared place is taken
        assert claim(catalog, server, limit=1, job_id=mine["job_id"]) is None
        settle(catalog, busy["job_id"], WORKER, exit_code=0, message=None)
        taken = claim(catalog, server, limit=1, job_id=mine["job_id"])
        assert taken is not None and taken["state"] == "running"
        with pytest.raises(ConflictError, match="already running"):
            enqueue(
                catalog,
                project_id="prj_mine",
                project_name="mine",
                collection="default",
                options={},
                holder=server,
            )
        assert hold(catalog, server) == 1
        killed = settle(
            catalog, mine["job_id"], server, exit_code=137, message=None, signalled=True
        )
        assert killed is not None and killed["state"] == "failed"  # never queued again


def test_a_waiting_capture_of_a_gone_mcp_server_is_interrupted(tmp_path: Path) -> None:
    with Catalog.open(tmp_path) as catalog:
        job = enqueue(
            catalog,
            project_id="prj_orphan",
            project_name="orphan",
            collection="default",
            options={},
            holder="host:7:mcp-1",
            lease=0.2,
        )
        time.sleep(1.2)  # the server is gone: nobody holds the job
        after = get_job(catalog, job["job_id"])
    assert after["state"] == "interrupted" and after["lease_owner"] is None
    assert "ended before it started" in after["message"]


# --- maruvan worker -----------------------------------------------------------------------


def test_fr_job_01_maruvan_worker_runs_the_queue(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    ids = []
    for name in ("first", "second"):
        path = write_project(tmp_path, f"{base_url}/file.bin?token=secret", name=name)
        result = cli("run", str(path), "--queue", "--storage", str(storage), "--json")
        ids.append(json.loads(result.stdout)["job_id"])
    broken = write_project(tmp_path, f"{base_url}/file.bin", name="broken")
    result = cli("run", str(broken), "--queue", "--storage", str(storage), "--json")
    broken_id = json.loads(result.stdout)["job_id"]
    broken.write_text("maruvan: [not a project\n", encoding="utf-8")  # broken meanwhile

    result = cli("worker", "--exit-when-idle", "--storage", str(storage), "--json")
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert {job["job_id"] for job in document["jobs"]} == {*ids, broken_id}

    with Catalog.open(storage) as catalog:
        for job_id in ids:
            job = get_job(catalog, job_id, events=500)
            assert job["state"] == "completed", job
            assert job["exit_code"] == 0 and job["capture_id"]
            assert job["lease_owner"] is None and job["attempts"] == 1
            assert "finished" in [e["event"] for e in job["events"]]
        failed = get_job(catalog, broken_id)
    assert failed["state"] == "failed" and failed["exit_code"] == ExitCode.INVALID
    assert failed["message"] == "invalid project file"
    assert "secret" not in (storage / "maruvan.db").read_bytes().decode("latin-1")

    watched = cli("jobs", "watch", ids[0], "--storage", str(storage), "--json")
    assert watched.exit_code == 0
    lines = [json.loads(line) for line in watched.stdout.splitlines()]
    assert lines[0]["event"] == "state" and lines[0]["state"] == "queued"
    assert lines[-1]["exit_code"] == 0 and lines[-1]["job"]["state"] == "completed"
    watch_text = cli("jobs", "watch", broken_id, "--storage", str(storage))
    assert watch_text.exit_code == ExitCode.INVALID
    assert "failed: invalid project file" in watch_text.output

    idle = cli("worker", "--exit-when-idle", "--storage", str(storage))
    assert idle.exit_code == 0 and "up to 2 jobs" in idle.output


@pytest.mark.skipif(sys.platform == "win32", reason="sends SIGTERM to the worker")
def test_a_stopped_worker_puts_its_jobs_back(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    path = write_project(tmp_path, f"{base_url}/crw/slowbody", name="slow")
    result = cli("run", str(path), "--queue", "--storage", str(storage), "--json")
    job_id = json.loads(result.stdout)["job_id"]
    worker = subprocess.Popen(
        [sys.executable, "-m", "maruvan_cli", "worker", "--storage", str(storage), "--json"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    try:
        deadline = time.monotonic() + 30
        started = False
        while time.monotonic() < deadline and not started:
            time.sleep(0.2)
            with Catalog.open(storage) as catalog:
                events = get_job(catalog, job_id, events=100)["events"]
            started = any("run started" in str(e.get("message")) for e in events)
        assert started, "the worker did not start the run"
        worker.send_signal(signal.SIGTERM)
        out, err = worker.communicate(timeout=60)
    finally:
        if worker.poll() is None:
            worker.kill()
    assert worker.returncode == 130, err
    with Catalog.open(storage) as catalog:
        job = get_job(catalog, job_id, events=100)
    assert job["state"] == "queued", job
    assert job["attempts"] == 0 and job["lease_owner"] is None
    assert "worker stopped" in job["message"]
    assert json.loads(out)["jobs"][0]["state"] == "queued"


# --- the catalog file ---------------------------------------------------------------------


def test_a_catalog_of_the_first_revision_is_upgraded(tmp_path: Path) -> None:
    path = tmp_path / "maruvan.db"
    engine = catalog_db._engine(path)
    config = Config()
    config.set_main_option("script_location", str(Path(catalog_db.__file__).parent / "migrations"))
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "0001")
        conn.execute(
            text(
                "INSERT INTO jobs (id, kind, state, priority, attempts, created_at) "
                "VALUES ('job_old', 'capture', 'completed', 0, 1, '2026-12-01 10:00:00')"
            )
        )
    engine.dispose()
    with Catalog.open(tmp_path) as catalog, catalog.read() as conn:
        row = conn.execute(select(jobs).where(jobs.c.id == "job_old")).one()
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert row.origin == "run" and row.options_json is None
    assert version == catalog_db.REVISIONS[-1]
