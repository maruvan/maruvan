"""Start URLs from a file and numeric ranges ``{1..N}`` (FR-CRW-11).

They come one by one: a list of a million start URLs is read, not kept (NFR-PERF-06).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Iterator
from pathlib import Path

from maruvan_core.errors import UsageError

RANGE = re.compile(r"\{([0-9]+)\.\.([0-9]+)\}")


def range_size(url: str) -> int:
    sizes = [abs(int(b) - int(a)) + 1 for a, b in RANGE.findall(url)]
    return math.prod(sizes) if sizes else 1


def expand(url: str) -> Iterator[str]:
    """All URLs of ``url`` with its ranges filled in; ``{001..100}`` keeps the zeros."""
    match = RANGE.search(url)
    if match is None:
        yield url
        return
    first, last = match.group(1), match.group(2)
    width = len(first) if first.startswith("0") and len(first) > 1 else 0
    step = 1 if int(last) >= int(first) else -1
    head, tail = url[: match.start()], url[match.end() :]
    for number in range(int(first), int(last) + step, step):
        yield from expand(f"{head}{str(number).zfill(width)}{tail}")


def check_count(urls: Iterable[str], limit: int) -> None:
    """A usage error when the ranges of ``urls`` expand to more than ``limit`` URLs."""
    total = sum(range_size(url) for url in urls)
    if total > limit:
        raise UsageError(
            f"start URLs expand to {total} addresses, more than max_pages={limit}; "
            "raise max_pages or narrow the ranges"
        )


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


def read_file(project_dir: Path | None, name: str) -> Iterator[str]:
    """URLs of ``seeds_file``: one per line, ``#`` starts a comment."""
    path = project_path(project_dir, name, "seeds_file")
    with path.open(encoding="utf-8-sig") as fh:
        for line in fh:
            if url := line.split("#", 1)[0].strip():
                yield url
