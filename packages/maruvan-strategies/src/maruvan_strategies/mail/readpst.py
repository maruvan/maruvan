"""PST and OST files through ``readpst`` of libpst (GPL-2.0, a separate process, ADR-0001).

``readpst -e`` writes every message of a PST as an EML file in folders named as in the
PST. Maruvan never downloads the tool: the tool adapter (``maruvan_core.tools``) finds it
on ``PATH`` or in the managed tools folder, and its version goes to the manifest
(FR-TOOL-05).
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from maruvan_core.context import JobContext
from maruvan_core.tools import Tool, ToolMissing, find_tool

from ..external_tools import READPST

INSTALL_HINT = (
    "PST and OST files need readpst from libpst: install it (brew install libpst, "
    "apt install pst-utils, dnf install libpst) or convert the file to mbox"
)
DONE_MARKER = ".maruvan-done"


@dataclass(frozen=True)
class ReadPst:
    tool: Tool

    @property
    def version(self) -> str | None:
        return self.tool.version

    @classmethod
    def find(cls) -> ReadPst | None:
        status = find_tool(READPST)
        return cls(status.tool()) if status.usable else None

    @classmethod
    def require(cls) -> ReadPst:
        found = cls.find()
        if found is None:
            raise ToolMissing(INSTALL_HINT, tool=READPST.name)
        return found

    def convert(self, ctx: JobContext, pst: Path, out: Path) -> int:
        """Write the messages of ``pst`` as EML under ``out``; the exit code of readpst.

        The output of readpst goes to ``data/logs/readpst.log``. A finished conversion is
        marked, so an interrupted import does not run it again.
        """
        marker = out / DONE_MARKER
        if marker.exists():
            text = marker.read_text(encoding="utf-8").strip()
            return int(text) if text.lstrip("-").isdigit() else 0
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        result = self.tool.run_sync(["-e", "-q", "-b", "-o", out, pst], ctx, cwd=out)
        marker.write_text(str(result.returncode), encoding="utf-8")
        return result.returncode


def converted_messages(out: Path) -> list[tuple[str, Path]]:
    """``(path inside the PST, file)`` of the EML files readpst wrote, in folder order.

    Contacts and calendar items come as ``.vcf`` and ``.ics`` and are not messages.
    """
    found = [p for p in out.rglob("*.eml") if p.is_file() and not p.is_symlink()]
    return [(p.relative_to(out).as_posix(), p) for p in sorted(found, key=_natural)]


def _natural(path: Path) -> tuple[str, int, str]:
    stem = path.stem
    return (path.parent.as_posix(), int(stem) if stem.isdigit() else 0, stem)


__all__ = ["DONE_MARKER", "INSTALL_HINT", "ReadPst", "converted_messages"]
