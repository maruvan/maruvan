"""A capture that runs reports progress at least every 2 seconds (FR-STR-17)."""

from __future__ import annotations

import asyncio
import itertools
import time
from pathlib import Path
from typing import Any, ClassVar

import pytest

import maruvan_core.events as events_module
from conftest import DummyStrategy
from maruvan_core.events import Emitter, ProgressKeeper
from maruvan_core.plugin_api import ResourceCandidate, RunOutput
from maruvan_core.runner import RunRequest, run_project

EVERY = 0.2


def timed(records: list[tuple[float, dict[str, Any]]]) -> Emitter:
    return Emitter(lambda record: records.append((time.monotonic(), record)))


async def watch(emitter: Emitter, body: Any) -> ProgressKeeper:
    keeper = ProgressKeeper(emitter, every=EVERY)
    with emitter.tapped(keeper):
        task = asyncio.create_task(keeper.run())
        try:
            await body()
        finally:
            task.cancel()
    return keeper


def gaps(records: list[tuple[float, dict[str, Any]]], start: float, end: float) -> list[float]:
    moments = [start, *(t for t, r in records if r["event"] == "progress"), end]
    return [later - earlier for earlier, later in itertools.pairwise(moments)]


def test_fr_str_17_a_quiet_strategy_still_reports_progress() -> None:
    records: list[tuple[float, dict[str, Any]]] = []
    emitter = timed(records)

    async def body() -> None:
        emitter.progress("files", done=3, total=10, current="a.pdf")
        await asyncio.sleep(1.0)  # downloading one big file, reporting nothing

    started = time.monotonic()
    keeper = asyncio.run(watch(emitter, body))
    ended = time.monotonic()
    repeats = [r for _, r in records if (r.get("data") or {}).get("repeat")]
    assert keeper.repeated == len(repeats) >= 3
    assert {(r["phase"], r["done"], r["total"], r["current"]) for r in repeats} == {
        ("files", 3, 10, "a.pdf")
    }
    assert max(gaps(records, started, ended)) < EVERY + 0.15  # never quiet much longer


def test_fr_str_17_a_pause_is_not_activity() -> None:
    records: list[tuple[float, dict[str, Any]]] = []
    emitter = timed(records)

    async def body() -> None:
        emitter.progress("crawl", done=1)
        emitter.wait(0.8, "HTTP 429 for https://example.org/")
        await asyncio.sleep(0.7)  # within the pause: quiet
        emitter.state("waiting")  # the disk is low: quiet until running
        await asyncio.sleep(0.6)
        emitter.state("running")
        await asyncio.sleep(0.5)

    keeper = asyncio.run(watch(emitter, body))
    assert keeper.repeated >= 1
    first_repeat = next(t for t, r in records if (r.get("data") or {}).get("repeat"))
    running_at = next(t for t, r in records if r.get("state") == "running")
    assert first_repeat > running_at  # nothing repeated during the wait or the low disk


class Quiet(DummyStrategy):
    id: ClassVar[str] = "test.quiet"
    requires: ClassVar[tuple[str, ...]] = ()

    async def run(self, ctx: Any, candidate: ResourceCandidate, options: Any) -> RunOutput:
        ctx.events.progress("work", done=0, total=1)
        await asyncio.sleep(1.0)
        ctx.events.progress("work", done=1, total=1)
        return RunOutput()


def test_fr_str_17_the_runner_keeps_a_capture_reporting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(events_module, "PROGRESS_EVERY", EVERY)
    project = tmp_path / "quiet.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: quiet\ntitle: Quiet\ndescription: Test.\n'
        "target:\n  url: https://example.org/\n"
        f"strategy:\n  id: {Quiet.id}\n",
        encoding="utf-8",
    )
    records: list[tuple[float, dict[str, Any]]] = []
    result = run_project(
        RunRequest(
            path=project,
            storage_root=tmp_path / "storage",
            events=timed(records),
            strategies={Quiet.id: Quiet},  # type: ignore[dict-item]
        )
    )
    assert result.exit_code == 0, result.message
    work = [(t, r) for t, r in records if r["event"] == "progress" and r.get("phase") == "work"]
    repeats = [r for _, r in work if (r.get("data") or {}).get("repeat")]
    assert len(repeats) >= 3 and all(r["done"] == 0 for r in repeats)
    moments = [t for t, _ in work]
    assert max(b - a for a, b in itertools.pairwise(moments)) < EVERY + 0.15
    assert result.capture_dir is not None
    log = (result.capture_dir / "data" / "logs" / "maruvan.jsonl").read_text(encoding="utf-8")
    assert '"phase": "work"' in log
