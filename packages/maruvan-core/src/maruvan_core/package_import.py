"""Bringing capture packages of another computer into a storage (FR-IMP-06).

A package is the BagIt ZIP of ``maruvan export --format bagit`` or a capture folder copied as
it is. It goes into the project with the same ``id``, wherever that lives in this storage and
whatever its name is now; without one, the project is made from the ``project.yaml`` of the
package. The capture keeps its id, and its files are not changed.

A package comes from outside, so nothing in it is trusted: paths that leave the package,
links and repeated names are refused; ids and names are checked before they become paths; the
copy is made in a folder of its own in the storage and moved into the project only after
every checksum was verified. A checksum shows damage, not who made the package.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import IO, Any, Literal

from jsonschema import Draft202012Validator

import maruvan_schemas

from .diskspace import disk_space, gigabytes
from .errors import ConflictError, MaruvanError, UsageError
from .exitcodes import ExitCode
from .export import MANIFEST, find_project_by_id
from .keep import KeepRules
from .package import (
    TAG_MANIFEST,
    delete_tree,
    fsync_dir,
    is_companion,
    make_read_only,
    sync_tree,
)
from .plugin_api import Strategy
from .project import ProjectFileError, parse_project_text, validate_project
from .rename import NAME_RE, renamed_to
from .scheduler import pause, resume
from .sharing import SharedFiles, share_package
from .storage import DEFAULT_COLLECTION, Storage, read_id
from .verify import payload_paths, verify_capture
from .warc import MASK

BAG = "bagit.txt"
PROJECT_FILE = "project.yaml"
STAGING = ".import-"
Watch = Callable[[Literal["copying", "checking"], int, int], None]
"""Called after each file with what is done, the bytes of it and those of the package. What it
raises stops the import, and nothing of the package stays."""
_CHUNK = 1 << 20
_MAX_TAG_FILE = 1 << 30
"""``maruvan.json`` is read into memory: a larger one is refused."""


class InvalidPackage(MaruvanError):
    """The package is damaged, unsafe or not one of Maruvan (exit code 5)."""

    exit_code = ExitCode.INVALID

    def __init__(self, message: str, problems: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.problems = problems or []


class NoSpace(UsageError):
    """The disk of the storage has no room for the package."""


@dataclass(frozen=True)
class Imported:
    source: Path
    capture_id: str
    project_id: str
    project_name: str
    collection: str
    directory: Path
    present: bool = False
    """The storage had this capture already; nothing was copied."""
    new_project: bool = False
    files: int = 0
    bytes: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": str(self.source),
            "state": "present" if self.present else "imported",
            "capture_id": self.capture_id,
            "capture": str(self.directory),
            "project": {
                "id": self.project_id,
                "name": self.project_name,
                "collection": self.collection,
                "new": self.new_project,
            },
            "files": self.files,
            "bytes": self.bytes,
            "warnings": list(self.warnings),
        }


def find_packages(path: Path) -> list[Path]:
    """The packages at ``path``: a ZIP, a capture folder, or the ones directly inside a folder
    (a folder of exports, or a project folder with its ``captures/``)."""
    if not path.exists():
        raise UsageError(f"{path} does not exist")
    if path.is_file() or _is_package(path):
        return [path]
    folders = [path, path / "captures"]
    found = [
        child
        for folder in folders
        if folder.is_dir()
        for child in sorted(folder.iterdir())
        if _is_package(child) or (child.is_file() and child.suffix.lower() == ".zip")
    ]
    if not found:
        raise UsageError(
            f"{path} has no Maruvan packages: give a ZIP of `maruvan export --format bagit`, a "
            "capture folder, or a folder with them"
        )
    return found


def newest_first(sources: list[Path]) -> list[Path]:
    """Sources in the order to import them: a new project is made from its newest capture."""

    def started(source: Path) -> str:
        try:
            with _opened(source) as package:
                return str(json.loads(package.read(MANIFEST)).get("started_at") or "")
        except (MaruvanError, ValueError, AttributeError):
            return ""

    return sorted(sources, key=started, reverse=True)


def import_package(
    storage: Storage,
    source: Path,
    strategies: Mapping[str, type[Strategy]],
    *,
    say: Callable[[str], None] | None = None,
    watch: Watch | None = None,
) -> Imported:
    """Verify the package at ``source`` and put its capture into the storage."""
    with _opened(source) as package:
        raw = package.read(MANIFEST)
        manifest = _manifest(raw, source)
        capture_id = str(manifest["capture_id"])
        project_id = str(manifest["project"]["id"])
        existing = _capture_dir(storage, capture_id)
        if existing is not None:
            return _already_there(source, existing, raw, capture_id)

        # everything that can refuse the package is asked before gigabytes are copied
        project_dir = find_project_by_id(storage, project_id)
        text = package.read(PROJECT_FILE).decode("utf-8", errors="replace")
        data: dict[str, Any] | None = None
        if project_dir is None:
            data = _new_project(storage, text, project_id, source, strategies)
        size = package.size()
        space = disk_space(storage.root)
        if size > space.usable:
            raise NoSpace(
                f"{source} takes {gigabytes(size)}, but the disk of {space.path} has "
                f"{gigabytes(space.free)} free and keeps {gigabytes(space.reserve)} free "
                "(FR-JOB-09): free space or use another storage"
            )

        storage.root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=STAGING, dir=storage.root))
        try:
            staged = staging / "package"
            if say is not None:
                large = f" ({gigabytes(size)})" if size >= 10**8 else ""
                say(f"copying {source}{large}")
            package.copy_to(staged, _told(watch, "copying", size))
            if say is not None:
                say(f"checking {capture_id}")
            files, payload = _verify(staged, source, _told(watch, "checking", size))
            if project_dir is not None:
                share_package(staged, SharedFiles.of_project(project_dir), staging / "spare")
            sync_tree(staged)
            warnings = []
            if project_dir is None:
                assert data is not None
                collection = str(data.get("collection") or DEFAULT_COLLECTION)
                if data.get("schedule"):
                    # ADR-0050: a package from elsewhere starts nothing by itself. The pause
                    # comes first: a worker may be looking
                    pause(storage.project_dir(collection, str(data["name"])), "import")
                    warnings.append(
                        f"the schedule of the project is paused: `maruvan schedule resume "
                        f"{data['name']}` lets it run"
                    )
                if (keep := KeepRules.of(data)) is not None:
                    warnings.append(
                        f"the project keeps only {keep.words()}: after a new capture the others "
                        f"go to the trash. `maruvan captures keep {data['name']}` changes it"
                    )
                try:
                    registered = storage.register(data, text)
                except BaseException:
                    resume(storage.project_dir(collection, str(data["name"])))
                    raise
                project_dir = registered.directory
                if MASK in text:
                    warnings.append(
                        f"the project file of the package has secrets replaced with {MASK}: put "
                        f"the values back in {project_dir / PROJECT_FILE} before you run it"
                    )
            target = project_dir / "captures" / f"{_stamp(manifest)}-{capture_id}"
            with Storage.lock(project_dir):
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    raise ConflictError(f"{target} exists already")
                os.replace(staged, target)
                fsync_dir(target.parent)
                make_read_only(target)
        finally:
            with contextlib.suppress(OSError):
                delete_tree(staging)
    return Imported(
        source=source,
        capture_id=capture_id,
        project_id=project_id,
        project_name=project_dir.name,
        collection=project_dir.parent.parent.name,
        directory=target,
        new_project=data is not None,
        files=files,
        bytes=payload,
        warnings=warnings,
    )


def _told(
    watch: Watch | None, what: Literal["copying", "checking"], total: int
) -> Callable[[int], None] | None:
    return None if watch is None else lambda done: watch(what, min(done, total), total)


# --- where a package goes -----------------------------------------------------------------


def _capture_dir(storage: Storage, capture_id: str) -> Path | None:
    found = storage.root.glob(f"collections/*/projects/*/captures/*-{capture_id}")
    return next((p for p in sorted(found) if (p / MANIFEST).is_file()), None)


def _already_there(source: Path, existing: Path, raw: bytes, capture_id: str) -> Imported:
    if _sha256((existing / MANIFEST).read_bytes()) != _sha256(raw):
        raise ConflictError(
            f"{existing} has the id {capture_id} too, but its {MANIFEST} differs from the one "
            f"of {source}: one of them was changed (check both with `maruvan verify`)"
        )
    project_dir = existing.parent.parent
    project_id = read_id((project_dir / PROJECT_FILE).read_text(encoding="utf-8"))
    return Imported(
        source=source,
        capture_id=capture_id,
        project_id=project_id or "",
        project_name=project_dir.name,
        collection=project_dir.parent.parent.name,
        directory=existing,
        present=True,
    )


def _new_project(
    storage: Storage,
    text: str,
    project_id: str,
    source: Path,
    strategies: Mapping[str, type[Strategy]],
) -> dict[str, Any]:
    """The checked project file of the package, whose place in the storage is free."""
    try:
        project = parse_project_text(text, source=f"{source}: {PROJECT_FILE}")
        problems = validate_project(project, strategies)
    except ProjectFileError as exc:
        problems = exc.problems
    errors = [p for p in problems if p.severity == "error"]
    if errors:
        raise InvalidPackage(
            f"the project file of {source} is not valid: {errors[0].message}",
            [p.to_dict() for p in errors],
        )
    data = project.data
    if data.get("id") != project_id:
        raise InvalidPackage(
            f"{source}: {PROJECT_FILE} is project {data.get('id')}, {MANIFEST} says {project_id}"
        )
    name, collection = str(data["name"]), str(data.get("collection") or DEFAULT_COLLECTION)
    if not NAME_RE.match(name) or not NAME_RE.match(collection):
        raise InvalidPackage(f"{source}: {collection}/{name} is not a valid project name")
    if (storage.project_dir(collection, name) / PROJECT_FILE).exists():
        raise ConflictError(
            f"collection {collection} has another project named {name}: rename it with "
            f"`maruvan project rename {name} NEW_NAME`, then import again"
        )
    renamed = renamed_to(storage, collection, name)
    if renamed is not None:
        raise ConflictError(
            f"{name} is the former name of project {renamed['name']} in collection {collection}, "
            f"and the package is another project ({project_id}); import it into another storage"
        )
    return data


# --- reading a package --------------------------------------------------------------------


class _Folder:
    """A capture folder copied from another computer."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._files: list[Path] = []
        listed = payload_paths(root)
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root)
            if path.is_symlink():
                raise InvalidPackage(f"{root}: {relative} is a link; a package has only files")
            junk = _junk(PurePosixPath(relative.as_posix())) or (
                relative.as_posix() not in listed and is_companion(path)
            )
            if path.is_file() and not junk:
                self._files.append(relative)

    def read(self, name: str) -> bytes:
        try:
            return (self.root / name).read_bytes()
        except OSError as exc:
            raise InvalidPackage(f"cannot read {name} of {self.root}: {exc.strerror}") from exc

    def size(self) -> int:
        return sum((self.root / path).stat().st_size for path in self._files)

    def copy_to(self, target: Path, told: Callable[[int], None] | None = None) -> None:
        done = 0
        for relative in self._files:
            place = target / relative
            place.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copyfile(self.root / relative, place)
            except OSError as exc:
                raise MaruvanError(f"cannot copy {self.root / relative}: {exc}") from exc
            done += place.stat().st_size
            if told is not None:
                told(done)


class _Zip:
    """The BagIt ZIP of ``maruvan export --format bagit``."""

    def __init__(self, source: Path, archive: zipfile.ZipFile) -> None:
        self.source = source
        self.archive = archive
        entries = [i for i in archive.infolist() if not i.filename.startswith("__MACOSX/")]
        bags = [i.filename for i in entries if PurePosixPath(i.filename).name == BAG]
        # the bag itself is the outermost one: a payload may hold a bagit.txt of its own
        bag = min(bags, key=lambda name: name.count("/"), default="")
        if not bag or bag.count("/") > 1:
            raise InvalidPackage(_not_a_package(source))
        self.prefix = bag[: -len(BAG)]
        self.entries: dict[PurePosixPath, zipfile.ZipInfo] = {}
        for info in entries:
            if info.is_dir():
                continue
            if not info.filename.startswith(self.prefix):
                raise InvalidPackage(
                    f"{source} holds more than one folder: import the packages one by one"
                )
            path = PurePosixPath(info.filename[len(self.prefix) :])
            if _junk(path):
                continue
            if path.is_absolute() or ".." in path.parts or "\\" in info.filename:
                raise InvalidPackage(f"{source}: the path {info.filename!r} leaves the package")
            if stat.S_ISLNK(info.external_attr >> 16):
                raise InvalidPackage(f"{source}: {path} is a link; a package has only files")
            if path in self.entries:
                raise InvalidPackage(f"{source}: {path} is in the ZIP more than once")
            self.entries[path] = info

    def read(self, name: str) -> bytes:
        info = self.entries.get(PurePosixPath(name))
        if info is None:
            raise InvalidPackage(_not_a_package(self.source, name))
        if info.file_size > _MAX_TAG_FILE:
            raise InvalidPackage(f"{self.source}: {name} is too large ({info.file_size} bytes)")
        with self._reading(name), self.archive.open(info) as stream:
            return stream.read()

    def size(self) -> int:
        return sum(info.file_size for info in self.entries.values())

    def copy_to(self, target: Path, told: Callable[[int], None] | None = None) -> None:
        root = target.resolve()
        done = 0
        for path, info in self.entries.items():
            place = target / path
            if not place.resolve().is_relative_to(root):  # such as a drive letter on Windows
                raise InvalidPackage(
                    f"{self.source}: the path {info.filename!r} leaves the package"
                )
            place.parent.mkdir(parents=True, exist_ok=True)
            # zipfile gives at most the declared size, which the free space was checked for
            with self._reading(str(path)), self.archive.open(info) as stream:
                self._write(stream, place)
            done += info.file_size
            if told is not None:
                told(done)

    def _write(self, stream: IO[bytes], place: Path) -> None:
        try:
            out = place.open("xb")
        except OSError as exc:
            raise MaruvanError(f"cannot write {place.name}: {exc.strerror or exc}") from exc
        with out:
            shutil.copyfileobj(stream, out, _CHUNK)

    @contextmanager
    def _reading(self, name: str) -> Iterator[None]:
        try:
            yield
        except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
            raise InvalidPackage(f"{self.source} is damaged at {name}: {exc}") from exc
        except (RuntimeError, NotImplementedError) as exc:  # encrypted, unknown compression
            raise InvalidPackage(f"{self.source}: {name} cannot be read: {exc}") from exc


@contextmanager
def _opened(source: Path) -> Iterator[_Folder | _Zip]:
    if source.is_dir():
        yield _Folder(source)
        return
    try:
        archive = zipfile.ZipFile(source)
    except zipfile.BadZipFile:
        raise InvalidPackage(_not_a_package(source)) from None
    except OSError as exc:
        raise UsageError(f"cannot read {source}: {exc.strerror or exc}") from exc
    with archive:
        yield _Zip(source, archive)


def _is_package(path: Path) -> bool:
    return path.is_dir() and (path / BAG).is_file() and (path / MANIFEST).is_file()


def _not_a_package(source: Path, missing: str = BAG) -> str:
    return (
        f"{source} is not a package of Maruvan ({missing} is missing): `maruvan import` takes "
        "what `maruvan export --format bagit` makes, and web archives (.warc, .warc.gz, .wacz)"
    )


def _junk(path: PurePosixPath) -> bool:
    """Files that a file manager leaves; a payload keeps its own, they are in the manifest."""
    return path.name in (".DS_Store", "desktop.ini", "Thumbs.db") and path.parts[0] != "data"


# --- checks -------------------------------------------------------------------------------


def _manifest(raw: bytes, source: Path) -> dict[str, Any]:
    """``maruvan.json`` with the fields that ids and paths are made from checked."""
    try:
        manifest = json.loads(raw)
    except ValueError as exc:
        raise InvalidPackage(f"{source}: {MANIFEST} is not JSON: {exc}") from None
    if not isinstance(manifest, dict):
        raise InvalidPackage(f"{source}: {MANIFEST} is not an object")
    # the list of artifacts can be very long, and the checksums cover the files
    header = {**manifest, "artifacts": []}
    error = next(Draft202012Validator(maruvan_schemas.load("manifest")).iter_errors(header), None)
    if error is not None:
        where = ".".join(str(part) for part in error.path)
        raise InvalidPackage(
            f"{source}: {MANIFEST} is not valid at {where or '/'}: {error.message}"
        )
    return manifest


def _verify(staged: Path, source: Path, told: Callable[[int], None] | None) -> tuple[int, int]:
    """Check every file against the BagIt manifests; the payload files and their bytes."""
    if not (staged / TAG_MANIFEST).is_file():
        raise InvalidPackage(_not_a_package(source, TAG_MANIFEST))
    report = verify_capture(staged, told=told)
    if not report.valid:
        first = report.problems[0]
        more = f" and {len(report.problems) - 1} more" if len(report.problems) > 1 else ""
        raise InvalidPackage(
            f"{source} is damaged: {first.path or 'package'}: {first.message}{more}",
            [p.to_dict() for p in report.problems],
        )
    return report.files, report.bytes


def _stamp(manifest: Mapping[str, Any]) -> str:
    """``20261222T075659Z`` of ``started_at``, as :meth:`Storage.new_capture` names folders."""
    return re.sub(r"[-:]|\.\d+", "", str(manifest["started_at"]))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
