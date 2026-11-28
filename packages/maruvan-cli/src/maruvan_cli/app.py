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
from maruvan_core.exitcodes import ExitCode
from maruvan_core.plugin_api import PLUGIN_API_VERSION
from maruvan_core.project import Problem, ProjectFileError, load_project, validate_project
from maruvan_core.registry import discover_strategies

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
