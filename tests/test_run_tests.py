"""``scripts/run_tests.py``: the slots that all checkouts share, and what a run says at its end.

The runs here get small files of tests in a temporary folder and slots of their own there."""

from __future__ import annotations

import contextlib
import importlib.util
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType

import pytest

pytest.importorskip("fcntl", reason="scripts/run_tests.py needs the file locks of macOS or Linux")

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/run_tests.py"
PATIENCE = 60

LOGGED = """
import os, time

def test_it():
    log = os.open({log!r}, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    os.write(log, b"+{run}\\n")
    time.sleep({seconds})
    os.write(log, b"-{run}\\n")
"""


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("run_tests", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["run_tests"] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


run_tests = load()


@pytest.fixture
def start(tmp_path: Path) -> Iterator[Callable[..., subprocess.Popen[str]]]:
    """Starts the script with the slots of this test."""
    started: list[subprocess.Popen[str]] = []

    def begin(*arguments: object, slots: int = 2, **options: object) -> subprocess.Popen[str]:
        env = os.environ | {
            run_tests.SLOTS_ENV: str(slots),
            run_tests.FOLDER_ENV: str(tmp_path / "slots"),
            "TMPDIR": str(tmp_path),  # a run that is killed leaves its folder there
        }
        process = subprocess.Popen(
            [sys.executable, str(SCRIPT), *map(str, arguments)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, **options,
        )  # fmt: skip
        started.append(process)
        return process

    yield begin
    for process in started:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        process.communicate(timeout=PATIENCE)


def finish(process: subprocess.Popen[str]) -> tuple[int, str]:
    output, _ = process.communicate(timeout=2 * PATIENCE)
    return process.returncode, output


def until(what: Callable[[], object]) -> None:
    end = time.monotonic() + PATIENCE
    while not what():
        assert time.monotonic() < end, "it did not happen"
        time.sleep(0.05)


def files(folder: Path, number: int, log: Path, seconds: float) -> Path:
    folder.mkdir()
    for n in range(number):
        text = LOGGED.format(log=str(log), run=folder.name, seconds=seconds)
        (folder / f"test_{folder.name}{n}.py").write_text(text, encoding="utf-8")
    return folder


# --- The slots


def test_two_runs_together_never_exceed_the_limit(tmp_path: Path, start: Callable) -> None:
    log = tmp_path / "log.txt"
    runs = [start(files(tmp_path / name, 4, log, 0.4)) for name in ("a", "b")]
    for run in runs:
        code, output = finish(run)
        assert code == 0, output
        assert "4 passed, 0 failed, 0 skipped in 4 files" in output
    lines = log.read_text().split()
    at_once = [
        sum(1 if line[0] == "+" else -1 for line in lines[: n + 1]) for n in range(len(lines))
    ]
    assert len(lines) == 16 and at_once[-1] == 0
    assert max(at_once) == 2


def test_a_slot_goes_to_the_run_with_the_fewest(tmp_path: Path) -> None:
    first, second = (run_tests.Pool(tmp_path, 3, name) for name in "ab")
    slots = [first.take() for _ in range(3)]
    assert None not in slots
    assert first.take() is None and second.take() is None  # both wait now
    assert first.users() == {"a": 3}
    first.free(slots.pop())
    assert first.take() is None  # the other one has none
    assert second.take() is not None
    assert first.users() == {"a": 2, "b": 1}
    first.free(slots.pop())
    first.free(slots.pop())
    second.rest()
    assert [first.take() is not None for _ in range(3)] == [True, True, False]


def test_among_equals_the_one_that_waits_longest(tmp_path: Path) -> None:
    first, second = (run_tests.Pool(tmp_path, 1, name) for name in "ab")
    slot = first.take()
    assert second.take() is None
    first.free(slot)
    assert first.take() is None  # it had its turn, although it asks earlier
    assert second.take() is not None


def test_nobody_waits_for_a_suspended_run(tmp_path: Path) -> None:
    first, second = (run_tests.Pool(tmp_path, 1, name) for name in "ab")
    slot = first.take()
    assert second.take() is None
    first.free(slot)
    assert first.take() is None
    long_ago = time.time() - 60
    os.utime(second.path, (long_ago, long_ago))
    assert first.take() is not None


def test_a_slot_beyond_the_limit_of_another_run_is_not_kept_for_it(tmp_path: Path) -> None:
    first, small = run_tests.Pool(tmp_path, 2, "a"), run_tests.Pool(tmp_path, 1, "b")
    assert first.take() is not None
    assert small.take() is None
    assert first.take() is not None


@pytest.mark.parametrize("number", [signal.SIGKILL, signal.SIGINT, signal.SIGTERM])
def test_a_run_that_ends_early_frees_its_slots(
    tmp_path: Path, start: Callable, number: signal.Signals
) -> None:
    """Its own processes end too, and those of another run go on."""
    log, at_work, go = (tmp_path / name for name in ("log.txt", "at_work", "go"))
    (tmp_path / "other").mkdir()
    (tmp_path / "other/test_other.py").write_text(
        "import time\nfrom pathlib import Path\n"
        "def test_other():\n"
        f"    Path({str(at_work)!r}).touch()\n"
        f"    while not Path({str(go)!r}).exists(): time.sleep(0.05)\n",
        encoding="utf-8",
    )
    other = start(tmp_path / "other", slots=3)
    until(at_work.exists)
    run = start(files(tmp_path / "a", 3, log, 600), slots=3)
    until(lambda: log.exists() and len(log.read_text().split()) == 2)
    run.send_signal(number)
    code, output = finish(run)
    assert code == (130 if number != signal.SIGKILL else -number), output
    pool = run_tests.Pool(tmp_path / "slots", 3, "test")
    until(lambda: pool.users().total() == 1)
    assert other.poll() is None
    go.touch()
    assert finish(other)[0] == 0
    assert log.read_text().split() == ["+a", "+a"]
    until(lambda: pool.users().total() == 0)
    assert [pool.take() is not None for _ in range(4)] == [True, True, True, False]


# --- The result


def test_what_failed_only_the_first_time_is_named(tmp_path: Path, start: Callable) -> None:
    (tmp_path / "test_once.py").write_text(
        "from pathlib import Path\n"
        "class TestGroup:\n"
        "    def test_slow(self):\n"
        "        mark = Path(__file__).with_suffix('.mark')\n"
        "        seen, _ = mark.exists(), mark.touch()\n"
        "        assert seen, 'too slow'\n",
        encoding="utf-8",
    )
    (tmp_path / "test_good.py").write_text("def test_good(): pass\n", encoding="utf-8")
    code, output = finish(start(tmp_path))
    assert code == 0, output
    assert "FAILED ONLY THE FIRST TIME, passed when run again alone: 1" in output
    assert f"  {tmp_path.resolve()}/test_once.py::TestGroup::test_slow\n" in output
    assert "AssertionError: too slow" in output
    assert "1 passed, 1 failed, 0 skipped in 2 files" in output
    assert output.endswith("PASSED, but not everything the first time\n")


def test_what_fails_twice_fails_the_run(tmp_path: Path, start: Callable) -> None:
    (tmp_path / "test_bad.py").write_text(
        "import pytest\n"
        "def test_bad(): assert 1 == 2\n"
        "@pytest.mark.skip(reason='no tool')\n"
        "def test_skipped(): pass\n",
        encoding="utf-8",
    )
    (tmp_path / "test_broken.py").write_text("import no_such_module\n", encoding="utf-8")
    (tmp_path / "test_killed.py").write_text(
        "import os\ndef test_killed(): os.kill(os.getpid(), 9)\n", encoding="utf-8"
    )
    code, output = finish(start(tmp_path))
    assert code == 1, output
    assert "FAILED when run again alone: 3" in output and "ONLY THE FIRST" not in output
    for name in ("test_bad.py::test_bad\n", "test_broken.py\n", "test_killed.py (pytest ended"):
        assert f"  {tmp_path.resolve()}/{name}" in output
    assert "skipped 1: no tool" in output
    assert output.endswith("FAILED\n")


def test_the_tests_can_be_interrupted_when_the_run_cannot(tmp_path: Path, start: Callable) -> None:
    """A background job of a shell ignores SIGINT, and its children would too."""
    (tmp_path / "test_signal.py").write_text(
        "import signal\n"
        "def test_it(): assert signal.getsignal(signal.SIGINT) is signal.default_int_handler\n",
        encoding="utf-8",
    )
    process = start(tmp_path, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN))
    code, output = finish(process)
    assert code == 0, output


def test_files_and_options(tmp_path: Path, start: Callable) -> None:
    (tmp_path / "test_a.py").write_text(
        "def test_one(): pass\ndef test_two(): pass\ndef test_three(): pass\n", encoding="utf-8"
    )
    (tmp_path / "test_b.py").write_text("def test_four(): pass\n", encoding="utf-8")
    one = tmp_path / "test_a.py"
    runs = {
        (f"{one}::test_one", f"{one}::test_two"): (0, "2 passed, 0 failed, 0 skipped in 1 files"),
        (tmp_path, "-k", "three"): (0, "1 passed, 0 failed, 0 skipped in 2 files"),
        (tmp_path, "-k", "five"): (5, "no tests ran"),
        (tmp_path, "--no-such-option"): (4, "unrecognized arguments"),
        ("-q", one): (1, "name the files before the options"),
        (tmp_path / "none.py",): (1, "there is no"),
    }
    started = {arguments: start(*arguments, slots=4) for arguments in runs}
    for arguments, (code, text) in runs.items():
        result, output = finish(started[arguments])
        assert result == code and text in output, output


def test_the_slowest_file_comes_first(tmp_path: Path) -> None:
    for name, size in {"test_a.py": 10, "test_b.py": 5000, "test_c.py": 100}.items():
        (tmp_path / name).write_text("#" * size, encoding="utf-8")
    parts, options = run_tests.choose([str(tmp_path), "-x"])
    run = run_tests.Run(run_tests.Pool(tmp_path / "slots", 1, "test"), tmp_path, options)
    assert [part.file.name for part in run.order(parts)] == ["test_b.py", "test_c.py", "test_a.py"]
    run.times.write_text(f'{{"{parts[0].name}": 99.5}}', encoding="utf-8")
    assert [part.file.name for part in run.order(parts)] == ["test_a.py", "test_b.py", "test_c.py"]


def test_missing_npm_packages_are_named_before_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts, _ = run_tests.choose([str(SCRIPT.parent.parent / "tests/test_ui_keep.py")])
    others, _ = run_tests.choose([str(SCRIPT.parent.parent / "tests/test_cite.py")])
    monkeypatch.setattr(run_tests, "ROOT", tmp_path)
    monkeypatch.setattr(parts[0], "name", str(parts[0].file))
    assert "npm ci --ignore-scripts" in run_tests.missing_packages(parts)
    assert run_tests.missing_packages(others) is None
    (tmp_path / "ui/node_modules/axe-core").mkdir(parents=True)
    (tmp_path / "ui/node_modules/axe-core/axe.min.js").touch()
    assert run_tests.missing_packages(parts) is None
