"""Run the tests in parts, within a limit that all checkouts on this computer share.

    uv run python scripts/run_tests.py
    uv run python scripts/run_tests.py tests/test_serve.py tests/test_view.py -k token

Files, folders and tests (`tests/test_a.py::test_b`) come first, options of pytest after them.
Every file of tests gets a process of pytest of its own, the slowest file first.

A process needs a slot. The slots are lock files in the cache of the user, so the runs of all
worktrees together never have more processes than there are slots: a run that finds none free
waits, and runs that wait take turns. A slot belongs to the process that works in it, and the
system frees it when that process ends, however it ends. `MARUVAN_TEST_SLOTS` is the number of
slots, by default a little less than half of the cores, because many tests measure seconds and
start processes and browsers of their own.

The files that failed run once more at the end, one at a time. What fails then makes the exit
code 1. What failed only the first time does not, but it is named, with its output.

Ctrl+C stops the processes of this run and no others. macOS and Linux only.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter, deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent.parent
SLOTS_ENV = "MARUVAN_TEST_SLOTS"
FOLDER_ENV = "MARUVAN_TEST_SLOTS_DIR"
"""Another folder for the lock files, for the tests of this script."""

TICK = 0.2
"""Seconds between two looks at the processes and the slots."""

QUIET = 5.0
"""A waiting run that has said nothing for so many seconds is suspended: nobody waits for it."""

GRACE = 10.0
"""Seconds that pytest has to end its tests and their servers and browsers after Ctrl+C."""

BYTES_PER_SECOND = 1400
"""How long a file takes that never ran here, by its size."""

NO_TESTS, WRONG_USAGE = 5, 4
"""Exit codes of pytest."""

KINDS = ("passed", "failed", "skipped")


# --- The slots


class Pool:
    """The slots, seen by one run.

    Whoever takes or frees a slot holds `pool.lock` for that moment. Every run also has a locked
    file that says how many slots it has and since when it waits: a slot goes to the waiting run
    with the fewest, and among equals to the one that waits longest.
    """

    def __init__(self, folder: Path, limit: int, where: str) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.folder, self.limit, self.where = folder, limit, where
        self.held, self.since, self.waits = 0, time.time(), False
        self.path = folder / f"run-{os.getpid()}-{secrets.token_hex(4)}"
        with self.alone():
            self.file = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(self.file, fcntl.LOCK_EX)
            self._tell()

    def take(self) -> int | None:
        """The open lock file of a free slot, or None. Ask again soon: asking keeps the turn."""
        with self.alone():
            self.waits = True
            self._tell()
            first = [
                run["limit"]
                for run in self._others()
                if run["waits"] and (run["held"], run["since"]) < (self.held, self.since)
            ]
            for number in range(self.limit):
                if any(number < limit for limit in first):
                    continue
                slot = os.open(self.folder / f"slot-{number:03}", os.O_RDWR | os.O_CREAT, 0o600)
                try:
                    fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(slot)
                    continue
                _write(slot, self.where)
                self.held, self.since = self.held + 1, time.time()
                self._tell()
                return slot
            return None

    def free(self, slot: int) -> None:
        """Lets go of a slot. A process that still has the file open keeps it."""
        with self.alone():
            os.close(slot)
            self.held -= 1
            self._tell()

    def rest(self) -> None:
        """This run wants no more slots for now, so nobody has to let it go first."""
        if self.waits:
            with self.alone():
                self.waits = False
                self._tell()

    def users(self) -> Counter[str]:
        """The checkouts that have the slots, with their number."""
        found: Counter[str] = Counter()
        with self.alone():
            for path in self.folder.glob("slot-*"):
                with path.open(encoding="utf-8") as file:
                    if _is_locked(file.fileno()):
                        found[file.read()] += 1
        return found

    def close(self) -> None:
        with self.alone():
            self.path.unlink(missing_ok=True)
            os.close(self.file)

    @contextlib.contextmanager
    def alone(self) -> Iterator[None]:
        """The files of the folder, for one run at a time."""
        with (self.folder / "pool.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _tell(self) -> None:
        state = {"held": self.held, "since": self.since, "waits": self.waits, "limit": self.limit}
        _write(self.file, json.dumps(state))

    def _others(self) -> Iterator[dict[str, Any]]:
        for path in self.folder.glob("run-*"):
            if path == self.path:
                continue
            with path.open(encoding="utf-8") as file:
                if not _is_locked(file.fileno()):
                    path.unlink()  # its run was killed
                elif time.time() - os.fstat(file.fileno()).st_mtime < QUIET:
                    yield json.load(file)


def _is_locked(file: int) -> bool:
    try:
        fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    return False


def _write(file: int, text: str) -> None:
    os.ftruncate(file, 0)
    os.pwrite(file, text.encode(), 0)


def slots_folder() -> Path:
    if folder := os.environ.get(FOLDER_ENV):
        return Path(folder)
    if sys.platform == "darwin":
        return Path.home() / "Library/Caches/maruvan-tests"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "maruvan-tests"


def slots_limit() -> int:
    given = os.environ.get(SLOTS_ENV)
    if given is None:
        return max(1, (os.cpu_count() or 1) // 2 - 1)
    if not given.isdecimal() or int(given) < 1:
        sys.exit(f"{SLOTS_ENV} is a number of processes, 1 or more, not {given!r}")
    return int(given)


# --- One process of pytest


def watch(parent: int, slot: int, command: list[str]) -> int:
    """Runs pytest for a run, in a process between the two.

    It stops pytest, and what the tests started, when the run asks for it with SIGTERM or is
    gone: a run that was killed cannot do it. Pytest has the lock file of the slot open too.
    """
    asked: list[int] = []
    signal.signal(signal.SIGTERM, lambda number, frame: asked.append(number))
    process = subprocess.Popen(command, start_new_session=True, pass_fds=[slot])
    try:
        while not asked and os.getppid() == parent:
            with contextlib.suppress(subprocess.TimeoutExpired):
                return process.wait(timeout=1)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGINT)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=GRACE)
        return 130
    finally:
        # the group is of this pytest alone, and what is still in it nobody waits for
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()


@dataclass
class Part:
    """A file of tests, and how its last run went."""

    file: Path
    tests: list[str]
    """The tests to run, all when empty."""

    name: str = ""
    code: int = 0
    took: float = 0.0
    output: str = ""
    counts: Counter[str] = field(default_factory=Counter)
    failed: list[str] = field(default_factory=list)
    skipped: Counter[str] = field(default_factory=Counter)

    def __post_init__(self) -> None:
        inside = self.file.is_relative_to(ROOT)
        self.name = str(self.file.relative_to(ROOT) if inside else self.file)

    @property
    def targets(self) -> list[str]:
        return [f"{self.name}::{test}" for test in self.tests] or [self.name]

    def read(self, code: int, took: float, folder: Path) -> None:
        """Takes the result of a run from its exit code, its output and its report."""
        self.code, self.took = code, took
        self.output = (folder / "output.txt").read_text(encoding="utf-8", errors="replace")
        self.counts, self.failed, self.skipped = Counter(), [], Counter()
        with contextlib.suppress(OSError, ElementTree.ParseError):  # pytest did not get to it
            for case in ElementTree.parse(folder / "report.xml").iter("testcase"):
                self._count(case)
        if code not in (0, NO_TESTS) and not self.failed:
            self.failed = [f"{self.name} (pytest ended with exit code {code})"]
            self.counts["failed"] += 1

    def _count(self, case: ElementTree.Element) -> None:
        if case.find("failure") is not None or case.find("error") is not None:
            _, _, group = case.get("classname", "").rpartition(self.file.stem)
            place = [self.name, *group.split(".")[1:], case.get("name", "")]
            # a file that cannot be read has no tests, and its case no class
            name = "::".join(place) if case.get("classname") else self.name
            if name not in self.failed:
                self.failed.append(name)
                self.counts["failed"] += 1
        elif (skip := case.find("skipped")) is not None:
            self.counts["skipped"] += 1
            self.skipped[skip.get("message", "")] += 1
        else:
            self.counts["passed"] += 1


# --- A run


class Stopped(BaseException):
    """Ctrl+C, or another signal that ends the run."""


@dataclass
class Work:
    """A process at work."""

    part: Part
    slot: int
    process: subprocess.Popen[bytes]
    folder: Path
    began: float


class Run:
    def __init__(self, pool: Pool, folder: Path, options: list[str]) -> None:
        self.pool, self.folder, self.options = pool, folder, options
        self.at_work: list[Work] = []
        self.started = 0
        self.times = pool.folder / "times.json"

    def order(self, parts: Iterable[Part]) -> list[Part]:
        """The slowest first, as they were the last time in any checkout."""
        times = self._times()
        return sorted(
            parts,
            key=lambda part: times.get(part.name, part.file.stat().st_size / BYTES_PER_SECOND),
            reverse=True,
        )

    def do(self, parts: list[Part], at_once: int) -> None:
        waiting, done, told = deque(parts), 0, False
        while waiting or self.at_work:
            for work in [work for work in self.at_work if work.process.poll() is not None]:
                self._finish(work)
                done += 1
                say(f"[{done:{len(str(len(parts)))}}/{len(parts)}] {line(work.part)}")
                if work.part.code == WRONG_USAGE:  # an option, a name or conftest.py: all the same
                    say(work.part.output)
                    raise SystemExit(WRONG_USAGE)
            while waiting and len(self.at_work) < at_once:
                slot = self.pool.take()
                if slot is None:
                    break
                self._start(waiting.popleft(), slot)
            if not waiting or len(self.at_work) >= at_once:
                self.pool.rest()
            elif not self.at_work and not told:
                told = True
                users = [f"{name} ({n})" for name, n in self.pool.users().most_common()]
                say(f"waiting for a free slot, they are taken by: {', '.join(users)}")
            time.sleep(TICK)

    def stop(self) -> None:
        """Ends the processes of this run. A second Ctrl+C leaves them to end by themselves."""
        self.pool.rest()
        for work in self.at_work:
            work.process.terminate()
        for work in self.at_work:
            work.process.wait()

    def _start(self, part: Part, slot: int) -> None:
        self.started += 1
        folder = self.folder / str(self.started)
        folder.mkdir()
        command = [sys.executable, "-m", "pytest", *part.targets, "-q", "--tb=short"]
        command += ["-p", "no:cacheprovider", f"--basetemp={folder / 'tmp'}"]
        command += [f"--junitxml={folder / 'report.xml'}", *self.options]
        with (folder / "output.txt").open("wb") as output:
            process = subprocess.Popen(
                [sys.executable, __file__, "--part", str(os.getpid()), str(slot), *command],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # Ctrl+C of the terminal comes only here
                pass_fds=[slot],
            )
        self.at_work.append(Work(part, slot, process, folder, time.monotonic()))

    def _finish(self, work: Work) -> None:
        self.at_work.remove(work)
        self.pool.free(work.slot)
        work.part.read(work.process.returncode, time.monotonic() - work.began, work.folder)
        shutil.rmtree(work.folder, ignore_errors=True)
        if work.part.code == 0 and not work.part.tests and not self.options:
            with self.pool.alone():
                times = self._times() | {work.part.name: round(work.part.took, 1)}
                fresh = self.times.with_suffix(".new")
                fresh.write_text(json.dumps(times, indent=1, sort_keys=True), encoding="utf-8")
                fresh.replace(self.times)

    def _times(self) -> dict[str, float]:
        try:
            times: dict[str, float] = json.loads(self.times.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return times


def say(text: str) -> None:
    print(text, flush=True)


def line(part: Part) -> str:
    result = "FAILED" if part.failed else "ok" if part.code == 0 else "empty"
    counts = ", ".join(f"{part.counts[what]} {what}" for what in KINDS if part.counts[what])
    return f"{result:6} {part.took:6.1f} s  {part.name}" + (f"  ({counts})" if counts else "")


def choose(arguments: list[str]) -> tuple[list[Part], list[str]]:
    """The files that the arguments name, all without one, and the options of pytest."""
    first = next((n for n, text in enumerate(arguments) if text.startswith("-")), len(arguments))
    names, options = arguments[:first], arguments[first:]
    for text in options:
        if text.partition("::")[0].endswith(".py") and Path(text.partition("::")[0]).is_file():
            sys.exit(f"name the files before the options of pytest: {text}")
    chosen: dict[Path, list[str]] = {}
    for name in names or [str(ROOT / "tests")]:
        place, _, test = name.partition("::")
        path = Path(place).resolve()
        if not path.exists():
            sys.exit(f"there is no {place}")
        for file in sorted(path.rglob("test_*.py")) if path.is_dir() else [path]:
            chosen.setdefault(file, []).append(test)
    if not chosen:
        sys.exit("there are no files of tests in the folders that you named")
    return [Part(file, [] if "" in tests else tests) for file, tests in chosen.items()], options


def missing_packages(parts: Iterable[Part]) -> str | None:
    """Without the npm packages of `ui/` some tests of the pages skip themselves, others fail."""
    if (ROOT / "ui/node_modules/axe-core/axe.min.js").is_file():
        return None
    names = [part.name for part in parts if part.file.name.startswith("test_ui")]
    if not any("axe(" in (ROOT / name).read_text(encoding="utf-8") for name in names):
        return None
    return (
        "NOTE: ui/node_modules is missing. Tests of tests/test_ui_*.py run axe-core from it: some\n"
        "will FAIL, others skip themselves. To install it: cd ui && npm ci --ignore-scripts"
    )


def report(parts: list[Part], again: list[Part]) -> bool:
    """Says what failed and how often. True when nothing failed the second time."""
    second = {part.name: part for part in again}
    once: list[str] = []
    for part in parts:
        if not part.failed:
            continue
        say(f"\n===== {part.name}: the first run =====\n{part.output}")
        repeated = second.get(part.name)
        if repeated and repeated.failed:
            say(f"\n===== {part.name}: the second run, alone =====\n{repeated.output}")
        once += [name for name in part.failed if not repeated or name not in repeated.failed]
    twice = [name for part in again for name in part.failed]
    skipped = sum((part.skipped for part in parts), Counter[str]())
    for reason, number in skipped.most_common():
        say(f"skipped {number}: {reason}")
    if once:
        say(f"\nFAILED ONLY THE FIRST TIME, passed when run again alone: {len(once)}")
        say("\n".join(f"  {name}" for name in once))
    if twice:
        say(f"\nFAILED when run again alone: {len(twice)}")
        say("\n".join(f"  {name}" for name in twice))
    return not twice


def stop_on(number: int, frame: object) -> None:
    raise Stopped(signal.Signals(number).name)


def main() -> int:
    arguments = sys.argv[1:]
    if arguments[:1] == ["--part"]:
        return watch(int(arguments[1]), int(arguments[2]), arguments[3:])
    if {"-h", "--help"} & set(arguments):
        print(__doc__)
        return 0
    parts, options = choose(arguments)
    limit = slots_limit()
    # A handler of Python is not inherited: the tests get the default action of SIGINT, also
    # when this run is a background job of a shell, which ignores it.
    signal.signal(signal.SIGINT, stop_on)
    signal.signal(signal.SIGTERM, stop_on)
    if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:  # nohup
        signal.signal(signal.SIGHUP, stop_on)

    load, cores = os.getloadavg()[0], os.cpu_count() or 1
    say(f"{len(parts)} files, {limit} slots for all runs; load average {load:.1f}, {cores} cores")
    if load > cores:
        say("NOTE: the computer is busy, so tests that measure seconds may fail.")
    if note := missing_packages(parts):
        say(note)
    if sys.platform == "darwin" and shutil.which("caffeinate"):
        nothing = subprocess.DEVNULL  # not the output of this run, which a reader waits to end
        awake = ["caffeinate", "-i", "-w", str(os.getpid())]
        subprocess.Popen(awake, stdin=nothing, stdout=nothing, stderr=nothing)

    began = time.monotonic()
    folder = Path(tempfile.mkdtemp(prefix="maruvan-tests-")).resolve()
    pool = Pool(slots_folder(), limit, str(ROOT))
    run = Run(pool, folder, options)
    try:
        parts = run.order(parts)
        run.do(parts, at_once=limit)
        again = [Part(part.file, part.tests) for part in parts if part.failed]
        if again:
            say(f"\nonce more, one at a time: {len(again)} files with failures")
            run.do(again, at_once=1)
    except Stopped as stopped:
        say(f"\nstopped by {stopped}")
        for part in parts:
            if part.failed:
                say(f"\n===== {part.name}: failed before that =====\n{part.output}")
        return 130
    finally:
        run.stop()
        pool.close()
        shutil.rmtree(folder, ignore_errors=True)

    passed = report(parts, again)
    counts = sum((part.counts for part in parts), Counter[str]())
    numbers = ", ".join(f"{counts[what]} {what}" for what in KINDS)
    say(f"\n{numbers} in {len(parts)} files, {time.monotonic() - began:.0f} s")
    if not passed:
        say("FAILED")
        return 1
    if all(part.code == NO_TESTS for part in parts):
        say("no tests ran")
        return NO_TESTS
    say("PASSED" + (", but not everything the first time" if again else ""))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Stopped:  # a second time, while the run was ending
        sys.exit(130)
