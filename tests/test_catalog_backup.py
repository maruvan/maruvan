"""Daily backups of the catalog and the restore of a damaged one (NFR-REL-02)."""

from __future__ import annotations

import datetime as dt
import logging
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from maruvan_cli.app import app
from maruvan_core.catalog import (
    CATALOG_FILE,
    Catalog,
    claim,
    enqueue,
    get_job,
    list_jobs,
    request_pause,
)
from maruvan_core.catalog import backup as backup_module
from maruvan_core.catalog import db as catalog_db
from maruvan_core.catalog.backup import KEEP, backup_if_due, backups_of
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, run_project

DAY = dt.datetime(2026, 12, 22, 9, 0, tzinfo=dt.UTC)


def add_job(catalog: Catalog, name: str) -> str:
    job = enqueue(
        catalog,
        project_id=f"prj_{name}",
        project_name=name,
        collection="default",
        options={"target": f"/x/{name}.yaml"},
    )
    return str(job["job_id"])


def on_day(monkeypatch: pytest.MonkeyPatch, now: dt.datetime) -> None:
    monkeypatch.setattr(catalog_db, "utc_now", lambda: now)


def names(root: Path) -> list[str]:
    return [p.name for p in backups_of(root / CATALOG_FILE)]


def damage(root: Path) -> None:
    (root / CATALOG_FILE).write_bytes(b"this is not a database" * 100)
    for suffix in ("-wal", "-shm"):
        (root / (CATALOG_FILE + suffix)).unlink(missing_ok=True)


def test_nfr_rel_02_one_backup_a_day_and_seven_stay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    on_day(monkeypatch, DAY)
    with Catalog.open(tmp_path) as catalog:
        assert names(tmp_path) == []  # no jobs yet: reindex can build the rest again
        first = add_job(catalog, "a")
    with Catalog.open(tmp_path) as catalog:
        add_job(catalog, "b")
    [backup] = backups_of(tmp_path / CATALOG_FILE)
    assert backup == tmp_path / "backups" / "maruvan-20261222.db"
    with closing(sqlite3.connect(backup)) as conn:  # a file on its own, readable by itself
        assert [row[0] for row in conn.execute("SELECT id FROM jobs")] == [first]
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("delete",)

    made = backup.stat().st_mtime_ns
    Catalog.open(tmp_path).close()  # the same day: the copy stays as it is
    assert backup.stat().st_mtime_ns == made

    own = tmp_path / "backups" / "before-the-move.db"
    own.write_bytes(b"put here by hand")
    left = tmp_path / "backups" / "maruvan-20261201.db.4242.tmp"
    left.write_bytes(b"a killed process")
    os.utime(left, (0, 0))
    for day in range(1, KEEP + 2):
        on_day(monkeypatch, DAY + dt.timedelta(days=day))
        Catalog.open(tmp_path).close()
    kept = names(tmp_path)
    assert len(kept) == KEEP
    assert kept[0] == "maruvan-20261224.db" and kept[-1] == "maruvan-20261230.db"
    assert sorted(p.name for p in (tmp_path / "backups").iterdir()) == [own.name, *kept]


def test_nfr_rel_02_a_backup_while_another_connection_writes(tmp_path: Path) -> None:
    with Catalog.open(tmp_path) as catalog:
        job = add_job(catalog, "a")
        with catalog.write():  # another process holds the write lock
            made = backup_if_due(tmp_path / CATALOG_FILE, DAY)
    assert made is not None
    with closing(sqlite3.connect(made)) as conn:
        assert conn.execute("SELECT id FROM jobs").fetchall() == [(job,)]


def test_nfr_rel_02_a_damaged_catalog_is_restored_from_the_last_good_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    on_day(monkeypatch, DAY)
    with Catalog.open(tmp_path) as catalog:
        paused = add_job(catalog, "paused")
        request_pause(catalog, paused)
        running = add_job(catalog, "running")
        assert claim(catalog, "worker-1", limit=2)
        queued = add_job(catalog, "queued")
    Catalog.open(tmp_path).close()  # makes the backup of the day
    with Catalog.open(tmp_path) as catalog:
        later = add_job(catalog, "later")
    newer = tmp_path / "backups" / "maruvan-20261223.db"
    newer.write_bytes(b"a backup that went bad")
    damage(tmp_path)

    with Catalog.open(tmp_path) as catalog:
        assert catalog.recovered is not None and catalog.recovered.is_file()
        assert catalog.restored_from == tmp_path / "backups" / "maruvan-20261222.db"
        assert catalog.recovery_note is not None
        assert "restored from the backup" in catalog.recovery_note
        states = {job["job_id"]: job["state"] for job in list_jobs(catalog)}
        assert later not in states  # recorded after the backup
        # a worker must not run again what may have run since the backup
        assert states == {paused: "paused", running: "interrupted", queued: "interrupted"}
        assert claim(catalog, "worker-2", limit=2) is None
        job = get_job(catalog, queued)
        assert "restored from maruvan-20261222.db" in job["message"]
        assert job["finished_at"] and job["events"][-1]["event"] == "state"
    assert not list(tmp_path.rglob("*.tmp"))
    with Catalog.open(tmp_path) as catalog:
        assert catalog.recovery_note is None  # told once


def test_nfr_rel_02_the_cli_tells_about_a_restore(tmp_path: Path) -> None:
    with Catalog.open(tmp_path) as catalog:
        job = add_job(catalog, "a")
    Catalog.open(tmp_path).close()
    damage(tmp_path)
    result = CliRunner().invoke(app, ["jobs", "list", "--storage", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "warning: the catalog was damaged" in result.stderr
    assert "restored from the backup" in result.stderr
    assert job in result.stdout


def test_nfr_rel_02_queueing_a_project_tells_about_a_restore(tmp_path: Path) -> None:
    storage = tmp_path / "storage"
    storage.mkdir()
    with Catalog.open(storage) as catalog:
        add_job(catalog, "a")
    Catalog.open(storage).close()
    damage(storage)
    project = tmp_path / "report.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: report\ntitle: Report\ndescription: A file.\n'
        "target:\n  url: https://example.org/a.pdf\n  type: file\n  scope: file\n"
        "strategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    events: list[dict[str, Any]] = []
    queued = run_project(
        RunRequest(
            path=project,
            storage_root=storage,
            events=Emitter(events.append),
            queue={"target": str(project)},
        )
    )
    assert queued.exit_code == 0 and queued.job_id
    warnings = [e["message"] for e in events if e["event"] == "warning"]
    assert any("restored from the backup" in message for message in warnings)


def test_nfr_rel_02_a_failed_backup_only_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    on_day(monkeypatch, DAY)
    with Catalog.open(tmp_path) as catalog:
        add_job(catalog, "a")
    Catalog.open(tmp_path).close()
    on_day(monkeypatch, DAY + dt.timedelta(days=1))
    with caplog.at_level(logging.WARNING), monkeypatch.context() as patched:
        patched.setattr(backup_module, "_problem", lambda path: "row 1 missing from index")
        with Catalog.open(tmp_path) as catalog:
            assert len(list_jobs(catalog)) == 1
    assert "is damaged (row 1 missing from index): it was not backed up" in caplog.text
    assert names(tmp_path) == ["maruvan-20261222.db"]  # the good copy is not pushed out

    blocked = tmp_path / "other"
    blocked.mkdir()
    with Catalog.open(blocked) as catalog:
        add_job(catalog, "a")
    (blocked / "backups").write_text("a file in the place of the folder", encoding="utf-8")
    caplog.clear()
    with caplog.at_level(logging.WARNING), Catalog.open(blocked) as catalog:
        assert len(list_jobs(catalog)) == 1
    assert "was not backed up" in caplog.text
