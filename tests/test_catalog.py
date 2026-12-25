"""The catalog of a storage: projects, captures and jobs in maruvan.db (ADR-0032).

FR-JOB-01 (jobs in the catalog), FR-JOB-02 (job events), FR-JOB-05 (cancel), FR-JOB-13
(lease and heartbeat), FR-STO-08 (rebuilt from the folders).
"""

from __future__ import annotations

import _thread
import datetime as dt
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import select, update
from typer.testing import CliRunner

from http_server import serve
from maruvan_cli.app import app
from maruvan_core.catalog import (
    CATALOG_FILE,
    Catalog,
    CatalogUnavailable,
    JobRecorder,
    get_job,
    list_jobs,
    request_cancel,
)
from maruvan_core.catalog import db as catalog_db
from maruvan_core.catalog import jobs as jobs_module
from maruvan_core.catalog.schema import captures, jobs, metadata, projects
from maruvan_core.errors import ConflictError
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.runner import RunRequest, RunResult, run_project

runner = CliRunner()
JOB = "job_01JDW8Z3K4Q9M2V7N5T6R1Y0XB"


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


def run(path: Path, storage: Path, events: list[dict[str, Any]], **kwargs: Any) -> RunResult:
    return run_project(
        RunRequest(
            path=path,
            storage_root=storage,
            events=Emitter(events.append),
            http_backoff=0.0,
            http_retries=0,
            **kwargs,
        )
    )


def cli(*args: str, env: dict[str, str] | None = None) -> Any:
    result = runner.invoke(app, list(args), env=env)
    return result


# --- every run is a job -------------------------------------------------------------------


def test_fr_job_01_a_run_is_a_job_with_its_events(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    events: list[dict[str, Any]] = []
    result = run(write_project(tmp_path, f"{base_url}/file.bin?token=secret"), storage, events)
    assert result.exit_code == 0, result.message
    assert (storage / CATALOG_FILE).is_file()
    job_ids = {e.get("job_id") for e in events if e["event"] != "log" or "job_" in str(e)}
    job_ids.discard(None)
    assert len(job_ids) == 1  # the events of the run carry the id of its job
    job_id = job_ids.pop()
    assert manifest_id(result) is not None

    with Catalog.open(storage) as catalog:
        job = get_job(catalog, job_id, events=500)
    assert job["state"] == "completed"
    assert job["exit_code"] == 0
    assert job["capture_id"] == manifest_id(result)
    assert job["project"] == "report"
    assert job["collection"] == "default"
    assert job["lease_owner"] is None and job["finished_at"]
    kinds = [e["event"] for e in job["events"]]
    assert kinds[0] == "state" and job["events"][0]["state"] == "running"
    assert job["events"][-1] == {**job["events"][-1], "event": "state", "state": "completed"}
    assert "finished" in kinds
    # FR-AUTH-04: secret URL parameters never reach the catalog
    assert "secret" not in (storage / CATALOG_FILE).read_bytes().decode("latin-1")


def manifest_id(result: RunResult) -> str | None:
    return (result.manifest or {}).get("capture_id")


def test_fr_job_01_the_catalog_holds_the_project_and_capture(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    events: list[dict[str, Any]] = []
    result = run(write_project(tmp_path, f"{base_url}/file.bin"), storage, events)
    assert result.exit_code == 0
    with Catalog.open(storage) as catalog, catalog.read() as conn:
        project = conn.execute(select(projects)).one()
        capture = conn.execute(select(captures)).one()
        job = conn.execute(select(jobs)).one()
    assert project.name == "report" and project.collection_id == "default"
    assert project.title == "Annual report"
    assert project.strategy_id == "file.http"
    assert project.canonical_url and project.last_capture_at is not None
    assert project.file_path == "collections/default/projects/report/project.yaml"
    assert capture.id == manifest_id(result)
    assert capture.project_id == project.id
    assert capture.job_id == job.id
    assert capture.status == "complete"
    assert capture.bytes > 0
    assert (storage / capture.package_path / "maruvan.json").is_file()


def test_fr_job_02_a_failed_run_is_a_failed_job(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    events: list[dict[str, Any]] = []
    result = run(write_project(tmp_path, f"{base_url}/missing.bin"), storage, events)
    assert result.exit_code != 0
    with Catalog.open(storage) as catalog:
        (job,) = list_jobs(catalog)
    assert job["state"] == "failed"
    assert job["exit_code"] == result.exit_code
    assert job["capture_id"] is None


def test_runs_without_the_storage_are_not_jobs(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    path = write_project(tmp_path, f"{base_url}/file.bin")
    events: list[dict[str, Any]] = []
    assert run(path, storage, events, dry_run=True).exit_code == 0
    out = tmp_path / "out"
    assert run(path, storage, events, register=False, output_dir=out).exit_code == 0
    assert not (storage / CATALOG_FILE).exists()
    assert all("job_id" not in event for event in events)


def test_the_catalog_never_stops_a_capture(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    storage.mkdir()
    (storage / CATALOG_FILE).mkdir()  # cannot be a database
    events: list[dict[str, Any]] = []
    result = run(write_project(tmp_path, f"{base_url}/file.bin"), storage, events)
    assert result.exit_code == 0
    warnings = [e["message"] for e in events if e["event"] == "warning"]
    assert any("catalog cannot record this run" in w for w in warnings)


def test_the_mcp_server_gives_its_job_id_to_the_run(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    path = write_project(tmp_path, f"{base_url}/file.bin")
    result = cli("run", str(path), "--storage", str(storage), env={"MARUVAN_JOB_ID": JOB})
    assert result.exit_code == 0, result.output
    assert "MARUVAN_JOB_ID" not in os.environ  # taken out, never inherited
    with Catalog.open(storage) as catalog:
        assert get_job(catalog, JOB)["state"] == "completed"


# --- lease, heartbeat and cancel ----------------------------------------------------------


def expire(catalog: Catalog, job_id: str) -> None:
    """The lease of a job ran out a while ago."""
    before = catalog_db.utc_now() - dt.timedelta(hours=1)
    with catalog.write() as conn:
        conn.execute(update(jobs).where(jobs.c.id == job_id).values(lease_expires_at=before))


def wake_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """The computer slept: the clock of the day went on, and the monotonic one did not."""
    clock = time.time
    monkeypatch.setattr(time, "time", lambda: clock() + 7200)


def wait_for_job(catalog: Catalog, **wanted: Any) -> dict[str, Any]:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        (job,) = list_jobs(catalog)
        if all(job[key] == value for key, value in wanted.items()):
            return job
        time.sleep(0.05)
    raise AssertionError(f"the job never became {wanted}: {job}")


def test_fr_job_13_an_expired_lease_is_an_interrupted_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs_module, "owner", lambda: "host:1")  # another computer
    with Catalog.open(tmp_path) as catalog:
        recorder = JobRecorder.start(
            catalog, project_id="prj_x", project_name="p", collection="default"
        )
        recorder.close()  # the process went away without finishing the job
        assert list_jobs(catalog)[0]["state"] == "running"
        expire(catalog, recorder.job_id)
        (job,) = list_jobs(catalog)
    assert job["state"] == "interrupted"
    assert job["lease_owner"] is None and "lease expired" in job["message"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not say who is gone")
def test_fr_job_13_a_killed_process_loses_its_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    host = jobs_module.owner().partition(":")[0]
    monkeypatch.setattr(jobs_module, "owner", lambda: f"{host}:{gone.pid}")
    with Catalog.open(tmp_path) as catalog:
        recorder = JobRecorder.start(
            catalog, project_id="prj_x", project_name="p", collection="default"
        )
        recorder.close()
        expire(catalog, recorder.job_id)
        assert list_jobs(catalog)[0]["state"] == "interrupted"


def test_fr_job_13_a_job_outlives_the_sleep_of_the_computer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Catalog.open(tmp_path) as catalog:
        recorder = JobRecorder.start(
            catalog, project_id="prj_x", project_name="p", collection="default", heartbeat=3600
        )
        expire(catalog, recorder.job_id)
        (job,) = list_jobs(catalog)  # asked before the process had its first heartbeat
        assert job["state"] == "running" and "its process is still there" in job["message"]
        wake_up(monkeypatch)
        wait_for_job(catalog, state="running", message=None)
        recorder.finish("completed", exit_code=0)
        (job,) = list_jobs(catalog)
    assert job["state"] == "completed" and job["message"] is None


def test_fr_job_13_a_process_number_in_use_again_does_not_keep_a_job(tmp_path: Path) -> None:
    """The computer was restarted: another process has the number, and nobody sends heartbeats."""
    with Catalog.open(tmp_path) as catalog:
        recorder = JobRecorder.start(
            catalog, project_id="prj_x", project_name="p", collection="default"
        )
        recorder.close()
        expire(catalog, recorder.job_id)
        assert list_jobs(catalog)[0]["state"] == "running"
        expire(catalog, recorder.job_id)
        (job,) = list_jobs(catalog)
    assert job["state"] == "interrupted" and "lease expired" in job["message"]


def test_fr_job_13_a_run_takes_back_the_job_it_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs_module, "owner", lambda: "host:1")  # nobody sees its process
    with Catalog.open(tmp_path) as catalog:
        recorder = JobRecorder.start(
            catalog, project_id="prj_x", project_name="p", collection="default", heartbeat=3600
        )
        expire(catalog, recorder.job_id)
        assert list_jobs(catalog)[0]["state"] == "interrupted"
        wake_up(monkeypatch)
        job = wait_for_job(catalog, state="running")
        assert job["lease_owner"] == "host:1" and job["finished_at"] is job["message"] is None
        recorder.finish("completed", exit_code=0)
        job = get_job(catalog, recorder.job_id)
    assert job["state"] == "completed" and job["finished_at"]
    states = [one["state"] for one in job["events"] if one["event"] == "state"]
    assert states == ["running", "interrupted", "running", "completed"]


def test_fr_job_13_heartbeats_keep_the_lease(tmp_path: Path) -> None:
    with Catalog.open(tmp_path) as catalog:
        recorder = JobRecorder.start(
            catalog,
            project_id="prj_x",
            project_name="p",
            collection="default",
            lease=1.0,
            heartbeat=0.1,
        )
        time.sleep(1.5)
        assert list_jobs(catalog)[0]["state"] == "running"
        recorder.finish("completed", exit_code=0)
        assert list_jobs(catalog)[0]["state"] == "completed"


def test_fr_job_02_progress_is_sampled(tmp_path: Path) -> None:
    with Catalog.open(tmp_path) as catalog:
        recorder = JobRecorder.start(
            catalog, project_id="prj_x", project_name="p", collection="default"
        )
        for done in range(1, 101):
            recorder({"event": "progress", "phase": "download", "done": done, "total": 100})
        recorder({"event": "log", "level": "debug", "message": "not kept"})
        recorder({"event": "log", "level": "info", "message": "kept"})
        recorder.finish("completed", exit_code=0)
        job = get_job(catalog, recorder.job_id)
    progress = [e for e in job["events"] if e["event"] == "progress"]
    assert 1 <= len(progress) <= 3  # the first and the last, not a hundred
    assert progress[-1]["done"] == 100
    assert job["progress"]["done"] == 100
    messages = [e.get("message") for e in job["events"] if e["event"] == "log"]
    assert messages == ["kept"]


def test_fr_job_05_cancel_reaches_the_owner(tmp_path: Path) -> None:
    stopped = threading.Event()
    with Catalog.open(tmp_path) as catalog:
        recorder = JobRecorder.start(
            catalog,
            project_id="prj_x",
            project_name="p",
            collection="default",
            heartbeat=0.05,
            on_cancel=stopped.set,
        )
        document = request_cancel(catalog, recorder.job_id)
        assert document["cancel_requested_at"]
        assert stopped.wait(5)
        recorder.finish("partial", exit_code=130)
        job = get_job(catalog, recorder.job_id)
        assert job["state"] == "cancelled"
        with pytest.raises(ConflictError):
            request_cancel(catalog, recorder.job_id)


def test_fr_job_05_maruvan_jobs_cancel_stops_a_run(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs_module, "HEARTBEAT", 0.1)
    storage = tmp_path / "storage"
    path = write_project(tmp_path, f"{base_url}/crw/slowbody")
    events: list[dict[str, Any]] = []
    errors: list[BaseException] = []

    def cancel() -> None:
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                job_ids = [e["job_id"] for e in list(events) if "job_id" in e]
                if job_ids:
                    result = cli("jobs", "cancel", job_ids[0], "--storage", str(storage))
                    assert result.exit_code == 0, result.output
                    return
                time.sleep(0.05)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=cancel)
    thread.start()
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        run(path, storage, events, on_cancel=_thread.interrupt_main)
    thread.join()
    assert not errors
    assert time.monotonic() - started < 8  # the stream lasts 10 s
    with Catalog.open(storage) as catalog:
        (job,) = list_jobs(catalog)
    assert job["state"] == "cancelled"
    assert job["exit_code"] == 130


# --- the command line ---------------------------------------------------------------------


def test_maruvan_jobs_list_and_show(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    assert cli("jobs", "list", "--storage", str(storage)).output.strip() == "no jobs yet"
    for name in ("first", "second"):
        path = write_project(tmp_path, f"{base_url}/file.bin", name=name)
        assert cli("run", str(path), "--storage", str(storage)).exit_code == 0

    listed = cli("jobs", "list", "--storage", str(storage), "--json")
    assert listed.exit_code == 0
    document = json.loads(listed.stdout)
    assert document["catalog"] == str(storage / CATALOG_FILE)
    assert [job["project"] for job in document["jobs"]] == ["second", "first"]
    assert {job["state"] for job in document["jobs"]} == {"completed"}

    only = json.loads(
        cli("jobs", "list", "--storage", str(storage), "--project", "first", "--json").stdout
    )
    assert [job["project"] for job in only["jobs"]] == ["first"]
    none = json.loads(
        cli("jobs", "list", "--storage", str(storage), "--state", "failed", "--json").stdout
    )
    assert none["jobs"] == []
    bad = cli("jobs", "list", "--storage", str(storage), "--state", "sleeping")
    assert bad.exit_code == ExitCode.USAGE

    job_id = document["jobs"][0]["job_id"]
    text = cli("jobs", "list", "--storage", str(storage))
    assert job_id in text.output and "completed" in text.output
    shown = cli("jobs", "show", job_id, "--storage", str(storage), "--json")
    assert shown.exit_code == 0
    detail = json.loads(shown.stdout)
    assert detail["job_id"] == job_id and detail["events"]
    assert detail["events_total"] >= len(detail["events"])
    shown_text = cli("jobs", "show", job_id, "--storage", str(storage))
    assert "state: completed" in shown_text.output and "events" in shown_text.output

    missing = cli("jobs", "show", JOB, "--storage", str(storage), "--json")
    assert missing.exit_code == ExitCode.USAGE
    assert "no job" in json.loads(missing.stdout)["message"]
    finished = cli("jobs", "cancel", job_id, "--storage", str(storage))
    assert finished.exit_code == ExitCode.CONFLICT


# --- rebuilt from the folders -------------------------------------------------------------


def test_fr_sto_08_reindex_builds_the_catalog_again(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    for name in ("first", "second"):
        path = write_project(tmp_path, f"{base_url}/file.bin", name=name)
        assert cli("run", str(path), "--storage", str(storage)).exit_code == 0
    with Catalog.open(storage) as catalog, catalog.write() as conn:
        before = {row.id: row.job_id for row in conn.execute(select(captures))}
        conn.execute(captures.delete())
        conn.execute(projects.delete())

    result = cli("reindex", "--storage", str(storage), "--json")
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["catalog"]["projects"] == 2
    assert document["catalog"]["captures"] == 2
    assert document["catalog"]["errors"] == []
    with Catalog.open(storage) as catalog, catalog.read() as conn:
        after = {row.id: row.job_id for row in conn.execute(select(captures))}
        assert len(list_jobs(catalog)) == 2  # the history of jobs stays
    assert after == before  # captures find their jobs again

    text = cli("reindex", "--storage", str(storage))
    assert "catalog: 2 projects, 2 captures" in text.output

    search_only = cli("reindex", "--storage", str(storage), "--search-only", "--json")
    assert "catalog" not in json.loads(search_only.stdout)


def test_fr_sto_08_reindex_reports_what_it_cannot_read(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    path = write_project(tmp_path, f"{base_url}/file.bin")
    assert cli("run", str(path), "--storage", str(storage)).exit_code == 0
    stray = storage / "collections" / "default" / "projects" / "stray"
    stray.mkdir()
    (stray / "project.yaml").write_text("name: stray\n", encoding="utf-8")  # never registered
    result = cli("reindex", "--storage", str(storage), "--json")
    assert result.exit_code == ExitCode.PARTIAL
    errors = json.loads(result.stdout)["catalog"]["errors"]
    assert [Path(e["path"]).name for e in errors] == ["stray"]
    assert "no project id" in errors[0]["error"]


# --- the file -----------------------------------------------------------------------------


def test_migrations_match_the_tables(tmp_path: Path) -> None:
    config = Config()
    config.set_main_option("script_location", str(Path(catalog_db.__file__).parent / "migrations"))
    script = ScriptDirectory.from_config(config)
    revisions = [s.revision for s in reversed(list(script.walk_revisions()))]
    assert tuple(revisions) == catalog_db.REVISIONS
    assert script.get_current_head() == catalog_db.REVISIONS[-1]
    with Catalog.open(tmp_path) as catalog, catalog.engine.connect() as conn:
        context = MigrationContext.configure(conn)
        assert context.get_current_revision() == catalog_db.REVISIONS[-1]
        assert compare_metadata(context, metadata) == []


def test_a_catalog_of_a_newer_maruvan_is_not_opened(tmp_path: Path) -> None:
    Catalog.open(tmp_path).close()
    with Catalog.open(tmp_path) as catalog, catalog.write() as conn:
        conn.exec_driver_sql("UPDATE alembic_version SET version_num = '9999'")
    with pytest.raises(CatalogUnavailable, match="newer Maruvan"):
        Catalog.open(tmp_path)
    result = cli("jobs", "list", "--storage", str(tmp_path), "--json")
    assert result.exit_code == ExitCode.UNAVAILABLE
    assert "newer Maruvan" in json.loads(result.stdout)["message"]


def test_a_missing_storage_is_a_usage_error(tmp_path: Path) -> None:
    for args in (("jobs", "show", JOB), ("jobs", "cancel", JOB), ("reindex",)):
        result = cli(*args, "--storage", str(tmp_path / "typo"), "--json")
        assert result.exit_code == ExitCode.USAGE, args
        assert "no storage at" in json.loads(result.stdout)["message"]
    assert not (tmp_path / "typo").exists()


def test_a_damaged_catalog_is_moved_aside(tmp_path: Path) -> None:
    (tmp_path / CATALOG_FILE).write_bytes(b"this is not a database" * 100)
    with Catalog.open(tmp_path) as catalog:
        assert catalog.recovered is not None and catalog.recovered.is_file()
        assert catalog.recovered.name.startswith(f"{CATALOG_FILE}.damaged-")
        assert list_jobs(catalog) == []
    result = cli("jobs", "list", "--storage", str(tmp_path))
    assert result.exit_code == 0


def test_a_locked_catalog_is_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(catalog_db, "BUSY_TIMEOUT", 0.1)
    Catalog.open(tmp_path).close()
    holder = sqlite3.connect(tmp_path / CATALOG_FILE, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        with (
            Catalog.open(tmp_path) as catalog,
            pytest.raises(CatalogUnavailable, match="locked"),
            catalog.write() as conn,
        ):
            conn.execute(update(jobs).values(priority=1))
    finally:
        holder.execute("ROLLBACK")
        holder.close()


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions that apply to this user",
)
def test_a_read_only_storage_keeps_its_catalog_in_the_cache(tmp_path: Path) -> None:
    storage = tmp_path / "storage"
    (storage / "collections").mkdir(parents=True)
    storage.chmod(0o555)
    try:
        with Catalog.open(storage) as catalog:
            assert catalog.in_cache
            assert not (storage / CATALOG_FILE).exists()
            assert list_jobs(catalog) == []
    finally:
        storage.chmod(0o755)
        shutil.rmtree(storage)
