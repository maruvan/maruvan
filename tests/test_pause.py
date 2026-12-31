"""Pause and resume a job; cancel with the partial capture discarded (FR-JOB-14)."""

from __future__ import annotations

import _thread
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from http_server import serve
from maruvan_cli.app import app
from maruvan_core.catalog import (
    Catalog,
    JobRecorder,
    claim,
    enqueue,
    get_job,
    list_jobs,
    request_cancel,
    request_pause,
    request_resume,
    settle,
)
from maruvan_core.catalog import jobs as jobs_module
from maruvan_core.errors import ConflictError
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, run_project


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def stored_project(root: Path, name: str = "p") -> Path:
    folder = root / "collections" / "default" / "projects" / name
    folder.mkdir(parents=True)
    (folder / "project.yaml").write_text("kind: project\nname: p\n", encoding="utf-8")
    return folder


def recorder(catalog: Catalog, stopped: threading.Event) -> JobRecorder:
    return JobRecorder.start(
        catalog,
        project_id="prj_x",
        project_name="p",
        collection="default",
        heartbeat=0.05,
        on_cancel=stopped.set,
    )


def test_fr_job_14_a_running_job_pauses_and_is_queued_again(tmp_path: Path) -> None:
    stored_project(tmp_path)
    stopped = threading.Event()
    with Catalog.open(tmp_path) as catalog:
        run = recorder(catalog, stopped)
        asked = request_pause(catalog, run.job_id)
        assert asked["state"] == "running" and asked["stop_mode"] == "pause"
        assert stopped.wait(5)  # the run hears it at its heartbeat, as a cancel
        run.finish("partial", exit_code=130)
        job = get_job(catalog, run.job_id)
        assert job["state"] == "paused"
        with pytest.raises(ConflictError):
            request_pause(catalog, run.job_id)

        resumed = request_resume(catalog, run.job_id, tmp_path)
        assert resumed["state"] == "queued" and resumed["origin"] == "queue"
        assert Path(resumed["options"]["target"]).parts[-3:] == ("projects", "p", "project.yaml")
        assert resumed["cancel_requested_at"] is None and resumed["stop_mode"] is None
        with pytest.raises(ConflictError):
            request_resume(catalog, run.job_id, tmp_path)  # not paused any more


def test_fr_job_14_a_queued_job_pauses_at_once_and_a_paused_one_cancels(tmp_path: Path) -> None:
    with Catalog.open(tmp_path) as catalog:
        job = enqueue(
            catalog,
            project_id="prj_q",
            project_name="q",
            collection="default",
            options={"target": "/x/q.yaml", "fresh": True},
        )
        paused = request_pause(catalog, job["job_id"])
        assert paused["state"] == "paused" and paused["message"] == "paused before it started"
        assert claim(catalog, "worker-1", limit=2) is None  # a paused job is not taken
        resumed = request_resume(catalog, job["job_id"], tmp_path)
        assert resumed["options"] == {"target": "/x/q.yaml"}  # continues, not afresh

        request_pause(catalog, job["job_id"])
        cancelled = request_cancel(catalog, job["job_id"])
        assert (
            cancelled["state"] == "cancelled" and cancelled["message"] == "cancelled while paused"
        )


def test_fr_job_14_a_worker_run_that_paused_is_not_queued_again(tmp_path: Path) -> None:
    with Catalog.open(tmp_path) as catalog:
        job = enqueue(
            catalog,
            project_id="prj_w",
            project_name="w",
            collection="default",
            options={"target": "/x/w.yaml"},
        )
        claimed = claim(catalog, "worker-1", limit=2)
        assert claimed is not None and claimed["job_id"] == job["job_id"]
        request_pause(catalog, job["job_id"])
        # the run was stopped and could not record its end: the worker settles it
        done = settle(catalog, job["job_id"], "worker-1", exit_code=130, message="stopped")
        assert done is not None and done["state"] == "paused"


def write_project(directory: Path, url: str) -> Path:
    path = directory / "report.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: report\ntitle: Annual report\n'
        "description: A file.\n"
        f"target:\n  url: {url}\n  type: file\n  scope: file\nstrategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    return path


def stop_while_running(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch, *command: str
) -> tuple[Path, dict[str, Any]]:
    """Start a slow download and stop it from another thread with ``maruvan jobs ...``."""
    monkeypatch.setattr(jobs_module, "HEARTBEAT", 0.1)
    storage = tmp_path / "storage"
    path = write_project(tmp_path, f"{base_url}/crw/slowbody")
    events: list[dict[str, Any]] = []
    errors: list[BaseException] = []

    def stop() -> None:
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                job_ids = [e["job_id"] for e in list(events) if "job_id" in e]
                if job_ids:
                    result = CliRunner().invoke(
                        app, ["jobs", *command, job_ids[0], "--storage", str(storage)]
                    )
                    assert result.exit_code == 0, result.output
                    return
                time.sleep(0.05)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=stop)
    thread.start()
    with pytest.raises(KeyboardInterrupt):
        run_project(
            RunRequest(
                path=path,
                storage_root=storage,
                events=Emitter(events.append),
                http_backoff=0.0,
                http_retries=0,
                on_cancel=_thread.interrupt_main,
            )
        )
    thread.join()
    assert not errors
    with Catalog.open(storage) as catalog:
        (job,) = list_jobs(catalog)
    return storage, job


def captures_of(storage: Path) -> list[str]:
    folder = storage / "collections" / "default" / "projects" / "report" / "captures"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def test_fr_job_14_jobs_pause_keeps_the_partial_capture(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage, job = stop_while_running(tmp_path, base_url, monkeypatch, "pause")
    assert job["state"] == "paused"
    assert [name for name in captures_of(storage) if name.endswith(".partial")]
    resumed = CliRunner().invoke(
        app, ["jobs", "resume", job["job_id"], "--storage", str(storage), "--json"]
    )
    assert resumed.exit_code == 0, resumed.output
    document = json.loads(resumed.stdout)
    assert document["state"] == "queued" and document["origin"] == "queue"


def test_fr_job_14_cancel_discard_sends_the_partial_capture_to_the_trash(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage, job = stop_while_running(tmp_path, base_url, monkeypatch, "cancel", "--discard")
    assert job["state"] == "cancelled" and job["stop_mode"] == "discard"
    assert captures_of(storage) == []  # nothing kept for a resume
    listed = CliRunner().invoke(app, ["trash", "list", "--json", "--storage", str(storage)])
    [item] = json.loads(listed.stdout)["items"]
    assert item["kind"] == "capture" and item["original"].endswith(".partial")


def test_fr_job_14_cancel_discard_of_a_paused_job(tmp_path: Path) -> None:
    storage = tmp_path / "storage"
    project = stored_project(storage, "report")
    partial = project / "captures" / "20260101T000000Z-cap_KEPT.partial"
    partial.mkdir(parents=True)
    (partial / "maruvan-resume.json").write_text('{"capture_id": "cap_KEPT"}', "utf-8")
    with Catalog.open(storage) as catalog:
        job = enqueue(
            catalog,
            project_id="prj_r",
            project_name="report",
            collection="default",
            options={"target": "/x/report.yaml"},
        )
        request_pause(catalog, job["job_id"])
    result = CliRunner().invoke(
        app, ["jobs", "cancel", job["job_id"], "--discard", "--json", "--storage", str(storage)]
    )
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["state"] == "cancelled"
    assert [item["capture_id"] for item in document["trashed"]] == ["cap_KEPT"]
    assert not partial.exists()
