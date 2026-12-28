"""The listing of a public resource of Yandex Disk, made of the answers of the API."""

from __future__ import annotations

import json
import posixpath
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..file_http import safe_filename
from ..saved_files import numbered_names

ITEM_FIELDS = (
    "name",
    "path",
    "type",
    "size",
    "created",
    "modified",
    "md5",
    "sha256",
    "mime_type",
    "media_type",
    "resource_id",
    "public_key",
    "public_url",
    "antivirus_status",
    "revision",
)
"""Fields of an API item kept in the listing; the temporary download link is dropped."""


@dataclass
class Entry:
    """A folder or a file of the public resource, as the API listed it."""

    path: str
    """Path inside the resource: ``/`` for the link itself, ``/Docs/a.pdf`` inside it."""
    kind: str
    name: str
    parent: str | None
    entity_id: str
    item: dict[str, Any]
    ref: dict[str, str]
    """WARC file and record of the API answer that described the entry."""
    total: int | None = None
    """Items of a folder, as the API counts them."""
    local: str | None = None
    """``files/<path>`` of a file in the package."""


@dataclass
class Listing:
    link: str
    start: str
    entries: list[Entry] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    """Folders that could not be listed: path and reason."""
    partial: list[str] | None = field(default_factory=list)
    """Folders that changed between two pages of their listing, or that have fewer items there
    than the API counted: a page is a number of items from the start, so one may have slipped
    through. ``None`` in a listing that an earlier version saved: it did not look."""

    def save(self, path: Path) -> None:
        data = {
            "link": self.link,
            "start": self.start,
            "entries": [asdict(e) for e in self.entries],
            "failed": self.failed,
            "partial": self.partial,
        }
        tmp = path.with_suffix(".part")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> Listing | None:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            str(data["link"]),
            str(data["start"]),
            [Entry(**e) for e in data["entries"]],
            [(str(p), str(r)) for p, r in data.get("failed", [])],
            data.get("partial"),
        )

    @property
    def files(self) -> list[Entry]:
        return [e for e in self.entries if e.kind == "file"]

    @property
    def folders(self) -> list[Entry]:
        return [e for e in self.entries if e.kind == "folder"]

    def add_page(self, folder: Entry, document: dict[str, Any], ref: dict[str, str]) -> list[Entry]:
        """The entries of ``folder`` that a page of its listing adds, in their order."""
        items, folder.total = embedded(document)
        added = [_entry(folder, raw, ref) for raw in items]
        self.entries.extend(added)
        return added

    def assign_local(self) -> None:
        """``files/<path inside the resource>`` with safe names (FR-STO-12), unique in the
        listing.

        Assigned once after the listing, so a resumed capture finds files it moved before.
        """
        taken: set[str] = set()
        for entry in self.files:
            wanted = self.local_name(entry)
            entry.local = next(name for name in numbered_names(wanted) if name not in taken)
            taken.add(entry.local)

    def local_name(self, entry: Entry, safe: Callable[[str], str] = safe_filename) -> str:
        """The name of a file under ``files/`` before it is numbered."""
        if self.start == "file":
            segments = [safe(entry.name)]
        else:
            segments = [safe(s) for s in entry.path.split("/") if s.strip()]
        return "files/" + "/".join(segments or ["download"])


def root_entry(link: str, document: dict[str, Any], ref: dict[str, str]) -> Entry:
    """The file or the folder of the link itself."""
    return Entry(
        "/",
        "folder" if document.get("type") == "dir" else "file",
        str(document.get("name") or link),
        None,
        "",
        _item(document),
        ref,
    )


def _entry(folder: Entry, raw: dict[str, Any], ref: dict[str, str]) -> Entry:
    name = str(raw.get("name") or "")
    path = str(raw.get("path") or "")
    if not path.startswith("/"):
        path = posixpath.join(folder.path, name)
    return Entry(
        path,
        "folder" if raw.get("type") == "dir" else "file",
        name or posixpath.basename(path),
        folder.path,
        "",
        _item(raw),
        ref,
    )


def embedded(doc: dict[str, Any]) -> tuple[list[dict[str, Any]], int | None]:
    embedded = doc.get("_embedded")
    if not isinstance(embedded, dict):
        return [], None
    items = [i for i in embedded.get("items") or [] if isinstance(i, dict)]
    total = embedded.get("total")
    return items, total if isinstance(total, int) else None


def _item(raw: dict[str, Any]) -> dict[str, Any]:
    return {k: raw[k] for k in ITEM_FIELDS if raw.get(k) is not None}


__all__ = ["Entry", "Listing", "embedded", "root_entry"]
