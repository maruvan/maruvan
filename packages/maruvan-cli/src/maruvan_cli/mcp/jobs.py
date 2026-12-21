"""Captures that the MCP server runs as separate ``maruvan run`` processes (ADR-0028).

Each capture is ``python -m maruvan_cli run FILE --json --progress json`` with the same
interpreter as the server: the stdio loop of the server is never blocked by a strategy,
a crashed browser or tool does not take the server down, and a cancel is the SIGTERM the
CLI already turns into a clean stop that keeps a resumable capture (FR-JOB-06).

Jobs live in the memory of the server until the job queue of the catalog (FR-JOB-01)
replaces them; the tools keep their contract then. Each run records itself in the catalog
under the id of its job here (``MARUVAN_JOB_ID``, ADR-0032). A capture whose server is gone, even
killed, sees the end of its stdin pipe and stops like a cancel (``maruvan_cli.parent``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from maruvan_core.errors import ConflictError, UsageError
from maruvan_core.events import utc_now
from maruvan_core.exitcodes import ExitCode
from maruvan_core.ids import new_id
from maruvan_core.storage import DEFAULT_COLLECTION
from maruvan_core.warc import mask_urls_in_text

from ..parent import JOB_ID, STOP_ON_STDIN_EOF

EVENTS_KEPT = 1000
"""Events of a job kept for ``job_status``; older ones are dropped."""
EVENTS_PER_PAGE = 100
LINE_LIMIT = 4 * 1024 * 1024
"""Longest event line read from a capture; a longer one is skipped with a warning."""
CANCEL_GRACE = 30.0
"""Seconds a cancelled capture gets to save its state before it is killed."""
KILL_WAIT = 10.0
"""Seconds a killed capture gets to be gone before cancel_job gives up waiting."""
PIPE_DRAIN = 2.0
"""Seconds the output of an ended capture is still read: a process it started and left
behind may hold its pipes open, and the job ends anyway."""
POLL = 0.1
INTERRUPTED = 128
"""Exit codes from here up: a run stopped by a signal (130 after a clean stop, 128+N
when killed)."""
STATES = ("running", "completed", "partial", "failed", "cancelled")


@dataclass
class Job:
    job_id: str
    project: str
    path: Path
    plan_id: str
    started_at: str
    collection: str = DEFAULT_COLLECTION
    state: str = "running"
    exit_code: int | None = None
    finished_at: str | None = None
    result: dict[str, Any] | None = None
    """The document of ``maruvan run --json`` once the process has ended."""
    progress: dict[str, Any] | None = None
    """The latest ``progress`` event."""
    events: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=EVENTS_KEPT))
    last_seq: int = 0
    cancel_requested: bool = False
    process: asyncio.subprocess.Process | None = field(default=None, repr=False)
    changed: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    @property
    def running(self) -> bool:
        return self.state == "running"

    def add_event(self, event: dict[str, Any]) -> None:
        self.last_seq += 1
        self.events.append({"seq": self.last_seq, **event})
        if event.get("event") == "progress":
            self.progress = event
        self._notify()

    def finish(self, exit_code: int, result: dict[str, Any] | None) -> None:
        self.exit_code = exit_code
        self.result = result
        self.finished_at = utc_now()
        if self.cancel_requested and (exit_code >= INTERRUPTED or result is None):
            # stopped by the cancel; a capture that ended before the signal reached it
            # keeps the state of its own exit code
            self.state = "cancelled"
        elif exit_code == ExitCode.OK:
            self.state = "completed"
        elif exit_code == ExitCode.PARTIAL:
            self.state = "partial"
        else:
            self.state = "failed"
        self.done.set()
        self._notify()

    def _notify(self) -> None:
        # waiters hold the old event; a new one is armed for the next change
        self.changed.set()
        self.changed = asyncio.Event()

    def summary(self) -> dict[str, Any]:
        """One line of ``list_jobs``: the job without its events."""
        return {
            "job_id": self.job_id,
            "project": self.project,
            "collection": self.collection,
            "state": self.state,
            "exit_code": self.exit_code,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "progress": self.progress,
            "capture": (self.result or {}).get("capture"),
        }

    def status(self, since: int = 0, limit: int = EVENTS_PER_PAGE) -> dict[str, Any]:
        """The ``job_status`` document: state, latest progress and events after ``since``."""
        newer = [event for event in self.events if event["seq"] > since]
        page = newer[:limit]
        dropped = bool(self.events) and self.events[0]["seq"] > since + 1
        document: dict[str, Any] = {
            "job_id": self.job_id,
            "project": self.project,
            "collection": self.collection,
            "path": str(self.path),
            "plan_id": self.plan_id,
            "state": self.state,
            "exit_code": self.exit_code,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "progress": self.progress,
            "events": page,
            "next": page[-1]["seq"] if page else max(since, self.last_seq),
            "more_events": len(newer) > len(page),
        }
        if dropped:
            document["events_dropped"] = True
        if self.result is not None:
            document["result"] = self.result
        return document


class JobManager:
    """Starts, watches and cancels capture processes of one MCP server."""

    def __init__(
        self,
        storage_root: Path,
        *,
        max_jobs: int = 2,
        cancel_grace: float = CANCEL_GRACE,
        command: Sequence[str] | None = None,
    ) -> None:
        self.storage_root = storage_root
        self.max_jobs = max_jobs
        self.cancel_grace = cancel_grace
        self.command = list(command or (sys.executable, "-m", "maruvan_cli"))
        self.jobs: dict[str, Job] = {}
        self._watchers: set[asyncio.Task[None]] = set()

    def running(self) -> list[Job]:
        return [job for job in self.jobs.values() if job.running]

    def newest(self, limit: int, before: int | None = None) -> tuple[list[Job], int]:
        """Up to ``limit`` jobs, the newest first, among the ``before`` earliest ones (all
        when None), and how many earlier jobs are left for the next page.

        Jobs are never removed and a new one goes to the end, so the count of earlier jobs
        is a cursor that stays valid while jobs start and end."""
        started = list(self.jobs.values())
        end = len(started) if before is None else min(before, len(started))
        start = max(0, end - limit)
        return started[start:end][::-1], start

    def get(self, job_id: str) -> Job:
        job = self.jobs.get(job_id)
        if job is None:
            raise UsageError(f"no job {job_id!r} in this server; jobs live as long as the server")
        return job

    async def start(
        self,
        path: Path,
        project: str,
        plan_id: str,
        *,
        collection: str = DEFAULT_COLLECTION,
        fresh: bool = False,
        policy: str | None = None,
    ) -> Job:
        """Start ``maruvan run`` for one project file; one run per project (FR-PRJ-14)."""
        running = self.running()
        for job in running:
            if job.path == path or (job.collection, job.project) == (collection, project):
                raise ConflictError(
                    f"project {collection}/{project} is already running as {job.job_id}; "
                    "wait for it or cancel it with cancel_job"
                )
        if len(running) >= self.max_jobs:
            raise ConflictError(
                f"{len(running)} captures are running, the limit of this server is "
                f"{self.max_jobs}; wait for one to finish (job_status) or start the server "
                "with a higher --max-jobs"
            )
        args = [
            *self.command,
            "run",
            str(path),
            "--storage",
            str(self.storage_root),
            "--json",
            "--progress",
            "json",
        ]
        if fresh:
            args.append("--fresh")
        if policy:
            args += ["--policy", policy]
        job = Job(new_id("job"), project, path, plan_id, utc_now(), collection)
        job.process = await _spawn(args, job.job_id)
        self.jobs[job.job_id] = job
        job.add_event(
            {"ts": job.started_at, "event": "state", "state": "running", "project": project}
        )
        watcher = asyncio.create_task(self._watch(job))
        self._watchers.add(watcher)
        watcher.add_done_callback(self._watchers.discard)
        return job

    async def wait(self, job: Job, since: int, timeout: float) -> None:
        """Return when the job has events after ``since``, has ended, or ``timeout`` passed."""
        if timeout <= 0 or not job.running or job.last_seq > since:
            return
        changed = job.changed
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(changed.wait(), timeout)

    async def cancel(self, job_id: str) -> Job:
        """Stop a capture like Ctrl+C: a resumable strategy keeps its partial capture.

        The signal goes to ``maruvan run``, which stops its tools and browser itself; after
        the grace time the capture is killed with every process it started."""
        job = self.get(job_id)
        if not job.running:
            return job
        process = job.process
        assert process is not None
        if process.returncode is not None:
            # it has ended on its own; the job takes the state of its exit code
            await _wait(job.done, PIPE_DRAIN + KILL_WAIT)
            return job
        job.cancel_requested = True
        job.add_event(_log("info", "cancel requested; the capture saves its state and stops"))
        _interrupt(process)
        if await _wait(job.done, self.cancel_grace):
            return job
        job.add_event(
            _log(
                "warning",
                f"the capture did not stop in {self.cancel_grace:g}s; killing it with the "
                "processes it started",
            )
        )
        await _kill_tree(process)
        if not await _wait(job.done, PIPE_DRAIN + KILL_WAIT):
            # still running (an uninterruptible wait): the job says so, and ends when it does
            job.add_event(_log("error", f"the capture process {process.pid} did not end"))
        return job

    async def shutdown(self) -> None:
        """Cancel every running capture: the server is going away (ADR-0028)."""
        await asyncio.gather(*(self.cancel(job.job_id) for job in self.running()))

    async def _watch(self, job: Job) -> None:
        """Read the events and the result of a capture; the job always ends here.

        The end of the process ends the job, not the end of its output: a browser or a tool
        it left behind may hold the pipes, and ``Process.wait`` would wait for them too."""
        process = job.process
        assert process is not None and process.stdout is not None and process.stderr is not None
        output = bytearray()
        readers = [
            asyncio.create_task(_read_events(job, process.stderr)),
            asyncio.create_task(_read_all(process.stdout, output)),
        ]
        try:
            while process.returncode is None:
                await asyncio.sleep(POLL)
            if process.stdin is not None:
                process.stdin.close()
            _, pending = await asyncio.wait(readers, timeout=PIPE_DRAIN)
            if pending:
                if await _kill_tree(process):
                    job.add_event(
                        _log("warning", "processes started by the capture outlived it; killed")
                    )
                    # their ends of the pipes close as they die; a process out of reach of
                    # the kill keeps them, and the job ends without the rest of the output
                    await asyncio.wait(pending, timeout=PIPE_DRAIN)
                else:
                    job.add_event(
                        _log(
                            "warning",
                            "processes started by the capture outlived it and could not be reached",
                        )
                    )
        finally:
            running = process.returncode is None
            if running:
                # the watcher itself was cancelled (the event loop is closing) while the
                # capture runs: stop it like a cancel; the end of its stdin stops it too
                job.cancel_requested = True
                _interrupt(process)
            for reader in readers:
                reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            if process.stdin is not None:
                process.stdin.close()
            code = process.returncode
            if code is None:
                code = int(ExitCode.ERROR)
            elif code < 0:  # killed by a signal
                code = INTERRUPTED - code
            job.finish(code, None if running else _result(bytes(output)))


async def _read_events(job: Job, stream: asyncio.StreamReader) -> None:
    while True:
        try:
            raw = await stream.readline()
        except ValueError:  # a line longer than the limit is dropped by the reader
            job.add_event(_log("warning", "an event line was too long and was skipped"))
            continue
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if line:
            job.add_event(_event(line))


async def _read_all(stream: asyncio.StreamReader, into: bytearray) -> None:
    """Read to the end; what was read stays in ``into`` when the reader is cancelled."""
    while chunk := await stream.read(65536):
        into += chunk


async def _wait(event: asyncio.Event, timeout: float) -> bool:
    try:
        await asyncio.wait_for(event.wait(), timeout)
    except TimeoutError:
        return False
    return True


async def _spawn(args: list[str], job_id: str) -> asyncio.subprocess.Process:
    """A capture process with its own process group: signals to the server's group (a
    terminal, the MCP client stopping) do not reach it; the server stops it itself.

    Its stdin is a pipe the server never writes to: the server's stdin is the MCP channel,
    which the capture must never read, and the end of the pipe tells the capture that the
    server is gone."""
    env = {
        **os.environ,
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
        STOP_ON_STDIN_EOF: "1",
        JOB_ID: job_id,  # the same id in the catalog as here (ADR-0032)
    }
    if sys.platform == "win32":
        return await asyncio.create_subprocess_exec(
            *args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            limit=LINE_LIMIT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    return await asyncio.create_subprocess_exec(
        *args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        limit=LINE_LIMIT,
        start_new_session=True,
    )


def _interrupt(process: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError):
        if sys.platform == "win32":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.send_signal(signal.SIGTERM)


async def _kill_tree(process: asyncio.subprocess.Process) -> bool:
    """Kill a capture with the processes it started: its process group, or on Windows its
    process tree. False when they are out of reach: on Windows, once the capture has ended,
    its tree is lost and its process id may belong to someone else."""
    if sys.platform == "win32":
        if process.returncode is not None:
            return False
        with contextlib.suppress(OSError):
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/T",
                "/F",
                "/PID",
                str(process.pid),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            await killer.wait()
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        return True
    # the group of the capture's own session (start_new_session), not the server's; its id
    # is not reused while a process of the group lives, even after the capture has ended
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    return True


def _event(line: str) -> dict[str, Any]:
    """An event of ``--progress json``, or a plain stderr line as a ``log`` event."""
    try:
        record = json.loads(line)
    except ValueError:
        record = None
    if isinstance(record, dict) and isinstance(record.get("event"), str):
        return record
    # the CLI masks its own lines; a library warning is masked here (FR-AUTH-04)
    return _log("info", mask_urls_in_text(line))


def _log(level: str, message: str) -> dict[str, Any]:
    return {"ts": utc_now(), "event": "log", "level": level, "message": message}


def _result(output: bytes) -> dict[str, Any] | None:
    text = output.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    try:
        document = json.loads(text)
    except ValueError:
        return {"output": mask_urls_in_text(text[-2000:])}
    return document if isinstance(document, dict) else {"output": document}
