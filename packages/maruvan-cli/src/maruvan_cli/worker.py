"""``maruvan worker``: runs the queued jobs of a storage (FR-JOB-01, FR-JOB-03, ADR-0032).

The worker takes queued jobs from the catalog (:func:`maruvan_core.catalog.claim`) and
runs each as a ``maruvan run`` process, at most ``workers`` at a time over all the workers
of the storage. It renews the leases of its jobs; the run records its job under the same
lease, so a run that outlives a killed worker keeps its job, and a job whose worker and
run are both gone goes back to the queue when the lease runs out.

When the worker stops (Ctrl+C, SIGTERM), it stops its runs as Ctrl+C would and puts their
jobs back in the queue: a resumable capture continues when a worker takes the job again.
A second Ctrl+C kills the runs.

On start and every :data:`CHECK_EVERY` seconds the worker also starts ``maruvan verify
--due`` (FR-STO-16), one process at a low priority that does not take the place of a job,
and reports the damage it finds.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from maruvan_core.catalog import Catalog, claim, hold, settle
from maruvan_core.catalog.jobs import HEARTBEAT, owner
from maruvan_core.errors import MaruvanError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.warc import mask_urls_in_text

from .parent import JOB_ID, JOB_OWNER

POLL = 1.0
"""Seconds between looks at the queue and at the runs."""
STOP_GRACE = 60.0
"""Seconds the runs get to stop cleanly after the worker stops, before they are killed."""
CHECK_EVERY = 86400.0
"""Seconds between looks for captures whose integrity check is due."""
TAIL = 2000
"""Characters of the end of the stderr of a run kept for the message of a failed run."""

Report = Callable[[str, dict[str, Any]], None]
"""Called with ``started`` or ``finished`` and the job, ``checked`` and the outcome of an
integrity check, or ``warning`` and a message."""


@dataclass
class _Run:
    job: dict[str, Any]
    process: subprocess.Popen[bytes]
    stdout: IO[bytes]
    stderr: IO[bytes]
    stopped_at: float | None = None
    killed: bool = False


class Worker:
    """Takes queued jobs and runs them until stopped, or until idle."""

    def __init__(
        self,
        root: Path,
        *,
        workers: int,
        exit_when_idle: bool = False,
        verify_every: int = 0,
        report: Report | None = None,
    ) -> None:
        self.root = root
        self.workers = workers
        self.exit_when_idle = exit_when_idle
        self.verify_every = verify_every
        """Days between two checks of a capture; 0 checks nothing."""
        self.report: Report = report or (lambda kind, item: None)
        self.holder = owner()
        self.runs: dict[str, _Run] = {}
        self.finished: list[dict[str, Any]] = []
        self.check: _Run | None = None
        self.checks: list[dict[str, Any]] = []
        """The outcomes of the integrity checks that had something to check."""
        self._next_check = 0.0
        self.stops = 0
        """How many times the worker was told to stop: once stops the runs, twice kills."""

    @property
    def stopping(self) -> bool:
        return self.stops > 0

    def stop(self) -> None:
        """Stop taking jobs and stop the runs; safe to call from a signal handler."""
        self.stops += 1

    def run(self, catalog: Catalog) -> None:
        next_beat = 0.0
        while True:
            idle = False
            if self.stopping:
                self._stop_runs()
            else:
                idle = self._take(catalog)
                self._start_check()
            if time.monotonic() >= next_beat:
                self._quietly(lambda: hold(catalog, self.holder))
                next_beat = time.monotonic() + HEARTBEAT
            self._collect(catalog)
            self._collect_check()
            busy = self.runs or self.check is not None
            if not busy and (self.stopping or (self.exit_when_idle and idle)):
                return
            time.sleep(POLL)

    def _take(self, catalog: Catalog) -> bool:
        """Start runs for free places; True when there was a free place and nothing to take."""
        while len(self.runs) < self.workers:
            job = self._quietly(lambda: claim(catalog, self.holder, limit=self.workers))
            if job is None:
                return True
            self._start(catalog, job)
        return False

    def _start(self, catalog: Catalog, job: dict[str, Any]) -> None:
        options = job.get("options") or {}
        target = options.get("target")
        if not isinstance(target, str) or not target:
            self._settle(catalog, job, 2, "the queued job has no target to run")
            return
        args = [
            sys.executable,
            "-m",
            "maruvan_cli",
            "run",
            target,
            "--storage",
            str(self.root),
            "--json",
            "--progress",
            "none",
        ]
        if options.get("fresh"):
            args.append("--fresh")
        if options.get("force"):
            args.append("--force")
        if options.get("policy"):
            args += ["--policy", str(options["policy"])]
        env = {
            **os.environ,
            "PYTHONIOENCODING": "utf-8",
            JOB_ID: str(job["job_id"]),
            JOB_OWNER: self.holder,
        }
        stdout = tempfile.TemporaryFile()  # noqa: SIM115  # closed when the run is collected
        stderr = tempfile.TemporaryFile()  # noqa: SIM115
        try:
            process = _spawn(args, env, stdout, stderr)
        except OSError as exc:
            stdout.close()
            stderr.close()
            self._settle(catalog, job, 1, f"cannot start the run: {exc}")
            return
        self.runs[job["job_id"]] = _Run(job, process, stdout, stderr)
        self.report("started", job)

    def _collect(self, catalog: Catalog) -> None:
        for job_id, run in list(self.runs.items()):
            code = run.process.poll()
            if code is None:
                self._kill_if_late(run)
                continue
            document, tail = _output(run)
            exit_code = document.get("exit_code")
            if not isinstance(exit_code, int):
                exit_code = code if code >= 0 else None
            message = document.get("message") or tail or None
            if code < 0 and not message:
                message = f"the run was killed by signal {-code}"
            try:
                job = settle(
                    catalog,
                    job_id,
                    self.holder,
                    exit_code=exit_code,
                    message=message,
                    stopped=run.stopped_at is not None,
                    signalled=code < 0 and run.stopped_at is None,
                )
            except MaruvanError as exc:
                self.report("warning", {"message": str(exc)})
                continue  # the catalog is busy: settle the run at the next look
            del self.runs[job_id]
            run.stdout.close()
            run.stderr.close()
            if job is not None:  # None: the job was removed from the catalog meanwhile
                self.finished.append(job)
                self.report("finished", job)

    def _kill_if_late(self, run: _Run) -> None:
        late = run.stopped_at is not None and (
            self.stops > 1 or time.monotonic() - run.stopped_at > STOP_GRACE
        )
        if late and not run.killed:
            _kill(run.process)
            run.killed = True

    def _start_check(self) -> None:
        """Start ``maruvan verify --due`` when a look is due; it finds out what to check."""
        # the clock of the day, not the monotonic one: that may stand still while a
        # computer sleeps
        if not self.verify_every or self.check is not None or time.time() < self._next_check:
            return
        self._next_check = time.time() + CHECK_EVERY
        if not (self.root / "collections").is_dir():
            return  # nothing was captured yet
        args = [sys.executable, "-m", "maruvan_cli", "verify", "--due", "--json"]
        args += ["--max-age", str(self.verify_every), "--storage", str(self.root)]
        nice = shutil.which("nice") if sys.platform != "win32" else None
        if nice is not None:
            args = [nice, "-n", "10", *args]
        stdout = tempfile.TemporaryFile()  # noqa: SIM115  # closed when it is collected
        stderr = tempfile.TemporaryFile()  # noqa: SIM115
        try:
            env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
            process = _spawn(args, env, stdout, stderr, background=True)
        except OSError as exc:
            stdout.close()
            stderr.close()
            self.report("warning", {"message": f"cannot start the integrity check: {exc}"})
            return
        self.check = _Run({}, process, stdout, stderr)

    def _collect_check(self) -> None:
        run = self.check
        if run is None:
            return
        code = run.process.poll()
        if code is None:
            self._kill_if_late(run)
            return
        document, tail = _output(run)
        self.check = None
        run.stdout.close()
        run.stderr.close()
        if run.stopped_at is not None or code == ExitCode.CONFLICT:
            return  # stopped with the worker, or another process checks this storage
        if code not in (ExitCode.OK, ExitCode.INVALID) or "captures" not in document:
            message = document.get("message") or tail or f"exit code {code}"
            self.report("warning", {"message": f"the integrity check did not finish: {message}"})
            return
        if document.get("job_id") is None:
            return  # nothing was due
        damaged = [report for report in document["captures"] if not report["valid"]]
        outcome = {
            "job_id": document["job_id"],
            "captures": len(document["captures"]),
            "damaged": damaged,
        }
        self.checks.append(outcome)
        self.report("checked", outcome)
        for report in damaged:
            first = report["problems"][0]
            where = f"{first['path']}: " if first["path"] else ""
            more = len(report["problems"]) - 1
            rest = f" (and {more} more)" if more else ""
            what = f"{first['kind']}: {where}{first['message']}{rest}"
            self.report("warning", {"message": f"damaged capture {report['path']}: {what}"})

    def _settle(self, catalog: Catalog, job: dict[str, Any], code: int, message: str) -> None:
        settled = self._quietly(
            lambda: settle(catalog, job["job_id"], self.holder, exit_code=code, message=message)
        )
        if settled is not None:
            self.finished.append(settled)
            self.report("finished", settled)

    def _stop_runs(self) -> None:
        for run in [*self.runs.values(), *([self.check] if self.check else [])]:
            if run.stopped_at is None:
                _interrupt(run.process)
                run.stopped_at = time.monotonic()

    def _quietly(self, call: Callable[[], Any]) -> Any:
        """A busy or broken catalog is a warning: the worker tries again at the next look."""
        try:
            return call()
        except MaruvanError as exc:
            self.report("warning", {"message": str(exc)})
            return None


def _spawn(
    args: list[str],
    env: dict[str, str],
    stdout: IO[bytes],
    stderr: IO[bytes],
    *,
    background: bool = False,
) -> subprocess.Popen[bytes]:
    """A run in its own process group: Ctrl+C at the terminal reaches the worker only, and
    the worker stops its runs itself (they then put their jobs back in the queue)."""
    if sys.platform == "win32":
        low = subprocess.BELOW_NORMAL_PRIORITY_CLASS if background else 0
        return subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            env=env,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | low,
        )
    return subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=stderr,
        env=env,
        start_new_session=True,
    )


def _interrupt(process: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(ProcessLookupError, OSError):
        if sys.platform == "win32":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.send_signal(signal.SIGTERM)


def _kill(process: subprocess.Popen[bytes]) -> None:
    """Kill a run with the processes it started (a browser, a tool)."""
    if sys.platform == "win32":
        with contextlib.suppress(OSError):
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        with contextlib.suppress(OSError):
            process.kill()
        return
    # its own session (start_new_session): the group id is the run's process id
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


def _output(run: _Run) -> tuple[dict[str, Any], str]:
    """The ``--json`` document of a finished run and the end of its stderr, masked."""
    run.stdout.seek(0)
    run.stderr.seek(0)
    document: dict[str, Any] = {}
    with contextlib.suppress(ValueError, UnicodeDecodeError):
        loaded = json.loads(run.stdout.read().decode("utf-8") or "{}")
        if isinstance(loaded, dict):
            document = loaded
    tail = run.stderr.read()[-TAIL * 4 :].decode("utf-8", errors="replace")[-TAIL:]
    lines = [line for line in tail.strip().splitlines() if line.strip()]
    return document, mask_urls_in_text(lines[-1]) if lines else ""
