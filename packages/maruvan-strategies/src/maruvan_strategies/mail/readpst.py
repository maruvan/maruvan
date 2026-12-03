"""PST and OST files through ``readpst`` of libpst (GPL-2.0, a separate process, ADR-0001).

``readpst -e`` writes every message of a PST as an EML file in folders named as in the
PST. Maruvan never downloads the tool: it is found on ``PATH`` and its version goes to the
manifest (FR-TOOL-05).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from maruvan_core.errors import UsageError

INSTALL_HINT = (
    "PST and OST files need readpst from libpst: install it (brew install libpst, "
    "apt install pst-utils, dnf install libpst) or convert the file to mbox"
)
DONE_MARKER = ".maruvan-done"
_VERSION = re.compile(r"v?(\d+(?:\.\d+)+)")


@dataclass(frozen=True)
class ReadPst:
    executable: str
    version: str | None

    @classmethod
    def find(cls) -> ReadPst | None:
        executable = shutil.which("readpst")
        if executable is None:
            return None
        return cls(executable, _version(executable))

    @classmethod
    def require(cls) -> ReadPst:
        found = cls.find()
        if found is None:
            raise UsageError(INSTALL_HINT)
        return found

    def convert(self, pst: Path, out: Path, log: Path) -> int:
        """Write the messages of ``pst`` as EML under ``out``; the exit code of readpst.

        A finished conversion is marked, so an interrupted import does not run it again.
        """
        marker = out / DONE_MARKER
        if marker.exists():
            text = marker.read_text(encoding="utf-8").strip()
            return int(text) if text.lstrip("-").isdigit() else 0
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        command = [self.executable, "-e", "-q", "-b", "-o", str(out), str(pst)]
        with log.open("ab") as fh:
            fh.write(f"$ readpst -e -q -b -o <tmp> {pst.name}\n".encode())
            fh.flush()
            completed = subprocess.run(  # fixed arguments, no shell
                command, stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, check=False
            )
            fh.write(f"exit code {completed.returncode}\n".encode())
        marker.write_text(str(completed.returncode), encoding="utf-8")
        return completed.returncode


def _version(executable: str) -> str | None:
    try:
        completed = subprocess.run(  # fixed arguments, no shell
            [executable, "-V"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = _VERSION.search((completed.stdout + completed.stderr).decode("utf-8", "replace"))
    return match.group(1) if match else None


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
