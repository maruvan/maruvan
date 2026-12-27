"""What the tests of incremental captures look at in a chain (FR-VER-02, FR-VER-08, AC-25)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from folders_fixture import Source
from maruvan_core.chain import HELD, whole_entities
from maruvan_core.checked import CHECKED, read_checked
from maruvan_core.export import iter_entities
from maruvan_core.recorded import Contents, place_of


def source_id(capture: Path) -> str:
    return str(json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))["capture_id"])


def saved(source: Source) -> set[str]:
    """The files that the last capture downloaded."""
    return {
        source.names[entity["kind"], entity["native_id"]]
        for entity in iter_entities(source.capture_dir)
        if entity["kind"] == "file" and entity.get("file")
    }


def same(source: Source) -> dict[str, str]:
    """What the last capture found to be the same, and the captures that have it."""
    path = source.capture_dir / "data" / CHECKED
    return {
        source.names[line.kind, line.native_id]: line.capture
        for line in (read_checked(path) if path.exists() else ())
        if line.capture is not None
    }


def whole(capture: Path) -> dict[tuple[str, str], Any]:
    """What a capture shows, with the bytes of every file."""
    entities = list(whole_entities(capture))
    names = {entity["id"]: entity["native_id"] for entity in entities}
    assert len(names) == len(entities)
    found = {}
    with Contents() as contents:
        for entity in entities:
            held = entity.get(HELD) or {"folder": capture}
            content, place = None, place_of(entity)
            if place is not None and held["folder"] is not None:
                root = Path(held["folder"]).resolve()
                with contents.open(root, place) as stream:
                    content = stream.read()
            fields = ("title", "url", "created_at", "edited_at", "content_hash")
            about = [entity.get(name) for name in fields] if entity["kind"] == "file" else []
            parent = names[entity["parent_id"]] if entity.get("parent_id") else None
            found[entity["kind"], entity["native_id"]] = (*about, parent, content)
    return found


def plain(document: Any) -> Any:
    """A document of the commands without what is different in every storage: ids and times."""
    if isinstance(document, dict):
        left = {"capture_id", "entity_id", "path", "project", "at", "from", "to", "next_cursor"}
        return {
            name: plain(value)
            for name, value in document.items()
            if name not in left and not name.endswith("_at")
        }
    return [plain(one) for one in document] if isinstance(document, list) else document


def captures(project_dir: Path) -> list[Path]:
    return sorted(path for path in (project_dir / "captures").iterdir() if path.is_dir())


def warnings(source: Source) -> list[str]:
    """Collects the warnings of the runs that follow."""
    found: list[str] = []

    def keep(event: dict[str, Any]) -> None:
        if event["event"] == "warning":
            found.append(str(event.get("message")))

    source.sink = keep
    return found
