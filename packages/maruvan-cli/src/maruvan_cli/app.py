"""Entry point of the ``maruvan`` command.

The CLI is a thin interface over ``maruvan_core`` (ADR-0010). Every command supports
``--json`` and uses the shared exit codes (FR-CLI-01, ``maruvan_core.exitcodes``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import platform
import re
import shlex
import signal
import sys
import threading
import time
import traceback
import webbrowser
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

import typer

from maruvan_core import PROJECT_FORMATS, __version__, secretstore
from maruvan_core.annotations import export_annotations, find_target, target_filter
from maruvan_core.batch import (
    BatchEstimate,
    aggregate_exit_code,
    collect_project_files,
    confirmation_reason,
    estimate_batch,
    resolve_run_target,
)
from maruvan_core.catalog import STATES as JOB_STATES
from maruvan_core.catalog import (
    Catalog,
    add_annotation,
    change_annotation,
    damaged_captures,
    delete_annotations,
    events_after,
    forget_project,
    get_annotation,
    get_job,
    list_annotations,
    list_jobs,
    move_targets,
    page_notifications,
    read_notifications,
    rebuild,
    rebuild_changes,
    record_changes,
    rename_project_jobs,
    request_cancel,
    request_pause,
    request_resume,
    sync_project,
)
from maruvan_core.catalog.schedules import progress_of
from maruvan_core.chain import INCREMENTAL, chain_of, chain_warning
from maruvan_core.cite import (
    CITE_FORMATS,
    as_bibtex,
    as_csl,
    as_text,
    citation,
    cite_collection,
    render,
)
from maruvan_core.compare import DEFAULT_LIMIT as DIFF_LIMIT
from maruvan_core.compare import compare_captures
from maruvan_core.crawlstate import find_crawl, read_queue
from maruvan_core.credentials import (
    APP_PASSWORD,
    BROWSER_PROFILE,
    CLIENT_CERT,
    COOKIES,
    KINDS,
    SECRET_KINDS,
    TELEGRAM,
    CookieImport,
    CredentialStore,
    SecretBinding,
    TelegramSession,
    check_name,
    parse_ref,
)
from maruvan_core.describe import describe as build_describe
from maruvan_core.describe import tools_info
from maruvan_core.detect import (
    AVAILABILITY_HINTS,
    CONNECTION_LOST_HINT,
    DETECT_CONCURRENCY,
    DETECT_PER_HOST,
    PROXY_FAILED_HINT,
    PROXY_HINT,
    TLS_VERIFY_HINT,
    detect_many_sync,
    detect_sync,
)
from maruvan_core.drafts import (
    POLICIES,
    PROXY_PASSWORD_NOTE,
    Asker,
    Policy,
    choose,
    draft_project,
    draft_projects,
    parse_set_options,
    project_proxy,
)
from maruvan_core.errors import ConflictError, MaruvanError, Unavailable, UsageError
from maruvan_core.events import Emitter, json_lines_sink, utc_now
from maruvan_core.exitcodes import ExitCode, combine
from maruvan_core.export import (
    EXPORT_FORMATS,
    capture_summary,
    check_format,
    default_output,
    export_capture,
    export_warnings,
    find_capture,
    find_project,
    list_captures,
    output_size,
)
from maruvan_core.history import CHANGES as HISTORY_CHANGES
from maruvan_core.history import forget_history
from maruvan_core.integrity import (
    MAX_AGE_DAYS,
    DueCheck,
    add_integrity,
    check_due,
    check_now,
    damage_note,
)
from maruvan_core.keep import (
    ALL,
    BY_RULES,
    KeepRules,
    Kept,
    change_keep,
    expired_note,
    move_out,
    plan_captures,
    stored_keep,
)
from maruvan_core.keep import Plan as KeepPlan
from maruvan_core.languages import locale_language
from maruvan_core.linklists import read_links
from maruvan_core.location import (
    first_use,
    is_storage,
    require_storage,
    same,
    storage_status,
    use_storage,
)
from maruvan_core.netconfig import check_proxy
from maruvan_core.normalize import NormalizeResult, normalize_capture
from maruvan_core.notify import change_rules, stored_rules
from maruvan_core.package_import import find_packages, import_package, newest_first
from maruvan_core.plugin_api import (
    OLDEST_PLUGIN_API,
    PLUGIN_API_VERSION,
    Strategy,
    credential_kinds,
)
from maruvan_core.project import (
    Problem,
    ProjectFileError,
    load_project,
    parse_project_text,
    validate_project,
)
from maruvan_core.query import clean, entity_kinds
from maruvan_core.registry import discover_normalizers, discover_strategies, plugin_report
from maruvan_core.relocate import move_storage, plan_move
from maruvan_core.rename import rename_project
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.schedule import FULL_AFTER
from maruvan_core.scheduler import (
    Scheduler,
    about,
    change_schedule,
    go_on,
    overview,
    read_schedule,
    resume,
    switch,
)
from maruvan_core.search import DEFAULT_LIMIT as SEARCH_LIMIT
from maruvan_core.search import MAX_LIMIT as SEARCH_MAX_LIMIT
from maruvan_core.search import SORTS as SEARCH_SORTS
from maruvan_core.search import Sort as SearchSort
from maruvan_core.search import cursor_offset
from maruvan_core.search import reindex as reindex_storage
from maruvan_core.search import search as search_entities
from maruvan_core.storage import Storage, builtin_storage_root, default_storage_root, read_id
from maruvan_core.templates import (
    InvalidTemplate,
    Template,
    all_templates,
    find_template,
    from_project,
    save_template,
    templates_dir,
)
from maruvan_core.timeline import (
    OBJECT_STATES,
    object_history,
    project_state,
    project_timeline,
)
from maruvan_core.toolinstall import (
    InstallPlan,
    install,
    managed_installs,
    not_installable,
    plan_install,
)
from maruvan_core.tools import default_tools_root, discover_tools, tool_statuses
from maruvan_core.transfer import (
    InvalidProject,
    ProjectExists,
    export_project,
    import_project,
    store_project,
)
from maruvan_core.trash import (
    TrashItem,
    find_items,
    list_trash,
    partial_captures,
    purge,
    restore,
    trash_capture,
    trash_captures,
    trash_project,
)
from maruvan_core.upgrade import upgrade_file
from maruvan_core.usage import measure
from maruvan_core.verify import VerifyReport, capture_targets
from maruvan_core.versions import check_choice
from maruvan_core.viewer import Viewer
from maruvan_core.warc import mask_urls_in_text
from maruvan_strategies import browser as browsers
from maruvan_strategies.mirror.draft import mirror_project
from maruvan_strategies.mirror.sources import Mirror, httrack_in, is_httrack, mirror_at
from maruvan_strategies.telegram import client as telegram
from maruvan_strategies.telegram_desktop.draft import chat_projects
from maruvan_strategies.telegram_desktop.importer import ChooseChat
from maruvan_strategies.telegram_desktop.sources import has_export
from maruvan_strategies.tool_output.draft import output_project
from maruvan_strategies.tool_output.sources import ToolOutput, output_at, outputs_in
from maruvan_strategies.webarchive.draft import archive_project
from maruvan_strategies.webarchive.sources import find_sources

from .choice import asker, can_ask
from .console import (
    DEBUG,
    NORMAL,
    QUIET,
    VERBOSE,
    Console,
    configure_logging,
    human_bytes,
    human_duration,
    reset_logging,
)
from .logfile import logging_to_file
from .parent import (
    job_id_from_environment,
    job_owner_from_environment,
    stop_main,
    stop_when_stdin_closes,
)
from .worker import Worker, queue_options

if TYPE_CHECKING:
    from .mcp.http import Endpoint

log = logging.getLogger(__name__)

app = typer.Typer(
    name="maruvan",
    help="Archive websites, channels, cloud folders and other resources into open formats.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
project_app = typer.Typer(help="Project files (project.yaml).", no_args_is_help=True)
app.add_typer(project_app, name="project")
templates_app = typer.Typer(
    help="Templates: what new projects of one kind have in common (FR-PRJ-11).",
    no_args_is_help=True,
)
app.add_typer(templates_app, name="templates")
captures_app = typer.Typer(help="Captures of a project.", no_args_is_help=True)
app.add_typer(captures_app, name="captures")
annotations_app = typer.Typer(
    help="Annotations of projects, captures and entities, kept beside the captures (FR-STO-15).",
    no_args_is_help=True,
)
app.add_typer(annotations_app, name="annotations")
auth_app = typer.Typer(
    help=(
        "Credentials of this computer: browser profiles with a login, client certificates, "
        "Telegram sessions."
    ),
    no_args_is_help=True,
)
app.add_typer(auth_app, name="auth")
tools_app = typer.Typer(
    help="External tools that strategies run as separate programs (yt-dlp, wparc, readpst).",
    no_args_is_help=True,
)
app.add_typer(tools_app, name="tools")
jobs_app = typer.Typer(
    help="Jobs: every run registered in the storage, from the catalog maruvan.db (ADR-0032).",
    no_args_is_help=True,
)
app.add_typer(jobs_app, name="jobs")
schedule_app = typer.Typer(
    help="Schedules: projects that run by themselves, at their time (FR-SCH-01).",
    no_args_is_help=True,
)
app.add_typer(schedule_app, name="schedule")
notifications_app = typer.Typer(
    help="Notifications: what new captures found, and scheduled runs that failed (FR-SCH-04).",
    no_args_is_help=True,
)
app.add_typer(notifications_app, name="notifications")
storage_app = typer.Typer(
    help="The storage: the folder that keeps projects and captures (FR-STO-14).",
    no_args_is_help=True,
)
app.add_typer(storage_app, name="storage")
trash_app = typer.Typer(
    help="The trash: deleted captures and projects, until you empty it (FR-STO-09).",
    no_args_is_help=True,
)
app.add_typer(trash_app, name="trash")
plugins_app = typer.Typer(
    help="Plugins: strategies, detectors and crawl hooks of installed packages.",
    no_args_is_help=True,
)
app.add_typer(plugins_app, name="plugins")
StorageOption = Annotated[
    Path | None, typer.Option("--storage", envvar="MARUVAN_STORAGE", help="Storage root.")
]
CollectionOption = Annotated[str | None, typer.Option("--collection", help="Collection name.")]

JsonOption = Annotated[bool, typer.Option("--json", help="Machine-readable output.")]
NoTlsVerifyOption = Annotated[
    bool,
    typer.Option(
        "--no-tls-verify",
        help=(
            "If a site's certificate fails the check (expired, self-signed, another name), "
            "go on without the check; its project gets network.tls_verify: false."
        ),
    ),
]
ProxyOption = Annotated[
    str | None,
    typer.Option(
        "--proxy",
        help=(
            "Detect through this proxy (http://, https:// or socks5://HOST:PORT), as a "
            "capture would; project new writes it to network.proxy."
        ),
    ),
]
VerboseOption = Annotated[
    bool, typer.Option("-v", "--verbose", help="Show every saved URL and other details.")
]
QuietOption = Annotated[bool, typer.Option("-q", "--quiet", help="Show only errors.")]
DebugOption = Annotated[
    bool, typer.Option("--debug", help="Show HTTP requests, debug logs and tracebacks.")
]


@dataclass
class Output:
    """Verbosity chosen before the command name: ``maruvan --debug run ...``."""

    verbose: bool = False
    quiet: bool = False
    debug: bool = False

    def level(self, *, verbose: bool = False, quiet: bool = False, debug: bool = False) -> int:
        if debug or self.debug:
            return DEBUG
        if verbose or self.verbose:
            return VERBOSE
        if quiet or self.quiet:
            return QUIET
        return NORMAL


OUTPUT = Output()


@app.callback()
def options(
    verbose: VerboseOption = False, quiet: QuietOption = False, debug: DebugOption = False
) -> None:
    """Archive websites, channels, cloud folders and other resources into open formats."""
    OUTPUT.verbose, OUTPUT.quiet, OUTPUT.debug = verbose, quiet, debug


def _print_json(document: Any) -> None:
    typer.echo(json.dumps(document, ensure_ascii=False, indent=2))


def _report_unexpected(exc: BaseException, *, debug: bool, json_output: bool = False) -> None:
    """A bug or an unforeseen condition: a short message, the traceback only with --debug."""
    # the text of an unforeseen error may hold a URL with a key (FR-AUTH-04)
    message = mask_urls_in_text(f"unexpected error: {type(exc).__name__}: {exc}")
    if json_output:
        _print_json({"exit_code": int(ExitCode.ERROR), "message": message})
    if debug:
        sys.stderr.write(mask_urls_in_text("".join(traceback.format_exception(exc))))
    typer.echo(f"error: {message}", err=True)
    if not debug:
        typer.echo("run the command again with --debug to see the details", err=True)


@app.command()
def version(json_output: JsonOption = False) -> None:
    """Show the version of maruvan and of its formats."""
    info = {
        "maruvan": __version__,
        "project_formats": list(PROJECT_FORMATS),
        "plugin_api": PLUGIN_API_VERSION,
        "python": platform.python_version(),
    }
    if json_output:
        _print_json(info)
    else:
        formats = ", ".join(PROJECT_FORMATS)
        typer.echo(f"maruvan {__version__} (project format {formats}, python {info['python']})")


@app.command()
def describe(json_output: JsonOption = False) -> None:
    """Describe this installation for AI agents and scripts: strategies, schemas, exit codes."""
    document = build_describe()
    if json_output:
        _print_json(document)
        return
    typer.echo(f"maruvan {document['maruvan_version']}, plugin API {document['plugin_api']}")
    strategies = document["strategies"]
    if strategies:
        typer.echo("Strategies:")
        for item in strategies:
            title = item["title"].get("en") or next(iter(item["title"].values()))
            typer.echo(f"  {item['id']} {item['version']}  {title}")
    else:
        typer.echo("No strategies installed yet.")
    typer.echo("Use --json for the full machine-readable description.")


@app.command()
def run(
    target: Annotated[
        str,
        typer.Argument(
            help="Project file, folder of project files, or the name of a registered project."
        ),
    ],
    storage: Annotated[
        Path | None,
        typer.Option("--storage", envvar="MARUVAN_STORAGE", help="Storage root."),
    ] = None,
    collection: CollectionOption = None,
    output: Annotated[
        Path | None, typer.Option("--output", help="Write the package here (with --no-register).")
    ] = None,
    no_register: Annotated[
        bool, typer.Option("--no-register", help="Do not add the project to the storage.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show the plan and estimate, download nothing.")
    ] = False,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes", help="Run a folder above the confirmation thresholds without asking."
        ),
    ] = False,
    force: Annotated[
        bool, typer.Option("--force", help="Replace a stored copy changed since the last run.")
    ] = False,
    fresh: Annotated[
        bool,
        typer.Option("--fresh", help="Start a new capture instead of resuming an interrupted one."),
    ] = False,
    incremental: Annotated[
        bool | None,
        typer.Option(
            "--incremental/--full",
            help="Save only what is new or changed since the last capture, or everything "
            "(default).",
        ),
    ] = None,
    progress: Annotated[
        str | None,
        typer.Option(
            "--progress",
            help="Events on stderr: text (default; none with --json), json or none.",
        ),
    ] = None,
    policy: Annotated[
        str | None,
        typer.Option("--policy", help="When several strategies apply: recommended."),
    ] = None,
    queue: Annotated[
        bool,
        typer.Option(
            "--queue", help="Check and register the project, then queue it for maruvan worker."
        ),
    ] = False,
    priority: Annotated[
        int,
        typer.Option(
            "--priority", min=-100, max=100, help="With --queue: higher runs first (default 0)."
        ),
    ] = 0,
    verbose: VerboseOption = False,
    quiet: QuietOption = False,
    debug: DebugOption = False,
    json_output: JsonOption = False,
) -> None:
    """Run a project: save the resource into a new capture package.

    TARGET is a project file, a folder (every project file in it, one after another) or
    the name of a registered project. A folder with more projects or a bigger size
    estimate than the thresholds of `maruvan describe` asks for confirmation at a
    terminal and needs --yes otherwise. Progress, warnings and the storage path are
    printed to stderr; -v shows every saved URL, --debug also HTTP requests and
    tracebacks, -q only errors. With --queue nothing is downloaded: the project is
    checked, registered and queued, and `maruvan worker` runs it.

    With --incremental the strategies with the capability `incremental` do not download
    again what an earlier capture has (FR-VER-02). Such a capture needs the ones before it.
    The first capture is always full, and so is one that has nothing whole to go on from.
    """
    stop_when_stdin_closes()  # only under the MCP server (ADR-0028)
    job_id = job_id_from_environment()
    claimed_by = job_owner_from_environment()  # only under `maruvan worker`
    if progress not in (None, "text", "json", "none"):
        typer.echo("--progress accepts only: text, json, none", err=True)
        raise typer.Exit(int(ExitCode.USAGE))
    if policy not in (None, "recommended"):
        typer.echo("--policy accepts only: recommended", err=True)
        raise typer.Exit(int(ExitCode.USAGE))
    if queue and (dry_run or no_register or output is not None):
        message = "--queue cannot go with --dry-run, --no-register or --output"
        raise _fail(UsageError(message), json_output)
    if priority and not queue:
        raise _fail(UsageError("--priority goes with --queue"), json_output)
    try:
        if no_register:
            root = storage or default_storage_root()  # the capture does not go there
        else:
            root = _first_root(storage, json_output, ask=not (dry_run or yes))
        targets = resolve_run_target(target, Storage(root), collection)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    level = OUTPUT.level(verbose=verbose, quiet=quiet, debug=debug)
    if progress is None:
        # with --json the caller reads stdout; keep stderr quiet unless asked
        progress = "none" if json_output and level <= NORMAL else "text"
    console = Console(verbosity=level if progress == "text" else QUIET)
    if progress == "text" or level >= DEBUG:
        configure_logging(console)
    if progress == "json":
        events = Emitter(json_lines_sink())
    else:
        events = Emitter(console if progress == "text" else None)
    mode: Literal["full", "incremental"] | None = None
    if incremental is not None:
        mode = "incremental" if incremental else "full"
    base = RunRequest(
        path=targets.files[0],
        storage_root=storage,
        output_dir=output,
        register=not no_register,
        force=force,
        dry_run=dry_run,
        events=events,
        policy="recommended" if policy else None,
        fresh=fresh,
        mode=mode,
        # one job id for one run: a folder of projects gets a new job for each
        job_id=None if targets.batch else job_id,
        claimed_by=None if targets.batch else claimed_by,
        on_cancel=stop_main,  # `maruvan jobs cancel` stops the run like SIGTERM
        priority=priority,
    )
    runs: list[tuple[Path, RunResult]] = []
    try:
        if targets.batch and not dry_run and not yes:
            _confirm_batch(targets.files, base, level=level, json_output=json_output)
        for path in targets.files:
            started = time.monotonic()
            options = queue_options(path, fresh=fresh, force=force, policy=policy, mode=mode)
            result = run_project(replace(base, path=path, queue=options if queue else None))
            runs.append((path, result))
            if not json_output:
                _print_run(path, result, level, time.monotonic() - started)
    except KeyboardInterrupt:
        console.close()
        typer.echo("interrupted; run the same command again to resume", err=True)
        if json_output and targets.batch:
            _print_json(_batch_document(runs, 130))
        raise typer.Exit(130) from None
    except typer.Exit:
        raise
    except Exception as exc:
        console.close()
        _report_unexpected(exc, debug=level >= DEBUG, json_output=json_output)
        raise typer.Exit(int(ExitCode.ERROR)) from None
    finally:
        console.close()
        reset_logging()
    if job_id is None and not dry_run and not no_register:
        _tell_damage(root)
    results = [result for _, result in runs]
    exit_code = aggregate_exit_code(results)
    if json_output:
        _print_json(_batch_document(runs, exit_code) if targets.batch else results[0].to_dict())
    elif targets.batch and level >= NORMAL:
        passed = sum(1 for result in results if result.exit_code == 0)
        typer.echo(f"{passed} of {len(results)} projects passed", err=True)
    raise typer.Exit(exit_code)


def _confirm_batch(files: list[Path], base: RunRequest, *, level: int, json_output: bool) -> None:
    """FR-AGT-08: above a threshold, ask at a terminal; otherwise stop with exit code 2."""
    estimate: BatchEstimate | None = None
    reason = confirmation_reason(len(files), None)
    if reason is None:
        if level >= NORMAL and not json_output:
            typer.echo(f"estimating {len(files)} projects", err=True)
        estimate = estimate_batch(files, base)
        reason = confirmation_reason(len(files), estimate)
    if reason is None:
        return
    unknown = len(estimate.unknown) if estimate else len(files)
    size = human_bytes(estimate.bytes) if estimate else "not estimated"
    if _interactive() and not json_output:
        typer.echo(f"{reason}: {len(files)} projects, {size}", err=True)
        if unknown:
            typer.echo(f"{unknown} of them have no size estimate", err=True)
        if typer.confirm("Run them all?", default=False, err=True):
            return
        typer.echo("not confirmed; nothing was run", err=True)
        raise typer.Exit(int(ExitCode.USAGE))
    message = f"{reason}; nothing was run. Check the estimate, then run again with --yes"
    if json_output:
        _print_json(
            {
                "exit_code": int(ExitCode.USAGE),
                "message": message,
                "projects": [str(path) for path in files],
                "estimate": estimate.to_dict() if estimate else None,
                "plans": estimate.plans if estimate else [],
                "runs": [],
            }
        )
    else:
        for path in files:
            typer.echo(str(path), err=True)
        typer.echo(f"{len(files)} projects, {size}", err=True)
        typer.echo(message, err=True)
    raise typer.Exit(int(ExitCode.USAGE))


def _batch_document(runs: list[tuple[Path, RunResult]], exit_code: int) -> dict[str, Any]:
    return {
        "exit_code": exit_code,
        "runs": [{"path": str(path), **result.to_dict()} for path, result in runs],
    }


def _print_run(path: Path, result: RunResult, level: int, seconds: float) -> None:
    for problem in result.problems:
        typer.echo(_format_problem(str(path), problem.to_dict()), err=True)
    if result.plan is not None:
        _print_json(result.plan)
    if result.message:
        typer.echo(result.message, err=True)
    if result.manifest is not None and level >= NORMAL:
        typer.echo(_summary(result.manifest, seconds), err=True)
    if result.changes is not None and level >= NORMAL:
        typer.echo(_changes_line(result.changes), err=True)
    if result.capture_dir is not None:
        typer.echo(f"saved: {result.capture_dir}")
    elif result.exit_code == 0 and result.job_id and result.plan is None:
        typer.echo(f"queued: {result.job_id}")


_PLURALS = {"media": "media", "taxonomy": "taxonomies"}


def _summary(manifest: dict[str, Any], seconds: float) -> str:
    """One line about a finished capture: status, counts, size, errors, duration."""
    stats = manifest.get("stats") or {}
    parts = []
    for key, label in (("pages", "pages"), ("requisites", "page resources")):
        if stats.get(key) is not None:
            parts.append(f"{stats[key]} {label}")
    if not parts:
        for kind, count in (stats.get("entities") or {}).items():
            parts.append(f"{count} {kind if count == 1 else _PLURALS.get(kind, f'{kind}s')}")
    if stats.get("bytes") is not None:
        parts.append(human_bytes(stats["bytes"]))
    if manifest.get("mode") == INCREMENTAL and stats.get("unchanged") is not None:
        parts.append(f"{sum(stats['unchanged'].values())} unchanged")
    if stats.get("errors"):
        parts.append(f"{stats['errors']} errors")
    detail = ", ".join(parts)
    return f"{manifest.get('status', 'done')}: {detail} in {human_duration(seconds)}"


def _changes_line(changes: dict[str, int]) -> str:
    """One line about what differs from the captures before (FR-VER-02)."""
    parts = [f"{count} {name}" for name, count in changes.items() if count and name != "missing"]
    line = f"since the last capture: {', '.join(parts) or 'no changes'}"
    if changes["missing"]:
        line += (
            f"; {changes['missing']} not found, which is too many at once to call them gone: "
            "the next capture confirms it or not"
        )
    return line


@app.command("detect")
def detect_command(
    urls: Annotated[
        list[str] | None, typer.Argument(help="Links, domains or @telegram_names.")
    ] = None,
    from_file: Annotated[
        Path | None,
        typer.Option(
            "--from-file", help="A list of links: TXT (one per line), CSV (url column) or HTML."
        ),
    ] = None,
    concurrency: Annotated[
        int, typer.Option("--concurrency", min=1, help="Links detected at the same time.")
    ] = DETECT_CONCURRENCY,
    per_host: Annotated[
        int, typer.Option("--per-host", min=1, help="Links of one host detected at a time.")
    ] = DETECT_PER_HOST,
    no_tls_verify: NoTlsVerifyOption = False,
    proxy: ProxyOption = None,
    json_output: JsonOption = False,
) -> None:
    """Recognize what is behind links: resource candidates and applicable strategies.

    Several links, or a list from --from-file, are detected in parallel with a limit per
    host (FR-DET-11) and the per-host rate of a capture (FR-DET-17). Certificates are
    checked; --no-tls-verify goes on without the check for sites whose certificate fails
    it, and says so (FR-NET-03). --proxy detects through a proxy.
    """
    network = _proxy_network(proxy, json_output)
    values = list(urls or [])
    if from_file is not None:
        try:
            values += [link.url for link in read_links(from_file)]
        except MaruvanError as exc:
            raise _fail(exc, json_output) from None
    if not values:
        raise _fail(UsageError("give links or --from-file"), json_output)
    results = detect_many_sync(
        values,
        concurrency=concurrency,
        per_host=per_host,
        tls_verify=not no_tls_verify,
        network=network,
        language=locale_language(),
    )
    failed = any("error" in result for result in results)
    if json_output:
        _print_json(results if len(results) != 1 or from_file else results[0])
    else:
        for result in results:
            _print_detection(result)
    raise typer.Exit(int(ExitCode.USAGE) if failed else 0)


def _proxy_network(proxy: str | None, json_output: bool) -> dict[str, Any] | None:
    """``--proxy`` as the ``network`` settings of detection (FR-DET-17)."""
    if proxy is None:
        return None
    try:
        return {"proxy": check_proxy(proxy)}
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None


def _print_detection(result: dict[str, Any]) -> None:
    if "error" in result:
        typer.echo(f"{result['input']}: {result['error']}", err=True)
        return
    typer.echo(f"{result['normalized_url']}  [{result['availability']}]")
    if result.get("final_url") and result["final_url"] != result["normalized_url"]:
        typer.echo(f"  leads to {result['final_url']}")
    if result.get("proxy"):
        typer.echo("  detected through the proxy")
    hint = AVAILABILITY_HINTS.get(result["availability"])
    if result.get("connection_lost"):
        hint = CONNECTION_LOST_HINT
    problem = result.get("tls_problem")
    if result.get("tls_verify") is False:
        typer.echo(
            f"  the certificate failed the check ({problem}): detected without the check; "
            "a project made with --no-tls-verify turns it off"
        )
    if hint:
        typer.echo(f"  {hint}")
        if problem and result["availability"] == "tls_error":
            typer.echo(f"  the certificate: {problem}; {TLS_VERIFY_HINT}")
        if result["availability"] in ("blocked", "unreachable", "tls_error"):
            typer.echo(f"  {PROXY_FAILED_HINT if result.get('proxy') else PROXY_HINT}")
    if not result["candidates"]:
        typer.echo("  nothing recognized")
    for index, candidate in enumerate(result["candidates"], 1):
        title = f" — {candidate['title']}" if candidate.get("title") else ""
        typer.echo(
            f"  {index}. {candidate['resource_type']} ({candidate['scope']}){title}"
            f"  confidence {candidate['confidence']:.2f}"
        )
        if candidate["estimate"]:
            estimate = ", ".join(
                f"{k}={v}" for k, v in candidate["estimate"].items() if v is not None
            )
            if estimate:
                typer.echo(f"     estimate: {estimate}")
        if not candidate["strategies"]:
            typer.echo("     no installed strategy")
        for strategy in candidate["strategies"]:
            mark = " (recommended)" if strategy["recommended"] else ""
            typer.echo(f"     strategy: {strategy['strategy_id']}{mark}")


@project_app.command("new")
def project_new(
    url: Annotated[str | None, typer.Argument(help="Link to the resource.")] = None,
    from_file: Annotated[
        Path | None,
        typer.Option(
            "--from-file",
            help="One project per link of a list (TXT, CSV or HTML bookmarks); -o is a folder.",
        ),
    ] = None,
    name: Annotated[str | None, typer.Option("--name", help="Machine name.")] = None,
    title: Annotated[str | None, typer.Option("--title")] = None,
    description: Annotated[str | None, typer.Option("--description")] = None,
    collection: Annotated[str | None, typer.Option("--collection")] = None,
    strategy: Annotated[str | None, typer.Option("--strategy", help="Strategy id.")] = None,
    scope: Annotated[
        str | None,
        typer.Option(
            "--scope",
            help="Pick a candidate by scope; page: only what is at the address (a page, a file "
            "or a post), never the site around it; section: that page and the pages under it.",
        ),
    ] = None,
    set_options: Annotated[
        list[str] | None, typer.Option("--set", help="Strategy option KEY=VALUE.")
    ] = None,
    output: Annotated[
        Path | None, typer.Option("-o", "--output", help="Write to this file.")
    ] = None,
    policy: Annotated[
        str | None,
        typer.Option(
            "--policy", help="When several strategies apply: recommended, warc-only or ask."
        ),
    ] = None,
    template: Annotated[
        str | None,
        typer.Option(
            "--template",
            help="Take the schedule, the options and the other sections from this template: a "
            "name of `maruvan templates list` or a file.",
        ),
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Overwrite the output file.")] = False,
    no_tls_verify: NoTlsVerifyOption = False,
    proxy: ProxyOption = None,
    json_output: JsonOption = False,
) -> None:
    """Create a project file from a link: detect, choose a strategy, write project.yaml.

    With --from-file, create one project file per link of a list in the folder given by
    -o (FR-PRJ-09). Links with several strategies get no file unless --policy picks one.
    With --scope page, a link to a home page is saved as that page, not as the whole site.
    With --scope section, a link to a part of a site, such as https://example.org/news/ or a
    project on a code hosting site, is saved with the pages under it (FR-CRW-22).
    With --template, the project gets the sections of a template, such as a schedule
    (FR-PRJ-11); --set, --collection and --strategy go before what is written there.
    With --no-tls-verify, a site whose certificate fails the check is detected without it
    and its project turns the check off (FR-NET-03). With --proxy, detection goes through
    the proxy and the project keeps it in network.proxy; a proxy with a password is written
    as ${MARUVAN_PROXY}, to set before the run (FR-DET-17). In a terminal, without --json,
    --strategy and a policy that picks one, several strategies are shown as a choice card
    to answer (FR-CLI-12); elsewhere the command stops with the list (exit code 2).
    """
    network = _proxy_network(proxy, json_output)
    if policy not in (None, *POLICIES):
        typer.echo(f"--policy accepts only: {', '.join(POLICIES)}", err=True)
        raise typer.Exit(int(ExitCode.USAGE))
    chosen = cast(Policy, policy)
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    try:
        filled = None if template is None else find_template(template, strategies)
    except InvalidTemplate as exc:
        for found in exc.problems:
            typer.echo(_format_problem(str(template), found.to_dict()), err=True)
        raise _fail(exc, json_output) from None
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    ask = None
    if strategy is None and chosen in (None, "ask") and not json_output and can_ask():
        ask = asker(
            strategies,
            language=locale_language(),
            skip="s to skip this link" if from_file is not None else "q to choose none",
        )
    if from_file is not None:
        single = {
            "URL": url,
            "--name": name,
            "--title": title,
            "--description": description,
            "--strategy": strategy,
            "--set": set_options,
        }
        used = [flag for flag, value in single.items() if value]
        if used or output is None:
            problem = (
                f"--from-file does not take {', '.join(used)}"
                if used
                else "--from-file needs -o DIR, the folder for the project files"
            )
            raise _fail(UsageError(problem), json_output)
        _project_new_batch(
            from_file,
            output,
            chosen,
            scope,
            collection,
            force,
            json_output,
            not no_tls_verify,
            network,
            ask,
            filled,
        )
        return
    if url is None:
        raise _fail(UsageError("give a link or --from-file"), json_output)
    try:
        detection = detect_sync(
            url,
            tls_verify=not no_tls_verify,
            network=network,
            language=locale_language(),
        )
        choice = choose(
            detection, strategy=strategy, scope=scope, policy=chosen, ask=ask, template=filled
        )
        text = draft_project(
            detection,
            choice,
            name=name,
            title=title,
            description=description,
            collection=collection,
            options={**choice.options, **parse_set_options(set_options or [])} or None,
            proxy=network["proxy"] if network else None,
            template=filled,
        )
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(int(ExitCode.USAGE)) from None
    except MaruvanError as exc:
        if json_output:
            _print_json({"error": str(exc)})
        else:
            typer.echo(str(exc), err=True)
        raise typer.Exit(int(exc.exit_code)) from None

    problems: list[Problem] = []
    try:
        problems = validate_project(parse_project_text(text), strategies)
    except ProjectFileError as exc:
        problems = exc.problems
    if output is not None:
        if output.exists() and not force:
            typer.echo(f"{output} exists; use --force to overwrite", err=True)
            raise typer.Exit(int(ExitCode.CONFLICT))
        try:
            # the usual layout is DIR/project.yaml with a new DIR per project
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(text, encoding="utf-8")
        except OSError as exc:
            message = f"cannot write {output}: {exc.strerror or exc}"
            if json_output:
                _print_json({"error": message})
            else:
                typer.echo(message, err=True)
            raise typer.Exit(int(ExitCode.USAGE)) from None
    if json_output:
        _print_json(
            {
                "path": str(output) if output else None,
                "text": text,
                "strategy": choice.strategy_id,
                "template": filled.name if filled else None,
                "candidate": choice.candidate,
                "problems": [p.to_dict() for p in problems],
            }
        )
    else:
        # warnings such as the certificate check turned off are never silent (FR-NET-03)
        for found in problems:
            typer.echo(_format_problem(str(output or "-"), found.to_dict()), err=True)
        if output is None:
            typer.echo(text, nl=False)
        else:
            of = f", template {filled.name}" if filled else ""
            typer.echo(f"written: {output} (strategy {choice.strategy_id}{of})")
            if filled and filled.project.get("schedule"):
                typer.echo(
                    f"the project runs {_timing(filled.project['schedule'])} once it is in the "
                    f"storage: `maruvan run {output}` or `maruvan project import {output}`",
                    err=True,
                )
        if network and project_proxy(network["proxy"]) != network["proxy"]:
            typer.echo(PROXY_PASSWORD_NOTE, err=True)
    if any(p.severity == "error" for p in problems):
        raise typer.Exit(int(ExitCode.INVALID))


def _project_new_batch(
    source: Path,
    directory: Path,
    policy: Policy,
    scope: str | None,
    collection: str | None,
    force: bool,
    json_output: bool,
    tls_verify: bool = True,
    network: dict[str, Any] | None = None,
    ask: Asker | None = None,
    template: Template | None = None,
) -> None:
    """``project new --from-file``: detect the links, then write one file per link."""
    try:
        links = read_links(source)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if not links:
        raise _fail(UsageError(f"no links in {source}"), json_output)
    if not json_output:
        typer.echo(f"detecting {len(links)} links", err=True)
    detections = detect_many_sync(
        [link.url for link in links],
        tls_verify=tls_verify,
        network=network,
        language=locale_language(),
    )
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    try:
        batch = draft_projects(
            links,
            detections,
            directory,
            strategies,
            policy=policy,
            scope=scope,
            collection=collection,
            force=force,
            proxy=network["proxy"] if network else None,
            ask=ask,
            template=template,
        )
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if json_output:
        _print_json(batch.to_dict())
    else:
        for item in batch.created:
            for problem in item["problems"]:
                typer.echo(_format_problem(item["path"], problem), err=True)
            typer.echo(f"written: {item['path']} ({item['input']}, strategy {item['strategy']})")
        for item in batch.ambiguous:
            typer.echo(f"{source}:{item['line']}: choose: {item['message']}", err=True)
        for item in batch.failed:
            typer.echo(f"{source}:{item['line']}: {item['input']}: {item['error']}", err=True)
        typer.echo(
            f"{len(batch.created)} created, {len(batch.ambiguous)} need a choice, "
            f"{len(batch.failed)} failed",
            err=True,
        )
        if batch.ambiguous:
            typer.echo(
                "pass --policy recommended or warc-only, or create those projects one by one",
                err=True,
            )
        if batch.created and network and project_proxy(network["proxy"]) != network["proxy"]:
            typer.echo(PROXY_PASSWORD_NOTE, err=True)
    raise typer.Exit(batch.exit_code)


@captures_app.command("list")
def captures_list(
    project: Annotated[str, typer.Argument(help="Project name.")],
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """List captures of a project, including interrupted ones."""
    try:
        directory = find_project(Storage(_root(storage, json_output)), project, collection)
    except MaruvanError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(int(exc.exit_code)) from None
    items = add_integrity(_root(storage, json_output), list_captures(directory))
    if json_output:
        _print_json(items)
        return
    if not items:
        typer.echo("no captures yet")
    for item in items:
        size = f"{item['bytes'] / 1_000_000:.1f} MB" if item.get("bytes") is not None else ""
        typer.echo(
            f"{item['capture_id']}  {item['status']:<11} {item.get('started_at') or '':<20} "
            f"{item.get('strategy') or '':<16} {size:<11} {_integrity_text(item)}".rstrip()
        )


def _integrity_text(item: dict[str, Any]) -> str:
    """The last integrity check of a capture in a list (FR-STO-16)."""
    check = item["integrity"]
    if check is None:
        return ""
    return f"{'ok' if check['valid'] else 'DAMAGED'} on {check['checked_at'][:10]}"


@captures_app.command("show")
def captures_show(
    capture: Annotated[str, typer.Argument(help="Capture id, project name (latest) or path.")],
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Show the provenance manifest of a capture and its annotations; --json is the
    manifest as it is."""
    try:
        path = find_capture(Storage(_root(storage, json_output)), capture, collection)
    except MaruvanError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(int(exc.exit_code)) from None
    if json_output:
        _print_json(json.loads((path / "maruvan.json").read_text(encoding="utf-8")))
        return
    summary = capture_summary(path)
    for key, value in summary.items():
        typer.echo(f"{key}: {value}")
    for item in _capture_annotations(storage, summary.get("capture_id")):
        typer.echo(_annotation_lines(item))


@captures_app.command("diff")
def captures_diff(
    project: Annotated[str, typer.Argument(help="Project name.")],
    first: Annotated[
        str | None,
        typer.Argument(
            metavar="FROM",
            help="Capture id (cap_...) or folder; without it the last two are compared.",
        ),
    ] = None,
    last: Annotated[
        str | None, typer.Argument(metavar="TO", help="Another one; the last by default.")
    ] = None,
    change: Annotated[
        str | None, typer.Option(help=f"List only what is {', '.join(HISTORY_CHANGES)}.")
    ] = None,
    kind: Annotated[
        str | None, typer.Option(help=f"List only this kind: {', '.join(entity_kinds())}.")
    ] = None,
    text: Annotated[
        bool, typer.Option("--text", help="Show where the texts of changed objects differ.")
    ] = False,
    limit: Annotated[int, typer.Option(min=1, help="Objects per page.")] = DIFF_LIMIT,
    cursor: Annotated[
        str | None, typer.Option(help="next_cursor of the previous page: the next page.")
    ] = None,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Compare two captures of a project: what is new, changed and gone (FR-DIFF-02, FR-DIFF-03).

    It compares the source at the time of the two captures, by all captures up to the later
    one. An object is gone only when a capture found that the source does not have it, not
    when a capture missed it. "missing" waits for the next capture, because too much
    disappeared at once. --text shows the words that are different, as [-removed-] and
    {+added+} (FR-DIFF-01). Of a page that a browser recorded, the files of both screenshots are
    named (FR-DIFF-05).
    """
    root = Storage(_root(storage, json_output))
    console = Console(verbosity=QUIET if json_output else OUTPUT.level())
    try:
        document = compare_captures(
            root,
            find_project(root, project, collection),
            [ref for ref in (first, last) if ref is not None],
            change=change,
            kind=kind,
            texts=text,
            limit=limit,
            cursor=cursor,
            progress=console,
        )
    except MaruvanError as exc:
        console.close()
        raise _fail(exc, json_output) from None
    finally:
        console.close()
    if json_output:
        _print_json(document)
        return
    _print_differences(document)


@captures_app.command("state")
def captures_state(
    project: Annotated[str, typer.Argument(help="Project name.")],
    at: Annotated[
        str | None,
        typer.Argument(
            metavar="CAPTURE|DAY",
            help="Capture id (cap_...) or folder, or a day such as 2026-03-01: the last capture "
            "made by its end. The last capture by default.",
        ),
    ] = None,
    state: Annotated[
        str | None,
        typer.Option(
            help=f"List only what is {', '.join(OBJECT_STATES)}; what is gone is not listed "
            "without it."
        ),
    ] = None,
    kind: Annotated[
        str | None, typer.Option(help=f"List only this kind: {', '.join(entity_kinds())}.")
    ] = None,
    limit: Annotated[int, typer.Option(min=1, help="Objects per page.")] = DIFF_LIMIT,
    cursor: Annotated[
        str | None, typer.Option(help="next_cursor of the previous page: the next page.")
    ] = None,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Show what a project had at the time of a capture (FR-VER-06).

    It is what all captures up to this one say together, so a page that this capture missed is
    there, in the version of an earlier one. "gone" is what the source did not have any more,
    "missing" what disappeared with so much else that the next capture had to confirm it.
    """
    root = Storage(_root(storage, json_output))
    console = Console(verbosity=QUIET if json_output else OUTPUT.level())
    try:
        document = project_state(
            root,
            find_project(root, project, collection),
            at,
            state=state,
            kind=kind,
            limit=limit,
            cursor=cursor,
            progress=console,
        )
    except MaruvanError as exc:
        console.close()
        raise _fail(exc, json_output) from None
    finally:
        console.close()
    if json_output:
        _print_json(document)
        return
    capture = document["at"]
    typer.echo(_capture_line("at", capture))
    counts = [f"{count} {name}" for name, count in document["counts"].items() if count]
    typer.echo(", ".join(counts) or "nothing")
    for item in document["items"]:
        details = [
            f"{word} {item[name]}"
            for word, name in (("changed", "changed_at"), ("gone since", "deleted_detected_at"))
            if item[name] is not None
        ]
        typer.echo(_object_line(item["state"], item, details))
    if document["next_cursor"]:
        typer.echo(f"more: add {capture['capture_id']} --cursor {document['next_cursor']}")
    _print_left_out(document)


@captures_app.command("timeline")
def captures_timeline(
    project: Annotated[str, typer.Argument(help="Project name.")],
    kind: Annotated[
        str | None, typer.Option(help=f"Count only this kind: {', '.join(entity_kinds())}.")
    ] = None,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Show how many objects a project had at each capture, and what changed (FR-DIFF-04).

    The numbers are those of `maruvan captures state`: what all captures up to that one say
    together, so a capture that missed a page does not make it fewer. --json has them for every
    kind.
    """
    root = Storage(_root(storage, json_output))
    console = Console(verbosity=QUIET if json_output else OUTPUT.level())
    try:
        check_choice("kind", kind, entity_kinds())
        document = project_timeline(root, find_project(root, project, collection), progress=console)
    except MaruvanError as exc:
        console.close()
        raise _fail(exc, json_output) from None
    finally:
        console.close()
    if json_output:
        _print_json(document)
        return
    if not document["captures"]:
        typer.echo("no finished captures yet")
    for capture in document["captures"]:
        found = capture if kind is None else capture["kinds"].get(kind)
        counts = found["counts"] if found else {}
        changes = found["changes"] if found else {}
        said = ", ".join(f"{count} {name}" for name, count in changes.items() if count)
        typer.echo(
            f"{capture['started_at'] or '':<20}  {capture['capture_id']}  "
            f"{counts.get('there', 0):>9}  {said}".rstrip()
        )
    _print_left_out(document)


@captures_app.command("history")
def captures_history(
    project: Annotated[str, typer.Argument(help="Project name.")],
    item: Annotated[
        str,
        typer.Argument(
            metavar="OBJECT",
            help="Its address, or its native_id as `maruvan captures state` lists it.",
        ),
    ],
    kind: Annotated[
        str | None,
        typer.Option(help="Its kind, when several objects have this address or native_id."),
    ] = None,
    text: Annotated[
        bool, typer.Option("--text", help="Show where the text differs from the version before.")
    ] = False,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Show when a page, message or file came, changed and went (FR-VER-06).

    Each line is a capture that found something new about the object; captures that found it
    as it was are not listed. --text shows the words that are different, as [-removed-] and
    {+added+}.
    """
    root = Storage(_root(storage, json_output))
    console = Console(verbosity=QUIET if json_output else OUTPUT.level())
    try:
        document = object_history(
            root,
            find_project(root, project, collection),
            item,
            kind=kind,
            texts=text,
            progress=console,
        )
    except MaruvanError as exc:
        console.close()
        raise _fail(exc, json_output) from None
    finally:
        console.close()
    if json_output:
        _print_json(document)
        return
    found = document["object"]
    details = [
        f"{word} {found[name]}"
        for word, name in (
            ("first seen", "first_seen_at"),
            ("last seen", "last_seen_at"),
            ("gone since", "deleted_detected_at"),
        )
        if found[name] is not None
    ]
    typer.echo(_object_line(found["state"], found, details))
    version: dict[str, Any] | None = None
    for event in document["events"]:
        line = f"{event['started_at'] or '':<20}  {event['capture_id']}  {event['event']}"
        changed = _changed_details(event, version, event["version"])
        typer.echo(f"{line}  ({'; '.join(changed)})" if changed else line)
        _print_places(event)
        version = event["version"] or version
    _print_left_out(document)


def _capture_line(word: str, capture: dict[str, Any]) -> str:
    return (
        f"{word + ':':<6}{capture['capture_id']}  {capture['started_at'] or '':<20}  "
        f"{capture['strategy']}, {capture['status']}"
    )


def _print_left_out(document: dict[str, Any]) -> None:
    for error in document["errors"]:
        typer.echo(f"warning: not compared: {error['capture']}: {error['error']}", err=True)


def _print_places(item: dict[str, Any]) -> None:
    for number, place in enumerate(item.get("places", ())):
        typer.echo("    …\n" if number else "", nl=False)
        typer.echo("\n".join(f"    {line}" for line in _marked(place).splitlines()))


def _print_differences(document: dict[str, Any]) -> None:
    sides = (document["from"], document["to"])
    for word, side in zip(("from", "to"), sides, strict=True):
        typer.echo(_capture_line(word, side))
    counts = [f"{count} {name}" for name, count in document["counts"].items() if count]
    typer.echo(", ".join(counts) or "no differences")
    for item in document["items"]:
        typer.echo(
            _object_line(
                item["change"], item, _changed_details(item, item["before"], item["after"])
            )
        )
        _print_places(item)
    if document["next_cursor"]:
        typer.echo(
            f"more: add {sides[0]['capture_id']} {sides[1]['capture_id']} "
            f"--cursor {document['next_cursor']}"
        )
    for shown in document["screenshots"]:
        same = ", the same picture" if shown["same"] else ""
        typer.echo(f"screenshots of {clean(shown['url'])}{same}:")
        for word, name in (("from", "before"), ("to", "after")):
            typer.echo(f"  {word + ':':<6}{shown[name]['path'] if shown[name] else 'none'}")
    if not OUTPUT.quiet:
        if sides[1]["status"] == "partial":
            typer.echo(
                f"note: {sides[1]['capture_id']} is partial; what it did not look at is not "
                "listed as gone",
                err=True,
            )
        elif not sides[1]["checked"]:
            typer.echo(
                f"note: {sides[1]['capture_id']} does not say all that it checked; not "
                "everything that is gone may be listed",
                err=True,
            )
    _print_left_out(document)


def _object_line(word: str, item: dict[str, Any], details: list[str]) -> str:
    """An object of a list: how it is, what it is, where, what it is called."""
    name = clean(item["native_id"])
    called = item["title"] or (f"“{item['snippet'][:80]}”" if item["snippet"] else "")
    line = f"{word:<9} {item['kind']:<8} {name}"
    if called and called not in (name, name.rsplit("/", 1)[-1]):
        line += f"  {called}"
    return f"{line}  ({'; '.join(details)})" if details else line


def _changed_details(
    item: dict[str, Any], before: dict[str, Any] | None, after: dict[str, Any] | None
) -> list[str]:
    """What differs between two versions of an object."""
    details = list(item.get("fields", ()))
    if before is None or after is None:
        return details
    if "title" in details:
        was = f"“{before['title']}”" if before["title"] else "empty"
        details[details.index("title")] = f"title, was {was}"
    if "content" in details:
        sizes = [
            human_bytes(side["file"]["size"])
            for side in (after, before)
            if side["file"] is not None and side["file"]["size"] is not None
        ]
        if len(set(sizes)) == 2:
            details[details.index("content")] = f"content, {sizes[0]}, was {sizes[1]}"
    for word, sign in (("added", "+"), ("removed", "-")):
        for one in item.get("attachments", {}).get(word, ()):
            details.append(f"{sign}{one['title'] or clean(one['native_id'])}")
    return details


def _marked(place: list[dict[str, str]]) -> str:
    """Words that differ, marked as `git diff --word-diff` does."""
    marks = {"same": ("", ""), "removed": ("[-", "-]"), "added": ("{+", "+}")}
    text = ""
    for run in place:
        start, end = marks[run["op"]]
        words = run["text"].rstrip()
        text += f"{start}{words}{end}{run['text'][len(words) :]}"
    return text


def _capture_annotations(storage: Path | None, capture_id: str | None) -> list[dict[str, Any]]:
    """Annotations of a capture and its entities; none when the storage has no catalog,
    or an unusable one."""
    try:
        catalog = Catalog.open_existing(storage or default_storage_root())
        if catalog is None or capture_id is None:
            return []
        with catalog:
            return list_annotations(catalog, ("capture_id", capture_id))
    except MaruvanError:
        return []


@captures_app.command("delete")
def captures_delete(
    captures: Annotated[
        list[str],
        typer.Argument(help="Capture ids (cap_...) or capture folders, finished or interrupted."),
    ],
    with_dependents: Annotated[
        bool,
        typer.Option(
            "--with-dependents",
            help="Delete also the incremental captures that cannot be read without these.",
        ),
    ] = False,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Move captures to the trash of the storage (FR-STO-09).

    The package moves as it is to <storage>/trash/, with a record of where it was; `maruvan
    trash restore` brings it back, and only `maruvan trash empty` deletes it for good. A
    capture of a project that runs now is refused (exit code 6), and so is one that
    incremental captures need: name them too, or add --with-dependents (FR-VER-08).
    """
    root = Storage(_root(storage, json_output))
    trashed: list[TrashItem] = []
    changed: dict[Path, None] = {}
    chosen: dict[Path, list[Path]] = {}
    try:
        for ref in captures:
            as_path = Path(ref)
            if as_path.is_dir():
                capture_dir = as_path
            elif ref.startswith("cap_"):
                capture_dir = find_capture(root, ref, collection)
            else:
                raise UsageError(
                    f"{ref!r}: give a capture id (cap_...) or the folder of a capture; "
                    "`maruvan project delete` moves a whole project"
                )
            capture_dir = capture_dir.resolve()
            chosen.setdefault(capture_dir.parent.parent, []).append(capture_dir)
        for project_dir, folders in chosen.items():
            trashed += trash_captures(root, folders, with_dependents=with_dependents)
            _sync_catalog(root.root, project_dir=project_dir)
            changed[project_dir] = None
    except MaruvanError as exc:
        _report_trashed(trashed, json_output)
        raise _fail(exc, json_output) from None
    finally:
        _compare(root.root, changed, json_output)
    _report_trashed(trashed, json_output, final=True)


@captures_app.command("keep")
def captures_keep(
    name: Annotated[str, typer.Argument(help="Project name.")],
    last: Annotated[
        int | None,
        typer.Option(
            "--last", min=0, metavar="N", help="Keep the last N captures; 0: no such rule."
        ),
    ] = None,
    daily: Annotated[
        str | None,
        typer.Option(
            "--daily",
            metavar="N",
            help="Keep the last capture of a day, for the last N days that have one; all: of "
            "every day; 0: no such rule.",
        ),
    ] = None,
    weekly: Annotated[
        str | None, typer.Option("--weekly", metavar="N", help="The same for weeks.")
    ] = None,
    monthly: Annotated[
        str | None, typer.Option("--monthly", metavar="N", help="The same for months.")
    ] = None,
    yearly: Annotated[
        str | None, typer.Option("--yearly", metavar="N", help="The same for years.")
    ] = None,
    only_copies: Annotated[
        bool | None,
        typer.Option(
            "--only-copies/--no-only-copies",
            help="Keep also a capture that has the last copy of something, such as a page that "
            "is gone (the default), or let it go.",
        ),
    ] = None,
    everything: Annotated[
        bool, typer.Option("--all", help="Take the rules out: every capture stays.")
    ] = False,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Show which captures of a project stay, or change the rules (FR-SCH-06).

    Without rules all of them stay. With rules, a new capture sends the others to the trash:
    `maruvan trash restore` brings them back, and only `maruvan trash empty` deletes them. This
    command itself moves nothing; `maruvan captures prune` does it at once.

    The rules are the section `keep` of the project file in the storage; what no option names
    stays as it is. If you keep the project file elsewhere, write the section there too:
    `maruvan run FILE` stops with a conflict (exit code 6) while the two differ.
    """
    root = Storage(_root(storage, json_output))
    warnings: list[Problem] = []
    try:
        folder = find_project(root, name, collection)
        rules = stored_keep(folder)
        periods = {"daily": daily, "weekly": weekly, "monthly": monthly, "yearly": yearly}
        given: dict[str, Any] = {} if last is None else {"last": last or None}
        given |= {key: _count(key, one) for key, one in periods.items() if one is not None}
        if only_copies is not None:
            given["only_copies"] = only_copies
        if everything and given:
            raise UsageError("--all takes the rules out: give no other rule with it")
        if everything or given:
            wanted = None if everything else replace(rules or KeepRules(), **given)
            if wanted is not None and not wanted.counts():
                raise UsageError(
                    "no rule would name a capture to keep: give --last, --daily, --weekly, "
                    "--monthly or --yearly, or --all to keep every capture"
                )
            if wanted is not None or rules is not None:
                strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
                warnings = change_keep(folder, wanted, strategies)
            rules = stored_keep(folder)
        plan = _keep_plan(root, folder, rules)
    except InvalidProject as exc:
        for problem in exc.problems:
            if problem.severity == "error":
                typer.echo(_format_problem(name, problem.to_dict()), err=True)
        raise _fail(exc, json_output) from None
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    for problem in warnings:
        typer.echo(_format_problem(name, problem.to_dict()), err=True)
    if json_output:
        _print_json(_keep_document(folder, rules, plan))
        return
    typer.echo(f"{folder.name} keeps: {'every capture' if rules is None else rules.words()}")
    if rules is None:
        return
    for one in plan.captures:
        typer.echo(_kept_line(one, going=one in plan.goes))
    if plan.blocked is not None:
        typer.echo(f"nothing goes now: {plan.blocked}", err=True)
    elif plan.goes:
        many = f"{len(plan.goes)} captures go" if len(plan.goes) > 1 else "1 capture goes"
        typer.echo(
            f"{many} to the trash after the next capture, or now with "
            f"`maruvan captures prune {folder.name}`"
        )


@captures_app.command("prune")
def captures_prune(
    name: Annotated[str, typer.Argument(help="Project name.")],
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Only say which captures would go.")
    ] = False,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Move the captures that the rules of a project do not keep to the trash now (FR-SCH-06).

    `maruvan run` does the same after every capture. `maruvan captures keep` has the rules and
    says why the others stay. A project that runs now is refused (exit code 6).
    """
    root = Storage(_root(storage, json_output))
    trashed: list[TrashItem] = []
    try:
        folder = find_project(root, name, collection)
        rules = stored_keep(folder)
        if rules is None:
            raise UsageError(
                f"{folder.name} keeps every capture: `maruvan captures keep` gives it rules"
            )
        plan = _keep_plan(root, folder, rules)
        if plan.goes and not dry_run:
            try:
                trashed = move_out(root, folder, plan)
            finally:
                _sync_catalog(root.root, project_dir=folder)
                _compare(root.root, [folder], json_output)
    except InvalidProject as exc:
        for problem in exc.problems:
            typer.echo(_format_problem(name, problem.to_dict()), err=True)
        raise _fail(exc, json_output) from None
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if json_output:
        document = _keep_document(folder, rules, plan)
        _print_json({**document, "trashed": [item.to_dict() for item in trashed]})
        return
    if plan.blocked is not None:
        typer.echo(plan.blocked, err=True)
    elif not plan.goes:
        typer.echo("every capture stays by the rules", err=True)
    elif dry_run:
        for one in plan.goes:
            typer.echo(_kept_line(one, going=True))
    _report_trashed(trashed, json_output)
    if (note := expired_note(root)) is not None:
        typer.echo(note, err=True)


KEPT_BECAUSE = {
    "only_copies": "the last copy",
    "annotated": "has an annotation",
    "proof": "the next capture takes over what it knows to be gone",
    "needed": "a later capture needs it",
}
"""Why a capture stays, when no rule that counts names it."""


def _count(name: str, text: str) -> int | str | None:
    """A number of days, weeks, months or years; None for 0."""
    if text == ALL:
        return ALL
    if not (text.isascii() and text.isdigit()):
        raise UsageError(f"--{name}: not a number: {text!r} (or: all)")
    return int(text) or None


def _keep_plan(root: Storage, folder: Path, rules: KeepRules | None) -> KeepPlan:
    with Catalog.open(root.root) as catalog:
        _tell_recovery(catalog)
        return plan_captures(catalog, root, folder, rules)


def _keep_document(folder: Path, rules: KeepRules | None, plan: KeepPlan) -> dict[str, Any]:
    return {
        "exit_code": 0,
        "project": folder.name,
        "collection": folder.parents[1].name,
        "rules": None if rules is None else rules.to_dict(),
        "blocked": plan.blocked,
        "captures": [one.to_dict() for one in plan.captures],
        "goes": [one.capture_id for one in plan.goes],
    }


def _kept_line(one: Kept, *, going: bool) -> str:
    why = [KEPT_BECAUSE.get(reason, reason) for reason in one.reasons]
    if "only_copies" in one.reasons:
        why[-1] += f" of {one.objects} object{'' if one.objects == 1 else 's'}"
    word = "goes " if going else "stays"
    when = datetime.fromisoformat(one.started_at).astimezone().strftime("%Y-%m-%d %H:%M")
    line = f"{word}  {when}  {one.capture_id}  {one.status:<8}  "
    return (line + ", ".join(why)).rstrip()


@project_app.command("rename")
def project_rename(
    name: Annotated[str, typer.Argument(help="Current project name.")],
    new_name: Annotated[str, typer.Argument(help="New name: lowercase letters, digits, hyphens.")],
    file: Annotated[
        Path | None,
        typer.Option("--file", help="Your own project file: write the new name there too."),
    ] = None,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Rename a project of the storage; its id and its captures stay (FR-PRJ-12).

    The project folder takes the new name and the stored copy of the project file gets it.
    With --file your own project file gets it too. A file that still has the old name stops
    with exit code 6 and the new name, instead of making an empty project of that name; use
    --force of `maruvan run` to make a new project on purpose. A project that runs now is
    refused (exit code 6).
    """
    root = Storage(_root(storage, json_output))
    try:
        done = rename_project(root, find_project(root, name, collection), new_name, external=file)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    try:
        with Catalog.open(root.root) as catalog:
            _tell_recovery(catalog)
            sync_project(catalog, root.root, done.directory)
            here = done.directory.resolve()
            move_targets(catalog, here.with_name(done.old), here)  # queued runs of it
            if done.project_id:
                rename_project_jobs(catalog, done.project_id, done.new)
    except Exception as exc:  # the catalog never blocks a rename (ADR-0032)
        typer.echo(f"warning: the catalog was not updated: {exc}; run `maruvan reindex`", err=True)
    if json_output:
        _print_json({"exit_code": 0, **done.to_dict()})
        return
    typer.echo(f"project {done.old} is now {done.new}: {done.directory}")
    if done.file is None:
        typer.echo(
            f"write `name: {done.new}` in your own project file too, or rename with --file",
            err=True,
        )


@project_app.command("delete")
def project_delete(
    name: Annotated[str, typer.Argument(help="Project name.")],
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Move a project with all its captures to the trash of the storage (FR-STO-09).

    `maruvan trash restore NAME` brings it back. A project that runs now is refused (exit
    code 6). Your own project file outside the storage is not touched.
    """
    root = Storage(_root(storage, json_output))
    try:
        item = trash_project(root, find_project(root, name, collection))
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if item.project_id:
        _sync_catalog(root.root, forget=item.project_id)
    _report_trashed([item], json_output, final=True)


def _report_trashed(items: list[TrashItem], json_output: bool, *, final: bool = False) -> None:
    if json_output:
        if final:
            _print_json({"exit_code": 0, "trashed": [item.to_dict() for item in items]})
        return
    for item in items:
        typer.echo(f"moved to the trash: {item.original} ({human_bytes(item.bytes)}), id {item.id}")


def _sync_catalog(
    root: Path, *, project_dir: Path | None = None, forget: str | None = None
) -> None:
    """Keep the catalog in line with a move of the trash; a catalog error only warns."""
    try:
        with Catalog.open(root) as catalog:
            _tell_recovery(catalog)
            if forget is not None:
                forget_project(catalog, forget)
                forget_history(root, forget)
            if project_dir is not None and (project_dir / "project.yaml").is_file():
                sync_project(catalog, root, project_dir)
    except Exception as exc:  # the catalog never blocks the trash (ADR-0032)
        typer.echo(f"warning: the catalog was not updated: {exc}; run `maruvan reindex`", err=True)


def _compare(root: Path, project_dirs: Collection[Path], json_output: bool) -> None:
    """Find again what changed between the captures of these projects, after some of them came,
    left or got other entities (ADR-0049). One time for each project, as it reads them all; what
    fails, or is stopped with Ctrl+C, is done by the next run."""
    if not project_dirs:
        return
    console = Console(verbosity=QUIET if json_output else OUTPUT.level())
    problem = None
    try:
        with Catalog.open(root) as catalog:
            for project_dir in project_dirs:
                if (project_dir / "project.yaml").is_file():
                    record_changes(catalog, root, project_dir, progress=console)
    except KeyboardInterrupt:
        problem = "stopped"
    except Exception as exc:
        problem = str(exc)
    finally:
        console.close()
    if problem is not None:
        typer.echo(
            f"warning: the captures were not compared again: {problem}; the next run of the "
            "project does it, or `maruvan reindex`",
            err=True,
        )


@trash_app.command("list")
def trash_list(storage: StorageOption = None, json_output: JsonOption = False) -> None:
    """List the trash: what each item was, when it was deleted, its size, and whether it has
    been kept for 30 days (expired)."""
    items = list_trash(Storage(_root(storage, json_output)))
    total = sum(item.bytes for item in items)
    if json_output:
        _print_json({"items": [item.to_dict() for item in items], "bytes": total})
        return
    if not items:
        typer.echo("the trash is empty", err=True)
        return
    for item in items:
        mark = "  by the rules" if item.reason == BY_RULES else ""
        mark += "  expired" if item.expired() else ""
        typer.echo(
            f"{item.id}  {item.kind:7}  {item.original}  {human_bytes(item.bytes)}  "
            f"deleted {item.to_dict()['deleted_at']}{mark}"
        )
    typer.echo(f"{len(items)} items, {human_bytes(total)}", err=True)


@trash_app.command("restore")
def trash_restore(
    items: Annotated[
        list[str],
        typer.Argument(help="Trash ids, capture ids, project ids or names of deleted projects."),
    ],
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Move items of the trash back where they were (FR-STO-09).

    A place that is taken again (a new project of the same name) is refused with exit code
    6; a capture needs its project in the storage."""
    root = Storage(_root(storage, json_output))
    restored: list[dict[str, Any]] = []
    changed: dict[Path, None] = {}
    try:
        for item in find_items(root, items):
            target = restore(root, item)
            restored.append({**item.to_dict(), "path": str(target)})
            project_dir = target if item.kind == "project" else target.parent.parent
            _sync_catalog(root.root, project_dir=project_dir)
            changed[project_dir] = None
            if not json_output:
                typer.echo(f"restored: {target}")
                if item.reason == BY_RULES:
                    typer.echo(
                        "note: the rules of the project (keep) send it back to the trash after "
                        f"the next capture; it stays with an annotation, `maruvan annotations "
                        f'add {item.capture_id} "..."`, or with other rules, `maruvan captures '
                        f"keep {item.project_name}`",
                        err=True,
                    )
    except MaruvanError as exc:
        if json_output:
            _print_json(
                {"exit_code": int(exc.exit_code), "message": str(exc), "restored": restored}
            )
            raise typer.Exit(int(exc.exit_code)) from None
        raise _fail(exc, json_output) from None
    finally:
        _compare(root.root, changed, json_output)
    if json_output:
        _print_json({"exit_code": 0, "restored": restored})


@trash_app.command("empty")
def trash_empty(
    items: Annotated[
        list[str] | None, typer.Argument(help="Only these items; all of them by default.")
    ] = None,
    expired: Annotated[
        bool, typer.Option("--expired", help="Only items kept for 30 days or longer.")
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", help="Delete without asking, after reading the count and size.")
    ] = False,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Delete items of the trash for good, after a confirmation that names their count and
    size (FR-STO-09). This cannot be undone.

    In a terminal the command asks; without a terminal, or with --json, it stops with exit
    code 2 and the list until --yes is given (FR-AGT-08).
    """
    root = Storage(_root(storage, json_output))
    try:
        chosen = find_items(root, items) if items else list_trash(root)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if expired:
        chosen = [item for item in chosen if item.expired()]
    total = sum(item.bytes for item in chosen)
    summary = f"{len(chosen)} items, {human_bytes(total)}"
    if not chosen:
        if json_output:
            _print_json({"exit_code": 0, "deleted": [], "bytes": 0})
        else:
            typer.echo("nothing to delete", err=True)
        return
    if not yes:
        asked = not json_output and sys.stdin.isatty() and sys.stderr.isatty()
        if asked:
            for item in chosen:
                typer.echo(f"  {item.id}  {item.original}  {human_bytes(item.bytes)}", err=True)
        if not asked or not typer.confirm(
            f"Delete {summary} for good? This cannot be undone", default=False, err=True
        ):
            message = f"{summary} would be deleted for good; run again with --yes to delete them"
            if json_output:
                _print_json(
                    {
                        "exit_code": int(ExitCode.USAGE),
                        "message": message,
                        "items": [item.to_dict() for item in chosen],
                        "bytes": total,
                    }
                )
            else:
                typer.echo(message, err=True)
            raise typer.Exit(int(ExitCode.USAGE))
    try:
        freed = purge(chosen)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if json_output:
        _print_json({"exit_code": 0, "deleted": [i.id for i in chosen], "bytes": freed})
    else:
        typer.echo(f"deleted for good: {summary}")


@captures_app.command("queue")
def captures_queue(
    target: Annotated[
        str, typer.Argument(help="Project name (latest unfinished capture) or capture path.")
    ],
    status: Annotated[
        str | None,
        typer.Option(help="queued, active, done, failed or skipped."),
    ] = None,
    host: Annotated[str | None, typer.Option(help="Only URLs of this host[:port].")] = None,
    group_by: Annotated[
        str | None, typer.Option("--group-by", help="Summary by host or prefix.")
    ] = None,
    limit: Annotated[int, typer.Option(min=1, help="URLs or groups to show.")] = 50,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Show the queue of a running or interrupted crawl, to spot a trap (FR-CLI-11)."""
    try:
        capture = find_crawl(Storage(_root(storage, json_output)), target, collection)
        result = read_queue(capture, status=status, host=host, group_by=group_by, limit=limit)
    except MaruvanError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(int(exc.exit_code)) from None
    if json_output:
        _print_json(result)
        return
    counts = ", ".join(f"{state} {count}" for state, count in result["counts"].items())
    typer.echo(f"{result['capture']}\n{counts}")
    for group in result.get("groups", []):
        states = ", ".join(f"{k} {v}" for k, v in sorted(group["states"].items()))
        typer.echo(f"{group['count']:>8}  {group['key']}  ({states})")
    for item in result.get("items", []):
        note = f"  {item['reason']}" if item["reason"] else ""
        typer.echo(f"{item['state']:<8} {item['kind']:<9} {item['url']}{note}")


def _tell_recovery(catalog: Catalog) -> None:
    """Say it when this open found the catalog damaged (NFR-REL-02)."""
    if catalog.recovery_note is not None:
        typer.echo(f"warning: {catalog.recovery_note}", err=True)


def _root(storage: Path | None, json_output: bool) -> Path:
    """The storage root of a command. A storage that is away ends the command with exit
    code 8, one that is being moved with 6 (FR-STO-14)."""
    try:
        return require_storage(storage or default_storage_root())
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None


def _first_root(storage: Path | None, json_output: bool, *, ask: bool = True) -> Path:
    """The storage root of a command that adds to the storage. The first one of a user in a
    terminal asks where to keep captures; without a terminal nothing asks (FR-CLI-02)."""
    try:
        if storage is None and ask and not json_output and can_ask() and first_use():
            _ask_storage()
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    return _root(storage, json_output)


def _ask_storage() -> None:
    typer.echo(
        "Maruvan keeps projects and captures in one folder, the storage. Press Enter for the "
        "usual place, or type another folder, for example on an external disk; `maruvan "
        "storage move` moves it later.",
        err=True,
    )
    while True:
        answer = typer.prompt("Storage folder", default=str(builtin_storage_root()), err=True)
        try:
            chosen = use_storage(Path(answer.strip()))
        except MaruvanError as exc:
            typer.echo(str(exc), err=True)
            continue
        typer.echo(f"storage: {chosen.root}", err=True)
        return


@storage_app.command("show")
def storage_show(storage: StorageOption = None, json_output: JsonOption = False) -> None:
    """Show which folder is the storage, what chose it and whether it is there.

    The storage is chosen by --storage, then MARUVAN_STORAGE, then the setting of `maruvan
    storage use`, then the default folder. Exit code 8 when the storage of the setting is
    not there (its disk is not connected), 6 while it is being moved.
    """
    try:
        status = storage_status(storage)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if json_output:
        _print_json(status)
    else:
        chosen = {
            "option": "--storage",
            "environment": "MARUVAN_STORAGE",
            "setting": status["config"],
            "default": "the default folder",
        }[status["source"]]
        typer.echo(status["storage"])
        typer.echo(f"chosen by: {chosen}", err=True)
        if status["message"]:
            typer.echo(status["message"], err=True)
        elif not status["exists"]:
            typer.echo("nothing is stored there yet", err=True)
    if status["exit_code"]:
        raise typer.Exit(status["exit_code"])


@storage_app.command("usage")
def storage_usage(
    limit: Annotated[
        int, typer.Option("--limit", min=0, help="Projects to show, the largest first.")
    ] = 20,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Show what the storage takes on the disk: by part, kind of data, collection and project.

    These are the blocks on the disk, not the sizes of the files: a file that captures share
    counts once (FR-STO-07). What counts for the trash is what `maruvan trash empty` gives back.
    With --json the list has all projects.
    """
    try:
        usage = measure(Storage(_root(storage, json_output)))
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    assert usage is not None  # nobody stops it
    if json_output:
        _print_json({"exit_code": 0, **usage.to_dict()})
        return
    disk = usage.disk
    typer.echo(f"{usage.root}: {human_bytes(usage.total.bytes)} in {usage.total.files} files")
    typer.echo(f"disk: {human_bytes(disk.free)} free of {human_bytes(disk.total)}")
    if usage.shared:
        typer.echo(f"shared by captures: {human_bytes(usage.shared)} that is on the disk once")
    groups: list[tuple[str, list[tuple[str, int, str]]]] = [
        ("parts", [(PART_NAMES[part], one.bytes, "") for part, one in usage.parts.items()]),
        ("kinds of data", [(KIND_NAMES[kind], one.bytes, "") for kind, one in usage.kinds.items()]),
        ("collections", [(name, one.bytes, "") for name, one in usage.collections.items()]),
        (
            "projects",
            [
                (
                    f"{one.collection}/{one.name}",
                    one.bytes,
                    f"  ({human_bytes(one.unfinished)} in interrupted captures)"
                    if one.unfinished
                    else "",
                )
                for one in usage.projects[:limit]
            ],
        ),
    ]
    for title, rows in groups:
        shown = sorted((row for row in rows if row[1]), key=lambda row: -row[1])
        if shown:
            typer.echo(f"\n{title}:")
        for name, size, note in shown:
            typer.echo(f"  {human_bytes(size):>9}  {name}{note}")
    if len(usage.projects) > limit:
        typer.echo(f"  and {len(usage.projects) - limit} more: --limit, or --json for all")
    if usage.unread:
        typer.echo(
            f"warning: {usage.unread} files or folders could not be looked at; they are not "
            "in these numbers",
            err=True,
        )


PART_NAMES = {
    "captures": "captures",
    "trash": "trash",
    "derived": "search index, history of changes",
    "catalog": "catalog and its copies",
    "other": "other files",
}
KIND_NAMES = {
    "web": "web pages and answers of servers",
    "video": "video",
    "audio": "audio",
    "image": "pictures",
    "document": "documents",
    "archive": "archives",
    "data": "descriptions, lists and logs",
    "other": "other files",
}


@storage_app.command("use")
def storage_use(
    folder: Annotated[
        Path, typer.Argument(help="A storage, or a new or empty folder to make one in.")
    ],
    json_output: JsonOption = False,
) -> None:
    """Keep projects and captures in FOLDER from now on.

    Writes the folder into the settings file. Nothing is moved: `maruvan storage move` does
    that. Exit code 6 when the folder has other files, 8 when it cannot be made.
    """
    try:
        chosen = use_storage(folder)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if json_output:
        _print_json({"exit_code": 0, **chosen.to_dict()})
    else:
        typer.echo(f"storage: {chosen.root}{' (new)' if chosen.created else ''}")
        if not same(chosen.root, chosen.previous) and is_storage(chosen.previous):
            typer.echo(
                f"what was stored before stays in {chosen.previous}: use it with --storage",
                err=True,
            )
    _tell_environment(chosen.root)


@storage_app.command("move")
def storage_move(
    folder: Annotated[Path, typer.Argument(help="A new or empty folder, on any disk.")],
    keep_old: Annotated[
        bool, typer.Option("--keep-old", help="Copy, and leave the old folder as it is.")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", help="Move without asking.")] = False,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Move the storage with everything in it to FOLDER (FR-STO-14).

    On the same disk the folder is renamed. To another disk every file is copied and
    checked by SHA-256, and the old folder is deleted after the whole copy is there. After
    an interruption the same command goes on. The setting of `maruvan storage use` follows.

    In a terminal the command asks first; without a terminal, or with --json, it stops with
    exit code 2 and the plan until --yes is given (FR-AGT-08). Exit code 6 while jobs run in
    the storage or when FOLDER has other files.
    """
    try:
        plan = plan_move(storage or default_storage_root(), folder)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    what = f"{plan.files} files, {human_bytes(plan.bytes)}, from {plan.source} to {plan.target}"
    if keep_old:
        how = "copy"
        then = "The old folder stays."
    elif plan.same_disk and not plan.continues:
        how = "move"
        then = "Both folders are on one disk: the folder is renamed."
    else:
        how = "move"
        then = "The old folder is deleted after the copy is complete and checked."
    if not yes:
        asked = not json_output and _interactive()
        if asked:
            typer.echo(f"{how} {what}", err=True)
            typer.echo(then, err=True)
        if not asked or not typer.confirm(f"{how.capitalize()} the storage?", err=True):
            message = f"nothing was moved; run again with --yes to {how} {what}. {then}"
            if json_output:
                _print_json(
                    {"exit_code": int(ExitCode.USAGE), "message": message, "plan": plan.to_dict()}
                )
            else:
                typer.echo(message, err=True)
            raise typer.Exit(int(ExitCode.USAGE))
    level = OUTPUT.level()
    console = Console(verbosity=QUIET if json_output and level <= NORMAL else level)
    try:
        result = move_storage(plan, keep_old=keep_old, events=Emitter(console))
    except MaruvanError as exc:
        console.close()
        raise _fail(exc, json_output) from None
    finally:
        console.close()
    if result.leftover:
        typer.echo(
            f"warning: the storage is in {plan.target}, but the old folder {plan.source} could "
            f"not be deleted whole: {result.leftover}",
            err=True,
        )
    if json_output:
        _print_json({"exit_code": 0, **result.to_dict()})
    else:
        typer.echo(f"storage: {plan.target}")
        if result.config is None and not os.environ.get("MARUVAN_STORAGE"):
            typer.echo(
                f"the default storage is another one: use this one with --storage {plan.target}",
                err=True,
            )
    _tell_environment(plan.target)


def _tell_environment(root: Path) -> None:
    """MARUVAN_STORAGE wins over the setting: say so when it names another folder."""
    env = os.environ.get("MARUVAN_STORAGE")
    if env and not same(Path(env), root):
        typer.echo(
            f"warning: MARUVAN_STORAGE is {env} and wins over the setting: change it to {root} "
            "or remove it",
            err=True,
        )


def _tell_damage(root: Path) -> None:
    """After a run in a terminal: captures that an integrity check found damaged
    (FR-STO-16). An unusable catalog was reported by the run itself."""
    try:
        catalog = Catalog.open_existing(root)
        if catalog is not None:
            with catalog:
                note = damage_note(catalog, root)
            if note is not None:
                typer.echo(f"warning: {note}", err=True)
    except MaruvanError:
        pass


@contextmanager
def _catalog(storage: Path | None, json_output: bool) -> Iterator[Catalog]:
    """The catalog of the storage; its errors end the command with their exit code. What
    the user has to know about the storage goes to stderr first."""
    root = _root(storage, json_output)
    try:
        catalog = Catalog.open(root)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    try:
        _tell_recovery(catalog)
        note = damage_note(catalog, root)
        if note is not None:
            typer.echo(f"warning: {note}", err=True)
        yield catalog
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    finally:
        catalog.close()


@annotations_app.command("add")
def annotations_add(
    target: Annotated[
        str,
        typer.Argument(
            help="Project name or id (prj_...), capture id (cap_...) or folder, or entity id "
            "(ent_...) as `maruvan search` shows it."
        ),
    ],
    text: Annotated[str, typer.Argument(help="The text of the annotation.")],
    tags: Annotated[list[str] | None, typer.Option("--tag", help="A tag; repeatable.")] = None,
    author: Annotated[
        str | None, typer.Option("--author", help="Who wrote it; nothing is filled in by itself.")
    ] = None,
    capture: Annotated[
        str | None,
        typer.Option(
            "--capture", help="For an entity: the capture to read it from; the latest by default."
        ),
    ] = None,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Write an annotation to a project, a capture or an entity (FR-STO-15).

    A finished capture is never changed: annotations are kept in the catalog of the storage,
    and `maruvan annotations export` writes them to a file of their own.
    """
    root = Storage(_root(storage, json_output))
    with _catalog(storage, json_output) as catalog:
        found = find_target(root, catalog, target, capture=capture, collection=collection)
        item = add_annotation(catalog, found, text, tags=tags or (), author=author)
    if json_output:
        _print_json({"exit_code": 0, "annotation": item})
    else:
        typer.echo(f"{item['id']}: added to {found.kind} {found.id}")


@annotations_app.command("list")
def annotations_list(
    target: Annotated[
        str | None,
        typer.Argument(
            help="Only those of this project (with its captures and entities), capture (with "
            "its entities) or entity."
        ),
    ] = None,
    tag: Annotated[str | None, typer.Option("--tag", help="Only those with this tag.")] = None,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """List annotations, the oldest first."""
    with _catalog(storage, json_output) as catalog:
        items = _annotations_of(catalog, storage, target, collection, tag)
    if json_output:
        _print_json({"annotations": items})
        return
    if not items:
        typer.echo("no annotations", err=True)
    for item in items:
        typer.echo(_annotation_lines(item))


@annotations_app.command("edit")
def annotations_edit(
    annotation: Annotated[str, typer.Argument(help="Annotation id (ann_...).")],
    text: Annotated[
        str | None, typer.Argument(help="The new text; the old one stays without it.")
    ] = None,
    tags: Annotated[
        list[str] | None, typer.Option("--tag", help="The new tags, all of them; repeatable.")
    ] = None,
    no_tags: Annotated[bool, typer.Option("--no-tags", help="Take all tags off.")] = False,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Change the text or the tags of an annotation."""
    with _catalog(storage, json_output) as catalog:
        if tags and no_tags:
            raise UsageError("--tag and --no-tags cannot be used together")
        if text is None and not tags and not no_tags:
            raise UsageError("nothing to change: give a new text, --tag or --no-tags")
        item = change_annotation(
            catalog, annotation, text=text, tags=[] if no_tags else (tags or None)
        )
    if json_output:
        _print_json({"exit_code": 0, "annotation": item})
    else:
        typer.echo(f"{item['id']}: changed")


@annotations_app.command("delete")
def annotations_delete(
    annotations: Annotated[list[str], typer.Argument(help="Annotation ids (ann_...).")],
    yes: Annotated[
        bool, typer.Option("--yes", help="Delete without asking, after reading them.")
    ] = False,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Delete annotations for good, after a confirmation. They do not go to the trash.

    In a terminal the command asks; without a terminal, or with --json, it stops with exit
    code 2 and the list until --yes is given (FR-AGT-08).
    """
    with _catalog(storage, json_output) as catalog:
        ids = list(dict.fromkeys(annotations))
        items = [get_annotation(catalog, ref) for ref in ids]
        summary = f"{len(items)} annotation{'' if len(items) == 1 else 's'}"
        if not yes:
            asked = not json_output and sys.stdin.isatty() and sys.stderr.isatty()
            if not json_output:
                for item in items:
                    typer.echo(_annotation_lines(item), err=True)
            if not asked or not typer.confirm(
                f"Delete {summary} for good? This cannot be undone", default=False, err=True
            ):
                message = f"{summary} would be deleted for good; run again with --yes to delete"
                if json_output:
                    _print_json(
                        {
                            "exit_code": int(ExitCode.USAGE),
                            "message": message,
                            "annotations": items,
                        }
                    )
                else:
                    typer.echo(message, err=True)
                raise typer.Exit(int(ExitCode.USAGE))
        delete_annotations(catalog, ids)
    if json_output:
        _print_json({"exit_code": 0, "deleted": ids})
    else:
        typer.echo(f"deleted {summary}")


@annotations_app.command("export")
def annotations_export(
    target: Annotated[
        str | None,
        typer.Argument(help="Only those of this project, capture or entity; all by default."),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option("-o", "--output", help="Output file; annotations-TIME.json by default."),
    ] = None,
    tag: Annotated[str | None, typer.Option("--tag", help="Only those with this tag.")] = None,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Write annotations to a JSON file of their own (FR-STO-15), to share or keep beside the
    exported captures. It names what each annotation is about, so it is read without the
    archive."""
    with _catalog(storage, json_output) as catalog:
        items = _annotations_of(catalog, storage, target, collection, tag)
        if not items:
            raise UsageError("there are no annotations to export")
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        path = export_annotations(items, output or Path.cwd() / f"annotations-{stamp}.json")
    if json_output:
        _print_json({"exit_code": 0, "path": str(path), "annotations": len(items)})
    else:
        typer.echo(f"exported: {path} ({len(items)})")


def _annotations_of(
    catalog: Catalog,
    storage: Path | None,
    target: str | None,
    collection: str | None,
    tag: str | None,
) -> list[dict[str, Any]]:
    root = Storage(storage or default_storage_root())
    wanted = target_filter(root, target, collection) if target is not None else None
    return list_annotations(catalog, wanted, tag=tag)


def _annotation_lines(item: dict[str, Any]) -> str:
    """An annotation in a terminal: what it is about, then its text."""
    about = item["target"]
    name = about["project_name"]
    head = [item["id"], item["created_at"][:10], about["kind"], about["id"]]
    if name and about["kind"] == "project":
        head[-1] = name
    elif about["kind"] == "entity" and (about["title"] or about["url"]):
        head.append(about["title"] or about["url"])
    if item["author"]:
        head.append(f"by {item['author']}")
    if item["tags"]:
        head.append(f"[{', '.join(item['tags'])}]")
    if not item["in_storage"]:
        head.append("(not in the storage any more)")
    return "  ".join(head) + "".join(f"\n    {line}" for line in item["text"].splitlines())


@jobs_app.command("list")
def jobs_list(
    state: Annotated[
        list[str] | None,
        typer.Option("--state", help=f"Only jobs in this state (repeat): {', '.join(JOB_STATES)}."),
    ] = None,
    project: Annotated[
        str | None, typer.Option("--project", help="Only jobs of this project (name or id).")
    ] = None,
    limit: Annotated[
        int, typer.Option("--limit", min=1, max=10_000, help="At most this many jobs.")
    ] = 50,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """List jobs, the newest first (FR-JOB-01).

    A job whose process ended without finishing it (killed, the computer turned off) is
    shown as interrupted once its lease runs out, 60 s after the last heartbeat.
    """
    root = _root(storage, json_output)
    if not root.is_dir():
        items: list[dict[str, Any]] = []  # no storage yet, so no jobs
        path = root / "maruvan.db"
    else:
        with _catalog(storage, json_output) as catalog:
            items = list_jobs(catalog, states=tuple(state or ()), project=project, limit=limit)
            path = catalog.path
    if json_output:
        _print_json({"catalog": str(path), "jobs": items})
        return
    if not items:
        typer.echo("no jobs yet")
    for item in items:
        code = "" if item["exit_code"] is None else f"exit {item['exit_code']}"
        typer.echo(
            f"{item['job_id']}  {item['state']:<11} {item['created_at'] or '':<20} "
            f"{_job_subject(item):<24} {code:<8} "
            f"{item['capture_id'] or ''}".rstrip()
        )


def _job_subject(job: dict[str, Any]) -> str:
    """What a job is about: its project, or the storage for an integrity check."""
    if job["kind"] == "verify":
        return "(integrity check)"
    return str(job["project"] or job["project_id"] or "")


@jobs_app.command("show")
def jobs_show(
    job_id: Annotated[str, typer.Argument(help="Job id (job_...).")],
    events: Annotated[
        int, typer.Option("--events", min=0, max=10_000, help="How many last events to show.")
    ] = 20,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Show a job and its last events (FR-JOB-02)."""
    with _catalog(storage, json_output) as catalog:
        document = get_job(catalog, job_id, events=events)
    if json_output:
        _print_json(document)
        return
    for key in (
        "job_id",
        "kind",
        "state",
        "project",
        "collection",
        "created_at",
        "started_at",
        "finished_at",
        "exit_code",
        "message",
        "capture_id",
        "lease_owner",
        "lease_expires_at",
        "cancel_requested_at",
    ):
        if document.get(key) is not None:
            typer.echo(f"{key}: {document[key]}")
    if document.get("progress"):
        typer.echo(f"progress: {json.dumps(document['progress'], ensure_ascii=False)}")
    shown, total = len(document["events"]), document["events_total"]
    if shown:
        typer.echo(f"events ({shown} of {total}):" if shown < total else "events:")
    for event in document["events"]:
        typer.echo(f"  {_event_line(event)}")


def _event_line(event: dict[str, Any]) -> str:
    details = {k: v for k, v in event.items() if k not in ("ts", "event", "level")}
    text = details.pop("message", None) or details.pop("state", None) or ""
    extra = json.dumps(details, ensure_ascii=False) if details else ""
    level = event.get("level") or ""
    return f"{event['ts']}  {event['event']:<8} {level:<7} {text} {extra}".rstrip()


WATCH_POLL = 1.0
"""Seconds between looks at the catalog in `maruvan jobs watch`."""


@jobs_app.command("watch")
def jobs_watch(
    job_id: Annotated[str, typer.Argument(help="Job id (job_...).")],
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Follow a job: print its events as they come, until it ends (FR-JOB-02).

    With --json, one JSON object per line: each event, then the exit code and the job.
    The exit code is that of the job: 0 when it completed, its own code otherwise (1 when
    it has none, 130 when it was cancelled). Ctrl+C stops watching, not the job.
    """
    after = 0
    with _catalog(storage, json_output) as catalog:
        try:
            while True:
                job, events = events_after(catalog, job_id, after)
                for number, event in events:
                    after = number
                    if json_output:
                        typer.echo(json.dumps(event, ensure_ascii=False))
                    else:
                        typer.echo(_event_line(event))
                if job["state"] not in ("queued", "running") and not events:
                    break
                if not events:
                    time.sleep(WATCH_POLL)
        except KeyboardInterrupt:
            raise typer.Exit(130) from None
    if job["state"] == "completed":
        code = 0
    elif job["exit_code"] is not None:
        code = int(job["exit_code"])
    else:
        code = 130 if job["state"] == "cancelled" else int(ExitCode.ERROR)
    if json_output:  # JSON Lines: the events, then this last line
        typer.echo(json.dumps({"exit_code": code, "job": job}, ensure_ascii=False))
    else:
        typer.echo(f"{job_id}: {job['state']}" + (f": {job['message']}" if job["message"] else ""))
    raise typer.Exit(code)


@jobs_app.command("cancel")
def jobs_cancel(
    job_id: Annotated[str, typer.Argument(help="Job id (job_...).")],
    discard: Annotated[
        bool,
        typer.Option(
            "--discard",
            help="Move what the run saved to the trash instead of keeping it for a resume.",
        ),
    ] = False,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Stop a job, from any process or computer that shares the storage (FR-JOB-05).

    A queued or paused job is cancelled at once. The run of a running job sees the request
    within about 2 s and stops as on Ctrl+C: a resumable capture keeps its state, and the
    same command continues it. With --discard the partial capture goes to the trash instead
    (FR-JOB-14). Exit code 6 when the job has ended.
    """
    root = Storage(_root(storage, json_output))
    trashed: list[TrashItem] = []
    with _catalog(storage, json_output) as catalog:
        document = request_cancel(catalog, job_id, discard=discard)
    if discard and document["state"] == "cancelled" and document.get("project"):
        # nobody runs it: the partial capture kept for it goes to the trash now
        project_dir = root.project_dir(document["collection"] or "default", document["project"])
        try:
            trashed = [trash_capture(root, path) for path in partial_captures(project_dir)]
        except MaruvanError as exc:
            raise _fail(exc, json_output) from None
    if json_output:
        _print_json({**document, "trashed": [item.to_dict() for item in trashed]})
        return
    if document["state"] == "cancelled":
        typer.echo(f"cancelled: {job_id}")
        for item in trashed:
            typer.echo(f"moved to the trash: {item.original}, id {item.id}")
    else:
        later = " and moves its partial capture to the trash" if discard else ""
        typer.echo(f"cancel requested: {job_id}; its run stops within about 10 s{later}")


@jobs_app.command("pause")
def jobs_pause(
    job_id: Annotated[str, typer.Argument(help="Job id (job_...).")],
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Pause a job (FR-JOB-14): a queued one at once; a running one stops within
    about 2 s, as on Ctrl+C, and a resumable capture keeps its state. `maruvan jobs resume`
    queues it again. Exit code 6 when the job is not queued or running.
    """
    with _catalog(storage, json_output) as catalog:
        document = request_pause(catalog, job_id)
    if json_output:
        _print_json(document)
        return
    if document["state"] == "paused":
        typer.echo(f"paused: {job_id}; `maruvan jobs resume {job_id}` queues it again")
    else:
        typer.echo(f"pause requested: {job_id}; its run stops within about 10 s")


@jobs_app.command("resume")
def jobs_resume(
    job_id: Annotated[str, typer.Argument(help="Job id (job_...).")],
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Queue a paused job again (FR-JOB-14). `maruvan worker` runs it, and a resumable
    capture continues where it stopped. Exit code 6 when the job is not paused.
    """
    root = _root(storage, json_output)
    with _catalog(storage, json_output) as catalog:
        document = request_resume(catalog, job_id, root)
    if json_output:
        _print_json(document)
        return
    typer.echo(f"queued again: {job_id}; `maruvan worker` runs it")


@app.command("worker")
def worker_command(
    workers: Annotated[
        int,
        typer.Option(
            "--workers",
            min=1,
            max=64,
            help="Jobs run at the same time, over all workers of the storage (default 2).",
        ),
    ] = 2,
    exit_when_idle: Annotated[
        bool,
        typer.Option("--exit-when-idle", help="Stop once nothing is left to take and to run."),
    ] = False,
    verify_every: Annotated[
        int,
        typer.Option(
            "--verify-every",
            min=0,
            metavar="DAYS",
            help=f"Check captures not checked for this many days (default {MAX_AGE_DAYS}); "
            "0: no integrity checks.",
        ),
    ] = MAX_AGE_DAYS,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Run the queued jobs of the storage and the projects with a schedule (FR-JOB-01,
    FR-SCH-01).

    Jobs added by `maruvan run --queue` are taken by priority, then in order, each run as
    a `maruvan run` process with the environment of the worker (for ${VAR} in project
    files). At most --workers jobs run at the same time, however many workers share the
    storage, and one job of a project at a time. Ctrl+C or SIGTERM stops the runs as
    Ctrl+C would and puts their jobs back in the queue; a second Ctrl+C kills them. Exit
    code 0, or 130 when stopped.

    When the disk of the storage goes away, the jobs pause: the worker stops their runs,
    looks for the storage every second and runs them again once it is back. With
    --exit-when-idle it ends with exit code 8 instead (FR-STO-14). Without a network
    connection the jobs that need one wait for it (FR-NET-08).

    A project whose schedule is due is queued behind the jobs that you queue (`maruvan
    schedule list`). A new or changed schedule works after a minute.

    On start and once a day it also runs `maruvan verify --due` beside the jobs, at a low
    priority, and warns about damaged captures (FR-STO-16).
    """
    root = _root(storage, json_output)
    with _catalog(storage, json_output) as catalog:
        worker = Worker(
            root,
            workers=workers,
            exit_when_idle=exit_when_idle,
            verify_every=verify_every,
            report=_worker_report(root, json_output),
        )
        if not json_output:
            typer.echo(
                f"worker {worker.holder}: up to {workers} jobs at a time ({catalog.path})",
                err=True,
            )
        _work(worker, catalog, json_output)
        path = catalog.path
    code = 130 if worker.stopping else int(ExitCode.OK)
    if json_output:
        _print_json(
            {
                "exit_code": code,
                "catalog": str(path),
                "jobs": worker.finished,
                "notifications": worker.told,
                "integrity_checks": worker.checks,
            }
        )
    raise typer.Exit(code)


def _worker_report(root: Path, json_output: bool) -> Callable[[str, dict[str, Any]], None]:
    """What a worker tells on stderr."""

    def report(kind: str, item: dict[str, Any]) -> None:
        if json_output and kind != "warning":
            return
        if kind == "started":
            typer.echo(
                f"started {item['job_id']}: {item['project']} ({item['collection']})", err=True
            )
        elif kind == "finished":
            code = "" if item["exit_code"] is None else f", exit {item['exit_code']}"
            typer.echo(f"{item['state']} {item['job_id']}: {item['project']}{code}", err=True)
        elif kind == "notification":
            typer.echo(f"notification: {_notice(item)}", err=True)
        elif kind == "checked":
            typer.echo(
                f"integrity check {item['job_id']}: {item['captures']} captures, "
                f"{len(item['damaged'])} damaged",
                err=True,
            )
        elif kind == "resumed":
            typer.echo(f"the storage {root} is back: the jobs go on", err=True)
        elif kind == "online":
            typer.echo("the network is back: the jobs go on", err=True)
        else:
            typer.echo(f"warning: {item['message']}", err=True)

    return report


def _work(worker: Worker, catalog: Catalog, json_output: bool) -> None:
    """Run a worker until it ends; Ctrl+C and SIGTERM stop it."""

    def on_signal(signum: int, frame: object) -> None:
        if worker.stops == 0 and not json_output:
            typer.echo("stopping: the runs go back to the queue", err=True)
        worker.stop()

    handled = [signal.SIGINT, signal.SIGTERM]
    if sys.platform == "win32":
        handled.append(signal.SIGBREAK)
    previous = {signum: signal.signal(signum, on_signal) for signum in handled}
    try:
        worker.run(catalog)
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


@schedule_app.command("list")
def schedule_list(
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """List the projects that run by a schedule, the next one first (FR-SCH-01).

    The times are local, in --json they are in UTC. They run while `maruvan worker` or
    `maruvan serve` is running, or when `maruvan schedule tick` looks.
    """
    root = _root(storage, json_output)
    try:
        with _existing(root) as catalog:
            items = overview(catalog, root)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    items = [item for item in items if collection in (None, item["collection"])]
    if json_output:
        _print_json({"storage": str(root), "schedules": items})
        return
    if not items:
        typer.echo("no project has a schedule yet; `maruvan schedule set NAME --every 1d` adds one")
    for item in items:
        _print_schedule(item)


@schedule_app.command("set")
def schedule_set(
    name: Annotated[str, typer.Argument(help="Project name.")],
    every: Annotated[
        str | None,
        typer.Option("--every", help="An interval: 30m, 6h, 1d, 2w or 1mo."),
    ] = None,
    cron: Annotated[
        str | None,
        typer.Option(
            "--cron", help='Five fields of crontab in local time, as "0 3 * * *" for 03:00.'
        ),
    ] = None,
    incremental: Annotated[
        bool | None,
        typer.Option(
            "--incremental/--full",
            help="Save only what is new or changed since the last capture, or everything "
            "(default).",
        ),
    ] = None,
    full_after: Annotated[
        int | None,
        typer.Option(
            "--full-after",
            min=1,
            metavar="N",
            help="With --incremental: a full capture after N incremental ones "
            f"(default {FULL_AFTER}).",
        ),
    ] = None,
    window: Annotated[
        str | None,
        typer.Option("--window", help="Start only in these local hours: 22:00-06:00; any: always."),
    ] = None,
    catch_up: Annotated[
        bool | None,
        typer.Option(
            "--catch-up/--no-catch-up",
            help="Make up for runs missed while the computer was off, by one run (default), or "
            "wait for the next.",
        ),
    ] = None,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Give a project a schedule, or change it (FR-SCH-01, FR-SCH-02).

    The `schedule` section goes into the project file of the storage; what no option names
    stays as it is, and a paused schedule goes on. If you keep the project file elsewhere, write
    the section there too: `maruvan run FILE` stops with a conflict (exit code 6) while the two
    differ.
    """
    root = Storage(_root(storage, json_output))
    try:
        if every is not None and cron is not None:
            raise UsageError("give --every or --cron, not both")
        folder = find_project(root, name, collection)
        section = dict(_section_of(folder))
        if every is not None or cron is not None:
            section.pop("every", None)
            section.pop("cron", None)
        given = {"every": every, "cron": cron, "full_after": full_after, "catch_up": catch_up}
        section.update({key: value for key, value in given.items() if value is not None})
        if incremental is not None:
            section["mode"] = "incremental" if incremental else "full"
        if window == "any":
            section.pop("window", None)
        elif window is not None:
            start, dash, end = window.partition("-")
            if not dash:
                raise UsageError(f"not a window: {window!r} (use 22:00-06:00)")
            section["window"] = {"start": start.strip(), "end": end.strip()}
        if "every" not in section and "cron" not in section:
            raise UsageError("give --every or --cron: the project has no schedule yet")
        strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
        warnings = change_schedule(folder, section, strategies)
        with _existing(root.root) as catalog:
            go_on(catalog, folder)
    except InvalidProject as exc:
        for problem in exc.problems:
            if problem.severity == "error":
                typer.echo(_format_problem(name, problem.to_dict()), err=True)
        raise _fail(exc, json_output) from None
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    for problem in warnings:
        typer.echo(_format_problem(name, problem.to_dict()), err=True)
    _tell_schedule(root.root, folder, json_output)


@schedule_app.command("remove")
def schedule_remove(
    name: Annotated[str, typer.Argument(help="Project name.")],
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Take the schedule out of the project file of the storage; the project stays."""
    root = Storage(_root(storage, json_output))
    try:
        folder = find_project(root, name, collection)
        had = bool(_section_of(folder))
        if had:
            change_schedule(folder, None)
        resume(folder)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if json_output:
        _print_json({"exit_code": 0, "project": folder.name, "removed": had})
    else:
        typer.echo(f"{folder.name} {'runs only on request now' if had else 'has no schedule'}")


@schedule_app.command("pause")
def schedule_pause(
    name: Annotated[str, typer.Argument(help="Project name.")],
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Stop the schedule of a project for a time; `maruvan schedule resume` goes on.

    A run that is in the queue already stays there: `maruvan jobs cancel` ends it.
    """
    _switch_schedule(name, True, storage, collection, json_output)


@schedule_app.command("resume")
def schedule_resume(
    name: Annotated[str, typer.Argument(help="Project name.")],
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Let a paused schedule go on, as if it was new: an interval counts from the last capture,
    so the project may run at once.

    The schedule of a project that came with a package (`maruvan import`) is paused until
    this command.
    """
    _switch_schedule(name, False, storage, collection, json_output)


@schedule_app.command("tick")
def schedule_tick(
    workers: Annotated[
        int,
        typer.Option("--workers", min=1, max=64, help="Projects run at the same time (default 2)."),
    ] = 2,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Run the projects whose schedule is due, then end (FR-SCH-01, FR-SCH-03).

    For cron, a systemd timer or the Task Scheduler, where `maruvan worker` does not run all
    the time: call it as often as a run may be late, for example every 10 minutes. A call
    while another one still runs a project does no harm. Jobs of `maruvan run --queue` stay
    in the queue.

    Exit code 0 when every run passed or nothing was due, else that of the failed runs, 1 when
    they differ, 130 when stopped. A run that failed because of the network is tried again by
    the next calls, two more times.
    """
    root = _root(storage, json_output)
    with _catalog(storage, json_output) as catalog:
        worker = Worker(
            root,
            workers=workers,
            exit_when_idle=True,
            origins=("schedule",),
            scheduler=Scheduler(root),
            report=_worker_report(root, json_output),
        )
        _work(worker, catalog, json_output)
        path = catalog.path
    codes = [job["exit_code"] for job in worker.finished if job["exit_code"] is not None]
    code = 130 if worker.stopping else combine(codes)
    if json_output:
        _print_json(
            {
                "exit_code": code,
                "catalog": str(path),
                "jobs": worker.finished,
                "notifications": worker.told,
            }
        )
    elif not worker.finished:
        typer.echo("nothing was due", err=True)
    raise typer.Exit(code)


@notifications_app.command("list")
def notifications_list(
    unread: Annotated[bool, typer.Option("--unread", help="Only those that are not read.")] = False,
    everything: Annotated[
        bool,
        typer.Option(
            "--all", help="Also the captures that found a change which no rule of theirs names."
        ),
    ] = False,
    project: Annotated[str | None, typer.Option(help="Only of this project.")] = None,
    limit: Annotated[int, typer.Option(min=1, max=500, help="How many.")] = 20,
    cursor: Annotated[
        str | None, typer.Option(help="next_cursor of the previous page: the next page.")
    ] = None,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """List what happened while nobody looked, the newest first (FR-SCH-04): captures that found
    something new, changed or gone, scheduled runs that failed, damaged captures.

    A star marks what is not read yet. `maruvan notifications rules NAME` says what a project
    tells.
    """
    root = _root(storage, json_output)
    items: list[dict[str, Any]] = []
    after, count = None, 0
    try:
        if unread and everything:
            raise UsageError("give --unread or --all, not both")
        project_id = None
        if project is not None:
            project_id = _project_id(find_project(Storage(root), project, collection))
        with _existing(root) as catalog:
            if catalog is not None:
                items, after, count = page_notifications(
                    catalog,
                    unread=unread,
                    every=everything,
                    project_id=project_id,
                    limit=limit,
                    cursor=cursor,
                )
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if json_output:
        _print_json(
            {"storage": str(root), "unread": count, "notifications": items, "next_cursor": after}
        )
        return
    if not items:
        typer.echo("nothing new" if unread else "no notifications yet")
    for item in items:
        when = datetime.fromisoformat(item["at"]).astimezone().strftime("%Y-%m-%d %H:%M")
        typer.echo(f"{' ' if item['read'] else '*'} {when}  {_notice(item)}")
        for line in _notice_hints(item):
            typer.echo(f"{'':<20}{line}")
    if after:
        typer.echo(f"more: add --cursor '{after}'")


@notifications_app.command("read")
def notifications_read(
    ids: Annotated[
        list[str] | None, typer.Argument(metavar="[ID]...", help="Notification ids (ntf_...).")
    ] = None,
    everything: Annotated[bool, typer.Option("--all", help="All of them.")] = False,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Mark notifications as read. They stay in the list."""
    root = _root(storage, json_output)
    count = 0
    try:
        if bool(ids) == everything:
            raise UsageError("give the ids of notifications, or --all")
        with _existing(root) as catalog:
            if catalog is not None:
                count = read_notifications(catalog, ids or None)
            elif ids:
                raise UsageError(f"no notification {ids[0]!r}")
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if json_output:
        _print_json({"exit_code": 0, "read": count})
    else:
        typer.echo(f"{count} marked as read")


@notifications_app.command("rules")
def notifications_rules(
    name: Annotated[str, typer.Argument(help="Project name.")],
    new: Annotated[
        int | None,
        typer.Option("--new", min=0, metavar="N", help="Tell of N new objects or more; 0: never."),
    ] = None,
    changed: Annotated[
        int | None,
        typer.Option("--changed", min=0, metavar="N", help="Of N changed ones or more; 0: never."),
    ] = None,
    gone: Annotated[
        int | None,
        typer.Option("--gone", min=0, metavar="N", help="Of N that are gone or more; 0: never."),
    ] = None,
    text: Annotated[
        str | None,
        typer.Option(
            "--text",
            metavar="SHARE",
            help="Where only the text changed, count it from this share of its words on: 20%; "
            "0: any change.",
        ),
    ] = None,
    failed: Annotated[
        bool | None,
        typer.Option("--failed/--no-failed", help="Tell of scheduled runs that fail."),
    ] = None,
    default: Annotated[
        bool,
        typer.Option(
            "--default",
            help="Take the rules out: a project with a schedule tells of everything, another of "
            "nothing.",
        ),
    ] = False,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Show what a project tells, or change it (FR-SCH-04).

    The rules are the section `notify` of the project file in the storage; what no option names
    stays as it is. If you keep the project file elsewhere, write the section there too:
    `maruvan run FILE` stops with a conflict (exit code 6) while the two differ.
    """
    warnings: list[Problem] = []
    try:
        folder = find_project(Storage(_root(storage, json_output)), name, collection)
        rules, own = stored_rules(folder)
        given: dict[str, Any] = {
            key: value or None
            for key, value in (("new", new), ("changed", changed), ("gone", gone))
            if value is not None
        }
        if text is not None:
            given["text"] = _share(text)
        if failed is not None:
            given["failed"] = failed
        if default and given:
            raise UsageError("--default takes the rules out: give no other rule with it")
        if default or given:
            strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
            wanted = None if default else replace(rules, **given)
            if own or not default:
                warnings = change_rules(folder, wanted, strategies)
            rules, own = stored_rules(folder)
    except InvalidProject as exc:
        for problem in exc.problems:
            if problem.severity == "error":
                typer.echo(_format_problem(name, problem.to_dict()), err=True)
        raise _fail(exc, json_output) from None
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    for problem in warnings:
        typer.echo(_format_problem(name, problem.to_dict()), err=True)
    if json_output:
        about_it = {"project": folder.name, "collection": folder.parents[1].name}
        _print_json({"exit_code": 0, **about_it, "rules": rules.to_dict(), "own": own})
        return
    told = [
        f"{word} from {least} on" if least > 1 else f"{word}: any"
        for word, least in (("new", rules.new), ("changed", rules.changed), ("gone", rules.gone))
        if least is not None
    ]
    if rules.text is not None and rules.changed is not None:
        told.append(f"a text only if {rules.text}% of its words changed")
    told.append("failed runs of the schedule" if rules.failed else "no failed runs")
    typer.echo(f"{folder.name} tells: {', '.join(told)}{'' if own else ' (default)'}")


def _share(text: str) -> int | None:
    """A share of the words in percent, None for any change."""
    number = text.strip().removesuffix("%").strip()
    if not (number.isascii() and number.isdigit() and int(number) <= 100):
        raise UsageError(f"not a share: {text!r} (use 20%)")
    return int(number) or None


def _project_id(folder: Path) -> str:
    project_id = read_id((folder / "project.yaml").read_text(encoding="utf-8"))
    if project_id is None:
        raise UsageError(f"{folder} has no project id: it was not registered by maruvan run")
    return project_id


def _notice(item: dict[str, Any]) -> str:
    """One line about a notification."""
    where = f"{item['collection']}/{item['project']}"
    if item["kind"] == "changes":
        words = [f"{count} {name}" for name, count in item["changes"].items() if count]
        if item["counted"] is not None:
            words.append(f"{item['counted']} of the changes are large")
        return f"{where}  {', '.join(words)}"
    if item["kind"] == "damaged":
        return f"{where}  damaged capture: {item['message']}"
    what = "the run waits for you" if item["state"] == "awaiting_input" else "the run failed"
    times = f", {item['times']} times since {item['since'][:10]}" if item["times"] > 1 else ""
    return f"{where}  {what}{times}: {item['message'] or 'no message'}"


def _notice_hints(item: dict[str, Any]) -> list[str]:
    """What to run next, and the id for `maruvan notifications read`."""
    hints = [] if item["notification_id"] is None else [item["notification_id"]]
    if item["kind"] == "changes" and item["capture_id"] and item["before"]:
        pair = f"{item['before']} {item['capture_id']}"
        hints.append(f"maruvan captures diff {item['project']} {pair}")
    elif item["kind"] == "damaged" and item["capture_id"]:
        hints.append(f"maruvan verify {item['capture_id']}")
    elif item["kind"] == "failed":
        hints.append(f"maruvan jobs show {item['job_id']}")
    return hints


def _switch_schedule(
    name: str,
    paused: bool,
    storage: Path | None,
    collection: str | None,
    json_output: bool,
) -> None:
    root = Storage(_root(storage, json_output))
    try:
        folder = find_project(root, name, collection)
        if not _section_of(folder):
            raise UsageError(f"project {folder.name} has no schedule: `maruvan schedule set`")
        with _existing(root.root) as catalog:
            switch(catalog, folder, paused=paused)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    _tell_schedule(root.root, folder, json_output)


def _section_of(folder: Path) -> dict[str, Any]:
    """The ``schedule`` of a stored project; empty when it has none."""
    try:
        section = load_project(folder / "project.yaml").data.get("schedule")
    except ProjectFileError as exc:
        raise InvalidProject(exc.problems) from None
    return section if isinstance(section, dict) else {}


@contextlib.contextmanager
def _existing(root: Path) -> Iterator[Catalog | None]:
    """The catalog of the storage, None when there is none yet."""
    catalog = Catalog.open_existing(root)
    try:
        yield catalog
    finally:
        if catalog is not None:
            catalog.close()


def _tell_schedule(root: Path, folder: Path, json_output: bool) -> None:
    """The schedule of one project after a change of it."""
    scheduled = read_schedule(folder / "project.yaml")
    assert scheduled is not None
    with _existing(root) as catalog:
        progress = {} if catalog is None else progress_of(catalog)
    item = about(scheduled, progress.get(scheduled.project_id))
    if json_output:
        _print_json({"exit_code": 0, **item})
        return
    _print_schedule(item)
    if not item["paused"]:
        typer.echo(
            "it runs while `maruvan worker` or `maruvan serve` is running, or by "
            "`maruvan schedule tick` from cron",
            err=True,
        )


def _timing(section: dict[str, Any]) -> str:
    """A schedule in words: ``every 1d, incremental, 22:00-06:00``."""
    words = [f"every {section['every']}" if section.get("every") else f"cron {section.get('cron')}"]
    words += [section["mode"]] if section.get("mode") else []
    if section.get("window"):
        words.append(f"{section['window'].get('start')}-{section['window'].get('end')}")
    return ", ".join(words)


def _print_schedule(item: dict[str, Any]) -> None:
    section = item["schedule"]
    if item["problem"] is not None:
        when = "cannot run"
    elif item["paused"]:
        when = "paused"
    else:
        moment = datetime.fromisoformat(item["next_run_at"]).astimezone()
        when = moment.strftime("%Y-%m-%d %H:%M")
    typer.echo(f"{when:<16}  {item['collection']}/{item['project']}  {_timing(section)}")
    for note in (item["problem"], item["note"]):
        if note:
            typer.echo(f"{'':<16}  {note}")


@app.command("search")
def search_command(
    query: Annotated[
        str,
        typer.Argument(
            help='Words to find (all of them), "an exact phrase", -excluded, a OR b, prefix*, '
            "author:NAME, site:example.org, type:pdf."
        ),
    ],
    project: Annotated[str | None, typer.Option(help="Only this project.")] = None,
    kind: Annotated[
        str | None, typer.Option(help=f"Only this entity kind: {', '.join(entity_kinds())}.")
    ] = None,
    platform: Annotated[
        str | None, typer.Option(help="Only from this platform, such as telegram or wordpress.")
    ] = None,
    since: Annotated[
        str | None, typer.Option(metavar="DAY", help="Only from this day on, such as 2026-03-01.")
    ] = None,
    until: Annotated[str | None, typer.Option(metavar="DAY", help="Only up to this day.")] = None,
    capture: Annotated[
        str | None,
        typer.Option(help="Only this capture: id, path or project name (its latest capture)."),
    ] = None,
    sort: Annotated[
        str, typer.Option(help=f"Order of the results: {', '.join(SEARCH_SORTS)}.")
    ] = "relevance",
    facets: Annotated[
        bool,
        typer.Option(
            "--facets",
            help="Also count the results by project, kind, type, author, year and so on.",
        ),
    ] = False,
    limit: Annotated[
        int, typer.Option(min=1, max=SEARCH_MAX_LIMIT, help="Results per page.")
    ] = SEARCH_LIMIT,
    cursor: Annotated[
        str | None, typer.Option(help="next_cursor of the previous page: the next page.")
    ] = None,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Search the entities of the captures: posts, messages, pages, files (FR-SRCH-01).

    The search index in the storage is brought up to date with the finished captures
    first. Russian and English word forms match each other ("архивы" finds "архив").
    PDF, DOCX, ODT, text and Markdown files are found by what is in them too: a search
    reads new ones for up to about ten seconds and says how many are left (FR-SRCH-02).
    """
    try:
        document = search_entities(
            Storage(_root(storage, json_output)),
            query,
            project=project,
            collection=collection,
            kind=kind,
            platform=platform,
            since=since,
            until=until,
            capture=capture,
            sort=cast(SearchSort, sort),  # the search refuses any other
            limit=limit,
            cursor=cursor,
            facets=facets,
        )
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    index = document["index"]
    if not json_output and not OUTPUT.quiet:
        if index["added"] or index["removed"]:
            typer.echo(
                f"search index: {index['added']} captures added ({index['entities']} entities), "
                f"{index['removed']} removed",
                err=True,
            )
        if index["busy"]:
            typer.echo(
                "warning: another process is updating the search index; results may miss "
                "the newest captures",
                err=True,
            )
        unread = index["unread_documents"]
        if unread:
            typer.echo(
                f"{unread} document{' is' if unread == 1 else 's are'} not read yet: found by "
                "name only. Every search reads more of them, `maruvan reindex` all",
                err=True,
            )
    for error in index["errors"]:
        if not json_output:
            typer.echo(f"warning: not indexed: {error['capture']}: {error['error']}", err=True)
    if json_output:
        _print_json(document)
        return
    total = document["total"]
    typer.echo(f"{total} result{'' if total == 1 else 's'} for {query!r}")
    start = cursor_offset(cursor)
    for number, item in enumerate(document["results"], start + 1):
        typer.echo(f"{number}. [{item['kind']}] {item['title'] or '(no title)'}")
        when = f" · {item['created_at']}" if item["created_at"] else ""
        page = f" · page {item['page']}" if item["page"] else ""
        typer.echo(
            f"   {item['collection']}/{item['project']}{when}{page} · {item['entity_id']} · "
            f"{item['capture_id']}"
        )
        if item["url"]:
            typer.echo(f"   {item['url']}")
        if item["snippet"]:
            typer.echo(f"   {item['snippet']}")
    if document["next_cursor"]:
        typer.echo(f"more: add --cursor {document['next_cursor']}")
    for name, facet in document.get("facets", {}).items():
        values = [f"{one['value']} ({one['count']})" for one in facet["values"]]
        rest = facet["total"] - len(values)
        if values:
            typer.echo(f"{name}: {', '.join(values)}{f' and {rest} more' if rest > 0 else ''}")


@app.command("reindex")
def reindex_command(
    search_only: Annotated[
        bool,
        typer.Option("--search-only", help="Only the search index, not the catalog."),
    ] = False,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Build the catalog and the search index of the storage again from its folders
    (FR-STO-08, FR-SRCH-06).

    The catalog lists projects and captures again from the project files and packages; its
    history of jobs and the annotations stay. Every search brings the index up to date by
    itself; rebuild both when they seem wrong or after captures were changed by hand. All
    documents that no search has read yet are read, which may take long. The versions and
    deletions of every project are found again from all its captures. The
    captures are not changed. Exit code 3 when some projects or captures could not be read,
    6 when another process is updating the index.
    """
    root = _root(storage, json_output)
    catalog_document: dict[str, Any] | None = None
    history_document: dict[str, Any] | None = None
    level = OUTPUT.level()
    console = Console(verbosity=QUIET if json_output and level <= NORMAL else level)
    try:
        if not search_only:
            with _catalog(storage, json_output) as catalog:
                catalog_document = rebuild(catalog, root)
                history_document = rebuild_changes(catalog, root, progress=console)
        document = reindex_storage(Storage(root), progress=console)
    except MaruvanError as exc:
        console.close()
        raise _fail(exc, json_output) from None
    finally:
        console.close()  # also on Ctrl+C: the old index stays, and so must not the line
    index = document["search"]
    if catalog_document is not None:
        document = {"catalog": catalog_document, "history": history_document, **document}
    # one transaction: another process cannot take the index midway, so no `busy` here
    failed = any(one and one["errors"] for one in (index, catalog_document, history_document))
    code = ExitCode.PARTIAL if failed else ExitCode.OK
    document = {"exit_code": int(code), **document}
    if json_output:
        _print_json(document)
    else:
        if catalog_document is not None:
            for error in catalog_document["errors"]:
                typer.echo(
                    f"warning: not in the catalog: {error['path']}: {error['error']}", err=True
                )
            typer.echo(
                f"catalog: {catalog_document['projects']} projects, "
                f"{catalog_document['captures']} captures ({catalog_document['path']})"
            )
        if history_document is not None:
            for error in history_document["errors"]:
                typer.echo(f"warning: not compared: {error['path']}: {error['error']}", err=True)
            typer.echo(f"history: {history_document['captures']} captures compared")
        for error in index["errors"]:
            typer.echo(f"warning: not indexed: {error['capture']}: {error['error']}", err=True)
        typer.echo(
            f"search index: {index['captures']} captures, {index['entities']} entities, "
            f"{human_duration(console.elapsed())} ({index['path']})"
        )
        read = index["documents"]
        if any(read.values()):
            names = {"empty": "without text", "failed": "not readable", "unread": "not read yet"}
            others = [f"{read[one]} {name}" for one, name in names.items() if read[one]]
            typer.echo(f"documents: {', '.join([f'{read["read"]} read', *others])}")
    if code != ExitCode.OK:
        raise typer.Exit(int(code))


@app.command("export")
def export_command(
    target: Annotated[str, typer.Argument(help="Capture id, project name (latest) or path.")],
    fmt: Annotated[str, typer.Option("--format", help=f"{', '.join(EXPORT_FORMATS)}.")] = "bagit",
    output: Annotated[
        Path | None,
        typer.Option(
            "-o", "--output", help="Output file; for html a folder, or a ZIP if it ends in .zip."
        ),
    ] = None,
    files: Annotated[
        bool,
        typer.Option(
            "--files/--no-files", help="html: copy media and files into the view (default)."
        ),
    ] = True,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Export a capture.

    WACZ for web captures, BagIt ZIP for any capture, entities as JSON Lines or CSV, and
    a static HTML view (html) that opens in any browser without Maruvan (FR-EXP-01..05).
    """
    warnings: list[str] = []
    try:
        capture = find_capture(Storage(_root(storage, json_output)), target, collection)
        check_format(fmt)
        destination = output or default_output(capture, fmt, Path.cwd())
        warnings = export_warnings(capture, fmt)
        for warning in warnings:
            typer.echo(f"warning: {warning}", err=True)
        path = export_capture(capture, fmt, destination, files=files)
    except MaruvanError as exc:
        if json_output:
            _print_json({"error": str(exc)})
        else:
            typer.echo(str(exc), err=True)
        code = int(exc.exit_code) if exc.exit_code != ExitCode.ERROR else int(ExitCode.USAGE)
        raise typer.Exit(code) from None
    if json_output:
        _print_json(
            {
                "path": str(path),
                "format": fmt,
                "bytes": output_size(path),
                "capture": str(capture),
                "warnings": warnings,
            }
        )
    else:
        typer.echo(f"exported: {path}")
        if fmt == "html" and path.is_dir():
            typer.echo(f"open: {(path / 'index.html').resolve().as_uri()}")


@app.command("view")
def view_command(
    target: Annotated[str, typer.Argument(help="Capture id, project name (latest) or path.")],
    open_browser: Annotated[
        bool, typer.Option("--open/--no-open", help="Open the address in the browser (default).")
    ] = True,
    replay: Annotated[
        bool | None,
        typer.Option(
            "--replay/--static",
            help="Show the web copy, or the list of entities. By default websites are replayed.",
        ),
    ] = None,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Look at a capture in the browser, without a network, until Ctrl+C (FR-EXP-11).

    A saved website is replayed by ReplayWeb.page, with a list of its pages; it needs the
    extra maruvan[view]. Any other capture is shown as the HTML view of maruvan export, and
    with --static a website too, as the text of its pages. The
    address works only on this computer and only while the command runs; whoever has it can
    see the capture. With --json the address is one line of JSON on stdout.
    """
    root = _root(storage, json_output)
    try:
        capture = find_capture(Storage(root), target, collection)
        needed = chain_warning(capture) if chain_of(capture).missing else None
        with Viewer(capture, replay=replay) as viewer:
            opened = open_browser and _open_in_browser(viewer.url)
            if needed and not json_output:
                typer.echo(f"warning: {needed}", err=True)
            if json_output:
                document = {
                    "url": viewer.url,
                    "capture": str(capture),
                    "mode": "replay" if viewer.web else "static",
                    "opened": opened,
                    "pid": os.getpid(),
                    "warnings": [needed] if needed else [],
                }
                typer.echo(json.dumps(document, ensure_ascii=False))
            else:
                typer.echo(viewer.url)
                hint = "" if opened else "open the address in a browser on this computer; "
                typer.echo(f"{hint}Ctrl+C stops the view", err=True)
            with contextlib.suppress(KeyboardInterrupt):
                while True:
                    time.sleep(1)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None


@app.command("serve")
def serve_command(
    port: Annotated[
        int, typer.Option(min=0, max=65535, help="Port on 127.0.0.1; 0 takes a free one.")
    ] = 0,
    workers: Annotated[
        int,
        typer.Option(
            "--workers",
            min=1,
            max=64,
            help="Captures run at the same time, over all workers of the storage (default 2).",
        ),
    ] = 2,
    open_browser: Annotated[
        bool, typer.Option("--open/--no-open", help="Open the address in the browser (default).")
    ] = True,
    verify_every: Annotated[
        int,
        typer.Option(
            "--verify-every",
            min=0,
            metavar="DAYS",
            help=f"Check captures not checked for this many days (default {MAX_AGE_DAYS}); "
            "0: no integrity checks.",
        ),
    ] = MAX_AGE_DAYS,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Open the interface of Maruvan in the browser of this computer, until Ctrl+C (FR-UI-05).

    It saves links, shows the jobs and the library, and opens captures; saved websites need
    the extra maruvan[view]. It also runs the queued jobs, as maruvan worker does. The address
    works only on this computer and only while the command runs, and has a secret: whoever has
    it can use the interface. Its log file, which --json names, has the errors and the jobs.

    Ctrl+C stops the captures and puts their jobs back in the queue: the next maruvan serve or
    maruvan worker goes on with them. A second Ctrl+C kills them. With --json the address is
    one line of JSON on stdout.
    """
    root = _first_root(storage, json_output)
    with logging_to_file() as log_file:
        _serve(root, port, workers, verify_every, open_browser, json_output, log_file)


def _serve(
    root: Path,
    port: int,
    workers: int,
    verify_every: int,
    open_browser: bool,
    json_output: bool,
    log_file: Path | None,
) -> None:
    from .serve import Interface

    stopping = threading.Event()
    try:
        interface = Interface(root, port=port, workers=workers, verify_every=verify_every)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    _tell_recovery(interface.catalog)
    about = {
        "maruvan": __version__,
        "python": platform.python_version(),
        "system": platform.platform(),
        "storage": str(root),
        "workers": workers,
        "pid": os.getpid(),
    }
    log.info("the interface started", extra={"data": about})

    def on_signal(signum: int, frame: object) -> None:
        if stopping.is_set() or interface.worker.runs:
            interface.stop()
        stopping.set()

    handled = [signal.SIGINT, signal.SIGTERM]
    if sys.platform == "win32":
        handled.append(signal.SIGBREAK)
    elif signal.getsignal(signal.SIGHUP) == signal.SIG_DFL:  # not under nohup
        handled.append(signal.SIGHUP)  # the window of the terminal was closed
    previous = {signum: signal.signal(signum, on_signal) for signum in handled}
    try:
        with interface:
            opened = open_browser and _open_in_browser(interface.server.browser_url())
            if json_output:
                document = {
                    "url": interface.server.url,
                    "storage": str(root),
                    "opened": opened,
                    "pid": os.getpid(),
                    "log": str(log_file) if log_file else None,
                }
                typer.echo(json.dumps(document, ensure_ascii=False))
            else:
                typer.echo(interface.server.url)
                hint = "" if opened else "open the address in a browser on this computer; "
                typer.echo(f"{hint}Ctrl+C stops the interface and its captures", err=True)
            while not stopping.wait(1):
                pass
            if interface.worker.runs and not json_output:
                with contextlib.suppress(OSError):  # the terminal may be gone
                    typer.echo("stopping: the captures go back to the queue", err=True)
        log.info("the interface stopped")
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _open_in_browser(url: str) -> bool:
    """Open the default browser; False where there is no screen for one."""
    if sys.platform.startswith("linux") and not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        return False  # webbrowser would start a browser in this terminal
    try:
        return webbrowser.open(url)
    except webbrowser.Error:
        return False


@project_app.command("validate")
def project_validate(
    paths: Annotated[
        list[Path], typer.Argument(help="Project files or directories with project files.")
    ],
    json_output: JsonOption = False,
) -> None:
    """Check project files against the format and the options of their strategies."""
    files, missing = collect_project_files(paths)
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    results: list[dict[str, Any]] = []
    for path in files:
        try:
            project = load_project(path)
            problems = validate_project(project, strategies)
        except ProjectFileError as exc:
            problems = exc.problems
        results.append(
            {
                "path": str(path),
                "valid": not any(p.severity == "error" for p in problems),
                "problems": [p.to_dict() for p in problems],
            }
        )
    for path in missing:
        results.append(
            {"path": str(path), "valid": False, "problems": [Problem("file not found").to_dict()]}
        )

    all_valid = bool(results) and all(r["valid"] for r in results)
    if json_output:
        _print_json({"valid": all_valid, "files": results})
    else:
        for result in results:
            for problem in result["problems"]:
                typer.echo(_format_problem(result["path"], problem), err=True)
            status = "ok" if result["valid"] else "invalid"
            typer.echo(f"{result['path']}: {status}")
        if not results:
            typer.echo("no project files found", err=True)

    if missing or not results:
        raise typer.Exit(int(ExitCode.USAGE))
    if not all_valid:
        raise typer.Exit(int(ExitCode.INVALID))


@project_app.command("upgrade")
def project_upgrade(
    targets: Annotated[
        list[str] | None,
        typer.Argument(help="Project files, folders with them, or names of stored projects."),
    ] = None,
    all_projects: Annotated[
        bool, typer.Option("--all", help="Every project of the storage.")
    ] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Only say what would change.")] = False,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Bring project files to the format of this release (FR-PRJ-13).

    Only the version changes, the rest of the file stays as you wrote it. The file as it was is
    kept beside it, as `project.yaml.1.0.bak`. Older files work without this: an upgrade is for
    using the new fields in them. A file that would have an error then is left as it is.
    """
    if bool(targets) == all_projects:
        raise _fail(UsageError("give project files or names, or --all"), json_output)
    files: list[Path] = []
    try:
        for target in targets or []:
            if Path(target).exists():
                found, _ = collect_project_files([Path(target)])
                files += found
            else:
                root = Storage(_root(storage, json_output))
                files.append(find_project(root, target, collection) / "project.yaml")
        if all_projects:
            pattern = f"collections/{collection or '*'}/projects/*/project.yaml"
            files += sorted(_root(storage, json_output).glob(pattern))
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    done: list[dict[str, Any]] = []
    codes: list[int] = []
    for path in dict.fromkeys(files):
        try:
            result = upgrade_file(path, strategies, dry_run=dry_run)
        except MaruvanError as exc:
            problems = exc.problems if isinstance(exc, InvalidProject) else []
            for problem in problems:
                if problem.severity == "error":
                    typer.echo(_format_problem(str(path), problem.to_dict()), err=True)
            why = "it would have errors, so it stays as it was" if problems else str(exc)
            typer.echo(f"{path}: not upgraded: {why}", err=True)
            codes.append(int(exc.exit_code))
            wrong = [problem.to_dict() for problem in problems]
            done.append({"path": str(path), "changed": False, "error": why, "problems": wrong})
            continue
        done.append(result.to_dict())
        if json_output:
            continue
        if not result.needed:
            typer.echo(f"{path}: has the format {result.old} already")
        elif dry_run:
            typer.echo(f"{path}: format {result.old}, would become {result.new}")
        else:
            typer.echo(f"{path}: format {result.old} is now {result.new}, before: {result.backup}")
    code = combine(codes) if codes else 0
    if json_output:
        _print_json({"exit_code": code, "dry_run": dry_run, "files": done})
    elif not files:
        typer.echo("no project files found", err=True)
    if code:
        raise typer.Exit(code)


@project_app.command("export")
def project_export(
    name: Annotated[str, typer.Argument(help="Project name.")],
    output: Annotated[
        Path | None,
        typer.Option("-o", "--output", help="Write to this file; without it, print the file."),
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Overwrite the output file.")] = False,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Write the stored project file, with its id, to move the project (FR-PRJ-10).

    Captures are not copied. Import the file into another storage with
    ``maruvan project import``.
    """
    try:
        exported = export_project(Storage(_root(storage, json_output)), name, collection)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if output is not None:
        if output.exists() and not force:
            message = f"{output} exists; use --force to overwrite"
            raise _fail(ConflictError(message), json_output)
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(exported.text, encoding="utf-8")
        except OSError as exc:
            message = f"cannot write {output}: {exc.strerror or exc}"
            raise _fail(UsageError(message), json_output) from None
    if json_output:
        document: dict[str, Any] = {
            "path": str(output) if output else None,
            "name": exported.name,
            "collection": exported.collection,
            "id": exported.id,
        }
        if output is None:
            document["text"] = exported.text
        _print_json(document)
    elif output is None:
        typer.echo(exported.text, nl=False)
    else:
        typer.echo(f"written: {output} (project {exported.name}, {exported.id})")


@project_app.command("import")
def project_import(
    paths: Annotated[
        list[Path], typer.Argument(help="Project files or directories with project files.")
    ],
    force: Annotated[
        bool, typer.Option("--force", help="Replace a stored copy that was changed since.")
    ] = False,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Add project files to the storage, keeping their ids (FR-PRJ-10).

    Every file is validated first; an invalid file is not added. A project with another
    id under the same name, or a stored copy changed since its last run, is a conflict.
    """
    files, missing = collect_project_files(paths)
    target = Storage(_first_root(storage, json_output))
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    results = [import_project(target, path, strategies, force=force) for path in files]
    items = [result.to_dict() for result in results]
    items += [
        {
            "path": str(path),
            "valid": False,
            "problems": [Problem("file not found").to_dict()],
            "conflict": None,
            "project": None,
        }
        for path in missing
    ]
    if json_output:
        _print_json({"storage": str(target.root), "files": items})
    else:
        for item in items:
            for problem in item["problems"]:
                typer.echo(_format_problem(item["path"], problem), err=True)
            if item["conflict"]:
                typer.echo(f"{item['path']}: {item['conflict']}", err=True)
            elif item["project"]:
                project = item["project"]
                typer.echo(
                    f"imported: {item['path']} as {project['collection']}/{project['name']} "
                    f"({project['id']})"
                )
            else:
                typer.echo(f"{item['path']}: invalid", err=True)
        if not items:
            typer.echo("no project files found", err=True)
    if missing or not items:
        raise typer.Exit(int(ExitCode.USAGE))
    if not all(item["valid"] for item in items):
        raise typer.Exit(int(ExitCode.INVALID))
    if any(item["conflict"] for item in items):
        raise typer.Exit(int(ExitCode.CONFLICT))


def _wget_mirror(path: Path) -> Mirror | None:
    """A mirror that only the names of its folders tell. WARC files beside them are of the same
    run of wget and have more; those of the site are files like others."""
    found = mirror_at(path)
    if found is None or any("/" not in source.name for source in find_sources(path)):
        return None
    return found


@app.command("import")
def import_command(
    paths: Annotated[
        list[Path],
        typer.Argument(
            help="Packages: ZIP files of `maruvan export --format bagit`, capture folders, or "
            "folders with them. Web archives: WARC and WACZ files, or folders with them. "
            "Telegram: folders that Telegram Desktop exported as JSON, or ZIP files with them. "
            "Mirrors of websites that HTTrack or wget saved as folders. Folders that wparc and "
            "ydiskarc wrote, or folders with them."
        ),
    ],
    chat: Annotated[
        list[str] | None,
        typer.Option(
            "--chat",
            help="Number or exact name of a chat in the export of a Telegram account; can be "
            "given several times.",
        ),
    ] = None,
    all_chats: Annotated[
        bool,
        typer.Option("--all-chats", help="Import every chat of a Telegram account's export."),
    ] = False,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Bring capture packages of another computer, web archives and mirrors of other programs,
    chats exported by Telegram Desktop and the output of wparc and ydiskarc into the storage
    (FR-IMP-02, FR-IMP-03, FR-IMP-04, FR-IMP-06, FR-IMP-07, FR-IMP-09).

    A WARC or WACZ file, or a folder with them, becomes a new project with a capture, made by
    the strategy import.warc. Exit code 6 when a project has the name already: run it again
    with `maruvan run NAME`.

    The folder of a Telegram Desktop export (format JSON), or a ZIP file with it, becomes a
    project with a capture for each chat. The export of a whole account needs --chat or
    --all-chats; without them nothing is imported, and the command lists the chats with exit
    code 2.

    The folder that HTTrack or wget wrote becomes a project with a capture of its files, and a
    folder that has several mirrors of HTTrack a project for each.

    The folder that wparc or ydiskarc wrote becomes a project with a capture, and a folder that
    has several of them a project for each. Exit code 5 when a file of Yandex Disk does not
    match its checksum.

    Each package is checked against its checksums before its capture appears in the storage.
    It goes into the project with the same id; without one the project is made from the
    package. A capture that is there already is skipped. Exit code 5 for a damaged package
    or a file that is not one, 6 when another project has the name or the project runs now.
    """
    stop_when_stdin_closes()
    if chat and all_chats:
        raise _fail(UsageError("give --chat or --all-chats, not both"), json_output)
    root = Storage(_first_root(storage, json_output))
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    items: list[dict[str, Any]] = []

    def failed(source: Path, exc: MaruvanError) -> None:
        item = {
            "source": str(source),
            "state": "failed",
            "exit_code": int(exc.exit_code),
            "message": str(exc),
            "problems": getattr(exc, "problems", []),
        }
        if isinstance(exc, ChooseChat):
            item["chats"] = [
                {"id": one.number, "title": one.title, "type": one.type, "bytes": one.size}
                for one in exc.chats
            ]
        items.append(item)
        if not json_output:
            typer.echo(str(exc), err=True)

    def say(line: str) -> None:
        typer.echo(line, err=True)

    changed: dict[Path, None] = {}
    sources: list[Path] = []
    archives: list[Path] = []
    exports: list[Path] = []
    outputs: list[ToolOutput] = []
    mirrors: list[Mirror] = []
    for path in paths:
        try:
            output = output_at(path)  # first: it may have a WARC file, or a ZIP of any kind
            if output is not None:
                outputs.append(output)
                continue
            if is_httrack(path):  # a site may have any of the files below
                mirrors.append(Mirror("httrack", path))
                continue
            if path.is_file() and find_sources(path):
                archives.append(path)
                continue
            if has_export(path):
                exports.append(path)
                continue
            sources += find_packages(path)
        except MaruvanError as exc:
            several, beside = outputs_in(path), httrack_in(path)
            if several or beside:
                outputs += several
                mirrors += beside
            elif (mirror := _wget_mirror(path)) is not None:
                mirrors.append(mirror)
            elif path.is_dir() and find_sources(path):
                archives.append(path)
            else:
                failed(path, exc)
    if (chat or all_chats) and not exports:
        for path in paths:
            failed(path, UsageError(f"{path} is no export of Telegram Desktop with chats"))
        sources, archives, outputs, mirrors = [], [], [], []
    imported: list[tuple[Path, list[str]]] = []
    for source in newest_first(sources):
        try:
            done = import_package(root, source, strategies, say=None if json_output else say)
        except MaruvanError as exc:
            failed(source, exc)
            continue
        items.append({**done.to_dict(), "exit_code": 0})
        imported.append((done.directory, items[-1]["warnings"]))
        if not done.present:
            _sync_catalog(root.root, project_dir=done.directory.parent.parent)
            changed[done.directory.parent.parent] = None
        if json_output:
            continue
        where = f"{done.collection}/{done.project_name}"
        if done.present:
            typer.echo(f"already in {where}: {done.capture_id}")
        else:
            new = " (new project)" if done.new_project else ""
            typer.echo(f"imported into {where}{new}: {done.capture_id}, {human_bytes(done.bytes)}")
        for warning in done.warnings:
            typer.echo(f"warning: {warning}", err=True)
    for directory, warnings in imported:  # the captures before it may have come with it
        needed = chain_warning(directory) if chain_of(directory).missing else None
        if needed is not None:
            warnings.append(needed)
            if not json_output:
                typer.echo(f"warning: {directory.name}: {needed}", err=True)
    _compare(root.root, changed, json_output)
    for path in archives:
        try:
            text = archive_project(path)
            items.append(_import_as_project(root, path, text, strategies, json_output))
        except MaruvanError as exc:
            failed(path, exc)
    for path in exports:
        try:
            texts = chat_projects(path, chat or (), every=all_chats)
        except MaruvanError as exc:
            failed(path, exc)
            continue
        for text in texts:
            try:
                items.append(_import_as_project(root, path, text, strategies, json_output))
            except MaruvanError as exc:
                failed(path, exc)
    names: set[str] = set()
    for output in outputs:
        try:
            text = output_project(output, names)
            items.append(_import_as_project(root, output.folder, text, strategies, json_output))
        except MaruvanError as exc:
            failed(output.folder, exc)
    for one in mirrors:
        try:
            text = mirror_project(one, names)
            items.append(_import_as_project(root, one.folder, text, strategies, json_output))
        except MaruvanError as exc:
            failed(one.folder, exc)
    code = combine(item["exit_code"] for item in items)
    if json_output:
        _print_json({"exit_code": code, "storage": str(root.root), "packages": items})
    raise typer.Exit(code)


def _import_as_project(
    root: Storage,
    path: Path,
    text: str,
    strategies: Mapping[str, type[Strategy]],
    json_output: bool,
) -> dict[str, Any]:
    """A new project from ``text`` for a web archive (ADR-0059), a chat (ADR-0060) or the
    output of a tool (ADR-0061), and its capture."""
    try:
        stored = store_project(root, text, strategies)
    except ProjectExists as exc:
        raise ConflictError(
            f"{path}: the storage has a project {exc.name} already. `maruvan run {exc.name}` "
            "imports its source once more; to import another one, rename that project first "
            "(`maruvan project rename`), or write the new path into its project file"
        ) from None
    registered = stored.registered
    _sync_catalog(root.root, project_dir=registered.directory)
    level = OUTPUT.level(verbose=False, quiet=False, debug=False)
    console = Console(verbosity=QUIET if json_output else level)
    events = Emitter(None if json_output else console)
    warnings: list[str] = []

    def keep_warning(event: dict[str, Any]) -> None:
        if event["event"] == "warning":
            warnings.append(event["message"])

    events.listen(keep_warning)
    started = time.monotonic()
    try:
        result = run_project(
            RunRequest(
                path=registered.directory / "project.yaml",
                storage_root=root.root,
                events=events,
                on_cancel=stop_main,
            )
        )
    except KeyboardInterrupt:
        console.close()
        typer.echo(f"interrupted; `maruvan run {registered.name}` goes on with it", err=True)
        raise typer.Exit(130) from None
    finally:
        console.close()
    if not json_output:
        typer.echo(f"imported into {registered.collection}/{registered.name} (new project)")
        _print_run(path, result, level, time.monotonic() - started)
    manifest = result.manifest or {}
    return {
        "source": str(path),
        "state": "imported" if result.capture_dir is not None else "failed",
        "capture_id": manifest.get("capture_id"),
        "capture": str(result.capture_dir) if result.capture_dir else None,
        "project": {
            "id": registered.id,
            "name": registered.name,
            "collection": registered.collection,
            "new": True,
        },
        "status": manifest.get("status"),
        "files": len(manifest.get("artifacts") or []),
        "bytes": sum(item.get("bytes") or 0 for item in manifest.get("artifacts") or []),
        "warnings": warnings,
        "exit_code": result.exit_code,
        "message": result.message,
    }


@app.command("cite")
def cite_command(
    captures: Annotated[
        list[str] | None,
        typer.Argument(
            help="Capture ids, project names (latest) or paths; none with --collection: every "
            "project of the collection."
        ),
    ] = None,
    fmt: Annotated[str, typer.Option("--format", help=f"{', '.join(CITE_FORMATS)}.")] = "text",
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Citation lines for captures (FR-CLI-10).

    Each names the source address, the capture date, the capture id and the SHA-256 of
    the capture's manifest, so a reader can check the package is the one cited. Formats:
    one line of text, BibTeX entries, or a CSL-JSON array for reference managers.

    With --collection and no captures, the latest capture of every project of the collection
    is cited; projects without a finished capture are named, with exit code 3.
    """
    missing: list[dict[str, Any]] = []
    try:
        if fmt not in CITE_FORMATS:
            raise UsageError(f"unknown citation format {fmt!r}: use {', '.join(CITE_FORMATS)}")
        root = Storage(_root(storage, json_output))
        if captures:
            items = [citation(find_capture(root, ref, collection)) for ref in captures]
        elif collection:
            items, missing = cite_collection(root, collection)
        else:
            raise UsageError("give captures, or --collection for all projects of a collection")
    except MaruvanError as exc:
        if json_output:
            _print_json({"error": str(exc)})
        else:
            typer.echo(str(exc), err=True)
        raise typer.Exit(int(exc.exit_code)) from None
    if json_output:
        _print_json(
            {
                "citations": [
                    {
                        "capture_id": item.capture_id,
                        "project": item.project,
                        "path": str(item.path),
                        "title": item.title,
                        "url": item.url,
                        "captured_at": item.captured_at,
                        "status": item.status,
                        "manifest_sha256": item.manifest_sha256,
                        "text": as_text(item),
                        "bibtex": as_bibtex(item),
                        "csl": as_csl(item),
                    }
                    for item in items
                ],
                "missing": missing,
            }
        )
    else:
        if items or fmt == "csl-json":
            typer.echo(render(items, fmt))
        for project in missing:
            name = project["project"]
            typer.echo(f"no finished capture yet: {name} ({project['url'] or '-'})", err=True)
    if missing:
        raise typer.Exit(int(ExitCode.PARTIAL))


@app.command("verify")
def verify_command(
    targets: Annotated[
        list[str] | None,
        typer.Argument(
            help="Capture ids, project names (all their captures) or paths to capture folders."
        ),
    ] = None,
    every: Annotated[
        bool, typer.Option("--all", help="Every finished capture in the storage.")
    ] = False,
    due: Annotated[
        bool,
        typer.Option(
            "--due", help="Captures not checked for --max-age days, as a job; for a schedule."
        ),
    ] = False,
    max_age: Annotated[
        int | None,
        typer.Option(
            "--max-age",
            min=0,
            metavar="DAYS",
            help=f"With --due: days between two checks of a capture (default {MAX_AGE_DAYS}).",
        ),
    ] = None,
    damaged: Annotated[
        bool, typer.Option("--damaged", help="Captures whose last check found damage.")
    ] = False,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Check captures against their BagIt manifests: sha256 of every file (FR-STO-06).

    Exit code 0 when every file matches, 5 when a file is missing, changed, unreadable or
    not listed. The catalog keeps the last check of each capture of the storage.

    With --due, for cron and other schedulers (FR-STO-16): only the captures that nobody
    checked for --max-age days, the longest waiting first; a check that was stopped goes on
    with the rest the next time. Exit code 6 when such a check already runs. `maruvan
    worker` does this once a day by itself.
    """
    root = Storage(_root(storage, json_output))

    def show(report: VerifyReport) -> None:
        if not json_output:
            _print_check(report)

    if due + damaged + every + bool(targets) > 1:
        raise _fail(
            UsageError("give capture targets, --all, --due or --damaged: one of them"), json_output
        )
    if max_age is not None and not due:
        raise _fail(UsageError("--max-age goes with --due"), json_output)
    if due:
        days = MAX_AGE_DAYS if max_age is None else max_age
        check = _check_due(root, days, show, json_output)
        document: dict[str, Any] = {"job_id": check.job_id}
        reports = check.reports
        nothing = f"nothing to check: no capture waited for {days} days"
    else:
        document = {}
        nothing = "no finished captures to verify"
        try:
            if damaged:
                captures = _damaged_paths(root.root)
                nothing = "no damaged captures"
            else:
                captures = capture_targets(root, targets or [], collection=collection, every=every)
            reports = check_now(
                root.root,
                captures,
                on_report=show,
                on_warning=lambda text: typer.echo(f"warning: {text}", err=True),
            )
        except MaruvanError as exc:
            raise _fail(exc, json_output) from None
    valid = all(report.valid for report in reports)
    if json_output:
        document = {"valid": valid, "captures": [r.to_dict() for r in reports], **document}
        _print_json(document)
    elif not reports:
        typer.echo(nothing)
    if not valid:
        raise typer.Exit(int(ExitCode.INVALID))


def _print_check(report: VerifyReport) -> None:
    for problem in report.problems:
        where = f"{problem.path}: " if problem.path else ""
        typer.echo(f"{report.path}: {problem.kind}: {where}{problem.message}", err=True)
    status = "ok" if report.valid else f"{len(report.problems)} problem(s)"
    typer.echo(f"{report.path}: {status} ({report.files} files, {human_bytes(report.bytes)})")


def _check_due(
    storage: Storage, days: int, show: Callable[[VerifyReport], None], json_output: bool
) -> DueCheck:
    """`maruvan verify --due`: a schedule must hear of a storage that is not there."""
    if not (storage.root / "collections").is_dir():
        raise _fail(
            Unavailable(f"no captures at {storage.root}: is the storage connected?"), json_output
        )
    try:
        with Catalog.open(storage.root) as catalog:
            _tell_recovery(catalog)
            return check_due(storage, catalog, days=days, on_cancel=stop_main, on_report=show)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    except KeyboardInterrupt:
        typer.echo("stopped; the next check goes on with the rest", err=True)
        raise typer.Exit(130) from None


def _damaged_paths(root: Path) -> list[Path]:
    catalog = Catalog.open_existing(root)
    if catalog is None:
        return []
    with catalog:
        return [item["path"] for item in damaged_captures(catalog, root)]


@app.command("normalize")
def normalize_command(
    targets: Annotated[
        list[str] | None,
        typer.Argument(
            help="Capture ids, project names (all their captures) or paths to capture folders."
        ),
    ] = None,
    every: Annotated[
        bool, typer.Option("--all", help="Every finished capture in the storage.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Say what would change and write nothing.")
    ] = False,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Rebuild the entities of finished captures from their raw files, without a request to
    the source (FR-ENT-03, FR-ENT-07).

    For captures made by an older version of Maruvan. The package stays as it is: entities
    that differ go to <storage>/normalized/, and search, the exports and the HTML view read
    them from there. They keep their ids, so annotations stay with them. A second run gives
    the same result.

    Exit code 1 when the raw files of a capture cannot be read, 2 when the strategies of all
    the named captures have no normalizer.
    """
    root = Storage(_root(storage, json_output))
    normalizers = discover_normalizers()
    results: list[NormalizeResult] = []
    try:
        for capture in capture_targets(root, targets or [], collection=collection, every=every):
            result = normalize_capture(capture, normalizers, dry_run=dry_run)
            results.append(result)
            if not json_output and not (every and result.status == "unsupported"):
                _print_normalized(result, dry_run)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    finally:
        rebuilt = [result.capture for result in results if result.status == "rebuilt"]
        if rebuilt and not dry_run:
            projects = dict.fromkeys(capture.resolve().parents[1] for capture in rebuilt)
            _compare(root.root, projects, json_output)
    unsupported = sum(result.status == "unsupported" for result in results)
    if json_output:
        _print_json({"dry_run": dry_run, "captures": [result.to_dict() for result in results]})
    elif not results:
        typer.echo("no finished captures")
    elif every and unsupported:
        typer.echo(f"{unsupported} captures left: their strategies have no normalizer")
    if any(result.status == "failed" for result in results):
        raise typer.Exit(int(ExitCode.ERROR))
    if not every and unsupported == len(results):
        raise typer.Exit(int(ExitCode.USAGE))


def _print_normalized(result: NormalizeResult, dry_run: bool) -> None:
    if result.status in ("failed", "unsupported"):
        typer.echo(f"{result.capture}: {result.status}: {result.message}", err=True)
        return
    text = "no changes"
    if result.status != "same":
        text = f"{result.added} added, {result.removed} removed, {result.changed} changed"
        if result.status == "current":
            text = f"rebuilt before: {text}"
        else:
            text = f"{'would be rebuilt' if dry_run else 'rebuilt'}: {text}"
    typer.echo(f"{result.capture}: {result.entities} entities, {text}")


def _format_problem(path: str, problem: dict[str, Any]) -> str:
    location = path
    if problem.get("line"):
        location += f":{problem['line']}"
        if problem.get("column"):
            location += f":{problem['column']}"
    where = f" (at {problem['path']})" if problem.get("path") else ""
    return f"{location}: {problem['severity']}: {problem['message']}{where}"


LOGIN_KINDS_LATER = ("google", "microsoft")
TELEGRAM_API_ENV = ("MARUVAN_TG_API_ID", "MARUVAN_TG_API_HASH")
"""Own api_id and api_hash for builds from source and forks (ADR-0003)."""
TELEGRAM_NOTICE = (
    "Maruvan uses the Telegram API: it logs in to Telegram and reads channels, groups and "
    "chats as this account (ADR-0003).\n"
    "Heavy use can get the account limited or banned by Telegram. Use a separate account "
    "made for archiving, not your personal one (FR-AUTH-08, FR-STR-12). The Telegram API "
    "Terms of Service and Telegram's terms on content licensing and AI scraping apply.\n"
    "Type the phone number, the login code and the 2FA password here, in this terminal. "
    "Never send the code to anyone, an AI assistant included: Maruvan never asks for it "
    "anywhere else."
)


def _fail(exc: MaruvanError, json_output: bool) -> typer.Exit:
    if json_output:
        _print_json({"exit_code": int(exc.exit_code), "message": str(exc)})
    else:
        typer.echo(str(exc), err=True)
    return typer.Exit(int(exc.exit_code))


@auth_app.command("login")
def auth_login(
    kind: Annotated[str, typer.Argument(help="What to log in to: browser or telegram.")],
    label: Annotated[
        str,
        typer.Option(
            "--label",
            help="Name: the project refers to it as browser_profile:NAME or telegram:NAME.",
        ),
    ] = "main",
    url: Annotated[
        str | None, typer.Option("--url", help="Page to open, such as the site's login page.")
    ] = None,
    browser: Annotated[
        str, typer.Option("--browser", help="auto, chrome, msedge or chromium.")
    ] = "auto",
    timeout: Annotated[
        int,
        typer.Option(
            "--timeout", min=0, help="Close the browser after this many seconds; 0: no limit."
        ),
    ] = 1800,
    strategies: Annotated[
        list[str] | None,
        typer.Option(
            "--strategy", help="Keep it to this strategy; repeat. By default any that can use it."
        ),
    ] = None,
    json_output: JsonOption = False,
) -> None:
    """Log in to a site in a visible browser with a separate profile (FR-AUTH-05), or to
    Telegram in this terminal (FR-AUTH-06).

    browser: you type the password yourself, Maruvan never sees it. The command waits until
    you close the browser window. Projects refer to the profile as browser_profile:NAME in
    `credentials` and in the strategy option `profile`.

    telegram: you type the phone number, the login code and the 2FA password at the prompts
    of this command; they are never passed as arguments. The session stays on this
    computer, in a folder only your OS user can open; projects refer to it as telegram:NAME.
    Captures with a login mask cookies in WARC.
    """
    if kind == TELEGRAM:
        _telegram_login(label, strategies, json_output)
        return
    try:
        if kind != "browser":
            if kind in (CLIENT_CERT, "client-cert"):
                raise UsageError(
                    "a client certificate is not a login: add it with "
                    "`maruvan auth add client_cert --label NAME --cert FILE --key FILE --host HOST`"
                )
            if kind == COOKIES:
                raise UsageError(
                    "cookies are not a login: export them from your browser and add them with "
                    "`maruvan auth add cookies --label NAME --file cookies.txt --host HOST`"
                )
            if kind in LOGIN_KINDS_LATER:
                raise UsageError(
                    f"logging in to {kind} is not available yet; use: browser or telegram"
                )
            raise UsageError(f"unknown kind {kind!r}: use browser or telegram")
        name = check_name(label)
        kept_to = _strategies_for(BROWSER_PROFILE, strategies)
        if url is not None and not url.startswith(("http://", "https://")):
            raise UsageError("--url must be an http or https address")
        if browser not in browsers.CHANNELS:
            raise UsageError("--browser accepts only: " + ", ".join(browsers.CHANNELS))
        if sys.platform.startswith("linux") and not (
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
        ):
            raise browsers.BrowserMissing(
                "logging in needs a visible browser window: run the command in a desktop "
                "session, then copy the profile folder if needed"
            )
        browsers.require_playwright()
        store = CredentialStore()
        profile, created = store.create_browser_profile(name)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    typer.echo(
        f"Opening a browser with the profile {profile.ref} ({profile.path}).\n"
        "Log in to the site yourself: Maruvan does not see the password. "
        "Close the browser window when you are done.\n"
        "Use an account made for archiving, not your personal one: captures contain "
        "what this account sees (FR-AUTH-08).",
        err=True,
    )
    try:
        result = asyncio.run(browsers.login(profile, url, browser, timeout=timeout or None))
    except KeyboardInterrupt:
        typer.echo("interrupted; the browser was closed", err=True)
        raise typer.Exit(130) from None
    except MaruvanError as exc:
        if created:
            store.remove_browser_profile(name)
        raise _fail(exc, json_output) from None
    if kept_to:
        profile.update_info(strategies=kept_to)
    document = {
        **profile.describe(),
        "created": created,
        "closed_by_user": result.closed_by_user,
        "project": {"credentials": [profile.ref], "strategy_options": {"profile": profile.ref}},
    }
    if json_output:
        _print_json(document)
        return
    if not result.closed_by_user:
        typer.echo(
            "time is up (--timeout): the browser was closed; the login so far is kept",
            err=True,
        )
    typer.echo(
        "add to the project file:\n"
        f"  credentials: [{profile.ref}]\n"
        f"  strategy:\n    options:\n      profile: {profile.ref}",
        err=True,
    )
    typer.echo(f"saved: {profile.ref}")


def _interactive() -> bool:
    """A person at a terminal: the secrets of a login are typed there, never passed in."""
    return sys.stdin.isatty() and sys.stderr.isatty()


def _telegram_api() -> tuple[int, str]:
    """api_id and api_hash: from MARUVAN_TG_API_ID/MARUVAN_TG_API_HASH or typed in."""
    env_id, env_hash = (os.environ.get(name) for name in TELEGRAM_API_ENV)
    if env_id and env_hash:
        api_id, api_hash = env_id, env_hash
    else:
        typer.echo(
            "Telegram needs the api_id and api_hash of an application: create one at "
            "https://my.telegram.org (API development tools) with the account you log in "
            f"with, or set {' and '.join(TELEGRAM_API_ENV)}.",
            err=True,
        )
        api_id = str(typer.prompt("api_id", err=True))
        api_hash = str(typer.prompt("api_hash", hide_input=True, err=True))
    if not api_id.strip().isdigit():
        raise UsageError("api_id is a number, as shown on my.telegram.org")
    if not re.fullmatch(r"[0-9a-f]{32}", api_hash.strip().lower()):
        raise UsageError("api_hash is 32 hexadecimal characters, as shown on my.telegram.org")
    return int(api_id.strip()), api_hash.strip().lower()


def _strategies_for(kind: str, names: list[str] | None) -> list[str]:
    """Checked ``--strategy`` values: installed strategies that can use this kind (FR-AUTH-11)."""
    installed = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    usable = sorted(name for name, cls in installed.items() if kind in credential_kinds(cls))
    for name in names or []:
        if name not in usable:
            raise UsageError(
                f"--strategy {name}: "
                + ("it cannot use" if name in installed else "it is not installed; for")
                + f" {kind} credentials: use {', '.join(usable) or 'none'}"
            )
    return sorted(set(names or []))


def _telegram_login(label: str, strategies: list[str] | None, json_output: bool) -> None:
    """``maruvan auth login telegram`` (FR-AUTH-06, AC-08)."""
    store = CredentialStore()
    try:
        name = check_name(label)
        kept_to = _strategies_for(TELEGRAM, strategies)
        if not _interactive():
            raise UsageError(
                "logging in to Telegram needs a person at a terminal: run "
                f"`maruvan auth login telegram --label {name}` in your own terminal and type "
                "the phone number, the code and the password there"
            )
        telegram.require_client()
        session = store.create_telegram_session(name)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    typer.echo(TELEGRAM_NOTICE, err=True)

    async def ask(kind: str) -> str:
        prompt = "Login code (sent to your Telegram app)" if kind == "code" else "2FA password"
        return str(await asyncio.to_thread(typer.prompt, prompt, hide_input=True, err=True))

    try:
        api_id, api_hash = _telegram_api()
        session.save_api(api_id, api_hash)
        phone = str(typer.prompt("Phone number, international format", err=True)).strip()
        client = telegram.open_client(session)

        async def login() -> None:
            try:
                await client.login(phone, ask)
            finally:
                await client.disconnect()

        asyncio.run(login())
        info = client.info
    except (KeyboardInterrupt, typer.Abort):
        _drop_telegram_session(store, session)
        typer.echo("interrupted; nothing was saved", err=True)
        raise typer.Exit(130) from None
    except MaruvanError as exc:
        _drop_telegram_session(store, session)
        raise _fail(exc, json_output) from None
    now = utc_now()
    session.protect()
    session.update_info(
        client=info.name, dc=info.dc, created_at=now, last_login_at=now, strategies=kept_to
    )
    document = {
        **session.describe(),
        "created": True,
        "project": {
            "credentials": [session.ref],
            "strategy_options": {"credential": session.ref},
        },
    }
    if json_output:
        _print_json(document)
        return
    typer.echo(
        "add to the project file:\n"
        f"  credentials: [{session.ref}]\n"
        "  strategy:\n    id: telegram.channel.mtproto\n"
        f"    options:\n      credential: {session.ref}",
        err=True,
    )
    typer.echo(f"saved: {session.ref}")


def _drop_telegram_session(store: CredentialStore, session: TelegramSession) -> None:
    """Remove the folder of a failed login: it holds nothing usable."""
    if session.path.exists():
        store.remove_telegram_session(session.name)


@auth_app.command("add")
def auth_add(
    kind: Annotated[
        str, typer.Argument(help="What to add: app_password, api_key, client_cert or cookies.")
    ],
    label: Annotated[
        str,
        typer.Option("--label", help="Name: the project refers to it as KIND:NAME."),
    ] = "main",
    cert: Annotated[
        Path | None, typer.Option("--cert", help="PEM certificate (with the chain if needed).")
    ] = None,
    key: Annotated[
        Path | None,
        typer.Option("--key", help="PEM private key, unless it is in the --cert file."),
    ] = None,
    file: Annotated[
        Path | None,
        typer.Option(
            "--file", help="cookies: a cookies.txt file (Netscape format) exported from a browser."
        ),
    ] = None,
    hosts: Annotated[
        list[str] | None,
        typer.Option(
            "--host",
            help="A site it may be sent to, such as portal.example.org or *.example.org; repeat.",
        ),
    ] = None,
    strategies: Annotated[
        list[str] | None,
        typer.Option(
            "--strategy", help="Keep it to this strategy; repeat. By default any that can use it."
        ),
    ] = None,
    replace: Annotated[bool, typer.Option("--replace", help="Replace an existing one.")] = False,
    secret_stdin: Annotated[
        bool,
        typer.Option(
            "--secret-stdin",
            help="Read the secret from stdin instead of asking, such as from a password manager.",
        ),
    ] = False,
    no_keyring: Annotated[
        bool,
        typer.Option(
            "--no-keyring",
            help="Do not keep the secret in the OS keyring, and delete one kept there earlier.",
        ),
    ] = False,
    json_output: JsonOption = False,
) -> None:
    """Add an application password or an API key with the sites it may be sent to, a TLS
    client certificate (ADR-0021), or the cookies of a login (ADR-0035).

    The secret is typed here, in your own terminal, and is kept in the keyring of the
    operating system (FR-AUTH-02), never in a project or a capture. MARUVAN_CRED_<NAME> in
    the environment of a run wins over the keyring.

    app_password, api_key: only the --host sites get the secret, whatever a project says
    (FR-AUTH-11). Without a terminal, with --json or with Enter instead of the secret only
    the sites are saved: then set MARUVAN_CRED_<NAME> for each run.

    client_cert: the certificate and key are copied into a folder only your OS user can open
    and are sent only to the --host sites. The passphrase of an encrypted key goes to the
    keyring.

    cookies: the cookies of the --host sites are copied from the file into such a folder and
    are sent only to these sites; those of other sites are left out (FR-AUTH-12).
    """
    kind = kind.replace("-", "_")
    try:
        if kind not in (CLIENT_CERT, COOKIES, *SECRET_KINDS):
            raise UsageError(
                f"unknown kind {kind!r}: use client_cert, app_password, api_key or cookies "
                "(browsers and Telegram: auth login)"
            )
        name = check_name(label)
        kept_to = _strategies_for(kind, strategies)
        if file is not None and kind != COOKIES:
            raise UsageError(f"--file is for cookies, not for {kind}")
        if kind == COOKIES:
            if cert is not None or key is not None or secret_stdin or no_keyring:
                raise UsageError("cookies take only --file, --host, --strategy and --replace")
            if file is None:
                raise UsageError("--file is required: the cookies.txt exported from a browser")
            done = CredentialStore().add_cookies(name, file, hosts or [], kept_to, replace=replace)
            _tell_cookies(done, file, json_output)
            return
        if kind != CLIENT_CERT:
            if cert is not None or key is not None:
                raise UsageError(f"--cert and --key are for client_cert, not for {kind}")
            binding = _add_secret(
                kind, name, hosts or [], kept_to, replace, secret_stdin, no_keyring, json_output
            )
            _tell_binding(binding, json_output)
            return
        if cert is None:
            raise UsageError("--cert is required: the PEM certificate file")
        store = CredentialStore()
        probe = store.client_cert(name)
        key_text = (key or cert).read_bytes() if (key or cert).is_file() else b""
        passphrase = None
        save = False
        if b"ENCRYPTED" in key_text and (secret_stdin or probe.password_env not in os.environ):
            if not secret_stdin and not sys.stdin.isatty():
                raise UsageError(
                    f"the key is encrypted: set {probe.password_env} to its passphrase"
                )
            place = _keyring_place(probe.password_env, secret_stdin, no_keyring)
            save = place is not None
            passphrase = (
                _secret_from_stdin()
                if secret_stdin
                else str(
                    typer.prompt(
                        "Key passphrase" + (f" (kept in {place})" if place else ""),
                        hide_input=True,
                        err=True,
                    )
                )
            )
        elif secret_stdin:
            raise UsageError(
                "--secret-stdin is the passphrase of an encrypted key; this is not one"
            )
        added = store.add_client_cert(
            name,
            cert,
            key,
            list(hosts or []),
            replace=replace,
            passphrase=passphrase,
            save_passphrase=save,
        )
        if kept_to:
            added.update_info(strategies=kept_to)
    except (KeyboardInterrupt, typer.Abort):
        typer.echo("interrupted; nothing was saved", err=True)
        raise typer.Exit(130) from None
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    document = {
        **added.describe(),
        "project": {"credentials": [added.ref]},
        **({"passphrase_env": added.password_env} if added.describe()["encrypted_key"] else {}),
    }
    if json_output:
        _print_json(document)
        return
    typer.echo(
        f"the certificate goes only to: {', '.join(added.hosts)}\n"
        f"add to the project file:\n  credentials: [{added.ref}]",
        err=True,
    )
    if document["passphrase_in"] == "environment":
        typer.echo(f"the key is encrypted: set {added.password_env} for each run", err=True)
    typer.echo(f"saved: {added.ref}")


def _tell_cookies(done: CookieImport, file: Path, json_output: bool) -> None:
    login = done.login
    if json_output:
        _print_json(
            {
                **login.describe(),
                "ignored": done.ignored,
                "unreadable_lines": done.unreadable_lines,
                "project": {"credentials": [login.ref]},
            }
        )
        return
    if done.unreadable_lines:
        shown = ", ".join(str(number) for number in done.unreadable_lines[:5])
        more = ", ..." if len(done.unreadable_lines) > 5 else ""
        typer.echo(f"lines that are not cookies were left out: {shown}{more}", err=True)
    typer.echo(
        f"cookies copied: {done.imported}; of other sites, left out: {done.ignored}\n"
        f"they go only to: {', '.join(login.hosts)}\n"
        f"add to the project file:\n  credentials: [{login.ref}]\n"
        f"{file} still has the logins of your browser: delete it when you do not need it.\n"
        "Use an account made for archiving, not your personal one: captures contain "
        "what this account sees (FR-AUTH-08).",
        err=True,
    )
    typer.echo(f"saved: {login.ref}")


def _keyring_place(variable: str, required: bool, no_keyring: bool) -> str | None:
    """The OS keyring in words, or ``None`` when the secret is not to be kept there.

    Asked before the secret, so that nobody types one that cannot be saved.
    """
    if no_keyring:
        return None
    try:
        return secretstore.keyring_name()
    except secretstore.KeyringUnavailable as exc:
        if required:
            raise
        typer.echo(f"{exc}: the secret is not saved; set {variable} for each run", err=True)
        return None


def _secret_from_stdin() -> str:
    """One line from stdin (``--secret-stdin``)."""
    lines = sys.stdin.read().splitlines()
    if len(lines) != 1 or not lines[0].strip():
        raise UsageError("--secret-stdin needs the secret as one line on stdin")
    return lines[0]


def _add_secret(
    kind: str,
    name: str,
    hosts: list[str],
    strategies: list[str],
    replace: bool,
    secret_stdin: bool,
    no_keyring: bool,
    json_output: bool,
) -> SecretBinding:
    """``auth add app_password`` and ``api_key``: the sites, then the secret for the keyring."""
    if secret_stdin and no_keyring:
        raise UsageError("--secret-stdin saves the secret in the OS keyring: drop --no-keyring")
    store = CredentialStore()
    bound = store.check_binding(kind, name, hosts, replace=replace)
    binding = store.secret(kind, name)
    secret = None
    asked = False
    if secret_stdin:
        _keyring_place(binding.secret_env, True, False)
        secret = _secret_from_stdin()
    elif not json_output and _interactive():
        place = _keyring_place(binding.secret_env, False, no_keyring)
        if place is not None:
            secret = _type_secret(binding, bound, place)
            asked = True
    return store.bind_secret(
        kind,
        name,
        hosts,
        strategies,
        replace=replace,
        secret=secret,
        keep_secret=asked,
        forget_secret=no_keyring,
    )


def _type_secret(binding: SecretBinding, hosts: list[str], place: str) -> str | None:
    """The secret typed at the terminal; ``None`` after Enter: leave it as it is."""
    kept = binding.describe()["secret_in"] == secretstore.STORE
    otherwise = (
        f"Enter keeps the one saved earlier and lets runs send it to {', '.join(hosts)}"
        if kept
        else f"Enter saves only the sites, and you set {binding.secret_env} for each run"
    )
    typer.echo(f"The secret is kept in {place}. {otherwise}.", err=True)
    if binding.kind != APP_PASSWORD:
        key = str(
            typer.prompt("API key", default="", show_default=False, hide_input=True, err=True)
        )
        return key.strip() or None
    login = str(typer.prompt("Login", default="", show_default=False, err=True)).strip()
    if not login:
        return None
    if ":" in login:
        raise UsageError("a login has no colon in it: type the password at the next prompt")
    return f"{login}:{typer.prompt('Application password', hide_input=True, err=True)}"


def _tell_binding(binding: SecretBinding, json_output: bool) -> None:
    document = {**binding.describe(), "project": {"credentials": [binding.ref]}}
    if json_output:
        _print_json(document)
        return
    what = "LOGIN:PASSWORD" if binding.kind == APP_PASSWORD else "the key"
    variable = binding.secret_env
    if document["secret_in"] == secretstore.STORE:
        where = "it is in the OS keyring" + (
            f", but {variable} is set in this shell and wins over it"
            if os.environ.get(variable)
            else ""
        )
    else:
        where = f"it is not saved: set {variable} to {what} for each run"
    typer.echo(
        f"the secret goes only to: {', '.join(binding.hosts)}\n{where}\n"
        f"add to the project file:\n  credentials: [{binding.ref}]",
        err=True,
    )
    typer.echo(f"saved: {binding.ref}")


@auth_app.command("list")
def auth_list(json_output: JsonOption = False) -> None:
    """List credentials of this computer: browser profiles, client certificates, Telegram
    sessions, imported cookies, and the sites of application passwords and API keys: where a
    secret is, never the secret."""
    store = CredentialStore()
    items = (
        [p.describe() for p in store.browser_profiles()]
        + [c.describe() for c in store.client_certs()]
        + [s.describe() for s in store.telegram_sessions()]
        + [s.describe() for s in store.cookie_logins()]
        + [s.describe() for s in store.secrets()]
    )
    if json_output:
        _print_json(items)
        return
    if not items:
        typer.echo("no credentials yet; log in with: maruvan auth login browser --url URL")
    for item in items:
        only = f"  only {', '.join(item['strategies'])}" if item["strategies"] else ""
        if item["kind"] == TELEGRAM:
            typer.echo(
                f"{item['credential']}  {item['client'] or '':<8} "
                f"last login {item['last_login_at'] or 'never'}{only}"
            )
            continue
        hosts = ", ".join(item["hosts"])
        if item["kind"] in SECRET_KINDS:
            kept = item["secret_in"] == secretstore.STORE
            where = "the OS keyring" if kept else item["secret_env"]
            typer.echo(f"{item['credential']}  secret in {where}  {hosts}{only}")
            continue
        if item["kind"] == COOKIES:
            until = f", the last ends {item['expires_at']}" if item["expires_at"] else ""
            state = f"{item['cookies']} cookies{until}" if item["cookies"] else "expired"
            typer.echo(f"{item['credential']}  {state}  {hosts}{only}")
            continue
        if item["kind"] == CLIENT_CERT:
            typer.echo(
                f"{item['credential']}  valid until {item['not_after'] or 'unknown'}"
                + (f"  {hosts}" if hosts else "")
                + only
            )
            continue
        typer.echo(
            f"{item['credential']}  {item['browser'] or '':<8} "
            f"last login {item['last_login_at'] or 'never'}"
            + (f"  {hosts}" if hosts else "")
            + only
        )


@auth_app.command("logout")
def auth_logout(
    name: Annotated[
        str,
        typer.Argument(
            help="KIND:NAME as `auth list` shows it, such as client_cert:portal, or the NAME "
            "of a browser profile."
        ),
    ],
    local_only: Annotated[
        bool,
        typer.Option(
            "--local-only",
            help="Telegram: only delete the session here, when it was already ended in the app.",
        ),
    ] = False,
    json_output: JsonOption = False,
) -> None:
    """Delete a browser profile with its login, a client certificate, a Telegram session,
    imported cookies, or an application password or an API key with its sites from this
    computer. What is in the OS keyring is deleted there.

    A Telegram session is ended on Telegram's side first (FR-AUTH-06). The session of a
    browser profile or of imported cookies on the site is not ended: log out on the site if
    it matters.
    """
    try:
        if ":" in name:
            kind, name = parse_ref(name)
            if kind == TELEGRAM:
                ended = _telegram_logout(name, local_only)
                if json_output:
                    _print_json(
                        {"credential": f"{TELEGRAM}:{name}", "removed": True, "ended": ended}
                    )
                else:
                    if ended:
                        typer.echo("the session is ended on Telegram", err=True)
                    typer.echo(f"removed: {TELEGRAM}:{name}")
                return
            if kind == CLIENT_CERT:
                if not CredentialStore().remove_client_cert(name):
                    raise Unavailable(f"no client certificate {name!r} on this computer")
                if json_output:
                    _print_json({"credential": f"{CLIENT_CERT}:{name}", "removed": True})
                else:
                    typer.echo(f"removed: {CLIENT_CERT}:{name}")
                return
            if kind == COOKIES:
                if not CredentialStore().remove_cookies(name):
                    raise Unavailable(f"no cookies {name!r} on this computer")
                if json_output:
                    _print_json({"credential": f"{COOKIES}:{name}", "removed": True})
                else:
                    typer.echo(f"removed: {COOKIES}:{name}")
                return
            if kind in SECRET_KINDS:
                if not CredentialStore().remove_secret(kind, name):
                    raise Unavailable(f"{kind}:{name} is not bound to a site on this computer")
                if json_output:
                    _print_json({"credential": f"{kind}:{name}", "removed": True})
                else:
                    typer.echo(f"removed: {kind}:{name}")
                return
            if kind != BROWSER_PROFILE:
                raise UsageError(
                    f"only {', '.join(sorted(KINDS))} credentials can be removed, not {kind}"
                )
        store = CredentialStore()
        profile = store.browser_profile(name)
        if not store.remove_browser_profile(name):
            raise Unavailable(f"no browser profile {name!r} on this computer")
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if json_output:
        _print_json({"credential": profile.ref, "removed": True})
    else:
        typer.echo(f"removed: {profile.ref}")


def _telegram_logout(name: str, local_only: bool) -> bool:
    """End a Telegram session on Telegram's side and delete it here; True if it was ended."""
    store = CredentialStore()
    session = store.telegram_session(name)
    if not session.path.exists():
        raise Unavailable(f"no Telegram session {name!r} on this computer")
    ended = False
    if not local_only and session.exists():
        telegram.require_client()
        with session.lock():
            client = telegram.open_client(session)

            async def end() -> None:
                try:
                    await client.logout()
                except telegram.SessionInvalid:
                    pass  # already ended or revoked: nothing is left on Telegram's side
                finally:
                    await client.disconnect()

            try:
                asyncio.run(end())
            except MaruvanError as exc:
                exc.args = (
                    f"{exc}; the session is kept: retry, or end it in the Telegram app "
                    "(Settings, Devices) and run `maruvan auth logout "
                    f"{session.ref} --local-only`",
                )
                raise
        ended = True
    store.remove_telegram_session(name)
    return ended


@templates_app.command("list")
def templates_list(json_output: JsonOption = False) -> None:
    """List the templates for `maruvan project new --template`: what they are for and what the
    projects get (FR-PRJ-11).

    Your own ones are files in the folder `templates` beside the settings file, and one of them
    replaces a built-in one of the same name. A file with an error is listed with it.
    """
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    language = locale_language()
    found = all_templates(strategies)
    if json_output:
        items = [template.to_dict(language) for template in found]
        _print_json({"folder": str(templates_dir()), "templates": items})
        return
    for template in found:
        about = template.text_of("title", language) or template.name
        typer.echo(f"{template.name:<20} {about}{'' if template.builtin else ' (yours)'}")
        for problem in template.problems:
            where = str(template.path or template.name)
            typer.echo(_format_problem(where, problem.to_dict()), err=True)
        if not template.valid:
            continue
        parts = [f"for {', '.join(template.types)}"] if template.types else []
        project = template.project
        if project.get("schedule"):
            parts.append(_timing(project.pop("schedule")))
        parts += [f"strategy {template.strategy}"] if template.strategy else []
        parts += [name for name in project if name != "strategy"]
        typer.echo(f"{'':<20} {'; '.join(parts)}")
    typer.echo(f"your own templates: {templates_dir()}", err=True)


@templates_app.command("show")
def templates_show(
    name: Annotated[str, typer.Argument(help="Template name, or a file with a template.")],
    json_output: JsonOption = False,
) -> None:
    """Print a template: a start for one of your own (FR-PRJ-11)."""
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    try:
        template = find_template(name, strategies)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if json_output:
        _print_json({**template.to_dict(locale_language()), "text": template.text})
        return
    typer.echo(template.text, nl=False)


@templates_app.command("save")
def templates_save(
    name: Annotated[
        str, typer.Argument(help="Name of the template: lowercase letters, digits, hyphens.")
    ],
    source: Annotated[
        str,
        typer.Option("--from", help="A project of the storage, or a project file, to take from."),
    ],
    title: Annotated[
        str | None, typer.Option("--title", help="What to call it; the name when not given.")
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="What it is for.")
    ] = None,
    force: Annotated[
        bool, typer.Option("--force", help="Replace your template of this name.")
    ] = False,
    storage: StorageOption = None,
    collection: CollectionOption = None,
    json_output: JsonOption = False,
) -> None:
    """Make a template of your own from a project (FR-PRJ-11).

    It gets all sections of the project file but those that only one project can have: `id`,
    `name`, `title`, `description` and `target`. Look into it: options such as `seeds` or
    `include` may name the site of that project.
    """
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    try:
        path = Path(source)
        if not path.is_file():
            path = find_project(Storage(_root(storage, json_output)), source, collection)
            path = path / "project.yaml"
        text = from_project(path.read_text(encoding="utf-8"), title or name, description)
        template = save_template(name, text, replace=force, strategies=strategies)
    except ProjectFileError as exc:
        raise _fail(InvalidProject(exc.problems), json_output) from None
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if json_output:
        _print_json({"exit_code": 0, **template.to_dict(locale_language())})
        return
    typer.echo(f"saved: {template.path}")
    options = (template.project.get("strategy") or {}).get("options")
    if options:
        typer.echo(
            f"every project from it gets these options of the strategy: {', '.join(options)}; "
            "take out what is only for this one",
            err=True,
        )


@plugins_app.command("list")
def plugins_list(json_output: JsonOption = False) -> None:
    """List installed plugins: their package, version, author, license and address, the
    plugin API they are written for and the permissions of each strategy (FR-PLG-03).

    A plugin written for a plugin API this Maruvan does not support, or one that fails to
    load, is disabled and listed with the reason (FR-PLG-02). A strategy gets only the
    kinds of credentials its permissions declare (FR-PLG-04).
    """
    enabled, disabled = plugin_report()
    if json_output:
        _print_json(
            {
                "plugin_api": PLUGIN_API_VERSION,
                "plugin_api_oldest": OLDEST_PLUGIN_API,
                "plugins": enabled,
                "disabled": [plugin.to_dict() for plugin in disabled],
            }
        )
        return
    typer.echo(f"plugin API {PLUGIN_API_VERSION} (plugins for {OLDEST_PLUGIN_API} and later load)")
    for item in enabled:
        dist = item["distribution"] or {}
        package = f"{dist.get('name')} {dist.get('version')}" if dist else "no package"
        group = _GROUP_NAMES[item["group"]]
        line = f"{group:10} {item['name']:28} {package}  API {item['plugin_api']}"
        if "permissions" in item:
            line += f"  permissions: {', '.join(item['permissions']) or 'none'}"
        typer.echo(line)
    for plugin in disabled:
        package = plugin.distribution.name if plugin.distribution else "no package"
        typer.echo(
            f"disabled   {_GROUP_NAMES[plugin.group]} {plugin.name} ({package}): {plugin.reason}"
        )


_GROUP_NAMES = {
    "maruvan.strategies": "strategy",
    "maruvan.detectors": "detector",
    "maruvan.normalizers": "normalizer",
    "maruvan.crawl_hooks": "hook",
}


@tools_app.command("install")
def tools_install(
    names: Annotated[list[str], typer.Argument(help="Tools to install, such as wparc.")],
    yes: Annotated[
        bool,
        typer.Option("--yes", help="Install without asking, after reading what and how large."),
    ] = False,
    json_output: JsonOption = False,
) -> None:
    """Install Python tools into the managed folder, each into an environment of its own
    made by uv from the pinned version (FR-TOOL-03, FR-TOOL-09). yt-dlp gets its newest
    version, which PyPI names, because video platforms change often (FR-TOOL-04).
    browsertrix-crawler is a container image, which Docker or Podman downloads (FR-TOOL-06).

    Nothing is installed without your yes: in a terminal the command names the version,
    the folder and about how large it is, and asks; without a terminal, or with --json, it
    stops with exit code 2 and the plan until --yes. A tool of the operating system, such
    as readpst, is refused with its install hint (exit code 2). Without uv, or without Docker
    and Podman for a container image: exit code 4.
    """
    _install_tools(names, yes=yes, update=False, json_output=json_output)


@tools_app.command("update")
def tools_update(
    names: Annotated[
        list[str] | None,
        typer.Argument(help="Tools to update; by default those Maruvan installed."),
    ] = None,
    yes: Annotated[
        bool,
        typer.Option("--yes", help="Install without asking, after reading what and how large."),
    ] = False,
    json_output: JsonOption = False,
) -> None:
    """Install the pinned version of tools into the managed folder and remove the other
    versions Maruvan installed there (FR-TOOL-03). Asks as `maruvan tools install` does.
    yt-dlp gets its newest version, which PyPI names (FR-TOOL-04): update it once a month, or
    when videos cannot be saved any more.
    """
    _install_tools(names, yes=yes, update=True, json_output=json_output)


def _install_tools(names: list[str] | None, *, yes: bool, update: bool, json_output: bool) -> None:
    root = default_tools_root()
    registered = discover_tools()
    try:
        if names:
            unknown = [name for name in names if name not in registered]
            if unknown:
                known = ", ".join(registered) or "none"
                raise UsageError(f"unknown tool {unknown[0]!r}; known tools: {known}")
            specs = [registered[name] for name in dict.fromkeys(names)]
        else:
            specs = [
                spec
                for spec in registered.values()
                if not_installable(spec) is None and managed_installs(spec, root)
            ]
        plans = [plan_install(spec, root, update=update) for spec in specs]
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    if update:
        # a newer pinned version is installed; so is one whose older versions remain
        todo = [p for p in plans if not p.installed or len(managed_installs(p.spec, root)) > 1]
    else:
        todo = [p for p in plans if not p.installed]
    done = [p for p in plans if p not in todo]
    if not todo:
        if json_output:
            _print_json(
                {
                    "exit_code": 0,
                    "tools_dir": str(root),
                    "installed": [],
                    "up_to_date": [p.to_dict() for p in done],
                }
            )
            return
        for plan in done:
            typer.echo(f"{plan.spec.name} {plan.version} is installed: {plan.target}")
            if plan.note:
                typer.echo(plan.note, err=True)
        if not plans:
            typer.echo("no tool installed by Maruvan to update", err=True)
        return
    if not yes and not _confirm_install(todo, json_output):
        message = (
            f"{_install_summary(todo)} would be installed{_places(todo, root)}; "
            "run again with --yes to install"
        )
        if json_output:
            _print_json(
                {
                    "exit_code": int(ExitCode.USAGE),
                    "message": message,
                    "tools_dir": str(root),
                    "plans": [p.to_dict() for p in todo],
                }
            )
        else:
            typer.echo(message, err=True)
        raise typer.Exit(int(ExitCode.USAGE))
    results = []
    say = None if json_output else (lambda line: typer.echo(f"  {line}", err=True))
    try:
        for plan in todo:
            if not json_output:
                typer.echo(f"installing {plan.spec.name} {plan.version}", err=True)
                if plan.note and yes:  # else the question showed it
                    typer.echo(f"  {plan.note}", err=True)
            results.append(install(plan, replace_older=update, say=say))
    except MaruvanError as exc:
        if json_output:
            _print_json(
                {
                    "exit_code": int(exc.exit_code),
                    "message": str(exc),
                    "installed": [r.to_dict() for r in results],
                }
            )
            raise typer.Exit(int(exc.exit_code)) from None
        raise _fail(exc, json_output) from None
    if json_output:
        _print_json(
            {
                "exit_code": 0,
                "tools_dir": str(root),
                "installed": [r.to_dict() for r in results],
                "up_to_date": [p.to_dict() for p in done],
            }
        )
        return
    for result in results:
        typer.echo(
            f"installed {result.plan.spec.name} {result.plan.version} "
            f"({human_bytes(result.bytes)}): {result.executable}"
        )
        for old in result.removed:
            typer.echo(f"removed {old}")


def _install_summary(plans: list[InstallPlan]) -> str:
    return ", ".join(
        f"{p.spec.name} {p.version}{_with(p)}" + (f" ({p.size})" if p.size else "") for p in plans
    )


def _places(plans: list[InstallPlan], root: Path) -> str:
    """Where the tools go: into the managed folder, and an image to the container engine."""
    places = [f"into {root}"] if any(plan.spec.image is None for plan in plans) else []
    places += [
        f"as the image {plan.spec.image.reference} ({plan.spec.license}) of {plan.engine.name}"
        for plan in plans
        if plan.spec.image is not None and plan.engine is not None
    ]
    return f" {' and '.join(places)}"


def _with(plan: InstallPlan) -> str:
    """The packages that are installed beside the tool."""
    return f" with {', '.join(plan.spec.also_install)}" if plan.spec.also_install else ""


def _confirm_install(plans: list[InstallPlan], json_output: bool) -> bool:
    """The user's yes in a terminal (FR-TOOL-03); False without a terminal."""
    if json_output or not (sys.stdin.isatty() and sys.stderr.isatty()):
        return False
    for plan in plans:
        size = f", about {plan.size}" if plan.size else ", size not known in advance"
        image, engine = plan.spec.image, plan.engine
        if image is not None and engine is not None:
            what = f"{image.reference} ({plan.spec.license}{size}), downloaded by {engine.name}"
        else:
            what = f"PyPI ({plan.spec.distribution}{_with(plan)}{size}) into {plan.target}"
        typer.echo(f"  {plan.spec.name} {plan.version} from {what}", err=True)
        if plan.note:
            typer.echo(f"  {plan.note}", err=True)
    return bool(
        typer.confirm(
            "Install them? Each runs as a separate program, with your rights or in a container",
            default=False,
            err=True,
        )
    )


@tools_app.command("status")
def tools_status(
    name: Annotated[
        str | None, typer.Argument(help="One tool, such as wparc; all tools by default.")
    ] = None,
    json_output: JsonOption = False,
) -> None:
    """Show whether external tools are installed, their versions and who uses them.

    Tools are looked up in the managed folder (MARUVAN_TOOLS_DIR) and on PATH; one that is a
    container image, in Docker or Podman (MARUVAN_CONTAINER_ENGINE chooses one). Maruvan never
    installs a tool by itself: install a missing one as the hint says (FR-TOOL-03). With a
    TOOL that is not usable the exit code is 4.
    """
    entries = discover_strategies()
    registered = discover_tools()
    try:
        if name is not None and name not in registered:
            known = ", ".join(registered) or "none"
            raise UsageError(f"unknown tool {name!r}; known tools: {known}")
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    statuses = tool_statuses([entry.strategy for entry in entries], registry=registered)
    if name is not None:
        statuses = {name: statuses[name]}
    items = tools_info(statuses, entries)
    code = (
        int(ExitCode.NEEDS_ACCESS)
        if name is not None and not statuses[name].usable
        else int(ExitCode.OK)
    )
    if json_output:
        _print_json({"tools_dir": str(default_tools_root()), "tools": items})
        raise typer.Exit(code)
    if not items:
        typer.echo("no external tools are registered by installed strategies")
    for item in items:
        version = item["version"] or "-"
        line = f"{item['name']:<12} {item['state']:<12} {version:<10}"
        if item["path"]:
            line += f" {item['path']} ({item['source']})"
        typer.echo(line.rstrip())
        details = []
        if item.get("license"):
            separate = ", run as a separate program" if item.get("copyleft") else ""
            details.append(f"license {item['license']}{separate}")
        if item.get("versions"):
            details.append(f"supported {item['versions']}")
        if item["used_by"]:
            details.append(
                "used by "
                + ", ".join(
                    u["strategy"] + ("" if u["required"] else " (optional)")
                    for u in item["used_by"]
                )
            )
        if details:
            typer.echo(" " * 13 + "; ".join(details))
        if item["state"] != "ok" or item["message"]:
            typer.echo(" " * 13 + item["message"])
    raise typer.Exit(code)


@app.command("mcp")
def mcp_command(
    transport: Annotated[
        str,
        typer.Option(
            "--transport",
            help="stdio (the client starts the server) or http (a local address with a token).",
        ),
    ] = "stdio",
    host: Annotated[
        str, typer.Option("--host", help="http: loopback address to listen on.")
    ] = "127.0.0.1",
    port: Annotated[
        int, typer.Option("--port", min=0, max=65535, help="http: port; 0 picks a free one.")
    ] = 6786,
    token_file: Annotated[
        Path | None,
        typer.Option(
            "--token-file",
            help="http: where the token of this run is written (0600); by default the "
            "user runtime folder.",
        ),
    ] = None,
    print_headers: Annotated[
        bool,
        typer.Option(
            "--print-headers",
            help="Print the Authorization header of the HTTP server on --port as JSON and "
            "exit: a headersHelper for Claude Code.",
        ),
    ] = False,
    read_only: Annotated[
        bool, typer.Option("--read-only", help="Only the tools that read (FR-AGT-25).")
    ] = False,
    max_jobs: Annotated[
        int,
        typer.Option(
            "--max-jobs",
            min=1,
            help="Captures running at the same time, under one limit with maruvan worker.",
        ),
    ] = 2,
    require_elicitation: Annotated[
        bool,
        typer.Option(
            "--require-elicitation",
            help=(
                "Start a capture only after the user answers the server's own question; "
                "refuse in a client that cannot ask (no elicitation)."
            ),
        ),
    ] = False,
    storage: StorageOption = None,
    json_output: JsonOption = False,
) -> None:
    """Run the MCP server for AI agents (FR-AGT-20, ADR-0028).

    Over stdio an MCP client (Claude Code, Claude Desktop, another agent) starts this
    command and talks to it on stdin and stdout. Over http the server listens on a
    loopback address until Ctrl+C; every request needs the token of this run, written to
    a file only you can read. Its tools detect links, create projects, make dry runs, run
    captures as jobs after a dry run and the user's confirmation, and verify and export
    captures; nothing deletes data or handles credentials. Needs the extra: maruvan[mcp].
    With --json, errors before the server starts, and the address of an http server, are
    JSON on stdout.
    """
    from .mcp import INSTALL_HINT, sdk_available
    from .mcp import http as mcp_http

    if print_headers:
        try:
            typer.echo(json.dumps(mcp_http.headers(port, token_file)))
        except MaruvanError as exc:
            raise _fail(exc, json_output) from None
        return
    if transport not in ("stdio", "http"):
        problem = f"--transport {transport!r}: use stdio or http"
        raise _fail(UsageError(problem), json_output)
    if transport == "http":
        try:
            mcp_http.loopback_host(host)
        except MaruvanError as exc:
            raise _fail(exc, json_output) from None
    if not sdk_available():
        problem = f"the MCP server needs the mcp extra: {INSTALL_HINT}"
        raise _fail(ExtraMissing(problem), json_output)
    from .mcp.server import ServerConfig, serve

    try:
        root = (storage or default_storage_root()).expanduser().resolve()
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None
    config = ServerConfig(
        storage_root=root,
        read_only=read_only,
        max_jobs=max_jobs,
        require_elicitation=require_elicitation,
    )
    if transport == "stdio":
        serve(config)
        return

    def ready(endpoint: mcp_http.Endpoint) -> None:
        if json_output:
            document = {
                "transport": "http",
                "url": endpoint.url,
                "token_file": str(endpoint.token_file),
                "headers_command": _headers_command(endpoint, token_file is not None),
                "pid": os.getpid(),
            }
            typer.echo(json.dumps(document, ensure_ascii=False))
            return
        typer.echo(f"MCP server at {endpoint.url} (Ctrl+C stops it)", err=True)
        typer.echo(f"token of this run: {endpoint.token_file} (only you can read it)", err=True)
        typer.echo(
            "headers for a client: " + _headers_command(endpoint, token_file is not None),
            err=True,
        )

    try:
        mcp_http.serve_http(config, host=host, port=port, token_file=token_file, on_ready=ready)
    except MaruvanError as exc:
        raise _fail(exc, json_output) from None


def _headers_command(endpoint: Endpoint, explicit_file: bool) -> str:
    """The command that prints the Authorization header of this HTTP server."""
    parts = ["maruvan", "mcp", "--print-headers", "--port", str(endpoint.port)]
    if explicit_file:
        parts += ["--token-file", shlex.quote(str(endpoint.token_file))]
    return " ".join(parts)


class ExtraMissing(MaruvanError):
    """An optional part of maruvan is not installed: a person installs it (FR-TOOL-07)."""

    exit_code = ExitCode.NEEDS_ACCESS


def main() -> None:
    # SIGTERM behaves like Ctrl+C: strategies save their state and the next run resumes
    signal.signal(signal.SIGTERM, _terminate)
    if sys.platform == "win32":
        # Ctrl+Break from the MCP server's cancel_job (ADR-0028) stops a run the same way
        signal.signal(signal.SIGBREAK, _terminate)
    try:
        app()
    except KeyboardInterrupt:
        typer.echo("interrupted; run the same command again to resume", err=True)
        sys.exit(130)
    except Exception as exc:
        _report_unexpected(exc, debug=OUTPUT.debug or "--debug" in sys.argv)
        sys.exit(int(ExitCode.ERROR))


def _terminate(signum: int, frame: object) -> None:
    if callable(signal.getsignal(signal.SIGINT)):
        # deliver it as SIGINT: inside asyncio.run this cancels the main task at its next
        # await, so cleanup (closing the WARC and the crawl state) is not cut in the middle
        signal.raise_signal(signal.SIGINT)
    else:
        # SIGINT is ignored (a background job of a script, nohup): stop here and now
        raise KeyboardInterrupt
