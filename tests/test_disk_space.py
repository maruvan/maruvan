"""Free disk space of a capture: the dry run warns, a low disk pauses the job (FR-JOB-09)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import maruvan_core.diskspace as diskspace
from http_server import FILE_BODY, serve
from maruvan_core.diskspace import DiskGuard, DiskSpace, estimate_warning, reserve_for
from maruvan_core.errors import UsageError
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, run_project

GB = 1000**3


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


class Disk:
    """A disk of 100 GB whose free space follows a script, then stays at the last value."""

    def __init__(self, *free: int) -> None:
        self.free = list(free)
        self.calls = 0

    def __call__(self, path: Path) -> tuple[int, int]:
        self.calls += 1
        value = self.free.pop(0) if len(self.free) > 1 else self.free[0]
        return value, 100 * GB


@pytest.fixture(autouse=True)
def _real_reserve(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(diskspace.RESERVE_ENV, raising=False)  # max(5 GB, 5%)


@pytest.fixture
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(diskspace, "POLL_SECONDS", 0.01)


def test_fr_job_09_the_reserve() -> None:
    assert reserve_for(50 * GB) == 5 * GB  # at least 5 GB
    assert reserve_for(1000 * GB) == 50 * GB  # 5% of a large disk
    space = DiskSpace(Path("/"), 6 * GB, 100 * GB)
    assert space.reserve == 5 * GB and space.usable == GB and not space.short
    assert DiskSpace(Path("/"), 4 * GB, 100 * GB).short


def test_fr_job_09_min_free_space_overrides_the_reserve(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(diskspace.RESERVE_ENV, "2GB")
    assert reserve_for(1000 * GB) == 2 * GB
    monkeypatch.setenv(diskspace.RESERVE_ENV, "0")
    assert not DiskSpace(Path("/"), 0, 100 * GB).short  # the check is off
    monkeypatch.setenv(diskspace.RESERVE_ENV, "a lot")
    with pytest.raises(UsageError, match="is not a size"):
        reserve_for(GB)


def test_fr_job_09_the_estimate_against_the_free_space() -> None:
    space = DiskSpace(Path("/data"), 6 * GB, 100 * GB)
    assert estimate_warning(space, GB) is None  # fits above the reserve
    assert estimate_warning(space, None) is None  # no estimate
    warning = estimate_warning(space, 3 * GB)
    assert warning is not None
    assert "estimated at 3.0 GB" in warning and "6.0 GB free and keeps 5.0 GB free" in warning


def test_fr_job_09_a_low_disk_pauses_until_space_is_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fast: None
) -> None:
    disk = Disk(4 * GB, 4 * GB, 4 * GB, 20 * GB)
    monkeypatch.setattr(diskspace, "_usage", disk)
    events: list[dict[str, Any]] = []
    clock = [0.0]
    guard = DiskGuard(tmp_path, Emitter(events.append), clock=lambda: clock[0])
    asyncio.run(guard.wait())
    assert guard.pauses == 1 and disk.calls == 4
    kinds = [(e["event"], e.get("state")) for e in events]
    assert kinds == [("wait", None), ("state", "waiting"), ("log", None), ("state", "running")]
    assert "below the reserve 5.0 GB" in events[0]["message"]
    assert "free disk space is back (20.0 GB)" in events[2]["message"]

    asyncio.run(guard.wait())  # within a second: the disk is not asked again
    assert disk.calls == 4
    clock[0] += 2
    asyncio.run(guard.wait())
    assert disk.calls == 5 and guard.pauses == 1


def write_project(tmp_path: Path, url: str) -> Path:
    path = tmp_path / "report.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: report\ntitle: Annual report\n'
        "description: A file on the site.\n"
        f"target:\n  url: {url}\n  type: file\n  scope: file\n"
        "strategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    return path


def test_fr_job_09_a_capture_waits_for_space(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch, fast: None
) -> None:
    monkeypatch.setattr(diskspace, "_usage", Disk(4 * GB, 4 * GB, 20 * GB))
    events: list[dict[str, Any]] = []
    result = run_project(
        RunRequest(
            path=write_project(tmp_path, f"{base_url}/file.bin"),
            storage_root=tmp_path / "storage",
            events=Emitter(events.append),
        )
    )
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    states = [e["state"] for e in events if e["event"] == "state"]
    assert states == ["running", "waiting", "running"]  # paused once, then went on
    assert any(e["event"] == "wait" and "reserve" in e["message"] for e in events)
    log = (result.capture_dir / "data" / "logs" / "maruvan.jsonl").read_text(encoding="utf-8")
    assert '"state": "waiting"' in log  # the pause is in the job log


def test_fr_job_09_the_dry_run_warns(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 100 GB disk keeps 5 GB; 100 KB above it is less than the file of 200 KB
    monkeypatch.setattr(diskspace, "_usage", Disk(5 * GB + 100_000))
    result = run_project(
        RunRequest(
            path=write_project(tmp_path, f"{base_url}/file.bin"),
            storage_root=tmp_path / "storage",
            events=Emitter(None),
            dry_run=True,
        )
    )
    assert result.exit_code == 0, result.message
    assert result.plan is not None
    assert result.plan["estimate"]["bytes"] == len(FILE_BODY)
    [warning] = [w for w in result.plan["warnings"] if "FR-JOB-09" in w]
    assert "keeps 5.0 GB free" in warning
    assert json.dumps(result.plan)  # still a JSON document

    monkeypatch.setattr(diskspace, "_usage", Disk(50 * GB))
    roomy = run_project(
        RunRequest(
            path=write_project(tmp_path, f"{base_url}/file.bin"),
            storage_root=tmp_path / "storage",
            events=Emitter(None),
            dry_run=True,
        )
    )
    assert roomy.plan is not None
    assert not any("FR-JOB-09" in w for w in roomy.plan.get("warnings", []))
