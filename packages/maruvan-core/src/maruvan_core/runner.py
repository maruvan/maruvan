"""Running a project: validation, registration, capture package, manifest.

This is the direct mode of ``maruvan run``: the strategy runs in the calling process. A run
registered in the storage is recorded as a job in the catalog (ADR-0032); the job queue and
workers build on the same steps later.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import gzip
import hashlib
import json
import math
import os
import platform
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, fields, replace
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit, urlunsplit

from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

import maruvan_schemas

from . import USER_AGENT, __version__, bandwidth
from .catalog import (
    Catalog,
    JobRecorder,
    enqueue,
    last_checks,
    record_changes,
    record_run,
    sync_project,
)
from .catalog.jobs import CANCELLED_EXIT
from .catalog.notifications import Found
from .chain import (
    FULL,
    INCREMENTAL,
    Base,
    Linked,
    base_of,
    parent_folder,
    whole_chain,
)
from .checked import CHECKED, read_area, write_checked
from .context import JobContext
from .credentials import KINDS, REF_RE, Credentials, CredentialStore, parse_ref
from .detect import DEFAULT_PORTS, detect
from .diskspace import DiskGuard, disk_space, estimate_warning
from .drafts import Policy, choose
from .dropped import DROPPED, dropped_name, forget_dropped
from .errors import (
    Blocked,
    ConflictError,
    MaruvanError,
    StorageUnavailable,
    Unavailable,
    Unreachable,
    UsageError,
)
from .events import Emitter, ProgressKeeper, utc_now
from .exitcodes import ExitCode
from .history import HistoryUnavailable, access_of, address_of
from .hosts import ascii_host
from .http import DEFAULT_TIMEOUTS, HttpSession
from .ids import new_id
from .joblog import JOB_LOG, JOB_LOG_MIME, JobLog
from .keep import KeepRules, expired_note, move_out, plan_captures, told
from .limits import apply_limits
from .location import StorageWatch, require_storage
from .netconfig import extra_headers, host_overrides, local_address, per_host_rps, request_timeout
from .notify import Rules, judge
from .pacing import HostPacer, pacing_path
from .package import (
    NAMES_CHECKED,
    RESUME_FILE,
    Artifact,
    PackageWriter,
    clear_leftovers,
    read_resume_state,
)
from .plugin_api import (
    Produces,
    ResourceCandidate,
    RunOutput,
    Strategy,
    adjustable_options_of,
    checks_source,
    credential_kinds,
    produces_of,
    saves_changes_only,
)
from .previous import Previous
from .project import (
    Problem,
    ProjectFile,
    ProjectFileError,
    interpolate_env,
    parse_project_text,
    validate_project,
)
from .registry import discover_strategies
from .routes import route_of
from .schedule import Schedule
from .scheduler import is_paused
from .sharing import SharedFiles
from .storage import DEFAULT_COLLECTION, Storage, default_storage_root
from .tools import ToolMissing, ToolSpec, unusable_tools
from .trash import TrashItem, trash_capture
from .units import human_bytes, parse_duration
from .warc import MASK, headers_to_mask, mask_url, mask_urls, mask_urls_in_text
from .writing import WriteFailed

MANIFEST_VERSION = "1.2"
"""``maruvan_manifest_version``: 1.1 added ``schema`` and ``extra_schema`` of artifacts, 1.2
``mode`` and ``coverage.checked`` (ADR-0049)."""


@dataclass
class RunRequest:
    path: Path
    storage_root: Path | None = None
    output_dir: Path | None = None
    register: bool = True
    force: bool = False
    dry_run: bool = False
    env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    events: Emitter = field(default_factory=Emitter)
    strategies: Mapping[str, type[Strategy]] | None = None
    policy: Policy = None
    fresh: bool = False
    """Start a new capture even if an interrupted one can be resumed."""
    mode: Literal["full", "incremental"] | None = None
    """``incremental``: save only what is new or changed since the last capture (FR-VER-02);
    the first capture, and one that has nothing whole to go on from, is full. ``None`` goes on
    with an interrupted capture as it was begun, and is ``full`` for a new one."""
    http_retries: int = 3
    http_backoff: float = 1.0
    credentials_root: Path | None = None
    """Where credentials of this machine live; by default the user data folder (ADR-0018)."""
    tools: Mapping[str, ToolSpec] | None = None
    """Specs of external tools; by default the ``maruvan.tools`` entry points."""
    job_id: str | None = None
    """Id of the job of this run in the catalog; a new one by default (ADR-0032)."""
    on_cancel: Callable[[], None] | None = None
    """Stops the run when its job is cancelled from another process (``maruvan jobs
    cancel``); called from another thread. Without it, such a cancel is not obeyed."""
    claimed_by: str | None = None
    """The worker that took the queued job ``job_id``; the run records it under the lease
    of that worker (``maruvan worker``, ADR-0032)."""
    queue: Mapping[str, Any] | None = None
    """Queue the run instead of running it (``maruvan run --queue``): the options that
    ``maruvan worker`` passes to ``maruvan run``. The project is checked and registered."""
    priority: int = 0
    """Priority of a queued run: higher runs first (FR-JOB-04)."""
    queue_for: str | None = None
    """With ``queue``: the MCP server that runs the queued job itself and holds it from
    now on (origin ``mcp``); no ``maruvan worker`` takes it."""


@dataclass
class RunResult:
    exit_code: int
    message: str | None = None
    capture_dir: Path | None = None
    manifest: dict[str, Any] | None = None
    project_dir: Path | None = None
    """Where the project lives in the storage (None with --no-register)."""
    plan: dict[str, Any] | None = None
    problems: list[Problem] = field(default_factory=list)
    job_id: str | None = None
    """The job of the run in the catalog, or the queued job (ADR-0032)."""
    stopped_by_limit: dict[str, Any] | None = None
    """``option`` and ``value`` of the size limit that stopped the capture (FR-JOB-16)."""
    error_class: str | None = None
    """``MaruvanError.error_class`` of the error that ended the run (FR-JOB-15)."""
    changes: dict[str, int] | None = None
    """How many objects are new, changed, gone, returned and missing against the captures
    before (FR-VER-02); None for the first capture and when they could not be compared."""
    trashed: list[TrashItem] = field(default_factory=list)
    """Earlier captures that the rules of the project put into the trash (FR-SCH-06)."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "exit_code": self.exit_code,
            "message": self.message,
            "error_class": self.error_class,
            "job_id": self.job_id,
            "stopped_by_limit": self.stopped_by_limit,
            "capture": str(self.capture_dir) if self.capture_dir else None,
            "project_dir": str(self.project_dir) if self.project_dir else None,
            "manifest": self.manifest,
            "changes": self.changes,
            "trashed": [item.to_dict() for item in self.trashed],
            "plan": self.plan,
            "problems": [p.to_dict() for p in self.problems],
        }


def run_project(request: RunRequest) -> RunResult:
    """Run a project file and return the result; never raises for expected failures."""
    job = _Job(request)
    job_log = JobLog()  # FR-JOB-10: the events of the run go into the package
    pacer: HostPacer | None = None
    try:
        with request.events.tapped(job_log):
            # FR-NET-15: the turns of each host are shared with the other processes
            pacer = HostPacer(pacing_path(), warn=request.events.warning)
            try:
                result = _result_of(request, job, job_log, pacer)
            except StorageUnavailable as exc:
                # its catalog is gone with it: the lease of the job runs out by itself
                return _failed(request.events, exc, job.job_id)
            except MaruvanError as exc:
                result = _failed(request.events, exc, job.job_id)
                job.finish(
                    "failed",
                    result.exit_code,
                    result.message,
                    error={"class": exc.error_class, "message": str(exc)},
                )
                return result
            except KeyboardInterrupt:
                job.finish("cancelled", CANCELLED_EXIT, "stopped before the end")
                raise
            except BaseException as exc:
                job.finish(
                    "failed",
                    int(ExitCode.ERROR),
                    f"unexpected error: {type(exc).__name__}",
                    error={
                        "class": MaruvanError.error_class,
                        "type": type(exc).__name__,
                        "message": str(exc),
                    },
                )
                raise
            job.finish_result(result)
            if result.job_id is None:
                result.job_id = job.job_id
            result.changes = job.compare(result)
            result.trashed = job.thin_out(result)
            return result
    finally:
        job_log.close()
        if pacer is not None:
            pacer.close()
        job.close()


def _failed(events: Emitter, exc: MaruvanError, job_id: str | None) -> RunResult:
    """The result of a run that an expected error ended, with its events (FR-JOB-15)."""
    code = int(exc.exit_code)
    events.error(str(exc))
    events.finished(code, "failed", str(exc), error_class=exc.error_class)
    return RunResult(code, str(exc), job_id=job_id, error_class=exc.error_class)


def _result_of(request: RunRequest, job: _Job, job_log: JobLog, pacer: HostPacer) -> RunResult:
    """The run; whatever error a storage that went away caused is a StorageUnavailable, and a file
    that cannot be written is an expected error."""
    try:
        return asyncio.run(_run(request, job, job_log, pacer))
    except Exception as exc:
        problem = None if job.storage is None else job.storage.problem()
        if isinstance(problem, StorageUnavailable):
            raise problem from exc
        if isinstance(exc, WriteFailed):
            raise MaruvanError(str(exc)) from exc
        raise


class _Job:
    """The job of a registered run in the catalog (ADR-0032). A catalog that cannot be
    used is reported once as a warning; the run goes on without it."""

    def __init__(self, request: RunRequest) -> None:
        self.request = request
        self.catalog: Catalog | None = None
        self.recorder: JobRecorder | None = None
        self.root: Path | None = None
        self.storage: StorageWatch | None = None
        self.project_dir: Path | None = None
        self.compared = False
        self.rules = Rules()
        self.keep: KeepRules | None = None
        self._stop_listening: Callable[[], None] | None = None
        self._job_id_before = request.events.job_id

    @property
    def job_id(self) -> str | None:
        return None if self.recorder is None else self.recorder.job_id

    def start(self, root: Path, project_id: str, project_dir: Path, data: dict[str, Any]) -> None:
        self.root, self.project_dir, self.rules = root, project_dir, Rules.of(data)
        self.keep = KeepRules.of(data)
        self.storage = StorageWatch(root)
        try:
            self.catalog = Catalog.open(root)
            self.storage.problem()  # the catalog may be new
            # who sees the job finds its project: a first capture may take days
            record_run(self.catalog, root, project_dir, None, job_id=None)
            self.recorder = JobRecorder.start(
                self.catalog,
                project_id=project_id,
                project_name=str(data["name"]),
                collection=str(data.get("collection") or DEFAULT_COLLECTION),
                job_id=self.request.job_id,
                on_cancel=self.request.on_cancel,
                claimed_by=self.request.claimed_by,
            )
        except Exception as exc:  # the catalog never stops a capture (ADR-0032, item 5)
            if isinstance(exc, ConflictError) and self.request.claimed_by is not None:
                raise  # ...but the queue took its job back: cancelled, or another worker
            self._unavailable(exc)
            return
        self.request.events.job_id = self.recorder.job_id
        self._stop_listening = self.request.events.listen(self.recorder)
        if self.catalog.recovery_note is not None:
            self.request.events.warning(self.catalog.recovery_note)
        self.request.events.emit(
            "log", level="info", message=f"job {self.recorder.job_id} in {self.catalog.path}"
        )

    def finish(
        self,
        state: str,
        exit_code: int,
        message: str | None,
        capture_dir: Path | None = None,
        capture_id: str | None = None,
        error: dict[str, Any] | None = None,
    ) -> None:
        if self.recorder is None or self.catalog is None:
            return
        if self._stop_listening is not None:
            self._stop_listening()
        assert self.root is not None and self.project_dir is not None
        # first the capture, then the end of the job: who follows the job finds the capture
        try:
            record_run(
                self.catalog,
                self.root,
                self.project_dir,
                capture_dir,
                job_id=self.recorder.job_id,
            )
        except Exception as exc:
            self._unavailable(exc)
        self.recorder.finish(
            state, exit_code=exit_code, message=message, capture_id=capture_id, error=error
        )

    def finish_result(self, result: RunResult) -> None:
        manifest = result.manifest or {}
        if result.exit_code == 0:
            state = "completed"
        elif manifest.get("status") == "partial" and result.stopped_by_limit:
            state = "awaiting_input"  # FR-JOB-16: raise the limit and resume the job
        elif manifest.get("status") == "partial":
            state = "partial"
        else:
            state = "failed"
        message = result.message
        if state == "awaiting_input" and self.recorder is not None:
            limit = result.stopped_by_limit or {}
            message = (
                f"stopped at the limit {limit.get('option')}={limit.get('value')}: raise it "
                f"(limits or strategy.options) and run `maruvan jobs resume "
                f"{self.recorder.job_id}`, or the same command, to continue"
            )
        self.finish(
            state,
            result.exit_code,
            message,
            capture_dir=result.capture_dir,
            capture_id=manifest.get("capture_id"),
        )

    def compare(self, result: RunResult) -> dict[str, int] | None:
        """What changed against the captures before (ADR-0049). The capture and its job are
        finished, so nothing here can harm them: what fails now is done by the next run."""
        if self.catalog is None or result.manifest is None or result.capture_dir is None:
            return None
        assert self.root is not None and self.project_dir is not None
        said = False

        def say(event: dict[str, Any]) -> None:
            nonlocal said
            if not said and event["total"] - event["done"] > 1:
                said = True  # after an update of Maruvan, or when a capture was deleted
                count = event["total"] - event["done"]
                self.request.events.emit(
                    "log", level="info", message=f"comparing {count} captures of the project"
                )

        try:
            changes, _ = record_changes(
                self.catalog, self.root, self.project_dir, progress=say, judge=self._judge
            )
        except KeyboardInterrupt:
            self._not_compared("stopped")
            return None
        except Exception as exc:
            self._not_compared(str(exc))
            return None
        self.compared = True
        return changes.get(result.manifest["capture_id"]) if len(changes) > 1 else None

    def _judge(self, capture: str, before: str, counts: dict[str, int]) -> Found | None:
        """What of a capture the rules of the project tell the user (FR-SCH-04)."""
        assert self.root is not None and self.project_dir is not None
        found = (Storage(self.root), self.project_dir, before, capture, counts)
        try:
            return judge(self.rules, *found)
        except MaruvanError as exc:
            # the texts could not be compared; what changed is known, so all of it counts
            self.request.events.warning(f"{exc}; every change counts for the notification")
            return judge(replace(self.rules, text=None), *found)

    def thin_out(self, result: RunResult) -> list[TrashItem]:
        """Put the captures that the rules of the project do not keep into the trash (FR-SCH-06,
        ADR-0052). What fails now is done after the next capture."""
        if self.keep is None or not self.compared:
            return []  # what only an old capture has is known when all of them are compared
        assert self.catalog is not None and self.root is not None and self.project_dir is not None
        events, storage = self.request.events, Storage(self.root)
        moved: list[TrashItem] = []
        try:
            plan = plan_captures(self.catalog, storage, self.project_dir, self.keep)
            if plan.blocked is not None:
                events.warning(plan.blocked)
            if plan.goes:
                try:
                    moved = move_out(storage, self.project_dir, plan)
                    for message in (told(moved), expired_note(storage)):
                        if message is not None:
                            events.emit("log", level="info", message=message)
                finally:  # some may be away also when the last one could not be moved
                    sync_project(self.catalog, self.root, self.project_dir)
                    record_changes(self.catalog, self.root, self.project_dir)
        except KeyboardInterrupt:
            events.warning("stopped; the next run goes on with the rules of the project (keep)")
        except Exception as exc:
            events.warning(f"the rules of the project (keep) could not be followed: {exc}")
        return moved

    def _not_compared(self, reason: str) -> None:
        self.request.events.warning(
            f"the capture is finished, but was not compared with the ones before: {reason}; "
            "the next run compares it, or `maruvan reindex`"
        )

    def close(self) -> None:
        if self._stop_listening is not None:
            self._stop_listening()
        if self.recorder is not None:
            self.recorder.close()
        if self.catalog is not None:
            self.catalog.close()
        self.request.events.job_id = self._job_id_before

    def _unavailable(self, exc: BaseException) -> None:
        self.request.events.warning(
            f"the catalog cannot record this run as a job: {exc}; the capture goes on"
        )


def _enqueue(
    request: RunRequest, root: Path, project_id: str, project_dir: Path, data: dict[str, Any]
) -> RunResult:
    """Add the checked and registered project to the queue of ``maruvan worker``."""
    assert request.queue is not None
    with Catalog.open(root) as catalog:
        if catalog.recovery_note is not None:
            request.events.warning(catalog.recovery_note)
        job = enqueue(
            catalog,
            project_id=project_id,
            project_name=str(data["name"]),
            collection=str(data.get("collection") or DEFAULT_COLLECTION),
            options=request.queue,
            priority=request.priority,
            holder=request.queue_for,
        )
    runs = "this MCP server runs it" if request.queue_for else "`maruvan worker` runs it"
    message = f"queued as job {job['job_id']}; {runs}"
    return RunResult(int(ExitCode.OK), message, project_dir=project_dir, job_id=job["job_id"])


def _unverified_tls(network: Mapping[str, Any], storage_root: Path) -> str | None:
    """Why the project cannot be sure whom it talks to over TLS (FR-AUTH-11), if so."""
    if network.get("tls_verify") is False:
        return "network.tls_verify is false"
    bundle = network.get("ca_bundle")
    if bundle and not Path(str(bundle)).exists():
        raise UsageError(f"network.ca_bundle: there is no file {bundle}")
    if bundle and Path(str(bundle)).resolve().is_relative_to(storage_root.resolve()):
        return "network.ca_bundle is in the storage, where an imported capture could have put it"
    return None


async def _run(
    request: RunRequest,
    job: _Job,
    job_log: JobLog | None = None,
    pacer: HostPacer | None = None,
) -> RunResult:
    job_log = job_log or JobLog()
    pacer = pacer or HostPacer()
    if not request.register and request.output_dir is None:
        raise UsageError("--no-register needs --output DIR")
    if request.register:
        require_storage(request.storage_root or default_storage_root())  # FR-STO-14
    try:
        text = request.path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UsageError(f"cannot read {request.path}: {exc.strerror or exc}") from exc
    try:
        project = parse_project_text(text, source=str(request.path))
    except ProjectFileError as exc:
        return RunResult(int(ExitCode.INVALID), "invalid project file", problems=exc.problems)

    strategies = request.strategies
    if strategies is None:
        strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    problems = validate_project(project, strategies)
    resolved, env_problems = interpolate_env(project.data, request.env)
    problems += env_problems
    if any(p.severity == "error" for p in problems):
        return RunResult(int(ExitCode.INVALID), "invalid project file", problems=problems)
    # warnings do not stop the run, but they are never silent (FR-NET-03, FR-STR-05)
    warnings = [p.message for p in problems if p.severity == "warning"]
    for warning in warnings:
        request.events.warning(warning)

    strategy_section = resolved.get("strategy") or {}
    strategy_id = strategy_section.get("id")
    kept = None if strategy_id else _kept_strategy(request, project.data)
    if kept is not None and kept in strategies:
        # the captures of a project are made in one way: a strategy that a new version brings
        # must not stop a file that names none
        strategy_id = kept
        text, project, resolved = _with_strategy(request, text, project, kept)
    if not strategy_id:
        # FR-STR-03: detect and choose; the choice is written into the stored copy
        target_section = resolved["target"]
        if "url" not in target_section:
            raise UsageError(
                "a project with target.path needs strategy.id: local files are not detected; "
                "see `maruvan describe` for import strategies"
            )
        network_section = resolved.get("network") or {}
        detection = await detect(
            target_section["url"],
            strategies=strategies,
            # the project already turned the check off, with a warning above (FR-NET-03)
            tls_verify=network_section.get("tls_verify", True) is not False,
            # the proxy, User-Agent and rate of the capture (FR-DET-17)
            network=network_section,
        )
        choice = choose(
            detection,
            scope=target_section.get("scope"),
            resource_type=target_section.get("type"),
            policy=request.policy,
        )
        strategy_id = choice.strategy_id
        text, project, resolved = _with_strategy(request, text, project, strategy_id)
        request.events.emit("log", level="info", message=f"strategy chosen: {strategy_id}")
    cls = strategies.get(strategy_id)
    if cls is None:
        raise UsageError(f"strategy {strategy_id!r} is not installed (see `maruvan describe`)")
    options = cls.Options.model_validate(strategy_section.get("options") or {})
    # FR-JOB-16: the limits section of the project, for every strategy
    options = apply_limits(cls.Options, options, resolved.get("limits"), cls.id).options
    # FR-TOOL-07: without a required external tool the strategy does not start; the
    # message says how to install it, Maruvan never installs it by itself (FR-TOOL-03)
    unusable = unusable_tools(cls, registry=request.tools)
    if unusable and not request.dry_run:
        raise ToolMissing(
            f"strategy {strategy_id} needs: "
            + "; ".join(s.message for s in unusable)
            + "; check with `maruvan tools status`",
            tool=unusable[0].name,
        )
    strategy = cls()
    target = resolved["target"]
    source_dir = request.path.parent.resolve()  # folder of the project file
    attributes: dict[str, Any] = {}
    if "path" in target:
        # import strategies read a local file or folder (format 1.1); a relative path
        # belongs to the project folder, so the folder can move to another machine
        attributes["path"] = str(local_source(source_dir, str(target["path"])))
    candidate = ResourceCandidate(
        candidate_id=new_id("cnd"),
        resource_type=target.get("type") or next(iter(sorted(cls.resource_types)), "unknown"),
        scope=target.get("scope") or "file",
        canonical_url=str(target.get("url") or target["path"]),
        confidence=1.0,
        attributes=attributes,
    )
    network = resolved.get("network") or {}
    # a password written in the project file is a secret; ${VAR} from the environment is not
    raw_target = (project.data.get("target") or {}).get("url", "")
    raw_options = (project.data.get("strategy") or {}).get("options") or {}
    for value in [str(raw_target), *_strings(raw_options)]:
        if "://" in value and mask_url(value) != value and urlsplit(value).password:
            raise UsageError(
                f"a URL with a password is a secret and cannot be in a project: {mask_url(value)}"
            )
    refs = tuple(str(ref) for ref in resolved.get("credentials") or ())
    # FR-PLG-04: a strategy gets only the kinds of credentials it declares
    allowed = credential_kinds(cls)
    undeclared = sorted(
        ref
        for ref in refs
        if REF_RE.match(ref) and parse_ref(ref)[0] in KINDS and parse_ref(ref)[0] not in allowed
    )
    if undeclared:
        kinds = ", ".join(sorted({f"credentials:{parse_ref(r)[0]}" for r in undeclared}))
        raise UsageError(
            f"strategy {cls.id} does not declare {kinds} in its permissions, so it cannot use "
            f"{', '.join(undeclared)}: remove them from credentials or choose another strategy "
            "(FR-PLG-04)"
        )
    storage_root = request.storage_root or default_storage_root()
    credentials = Credentials(
        refs,
        CredentialStore(request.credentials_root),
        allowed,
        # FR-AUTH-11: a secret goes only where the user bound it, whatever the project says
        strategy=cls.id,
        target_host=urlsplit(str(target.get("url") or "")).hostname,
        target_scheme=urlsplit(str(target.get("url") or "")).scheme,
        unverified=_unverified_tls(network, storage_root),
        diverted=bool(network.get("proxy") or network.get("host_overrides")),
    )
    client_certs = credentials.client_certs()  # ADR-0021: each for its own hosts
    cert_bindings = [{"credential": c.ref, "hosts": c.hosts} for c in client_certs]
    cookie_logins = credentials.cookie_logins()  # ADR-0035: each for its own hosts
    login_bindings = [{"credential": c.ref, "hosts": c.hosts} for c in cookie_logins]
    if cookie_logins and credentials.target_scheme == "http":
        warning = (
            f"{credentials.target_host} is opened over http: cookies of the login that are not "
            "marked Secure go over the network unencrypted"
        )
        warnings.append(warning)
        request.events.warning(warning)
    # FR-REC-05: headers the project masks; sending one is like using credentials (ADR-0016)
    secret_headers = [str(name).lower() for name in network.get("mask_headers") or ()]
    sends_secret = any(str(name).lower() in secret_headers for name in network.get("headers") or {})
    masked_headers = headers_to_mask(
        mask_cookies=str(network.get("mask_cookies") or "auto"),
        credentials=bool(credentials.refs) or sends_secret,
        urls=[str(target.get("url") or ""), *_strings(options.model_dump(mode="json"))],
        extra=secret_headers,
    )
    user_agent = network.get("user_agent") or USER_AGENT
    verify: bool | str = network.get("ca_bundle") or network.get("tls_verify", True)
    timeouts = {**DEFAULT_TIMEOUTS, **(network.get("timeouts") or {})}
    headers = extra_headers(network)
    overrides = host_overrides(network)
    local = local_address(network)
    request.events.project = project.data["name"]
    limit = bandwidth.shared().check()  # a value that is no speed stops the run here
    if limit is None and (unreadable := bandwidth.shared().unreadable):
        request.events.warning(f"no {bandwidth.SETTING} limit holds: {unreadable}")

    def session() -> HttpSession:
        return HttpSession(
            user_agent=user_agent,
            events=request.events,
            proxy=network.get("proxy") or None,
            verify=verify,
            timeout=request_timeout(network),
            response_timeout=parse_duration(timeouts["response"]),
            headers=headers,
            host_overrides=overrides,
            local_address=local,
            client_certs=client_certs,
            cookie_logins=cookie_logins,
            retries=request.http_retries,
            backoff=request.http_backoff,
        )

    view = (
        cls.id,
        access_of(project.data),
        address_of(mask_url(candidate.canonical_url)),
    )
    if request.dry_run:
        stored = _stored_captures(request, project.data)
        mode, chain = _planned_mode(request, cls, stored, view)
        async with session() as http:
            ctx = JobContext(
                project.data.get("id") or "unregistered",
                "dry-run",
                http,
                request.events,
                network=network,
                project_dir=source_dir,
                credentials=credentials,
                pacer=pacer,
                captures_dir=stored,
                previous=Previous(None, None, *view, chain=chain),
            )
            plan = await strategy.estimate(ctx, candidate, options)
        # FR-JOB-09: the estimate against the free space of the disk the capture goes to
        place = request.output_dir or request.storage_root or default_storage_root()
        estimate = plan.get("estimate")
        disk = estimate_warning(
            disk_space(place), estimate.get("bytes") if isinstance(estimate, dict) else None
        )
        logins = [
            f"{login.ref}: the capture is made with a login and contains what its account sees, "
            "maybe personal data; cookies are masked in WARC"
            for login in cookie_logins
        ]
        extra = [*warnings, *logins, *(s.message for s in unusable), *([disk] if disk else [])]
        if extra:
            plan = {**plan, "warnings": [*plan.get("warnings", []), *extra]}
        return RunResult(
            int(ExitCode.OK),
            plan={
                "project": project.data["name"],
                "strategy": strategy_id,
                **mode,
                **_with_limits(_with_time_estimate(plan, network, limit), options),
            },
        )

    if request.register:
        storage = Storage(request.storage_root or default_storage_root())
        registered = storage.register(project.data, text, force=request.force, source=request.path)
        project_id, lock_dir, stored_text = registered.id, registered.directory, registered.text
        if request.queue is not None:
            return _enqueue(request, storage.root, project_id, registered.directory, project.data)
        job.start(storage.root, project_id, registered.directory, project.data)
        captures_dir = registered.directory / "captures"
        project_dir: Path | None = registered.directory
        request.events.emit(
            "log", level="info", message=f"project {project.data['name']}: {registered.directory}"
        )
        if "schedule" in project.data:
            # it goes on without a word from now on, so say it once more here (ADR-0050)
            timing = Schedule.read(project.data["schedule"]).timing
            paused = " is paused; `maruvan schedule resume` lets it go on"
            runs = "; `maruvan worker` and `maruvan serve` run it while they are running"
            what = paused if is_paused(registered.directory) else runs
            request.events.emit("log", level="info", message=f"schedule {timing}{what}")
        if job.keep is not None:
            message = f"keeps {job.keep.words()}; the other captures go to the trash afterwards"
            request.events.emit("log", level="info", message=message)
    else:
        assert request.output_dir is not None
        project_id = str(project.data.get("id") or new_id("prj"))
        lock_dir = captures_dir = request.output_dir
        stored_text = text
        project_dir = None
    # the copy in the package (FR-PRJ-08) and every tag file are free of URL secrets:
    # the project file may hold a link with a token, the stored options resolve ${VAR}
    # (FR-REC-02, FR-AUTH-04); the project in the storage keeps them for the next run
    package_text = mask_urls_in_text(stored_text)

    with Storage.lock(lock_dir):
        if request.register:
            require_storage(storage.root)  # a move may have started before the lock
        masked_options = mask_urls(options.model_dump(mode="json"))
        damaged = _damaged(job.catalog) if job.catalog is not None else set[str]()
        opened = _open_capture(
            captures_dir,
            cls,
            masked_options,
            _source_of(candidate),
            request,
            project_id,
            view,
            damaged,
        )
        package, capture_id, started_iso = opened.package, opened.capture_id, opened.started_at
        if not request.register:
            # each run makes a new id: the entities saved before the interruption have the first
            project_id = str(package.read_resume_state().get("project_id") or project_id)
        if request.register:
            package.earlier = SharedFiles.of_project(registered.directory)  # FR-STO-07
        job_log.open(package.path(JOB_LOG), package.root)
        package.register(JOB_LOG, "log", JOB_LOG_MIME)
        request.events.emit("log", level="info", message=f"capture {capture_id}: {package.root}")
        request.events.emit(
            "log",
            level="info",
            message=f"strategy {cls.id} {cls.version}: {mask_url(candidate.canonical_url)}",
        )
        if opened.chain:
            request.events.emit(
                "log",
                level="info",
                message="incremental capture: what did not change since "
                f"{opened.chain[0].capture_id} is not saved again",
            )
        request.events.state("running")
        for cert in client_certs:
            cert.update_info(last_used_at=utc_now())
        for login in cookie_logins:
            login.update_info(last_used_at=utc_now())
            request.events.emit(
                "log",
                level="info",
                message=f"{login.ref}: requests to {', '.join(login.hosts)} carry its cookies",
            )
        if limit is not None:
            request.events.emit(
                "log",
                level="info",
                message=f"all captures of this computer download at most {bandwidth.speed(limit)} "
                f"together: {bandwidth.SETTING} in the settings file, or {bandwidth.BANDWIDTH_ENV}",
            )
        async with session() as http:
            http.temp_dir = package.tmp
            guard = DiskGuard(package.root, request.events)  # FR-JOB-09
            http.disk_guard = guard
            ctx = JobContext(
                project_id,
                capture_id,
                http,
                request.events,
                package=package,
                network=network,
                warc_info={
                    "software": f"Maruvan/{__version__}",
                    "isPartOf": capture_id,
                    "description": str(project.data["title"]),
                    # WARC 1.1 warcinfo fields (D3); the host name of the machine is left out
                    **(
                        {"operator": str(project.data["operator"])}
                        if project.data.get("operator")
                        else {}
                    ),
                    "robots": str(network.get("robots_policy") or "pages"),
                    "http-header-user-agent": user_agent,
                    "maruvan-project": project_id,
                    "maruvan-strategy": f"{cls.id} {cls.version}",
                    # FR-STO-04: the options the strategy ran with, URL secrets masked
                    "maruvan-strategy-options": json.dumps(
                        masked_options, ensure_ascii=False, sort_keys=True
                    ),
                    # FR-REC-01: how payloads were requested and what the WARC holds
                    "maruvan-http": "HTTP/1.1, Accept-Encoding: identity; payloads as received",
                    **(
                        {
                            "maruvan-request-headers": "; ".join(
                                f"{name}: {MASK if name.lower() in masked_headers else value}"
                                for name, value in headers.items()
                            )
                        }
                        if headers
                        else {}
                    ),
                    # FR-NET-12: connections went to these addresses instead of DNS answers
                    **(
                        {
                            "maruvan-host-overrides": ", ".join(
                                f"{host}={ip}" for host, ip in sorted(overrides.items())
                            )
                        }
                        if overrides
                        else {}
                    ),
                    **(
                        {
                            "maruvan-client-certificates": "; ".join(
                                f"{b['credential']} ({', '.join(b['hosts'])})"
                                for b in cert_bindings
                            )
                        }
                        if cert_bindings
                        else {}
                    ),
                    **(
                        {
                            "maruvan-cookies": "; ".join(
                                f"{b['credential']} ({', '.join(b['hosts'])})"
                                for b in login_bindings
                            )
                        }
                        if login_bindings
                        else {}
                    ),
                },
                resume=opened.resume,
                masked_headers=masked_headers,
                project_dir=source_dir,
                credentials=credentials,
                captures_dir=captures_dir,
                previous=(
                    Previous(
                        storage.root,
                        registered.directory,
                        *view,
                        chain=opened.chain,
                    )
                    if request.register
                    else Previous(None, None, *view)
                ),
                pacer=pacer,
                disk_guard=guard,
            )
            cookies = "masked" if "set-cookie" in masked_headers else "recorded as they are"
            request.events.emit(
                "log", level="debug", message=f"WARC: cookies are {cookies} (ADR-0016)"
            )
            ended = _saved_output(package)
            try:
                await guard.wait(now=True)  # a capture does not start on a full disk
                if ended is not None:
                    # AC-04: the run before was killed while it closed the package
                    output = ended
                    request.events.emit(
                        "log",
                        level="info",
                        message="everything is saved already, only the package is to be closed",
                    )
                else:
                    output = await _run_with_progress(
                        request.events,
                        _while_there(strategy.run(ctx, candidate, options), package, ctx),
                    )
                if ctx.recorder is not None:
                    ctx.recorder.close()  # the end of a file may not fit on the disk either
            except BaseException as exc:
                if ctx.recorder is not None:
                    try:
                        ctx.recorder.close()
                    except WriteFailed:
                        pass  # the run failed already, and what ended it is told
                    except OSError:
                        if not _gone(package):
                            raise
                # an interruption, an unforeseen error, a block (a rate limit longer
                # than the strategy waits, exit code 7), a connection that broke off
                # (AC-11) or a server or a disk that went away (FR-STO-14) keeps
                # the partial capture of a resumable strategy: the next run continues it
                # (FR-JOB-06, FR-JOB-07). Other expected failures (MaruvanError) of a new
                # capture leave nothing worth continuing, unless the strategy says that
                # something is saved: a login that ended in the middle, a wiki that begins to
                # refuse everything. And no failure of this run says anything about what an
                # earlier one saved: when the source is gone, that may be the only copy. Only
                # a block with ``nothing_saved`` speaks for both
                keep = (
                    not isinstance(exc, MaruvanError)
                    or isinstance(exc, StorageUnavailable)
                    or not exc.nothing_saved
                    or (opened.resume and not isinstance(exc, Blocked))
                    or ctx.step_ended  # of a combined strategy: its data is there (ADR-0064)
                )
                if isinstance(exc, WriteFailed):
                    # a full disk leaves what came; when not even the first WARC file could
                    # be made, nothing was asked for
                    nothing = (
                        ctx.recorder is not None
                        and ctx.recorder.writes.failure is not None
                        and not ctx.recorder.files
                    )
                    keep = opened.resume or ctx.step_ended or not nothing
                # a capture that only is to be closed is continued for every strategy (AC-04)
                keep = keep and ("resumable" in cls.capabilities or ended is not None)
                discard = job.recorder is not None and job.recorder.stop_mode == "discard"
                if keep and discard:
                    # FR-JOB-14: `jobs cancel --discard` sends what was saved to the trash
                    job_log.close()
                    trashed = trash_capture(
                        Storage(request.storage_root or default_storage_root()),
                        package.root,
                        locked=True,
                    )
                    request.events.emit(
                        "log",
                        level="info",
                        message=(
                            f"partial capture moved to the trash as {trashed.id}; "
                            f"`maruvan trash restore {trashed.capture_id}` brings it back"
                        ),
                    )
                elif keep:
                    later = " later" if isinstance(exc, Blocked | Unreachable) else ""
                    request.events.emit(
                        "log",
                        level="info",
                        message=(
                            f"partial capture kept: {package.root}; run the same command "
                            f"again{later} to resume, or add --fresh to start over"
                        ),
                    )
                else:
                    job_log.close()
                    package.discard()
                raise
            # FR-TOOL-05: tools the job ran, besides those the strategy reported itself
            for item in ctx.software:
                if all(known.get("name") != item["name"] for known in output.software):
                    output.software.append(item)
            if ctx.recorder is not None:
                for warc_file in ctx.recorder.files:
                    package.register(
                        warc_file.relative_to(package.data).as_posix(), "warc", "application/warc"
                    )
            # HTTP requests of the session plus requests over other protocols (FTP commands)
            # that the strategy counts itself
            if ended is None:
                counted = int(output.stats.get("requests", 0))
                output.stats = {**output.stats, "requests": http.requests + counted}

        produces = produces_of(cls)
        if ended is None:
            _write_entities(package, output, produces)
            gone = ctx.previous.gone() if job.keep is not None else ()
            _write_checked(package, output, request.events, gone)
            _save_output(package, output)
        for old, new in package.settle_names():
            request.events.warning(
                f"data/{new}: the file was named {old!r}, and the manifest of a package cannot "
                "hold such a name"
            )
        if produces is not None:
            package.set_formats((f.pattern, f.schema) for f in produces.formats)
        manifest_holder: dict[str, Any] = {}

        def build_manifest(artifacts: list[Artifact]) -> dict[str, Any]:
            manifest = _manifest(
                capture_id=capture_id,
                project_id=project_id,
                data=project.data,
                stored_text=package_text,
                candidate=candidate,
                cls=cls,
                options=options.model_dump(mode="json"),
                started=started_iso,
                output=output,
                network=network,
                user_agent=user_agent,
                masked_headers=masked_headers,
                client_certificates=cert_bindings,
                cookie_logins=login_bindings,
                artifacts=artifacts,
            )
            manifest_holder["manifest"] = manifest
            return manifest

        job_log.close()  # before the bag manifests, which cover it
        final_dir = package.finalize(
            build_manifest=build_manifest,
            project_text=package_text,
            readme=mask_urls_in_text(_readme(project.data, capture_id, cls, started_iso)),
            bag_info=mask_urls(_bag_info(project.data, capture_id, project_id, output.status)),
        )
        if package.shared_files:
            files = "1 file" if package.shared_files == 1 else f"{package.shared_files} files"
            request.events.emit(
                "log",
                level="info",
                message=f"an earlier capture has {files} of this one too "
                f"({human_bytes(package.shared_bytes)}): no new space is taken for that",
            )

    exit_code = output.exit_code or (int(ExitCode.PARTIAL) if output.status == "partial" else 0)
    state = "completed" if exit_code == 0 else "partial" if output.status == "partial" else "failed"
    stopped_by = (output.coverage or {}).get("stopped_by")
    reached: dict[str, Any] | None = None
    if output.status == "partial" and stopped_by in STOP_LIMITS:
        limit_value = options.model_dump(mode="json").get(str(stopped_by))
        reached = {"option": stopped_by, "value": limit_value}
        request.events.emit(
            "log",
            level="info",
            message=(
                f"the capture stopped at the limit {stopped_by}={limit_value}: raise it in the "
                "limits section or strategy.options and run again to continue"
            ),
        )
        request.events.state("awaiting_input")
    elif request.register:
        _forget_dropped(request.events, registered.directory, str(target.get("path") or ""))
    request.events.finished(exit_code, state, output.message)
    return RunResult(
        exit_code,
        output.message,
        final_dir,
        manifest_holder.get("manifest"),
        project_dir,
        stopped_by_limit=reached,
    )


async def _run_with_progress(events: Emitter, run: Awaitable[RunOutput]) -> RunOutput:
    """The run of a strategy, with its progress repeated while it says nothing (FR-STR-17)."""
    keeper = ProgressKeeper(events)
    with events.tapped(keeper):
        ticking = asyncio.create_task(keeper.run())
        try:
            return await run
        finally:
            ticking.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await ticking


STORAGE_CHECK = 0.25
"""Seconds between looks at the folder of a running capture (FR-STO-14)."""


async def _while_there(
    run: Awaitable[RunOutput], package: PackageWriter, ctx: JobContext
) -> RunOutput:
    """The run of a strategy, stopped as by Ctrl+C when the folder of its package is gone, or
    when a file of the capture could not be written and the strategy goes on without it.

    An error raised inside the strategy would not do: many go on after an error of one page,
    and would mark the rest of the site as failed. The databases of a strategy map a file of
    the disk into memory, and the system may kill the process that touches it afterwards
    (SIGBUS): the reason is told first, and the capture is as safe as after ``kill -9``."""
    task = asyncio.ensure_future(run)
    try:
        while not (await asyncio.wait({task}, timeout=STORAGE_CHECK))[0]:
            if _gone(package):
                ctx.events.warning(f"the folder of the capture is gone: {package.root}; stopping")
                raise StorageUnavailable(
                    f"the folder of the capture is gone: {package.root}; connect its disk and "
                    "run the same command again to go on"
                )
            if ctx.write_failure is not None:
                raise ctx.write_failure
        if ctx.write_failure is not None:
            # it may have ended with success, or with another error that came of this one
            if not task.cancelled():
                task.exception()
            raise ctx.write_failure
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
            if not task.cancelled():
                task.exception()  # what the cleanup ran into does not matter any more


def _gone(package: PackageWriter) -> bool:
    # the folder alone may have been made again by the run itself
    return not os.path.exists(package.root / RESUME_FILE)


def _with_strategy(
    request: RunRequest, text: str, project: ProjectFile, strategy_id: str
) -> tuple[str, ProjectFile, dict[str, Any]]:
    """The project with the strategy that was chosen for it, for the stored copy (FR-STR-03)."""
    if "strategy" not in project.data:
        text = text.rstrip("\n") + f"\nstrategy:\n  id: {strategy_id}\n"
        project = parse_project_text(text, source=str(request.path))
    resolved, _ = interpolate_env(project.data, request.env)
    return text, project, resolved


def _kept_strategy(request: RunRequest, data: Mapping[str, Any]) -> str | None:
    """The strategy that a run before this one chose for the same address and wrote into the
    stored copy of the project."""
    if not request.register:
        return None
    storage = Storage(request.storage_root or default_storage_root())
    collection = str(data.get("collection") or DEFAULT_COLLECTION)
    path = storage.project_dir(collection, str(data["name"])) / "project.yaml"
    try:
        stored = parse_project_text(path.read_text(encoding="utf-8"), source=str(path)).data
    except (OSError, ValueError, ProjectFileError):
        return None  # no project yet, or a damaged copy: the registration tells
    if stored.get("target") != data.get("target"):
        return None
    chosen = stored.get("strategy")
    return str(chosen["id"]) if isinstance(chosen, dict) and chosen.get("id") else None


def _stored_captures(request: RunRequest, data: Mapping[str, Any]) -> Path | None:
    """The captures the project already has: a dry run reads them without registering
    the project, to say which capture the run would continue (FR-JOB-08)."""
    if not request.register:
        return request.output_dir
    storage = Storage(request.storage_root or default_storage_root())
    collection = str(data.get("collection") or DEFAULT_COLLECTION)
    folder = storage.project_dir(collection, str(data["name"])) / "captures"
    return folder if folder.is_dir() else None


def _damaged(catalog: Catalog) -> set[str]:
    """The captures that an integrity check found to be damaged, by their ids."""
    try:
        return {name for name, check in last_checks(catalog).items() if not check["valid"]}
    except (MaruvanError, SQLAlchemyError):
        return set()  # a catalog never stops a capture (ADR-0032, item 5)


def _base(
    request: RunRequest,
    cls: type[Strategy],
    captures_dir: Path | None,
    view: tuple[str, str, str],
    damaged: Collection[str],
) -> Base:
    """What a new incremental capture goes on from, or why it has to be full."""
    if not request.register:
        return Base(reason="only a project in the storage has captures to go on from")
    if not saves_changes_only(cls):
        own = "incremental" in cls.capabilities
        return Base(
            reason=f"{cls.id} decides by its own option `incremental`"
            if own
            else f"{cls.id} saves everything in every capture"
        )
    if captures_dir is None:
        return Base(first=True)
    return base_of(captures_dir, view, damaged)


def _planned_mode(
    request: RunRequest,
    cls: type[Strategy],
    captures_dir: Path | None,
    view: tuple[str, str, str],
) -> tuple[dict[str, Any], tuple[Linked, ...]]:
    """What a dry run says of a run that was asked to be incremental, and the captures that it
    would go on from."""
    if request.mode != INCREMENTAL:
        return {}, ()
    damaged: set[str] = set()
    try:
        catalog = Catalog.open_existing(request.storage_root or default_storage_root())
        if catalog is not None:
            with catalog:
                damaged = _damaged(catalog)
    except MaruvanError:
        pass
    base = _base(request, cls, captures_dir, view, damaged)
    if not base.chain:
        reason = base.reason or "the project has no capture yet"
        return {"mode": FULL, "parent_capture_id": None, "mode_note": reason}, ()
    parent = base.chain[0].capture_id
    plan = {
        "mode": INCREMENTAL,
        "parent_capture_id": parent,
        "mode_note": f"the estimate counts everything; what did not change since {parent} is "
        "not downloaded again",
    }
    return plan, base.chain


@dataclass(frozen=True)
class _Opened:
    """The package of a run."""

    package: PackageWriter
    capture_id: str
    started_at: str
    resume: bool
    chain: tuple[Linked, ...]
    """Of an incremental capture: those that it goes on from."""


def _open_capture(
    captures_dir: Path,
    cls: type[Strategy],
    options: dict[str, Any],
    source: dict[str, str],
    request: RunRequest,
    project_id: str,
    view: tuple[str, str, str],
    damaged: Collection[str],
) -> _Opened:
    """Resume the latest interrupted capture of this strategy and source, or start a new one.

    A capture that has everything and only was not closed is finished whatever the strategy
    can do: it does not run again.

    :class:`ConflictError` when only the credentials are others. Nobody but the user knows
    whether a new label is the same account, and a capture of days that was set aside cannot
    go on, so nothing changes until the user has decided."""
    access = view[1]
    partials = sorted(captures_dir.glob("*.partial")) if captures_dir.exists() else []
    clear_leftovers(captures_dir)
    # FR-JOB-17: the options a strategy declares adjustable may differ, the others may not
    continues = "resumable" in cls.capabilities
    adjustable = adjustable_options_of(cls) if continues else frozenset()
    checks = continues and checks_source(cls)
    for partial in reversed(partials):
        state = read_resume_state(partial)
        stored: dict[str, Any] = state.get("options") or {}
        # a capture that an earlier version began does not say what its source is. It goes on, as
        # it did there: a crawl of days is not given up for an address that hardly ever changes
        begun_with: dict[str, str] | None = state.get("target")
        moved = begun_with is not None and begun_with["sha256"] != source["sha256"]
        resumable = (
            (continues or OUTPUT in state)
            and state.get("strategy") == cls.id
            and "options" in state
            and _fixed(stored, adjustable) == _fixed(options, adjustable)
            and (checks or not moved)
        )
        # as with the address: an earlier version did not note the credentials
        begun_as: str | None = state.get("access")
        begun = Base()
        if state.get("mode") == INCREMENTAL and OUTPUT not in state:
            # it goes on in its own mode, for what it left out is in the captures before
            parent = parent_folder(captures_dir, str(state.get("parent_capture_id")))
            begun = (
                whole_chain(parent, damaged)
                if parent is not None
                else Base(reason=f"the capture {state.get('parent_capture_id')} is not here")
            )
            resumable = resumable and bool(begun.chain) and request.mode != FULL
        if resumable and not request.fresh:
            if begun_as is not None and begun_as != access:
                raise ConflictError(_other_access(state["capture_id"], begun_as, access))
            request.events.emit(
                "log", level="info", message=f"resuming interrupted capture {state['capture_id']}"
            )
            package = PackageWriter.reopen(partial)
            changed = sorted(name for name in adjustable if stored.get(name) != options.get(name))
            if changed:
                shown = ", ".join(
                    f"{name} {json.dumps(stored.get(name))} -> {json.dumps(options.get(name))}"
                    for name in changed
                )
                request.events.emit(
                    "log",
                    level="info",
                    message=f"options changed since the capture was interrupted: {shown}",
                )
            if begun_with is None:
                request.events.emit(
                    "log",
                    level="info",
                    message="an earlier version began this capture and did not note its address; "
                    f"it goes on as one of {source['address']}",
                )
            elif moved:
                request.events.emit(
                    "log",
                    level="info",
                    message="the address changed since the capture was interrupted: "
                    f"{begun_with['address']} -> {source['address']}",
                )
            if begun_as is None:
                request.events.emit(
                    "log",
                    level="info",
                    message="an earlier version began this capture and did not note its "
                    f"credentials; it goes on with {_named(access)}",
                )
            if changed or moved:
                # what the run before ended with was made under the options before: a crawl
                # that stopped at its limit goes on under a higher one. And a strategy that
                # checks its source has to see the new address
                state.pop(OUTPUT, None)
            if changed or begun_with != source or begun_as != access:
                package.write_resume_state(
                    {**state, "options": options, "target": source, "access": access}
                )
            return _Opened(package, state["capture_id"], state["started_at"], True, begun.chain)
        abandoned = partial.with_name(partial.name.removesuffix(".partial") + ".abandoned")
        partial.rename(abandoned)
        reason = begun.reason
        if begun_with is not None and moved and not checks:
            reason = _moved(begun_with["address"], source["address"])
        why = f" ({reason})" if reason and not request.fresh else ""
        request.events.warning(
            f"interrupted capture kept as {abandoned.name}{why}; starting a new one"
        )
    base = Base()
    if request.mode == INCREMENTAL:
        base = _base(request, cls, captures_dir, view, damaged)
        if base.reason is not None:
            request.events.warning(f"a full capture instead of an incremental one: {base.reason}")
        elif base.first:
            request.events.emit(
                "log", level="info", message="the first capture of a project is a full one"
            )
    capture_id = new_id("cap")
    started = dt.datetime.now(dt.UTC)
    started_iso = utc_now()
    package = PackageWriter(captures_dir / f"{started.strftime('%Y%m%dT%H%M%SZ')}-{capture_id}")
    package.write_resume_state(
        {
            "capture_id": capture_id,
            "project_id": project_id,
            "started_at": started_iso,
            "strategy": cls.id,
            "strategy_version": cls.version,
            "options": options,
            "target": source,
            "access": access,
            "mode": INCREMENTAL if base.chain else FULL,
            "parent_capture_id": base.chain[0].capture_id if base.chain else None,
            NAMES_CHECKED: True,
        }
    )
    return _Opened(package, capture_id, started_iso, False, base.chain)


OUTPUT = "output"
"""In ``maruvan-resume.json``: what the strategy ended with, once everything it saved is in
the package. From here on only checksums and tag files are left (AC-04)."""


def _save_output(package: PackageWriter, output: RunOutput) -> None:
    """Note that the strategy is done. The checksums of a large capture take minutes: a run
    that is killed meanwhile must not ask the source again."""
    ended = {
        field.name: getattr(output, field.name)
        for field in fields(output)
        if field.name not in ("entities", "checked")  # in the package already
    }
    package.write_resume_state({**package.read_resume_state(), OUTPUT: mask_urls(ended)})


def _saved_output(package: PackageWriter) -> RunOutput | None:
    ended = package.read_resume_state().get(OUTPUT)
    return None if ended is None else RunOutput(**ended)


def _source_of(candidate: ResourceCandidate) -> dict[str, str]:
    """What a capture is of, for ``maruvan-resume.json`` (FR-JOB-06): the address to show, with
    its secrets masked, and a digest to compare. Two invite links differ only in what is
    masked, and the place of a local file has the name of the user in it."""
    path = candidate.attributes.get("path")
    whole = str(path) if path is not None else _one_spelling(candidate.canonical_url)
    return {
        "address": mask_url(candidate.canonical_url),
        "sha256": hashlib.sha256(whole.encode("utf-8", "surrogatepass")).hexdigest(),
    }


def _one_spelling(url: str) -> str:
    """The same text for all ways to write an address. Only what never leads to another source is
    made alike: a slash at the end stays, because it makes another prefix in S3. The password is
    left out: it opens the same source, and could be guessed from the digest."""
    parts = urlsplit(url.strip())
    netloc = ascii_host(parts.hostname or "")
    if parts.username:
        netloc = f"{parts.username}@{netloc}"
    port = parts.netloc.rpartition(":")[2]
    if port.isdigit() and int(port) != DEFAULT_PORTS.get(parts.scheme):
        netloc += f":{port}"
    path, query = (quote(part, safe=_KEPT) for part in (parts.path or "/", parts.query))
    return urlunsplit((parts.scheme, netloc, path, query, route_of(url)))


_KEPT = "%/?:@!$&'()*+,;=~[]"
"""What :func:`_one_spelling` leaves as it is: an escape is not read, it may not be UTF-8."""


def _moved(begun: str, now: str) -> str:
    """Why a capture does not go on under another address."""
    if begun == now:  # what differs is not shown
        what = "has another key or token" if "://" in now else "leads to another place"
        return f"its address {what} now"
    return f"its address was {begun} and is {now} now"


def _other_access(capture_id: str, begun: str, now: str) -> str:
    """Why a capture does not go on with other credentials, and what the user can do."""
    back = (
        f"put {_named(begun)} back into the project (a new login of the same account can have "
        "the same label)"
        if begun
        else f"take {_named(now)} out of the project"
    )
    return (
        f"the interrupted capture {capture_id} was begun with {_named(begun)}, and the project "
        f"has {_named(now)} now: another account may see something else, so it does not go on. "
        f"To continue it, {back}; to keep it as .abandoned and start a new one, use --fresh"
    )


def _named(access: str) -> str:
    """The credentials that :func:`~maruvan_core.history.access_of` gives, for a message."""
    return ", ".join(access.split()) or "no credentials"


def _fixed(options: Mapping[str, Any], adjustable: frozenset[str]) -> dict[str, Any]:
    """The options that an interrupted capture and the run that resumes it must share."""
    return {name: value for name, value in options.items() if name not in adjustable}


def _write_entities(
    package: PackageWriter, output: RunOutput, produces: Produces | None = None
) -> None:
    target = package.path("normalized/entities.jsonl.gz")
    count = 0
    with gzip.open(target, "wt", encoding="utf-8") as fh:
        for entity in output.entities:  # may be a generator: written as it yields
            fh.write(json.dumps(entity, ensure_ascii=False) + "\n")
            count += 1
    if not count:
        target.unlink()
        if not any(target.parent.iterdir()):
            target.parent.rmdir()
        return
    package.register(
        "normalized/entities.jsonl.gz",
        "normalized",
        "application/gzip",
        schema=maruvan_schemas.load("entity")["$id"],
        extra_schema=produces.extra_schema if produces is not None else None,
    )


def _write_checked(
    package: PackageWriter,
    output: RunOutput,
    events: Emitter,
    gone: Iterable[Mapping[str, Any]] = (),
) -> None:
    """What the run checked and did not save (FR-VER-04), and the areas it checked. ``gone`` has
    what it takes over from earlier captures, which may not stay (ADR-0052).

    A strategy that says something wrong here must not cost the capture, and must not make
    anything look deleted: the areas are left out then, and nothing follows from them."""
    if output.checked is None and "checked" not in output.coverage:
        return
    names_all = output.coverage.get("checked", ()) is not None
    target = package.path(CHECKED)
    count, same, problem = write_checked(target, _with_gone(output.checked or (), gone, events))
    if same:
        output.stats = {**output.stats, "unchanged": same}
    if count:
        schema = maruvan_schemas.load("checked")["$id"]
        package.register(CHECKED, "normalized", "application/gzip", schema=schema)
    else:
        target.unlink()
        if not any(target.parent.iterdir()):
            target.parent.rmdir()
    try:
        areas = list(output.coverage.get("checked") or [])
        for area in areas:
            read_area(area)
    except (TypeError, ValueError) as exc:
        problem = problem or str(exc)
    output.coverage = {name: one for name, one in output.coverage.items() if name != "checked"}
    if problem is None and names_all:
        output.coverage["checked"] = areas
    elif problem is not None:
        events.warning(
            f"the strategy gave a wrong account of what it checked, so this capture shows no "
            f"deletions: {problem}"
        )


def _with_gone(
    checked: Iterable[Mapping[str, Any]], gone: Iterable[Mapping[str, Any]], events: Emitter
) -> Iterator[Mapping[str, Any]]:
    """The lines of a strategy, then those of what is gone, as far as the history can be read:
    without them the capture that found these objects gone stays."""
    yield from checked
    try:
        yield from gone
    except HistoryUnavailable as exc:
        events.warning(f"what earlier captures found gone is not in this one: {exc}")


def _manifest(
    *,
    capture_id: str,
    project_id: str,
    data: dict[str, Any],
    stored_text: str,
    candidate: ResourceCandidate,
    cls: type[Strategy],
    options: dict[str, Any],
    started: str,
    output: RunOutput,
    network: dict[str, Any],
    user_agent: str,
    masked_headers: frozenset[str],
    client_certificates: list[dict[str, Any]],
    cookie_logins: list[dict[str, Any]],
    artifacts: list[Artifact],
) -> dict[str, Any]:
    # with a parent it may be either: a crawl that goes on from a partial capture has it all
    mode = output.mode or ("full" if output.parent_capture_id is None else None)
    manifest: dict[str, Any] = {
        "maruvan_manifest_version": MANIFEST_VERSION,
        "capture_id": capture_id,
        "project": {
            "id": project_id,
            "name": data["name"],
            "title": data["title"],
            "collection": data.get("collection") or DEFAULT_COLLECTION,
            "file": "project.yaml",
            "file_sha256": hashlib.sha256(stored_text.encode("utf-8")).hexdigest(),
            **(
                {"input_url": data["target"]["url"]}
                if "url" in data["target"]
                else {"input_path": data["target"]["path"]}
            ),
            "canonical_url": candidate.canonical_url,
            "resource_type": candidate.resource_type,
            "scope": candidate.scope,
        },
        "strategy": {"id": cls.id, "version": cls.version, "options": options},
        "software": _software() + output.software,
        "started_at": started,
        "finished_at": utc_now(),
        "status": output.status,
        "parent_capture_id": output.parent_capture_id,
        **({"mode": mode} if mode is not None else {}),
        "stats": output.stats,
        "coverage": output.coverage,
        "environment": {
            "os": platform.platform(),
            "proxy": "configured" if network.get("proxy") else "none",
            "user_agent": user_agent,
            "robots_policy": output.robots_policy or "n/a",
            "tls_verify": network.get("tls_verify", True) is not False,
            "masked_headers": sorted(masked_headers),
            **(
                {"host_overrides": dict(sorted(network["host_overrides"].items()))}
                if network.get("host_overrides")
                else {}
            ),
            # which certificate went to which hosts; never its subject: a person (ADR-0021)
            **({"client_certificates": client_certificates} if client_certificates else {}),
            **({"cookies": cookie_logins} if cookie_logins else {}),  # and which login (ADR-0035)
            **output.environment,
        },
        "artifacts": [artifact.to_dict() for artifact in artifacts],
        "notes": "",
        "signatures": [],
    }
    if data.get("operator"):
        manifest["operator"] = {"label": data["operator"]}
    # input and resolved URLs, options and coverage of strategies (FR-REC-02, FR-AUTH-04)
    masked: dict[str, Any] = mask_urls(manifest)
    return masked


def local_source(project_dir: Path, value: str) -> Path:
    """The file or folder of ``target.path``: relative to the project folder, ``~`` expanded."""
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = project_dir / path
    path = path.resolve()
    if not path.exists():
        name = dropped_name(value)
        if name is not None:
            what = f"{name}, which was" if name else "what was"
            raise Unavailable(
                f"{what} dropped on the page is not here any more: a finished capture has all of "
                "it. To import it once more, drop it again or use `maruvan import`"
            )
        raise Unavailable(f"target.path {value!r} not found ({path})")
    return path


def _forget_dropped(events: Emitter, project_dir: Path, value: str) -> None:
    """Free the space of a file that was dropped on the page (ADR-0073): the capture has it."""
    try:
        if forget_dropped(project_dir, value):
            events.emit("log", level="info", message="the copy of the dropped file is deleted")
    except OSError as exc:
        events.warning(
            f"the copy of the dropped file stays in {project_dir / DROPPED}: {exc.strerror or exc}"
        )


# counts of a plan that each take at least one request, most precise first
_REQUEST_COUNTS = ("requests", "pages", "files")
CAPTURE_LIMITS = (
    "max_pages",
    "max_files",
    "max_messages",
    "max_entries",
    "max_bytes",
    "max_total_bytes",
    "max_duration",
    "max_file_bytes",
    "max_media_bytes",
)
"""Options that cap the size of a capture, in the order a dry run lists them. Scope
settings such as ``max_depth`` and retry settings are not limits of the size."""
STOP_LIMITS = frozenset(CAPTURE_LIMITS) - {"max_file_bytes", "max_media_bytes"}
"""Limits that end a capture as ``partial``; the others skip or cut single files."""


def capture_limits(options: BaseModel) -> dict[str, Any]:
    """The size limits a capture runs with: options of :data:`CAPTURE_LIMITS` that are set."""
    values = options.model_dump(mode="json")
    return {key: values[key] for key in CAPTURE_LIMITS if values.get(key) is not None}


def _with_limits(plan: dict[str, Any], options: BaseModel) -> dict[str, Any]:
    """Add ``limits`` to a dry run: a crawl stopped by one is not continued (FR-JOB-08)."""
    own = plan.get("limits")
    limits = {**capture_limits(options), **(own if isinstance(own, dict) else {})}
    return {**plan, "limits": limits}


def _with_time_estimate(
    plan: dict[str, Any], network: Mapping[str, Any], limit: int | None = None
) -> dict[str, Any]:
    """Add ``estimate.seconds`` when the strategy gave none (FR-CLI-04).

    It is a lower bound: the requests at ``per_host_rps``, or the bytes at the ``limit`` of the
    user (FR-NET-07) when they take longer. ``None`` when the plan counts neither requests,
    pages nor files, and has no size under a limit.
    """
    estimate = plan.get("estimate")
    if not isinstance(estimate, dict) or "seconds" in estimate:
        return plan
    count = next(
        (
            estimate[key]
            for key in _REQUEST_COUNTS
            if isinstance(estimate.get(key), int) and not isinstance(estimate[key], bool)
        ),
        None,
    )
    rps = per_host_rps(network)
    seconds = None if count is None else math.ceil(count / rps)
    size = estimate.get("bytes")
    if limit is not None and isinstance(size, int) and not isinstance(size, bool):
        seconds = max(seconds or 0, math.ceil(size / limit))
    return {**plan, "estimate": {**estimate, "seconds": seconds}}


def _strings(value: Any) -> list[str]:
    """All strings in a JSON-like value: URLs among strategy options."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for item in value.values() for s in _strings(item)]
    if isinstance(value, list):
        return [s for item in value for s in _strings(item)]
    return []


def _software() -> list[dict[str, str]]:
    items = [
        {"name": "maruvan", "version": __version__},
        {"name": "python", "version": platform.python_version()},
    ]
    for dist in ("maruvan-strategies", "httpx", "warcio"):
        try:
            items.append({"name": dist, "version": version(dist)})
        except PackageNotFoundError:
            continue
    return items


def _bag_info(
    data: dict[str, Any], capture_id: str, project_id: str, status: str
) -> dict[str, str]:
    info = {
        "External-Identifier": capture_id,
        "External-Description": str(data["title"]),
        "Maruvan-Project-ID": project_id,
        "Maruvan-Status": status,
    }
    if data.get("operator"):
        info["Source-Organization"] = str(data["operator"])
    return info


def _readme(data: dict[str, Any], capture_id: str, cls: type[Strategy], started: str) -> str:
    return (
        f"{data['title']}\n\n"
        f"{str(data['description']).strip()}\n\n"
        f"Source: {data['target'].get('url') or data['target'].get('path')}\n"
        f"Capture: {capture_id}, started {started}\n"
        f"Strategy: {cls.id} {cls.version}\n\n"
        "This is a BagIt bag created by Maruvan. Saved data is in data/:\n"
        "  data/files/       downloaded files as they were served\n"
        "  data/api/, data/web/  WARC files with the HTTP exchanges\n"
        "  data/normalized/  normalized entities (JSON Lines, gzip)\n"
        "maruvan.json describes the provenance; project.yaml is the project file used.\n"
        "manifest-sha256.txt lists checksums of all payload files.\n"
    )
