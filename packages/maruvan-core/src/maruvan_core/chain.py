"""Incremental captures and the captures they stand on (FR-VER-02, FR-VER-08, ADR-0049).

An incremental capture (``mode: incremental``) has only what is new or changed since the capture
that ``parent_capture_id`` names. What did not change has a line ``same`` in
:mod:`.checked`, which names the capture that has the content. So a capture is read together
with those before it, back to the nearest full one: this is its chain. Nothing is copied, and
no package is changed when another one is taken away: what is missing then is named.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .checked import CHECKED, masked_id, read_checked
from .export import MANIFEST, capture_dirs, has_entities, iter_entities
from .history import DAMAGED, view_of
from .ids import CAPTURE_ID, entity_id
from .package import UNFINISHED, read_resume_state
from .recorded import is_there, place_of

FULL: Literal["full"] = "full"
INCREMENTAL: Literal["incremental"] = "incremental"
MODES = (FULL, INCREMENTAL)
HELD = "_held"
"""In an entity of :func:`whole_entities` that another capture has: ``capture_id`` and
``folder``, which is ``None`` when that capture is not there. Never in a package."""


@dataclass(frozen=True)
class Linked:
    """A capture and what it says of the one before it."""

    folder: Path
    capture_id: str
    parent: str | None = None
    incremental: bool = False

    @classmethod
    def read(cls, folder: Path) -> Linked:
        """A finished capture or an interrupted one. ``ValueError`` when it does not say what
        it is, ``OSError`` when it is not there."""
        if folder.name.endswith(UNFINISHED):
            told: Any = read_resume_state(folder)
        else:
            told = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        if not isinstance(told, dict) or not isinstance(told.get("capture_id"), str):
            raise ValueError(f"{folder.name} has no capture_id")
        parent = told.get("parent_capture_id")
        return cls(
            folder,
            told["capture_id"],
            parent if isinstance(parent, str) else None,
            told.get("mode") == INCREMENTAL and isinstance(parent, str),
        )


@dataclass(frozen=True)
class Chain:
    """A capture and those it stands on, the newest first."""

    members: tuple[Linked, ...] = ()
    missing: str | None = None
    """The id of the first capture that is not there, or cannot be read."""


def chain_of(capture: Path) -> Chain:
    """The chain of a capture, which goes on in the folder that the capture is in."""
    try:
        members = [Linked.read(capture)]
    except (OSError, ValueError):
        return Chain()
    beside: dict[str, Path] | None = None
    while members[-1].incremental:
        wanted = members[-1].parent
        assert wanted is not None
        if beside is None:
            beside = _by_id(capture.parent)
        folder = beside.get(wanted)
        try:
            if folder is None or any(one.capture_id == wanted for one in members):
                return Chain(tuple(members), wanted)
            members.append(Linked.read(folder))
        except (OSError, ValueError):
            return Chain(tuple(members), wanted)
    return Chain(tuple(members))


def _by_id(captures: Path) -> dict[str, Path]:
    """The finished captures of a folder. An imported copy has the id of its original: the
    first one counts."""
    found: dict[str, Path] = {}
    for folder in sorted(captures.iterdir()) if captures.is_dir() else ():
        name = CAPTURE_ID.search(folder.name)
        if name is not None and (folder / MANIFEST).is_file():
            found.setdefault(name[1], folder)
    return found


def dependents_of(captures: Path, given: Collection[Path]) -> list[Path]:
    """The captures that cannot be read as a whole without one of the ``given`` ones, and are
    not among them, the newest first. An interrupted one is: it goes on from its parent."""
    linked = _linked(captures)
    names = {folder.name for folder in given}
    needed = {one.capture_id for one in linked if one.folder.name in names}
    here = {one.capture_id for one in linked}
    # where the chain is broken already, the lines say which captures have the content
    holders = {
        one.capture_id: _holders(one.folder)
        for one in linked
        if one.incremental and one.parent not in here
    }
    found: dict[str, Path] = {}
    grown = True
    while grown:
        grown = False
        for one in linked:
            if not one.incremental or one.capture_id in needed:
                continue
            if one.parent in needed or needed & holders.get(one.capture_id, set()):
                needed.add(one.capture_id)
                found[one.folder.name] = one.folder
                grown = True
    return [found[name] for name in sorted(found, reverse=True)]


def needed_by(captures: Path, kept: Collection[Path]) -> set[str]:
    """The ids of the captures that the ``kept`` ones, and the interrupted ones, cannot be read as
    a whole without: what :func:`dependents_of` asks, from the other side."""
    linked = _linked(captures)
    names = {folder.name for folder in kept}
    by_id: dict[str, list[Linked]] = {}
    for one in linked:
        by_id.setdefault(one.capture_id, []).append(one)
    waiting = [
        one for one in linked if one.folder.name in names or one.folder.name.endswith(UNFINISHED)
    ]
    needed: set[str] = set()
    while waiting:
        one = waiting.pop()
        if not one.incremental:
            continue
        assert one.parent is not None
        for wanted in {one.parent} if one.parent in by_id else _holders(one.folder):
            if wanted in by_id and wanted not in needed:
                needed.add(wanted)
                waiting += by_id[wanted]
    return needed


def _linked(captures: Path) -> list[Linked]:
    """The captures of a folder, finished and interrupted, the oldest first."""
    linked = []
    for folder in sorted(captures.iterdir()) if captures.is_dir() else ():
        if folder.is_dir() and not folder.name.endswith(".abandoned"):
            try:
                linked.append(Linked.read(folder))
            except (OSError, ValueError):
                continue  # what it stands on is not known, and it cannot be read anyway
    return linked


def _holders(capture: Path) -> set[str]:
    """The captures that have what did not change by this one."""
    from .webchain import holders  # which needs this module

    path = capture / "data" / CHECKED
    try:
        lines = read_checked(path) if path.exists() else ()
        # the pictures and styles of a site are no objects: only its index names them
        return {line.capture for line in lines if line.capture is not None} | holders(capture)
    except (OSError, *DAMAGED):
        return set()


# --- a new capture ----------------------------------------------------------------------


@dataclass(frozen=True)
class Base:
    """What a new capture may go on from."""

    chain: tuple[Linked, ...] = ()
    """The captures that have what will not be saved again, the newest first; empty: the
    capture has to be a full one."""
    reason: str | None = None
    """Why it has to be full."""
    first: bool = False
    """There is no capture before it at all."""


def base_of(captures: Path, view: tuple[str, str, str], damaged: Collection[str] = ()) -> Base:
    """The captures that the next one of a project can go on from. ``view`` is who looks at the
    source and how (:func:`~maruvan_core.history.view_of`): another strategy, address or login
    may have seen something else. ``damaged`` has the ids of captures that an integrity check
    found to be damaged."""
    made = capture_dirs(captures.parent)
    if not made:
        return Base(first=True)
    last = made[-1]
    try:
        before = view_of(last)
    except (OSError, ValueError) as exc:
        return Base(reason=f"the last capture {last.name} cannot be read: {exc}")
    for name, old, new in zip(("strategy", "login", "address"), before, view, strict=True):
        if old != new:
            return Base(reason=f"the last capture was made with another {name} ({old or 'none'})")
    return whole_chain(last, damaged)


def whole_chain(last: Path, damaged: Collection[str] = ()) -> Base:
    """The chain of the capture ``last``, if it has everything that it stands on."""
    chain = chain_of(last)
    if chain.missing is not None:
        return Base(
            reason=f"the capture {chain.missing}, which the last ones go on from, is not here"
        )
    for one in chain.members:
        if one.capture_id in damaged:
            return Base(reason=f"the capture {one.capture_id} is damaged: `maruvan verify` tells")
    return Base(chain.members)


def parent_folder(captures: Path, capture_id: str) -> Path | None:
    """The finished capture with this id in the folder of a project."""
    return _by_id(captures).get(capture_id)


def saved_versions(
    chain: Sequence[Linked], kinds: Collection[str]
) -> Iterator[tuple[Linked, dict[str, Any], bool]]:
    """Every entity of these kinds in the captures of a chain, the newest capture first, and
    whether its content is really there and is what the source had."""
    for one in chain:
        if has_entities(one.folder):
            root = one.folder.resolve()
            for entity in iter_entities(one.folder):
                if entity.get("kind") in kinds:
                    yield one, entity, _is_whole(root, entity)


def _is_whole(root: Path, entity: dict[str, Any]) -> bool:
    place, file = place_of(entity), entity.get("file") or {}
    if (
        place is None
        or not place.sha256
        or not is_there(root, place)
        or file.get("checksum_match") is False
        or (entity.get("extra") or {}).get("truncated")
    ):
        return False
    return place.record is not None or (root / place.path).stat().st_size == file.get("size")


# --- a capture as a whole ---------------------------------------------------------------


def is_incremental(manifest: Mapping[str, Any]) -> bool:
    return manifest.get("mode") == INCREMENTAL and bool(manifest.get("parent_capture_id"))


def unchanged_kinds(manifest: Mapping[str, Any]) -> dict[str, int]:
    """How many objects of each kind an incremental capture found to be the same."""
    counts = (manifest.get("stats") or {}).get("unchanged")
    if not is_incremental(manifest) or not isinstance(counts, dict):
        return {}
    return {
        str(kind): count for kind, count in counts.items() if isinstance(count, int) and count > 0
    }


def held_by(capture: Path, kind: str, native_id: str) -> str | None:
    """The id of the capture that has the content of an object that did not change by this
    one."""
    path = capture / "data" / CHECKED
    if not is_incremental(_manifest(capture)) or not path.exists():
        return None
    wanted = _key(native_id)
    for line in read_checked(path):
        if line.capture is not None and line.kind == kind and _key(line.native_id) == wanted:
            return line.capture
    return None


def absent_id(capture: Path, kind: str, native_id: str) -> str:
    """The id of what stands for an object whose capture is not here (:func:`whole_entities`)."""
    return entity_id(str(_manifest(capture).get("capture_id")), kind, _key(native_id))


def chain_warning(capture: Path) -> str | None:
    """What somebody has to know who takes a capture out of the storage (FR-VER-08)."""
    manifest = _manifest(capture)
    if not is_incremental(manifest):
        return None
    chain = chain_of(capture)
    others = [one.capture_id for one in chain.members[1:]]
    if chain.missing is not None:
        others.append(f"{chain.missing}, which is not here")
    where = f"is in {' and '.join(others)}"
    return (
        "this capture is incremental (FR-VER-08) and has only what is new or changed since the "
        f"one before; the rest {where}"
    )


def _manifest(capture: Path) -> dict[str, Any]:
    found: dict[str, Any] = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
    return found


def whole_entities(capture: Path) -> Iterator[dict[str, Any]]:
    """What the source had at the time of a capture: its own entities, and for everything that
    did not change the entity of the capture that has it, marked with :data:`HELD`. When that
    capture is not there, an entity without a file stands for it, made from the line.

    The dates are those that the source gave now, and so is the author where the line names one.
    What an entity names by an id, such as its folder, its author or its picture, is the entity
    that this capture shows, whichever capture has that one."""
    path = capture / "data" / CHECKED
    manifest = _manifest(capture)
    if not is_incremental(manifest) or not path.exists():
        yield from _own(capture)
        return
    # on the disk when it grows: a storage may have a million files
    db = sqlite3.connect("")
    try:
        db.execute(
            "CREATE TABLE same (kind TEXT, native_id TEXT, holder TEXT, line TEXT, found INTEGER "
            "DEFAULT 0, PRIMARY KEY (kind, native_id)) WITHOUT ROWID"
        )
        # the ids of what others name: everything but files, and the files that lines name
        db.execute(
            "CREATE TABLE shown (kind TEXT, native_id TEXT, id TEXT, PRIMARY KEY (kind, native_id))"
            " WITHOUT ROWID"
        )
        for line in read_checked(path):
            if line.capture is None:
                continue
            db.execute(
                "INSERT OR IGNORE INTO same (kind, native_id, holder, line) VALUES (?, ?, ?, ?)",
                (line.kind, _key(line.native_id), line.capture, json.dumps(dict(line.about))),
            )
            if line.parent is not None:
                kind, native_id = line.parent
                db.execute(
                    "INSERT OR IGNORE INTO shown (kind, native_id) VALUES (?, ?)",
                    (kind, _key(native_id)),
                )
        folders = _by_id(capture.parent)
        capture_id = str(manifest.get("capture_id"))
        named = _find_named(db, capture, capture_id, folders)
        for entity in _own(capture):
            _show(db, entity)
            yield _renamed(entity, named)
        yield from _held(db, folders, named)
        yield from _absent(db, capture_id)
    finally:
        db.close()


def _own(capture: Path) -> Iterator[dict[str, Any]]:
    for entity in iter_entities(capture) if has_entities(capture) else ():
        entity.pop(HELD, None)  # it would name a folder of this computer
        yield entity


def _show(db: sqlite3.Connection, entity: Mapping[str, Any]) -> None:
    """Note the id of an entity, the first one that shows an object. A file is noted only when a
    line named it: nothing else names files, and there may be a million of them."""
    row = entity.get("id"), entity.get("kind"), _key(entity.get("native_id"))
    if row[1] != "file":
        db.execute(
            "INSERT INTO shown (id, kind, native_id) VALUES (?, ?, ?) "
            "ON CONFLICT DO UPDATE SET id = excluded.id WHERE id IS NULL",
            row,
        )
    else:
        db.execute(
            "UPDATE shown SET id = ? WHERE kind = ? AND native_id = ? AND id IS NULL",
            row,
        )


def _find_named(
    db: sqlite3.Connection, capture: Path, capture_id: str, folders: Mapping[str, Path]
) -> dict[str, str]:
    """The ids by which entities name others that are shown under another id here, with that one.

    An entity of this capture names what did not change by the id that it would have here. An
    entity of an earlier capture names what that one had, or would have had, and it may have
    changed since."""
    others = "SELECT kind, native_id, holder FROM same WHERE kind != 'file'"
    if db.execute(f"{others} LIMIT 1").fetchone() is None:
        return {}  # nothing that others name is unchanged
    db.execute("CREATE TABLE named (id TEXT PRIMARY KEY, capture TEXT) WITHOUT ROWID")
    db.execute(
        "CREATE TABLE replaced (id TEXT PRIMARY KEY, kind TEXT, native_id TEXT) WITHOUT ROWID"
    )

    def note(entity: Mapping[str, Any], holder: str) -> None:
        _show(db, entity)
        db.executemany(
            "INSERT OR IGNORE INTO named VALUES (?, ?)",
            ((one, holder) for one in _references(entity)),
        )

    for entity in _own(capture):
        note(entity, capture_id)
    holders = [row[0] for row in db.execute(f"SELECT DISTINCT holder FROM ({others})").fetchall()]
    for holder in holders:
        try:
            for entity in _own(folders[holder]) if holder in folders else ():
                key = entity.get("kind"), _key(entity.get("native_id"))
                row = db.execute(
                    "SELECT holder FROM same WHERE kind = ? AND native_id = ?", key
                ).fetchone()
                if row == (holder,):
                    note(entity, holder)
                elif key[0] != "file":
                    db.execute(
                        "INSERT OR IGNORE INTO replaced VALUES (?, ?, ?)", (entity.get("id"), *key)
                    )
        except (*DAMAGED, OSError):
            continue  # what could not be read is named as absent
    missing = (
        "SELECT kind, native_id FROM same s WHERE kind != 'file' AND NOT EXISTS (SELECT 1 "
        "FROM shown w WHERE w.kind = s.kind AND w.native_id = s.native_id AND w.id IS NOT NULL)"
    )
    for kind, native_id in db.execute(missing).fetchall():
        stand = entity_id(capture_id, kind, native_id)
        _show(db, {"id": stand, "kind": kind, "native_id": native_id})
    db.execute("CREATE INDEX shown_id ON shown (id)")
    db.execute("DELETE FROM named WHERE EXISTS (SELECT 1 FROM shown s WHERE s.id = named.id)")
    found: dict[str, str] = dict(
        db.execute(
            "SELECT n.id, s.id FROM named n JOIN replaced r ON r.id = n.id "
            "JOIN shown s ON s.kind = r.kind AND s.native_id = r.native_id WHERE s.id IS NOT NULL"
        )
    )
    db.execute("DELETE FROM named WHERE id IN (SELECT id FROM replaced)")
    # the others have no entity in the capture that names them: they did not change by that one
    for holder in [row[0] for row in db.execute("SELECT DISTINCT capture FROM named").fetchall()]:
        folder = capture if holder == capture_id else folders[holder]
        if not is_incremental(_manifest(folder)):
            continue
        wanted = {row[0] for row in db.execute("SELECT id FROM named WHERE capture = ?", (holder,))}
        for kind, native_id, shown in db.execute(
            "SELECT kind, native_id, id FROM shown WHERE kind != 'file' AND id IS NOT NULL"
        ):
            if (stand := entity_id(holder, kind, native_id)) in wanted:
                found[stand] = shown
                wanted.remove(stand)
                if not wanted:
                    break
    return found


_LINKS = ("parent_id", "thread_id", "reply_to_id")
"""The fields of an entity that name another one by its id, besides the author and the
attachments."""


def _references(entity: Mapping[str, Any]) -> Iterator[str]:
    """The ids of the entities that an entity names."""
    named = [entity.get(name) for name in _LINKS]
    named += [one.get("entity_id") for one in _mappings(entity.get("author"))]
    named += [one.get("entity_id") for one in _mappings(entity.get("attachments"))]
    yield from (one for one in named if isinstance(one, str))


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    values = value if isinstance(value, list) else [value]
    return [one for one in values if isinstance(one, Mapping)]


def _renamed(entity: dict[str, Any], named: Mapping[str, str]) -> dict[str, Any]:
    """An entity with the ids by which this capture shows what it names."""
    if not any(one in named for one in _references(entity)):
        return entity

    def rename(one: Any) -> Any:
        if not isinstance(one, Mapping) or one.get("entity_id") not in named:
            return one
        return {**one, "entity_id": named[str(one["entity_id"])]}

    links = {name: named[entity[name]] for name in _LINKS if entity.get(name) in named}
    made = {**entity, **links}
    if isinstance(entity.get("author"), Mapping):
        made["author"] = rename(entity["author"])
    if isinstance(entity.get("attachments"), list):
        made["attachments"] = [rename(one) for one in entity["attachments"]]
    return made


def _held(
    db: sqlite3.Connection, folders: Mapping[str, Path], named: Mapping[str, str]
) -> Iterator[dict[str, Any]]:
    holders = [holder for (holder,) in db.execute("SELECT DISTINCT holder FROM same").fetchall()]
    for holder in holders:
        folder = folders.get(holder)
        if folder is None:
            continue
        try:
            for entity in _own(folder):
                key = (entity.get("kind"), _key(entity.get("native_id")), holder)
                row = db.execute(
                    "SELECT line FROM same WHERE kind = ? AND native_id = ? AND holder = ? "
                    "AND NOT found",
                    key,
                ).fetchone()
                if row is None:
                    continue
                db.execute("UPDATE same SET found = 1 WHERE kind = ? AND native_id = ?", key[:2])
                line = json.loads(row[0])
                yield {
                    **_renamed(entity, named),
                    "parent_id": _shown_id(db, line.get("parent")),
                    **{name: line[name] for name in ("created_at", "edited_at") if line.get(name)},
                    **_author(db, line),
                    HELD: {"capture_id": holder, "folder": str(folder)},
                }
        except (*DAMAGED, OSError):
            continue  # what could not be read is named as absent


def _absent(db: sqlite3.Connection, capture_id: str) -> Iterator[dict[str, Any]]:
    for kind, native_id, holder, text in db.execute(
        "SELECT kind, native_id, holder, line FROM same WHERE NOT found"
    ):
        line = json.loads(text)
        size, parent = line.get("size"), _shown_id(db, line.get("parent"))
        if parent is None and isinstance(of := line.get("parent"), dict):
            # another form of a document that is not here either
            key = str(of.get("kind")), _key(of.get("native_id"))
            if db.execute("SELECT 1 FROM same WHERE kind = ? AND native_id = ?", key).fetchone():
                parent = entity_id(capture_id, *key)
        yield {
            "id": entity_id(capture_id, kind, native_id),
            "kind": kind,
            "native_id": native_id,
            "url": line.get("url"),
            "title": line.get("title"),
            "parent_id": parent,
            **_author(db, line),
            "created_at": line.get("created_at"),
            "edited_at": line.get("edited_at"),
            "file": None,
            "extra": {"listed_size": size} if isinstance(size, int) else {},
            HELD: {"capture_id": holder, "folder": None},
        }


def _author(db: sqlite3.Connection, line: Mapping[str, Any]) -> dict[str, Any]:
    """The author that a line names: somebody who is called otherwise now, or is not there."""
    author = line.get("author")
    if not isinstance(author, Mapping):
        return {}
    native_id = author.get("native_id")
    found = _shown_id(db, {"kind": "account", "native_id": native_id})
    return {
        "author": {"native_id": native_id, "name": author.get("name"), "entity_id": found},
    }


def _shown_id(db: sqlite3.Connection, named: Any) -> str | None:
    """The id under which this capture shows an object that a line names."""
    if not isinstance(named, Mapping):
        return None
    row = db.execute(
        "SELECT id FROM shown WHERE kind = ? AND native_id = ?",
        (named.get("kind"), _key(named.get("native_id"))),
    ).fetchone()
    return row[0] if row is not None else None


def _key(native_id: object) -> str:
    """The same for an entity and for a line about it."""
    return masked_id(str(native_id)).encode("utf-8", "replace").decode("utf-8")


def named(folders: Iterable[Path]) -> str:
    """Captures by their ids, for a message."""
    ids = []
    for folder in folders:
        found = CAPTURE_ID.search(folder.name.removesuffix(".partial"))
        ids.append(found[1] if found is not None else folder.name)
    return ", ".join(ids)


__all__ = [
    "FULL",
    "HELD",
    "INCREMENTAL",
    "MODES",
    "Base",
    "Chain",
    "Linked",
    "absent_id",
    "base_of",
    "chain_of",
    "chain_warning",
    "dependents_of",
    "held_by",
    "is_incremental",
    "named",
    "parent_folder",
    "saved_versions",
    "unchanged_kinds",
    "whole_chain",
    "whole_entities",
]
