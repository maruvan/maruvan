"""One request rate per host for all jobs and processes of Maruvan (FR-NET-15)."""

from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from http_server import serve
from maruvan_core.events import Emitter
from maruvan_core.pacing import MAX_AHEAD, PACING_ENV, HostPacer, pace_key, pacing_path
from maruvan_core.runner import RunRequest, run_project


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def test_fr_net_15_two_pacers_share_the_turns_of_a_host(tmp_path: Path) -> None:
    clock = Clock()
    path = tmp_path / "pacing.sqlite"
    first, second = HostPacer(path, clock=clock), HostPacer(path, clock=clock)  # two processes
    assert first.shared and second.shared
    assert first.reserve("https://example.org/a", 1.0) == 0.0
    assert second.reserve("https://EXAMPLE.org/b", 1.0) == 1.0  # waits for the first
    assert first.reserve("example.org", 0.5) == 2.0  # after both, by its own interval
    assert second.reserve("https://other.example/", 1.0) == 0.0  # another host is free
    assert second.reserve("https://example.org:8443/", 1.0) == 0.0  # so is another port
    clock.now += 10
    assert first.reserve("https://example.org/", 1.0) == 0.0  # the turns are behind
    first.close()
    second.close()


def test_fr_net_15_a_stale_turn_is_not_waited_for(tmp_path: Path) -> None:
    clock = Clock()
    path = tmp_path / "pacing.sqlite"
    ahead = HostPacer(path, clock=lambda: clock.now + 2 * MAX_AHEAD)  # a clock far ahead
    ahead.reserve("example.org", 1.0)
    assert HostPacer(path, clock=clock).reserve("example.org", 1.0) == 0.0


def test_fr_net_15_without_the_file_each_process_paces_itself(tmp_path: Path) -> None:
    clock = Clock()
    local = HostPacer(clock=clock)
    assert not local.shared
    assert local.reserve("example.org", 1.0) == 0.0
    assert local.reserve("example.org", 1.0) == 1.0
    assert local.reserve("example.org", 0) == 0.0  # no limit

    warnings: list[str] = []
    folder = tmp_path / "a-folder"
    folder.mkdir()
    broken = HostPacer(folder, clock=clock, warn=warnings.append)  # not a database file
    assert not broken.shared
    assert broken.reserve("example.org", 1.0) == 0.0
    assert broken.reserve("example.org", 1.0) == 1.0
    [warning] = warnings
    assert "cannot be shared with other Maruvan processes" in warning


def test_fr_net_15_pacing_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(PACING_ENV, str(tmp_path / "turns.sqlite"))
    assert pacing_path() == tmp_path / "turns.sqlite"
    monkeypatch.setenv(PACING_ENV, "")
    assert pacing_path() is None  # turns stay in the process
    monkeypatch.delenv(PACING_ENV)
    path = pacing_path()
    assert path is not None and path.name == "pacing.sqlite"
    assert pace_key("https://user:pw@Example.ORG:8080/x?y") == "example.org:8080"
    assert pace_key("ftp.example.org:21") == "ftp.example.org:21"


SCRIPT = """
import json, sys, time
from pathlib import Path
from maruvan_core.pacing import HostPacer
pacer = HostPacer(Path(sys.argv[1]), warn=lambda m: print(m, file=sys.stderr))
assert pacer.shared
start = float(sys.argv[2])
while time.time() < start:
    time.sleep(0.005)
slots = []
for _ in range(4):
    delay = pacer.reserve("example.org", 0.2)
    slots.append(time.time() + delay)
print(json.dumps(slots))
"""


def test_fr_net_15_processes_take_turns(tmp_path: Path) -> None:
    """Three processes ask for the same host at once: their turns never come closer than
    the interval."""
    path = tmp_path / "pacing.sqlite"
    start = time.time() + 1.0
    env = {**os.environ}
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", SCRIPT, str(path), str(start)],
            stdout=subprocess.PIPE,
            text=True,
            env=env,
        )
        for _ in range(3)
    ]
    outputs = [p.communicate(timeout=60)[0] for p in processes]
    assert [p.returncode for p in processes] == [0, 0, 0]  # each used the shared file
    slots = sorted(s for out in outputs for s in json.loads(out))
    assert len(slots) == 12
    gaps = [later - earlier for earlier, later in itertools.pairwise(slots)]
    assert min(gaps) >= 0.2 - 0.01, gaps


def test_fr_net_15_a_capture_waits_for_the_turn_of_another_process(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another process has the next turn of the site: the capture waits for it."""
    path = tmp_path / "pacing.sqlite"
    monkeypatch.setenv(PACING_ENV, str(path))
    other = HostPacer(path)
    other.reserve(base_url, 1.5)  # the site is taken for the next 1.5 seconds
    other.close()
    project = tmp_path / "site.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: site\ntitle: A site\n'
        "description: One page.\n"
        f"target:\n  url: {base_url}/crw/lang\n"
        "strategy:\n  id: web.site.http\n  options:\n    scope: page\n"
        "network:\n  per_host_rps: 1000\n  robots_policy: ignore\n",
        encoding="utf-8",
    )
    started = time.monotonic()
    result = run_project(
        RunRequest(path=project, storage_root=tmp_path / "storage", events=Emitter(None))
    )
    elapsed = time.monotonic() - started
    assert result.exit_code == 0, result.message
    assert elapsed >= 1.2  # the first request waited for the turn of the other process
