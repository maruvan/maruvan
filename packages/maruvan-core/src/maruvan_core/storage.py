"""Storage layout: collections, projects, captures (spec section 9.1)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import platformdirs

from .errors import ConflictError, StorageUnavailable
from .ids import new_id
from .package import PackageWriter
from .settings import storage_setting

DEFAULT_COLLECTION = "default"
_KIND_LINE = re.compile(r"^kind:[ \t]*[\"']?project[\"']?[ \t]*(#.*)?$", re.MULTILINE)
SYNC_FILE = ".maruvan-sync.json"
_SYNC_FILE = SYNC_FILE


def builtin_storage_root() -> Path:
    """The storage of a user who chose none."""
    return platformdirs.user_data_path("maruvan", appauthor=False) / "storage"


def configured_storage_root() -> Path:
    """The storage of the settings file (``maruvan storage use``), or the built-in one."""
    return storage_setting() or builtin_storage_root()


def default_storage_root() -> Path:
    """The storage without ``--storage``: ``MARUVAN_STORAGE``, then the settings file."""
    env = os.environ.get("MARUVAN_STORAGE")
    if env:
        return Path(env).expanduser()
    return configured_storage_root()


@dataclass(frozen=True)
class RegisteredProject:
    id: str
    collection: str
    name: str
    directory: Path
    text: str  # stored project.yaml, with id


class Storage:
    def __init__(self, root: Path) -> None:
        self.root = root

    def project_dir(self, collection: str, name: str) -> Path:
        return self.root / "collections" / collection / "projects" / name

    def register(
        self, data: dict[str, object], text: str, *, force: bool = False
    ) -> RegisteredProject:
        """Register a project file or update its stored copy (FR-PRJ-03, FR-PRJ-15)."""
        collection = str(data.get("collection") or DEFAULT_COLLECTION)
        name = str(data["name"])
        directory = self.project_dir(collection, name)
        stored_path = directory / "project.yaml"
        sync_path = directory / _SYNC_FILE
        external_sha = _sha(text)

        if not stored_path.exists():
            # FR-PRJ-12: a former name of a renamed project leads to its new name
            from .rename import forget_name, renamed_to

            renamed = renamed_to(self, collection, name)
            if renamed is not None and not force:
                raise ConflictError(
                    f"project {name} of collection {collection} was renamed to "
                    f"{renamed['name']}: write `name: {renamed['name']}` in the file (or run "
                    f"`maruvan project rename` with --file), or use --force to make a new "
                    f"project {name}"
                )
            if renamed is not None:
                forget_name(self, collection, name)
        if stored_path.exists():
            stored_text = stored_path.read_text(encoding="utf-8")
            stored_id = read_id(stored_text)
            external_id = data.get("id")
            if external_id and stored_id and external_id != stored_id:
                raise ConflictError(
                    f"{stored_path} belongs to project {stored_id}, the file says {external_id}"
                )
            sync = json.loads(sync_path.read_text(encoding="utf-8")) if sync_path.exists() else {}
            edited_since_sync = sync.get("stored_sha256") != _sha(stored_text)
            same_content = _strip_id(stored_text) == _strip_id(text)
            if edited_since_sync and not same_content and not force:
                raise ConflictError(
                    f"{stored_path} was changed since the last run "
                    "and differs from the given file; "
                    "use --force to replace it with the given file"
                )
            project_id = stored_id or str(external_id or new_id("prj"))
        else:
            project_id = str(data.get("id") or new_id("prj"))

        new_text = text if data.get("id") else inject_id(text, project_id)
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StorageUnavailable(
                f"cannot write to the storage {self.root}: {exc.strerror or exc}; is its disk "
                "connected?"
            ) from None
        _atomic_write(stored_path, new_text)
        _atomic_write(
            sync_path,
            json.dumps(
                {"synced_from_sha256": external_sha, "stored_sha256": _sha(new_text)}, indent=2
            ),
        )
        return RegisteredProject(project_id, collection, name, directory, new_text)

    @staticmethod
    def new_capture(project_dir: Path, capture_id: str, started: dt.datetime) -> PackageWriter:
        stamp = started.strftime("%Y%m%dT%H%M%SZ")
        return PackageWriter(project_dir / "captures" / f"{stamp}-{capture_id}")

    @staticmethod
    @contextmanager
    def lock(project_dir: Path) -> Iterator[None]:
        """One run per project at a time (FR-PRJ-14)."""
        project_dir.mkdir(parents=True, exist_ok=True)
        lock_path = project_dir / ".lock"
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = lock_path.read_text(encoding="utf-8").strip() if lock_path.exists() else ""
            if holder.isdigit() and not pid_alive(int(holder)):
                lock_path.unlink(missing_ok=True)
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            else:
                raise ConflictError(
                    f"project in {project_dir} is already running (pid {holder or '?'}); "
                    f"if no run is active, delete {lock_path}"
                ) from None
        try:
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            yield
        finally:
            lock_path.unlink(missing_ok=True)


def inject_id(text: str, project_id: str) -> str:
    """Insert ``id:`` after the top-level ``kind: project`` line, keeping the rest intact."""
    match = _KIND_LINE.search(text)
    if match is None:
        stripped = text.lstrip()
        if stripped.startswith("{"):
            document = json.loads(text)
            document = {
                **{k: document[k] for k in ("maruvan", "kind") if k in document},
                "id": project_id,
                **document,
            }
            return json.dumps(document, ensure_ascii=False, indent=2) + "\n"
        return f"id: {project_id}\n{text}"
    end = match.end()
    return f"{text[:end]}\nid: {project_id}{text[end:]}"


def read_id(text: str) -> str | None:
    """The project id (``prj_...``) in the text of a project file, if it has one."""
    match = re.search(r"^id:[ \t]*[\"']?(prj_[0-9A-HJKMNP-TV-Z]{26})[\"']?", text, re.MULTILINE)
    if match:
        return match.group(1)
    match = re.search(r"\"id\"\s*:\s*\"(prj_[0-9A-HJKMNP-TV-Z]{26})\"", text)
    return match.group(1) if match else None


def _strip_id(text: str) -> str:
    text = re.sub(
        r"^id:[ \t]*[\"']?prj_[0-9A-HJKMNP-TV-Z]{26}[\"']?[ \t]*\n", "", text, flags=re.MULTILINE
    )
    return text.strip()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


file_sha = _sha
"""SHA-256 of the text of a project file, as the sync record keeps it."""


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        # os.kill(pid, 0) sends CTRL_C_EVENT on Windows; treat the lock as held instead.
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True
