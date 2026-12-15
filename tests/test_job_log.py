"""The job log of a capture in the package (FR-JOB-10)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import bagit
import pytest
from pydantic import BaseModel

from http_server import serve
from maruvan_core.errors import Blocked
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.joblog import PROGRESS_EVERY, JobLog
from maruvan_core.plugin_api import Assessment, Capability, ResourceCandidate, RunOutput
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.warc import mask_url

SECRET = "tok3nsecret"


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_fr_job_10_progress_is_thinned_and_debug_left_out(tmp_path: Path) -> None:
    clock = Clock()
    log = JobLog(clock)
    events = Emitter()
    with events.tapped(log):
        events.emit("log", level="info", message="before the package")  # waits in memory
        log.open(tmp_path / "job.jsonl", tmp_path)
        for second in range(26):
            clock.now = float(second)
            events.progress("crawl", done=second)
        events.emit("log", level="debug", message="GET https://example.org/")
        clock.now = 26.0
        events.progress("normalize", done=1)  # a new phase: crawl is over
        events.warning("one page failed")
    log.close()
    events.emit("log", level="info", message="after the tap")
    written = lines(tmp_path / "job.jsonl")
    assert written[0]["message"] == "before the package"
    crawl = [e["done"] for e in written if e.get("phase") == "crawl"]
    assert crawl == [0, 10, 20, 25]  # one every PROGRESS_EVERY seconds, and the last
    assert PROGRESS_EVERY == 10.0
    assert [e["event"] for e in written[-2:]] == ["progress", "warning"]
    assert written[-2]["phase"] == "normalize"
    assert all(e.get("level") != "debug" for e in written)


def test_fr_job_10_secrets_and_paths_are_masked(tmp_path: Path) -> None:
    capture = tmp_path / "captures" / "20261127-cap_x.partial"
    capture.mkdir(parents=True)
    log = JobLog()
    log.open(capture / "job.jsonl", capture)
    log(
        {
            "event": "log",
            "level": "info",
            "message": f"saved https://user:pw@example.org/a?token={SECRET} to {capture}/data",
            "extra": [f"{Path.home()}/notes.txt"],
        }
    )
    log.close()
    log({"event": "log", "level": "info", "message": "dropped after close"})
    [event] = lines(capture / "job.jsonl")
    assert SECRET not in event["message"] and "pw@" not in event["message"]
    assert event["message"].endswith("to <capture>/data")
    assert event["extra"] == ["~/notes.txt"]


@pytest.mark.parametrize(
    ("url", "masked"),
    [
        ("https://t.me/+AbCdEf123456", "https://t.me/+<masked>"),
        ("https://t.me/joinchat/AbCdEf123456", "https://t.me/joinchat/<masked>"),
        ("https://telegram.me/+AbCdEf123456/5", "https://telegram.me/+<masked>/5"),
        ("https://t.me/+${INVITE}", "https://t.me/+${INVITE}"),
        ("https://t.me/example_channel", "https://t.me/example_channel"),
        ("https://example.org/+AbCdEf123456", "https://example.org/+AbCdEf123456"),
    ],
)
def test_fr_rec_02_telegram_invite_hash_is_a_secret(url: str, masked: str) -> None:
    """An invite link is the key to a chat: it never reaches the job log or the package."""
    assert mask_url(url) == masked


def test_fr_job_10_tap_without_a_sink() -> None:
    seen: list[dict[str, Any]] = []
    events = Emitter()  # no sink: events used to be dropped
    with events.tapped(seen.append):
        events.state("running")
    events.state("done")
    assert [e["state"] for e in seen] == ["running"]


def test_fr_job_10_the_log_is_in_the_package(tmp_path: Path, base_url: str) -> None:
    project = tmp_path / "report.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: report\ntitle: Annual report\n'
        "description: A file on the site.\n"
        f"target:\n  url: {base_url}/file.bin?token={SECRET}\n  type: file\n  scope: file\n"
        "strategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    result = run_project(
        RunRequest(path=project, storage_root=tmp_path / "storage", events=Emitter(None))
    )
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    log = result.capture_dir / "data" / "logs" / "maruvan.jsonl"
    events = lines(log)
    messages = [str(e.get("message")) for e in events]
    opened = next(i for i, m in enumerate(messages) if m.startswith("capture cap_"))
    assert any(m.startswith("project report: ") for m in messages[:opened])  # waited in memory
    assert any(m.startswith("capture cap_") and m.endswith(": <capture>") for m in messages)
    assert events[0]["project"] == "report"
    text = log.read_text(encoding="utf-8")
    assert SECRET not in text and str(Path.home()) not in text
    assert all(e.get("level") != "debug" for e in events)
    assert not any(e["event"] == "finished" for e in events)  # sealed before it
    [artifact] = [a for a in result.manifest["artifacts"] if a["path"].startswith("data/logs/")]
    assert artifact == {
        "path": "data/logs/maruvan.jsonl",
        "role": "log",
        "mime": "application/jsonl",
        "bytes": log.stat().st_size,
        "sha256": artifact["sha256"],
    }
    bagit.Bag(str(result.capture_dir)).validate()  # the bag manifests cover the log


class NoOptions(BaseModel):
    pass


class BlockedOnce:
    """Reports progress, then is blocked; the next run resumes and finishes."""

    id: ClassVar[str] = "test.chatty_blocked_once"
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
        ctx.events.progress("files", done=1)
        if type(self).blocked:
            package.path("files/first.txt").write_text("1", encoding="utf-8")
            raise Blocked("HTTP 429: the source limits requests; try again later")
        package.path("files/second.txt").write_text("2", encoding="utf-8")
        ctx.events.progress("files", done=2)
        return RunOutput()


def test_fr_job_10_a_resumed_capture_keeps_one_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "blocked.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: resumable\ntitle: Blocked\n'
        f"description: Test.\ntarget:\n  url: https://example.org/\n"
        f"strategy:\n  id: {BlockedOnce.id}\n",
        encoding="utf-8",
    )

    def run() -> Any:
        return run_project(
            RunRequest(
                path=project,
                storage_root=tmp_path / "storage",
                events=Emitter(None),
                strategies={BlockedOnce.id: BlockedOnce},  # type: ignore[dict-item]
            )
        )

    first = run()
    assert first.exit_code == ExitCode.BLOCKED
    [partial] = (tmp_path / "storage").rglob("*.partial")
    kept = lines(partial / "data" / "logs" / "maruvan.jsonl")
    # the error that stopped the run is in the kept log, with its exit code
    assert kept[-2]["event"] == "error" and "HTTP 429" in kept[-2]["message"]
    assert kept[-1]["event"] == "finished" and kept[-1]["exit_code"] == ExitCode.BLOCKED

    monkeypatch.setattr(BlockedOnce, "blocked", False)
    second = run()
    assert second.exit_code == 0, second.message
    assert second.capture_dir
    events = lines(second.capture_dir / "data" / "logs" / "maruvan.jsonl")
    assert events[: len(kept)] == kept  # appended, not replaced
    assert [e["done"] for e in events if e.get("phase") == "files"] == [1, 1, 2]
    bagit.Bag(str(second.capture_dir)).validate()
