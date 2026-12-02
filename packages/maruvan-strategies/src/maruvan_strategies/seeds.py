"""Start URLs from a file and numeric ranges ``{1..N}`` (FR-CRW-11)."""

from __future__ import annotations

import math
import re
from pathlib import Path

from maruvan_core.errors import UsageError

RANGE = re.compile(r"\{([0-9]+)\.\.([0-9]+)\}")


def range_size(url: str) -> int:
    sizes = [abs(int(b) - int(a)) + 1 for a, b in RANGE.findall(url)]
    return math.prod(sizes) if sizes else 1


def expand(url: str) -> list[str]:
    """All URLs of ``url`` with its ranges filled in; ``{001..100}`` keeps the zeros."""
    match = RANGE.search(url)
    if match is None:
        return [url]
    first, last = match.group(1), match.group(2)
    width = len(first) if first.startswith("0") and len(first) > 1 else 0
    step = 1 if int(last) >= int(first) else -1
    head, tail = url[: match.start()], url[match.end() :]
    return [
        expanded
        for number in range(int(first), int(last) + step, step)
        for expanded in expand(f"{head}{str(number).zfill(width)}{tail}")
    ]


def expand_all(urls: list[str], limit: int) -> list[str]:
    """Expand ranges of all ``urls``; more than ``limit`` URLs is a usage error."""
    total = sum(range_size(url) for url in urls)
    if total > limit:
        raise UsageError(
            f"start URLs expand to {total} addresses, more than max_pages={limit}; "
            "raise max_pages or narrow the ranges"
        )
    return [expanded for url in urls for expanded in expand(url)]


def project_path(project_dir: Path | None, name: str, option: str) -> Path:
    """A file named in a strategy option, relative to the folder of ``project.yaml``.

    It must stay inside that folder, so the project folder can be moved to another
    machine as a whole.
    """
    if project_dir is None:
        raise UsageError(f"{option} needs a project file")
    relative = Path(name)
    path = (project_dir / relative).resolve()
    if relative.is_absolute() or not path.is_relative_to(project_dir.resolve()):
        raise UsageError(f"{option} {name!r} must be a path inside the project folder")
    if not path.is_file():
        raise UsageError(f"{option} {name!r} not found in {project_dir}")
    return path


def read_file(project_dir: Path | None, name: str) -> list[str]:
    """URLs of ``seeds_file``: one per line, ``#`` starts a comment."""
    path = project_path(project_dir, name, "seeds_file")
    urls = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            urls.append(line)
    return urls
