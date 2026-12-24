"""ydiskarc of Ruarxive (MIT), run as a separate process through the tool adapter (ADR-0009).

ydiskarc 1.1 has three commands:

- ``ydiskarc sync <link> -o <dir> [--update] [--nofiles]`` saves a public folder: every
  folder gets ``_metadata.json`` (the raw listing answer of the API) and its files, in the
  folder structure of the resource (``<dir>/<path inside the resource>``);
- ``ydiskarc full <link> -o <dir> -f <name> -m`` saves one public file as ``<dir>/<name>``
  and, with ``-m``, its metadata as ``<dir>/_metadata.json``;
- ``ydiskarc version`` prints ``ydiskarc 1.1.0``.

ydiskarc sends no ``Authorization`` header, asks at most 1000 items of a folder, checks no
checksums, logs errors of single files only with ``-v`` and goes on: Maruvan lists the
resource itself and checks every file afterwards. All errors exit with code 1. It refuses links
of other hosts than ``disk.yandex.ru`` and ``disk.yandex.com`` (:func:`tool_link`). Maruvan never
installs the tool (FR-TOOL-03).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from maruvan_core.context import JobContext
from maruvan_core.tools import (
    Tool,
    ToolMissing,
    ToolResult,
    ToolStatus,
    find_tool,
    parse_version,
)

from ..external_tools import YDISKARC

METADATA_FILE = "_metadata.json"
DONE_MARKER = "ydiskarc.done"
"""In ``.tmp/``: ydiskarc finished, with its exit code; a resumed capture does not run it again."""
TOOL_LIST_LIMIT = 1000
"""Items of a folder ydiskarc 1.1 asks for, in one request without paging: the rest is lost."""
PARALLEL_SINCE = (1, 2)
"""``--parallel`` appeared in ydiskarc 1.2."""
TOOL_HOSTS = frozenset({"disk.yandex.ru", "disk.yandex.com"})
"""Hosts of the links that ydiskarc 1.1 takes; it exits with code 1 for any other."""


def tool_link(link: str) -> str:
    """The same public resource as a link that ydiskarc takes.

    The key names the resource on every host of Yandex Disk, so a link of ``yadi.sk``,
    ``disk.360.yandex.ru`` or ``disk.yandex.kz`` is given as one of ``disk.yandex.ru``.
    """
    parts = urlsplit(link)
    if parts.hostname in TOOL_HOSTS or not re.match(r"^/[di]/[^/]+$", parts.path):
        return link
    return parts._replace(netloc="disk.yandex.ru").geturl()


@dataclass(frozen=True)
class Ydiskarc:
    tool: Tool

    @property
    def version(self) -> str | None:
        return self.tool.version

    @staticmethod
    def status() -> ToolStatus:
        return find_tool(YDISKARC)

    @classmethod
    def require(cls) -> Ydiskarc:
        """The usable tool, or :class:`ToolMissing` (exit code 4) saying how to install it."""
        status = cls.status()
        if not status.usable:
            raise ToolMissing(
                f"cloud.yandex_disk.public needs ydiskarc: {status.message}; check with "
                "`maruvan tools status ydiskarc`",
                tool=YDISKARC.name,
            )
        return cls(status.tool())

    @property
    def parallel_supported(self) -> bool:
        version = parse_version(self.version or "")
        return version is not None and version >= PARALLEL_SINCE

    def sync_args(
        self, link: str, out: Path, *, update: bool, nofiles: bool, parallel: int | None
    ) -> list[str | Path]:
        args: list[str | Path] = ["sync", tool_link(link), "-o", out]
        if update:
            args.append("--update")
        if nofiles:
            args.append("--nofiles")
        if parallel is not None and self.parallel_supported:
            args += ["--parallel", str(parallel)]
        args.append("--verbose")  # errors of single files reach data/logs/ydiskarc.log
        return args

    @staticmethod
    def full_args(link: str, out: Path, filename: str) -> list[str | Path]:
        # without -f ydiskarc 1.1 names every file dump.zip
        return ["full", tool_link(link), "-o", out, "-f", filename, "-m", "--verbose"]

    async def run(self, ctx: JobContext, args: list[str | Path], out: Path) -> ToolResult:
        """Run ydiskarc once per capture; the exit code is kept in ``.tmp/``."""
        marker = ctx.require_package().tmp / DONE_MARKER
        out.mkdir(parents=True, exist_ok=True)
        result = await self.tool.run(args, ctx, cwd=out, watch=out)
        marker.write_text(str(result.returncode), encoding="utf-8")
        return result


def finished(ctx: JobContext) -> int | None:
    """Exit code of the ydiskarc run of this capture, or None if it did not finish."""
    marker = ctx.require_package().tmp / DONE_MARKER
    if not marker.is_file():
        return None
    text = marker.read_text(encoding="utf-8").strip()
    return int(text) if text.lstrip("-").isdigit() else 0


__all__ = ["DONE_MARKER", "METADATA_FILE", "TOOL_LIST_LIMIT", "Ydiskarc", "finished", "tool_link"]
