"""Copies of the files of a tool's output in the package, for an import that may be interrupted."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
import unicodedata
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from maruvan_core.context import JobContext
from maruvan_core.errors import UsageError

SPACE_MARGIN = 1_000_000_000
"""Free space kept on the disk besides the files themselves (FR-JOB-09)."""
STATE = "copied.jsonl"
SKIPPED_LOG = "logs/skipped.tsv"
CHUNK = 1 << 20


@dataclass(frozen=True)
class Copied:
    local: str
    """``files/…``, relative to ``data/``."""
    size: int
    sha256: str
    md5: str


class Copies:
    """The files that are in the package, with their checksums. A line of ``.tmp/copied.jsonl``
    for each lets a resumed import leave them alone (FR-JOB-06)."""

    def __init__(self, ctx: JobContext) -> None:
        self.ctx = ctx
        self.package = ctx.require_package()
        self.done: dict[str, Copied] = {}
        self.bytes = 0
        self.state = self.package.tmp / STATE
        if ctx.resume and self.state.is_file():
            for line in self.state.read_text(encoding="utf-8").split("\n"):
                try:
                    found = Copied(**json.loads(line))
                except (ValueError, TypeError):
                    continue  # a line cut by the interruption
                if (self.package.data / found.local).is_file():
                    self._note(found)

    def _note(self, one: Copied) -> None:
        self.done[one.local] = one
        self.bytes += one.size

    def need(self, files: list[tuple[Path, str]]) -> None:
        """Stop before anything is copied when the disk has no room."""
        size = sum(source.stat().st_size for source, local in files if local not in self.done)
        free = shutil.disk_usage(self.package.data).free
        if size + SPACE_MARGIN > free:
            raise UsageError(
                f"the files have {size} bytes, but only {free} are free where the package is "
                "written; free some space or move the storage (FR-JOB-09)"
            )

    def add(self, source: Path, local: str, mime: str | None, role: str = "file") -> Copied | None:
        """Copy a file; ``None`` when another one has the name, as on a disk that takes upper and
        lower case for the same."""
        known = self.done.get(local)
        if known is not None:
            return known
        if (self.package.data / local).exists() and _folded(local) in map(_folded, self.done):
            return None
        sha256, md5 = hashlib.sha256(), hashlib.md5(usedforsecurity=False)
        size = 0

        def chunks() -> Iterator[bytes]:
            nonlocal size
            with source.open("rb") as stream:
                while chunk := stream.read(CHUNK):
                    size += len(chunk)
                    sha256.update(chunk)
                    md5.update(chunk)
                    yield chunk

        self.package.save_file(local, chunks())
        self.package.register(local, role, mime, sha256=sha256.hexdigest())
        found = Copied(local, size, sha256.hexdigest(), md5.hexdigest())
        self._note(found)
        with self.state.open("a", encoding="utf-8") as log:
            log.write(json.dumps(asdict(found), ensure_ascii=False) + "\n")
        return found


def _folded(name: str) -> str:
    """What the disks of macOS and Windows take for one name."""
    return unicodedata.normalize("NFC", name).casefold()


def times_of(files: list[Path]) -> dict[str, str] | None:
    """When the files of an output were written, as their disk has it: the output does not say
    when it was made."""
    found = sorted(path.stat().st_mtime for path in files)
    if not found:
        return None
    first, last = (
        dt.datetime.fromtimestamp(at, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        for at in (found[0], found[-1])
    )
    return {"from": first, "to": last}


def write_skipped(ctx: JobContext, rows: list[tuple[str, str, str]]) -> None:
    """``logs/skipped.tsv``: path, address and reason of what the output does not have."""
    package = ctx.require_package()
    with package.path(SKIPPED_LOG).open("w", encoding="utf-8", newline="") as log:
        for row in [("path", "url", "reason"), *rows]:
            log.write("\t".join(" ".join(cell.split()) for cell in row) + "\n")
    package.register(SKIPPED_LOG, "log", "text/tab-separated-values")


def skipped_counts(rows: list[tuple[str, str, str]]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for _, _, reason in rows:
        counts[reason] = counts.get(reason, 0) + 1
    return [{"reason": reason, "count": count} for reason, count in sorted(counts.items())]


__all__ = ["SKIPPED_LOG", "Copied", "Copies", "skipped_counts", "times_of", "write_skipped"]
