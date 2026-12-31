"""Integrity checks on a schedule and the notice of damage (FR-STO-16)."""

from __future__ import annotations

import datetime as dt
import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import Result
from sqlalchemy import update
from typer.testing import CliRunner

import maruvan_core.integrity as integrity
import maruvan_core.verify as verify
from http_server import serve
from maruvan_cli import worker as worker_module
from maruvan_cli.app import app
from maruvan_cli.worker import Worker
from maruvan_core.catalog import (
    Catalog,
    JobRecorder,
    damaged_captures,
    get_job,
    last_checks,
    list_jobs,
    request_pause,
)
from maruvan_core.catalog.db import utc_now
from maruvan_core.catalog.schema import integrity_checks
from maruvan_core.errors import ConflictError, Unavailable
from maruvan_core.exitcodes import ExitCode
from maruvan_core.integrity import add_integrity, check_due, damage_note, due_captures
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.storage import Storage

LATER = dt.timedelta(days=31)


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def write_project(directory: Path, url: str, name: str) -> Path:
    path = directory / f"{name}.yaml"
    path.write_text(
        f'maruvan: "1.0"\nkind: project\nname: {name}\n'
        f"title: Annual report\ndescription: A file published on the site.\n"
        f"target:\n  url: {url}/file.bin\n  type: file\n  scope: file\n"
        f"strategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    return path


def capture(directory: Path, url: str, name: str) -> Path:
    result = run_project(
        RunRequest(
            path=write_project(directory, url, name),
            storage_root=directory / "storage",
            http_backoff=0,
        )
    )
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    return result.capture_dir


@pytest.fixture
def captures(tmp_path: Path, base_url: str) -> list[Path]:
    return [capture(tmp_path, base_url, name) for name in ("one", "two")]


@pytest.fixture
def storage(tmp_path: Path) -> Storage:
    return Storage(tmp_path / "storage")


@pytest.fixture
def catalog(captures: list[Path], storage: Storage) -> Iterator[Catalog]:
    with Catalog.open(storage.root) as opened:
        yield opened


def damage(capture_dir: Path) -> Path:
    """Change a byte of a saved file, as a failing disk would."""
    file = next(
        p
        for p in sorted((capture_dir / "data").rglob("*"))
        if p.is_file() and p.stat().st_size > 10
    )
    content = bytearray(file.read_bytes())
    content[5] ^= 0xFF
    file.chmod(0o644)  # a finished package is read-only (FR-STO-15)
    file.write_bytes(bytes(content))
    return file


def age_checks(catalog: Catalog, days: int) -> None:
    with catalog.write() as conn:
        conn.execute(
            update(integrity_checks).values(checked_at=utc_now() - dt.timedelta(days=days))
        )


def cli(storage: Storage, *args: str) -> Result:
    return CliRunner().invoke(app, [*args, "--storage", str(storage.root)])


# --- what is due --------------------------------------------------------------------------


def test_fr_sto_16_captures_are_due_monthly(
    captures: list[Path], storage: Storage, catalog: Catalog
) -> None:
    now = utc_now()
    assert due_captures(storage, catalog, now=now) == []  # sealed a moment ago
    assert due_captures(storage, catalog, now=now + LATER) == captures
    check_due(storage, catalog, days=0)
    assert due_captures(storage, catalog, now=now) == []
    assert due_captures(storage, catalog, now=now + LATER) == captures


def test_the_longest_waiting_capture_comes_first(
    captures: list[Path], storage: Storage, catalog: Catalog
) -> None:
    check_due(storage, catalog, days=0)
    age_checks(catalog, 40)
    integrity.check_now(storage.root, [captures[0]])
    age = {path: last_checks(catalog)[path.name[-30:]]["checked_at"] for path in captures}
    assert age[captures[0]] > age[captures[1]]
    assert due_captures(storage, catalog) == [captures[1]]
    assert due_captures(storage, catalog, days=0) == [captures[1], captures[0]]


def test_a_check_from_the_future_proves_nothing(
    captures: list[Path], storage: Storage, catalog: Catalog
) -> None:
    check_due(storage, catalog, days=0)
    age_checks(catalog, -400)
    assert due_captures(storage, catalog) == captures


# --- the check as a job -------------------------------------------------------------------


def test_fr_sto_16_a_check_is_a_job_and_damage_stays_known(
    captures: list[Path], storage: Storage, catalog: Catalog
) -> None:
    clean = check_due(storage, catalog, days=0)
    assert clean.job_id is not None and not clean.damaged
    job = get_job(catalog, clean.job_id)
    assert (job["kind"], job["state"], job["exit_code"]) == ("verify", "completed", 0)
    assert job["project"] is None and "2 captures checked" in job["message"]
    assert damage_note(catalog, storage.root) is None

    file = damage(captures[1])
    original = file.read_bytes()
    found = check_due(storage, catalog, days=0)
    assert [report.path for report in found.damaged] == [captures[1]]
    assert found.job_id is not None
    job = get_job(catalog, found.job_id)
    assert (job["state"], job["exit_code"]) == ("failed", int(ExitCode.INVALID))
    assert "damaged: 1 of 2" in job["message"] and captures[1].name[-30:] in job["message"]
    assert any("sha256" in str(e.get("message")) for e in job["events"])

    note = damage_note(catalog, storage.root)
    assert note is not None and captures[1].name in note and "maruvan verify --damaged" in note
    assert check_due(storage, catalog).job_id is None  # nothing is due: no job...
    assert damage_note(catalog, storage.root) == note  # ...and the damage is not forgotten

    content = bytearray(original)
    content[5] ^= 0xFF  # the file restored from a copy
    file.write_bytes(bytes(content))
    integrity.check_now(storage.root, captures[1:])
    assert damage_note(catalog, storage.root) is None


def test_a_stopped_check_goes_on_with_the_rest(
    captures: list[Path], storage: Storage, catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = integrity.verify_capture

    def stop_at_second(path: Path) -> verify.VerifyReport:
        if path == captures[1]:
            raise KeyboardInterrupt
        return real(path)

    age_new_captures(monkeypatch)
    monkeypatch.setattr(integrity, "verify_capture", stop_at_second)
    result = cli(storage, "verify", "--due", "--json")
    assert result.exit_code == 130
    assert "goes on with the rest" in result.stderr
    job = list_jobs(catalog, limit=1)[0]
    assert (job["kind"], job["state"], job["exit_code"]) == ("verify", "cancelled", 130)
    assert "after 1 of 2" in job["message"]

    monkeypatch.setattr(integrity, "verify_capture", real)
    rest = check_due(storage, catalog)
    assert [report.path for report in rest.reports] == [captures[1]]


def age_new_captures(monkeypatch: pytest.MonkeyPatch) -> None:
    """Captures that nobody checked look two months old."""
    old = utc_now() - dt.timedelta(days=60)
    monkeypatch.setattr(integrity, "_finished_at", lambda path: old)


def test_a_storage_that_disappears_is_not_damage(
    captures: list[Path],
    storage: Storage,
    catalog: Catalog,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = integrity.verify_capture

    def unplugged(path: Path) -> verify.VerifyReport:
        (storage.root / "collections").rename(tmp_path / "unplugged")
        return real(path)

    monkeypatch.setattr(integrity, "verify_capture", unplugged)
    with pytest.raises(Unavailable, match="is it connected"):
        check_due(storage, catalog, days=0)
    assert last_checks(catalog) == {}
    job = list_jobs(catalog, limit=1)[0]
    assert (job["state"], job["exit_code"]) == ("failed", int(ExitCode.UNAVAILABLE))

    # a scheduler hears of it too: "nothing to check" would hide a disk that is not there
    result = cli(storage, "verify", "--due")
    assert result.exit_code == ExitCode.UNAVAILABLE and "connected" in result.stderr


def test_a_capture_that_leaves_during_the_check_is_skipped(
    captures: list[Path],
    storage: Storage,
    catalog: Catalog,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = integrity.verify_capture

    def moved(path: Path) -> verify.VerifyReport:
        if path == captures[0]:
            path.rename(tmp_path / "elsewhere")
        return real(path)

    monkeypatch.setattr(integrity, "verify_capture", moved)
    result = check_due(storage, catalog, days=0)
    assert [report.path for report in result.reports] == [captures[1]]
    assert not result.damaged and len(last_checks(catalog)) == 1


def test_one_check_at_a_time_and_no_pause(
    captures: list[Path], storage: Storage, catalog: Catalog
) -> None:
    running = JobRecorder.start(
        catalog, kind="verify", project_id=None, project_name=None, collection=None
    )
    try:
        with pytest.raises(ConflictError, match="already runs"):
            check_due(storage, catalog, days=0)
        result = cli(storage, "verify", "--due", "--max-age", "0", "--json")
        assert result.exit_code == ExitCode.CONFLICT
        assert running.job_id in json.loads(result.stdout)["message"]
        with pytest.raises(ConflictError, match="cancel it instead"):
            request_pause(catalog, running.job_id)
    finally:
        running.finish("completed", exit_code=0)
    assert check_due(storage, catalog, days=0).job_id is not None


# --- what counts as damage ----------------------------------------------------------------


def test_an_unreadable_file_is_damage(
    captures: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = verify.sha256_file
    payload = next(p for p in sorted((captures[0] / "data").rglob("*")) if p.is_file())

    def bad_sector(path: Path) -> str:
        if path == payload:
            raise OSError(5, "Input/output error")
        return real(path)

    monkeypatch.setattr(verify, "sha256_file", bad_sector)
    report = verify.verify_capture(captures[0])
    assert [p.kind for p in report.problems] == ["unreadable"]
    assert "Input/output error" in report.problems[0].message


def test_a_capture_without_its_manifest_is_damaged_not_absent(
    captures: list[Path], storage: Storage, catalog: Catalog
) -> None:
    (captures[0] / "maruvan.json").chmod(0o644)  # Windows does not delete a read-only file
    (captures[0] / "maruvan.json").unlink()
    assert due_captures(storage, catalog) == [captures[0]]  # nothing says it is fresh
    result = check_due(storage, catalog)
    assert [p.path for p in result.reports[0].problems] == ["maruvan.json"]
    assert result.reports[0].capture_id == captures[0].name[-30:]
    assert cli(storage, "verify", "--all").exit_code == ExitCode.INVALID


# --- the catalog keeps up with the storage ------------------------------------------------


def test_the_notice_follows_the_capture(
    captures: list[Path], storage: Storage, catalog: Catalog
) -> None:
    damage(captures[0])
    check_due(storage, catalog, days=0)
    assert cli(storage, "project", "rename", "one", "uno").exit_code == 0
    note = damage_note(catalog, storage.root)
    assert note is not None and "projects/uno/" in note.replace("\\", "/")
    assert cli(storage, "reindex").exit_code == 0
    assert damage_note(catalog, storage.root) == note  # history survives a rebuild

    moved = storage.root / "collections/default/projects/uno/captures" / captures[0].name
    assert cli(storage, "captures", "delete", str(moved)).exit_code == 0
    assert damage_note(catalog, storage.root) is None
    assert damaged_captures(catalog, storage.root) == []


# --- commands -----------------------------------------------------------------------------


def test_cli_due_damaged_and_the_notices(
    captures: list[Path], storage: Storage, tmp_path: Path, base_url: str
) -> None:
    fresh = cli(storage, "verify", "--due")
    assert fresh.exit_code == 0 and "nothing to check" in fresh.stdout
    assert json.loads(cli(storage, "verify", "--due", "--json").stdout) == {
        "valid": True,
        "captures": [],
        "job_id": None,
    }
    assert "no damaged captures" in cli(storage, "verify", "--damaged").stdout

    file = damage(captures[0])
    result = cli(storage, "verify", "--due", "--max-age", "0", "--json")
    assert result.exit_code == ExitCode.INVALID
    document = json.loads(result.stdout)
    assert document["job_id"].startswith("job_")
    assert [c["valid"] for c in document["captures"]] == [False, True]

    again = cli(storage, "verify", "--damaged")
    assert again.exit_code == ExitCode.INVALID
    assert file.name in again.stderr and captures[1].name not in again.stdout

    listed = cli(storage, "captures", "list", "one")
    assert "DAMAGED on 20" in listed.stdout
    item = json.loads(cli(storage, "captures", "list", "one", "--json").stdout)[0]
    assert item["integrity"]["valid"] is False and item["integrity"]["problems"] == 1
    assert "ok on 20" in cli(storage, "captures", "list", "two").stdout

    jobs = cli(storage, "jobs", "list")
    assert "(integrity check)" in jobs.stdout
    assert "1 capture is damaged" in jobs.stderr and captures[0].name in jobs.stderr
    shown = cli(storage, "jobs", "show", document["job_id"])
    assert "kind: verify" in shown.stdout

    three = write_project(tmp_path, base_url, "three")
    run = cli(storage, "run", str(three))
    assert run.exit_code == 0 and "1 capture is damaged" in run.stderr
    run = cli(storage, "run", str(three), "--json")
    assert json.loads(run.stdout)["exit_code"] == 0 and "1 capture is damaged" in run.stderr


@pytest.mark.parametrize(
    "args",
    [
        ["--due", "one"],
        ["--due", "--all"],
        ["--damaged", "--all"],
        ["--damaged", "--due"],
        ["one", "--max-age", "5"],
    ],
)
def test_cli_verify_usage(captures: list[Path], storage: Storage, args: list[str]) -> None:
    assert cli(storage, "verify", *args).exit_code == ExitCode.USAGE


def test_a_check_by_hand_works_without_a_catalog(
    captures: list[Path], storage: Storage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(root: Path) -> Catalog:
        raise Unavailable("the disk is full")

    monkeypatch.setattr(Catalog, "open", refused)
    result = cli(storage, "verify", "--all")
    assert result.exit_code == 0 and result.stdout.count(": ok (") == 2
    assert "not kept in the catalog: the disk is full" in result.stderr

    monkeypatch.undo()
    # a copy outside the storage is checked, and says nothing about the capture in it
    copy = tmp_path / "copy" / captures[0].name
    shutil.copytree(captures[0], copy)
    damage(copy)
    assert cli(storage, "verify", str(copy)).exit_code == ExitCode.INVALID
    with Catalog.open(storage.root) as catalog:
        assert last_checks(catalog) == {}


def test_listing_does_not_create_a_catalog(captures: list[Path], storage: Storage) -> None:
    for file in storage.root.glob("maruvan.db*"):
        file.unlink()
    items: list[dict[str, Any]] = [{"capture_id": "cap_x", "path": str(captures[0])}]
    assert add_integrity(storage.root, items)[0]["integrity"] is None
    assert not (storage.root / "maruvan.db").exists()


# --- maruvan worker -----------------------------------------------------------------------


def test_fr_sto_16_the_worker_checks_what_is_due(
    captures: list[Path], storage: Storage, catalog: Catalog
) -> None:
    check_due(storage, catalog, days=0)
    age_checks(catalog, 40)
    file = damage(captures[1])

    result = cli(storage, "worker", "--exit-when-idle", "--verify-every", "0", "--json")
    assert result.exit_code == 0
    assert json.loads(result.stdout)["integrity_checks"] == []

    result = cli(storage, "worker", "--exit-when-idle", "--json")
    assert result.exit_code == 0, result.output
    checks = json.loads(result.stdout)["integrity_checks"]
    assert len(checks) == 1 and checks[0]["captures"] == 2
    assert [report["path"] for report in checks[0]["damaged"]] == [str(captures[1])]
    assert "damaged capture" in result.stderr and file.name in result.stderr
    job = get_job(catalog, checks[0]["job_id"])
    assert (job["kind"], job["state"]) == ("verify", "failed")

    # checked now: nothing is due, no job, and the notice at the start stays
    result = cli(storage, "worker", "--exit-when-idle")
    assert result.exit_code == 0 and "1 capture is damaged" in result.stderr
    assert len(list_jobs(catalog)) == 4  # two captures and two checks


def test_the_worker_looks_once_a_day_and_stops_its_check(
    captures: list[Path], storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[list[str]] = []

    class Process:
        pid = 0

        def __init__(self) -> None:
            self.code: int | None = None

        def poll(self) -> int | None:
            return self.code

    processes: list[Process] = []

    def spawn(args: list[str], *rest: Any, **options: Any) -> Process:
        assert options == {"background": True}
        started.append(args)
        processes.append(Process())
        return processes[-1]

    clock = [1_000_000.0]
    monkeypatch.setattr(worker_module, "_spawn", spawn)
    monkeypatch.setattr(worker_module, "_interrupt", lambda process: setattr(process, "code", 130))
    monkeypatch.setattr(worker_module.time, "time", lambda: clock[0])
    said: list[str] = []
    worker = Worker(
        storage.root, workers=1, verify_every=30, report=lambda kind, item: said.append(kind)
    )
    worker._start_check()
    worker._start_check()  # one at a time
    assert len(started) == 1 and started[0][-4:-2] == ["--max-age", "30"]
    processes[0].code = 8
    worker._collect_check()
    assert worker.check is None and said == ["warning"]  # it did not finish: say so
    clock[0] += 3600
    worker._start_check()
    assert len(started) == 1
    clock[0] += 86400
    worker._start_check()
    assert len(started) == 2
    worker.stop()
    worker._stop_runs()
    worker._collect_check()
    assert worker.check is None and said == ["warning"]  # stopped with the worker: no news
