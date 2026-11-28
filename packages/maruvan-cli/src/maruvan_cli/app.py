"""Entry point of the ``maruvan`` command.

The CLI is a thin interface over ``maruvan_core`` (ADR-0010). Every command supports
``--json`` and uses the shared exit codes (FR-CLI-01, ``maruvan_core.exitcodes``).
"""

from __future__ import annotations

import json
import platform
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from maruvan_core import PROJECT_FORMATS, __version__
from maruvan_core.describe import describe as build_describe
from maruvan_core.detect import detect_sync
from maruvan_core.drafts import choose, draft_project, parse_set_options
from maruvan_core.errors import MaruvanError
from maruvan_core.events import Emitter, json_lines_sink
from maruvan_core.exitcodes import ExitCode
from maruvan_core.plugin_api import PLUGIN_API_VERSION
from maruvan_core.project import (
    Problem,
    ProjectFileError,
    load_project,
    parse_project_text,
    validate_project,
)
from maruvan_core.registry import discover_strategies
from maruvan_core.runner import RunRequest, run_project

app = typer.Typer(
    name="maruvan",
    help="Archive websites, channels, cloud folders and other resources into open formats.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
project_app = typer.Typer(help="Project files (project.yaml).", no_args_is_help=True)
app.add_typer(project_app, name="project")

JsonOption = Annotated[bool, typer.Option("--json", help="Machine-readable output.")]

PROJECT_SUFFIXES = (".yaml", ".yml", ".json")


def _print_json(document: Any) -> None:
    typer.echo(json.dumps(document, ensure_ascii=False, indent=2))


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
    path: Annotated[Path, typer.Argument(help="Project file (project.yaml).")],
    storage: Annotated[
        Path | None,
        typer.Option("--storage", envvar="MARUVAN_STORAGE", help="Storage root."),
    ] = None,
    output: Annotated[
        Path | None, typer.Option("--output", help="Write the package here (with --no-register).")
    ] = None,
    no_register: Annotated[
        bool, typer.Option("--no-register", help="Do not add the project to the storage.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show the plan and estimate, download nothing.")
    ] = False,
    force: Annotated[
        bool, typer.Option("--force", help="Replace a stored copy changed since the last run.")
    ] = False,
    progress: Annotated[
        str | None, typer.Option("--progress", help="Write events to stderr: json.")
    ] = None,
    policy: Annotated[
        str | None,
        typer.Option("--policy", help="When several strategies apply: recommended."),
    ] = None,
    json_output: JsonOption = False,
) -> None:
    """Run a project: save the resource into a new capture package."""
    if progress not in (None, "json"):
        typer.echo("--progress accepts only: json", err=True)
        raise typer.Exit(int(ExitCode.USAGE))
    if policy not in (None, "recommended"):
        typer.echo("--policy accepts only: recommended", err=True)
        raise typer.Exit(int(ExitCode.USAGE))
    events = Emitter(json_lines_sink() if progress == "json" else None)
    result = run_project(
        RunRequest(
            path=path,
            storage_root=storage,
            output_dir=output,
            register=not no_register,
            force=force,
            dry_run=dry_run,
            events=events,
            policy="recommended" if policy else None,
        )
    )
    if json_output:
        _print_json(result.to_dict())
    else:
        for problem in result.problems:
            typer.echo(_format_problem(str(path), problem.to_dict()), err=True)
        if result.plan is not None:
            _print_json(result.plan)
        if result.capture_dir is not None:
            typer.echo(f"saved: {result.capture_dir}")
        if result.message:
            typer.echo(result.message, err=True)
    raise typer.Exit(result.exit_code)


@app.command("detect")
def detect_command(
    urls: Annotated[list[str], typer.Argument(help="Links, domains or @telegram_names.")],
    json_output: JsonOption = False,
) -> None:
    """Recognize what is behind links: resource candidates and applicable strategies."""
    results: list[dict[str, Any]] = []
    failed = False
    for url in urls:
        try:
            results.append(detect_sync(url))
        except ValueError as exc:
            failed = True
            results.append({"input": url, "error": str(exc)})
    if json_output:
        _print_json(results if len(results) != 1 else results[0])
    else:
        for result in results:
            _print_detection(result)
    raise typer.Exit(int(ExitCode.USAGE) if failed else 0)


def _print_detection(result: dict[str, Any]) -> None:
    if "error" in result:
        typer.echo(f"{result['input']}: {result['error']}", err=True)
        return
    typer.echo(f"{result['normalized_url']}  [{result['availability']}]")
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
    url: Annotated[str, typer.Argument(help="Link to the resource.")],
    name: Annotated[str | None, typer.Option("--name", help="Machine name.")] = None,
    title: Annotated[str | None, typer.Option("--title")] = None,
    description: Annotated[str | None, typer.Option("--description")] = None,
    collection: Annotated[str | None, typer.Option("--collection")] = None,
    strategy: Annotated[str | None, typer.Option("--strategy", help="Strategy id.")] = None,
    scope: Annotated[str | None, typer.Option("--scope", help="Pick a candidate by scope.")] = None,
    set_options: Annotated[
        list[str] | None, typer.Option("--set", help="Strategy option KEY=VALUE.")
    ] = None,
    output: Annotated[
        Path | None, typer.Option("-o", "--output", help="Write to this file.")
    ] = None,
    policy: Annotated[
        str | None,
        typer.Option("--policy", help="When several strategies apply: recommended."),
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Overwrite the output file.")] = False,
    json_output: JsonOption = False,
) -> None:
    """Create a project file from a link: detect, choose a strategy, write project.yaml."""
    if policy not in (None, "recommended"):
        typer.echo("--policy accepts only: recommended", err=True)
        raise typer.Exit(int(ExitCode.USAGE))
    try:
        detection = detect_sync(url)
        choice = choose(
            detection,
            strategy=strategy,
            scope=scope,
            policy="recommended" if policy else None,
        )
        text = draft_project(
            detection,
            choice,
            name=name,
            title=title,
            description=description,
            collection=collection,
            options=parse_set_options(set_options or []),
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
        problems = validate_project(
            parse_project_text(text),
            {entry.strategy.id: entry.strategy for entry in discover_strategies()},
        )
    except ProjectFileError as exc:
        problems = exc.problems
    if output is not None:
        if output.exists() and not force:
            typer.echo(f"{output} exists; use --force to overwrite", err=True)
            raise typer.Exit(int(ExitCode.CONFLICT))
        output.write_text(text, encoding="utf-8")
    if json_output:
        _print_json(
            {
                "path": str(output) if output else None,
                "text": text,
                "strategy": choice.strategy_id,
                "candidate": choice.candidate,
                "problems": [p.to_dict() for p in problems],
            }
        )
    elif output is None:
        typer.echo(text, nl=False)
    else:
        typer.echo(f"written: {output} (strategy {choice.strategy_id})")
    if any(p.severity == "error" for p in problems):
        raise typer.Exit(int(ExitCode.INVALID))


@project_app.command("validate")
def project_validate(
    paths: Annotated[
        list[Path], typer.Argument(help="Project files or directories with project files.")
    ],
    json_output: JsonOption = False,
) -> None:
    """Check project files against the format and the options of their strategies."""
    files, missing = _collect_project_files(paths)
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


def _collect_project_files(paths: list[Path]) -> tuple[list[Path], list[Path]]:
    files: list[Path] = []
    missing: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(
                sorted(
                    p
                    for p in path.rglob("*")
                    if p.is_file()
                    and p.suffix in PROJECT_SUFFIXES
                    and not any(part.startswith(".") for part in p.relative_to(path).parts)
                )
            )
        elif path.is_file():
            files.append(path)
        else:
            missing.append(path)
    return files, missing


def _format_problem(path: str, problem: dict[str, Any]) -> str:
    location = path
    if problem.get("line"):
        location += f":{problem['line']}"
        if problem.get("column"):
            location += f":{problem['column']}"
    where = f" (at {problem['path']})" if problem.get("path") else ""
    return f"{location}: {problem['severity']}: {problem['message']}{where}"


def main() -> None:
    try:
        app()
    except KeyboardInterrupt:
        sys.exit(130)
