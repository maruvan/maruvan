"""Storage layout: collections, projects, captures (spec section 9.1)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import platformdirs

from .errors import ConflictError, StorageUnavailable
from .ids import new_id
from .package import PackageWriter
from .settings import storage_setting
from .system import windows_process_runs

DEFAULT_COLLECTION = "default"
_KIND_LINE = re.compile(r"^kind:[ \t]*[\"']?project[\"']?[ \t]*(#.*)?$", re.MULTILINE)
SYNC_FILE = ".maruvan-sync.json"
_SYNC_FILE = SYNC_FILE
MOVING = "moving"
"""In a lock that is held only while folders move, after the number of the process."""
MOVE_WAIT = 60.0
"""How long somebody waits for such a lock, in seconds."""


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
        self,
        data: dict[str, object],
        text: str,
        *,
        force: bool = False,
        source: Path | None = None,
    ) -> RegisteredProject:
        """Register a project file or update its stored copy (FR-PRJ-03, FR-PRJ-15).

        ``source`` is where the text was read. The stored copy itself brings nothing new: it is
        left alone, with what is known of the user's own file. An edit that the interface made
        would be lost otherwise when that file runs after a run from the storage."""
        # the package of an import holds the lines of Windows when it was made there. The stored
        # copy is read with "\n": another ending would look like an edit of the user
        text = text.replace("\r\n", "\n")
        collection = str(data.get("collection") or DEFAULT_COLLECTION)
        name = str(data["name"])
        directory = self.project_dir(collection, name)
        stored_path = directory / "project.yaml"
        sync_path = directory / _SYNC_FILE
        external_sha = _sha(text)

        own_id = read_id(text)
        if source is not None and own_id and _is_same_file(source, stored_path):
            return RegisteredProject(own_id, collection, name, directory, text)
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
        write_text(stored_path, new_text)
        write_text(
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
    def lock(project_dir: Path, *, moving: bool = False) -> Iterator[None]:
        """One run per project at a time (FR-PRJ-14). ``moving``: only while folders move, so
        whoever comes meanwhile waits for it: a run must not fail because the one before puts
        old captures into the trash."""
        project_dir.mkdir(parents=True, exist_ok=True)
        lock_path = project_dir / ".lock"
        until = time.monotonic() + MOVE_WAIT
        while True:
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                pid, moves = lock_holder(lock_path)
                if pid is not None and not pid_alive(pid):
                    lock_path.unlink(missing_ok=True)
                elif moves and time.monotonic() < until:
                    time.sleep(0.05)
                else:
                    raise ConflictError(
                        f"project in {project_dir} is already running (pid {pid or '?'}); "
                        f"if no run is active, delete {lock_path}"
                    ) from None
        try:
            os.write(fd, f"{os.getpid()} {MOVING}".encode() if moving else b"%d" % os.getpid())
            os.close(fd)
            yield
        finally:
            lock_path.unlink(missing_ok=True)


def lock_holder(lock_path: Path) -> tuple[int | None, bool]:
    """The process that holds a lock, if it says which, and whether it only moves folders."""
    try:
        pid, _, what = lock_path.read_text(encoding="utf-8").strip().partition(" ")
    except FileNotFoundError:
        return None, True  # it has just ended: look again
    return int(pid) if pid.isdigit() else None, what == MOVING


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


def _is_same_file(one: Path, other: Path) -> bool:
    try:
        return one.samefile(other)
    except OSError:
        return False


def write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def pid_alive(pid: int) -> bool:
    """Whether a process with this number runs. Another one may have got the number since."""
    if sys.platform == "win32":
        return windows_process_runs(pid)  # os.kill(pid, 0) sends CTRL_C_EVENT there
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True
