"""Integrity check of capture packages: sha256 against the BagIt manifests (FR-STO-06).

A capture is a BagIt 1.0 bag (spec section 9.2). :func:`verify_capture` recomputes the
sha256 of every payload file listed in ``manifest-sha256.txt`` and of every tag file listed
in ``tagmanifest-sha256.txt``, checks ``Payload-Oxum`` and reports files that are missing,
changed, unreadable, or present under ``data/`` without a manifest line. It reads the bag
only. ``integrity.py`` keeps the outcome and checks captures on a schedule (FR-STO-16).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from .errors import UsageError
from .export import MANIFEST, capture_dirs, find_capture, find_project
from .ids import CAPTURE_ID
from .package import TAG_MANIFEST, UNFINISHED, is_companion, sha256_file
from .storage import Storage

PAYLOAD_MANIFEST = "manifest-sha256.txt"

ProblemKind = Literal["format", "missing", "changed", "unreadable", "extra", "oxum", "unsafe_path"]


@dataclass(frozen=True)
class VerifyProblem:
    kind: ProblemKind
    message: str
    path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "path": self.path, "message": self.message}


@dataclass
class VerifyReport:
    """Result of checking one capture."""

    path: Path
    capture_id: str | None = None
    files: int = 0
    bytes: int = 0
    problems: list[VerifyProblem] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.problems

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "capture_id": self.capture_id,
            "valid": self.valid,
            "files": self.files,
            "bytes": self.bytes,
            "problems": [p.to_dict() for p in self.problems],
        }


def verify_capture(path: Path, *, told: Callable[[int], None] | None = None) -> VerifyReport:
    """Check one bag. Never raises for a damaged bag: damage is a problem in the report.

    ``told`` is called after each payload file with the bytes that are checked; what it raises
    ends the check."""
    report = VerifyReport(path=path, capture_id=_capture_id(path))
    try:
        _verify(path, report, told)
    except OSError as exc:  # a folder of a failing disk that cannot be listed
        report.problems.append(VerifyProblem("unreadable", f"cannot read it: {exc}"))
    return report


def _verify(path: Path, report: VerifyReport, told: Callable[[int], None] | None) -> None:
    if not (path / "bagit.txt").is_file():
        report.problems.append(VerifyProblem("format", "bagit.txt is missing: not a BagIt bag"))
        return
    manifest = path / PAYLOAD_MANIFEST
    if not manifest.is_file():
        report.problems.append(VerifyProblem("format", f"{PAYLOAD_MANIFEST} is missing"))
        return

    listed: set[str] = set()
    for relpath, expected in _read_manifest(manifest, report):
        if not relpath.startswith("data/"):
            report.problems.append(
                VerifyProblem("unsafe_path", "payload path outside data/", relpath)
            )
            continue
        listed.add(relpath)
        _check_file(path, relpath, expected, report, count=True)
        if told is not None:
            told(report.bytes)

    data = path / "data"
    if data.is_dir():
        for file in sorted(p for p in data.rglob("*") if p.is_file()):
            relpath = file.relative_to(path).as_posix()
            if relpath not in listed and not is_companion(file):
                report.problems.append(
                    VerifyProblem("extra", "file is not in the payload manifest", relpath)
                )

    if not any(p.kind == "missing" for p in report.problems):
        _check_oxum(path, report)

    tag_manifest = path / TAG_MANIFEST
    if tag_manifest.is_file():
        for relpath, expected in _read_manifest(tag_manifest, report):
            if relpath.startswith("data/"):
                report.problems.append(
                    VerifyProblem("unsafe_path", "tag manifest lists a payload file", relpath)
                )
                continue
            _check_file(path, relpath, expected, report, count=False)


def listed_checksums(package: Path) -> dict[str, str]:
    """The sha256 of every file that the manifests of a bag list, by its path."""
    report = VerifyReport(package)
    found: dict[str, str] = {}
    for name in (PAYLOAD_MANIFEST, TAG_MANIFEST):
        found.update(_read_manifest(package / name, report))
    return found


def payload_checksums(package: Path) -> Iterator[tuple[str, str]]:
    """The path and the sha256 of every payload file; nothing when they cannot be read."""
    return _read_manifest(package / PAYLOAD_MANIFEST, VerifyReport(package))


def payload_paths(package: Path) -> set[str]:
    """The paths of the payload manifest; empty when it cannot be read."""
    return {path for path, _ in payload_checksums(package)}


def capture_targets(
    storage: Storage,
    targets: list[str],
    *,
    collection: str | None = None,
    every: bool = False,
) -> list[Path]:
    """Capture folders to check: by path, capture id, project name, or all of the storage.

    A project name stands for all finished captures of that project. A path may point to
    any BagIt bag, such as a package written with ``--no-register --output``.
    """
    if every and targets:
        raise UsageError("give capture targets or --all, not both")
    if every:
        return list(all_captures(storage))
    if not targets:
        raise UsageError("nothing to verify: give a capture id, a project name, a path or --all")
    result: list[Path] = []
    for target in targets:
        as_path = Path(target)
        if as_path.is_dir() and (as_path / "bagit.txt").exists():
            result.append(as_path.resolve())
        elif target.startswith("cap_"):
            result.append(find_capture(storage, target, collection))
        else:
            captures = capture_dirs(find_project(storage, target, collection))
            if not captures:
                raise UsageError(f"project {target!r} has no finished captures yet")
            result.extend(captures)
    return list(dict.fromkeys(result))


def all_captures(storage: Storage) -> Iterator[Path]:
    """Every finished capture of the storage, project by project."""
    for project_file in sorted((storage.root / "collections").glob("*/projects/*/project.yaml")):
        folder = project_file.parent / "captures"
        if folder.is_dir():
            # a finished capture that lost its maruvan.json is damaged, not absent
            yield from sorted(
                p
                for p in folder.iterdir()
                if p.is_dir()
                and not p.name.endswith(UNFINISHED)
                and (CAPTURE_ID.search(p.name) or (p / MANIFEST).is_file())
            )


def _read_manifest(manifest: Path, report: VerifyReport) -> Iterator[tuple[str, str]]:
    """The lines of a manifest one by one: a capture may have millions of files."""
    try:
        with manifest.open(encoding="utf-8") as lines:
            # a line ends with LF, CR or CRLF; str.splitlines knows more ends
            for number, line in enumerate(lines, 1):
                if line.strip():
                    yield from _read_line(manifest, number, line, report)
    except (OSError, UnicodeDecodeError) as exc:
        report.problems.append(VerifyProblem("format", f"cannot read {manifest.name}: {exc}"))


def _read_line(
    manifest: Path, number: int, line: str, report: VerifyReport
) -> Iterator[tuple[str, str]]:
    parts = line.split(maxsplit=1)
    if len(parts) != 2 or len(parts[0]) != 64:
        report.problems.append(
            VerifyProblem("format", f"{manifest.name} line {number} is not 'SHA256  PATH'")
        )
        return
    raw = parts[1].rstrip("\n")  # a space at the end belongs to the name
    relpath = _decode_path(raw)
    # bagit-python (1.8) does not encode "%": accept its literal paths too.
    bag = manifest.parent
    if relpath != raw and not (bag / relpath).exists() and (bag / raw).is_file():
        relpath = raw
    if not _safe(relpath):
        report.problems.append(
            VerifyProblem("unsafe_path", f"{manifest.name} line {number}", relpath)
        )
        return
    yield relpath, parts[0].lower()


def _check_file(
    bag: Path, relpath: str, expected: str, report: VerifyReport, *, count: bool
) -> None:
    file = bag / relpath
    if not file.is_file():
        report.problems.append(VerifyProblem("missing", "listed in a manifest, not found", relpath))
        return
    if count:
        report.files += 1
        report.bytes += file.stat().st_size
    try:
        actual = sha256_file(file)
    except OSError as exc:  # a failing disk shows itself here
        report.problems.append(
            VerifyProblem("unreadable", f"cannot read it: {exc.strerror or exc}", relpath)
        )
        return
    if actual != expected:
        report.problems.append(
            VerifyProblem("changed", f"sha256 {actual}, the manifest says {expected}", relpath)
        )


def _check_oxum(bag: Path, report: VerifyReport) -> None:
    info = bag / "bag-info.txt"
    if not info.is_file():
        return
    for line in info.read_text(encoding="utf-8", errors="replace").splitlines():
        key, _, value = line.partition(":")
        if key.strip().lower() != "payload-oxum":
            continue
        octets, _, count = value.strip().partition(".")
        if not (octets.isdigit() and count.isdigit()):
            report.problems.append(VerifyProblem("oxum", f"Payload-Oxum {value.strip()!r}"))
            return
        if (int(octets), int(count)) != (report.bytes, report.files):
            report.problems.append(
                VerifyProblem(
                    "oxum",
                    f"Payload-Oxum says {octets} bytes in {count} files, "
                    f"the manifest lists {report.bytes} bytes in {report.files} files",
                )
            )
        return


def _decode_path(value: str) -> str:
    """BagIt 1.0 (RFC 8493, section 2.1.3) percent-encodes CR, LF and % in manifest paths."""
    return value.replace("%0D", "\r").replace("%0A", "\n").replace("%25", "%")


def _safe(relpath: str) -> bool:
    pure = PurePosixPath(relpath)
    return not pure.is_absolute() and ".." not in pure.parts and "\\" not in relpath


def _capture_id(path: Path) -> str | None:
    """The id in ``maruvan.json``; for a damaged one, that in the name of the folder."""
    value: Any = None
    try:
        loaded = json.loads((path / MANIFEST).read_text(encoding="utf-8"))
        value = loaded.get("capture_id") if isinstance(loaded, dict) else None
    except (OSError, ValueError):
        pass
    if value:
        return str(value)
    name = CAPTURE_ID.search(path.resolve().name)
    return name.group(1) if name else None
