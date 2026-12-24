"""The files of a package as they lie on the disk (FR-VIEW-60, ADR-0044).

:class:`PackageFiles` is the file manager of :mod:`.files` over what the package consists of:
WARC files, entities, raw answers, logs and the files of BagIt, each with its purpose, its size
and the checksum that the manifest has for it. What the manifest lists and the disk does not
have, and the other way round, is shown too. A WARC file opens as its records
(:mod:`.records`), the job log as its events.
"""

from __future__ import annotations

import gzip
import json
import os
import threading
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import IO, Literal, cast

from .errors import UsageError
from .export import MANIFEST
from .files import Files, FileType, Preview, Sort, Source
from .joblog import JOB_LOG
from .opened import CaptureClosed, Document, Tables, date_text
from .package import TAG_MANIFEST, is_companion, sha256_file
from .records import Records
from .storage import Storage
from .verify import PAYLOAD_MANIFEST, listed_checksums
from .view import packaged_file

LOG = f"data/{JOB_LOG}"
ROLES = {
    MANIFEST: "manifest",
    "project.yaml": "project",
    "README.txt": "readme",
    "bagit.txt": "bag",
    "bag-info.txt": "bag",
    PAYLOAD_MANIFEST: "bag",
    TAG_MANIFEST: "bag",
    LOG: "job_log",
}
"""What the files outside ``data/`` are for, and the job log; the manifest says it of the
others."""
MAIN = (MANIFEST, "project.yaml", LOG)
"""What a person looks for first."""
WARC_NAMES = (".warc", ".warc.gz")
CHECK_BYTES = 100_000_000
"""A file up to this size is compared with its checksum when it is opened."""
KEPT = 3
"""WARC files of a capture whose records are open at the same time."""

LogPart = Literal["all", "messages", "problems"]
_PARTS: dict[LogPart, str] = {
    "all": "1",
    "messages": "event <> 'progress'",
    "problems": "problem",
}
MAX_LOG_PAGE = 200


class PackageFiles(Files):
    """The files of the package of one capture. Safe to use from several threads."""

    def __init__(self, capture: Path, storage: Storage) -> None:
        self._records: OrderedDict[str, Records] = OrderedDict()
        self._log: LogReader | None = None
        self._making = threading.Lock()
        self._made = 0
        super().__init__(capture, storage)

    @staticmethod
    def _has_addresses(capture: Path) -> bool:
        return False

    @staticmethod
    def stamp_of(capture: Path) -> tuple[str, int]:
        source = capture / MANIFEST
        return str(source), source.stat().st_mtime_ns

    def close(self) -> None:
        Tables.close(self)  # stops the reading of a WARC file, if there is one
        with self._making:
            for one in (*self._records.values(), *([self._log] if self._log else [])):
                one.close()
        super().close()  # and the folder of all these files

    # --- the tree --------------------------------------------------------------------------

    def _entities(self) -> Iterator[Document]:
        """The files in the form of entities: the id of each is its path."""
        listed = listed_checksums(self.root)
        about = {
            str(one.get("path")): one
            for one in self.manifest.get("artifacts") or []
            if isinstance(one, dict)
        }
        found = dict(self._on_disk())
        folders: set[str] = set()
        for path in sorted({*listed, *found, *(path for path in about if _is_inside(path))}):
            for parent in list(PurePosixPath(path).parents)[-2::-1]:
                if str(parent) not in folders:
                    folders.add(str(parent))
                    yield _node("folder", parent)
            artifact = about.get(path, {})
            expected = artifact.get("bytes")
            size = found.get(path)
            file: Document = {
                "path": path,
                "mime": artifact.get("mime"),
                "sha256": listed.get(path) or artifact.get("sha256"),
            }
            if size is not None:
                file["size"] = size
                if isinstance(expected, int) and expected != size:
                    file["checksum_match"] = False
            yield {
                **_node("file", PurePosixPath(path)),
                "file": file,
                "extra": {
                    "listed": path in listed or path in about or path in ROLES,
                    "listed_size": expected,
                    "role": ROLES.get(path) or artifact.get("role"),
                    "artifact": artifact,
                },
            }

    def _on_disk(self) -> Iterator[tuple[str, int]]:
        for folder, _, names in os.walk(self.root):
            for name in names:
                path = Path(folder, name)
                if not path.is_symlink() and not is_companion(path):
                    yield path.relative_to(self.root).as_posix(), path.stat().st_size

    def _source(self, entity: Document) -> Path | None:
        path = str((entity.get("file") or {}).get("path") or "")
        if path.startswith("data/"):
            return packaged_file(self.root, path)
        source = self.root / path
        # a name without a folder, which was found on the disk or is in a manifest
        return source if "/" not in path and source.is_file() and not source.is_symlink() else None

    @contextmanager
    def _open(self, source: Source) -> Iterator[IO[bytes]]:
        """A compressed text is read as the text."""
        if isinstance(source, Path) and source.name.endswith(".gz"):
            with gzip.open(source, "rb") as stream:
                yield cast(IO[bytes], stream)
            return
        with super()._open(source) as plain:
            yield plain

    def _preview(self, entity: Document, source: Source) -> Preview:
        path = str(entity["id"])
        if path == LOG:
            return "log"
        if path.endswith(WARC_NAMES):
            return "records"
        if path.endswith(".gz"):
            name = path.removesuffix(".gz")
            inner = {"title": PurePosixPath(name).name, "file": {"path": name}}
            return super()._preview(inner, source)
        return super()._preview(entity, source)

    def _entry(self, data: str, parent: str, folders: int, files: int, size: int) -> Document:
        entry = super()._entry(data, parent, folders, files, size)
        extra = json.loads(data).get("extra") or {}
        if entry["type"] != "folder":
            entry["role"] = extra.get("role")
            if entry["state"] == "saved" and not extra.get("listed"):
                entry["state"] = "extra"
        return entry

    def _details(self, entity: Document, entry: Document) -> Document:
        artifact = (entity.get("extra") or {}).get("artifact") or {}
        schema = artifact.get("schema")
        return {**super()._details(entity, entry), "format": str(schema) if schema else None}

    # --- what the pages ask for ------------------------------------------------------------

    def about(self) -> Document:
        with self._reading():
            main = [
                {"id": path, "name": PurePosixPath(path).name, "role": ROLES[path]}
                for path in MAIN
                if (entity := self._entity(path)) and self._source(entity)
            ]
        return {**super().about(), "main": main}

    def item(
        self,
        entity_id: str,
        *,
        kind: FileType | None = None,
        sort: Sort = "name",
        reverse: bool = False,
    ) -> Document | None:
        """As :meth:`Files.item`; a file that is not too large is compared with the checksum of
        the manifest right away."""
        found = super().item(entity_id, kind=kind, sort=sort, reverse=reverse)
        if found is None or found["type"] == "folder":
            return found
        entity = found["entity"]
        found["entity"] = entity["extra"]["artifact"]
        source = self._source(entity)
        if source is not None and found["sha256"] and found["match"] is None:
            try:
                if source.stat().st_size <= CHECK_BYTES:
                    found["match"] = sha256_file(source) == found["sha256"]
                    found["differs"] = not found["match"]
            except OSError:  # a failing disk; what can be read of the file is shown
                found["match"] = None
        return found

    def log(self, *, part: LogPart = "all", offset: int = 0, limit: int = 100) -> Document | None:
        """The events of the job log; ``None``: the package has none."""
        with self._making:
            if self._log is None:
                source = packaged_file(self.root, LOG)
                if source is None:
                    return None
                self._stop_if_closed()
                self._log = LogReader(source, self.workdir / "log.sqlite")
            reader = self._log
        return reader.page(part=part, offset=offset, limit=limit)

    def records(self, path: str) -> Records | None:
        """The records of a WARC file, which is read first; ``None``: there is no such file."""
        with self._making:  # two pages that ask for one file read it once
            known = self._records.pop(path, None)
            if known is None:
                source = packaged_file(self.root, path)
                if source is None:
                    return None
                if not path.endswith(WARC_NAMES):
                    raise UsageError(f"{PurePosixPath(path).name} is not a WARC file")
                self._stop_if_closed()
                self._made += 1
                known = Records(
                    source, self.workdir / f"records-{self._made}", lambda: self._closed
                )
            self._records[path] = known
            while len(self._records) > KEPT:
                self._records.popitem(last=False)[1].close()
            return known

    def _stop_if_closed(self) -> None:
        if self._closed:
            raise CaptureClosed


class LogReader(Tables):
    """The events of a job log. Safe to use from several threads."""

    def __init__(self, source: Path, path: Path) -> None:
        """``path`` is the temporary file."""
        self.source = source
        super().__init__(path)

    def _load(self) -> None:
        self.db.execute(
            "CREATE TABLE events (n INTEGER PRIMARY KEY, event TEXT, problem INTEGER, data TEXT)"
        )
        with self.source.open(encoding="utf-8", errors="replace") as lines:
            self.db.executemany(
                "INSERT INTO events (event, problem, data) VALUES (?, ?, ?)",
                map(_event, filter(str.strip, lines)),
            )

    def page(self, *, part: LogPart = "all", offset: int = 0, limit: int = 100) -> Document:
        """``limit`` events from the place ``offset`` on: all of them, those that are not
        progress, or only warnings and errors."""
        offset, limit = max(0, offset), max(1, min(limit, MAX_LOG_PAGE))
        with self._reading():
            columns = ", ".join(f"count(*) FILTER (WHERE {where})" for where in _PARTS.values())
            counts = dict(
                zip(
                    _PARTS, self.db.execute(f"SELECT {columns} FROM events").fetchone(), strict=True
                )
            )
            rows = self.db.execute(
                f"SELECT n, data FROM events WHERE {_PARTS[part]} ORDER BY n LIMIT ? OFFSET ?",
                (limit, offset),
            )
            return {
                "total": counts[part],
                "offset": offset,
                "counts": counts,
                "events": [{"seq": n, **json.loads(data)} for n, data in rows],
            }


def _event(line: str) -> tuple[str, bool, str]:
    """A line of the log. One that is no event, as in a damaged file, is shown as it is."""
    try:
        found = json.loads(line)
    except (ValueError, RecursionError):
        found = None
    if not isinstance(found, dict):
        found = {"message": line.rstrip("\n")}
    known = {name: found.pop(name, None) for name in ("ts", "event", "level", "message")}
    for name in ("job_id", "project"):  # the same in every line
        found.pop(name, None)
    event = str(known["event"] or "log")
    level = None if known["level"] is None else str(known["level"])
    problem = level in ("warning", "error") or event in ("warning", "error", "blocked")
    shown = {
        "ts": date_text(known["ts"]),
        "event": event,
        "level": level,
        "message": None if known["message"] is None else str(known["message"]),
        "data": found,
    }
    return event, problem, json.dumps(shown, ensure_ascii=False)


def _is_inside(path: str) -> bool:
    """A path of the manifest that names a file of the package."""
    pure = PurePosixPath(path)
    return pure.parts[:1] == ("data",) and ".." not in pure.parts and "\\" not in path


def _node(kind: str, path: PurePosixPath) -> Document:
    parent = str(path.parent)
    return {
        "id": str(path),
        "kind": kind,
        "title": path.name,
        "parent_id": None if parent == "." else parent,
    }


__all__ = ["LOG", "LogPart", "LogReader", "PackageFiles"]
