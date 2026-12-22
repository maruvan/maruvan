"""Annotations in the catalog: a person's words about a project, a capture or an entity
(FR-STO-15).

A finished capture is never written to (FR-STO-05), so annotations live beside it, in the
table ``annotations``. They are the only data of the user that the folders do not hold:
``maruvan reindex`` leaves them alone, the daily backup covers them (NFR-REL-02), and they
stay when their target goes to the trash or is deleted.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import delete, insert, select, update

from ..errors import UsageError
from ..ids import new_id
from .db import Catalog, CatalogUnavailable, utc_now
from .schema import annotations_table, captures, projects

FILTERS = ("project_id", "capture_id", "target_id")
"""Columns that :func:`list_annotations` finds the annotations of a target by."""


@dataclass(frozen=True)
class AnnotationTarget:
    """What an annotation is about, with enough of it to be told without the archive."""

    kind: str
    """``project``, ``capture`` or ``entity``."""
    id: str
    project_id: str
    capture_id: str | None = None
    title: str | None = None
    url: str | None = None
    native_id: str | None = None


def add_annotation(
    catalog: Catalog,
    target: AnnotationTarget,
    text: str,
    *,
    tags: Sequence[str] = (),
    author: str | None = None,
) -> dict[str, Any]:
    """Write an annotation; the new one as :func:`list_annotations` gives it."""
    values = {f"target_{k}" if k in ("kind", "id") else k: v for k, v in asdict(target).items()}
    values.update(
        id=new_id("ann"),
        text=_text(text),
        tags_json=_tags(tags) or None,
        author=(author or "").strip() or None,
        created_at=utc_now(),
    )
    _check_kept(catalog)
    with catalog.write() as conn:
        conn.execute(insert(annotations_table).values(**values))
    return get_annotation(catalog, str(values["id"]))


def change_annotation(
    catalog: Catalog,
    annotation_id: str,
    *,
    text: str | None = None,
    tags: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Replace the text, the tags or both; ``None`` leaves them as they are."""
    values: dict[str, Any] = {"updated_at": utc_now()}
    if text is not None:
        values["text"] = _text(text)
    if tags is not None:
        values["tags_json"] = _tags(tags) or None
    _check_kept(catalog)
    with catalog.write() as conn:
        conn.execute(
            update(annotations_table)
            .where(annotations_table.c.id == annotation_id)
            .values(**values)
        )
    return get_annotation(catalog, annotation_id)


def delete_annotations(catalog: Catalog, ids: Sequence[str]) -> None:
    _check_kept(catalog)
    with catalog.write() as conn:
        for annotation_id in ids:
            conn.execute(delete(annotations_table).where(annotations_table.c.id == annotation_id))


def get_annotation(catalog: Catalog, annotation_id: str) -> dict[str, Any]:
    found = _select(catalog, annotations_table.c.id == annotation_id)
    if not found:
        raise UsageError(f"annotation {annotation_id!r} not found (see `maruvan annotations list`)")
    return found[0]


def list_annotations(
    catalog: Catalog, target: tuple[str, str] | None = None, *, tag: str | None = None
) -> list[dict[str, Any]]:
    """Annotations, the oldest first: all of them, or those of ``target``, a column of
    :data:`FILTERS` and an id. ``in_storage`` is false when the target is in the trash or
    was deleted."""
    conditions = []
    if target is not None:
        column, value = target
        assert column in FILTERS
        conditions.append(annotations_table.c[column] == value)
    found = _select(catalog, *conditions)
    return [item for item in found if tag is None or tag in item["tags"]]


def _select(catalog: Catalog, *conditions: Any) -> list[dict[str, Any]]:
    table = annotations_table
    with catalog.read() as conn:
        rows = conn.execute(
            select(
                table,
                projects.c.name.label("project_name"),
                captures.c.id.label("found_capture"),
            )
            .outerjoin(projects, projects.c.id == table.c.project_id)
            .outerjoin(captures, captures.c.id == table.c.capture_id)
            .where(*conditions)
            .order_by(table.c.created_at, table.c.id)
        ).all()
    return [
        {
            "id": row.id,
            "target": {
                "kind": row.target_kind,
                "id": row.target_id,
                "project_id": row.project_id,
                "project_name": row.project_name,
                "capture_id": row.capture_id,
                "title": row.title,
                "url": row.url,
                "native_id": row.native_id,
            },
            "text": row.text,
            "tags": row.tags_json or [],
            "author": row.author,
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at) if row.updated_at else None,
            "in_storage": row.project_name is not None
            and (row.capture_id is None or row.found_capture is not None),
        }
        for row in rows
    ]


def _check_kept(catalog: Catalog) -> None:
    if catalog.in_cache:
        raise CatalogUnavailable(
            "the storage cannot be written, and its catalog is in the cache of this computer, "
            "which may be cleared at any time: annotations are not written there"
        )


def _text(text: str) -> str:
    text = text.strip()
    if not text:
        raise UsageError("the text of an annotation is empty")
    return text


def _tags(tags: Sequence[str]) -> list[str]:
    cleaned = [tag.strip() for tag in tags]
    if not all(cleaned):
        raise UsageError("a tag of an annotation is empty")
    return list(dict.fromkeys(cleaned))


def _iso(value: Any) -> str:
    return str(value.isoformat().replace("+00:00", "Z"))
