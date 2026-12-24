"""Rebuilding the entities of a finished capture from its raw layer (FR-ENT-03, FR-ENT-07).

A strategy writes entities during the capture. A *normalizer* (entry point group
``maruvan.normalizers``) makes the same entities again from the files of the package,
without a request to the source: after an update of Maruvan reads the raw layer better, old
captures gain from it. It gets a :class:`CaptureReader` and yields entities.

The package stays as it is. :func:`normalize_capture` compares the entities with those of
the package and keeps them beside it (:mod:`maruvan_core.rebuilt`, ADR-0036) only when they
differ. An entity keeps the id it has in the package, found by its kind and ``native_id``,
so annotations and links between entities stay valid; a new entity gets an id made from the
capture, the kind and the ``native_id``. A second run gives the same result.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import zlib
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from . import __version__
from .errors import MaruvanError, UsageError
from .events import utc_now
from .export import MANIFEST, iter_entities
from .ids import entity_id
from .package import delete_tree, sha256_file
from .rebuilt import (
    ENTITIES_FILE,
    FOLDER,
    PACKAGE_ENTITIES,
    RECORD,
    rebuilt_folder,
    rebuilt_info,
    storage_of,
)
from .storage import pid_alive

if TYPE_CHECKING:
    from pydantic import BaseModel

    from .context import JobContext
    from .plugin_api import Normalizer

Status = Literal["same", "rebuilt", "current", "unsupported", "failed"]
"""``same``: the package has these entities already. ``rebuilt``: they differ and were
written beside it. ``current``: they were written by an earlier run. ``unsupported``: the
strategy has no normalizer. ``failed``: the raw layer could not be read."""


class EntityIds:
    """Ids for the entities of a capture: the ones the package gave them, else derived ones."""

    def __init__(self, capture_id: str, saved: _SavedEntities | None = None) -> None:
        self.capture_id = capture_id
        self._saved = saved

    def of(self, kind: str, native_id: str, nth: int = 0) -> str:
        """The id of an entity, for the entity itself and for links to it.

        ``nth`` counts the entities of the capture that share their kind and ``native_id``
        from 0, in the order of the capture. Most kinds never have two.
        """
        known = self._saved.id_of(kind, native_id, nth) if self._saved is not None else None
        return known or entity_id(self.capture_id, kind, native_id, nth)


@dataclass
class CaptureReader:
    """The raw layer of a capture, for a normalizer."""

    data: Path
    """``data/`` of the package."""
    capture_id: str
    project_id: str
    url: str
    """``canonical_url`` of the target; secrets in it are masked."""
    ids: EntityIds
    tmp: Path
    """A folder for temporary files; it goes away after the work."""
    strategy: str = ""
    """The strategy that made the capture. This field and the next two are empty while the
    capture still runs (:meth:`running`)."""
    options: Mapping[str, Any] = field(default_factory=dict)
    """The options of the strategy, as the manifest has them."""
    manifest: Mapping[str, Any] = field(default_factory=dict)
    """``maruvan.json``."""
    _artifacts: dict[str, dict[str, Any]] | None = field(default=None, repr=False)

    @classmethod
    def open(cls, capture: Path, tmp: Path, saved: _SavedEntities | None = None) -> CaptureReader:
        """A finished capture."""
        try:
            manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
            capture_id = str(manifest["capture_id"])
            return cls(
                data=capture / "data",
                capture_id=capture_id,
                project_id=str(manifest["project"]["id"]),
                strategy=str(manifest["strategy"]["id"]),
                options=manifest["strategy"].get("options") or {},
                url=str(manifest["project"].get("canonical_url") or ""),
                ids=EntityIds(capture_id, saved),
                tmp=tmp,
                manifest=manifest,
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise MaruvanError(f"{capture.name}: cannot read {MANIFEST}: {exc!r}") from None

    @classmethod
    def running(cls, ctx: JobContext, url: str) -> CaptureReader:
        """The package of a capture that still runs: a strategy whose raw files are written
        can leave its entities to its own normalizer."""
        package = ctx.require_package()
        return cls(
            data=package.data,
            capture_id=ctx.capture_id,
            project_id=ctx.project_id,
            url=url,
            ids=EntityIds(ctx.capture_id),
            tmp=package.tmp,
        )

    def path(self, name: str) -> Path:
        """A file or folder under ``data/``; a name that leads out of it is refused."""
        path = self.data / name
        if not path.resolve().is_relative_to(self.data.resolve()):
            raise MaruvanError(f"{name}: a path that leaves the package")
        return path

    def json(self, name: str) -> Any:
        """A JSON document under ``data/``."""
        try:
            return json.loads(self.path(name).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise MaruvanError(f"cannot read data/{name}: {exc}") from None

    def rows(self, name: str, *, optional: bool = False) -> Iterator[tuple[int, dict[str, Any]]]:
        """Line numbers, from 1, and objects of a JSON Lines file, plain or ``.gz``. A file
        that is not there is an error, or gives nothing when it is ``optional``."""
        path = self.path(name)
        if optional and not path.is_file():
            return
        line = 0
        try:
            opener = gzip.open if path.suffix == ".gz" else open
            with opener(path, "rt", encoding="utf-8") as fh:
                for line, text in enumerate(fh, 1):
                    if not text.strip():
                        continue
                    row = json.loads(text)
                    if not isinstance(row, dict):
                        raise ValueError("not an object")
                    yield line, row
        except (OSError, EOFError, ValueError, zlib.error) as exc:
            raise MaruvanError(f"cannot read data/{name}, line {line}: {exc}") from None

    def options_as[Options: BaseModel](self, model: type[Options]) -> Options:
        """The options as the strategy had them; one that this version of the strategy no
        longer has is left out."""
        return model.model_validate(
            {name: value for name, value in self.options.items() if name in model.model_fields}
        )

    def package_entities(self) -> Iterator[dict[str, Any]]:
        """The entities the strategy wrote into the package. A normalizer reads them only for
        a capture of an older version whose raw files lack what the strategy learned during
        the capture: nothing else in the package has it."""
        capture = self.data.parent
        if (capture / PACKAGE_ENTITIES).is_file():
            yield from iter_entities(capture, original=True)

    def _listed(self) -> dict[str, dict[str, Any]]:
        if self._artifacts is None:
            listed = self.manifest.get("artifacts") or []
            self._artifacts = {str(item["path"]): item for item in listed}
        return self._artifacts

    def artifacts(self, prefix: str = "", *, role: str | None = None) -> list[str]:
        """Files under ``data/`` that the manifest lists, in the order of their names: those
        whose path starts with ``prefix``, those with this role."""
        return [
            path.removeprefix("data/")
            for path, item in self._listed().items()
            if path.startswith(f"data/{prefix}") and role in (None, item.get("role"))
        ]

    def file_info(self, name: str) -> dict[str, Any]:
        """``path``, ``size``, ``mime`` and ``sha256`` of a file under ``data/`` for ``file``
        of an entity: from the manifest, else from the file."""
        known = self._listed().get(f"data/{name}") or {}
        path = self.path(name)
        try:
            return {
                "path": f"data/{name}",
                "size": int(known["bytes"]) if "bytes" in known else path.stat().st_size,
                "mime": known.get("mime"),
                "sha256": str(known.get("sha256") or sha256_file(path)),
            }
        except OSError as exc:
            raise MaruvanError(f"cannot read data/{name}: {exc}") from None

    def sound(self, name: str) -> Path:
        """A file under ``data/`` that has the SHA-256 of the manifest; a damaged one is an
        error, like a file that is not there."""
        path = self.path(name)
        try:
            if sha256_file(path) == self.file_info(name)["sha256"]:
                return path
        except OSError as exc:
            raise MaruvanError(f"cannot read data/{name}: {exc}") from None
        raise MaruvanError(f"data/{name} is damaged: it is not the file of the manifest")

    def raw_ref(self, artifact: str, locator: str | None = None) -> dict[str, Any]:
        """``raw_ref`` of an entity: a file under ``data/`` and the place in it (FR-ENT-02)."""
        place = {"locator": locator} if locator is not None else {}
        return {"capture_id": self.capture_id, "artifact": f"data/{artifact}", **place}


@dataclass
class NormalizeResult:
    """What :func:`normalize_capture` did with a capture."""

    capture: Path
    capture_id: str | None
    strategy: str | None
    status: Status
    normalizer: str | None = None
    entities: int = 0
    added: int = 0
    removed: int = 0
    changed: int = 0
    message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "capture_id": self.capture_id,
            "path": str(self.capture),
            "strategy": self.strategy,
            "normalizer": self.normalizer,
            "status": self.status,
            "entities": self.entities,
            "added": self.added,
            "removed": self.removed,
            "changed": self.changed,
            "message": self.message,
        }


def normalize_capture(
    capture: Path, normalizers: Mapping[str, type[Normalizer]], *, dry_run: bool = False
) -> NormalizeResult:
    """Rebuild the entities of a finished capture of a storage; see :data:`Status`.

    ``normalizers`` are by strategy id (:func:`~maruvan_core.registry.discover_normalizers`).
    With ``dry_run`` nothing is written: the counts say what would change.
    """
    root = storage_of(capture)
    target = rebuilt_folder(capture)
    if root is None or target is None:
        raise UsageError(
            f"{capture} is not a finished capture of a storage: `maruvan import` brings it in"
        )
    result = NormalizeResult(capture, target.name, None, "failed")
    try:
        result.strategy = _strategy_of(capture)
        normalizer = normalizers.get(result.strategy)
        if normalizer is None:
            result.status = "unsupported"
            result.message = f"strategy {result.strategy} has no normalizer"
            return result
        result.normalizer = normalizer.id
        with _Workspace(root, dry_run) as folder:
            _rebuild(result, normalizer, folder, target, dry_run=dry_run)
    except MaruvanError as exc:
        result.status, result.message = "failed", str(exc)
    except Exception as exc:
        # raw files of an unexpected shape, or a fault of a normalizer: the other captures go on
        result.status, result.message = "failed", f"{type(exc).__name__}: {exc}"
    return result


def _rebuild(
    result: NormalizeResult, cls: type[Normalizer], folder: Path, target: Path, *, dry_run: bool
) -> None:
    saved = _SavedEntities(folder / "saved.sqlite")
    try:
        if (result.capture / PACKAGE_ENTITIES).is_file():
            saved.load(iter_entities(result.capture, original=True))
        reader = CaptureReader.open(result.capture, folder, saved)
        digest = hashlib.sha256()
        kinds: Counter[str] = Counter()
        written = folder / "new"
        written.mkdir()
        with gzip.open(written / ENTITIES_FILE, "wt", encoding="utf-8") as fh:
            for entity in cls().normalize(reader):
                _check(entity)
                line = json.dumps(entity, ensure_ascii=False)
                known = saved.compare(entity)
                result.entities += 1
                kinds[entity["kind"]] += 1
                result.added += known is None
                result.changed += known is False
                digest.update(line.encode() + b"\n")
                fh.write(line + "\n")
        result.removed = saved.left()
    finally:
        saved.close()
    content = f"sha256:{digest.hexdigest()}"
    if not (result.added or result.removed or result.changed):
        result.status = "same"
        if not dry_run and target.is_dir():
            delete_tree(target)  # an earlier version gave others
        return
    before = rebuilt_info(result.capture)
    if before is not None and before.get("content") == content:
        result.status = "current"
        return
    result.status = "rebuilt"
    if dry_run:
        return
    record = {
        "capture_id": reader.capture_id,
        "project_id": reader.project_id,
        "strategy": reader.strategy,
        "normalizer": {"id": cls.id, "version": cls.version},
        "maruvan_version": __version__,
        "created_at": utc_now(),
        "entities": result.entities,
        "kinds": dict(sorted(kinds.items())),
        "added": result.added,
        "removed": result.removed,
        "changed": result.changed,
        "content": content,
    }
    (written / RECORD).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    old = folder / "old"
    if target.exists():
        os.replace(target, old)
    os.replace(written, target)


def _strategy_of(capture: Path) -> str:
    try:
        manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
        return str(manifest["strategy"]["id"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise MaruvanError(f"{capture.name}: cannot read {MANIFEST}: {exc!r}") from None


def _check(entity: Any) -> None:
    """The fields that search, the exports and annotations cannot do without."""
    for name in ("id", "kind", "native_id", "project_id", "content_hash"):
        if not isinstance(entity, dict) or not isinstance(entity.get(name), str):
            raise MaruvanError(f"the normalizer made an entity without {name}")


class _SavedEntities:
    """The entities of the package on disk: their ids, and what to compare the new ones with."""

    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode = OFF")
        self.db.execute("PRAGMA synchronous = OFF")
        self.db.execute(
            "CREATE TABLE saved (n INTEGER PRIMARY KEY, id TEXT, kind TEXT, native TEXT, "
            "digest BLOB, found INTEGER DEFAULT 0)"
        )

    def load(self, entities: Iterator[dict[str, Any]]) -> None:
        self.db.execute("BEGIN")
        self.db.executemany(
            "INSERT INTO saved (id, kind, native, digest) VALUES (?, ?, ?, ?)",
            ((e.get("id"), e.get("kind"), str(e.get("native_id")), _digest(e)) for e in entities),
        )
        self.db.execute("CREATE INDEX saved_identity ON saved (kind, native, n)")
        self.db.execute("CREATE INDEX saved_id ON saved (id)")
        self.db.execute("COMMIT")

    def id_of(self, kind: str, native_id: str, nth: int) -> str | None:
        """The id of the entity with this identity, in the order of the package."""
        row = self.db.execute(
            "SELECT id FROM saved WHERE kind = ? AND native = ? ORDER BY n LIMIT 1 OFFSET ?",
            (kind, native_id, nth),
        ).fetchone()
        return str(row[0]) if row is not None else None

    def compare(self, entity: dict[str, Any]) -> bool | None:
        """Whether the package has the same entity; ``None`` when it has none with this id."""
        row = self.db.execute(
            "SELECT n, digest FROM saved WHERE id = ? AND found = 0 LIMIT 1", (entity["id"],)
        ).fetchone()
        if row is None:
            return None
        self.db.execute("UPDATE saved SET found = 1 WHERE n = ?", (row[0],))
        return bool(row[1] == _digest(entity))

    def left(self) -> int:
        """Entities of the package that were not made again."""
        return int(self.db.execute("SELECT count(*) FROM saved WHERE found = 0").fetchone()[0])

    def close(self) -> None:
        self.db.close()


def _digest(entity: Mapping[str, Any]) -> bytes:
    return hashlib.sha256(
        json.dumps(entity, ensure_ascii=False, sort_keys=True).encode("utf-8", "surrogatepass")
    ).digest()


class _Workspace:
    """A folder for the work on a capture: on the disk of the storage, so the result can be
    moved into place, or a temporary one when nothing is to be written there."""

    def __init__(self, root: Path, dry_run: bool) -> None:
        self.parent = None if dry_run else root / FOLDER
        self.path: Path | None = None

    def __enter__(self) -> Path:
        if self.parent is not None:
            self.parent.mkdir(exist_ok=True)
            for left in self.parent.glob(".tmp-*"):  # of a process that was killed
                pid = left.name.split("-")[1]
                if pid.isdigit() and not pid_alive(int(pid)):
                    delete_tree(left)
        self.path = Path(tempfile.mkdtemp(prefix=f".tmp-{os.getpid()}-", dir=self.parent))
        return self.path

    def __exit__(self, *exc: object) -> None:
        if self.path is not None:
            shutil.rmtree(self.path, ignore_errors=True)


__all__ = [
    "CaptureReader",
    "EntityIds",
    "NormalizeResult",
    "Status",
    "normalize_capture",
]
