"""Archive package of a capture: a BagIt 1.0 bag written atomically (spec section 9.2)."""

from __future__ import annotations

import contextlib
import datetime as dt
import errno
import fnmatch
import hashlib
import json
import os
import shutil
import stat
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import __version__
from .writing import Writes

if TYPE_CHECKING:
    from .sharing import SharedFiles

RESUME_FILE = "maruvan-resume.json"
TMP_DIR = ".tmp"
"""The state of the strategy in an unfinished capture; a finished one does not have it."""
UNFINISHED = (".partial", ".abandoned")
"""Suffixes of capture folders that are not finished, even when they hold a manifest: the
manifest is written before the folder gets its final name."""
REGISTERED_FILE = "registered.jsonl"
"""In ``.tmp/``: what the strategy said about the files it saved, for a resumed capture."""
COPY_CHUNK = 1 << 20
SPARE_FILE = "spare"
"""In ``.tmp/``: a file that is being made in the place of another one (FR-STO-07)."""
TAG_FILES = (
    "bagit.txt",
    "bag-info.txt",
    "manifest-sha256.txt",
    "maruvan.json",
    "project.yaml",
    "README.txt",
)
TAG_MANIFEST = "tagmanifest-sha256.txt"
"""The last file of a package: a folder that has it is complete."""
NAMES_CHECKED = "names_checked"
"""In ``maruvan-resume.json``: the capture has no file with a name that its manifest cannot hold.
Those that Maruvan up to 0.4 began do not say so."""


@dataclass(frozen=True)
class Artifact:
    path: str  # relative to the bag root, always starts with "data/"
    role: str
    bytes: int
    sha256: str
    mime: str | None = None
    schema: str | None = None
    """Identifier of the format of the file (FR-ENT-08); None when the MIME type tells it."""
    extra_schema: str | None = None
    """For normalized entities: ``$id`` of the schema of their ``extra`` (FR-ENT-09)."""

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "path": self.path,
            "role": self.role,
            "bytes": self.bytes,
            "sha256": self.sha256,
        }
        if self.mime:
            result["mime"] = self.mime
        if self.schema:
            result["schema"] = self.schema
        if self.extra_schema:
            result["extra_schema"] = self.extra_schema
        return result


@dataclass(frozen=True)
class _Registration:
    role: str
    mime: str | None = None
    schema: str | None = None
    extra_schema: str | None = None


class PackageWriter:
    """Writes into ``<final>.partial`` and renames to ``<final>`` on finalization (FR-STO-03)."""

    def __init__(self, final_dir: Path) -> None:
        # resolve symlinks once (e.g. /var -> /private/var on macOS) so that all paths
        # handed out by path() are relative to the same root
        final_dir = final_dir.resolve()
        self.final_dir = final_dir
        self.root = final_dir.with_name(final_dir.name + ".partial")
        if final_dir.exists():
            raise FileExistsError(final_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.data = self.root / "data"
        self.data.mkdir(exist_ok=True)
        self.tmp = self.root / TMP_DIR
        self.tmp.mkdir(exist_ok=True)
        self._roles: dict[str, _Registration] = {}
        self._formats: list[tuple[str, str]] = []
        self._begin()

    def _begin(self) -> None:
        self.earlier: SharedFiles | None = None
        """The files of the captures before this one, which give their space to the same files
        here (FR-STO-07); the runner sets it."""
        self._shared: dict[str, str] = {}
        """The files that share it, with the SHA-256 that they had then."""
        self.shared_files = self.shared_bytes = 0
        self._any_names = False
        self.writes = Writes()
        """The files that a strategy downloaded: :meth:`save_file`, :meth:`move_file`, and what it
        writes itself with ``writes.opened`` until a file has come whole."""

    @classmethod
    def reopen(cls, partial_dir: Path) -> PackageWriter:
        """Continue writing an interrupted capture (FR-JOB-06)."""
        writer = cls.__new__(cls)
        writer.root = partial_dir.resolve()
        writer.final_dir = writer.root.with_name(writer.root.name.removesuffix(".partial"))
        writer.data = writer.root / "data"
        writer.data.mkdir(exist_ok=True)
        writer.tmp = writer.root / TMP_DIR
        writer.tmp.mkdir(exist_ok=True)
        writer._roles = _read_registered(writer.tmp / REGISTERED_FILE)
        writer._formats = []
        writer._begin()
        # the names that an earlier version chose are in its state and its entities already
        writer._any_names = not writer.read_resume_state().get(NAMES_CHECKED)
        return writer

    def write_resume_state(self, state: dict[str, Any]) -> None:
        """A checkpoint: written to a temporary file, synced, then renamed (NFR-REL-01)."""
        target = self.root / RESUME_FILE
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
        fsync_file(temporary)
        os.replace(temporary, target)
        fsync_dir(self.root)

    def read_resume_state(self) -> dict[str, Any]:
        return read_resume_state(self.root)

    def path(self, relpath: str) -> Path:
        """Absolute path for ``data/<relpath>``; parent directories are created.

        Refuses a name that a manifest cannot hold (:func:`fits_manifest`): the package would
        fail its own check (FR-STO-05)."""
        self._check_name(relpath)
        target = (self.data / relpath).resolve()
        if not target.is_relative_to(self.data.resolve()):
            raise ValueError(f"path escapes the package: {relpath}")
        if not self.data.is_dir():  # its disk is gone: no new tree in its place (FR-STO-14)
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(self.data))
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def save_file(self, relpath: str, content: Path | Iterable[bytes]) -> Path:
        """Write a downloaded file to ``data/<relpath>``: a copy of the file ``content``, or its
        chunks. When it cannot be written, the run ends with :class:`~.writing.WriteFailed`.

        Whatever ends it early, nothing stays there: a file that was cut would look like a
        saved one."""
        target = self._saved_path(relpath)
        try:
            with self.writes.opened(target) as write:
                if isinstance(content, Path):
                    with content.open("rb") as source:
                        while chunk := source.read(COPY_CHUNK):
                            write(chunk)
                else:
                    for chunk in content:
                        write(chunk)
        except BaseException:
            with contextlib.suppress(OSError):
                target.unlink()
            raise
        return target

    def move_file(self, relpath: str, source: Path) -> Path:
        """Move a downloaded file that is on the disk of the package to ``data/<relpath>``: a big
        one is not written twice. It fails as :meth:`save_file` does."""
        target = self._saved_path(relpath)
        with self.writes.to(target):
            os.replace(source, target)
        return target

    def _saved_path(self, relpath: str) -> Path:
        with self.writes.to(self.data / relpath):  # its folders may be too long already
            return self.path(relpath)

    def register(
        self,
        relpath: str,
        role: str,
        mime: str | None = None,
        *,
        schema: str | None = None,
        extra_schema: str | None = None,
        sha256: str | None = None,
    ) -> None:
        """What the file ``data/<relpath>`` is. A resumed capture knows it too: the strategy
        does not save the files again (FR-JOB-06).

        A strategy that has written the whole file and knows its ``sha256`` gives it here: the
        file gives its space back at once when an earlier capture has the same (FR-STO-07)."""
        path = _posix(relpath)
        self._check_name(path)
        if sha256 is not None:
            self._shared.pop(path, None)  # it may have been written once more
            self._share(path, sha256, only_clone=True)
        entry = _Registration(role, mime, schema, extra_schema)
        if self._roles.get(path) == entry:
            return
        self._roles[path] = entry
        registered = self.tmp / REGISTERED_FILE
        with self.writes.to(registered), registered.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"path": path, **asdict(entry)}, ensure_ascii=False) + "\n")

    def _check_name(self, relpath: str) -> None:
        if not self._any_names and not fits_manifest(relpath):
            raise ValueError(
                f"the manifest of a package cannot hold the name {relpath!r}: replace its line "
                "breaks and strip the white space at its end"
            )

    def settle_names(self) -> list[tuple[str, str]]:
        """Rename the files that no manifest can hold (:func:`fitted`): an external tool names
        its files itself. Returns the old and the new paths under ``data/``."""
        if self._any_names:
            return []
        found = [
            (Path(folder) / name).relative_to(self.data).as_posix()
            for folder, _, names in os.walk(self.data)
            for name in names
        ]
        renamed = []
        for old in sorted(path for path in found if not fits_manifest(path)):
            new = fitted(old)
            while os.path.lexists(self.data / new):
                new += "_"
            os.replace(self.data / old, self.path(new))
            renamed.append((old, new))
        return renamed

    def in_earlier(self, sha256: str, size: int) -> bool:
        """Whether an earlier capture of the project has a file with this content."""
        return self.earlier is not None and self.earlier.find(sha256, size) is not None

    def _share(self, path: str, sha256: str, *, only_clone: bool = False) -> bool:
        if self._shared.get(path) == sha256:
            return True
        if self.earlier is None:
            return False
        if not self.earlier.share(
            self.data / path, sha256, self.tmp / SPARE_FILE, only_clone=only_clone
        ):
            return False
        self._shared[path] = sha256
        return True

    def set_formats(self, formats: Iterable[tuple[str, str]]) -> None:
        """``(pattern, schema)`` pairs: the schema of files under ``data/`` that match the
        pattern and were registered without one. ``*`` also matches ``/``; the first
        matching pattern wins (FR-ENT-08)."""
        self._formats = list(formats)

    def has_payload(self) -> bool:
        return any(p.is_file() for p in self.data.rglob("*"))

    def finalize(
        self,
        *,
        build_manifest: Callable[[list[Artifact]], dict[str, Any]],
        project_text: str,
        readme: str,
        bag_info: dict[str, str],
    ) -> Path:
        # the state of the strategy stays until the capture has its final name: the checksums
        # of a large one take minutes, and a run that is killed meanwhile is resumed (AC-04)
        companions = is_companion(self.root / f"._{RESUME_FILE}")
        artifacts = self._artifacts(skip_companions=companions)
        manifest = build_manifest(artifacts)
        (self.root / "maruvan.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        # as bytes: the manifest has the SHA-256 of this text, and Windows would write "\r\n"
        (self.root / "project.yaml").write_bytes(project_text.encode("utf-8"))
        (self.root / "README.txt").write_text(readme, encoding="utf-8")
        (self.root / "bagit.txt").write_text(
            "BagIt-Version: 1.0\nTag-File-Character-Encoding: UTF-8\n", encoding="utf-8"
        )
        payload_bytes = sum(a.bytes for a in artifacts)
        info = {
            "Bagging-Date": dt.datetime.now(dt.UTC).date().isoformat(),
            "Bag-Software-Agent": f"Maruvan/{__version__}",
            "Payload-Oxum": f"{payload_bytes}.{len(artifacts)}",
            **bag_info,
        }
        (self.root / "bag-info.txt").write_text(
            "".join(f"{key}: {_one_line(value)}\n" for key, value in info.items()), encoding="utf-8"
        )
        (self.root / "manifest-sha256.txt").write_text(
            "".join(f"{a.sha256}  {encode_manifest_path(a.path)}\n" for a in artifacts),
            encoding="utf-8",
        )
        tag_lines = [f"{sha256_file(self.root / name)}  {name}\n" for name in TAG_FILES]
        (self.root / TAG_MANIFEST).write_text("".join(tag_lines), encoding="utf-8")
        # NFR-REL-01: every file is on disk before the rename makes the capture final
        sync_tree(self.root, leave_out=self.tmp)
        os.replace(self.root, self.final_dir)
        fsync_dir(self.final_dir.parent)
        clear_state(self.final_dir)
        return self.final_dir

    def discard(self) -> None:
        with contextlib.suppress(OSError):
            delete_tree(self.root)

    def _artifacts(self, *, skip_companions: bool = False) -> list[Artifact]:
        result = []
        for file in sorted(p for p in self.data.rglob("*") if p.is_file()):
            rel = "data/" + file.relative_to(self.data).as_posix()
            inner = rel[len("data/") :]
            self._check_name(inner)
            if skip_companions and inner not in self._roles and is_companion(file):
                continue
            entry = self._roles.get(inner) or _Registration(_default_role(file.name))
            schema = entry.schema or self._format_of(inner)
            size, digest = file.stat().st_size, sha256_file(file)
            if self._share(inner, digest):
                self.shared_files += 1
                self.shared_bytes += size
            result.append(
                Artifact(
                    rel,
                    entry.role,
                    size,
                    digest,
                    entry.mime,
                    schema,
                    entry.extra_schema,
                )
            )
        return result

    def _format_of(self, relpath: str) -> str | None:
        for pattern, schema in self._formats:
            if fnmatch.fnmatchcase(relpath, pattern):
                return schema
        return None


def read_resume_state(capture: Path) -> dict[str, Any]:
    """The checkpoint of an unfinished capture; empty when it has none."""
    try:
        state: dict[str, Any] = json.loads((capture / RESUME_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return state


def _read_registered(path: Path) -> dict[str, _Registration]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return {}
    if text and not text.endswith("\n"):  # cut by a crash: the next line starts anew
        with path.open("a", encoding="utf-8") as fh:
            fh.write("\n")
    result = {}
    for line in text.split("\n"):
        with contextlib.suppress(ValueError, TypeError, KeyError):
            entry = json.loads(line)
            file = str(entry.pop("path"))
            result[file] = _Registration(**entry)
    return result


def _default_role(name: str) -> str:
    if name.endswith((".warc.gz", ".warc")):
        return "warc"
    if name.endswith(".cdxj"):
        return "cdxj"
    if name == "pages.jsonl":
        return "pages"
    return "raw"


def is_companion(path: Path) -> bool:
    """A file ``._NAME`` with the attributes of the file ``NAME`` beside it.

    macOS keeps them there on a disk whose file system has no attributes of its own, such as
    ExFAT, and makes, changes and deletes them by itself: they are not a part of a package.
    A site or a cloud folder may have such files too; those are in the manifest."""
    if not path.name.startswith("._") or not path.with_name(path.name[2:]).exists():
        return False
    try:
        with path.open("rb") as handle:
            return handle.read(4) == b"\x00\x05\x16\x07"  # AppleDouble
    except OSError:
        return False


def delete_tree(path: Path) -> None:
    """Delete a folder with its read-only files, and with files that go by themselves:
    macOS deletes the companion of a file together with it (:func:`is_companion`)."""

    def again(function: Any, name: str, exc: BaseException) -> None:
        if isinstance(exc, FileNotFoundError):
            return
        # a read-only file or folder of a package: make it and its folder writable, again
        for target in (os.path.dirname(name), name):
            if os.path.lexists(target) and not os.path.islink(target):
                os.chmod(target, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        function(name)

    shutil.rmtree(path, onexc=again)


def fsync_file(path: Path) -> None:
    """Flush a file to the disk.

    Windows does that only for a file open for writing, which a read-only one cannot be. Such a
    file is a hard link to one of a finished capture (FR-STO-07), which was flushed with it."""
    windows = os.name == "nt"
    try:
        with path.open("r+b" if windows else "rb") as handle:
            os.fsync(handle.fileno())
    except PermissionError:
        if not windows or path.stat().st_mode & stat.S_IWRITE:
            raise


def fsync_dir(path: Path) -> None:
    """Flush the entries of a folder (a rename, a new file). Windows cannot open folders."""
    if os.name == "nt":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass  # some file systems do not sync folders
    finally:
        os.close(fd)


def clear_state(capture: Path) -> None:
    """Take the state of the strategy out of a capture that has its final name.

    ``maruvan-resume.json`` goes last: :func:`clear_leftovers` finds by it a capture whose run
    was killed right here, or could not delete the state."""
    with contextlib.suppress(OSError):  # the capture is finished all the same
        if (capture / TMP_DIR).exists():
            delete_tree(capture / TMP_DIR)
        (capture / RESUME_FILE).unlink(missing_ok=True)
    make_read_only(capture)


def clear_leftovers(captures: Path) -> None:
    """Finish what a killed run left undone in the finished captures of a project. The caller
    holds the lock of the project: no run is finishing one of them now."""
    for resume in sorted(captures.glob(f"*/{RESUME_FILE}")):
        capture = resume.parent
        if not capture.name.endswith(UNFINISHED) and (capture / TAG_MANIFEST).is_file():
            clear_state(capture)


def sync_tree(root: Path, *, leave_out: Path | None = None) -> None:
    """Flush every file and folder under ``root`` to the disk, but not ``leave_out``."""
    for folder, folders, files in os.walk(root):
        folders[:] = [name for name in folders if Path(folder) / name != leave_out]
        for name in files:
            fsync_file(Path(folder) / name)
        fsync_dir(Path(folder))


def make_read_only(root: Path) -> None:
    """Take the write permission off every file of a finished package (FR-STO-15), so an
    editor or a script does not change it by accident.

    The folders keep theirs: a package has to move to the trash and with a renamed project,
    and to be deleted. Where the file system has no such attribute, or refuses it, the files
    stay as they are."""
    for folder, _, files in os.walk(root):
        for name in files:
            path = Path(folder) / name
            with contextlib.suppress(OSError):
                mode = path.lstat().st_mode
                if stat.S_ISREG(mode):
                    path.chmod(stat.S_IMODE(mode) & ~0o222)


def encode_manifest_path(path: str) -> str:
    """BagIt 1.0 (RFC 8493, section 2.1.3): ``%``, CR and LF in manifest paths are encoded."""
    return path.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def fits_manifest(path: str) -> bool:
    """Whether everybody who reads a manifest finds this path in it.

    BagIt encodes CR and LF only, but bagit-python, and Maruvan up to 0.4, also end a line at
    the other line breaks of Unicode, such as U+0085 and U+2028, and strip the white space at its
    end."""
    line = encode_manifest_path(path)
    return line == line.rstrip() and len(line.splitlines()) <= 1


def fitted(path: str) -> str:
    """A path like ``path`` that a manifest can hold. A name that has to change begins with a
    checksum of the old one, so two names never become one, and it is the same every time."""
    if fits_manifest(path):
        return path
    names = path.split("/")
    fit = ["_".join(name.splitlines()) for name in names]
    fit[-1] = fit[-1].rstrip()
    return "/".join(
        new if new == old else f"{hashlib.sha256(old.encode()).hexdigest()[:8]}-{new}"
        for old, new in zip(names, fit, strict=True)
    )


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _posix(relpath: str) -> str:
    return Path(relpath).as_posix()


def _one_line(value: str) -> str:
    return " ".join(value.split())
