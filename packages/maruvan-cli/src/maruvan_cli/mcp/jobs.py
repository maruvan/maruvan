"""Captures that the MCP server runs as separate ``maruvan run`` processes (ADR-0028).

Each capture is ``python -m maruvan_cli run FILE --json --progress json`` with the same
interpreter as the server: the stdio loop of the server is never blocked by a strategy,
a crashed browser or tool does not take the server down, and a cancel is the SIGTERM the
CLI already turns into a clean stop that keeps a resumable capture (FR-JOB-06).

Jobs live in the catalog of the storage (ADR-0032). ``run_project`` queues a capture as a
job of origin ``mcp`` that this server holds, and the server starts it as soon as the
limit it shares with ``maruvan worker`` allows (FR-JOB-03); the run records the job under
the server's lease (``MARUVAN_JOB_ID``, ``MARUVAN_JOB_OWNER``). ``job_status`` and
``list_jobs`` read the catalog, so they show the jobs of every process of the storage and
outlive the server. The server keeps in memory only what the catalog does not hold: the
process of each of its captures, its latest progress and its result document.

A capture whose server is gone, even killed, sees the end of its stdin pipe and stops like
a cancel (``maruvan_cli.parent``); a capture still waiting ends ``interrupted`` when the
server's lease runs out.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import signal
import subprocess
import sys
import threading
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from sqlalchemy.exc import SQLAlchemyError

from maruvan_core.catalog import (
    Catalog,
    claim,
    events_after,
    hold,
    note,
    owner,
    page_jobs,
    request_cancel,
    settle,
)
from maruvan_core.catalog.jobs import ACTIVE, HEARTBEAT, Beats
from maruvan_core.errors import ConflictError, MaruvanError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.location import StorageWatch
from maruvan_core.storage import DEFAULT_COLLECTION
from maruvan_core.warc import mask_urls_in_text

from ..console import human_bytes
from ..parent import JOB_ID, JOB_OWNER, STOP_ON_STDIN_EOF

log = logging.getLogger(__name__)

T = TypeVar("T")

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
QUEUE_POLL = 1.0
"""Seconds between attempts to start a waiting capture, and between reads of the catalog
while following a job of another process."""
INTERRUPTED = 128
"""Exit codes from here up: a run stopped by a signal (130 after a clean stop, 128+N
when killed)."""


@dataclass
class Job:
    """A capture of this server: its process, live progress and result."""

    job_id: str
    project: str
    path: Path
    plan_id: str
    collection: str = DEFAULT_COLLECTION
    fresh: bool = False
    policy: str | None = None
    incremental: bool = False
    state: str = "queued"
    """``queued`` and ``running`` while this server handles it, then the state that the
    catalog gives the job at its end."""
    exit_code: int | None = None
    result: dict[str, Any] | None = None
    """The document of ``maruvan run --json`` once the process has ended."""
    progress: dict[str, Any] | None = None
    """The latest ``progress`` event of the capture."""
    changes: int = 0
    cancel_requested: bool = False
    process: asyncio.subprocess.Process | None = field(default=None, repr=False)
    changed: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    @property
    def active(self) -> bool:
        return self.state in ACTIVE

    @property
    def running(self) -> bool:
        return self.state == "running"

    def saw(self, event: dict[str, Any]) -> None:
        """An event of the capture: the run records it in the catalog itself."""
        if event.get("event") == "progress":
            self.progress = event
        self._notify()

    def finish(self, state: str, exit_code: int | None) -> None:
        self.state = state
        self.exit_code = exit_code
        self.done.set()
        self._notify()

    def _notify(self) -> None:
        # waiters hold the old event; a new one is armed for the next change
        self.changes += 1
        self.changed.set()
        self.changed = asyncio.Event()


class JobManager:
    """Queues, starts, watches and cancels the captures of one MCP server, and reads the
    jobs of the storage from its catalog."""

    def __init__(
        self,
        storage_root: Path,
        *,
        max_jobs: int = 2,
        cancel_grace: float = CANCEL_GRACE,
        command: Sequence[str] | None = None,
        poll: float = QUEUE_POLL,
        heartbeat: float = HEARTBEAT,
    ) -> None:
        self.storage_root = storage_root
        self.max_jobs = max_jobs
        self.cancel_grace = cancel_grace
        self.command = list(command or (sys.executable, "-m", "maruvan_cli"))
        self.holder = f"{owner()}:mcp-{secrets.token_hex(3)}"
        """Who holds the leases of this server's jobs: host, process and a mark of its own,
        as two servers of one process (tests) are two holders."""
        self.jobs: dict[str, Job] = {}
        self.poll = poll
        self.heartbeat = heartbeat
        self._catalog: Catalog | None = None
        self._watch_storage = StorageWatch(storage_root)
        self._opening = threading.Lock()
        self._supervisor: asyncio.Task[None] | None = None
        self._watchers: set[asyncio.Task[None]] = set()

    # --- the catalog ---------------------------------------------------------------------

    def require_storage(self) -> None:
        """Refuse a tool while the storage is away or being moved (FR-STO-14)."""
        problem = self._watch_storage.problem()
        if problem is not None:
            raise problem

    def catalog(self) -> Catalog:
        """The catalog of the storage, opened once (on a thread: it may migrate)."""
        with self._opening:
            self.require_storage()
            if self._catalog is None:
                self._catalog = Catalog.open(self.storage_root)
                if self._catalog.recovery_note is not None:
                    log.warning("%s", self._catalog.recovery_note)
            return self._catalog

    async def db(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Call a function of the catalog on a thread: SQLite never blocks the server."""
        return await asyncio.to_thread(lambda: fn(self.catalog(), *args, **kwargs))

    async def _quietly(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """A write to the catalog that must not stop the server; None when it failed."""
        try:
            return await self.db(fn, *args, **kwargs)
        except (MaruvanError, SQLAlchemyError, OSError) as exc:
            log.warning("the catalog did not take a change: %s", exc)
            return None

    # --- this server's captures ----------------------------------------------------------

    def active(self) -> list[Job]:
        return [job for job in self.jobs.values() if job.active]

    async def start(
        self,
        job_id: str,
        path: Path,
        project: str,
        plan_id: str,
        *,
        collection: str = DEFAULT_COLLECTION,
        fresh: bool = False,
        policy: str | None = None,
        incremental: bool = False,
    ) -> Job:
        """Take over the job ``job_id`` that this server queued (``RunRequest.queue_for``)
        and start it now if the shared limit allows, or as soon as it does."""
        job = Job(job_id, project, path, plan_id, collection, fresh, policy, incremental)
        self.jobs[job_id] = job
        await self._try_start(job)
        if self._supervisor is None or self._supervisor.done():
            self._supervisor = asyncio.create_task(self._supervise())
        return job

    async def _supervise(self) -> None:
        """Keep the leases of this server's jobs and start waiting captures."""
        beats = Beats(self.heartbeat)
        while True:
            await asyncio.sleep(self.poll)
            if beats.due():
                beats.done()
                if self.active():
                    await self._quietly(hold, self.holder)
            for job in [job for job in self.jobs.values() if job.state == "queued"]:
                await self._try_start(job)

    async def _try_start(self, job: Job) -> None:
        async with job.lock:
            if job.state != "queued" or job.cancel_requested:
                return
            try:
                taken = await self.db(claim, self.holder, limit=self.max_jobs, job_id=job.job_id)
                if taken is None:
                    row, _ = await self.db(events_after, job.job_id, 0, limit=0)
                    if row["state"] != "queued":
                        # cancelled from the CLI, or its lease ran out
                        job.finish(row["state"], row["exit_code"])
                    return
            except (MaruvanError, SQLAlchemyError, OSError) as exc:
                log.warning("cannot start job %s now: %s", job.job_id, exc)
                return
            await self._launch(job)

    async def _launch(self, job: Job) -> None:
        args = [
            *self.command,
            "run",
            str(job.path),
            "--storage",
            str(self.storage_root),
            "--json",
            "--progress",
            "json",
        ]
        if job.fresh:
            args.append("--fresh")
        if job.policy:
            args += ["--policy", job.policy]
        if job.incremental:
            args.append("--incremental")
        try:
            job.process = await _spawn(args, job.job_id, self.holder)
        except OSError as exc:
            message = f"cannot start the capture: {exc}"
            row = await self._quietly(
                settle, job.job_id, self.holder, exit_code=int(ExitCode.ERROR), message=message
            )
            job.finish(row["state"] if row else "failed", int(ExitCode.ERROR))
            return
        job.state = "running"
        job.saw({"event": "state", "state": "running"})
        watcher = asyncio.create_task(self._watch(job))
        self._watchers.add(watcher)
        watcher.add_done_callback(self._watchers.discard)

    async def cancel(self, job_id: str) -> None:
        """Stop a job like Ctrl+C: a resumable strategy keeps its partial capture.

        A capture of this server gets the signal from here: ``maruvan run`` stops its tools
        and browser itself, and after the grace time it is killed with every process it
        started. A job of another process is marked in the catalog; its owner stops it at
        its next heartbeat, and this waits for that."""
        job = self.jobs.get(job_id)
        if job is None or not job.active:
            await self._cancel_elsewhere(job_id)
            return
        async with job.lock:
            if job.state == "queued":
                job.cancel_requested = True
                try:
                    row = await self.db(request_cancel, job_id)
                except ConflictError:  # it has ended meanwhile
                    row, _ = await self.db(events_after, job_id, 0, limit=0)
                job.finish(row["state"], row["exit_code"])
                return
        if not job.running:
            return
        process = job.process
        assert process is not None
        if process.returncode is not None:
            # it has ended on its own; the job takes the state of its exit code
            await _wait(job.done, PIPE_DRAIN + KILL_WAIT)
            return
        # the signal stops the run; a mark in the catalog would stop it a second time at
        # its heartbeat, cutting the clean stop short: settle says it was cancelled instead
        job.cancel_requested = True
        await self._note(job, "info", "cancel requested; the capture saves its state and stops")
        _interrupt(process)
        if await _wait(job.done, self.cancel_grace):
            return
        await self._note(
            job,
            "warning",
            f"the capture did not stop in {self.cancel_grace:g}s; killing it with the "
            "processes it started",
        )
        await _kill_tree(process)
        if not await _wait(job.done, PIPE_DRAIN + KILL_WAIT):
            # still running (an uninterruptible wait): the job says so, and ends when it does
            await self._note(job, "error", f"the capture process {process.pid} did not end")

    async def _cancel_elsewhere(self, job_id: str) -> None:
        try:
            await self.db(request_cancel, job_id)
        except ConflictError:
            return  # it is over already
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.cancel_grace + KILL_WAIT
        while loop.time() < deadline:
            row, _ = await self.db(events_after, job_id, 0, limit=0)
            if row["state"] not in ACTIVE:
                return
            await asyncio.sleep(self.poll)

    async def shutdown(self) -> None:
        """Cancel every capture of this server: it is going away (ADR-0028)."""
        if self._supervisor is not None:
            self._supervisor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._supervisor
        await asyncio.gather(*(self.cancel(job.job_id) for job in self.active()))
        if self._catalog is not None:
            self._catalog.close()
            self._catalog = None

    async def _note(self, job: Job, level: str, message: str) -> None:
        await self._quietly(note, job.job_id, level, message)
        job.saw({"event": "log", "level": level})

    async def _watch(self, job: Job) -> None:
        """Read the events and the result of a capture; the job always ends here.

        The end of the process ends the job, not the end of its output: a browser or a tool
        it left behind may hold the pipes, and ``Process.wait`` would wait for them too."""
        process = job.process
        assert process is not None and process.stdout is not None and process.stderr is not None
        output = bytearray()
        readers = [
            asyncio.create_task(self._read_events(job, process.stderr)),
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
                    await self._note(
                        job, "warning", "processes started by the capture outlived it; killed"
                    )
                    # their ends of the pipes close as they die; a process out of reach of
                    # the kill keeps them, and the job ends without the rest of the output
                    await asyncio.wait(pending, timeout=PIPE_DRAIN)
                else:
                    await self._note(
                        job,
                        "warning",
                        "processes started by the capture outlived it and could not be reached",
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
            job.result = None if running else _result(bytes(output))
            await self._settle(job, code, running)

    async def _settle(self, job: Job, code: int, running: bool) -> None:
        """End the job in the catalog, unless the run did, and take its state from there."""
        message = (job.result or {}).get("message")
        state = _state_of(code, job.result, job.cancel_requested)
        if not running:
            row = await self._quietly(
                settle,
                job.job_id,
                self.holder,
                exit_code=code,
                message=message if isinstance(message, str) else None,
                cancelled=job.cancel_requested,
            )
            if row is not None:
                state = row["state"]
                code = row["exit_code"] if row["exit_code"] is not None else code
        job.finish(state, code)

    async def _read_events(self, job: Job, stream: asyncio.StreamReader) -> None:
        while True:
            try:
                raw = await stream.readline()
            except ValueError:  # a line longer than the limit is dropped by the reader
                await self._note(job, "warning", "an event line was too long and was skipped")
                continue
            if not raw:
                return
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if not line:
                continue
            event = _event(line)
            if event is None:
                # not an event of the run (a library warning, a traceback): the run did not
                # record it, so it is kept here, masked (FR-AUTH-04)
                await self._note(job, "info", mask_urls_in_text(line))
            else:
                job.saw(event)

    # --- reading jobs ----------------------------------------------------------------------

    async def status(
        self, job_id: str, since: int = 0, limit: int = EVENTS_PER_PAGE
    ) -> dict[str, Any]:
        """The ``job_status`` document: state, latest progress and events after ``since``."""
        row, events = await self.db(events_after, job_id, since, limit=limit + 1)
        page = events[:limit]
        document = self._document(row)
        options = row.get("options") or {}
        own = self.jobs.get(job_id)
        document["path"] = str(own.path) if own else options.get("target")
        document["plan_id"] = own.plan_id if own else options.get("plan_id")
        document["events"] = [{"seq": seq, **event} for seq, event in page]
        document["next"] = page[-1][0] if page else since
        document["more_events"] = len(events) > limit
        if own is not None and own.result is not None and not own.active:
            document["result"] = own.result
        if document["state"] == "cancelled":
            document["message"] = (
                "cancelled; a resumable capture was kept and the next run_project of the "
                "project continues it"
            )
        return document

    async def page(self, limit: int, before: str | None) -> dict[str, Any]:
        """A page of ``list_jobs``: the jobs of the storage, the newest first."""
        if not self.storage_root.is_dir():
            return {"total": 0, "running": 0, "items": [], "next_cursor": None}
        items, more, totals = await self.db(page_jobs, limit=limit, before=before)
        return {
            **totals,
            "items": [self._document(row) for row in items],
            "next_cursor": items[-1]["job_id"] if more and items else None,
        }

    async def follow(
        self, job_id: str, seconds: float, report: Callable[[float, str], Awaitable[None]]
    ) -> None:
        """Wait up to ``seconds`` for the end of a job, reporting its progress meanwhile."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        reported: Any = None
        count = 0
        while True:
            own = self.jobs.get(job_id)
            if own is not None:
                active, progress, state = own.active, own.progress, own.state
                project = own.project
            else:
                row, _ = await self.db(events_after, job_id, 0, limit=0)
                active, progress, state = row["state"] in ACTIVE, row["progress"], row["state"]
                project = str(row["project"] or "integrity check")
            if not active:
                return
            if progress and progress != reported:
                reported = progress
                count += 1
                await report(float(count), _progress_text(project, state, progress))
            remaining = deadline - loop.time()
            if remaining <= 0:
                return
            if own is not None:
                await _wait(own.changed, min(remaining, self.poll * 5))
            else:
                await asyncio.sleep(min(remaining, self.poll))

    def _document(self, row: dict[str, Any]) -> dict[str, Any]:
        """A job of the catalog as the tools show it; a capture of this server that is
        still going shows its own state and live progress."""
        own = self.jobs.get(row["job_id"])
        going = own is not None and own.active
        state, progress = row["state"], row["progress"]
        if own is not None and going:
            state, progress = own.state, own.progress or progress
        capture = row.get("capture_path")
        if capture:
            capture = str(self.storage_root / capture)
        elif own is not None and own.result is not None:
            capture = own.result.get("capture")
        return {
            "job_id": row["job_id"],
            "kind": row["kind"],
            "project": row["project"],
            "collection": row["collection"],
            "origin": row["origin"],
            "state": state,
            "exit_code": None if going else row["exit_code"],
            "message": row["message"],
            "created_at": row["created_at"],
            "started_at": row["started_at"],
            "finished_at": None if going else row["finished_at"],
            "progress": progress,
            "capture": None if state in ACTIVE else capture,
        }


def _state_of(code: int, result: dict[str, Any] | None, cancel_requested: bool) -> str:
    """The state of an ended capture when the catalog cannot say."""
    if cancel_requested and (code >= INTERRUPTED or result is None):
        # stopped by the cancel; a capture that ended before the signal reached it keeps
        # the state of its own exit code
        return "cancelled"
    if code == ExitCode.OK:
        return "completed"
    if code == ExitCode.PARTIAL:
        return "partial"
    return "failed"


def _progress_text(project: str, state: str, progress: dict[str, Any]) -> str:
    parts = [project, state]
    if progress.get("done") is not None:
        total = f" of {progress['total']}" if progress.get("total") else ""
        parts.append(f"{progress['done']}{total} {progress.get('phase') or 'done'}")
    if progress.get("bytes"):
        parts.append(human_bytes(progress["bytes"]))
    return ", ".join(parts)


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


async def _spawn(args: list[str], job_id: str, holder: str) -> asyncio.subprocess.Process:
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
        JOB_ID: job_id,  # the job this server queued and took (ADR-0032)
        JOB_OWNER: holder,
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


def _event(line: str) -> dict[str, Any] | None:
    """An event of ``--progress json``, or None for a plain stderr line."""
    try:
        record = json.loads(line)
    except ValueError:
        return None
    if isinstance(record, dict) and isinstance(record.get("event"), str):
        return record
    return None


def _result(output: bytes) -> dict[str, Any] | None:
    text = output.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    try:
        document = json.loads(text)
    except ValueError:
        return {"output": mask_urls_in_text(text[-2000:])}
    return document if isinstance(document, dict) else {"output": document}
