"""Annotations of projects, captures and entities (FR-STO-15): finding what a reference
means, and the export to a file of their own.

The table is in ``catalog/annotations.py``. An annotation never goes into a package: a
finished capture does not change (FR-STO-05), and its checksums would no longer match. The
export is a JSON file of the schema ``annotations`` that can be read without the archive.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import __version__
from .catalog import AnnotationTarget, Catalog, known_project
from .catalog.db import utc_now
from .errors import UsageError
from .export import MANIFEST, _atomic, find_capture, find_project, find_project_by_id
from .search import find_entity
from .storage import Storage, read_id

FORMAT = "1.0"
_COLUMNS = {"prj_": "project_id", "cap_": "capture_id", "ent_": "target_id"}


def find_target(
    storage: Storage,
    catalog: Catalog,
    ref: str,
    *,
    capture: str | None = None,
    collection: str | None = None,
) -> AnnotationTarget:
    """What ``ref`` names: a project by name or id, a capture by id or folder, or an entity
    by id, read from ``capture`` or from the latest capture that holds it."""
    if capture is not None and not ref.startswith("ent_"):
        raise UsageError("--capture tells which capture an entity (ent_...) is read from")
    if ref.startswith("ent_"):
        path, entity = find_entity(storage, ref, capture=capture, collection=collection)
        project, capture_id = _capture_of(storage, catalog, path)
        return AnnotationTarget(
            "entity",
            ref,
            project["id"],
            capture_id,
            title=_string(entity.get("title")),
            url=_string(entity.get("url")),
            native_id=_string(entity.get("native_id")),
        )
    if _is_capture(ref):
        path = find_capture(storage, ref, collection)
        project, capture_id = _capture_of(storage, catalog, path)
        return AnnotationTarget("capture", capture_id, project["id"], capture_id, **_about(project))
    project_dir = _project_dir(storage, ref, collection)
    project = known_project(catalog, storage.root, project_dir)
    return AnnotationTarget("project", project["id"], project["id"], **_about(project))


def target_filter(storage: Storage, ref: str, collection: str | None = None) -> tuple[str, str]:
    """The column and id that :func:`~.catalog.list_annotations` takes for ``ref``. An id is
    not looked up, so the annotations of a deleted capture are still found."""
    column = _COLUMNS.get(ref[:4])
    if column is not None:
        return column, ref
    if _is_capture(ref):
        return "capture_id", _capture_id(find_capture(storage, ref, collection))
    text = (_project_dir(storage, ref, collection) / "project.yaml").read_text(encoding="utf-8")
    project_id = read_id(text)
    if project_id is None:
        raise UsageError(f"project {ref!r} has no id: it was not registered by maruvan run")
    return "project_id", project_id


def annotations_document(items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """The exported file: the schema ``annotations``."""
    return {
        "maruvan_annotations": FORMAT,
        "exported_at": utc_now().isoformat().replace("+00:00", "Z"),
        "software": f"Maruvan/{__version__}",
        "annotations": [
            {key: value for key, value in item.items() if key != "in_storage"} for item in items
        ],
    }


def export_annotations(items: Sequence[dict[str, Any]], output: Path) -> Path:
    if any((folder / MANIFEST).is_file() for folder in output.resolve().parents):
        # a finalized package is never changed (FR-STO-05)
        raise UsageError(f"{output} is inside a capture: choose an output outside it")
    text = json.dumps(annotations_document(items), ensure_ascii=False, indent=2) + "\n"
    with _atomic(output) as tmp:
        tmp.write_text(text, encoding="utf-8")
    return output


# --- internals ----------------------------------------------------------------------------


def _is_capture(ref: str) -> bool:
    return ref.startswith("cap_") or (Path(ref) / MANIFEST).is_file()


def _project_dir(storage: Storage, ref: str, collection: str | None) -> Path:
    if not ref.startswith("prj_"):
        return find_project(storage, ref, collection)
    found = find_project_by_id(storage, ref)
    if found is None:
        raise UsageError(f"project {ref} not found in {storage.root}")
    return found


def _capture_of(storage: Storage, catalog: Catalog, path: Path) -> tuple[dict[str, Any], str]:
    """The project row and the id of a capture, which has to be in the storage."""
    path = path.resolve()
    if not path.is_relative_to((storage.root / "collections").resolve()):
        raise UsageError(f"{path} is not a capture of the storage {storage.root}")
    capture_id = _capture_id(path)
    return known_project(catalog, storage.root, path.parent.parent, capture_id), capture_id


def _capture_id(path: Path) -> str:
    try:
        return str(json.loads((path / MANIFEST).read_text(encoding="utf-8"))["capture_id"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise UsageError(f"cannot read {path / MANIFEST}: {exc}") from None


def _about(project: dict[str, Any]) -> dict[str, str | None]:
    return {
        "title": project["title"],
        "url": project["canonical_url"] or project["input_url"],
    }


def _string(value: Any) -> str | None:
    return str(value) if value else None
