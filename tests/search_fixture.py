"""Captures with normalized entities for the search tests (FR-SRCH-01, ADR-0030).

Only what the search reads: ``maruvan.json`` and ``data/normalized/entities.jsonl.gz``
under ``collections/<collection>/projects/<name>/captures/``.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

from maruvan_core.ids import new_ulid

PROJECT_ID = "prj_01JDW8Z3K4Q9M2V7N5T6R1Y0XB"


def entity(
    native_id: str,
    text: str | None = None,
    *,
    title: str | None = None,
    kind: str = "post",
    author: str | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """An entity of the schema entity-1.0; its id and capture ids are set by ``capture``."""
    body = json.dumps([title, text, author], ensure_ascii=False)
    return {
        "kind": kind,
        "platform": "telegram",
        "native_id": native_id,
        "url": f"https://t.me/example/{native_id}",
        "author": {"native_id": None, "name": author, "entity_id": None} if author else None,
        "created_at": "2026-01-02T03:04:05Z",
        "title": title,
        "text": text,
        "content_html": f"<p>{text}</p>" if text else None,
        "raw_ref": {"capture_id": "", "artifact": "data/raw/x.json", "locator": native_id},
        "content_hash": hashlib.sha256(body.encode()).hexdigest(),
        **fields,
    }


def capture(
    storage: Path,
    project: str,
    entities: list[dict[str, Any]],
    *,
    collection: str = "default",
    started: str = "2026-01-02T03:04:05Z",
) -> Path:
    """A finished capture of ``project`` with these entities; returns its folder."""
    capture_id = f"cap_{new_ulid()}"
    stamp = started.replace("-", "").replace(":", "")
    folder = storage / "collections" / collection / "projects" / project / "captures"
    path = folder / f"{stamp}-{capture_id}"
    (path / "data" / "normalized").mkdir(parents=True)
    project_file = folder.parent / "project.yaml"
    if not project_file.exists():
        project_file.write_text(
            f'maruvan: "1.0"\nkind: project\nid: {PROJECT_ID}\nname: {project}\n'
            f"title: {project}\ntarget:\n  url: https://t.me/example\n"
            "strategy:\n  id: telegram.channel.preview\n",
            encoding="utf-8",
        )
    lines = []
    for item in entities:
        full = {
            "id": f"ent_{new_ulid()}",
            "project_id": PROJECT_ID,
            "first_seen_capture_id": capture_id,
            "last_seen_capture_id": capture_id,
            **item,
        }
        full["raw_ref"] = {**full["raw_ref"], "capture_id": capture_id}
        lines.append(json.dumps(full, ensure_ascii=False))
    with gzip.open(path / "data/normalized/entities.jsonl.gz", "wt", encoding="utf-8") as fh:
        fh.write("".join(f"{line}\n" for line in lines))
    manifest = {
        "maruvan_manifest_version": "1.0",
        "capture_id": capture_id,
        "project": {"id": PROJECT_ID, "name": project, "title": project, "file_sha256": "0" * 64},
        "strategy": {"id": "telegram.channel.preview"},
        "started_at": started,
        "finished_at": started,
        "status": "complete",
        "artifacts": [],
        "stats": {"entities": {"post": len(entities)}},
    }
    (path / "maruvan.json").write_text(json.dumps(manifest), encoding="utf-8")
    return path


def entity_ids(path: Path) -> dict[str, str]:
    """``native_id`` to ``id`` of the entities of a capture."""
    with gzip.open(path / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        return {item["native_id"]: item["id"] for item in map(json.loads, fh)}
