"""A project with captures of a source that changes, for the tests of the history (ADR-0049).

Only what the history reads: ``project.yaml``, the manifest, ``entities.jsonl.gz`` and
``checked.jsonl.gz`` under ``collections/default/projects/<name>/captures/``."""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from maruvan_core.history import History, open_history
from maruvan_core.ids import new_ulid

START = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
SITE = "https://example.org/"


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def page(native_id: str, text: str = "text", *, noise: str = "", **fields: Any) -> dict[str, Any]:
    """A page of a site. ``noise`` is what changes in its HTML and no reader sees."""
    title = fields.pop("title", native_id)
    return {
        "kind": fields.pop("kind", "page"),
        "native_id": native_id,
        "title": title,
        "text": text,
        "content_hash": f"sha256:{sha256(f'{title} {text} {noise}')}",
        **fields,
    }


def file(native_id: str, content: str | None = "content", **fields: Any) -> dict[str, Any]:
    """A file; without ``content`` the source only named it, as ``listed`` says."""
    listed = fields.pop("listed", "")
    digest = sha256(content if content is not None else f"listed {listed}")
    saved = {"path": f"data/files/{native_id}", "size": 1, "sha256": digest}
    return {
        "kind": fields.pop("kind", "file"),
        "native_id": native_id,
        "title": fields.pop("title", native_id.rsplit("/", 1)[-1]),
        "file": saved if content is not None else None,
        "content_hash": f"sha256:{digest}",
        "extra": {} if content is not None else {"not_saved": "max_file_bytes"},
        **fields,
    }


def folder(native_id: str, **fields: Any) -> dict[str, Any]:
    return page(native_id, "", kind="folder", **fields)


def line(
    kind: str,
    native_id: str,
    state: str,
    reason: str | None = None,
    parent: str | None = None,
    parent_kind: str = "folder",
    capture: str | None = None,
) -> dict[str, Any]:
    """``capture`` goes with the state ``same``: the one that has the content."""
    return (
        {"kind": kind, "native_id": native_id, "state": state}
        | ({"capture": capture} if capture else {})
        | ({"reason": reason} if reason else {})
        | ({"parent": {"kind": parent_kind, "native_id": parent}} if parent else {})
    )


def listing(
    *kinds: str,
    of: str | None = None,
    without: Iterable[str] = (),
    only: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    area: dict[str, Any] = {"kinds": list(kinds), "by": "listing"}
    area |= ({"of": of} if of else {}) | ({"except": list(without)} if without else {})
    return area | ({"only": only} if only is not None else {})


def span(first: int, last: int, of: str = "channel", kind: str = "message") -> dict[str, Any]:
    return {"kinds": [kind], "by": "range", "of": of, "from": first, "to": last}


class Past:
    """The captures of one project, each an hour after the one before."""

    def __init__(self, storage: Path, name: str = "example") -> None:
        self.storage = storage
        self.directory = storage / "collections/default/projects" / name
        self.project_id = f"prj_{new_ulid()}"
        self.captures = self.directory / "captures"
        self.captures.mkdir(parents=True)
        self._write_project(self.directory, [])
        self.count = 0

    def _write_project(self, directory: Path, credentials: list[str]) -> None:
        text = f'maruvan: "1.0"\nkind: project\nid: {self.project_id}\nname: example\n'
        text += f"title: Example\ntarget:\n  url: {SITE}\n"
        text += "".join(["credentials:\n", *(f"  - {ref}\n" for ref in credentials)])
        (directory / "project.yaml").write_text(
            text if credentials else text.removesuffix("credentials:\n"), encoding="utf-8"
        )

    def capture(
        self,
        entities: Iterable[dict[str, Any]] = (),
        lines: Iterable[dict[str, Any]] = (),
        areas: list[dict[str, Any]] | None = None,
        *,
        strategy: str = "web.site.http",
        credentials: list[str] | None = None,
        url: str = SITE,
        maruvan: str = "0.5.0",
        hour: int | None = None,
    ) -> str:
        """Add a finished capture and return its id. ``parent`` and ``attachments`` of an entity
        name others by ``native_id``. ``areas`` is ``coverage.checked``; None for a capture that
        does not say what it checked, such as those of Maruvan 0.4."""
        self.count += 1
        started = START + dt.timedelta(hours=self.count if hour is None else hour)
        capture_id = f"cap_{new_ulid()}"
        path = self.captures / f"{started:%Y%m%dT%H%M%SZ}-{capture_id}"
        normalized = path / "data/normalized"
        normalized.mkdir(parents=True)
        self._write_project(path, credentials or [])
        rows = [{"id": f"ent_{new_ulid()}", **one} for one in entities]
        ids = {row["native_id"]: row["id"] for row in rows}
        for row in rows:
            row["parent_id"] = ids.get(row.pop("parent", None))
            row["attachments"] = [
                {"entity_id": ids[one]} for one in row.pop("attachments", ()) if one in ids
            ]
        names = [
            name
            for name, items in (("entities", rows), ("checked", list(lines)))
            if items and self._write(normalized / f"{name}.jsonl.gz", items)
        ]
        manifest = {
            "maruvan_manifest_version": "1.1" if areas is None else "1.2",
            "capture_id": capture_id,
            "project": {"id": self.project_id, "name": "example", "canonical_url": url},
            "strategy": {"id": strategy, "version": "1.0"},
            "software": [{"name": "maruvan", "version": maruvan}],
            "started_at": f"{started:%Y-%m-%dT%H:%M:%SZ}",
            "finished_at": f"{started + dt.timedelta(minutes=5):%Y-%m-%dT%H:%M:%SZ}",
            "status": "complete",
            "stats": {"entities": Counter(row["kind"] for row in rows)},
            "coverage": {"complete": True, **({} if areas is None else {"checked": areas})},
            "artifacts": [{"path": f"data/normalized/{name}.jsonl.gz"} for name in names],
        }
        (path / "maruvan.json").write_text(json.dumps(manifest), encoding="utf-8")
        return capture_id

    @staticmethod
    def _write(path: Path, items: list[dict[str, Any]]) -> bool:
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            fh.write("".join(json.dumps(one) + "\n" for one in items))
        return True

    def folder(self, capture_id: str) -> Path:
        [found] = self.captures.glob(f"*-{capture_id}")
        return found

    def history(self, **options: Any) -> History:
        return open_history(self.storage, self.directory, **options)[0]

    def changes(self, capture_id: str) -> dict[str, int]:
        """The changes of a capture that there are."""
        with self.history() as history:
            found = history.changes()[capture_id]
        assert found is not None
        return {name: count for name, count in found.items() if count}

    def events(self, kind: str, native_id: str) -> list[str]:
        with self.history() as history:
            found = history.entity(kind, native_id)
        return [] if found is None else [one["event"] for one in found["events"]]

    def there(self, capture_id: str) -> set[str]:
        """What the source had at the time of a capture, by ``native_id``."""
        with self.history() as history:
            return {name for _, name, state in history.at(capture_id) if state == "there"}
