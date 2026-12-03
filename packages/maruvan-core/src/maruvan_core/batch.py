"""Running several projects at once: ``maruvan run DIR`` (FR-PRJ-15, FR-AGT-08).

A run target is a project file, a folder of project files (a batch) or the name of a
registered project. A batch above the confirmation thresholds of ``describe`` (the number
of projects, or the summed size estimate of their dry runs) needs ``--yes`` when nobody is
at a terminal to confirm it (FR-AGT-08, AC-17).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .describe import DEFAULTS
from .errors import UsageError
from .events import Emitter
from .exitcodes import ExitCode
from .export import find_project
from .runner import RunRequest, RunResult, run_project
from .storage import Storage

PROJECT_SUFFIXES = (".yaml", ".yml", ".json")


@dataclass(frozen=True)
class RunTargets:
    files: list[Path]
    batch: bool
    """True for a folder: the result lists one run per project."""


@dataclass
class BatchEstimate:
    """Summed dry runs of a batch: what ``--yes`` would confirm."""

    projects: int
    bytes: int = 0
    unknown: list[str] = field(default_factory=list)
    """Project files whose dry run gave no size, or failed."""
    plans: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"projects": self.projects, "bytes": self.bytes, "unknown": self.unknown}


def collect_project_files(paths: list[Path]) -> tuple[list[Path], list[Path]]:
    """Project files of the given files and folders, and the paths that do not exist.

    Folders are searched recursively in name order; hidden files and folders are skipped.
    """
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


def resolve_run_target(target: str, storage: Storage, collection: str | None = None) -> RunTargets:
    """A project file, a folder of project files, or a registered project by name."""
    path = Path(target)
    if path.is_dir():
        files, _ = collect_project_files([path])
        if not files:
            raise UsageError(f"no project files ({', '.join(PROJECT_SUFFIXES)}) in {path}")
        return RunTargets(files, batch=True)
    if path.is_file() or path.suffix in PROJECT_SUFFIXES or len(path.parts) > 1:
        # a missing file is reported by the runner, as before
        return RunTargets([path], batch=False)
    return RunTargets([find_project(storage, target, collection) / "project.yaml"], batch=False)


def thresholds() -> tuple[int, int]:
    """Projects and bytes above which a batch needs confirmation (``describe`` defaults)."""
    return int(DEFAULTS["batch_confirm_projects"]), int(DEFAULTS["batch_confirm_bytes"])


def estimate_batch(
    files: list[Path],
    base: RunRequest,
    on_project: Callable[[Path], None] | None = None,
) -> BatchEstimate:
    """Dry-run every project and sum the byte estimates; nothing is downloaded or saved."""
    estimate = BatchEstimate(projects=len(files))
    for path in files:
        if on_project is not None:
            on_project(path)
        result = run_project(replace(base, path=path, dry_run=True, events=Emitter()))
        estimate.plans.append({"path": str(path), **result.to_dict()})
        size = ((result.plan or {}).get("estimate") or {}).get("bytes")
        if result.exit_code == 0 and isinstance(size, int):
            estimate.bytes += size
        else:
            estimate.unknown.append(str(path))
    return estimate


def confirmation_reason(projects: int, estimate: BatchEstimate | None) -> str | None:
    """Why a batch needs ``--yes``, or None when it is below both thresholds."""
    max_projects, max_bytes = thresholds()
    if projects > max_projects:
        return f"{projects} projects, more than the limit of {max_projects}"
    if estimate is not None and estimate.bytes > max_bytes:
        return f"the estimate is {estimate.bytes} bytes, more than the limit of {max_bytes} bytes"
    return None


def aggregate_exit_code(results: list[RunResult]) -> int:
    """0 when every run passed; the shared code when all failures agree; otherwise 1."""
    failures = {result.exit_code for result in results if result.exit_code != 0}
    if not failures:
        return int(ExitCode.OK)
    if len(failures) == 1:
        return failures.pop()
    return int(ExitCode.ERROR)
