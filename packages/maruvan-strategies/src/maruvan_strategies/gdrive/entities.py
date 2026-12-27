"""Items of Google Drive and their entities.

The crawl of ``cloud.gdrive.public`` and its normalizer (FR-ENT-07) make an :class:`Item`
from what a listing says, and the entities from the item and its saved bodies.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import unquote

from ..file_http import mime_of
from ..saved_files import Owner, SavedBody, entity
from . import links
from .links import EXPORT_MIME, kind_of_mime, web_url
from .pages import FolderPage

PLATFORM = "google_drive"
VERIFIED = ("md5", "sha1", "sha256")

Mode = Literal["web", "api_key"]


@dataclass
class Child:
    """An item named by a listing or by the start link."""

    drive_id: str
    gkind: str
    name: str | None
    resource_key: str | None = None
    mime: str | None = None
    size: int | None = None
    checksums: dict[str, str] = field(default_factory=dict)
    created: str | None = None
    modified: str | None = None
    info: dict[str, Any] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        return "folder" if self.gkind == "folder" else "file"

    @classmethod
    def from_api(cls, doc: dict[str, Any], *, follow_shortcuts: bool) -> Child:
        mime = str(doc.get("mimeType") or "") or None
        gkind = kind_of_mime(mime)
        drive_id = str(doc.get("id") or "")
        resource_key = doc.get("resourceKey") or None
        info: dict[str, Any] = {}
        if doc.get("description"):
            info["description"] = str(doc["description"])
        owners = [
            str(o["displayName"])
            for o in doc.get("owners") or []
            if isinstance(o, dict) and o.get("displayName")
        ]
        if owners:
            info["owners"] = owners
        can_download = (doc.get("capabilities") or {}).get("canDownload")
        if can_download is False:
            info["can_download"] = False
        if gkind == "shortcut":
            details = doc.get("shortcutDetails") or {}
            info["shortcut_id"] = drive_id
            if follow_shortcuts and details.get("targetId"):
                mime = details.get("targetMimeType") or None
                gkind = kind_of_mime(mime)
                drive_id = str(details["targetId"])
                resource_key = details.get("targetResourceKey") or None
            elif details.get("targetId"):
                info["shortcut_target"] = str(details["targetId"])
        size = doc.get("size")
        checksums = {
            name: str(doc[key]).lower()
            for name, key in (("md5", "md5Checksum"), ("sha1", "sha1Checksum"))
            if doc.get(key)
        }
        if doc.get("sha256Checksum"):
            checksums["sha256"] = str(doc["sha256Checksum"]).lower()
        return cls(
            drive_id=drive_id,
            gkind=gkind,
            name=str(doc.get("name") or "") or None,
            resource_key=resource_key,
            mime=mime,
            size=int(size) if isinstance(size, (int, str)) and str(size).isdigit() else None,
            checksums=checksums if gkind == "file" else {},
            created=doc.get("createdTime") or None,
            modified=doc.get("modifiedTime") or None,
            info=info,
        )


@dataclass(frozen=True)
class Item:
    id: int
    drive_id: str
    kind: str
    gkind: str
    name: str | None
    rel: str
    depth: int
    parent_entity: str | None
    entity_id: str
    resource_key: str | None
    mime: str | None
    size: int | None
    checksums: dict[str, str]
    created: str | None
    modified: str | None
    info: dict[str, Any]
    attempts: int
    listing: dict[str, str]
    """WARC file and record of the listing that named the item."""

    @property
    def url(self) -> str:
        return web_url(self.drive_id, self.gkind, self.resource_key)


def children_of_page(page: FolderPage) -> list[Child]:
    """The entries of a folder list of the web."""
    return [
        Child(
            drive_id=entry.id,
            gkind="file" if entry.kind == "unknown" else entry.kind,
            name=entry.name,
            resource_key=entry.resource_key,
            info={"listed_modified": entry.modified} if entry.modified else {},
        )
        for entry in page.entries
    ]


def children_of_answer(doc: dict[str, Any], *, follow_shortcuts: bool) -> list[Child]:
    """The entries of one page of ``files.list``."""
    return [
        Child.from_api(item, follow_shortcuts=follow_shortcuts)
        for item in doc.get("files") or []
        if isinstance(item, dict) and item.get("id")
    ]


@dataclass(frozen=True)
class Export:
    """A Google document saved in one format."""

    format: str
    body: SavedBody


def body_mime(content_type: str | None, item: Item, fmt: str | None = None) -> str | None:
    """The type the answer names, else the one of the format or of the listing."""
    return mime_of(content_type) or (EXPORT_MIME.get(fmt) if fmt else item.mime)


def checksum_match(item: Item, computed: dict[str, str]) -> tuple[dict[str, str], bool | None]:
    """The checksums of Drive that can be checked and whether the file has them."""
    expected = {a: v for a, v in item.checksums.items() if a in VERIFIED}
    return expected, all(computed[a] == v for a, v in expected.items()) if expected else None


def _entity(
    owner: Owner, item: Item, kind: str, warc_file: str, record_id: str, **fields: Any
) -> dict[str, Any]:
    author = None
    owners = item.info.get("owners")
    if owners:
        author = {"native_id": None, "name": ", ".join(owners), "entity_id": None}
    values = {
        "url": item.url,
        "parent_id": item.parent_entity,
        "author": author,
        "created_at": item.created,
        "edited_at": item.modified,
        "title": item.name or item.drive_id,
        **fields,
    }
    return entity(
        owner,
        item.entity_id,
        kind,
        item.drive_id,
        platform=PLATFORM,
        warc_file=warc_file,
        record_id=record_id,
        **values,
    )


def _extra(item: Item, mode: Mode) -> dict[str, Any]:
    extra: dict[str, Any] = {"drive_id": item.drive_id, "path": item.rel, "mode": mode}
    if item.gkind != "file":
        extra["google_type"] = item.gkind
    if item.mime:
        extra["mime_type"] = item.mime
    if item.resource_key:
        extra["resource_key"] = item.resource_key
    if item.size is not None:
        extra["listed_size"] = item.size
    if item.checksums:
        extra["drive_checksums"] = item.checksums
    for key in ("description", "listed_modified", "shortcut_id", "can_download"):
        if key in item.info:
            extra[key] = item.info[key]
    return extra


def file_entity(
    owner: Owner, item: Item, mode: Mode, body: SavedBody, computed: dict[str, str]
) -> dict[str, Any]:
    """``computed`` has the checksums of the saved file."""
    return _entity(
        owner,
        item,
        "file",
        body.warc_file,
        body.record_id,
        file=body.file_info(*checksum_match(item, computed)),
        extra=_extra(item, mode),
        content_hash=f"sha256:{body.sha256}",
    )


def listed_mark(item: Child, rel: str, formats: Sequence[str]) -> list[Any] | None:
    """What a listing says of the version of a file: its checksums, or the time of the last
    change of a Google document, which is saved in ``formats``. The path is in it, because the
    address of a file is its id, which it keeps when it is moved.

    Only the API says this. A list of the web has no more than a day, or nothing."""
    if item.gkind == "file":
        return [rel, item.checksums, item.size] if item.checksums else None
    return [rel, item.modified, list(formats)] if item.modified and formats else None


def saved_mark(entity: dict[str, Any]) -> list[Any] | None:
    """The same of a saved file; ``None`` when it is not what Drive listed, or when a format of
    the document could not be saved."""
    extra, file = entity.get("extra") or {}, entity.get("file")
    if not file or "path" not in extra or extra.get("mode") != "api_key":
        return None
    if "exports" in extra:
        formats = [export["format"] for export in extra["exports"]]
        modified = entity.get("edited_at")
        return [extra["path"], modified, formats] if "export_errors" not in extra else None
    checksums, size = extra.get("drive_checksums"), extra.get("listed_size")
    if not checksums or file.get("checksum_match") is False:
        return None
    return [extra["path"], checksums, size]


def export_id(item: Item, fmt: str) -> str:
    """``native_id`` of the export of a document that is an entity of its own."""
    return f"{item.drive_id}#export={fmt}"


def export_url(item: Item, fmt: str) -> str:
    return links.CANONICAL.export(
        item.gkind,  # type: ignore[arg-type]
        item.drive_id,
        fmt,
        item.resource_key,
    )


def document_entities(
    owner: Owner,
    item: Item,
    mode: Mode,
    exports: Sequence[Export],
    errors: dict[str, str],
    export_ids: Sequence[str],
) -> list[dict[str, Any]]:
    """The document with its first export; each other export is an entity inside it, with an
    id from ``export_ids``."""
    main, *others = exports
    extra = _extra(item, mode)
    extra["exports"] = [
        {
            "format": e.format,
            "path": f"data/{e.body.local}" if e.body.local else None,
            "size": e.body.size,
            "sha256": e.body.sha256,
            "mime": e.body.mime,
        }
        for e in exports
    ]
    if errors:
        extra["export_errors"] = errors
    document = _entity(
        owner,
        item,
        "file",
        main.body.warc_file,
        main.body.record_id,
        file=main.body.file_info(),
        attachments=[
            {"entity_id": i, "role": f"export:{e.format}"}
            for i, e in zip(export_ids, others, strict=True)
        ],
        extra=extra,
        content_hash=f"sha256:{main.body.sha256}",
    )
    inner = [
        {
            **_entity(owner, item, "file", e.body.warc_file, e.body.record_id),
            "id": i,
            "native_id": export_id(item, e.format),
            "url": export_url(item, e.format),
            "parent_id": item.entity_id,
            "title": f"{item.name or item.drive_id}.{e.format}",
            "file": e.body.file_info(),
            "extra": {
                "drive_id": item.drive_id,
                "export_of": item.entity_id,
                "format": e.format,
            },
            "content_hash": f"sha256:{e.body.sha256}",
        }
        for i, e in zip(export_ids, others, strict=True)
    ]
    return [document, *inner]


def folder_entity(
    owner: Owner, folder: Item, mode: Mode, entries: int, pages: int, listing: dict[str, str]
) -> dict[str, Any]:
    """``listing`` is the record of the first of ``pages`` answers with the ``entries``."""
    extra = _extra(folder, mode)
    extra.pop("google_type", None)
    extra.update({"entries": entries, "listing": "api" if mode == "api_key" else "web"})
    if pages > 1:
        extra["pages"] = pages
    return _entity(
        owner,
        folder,
        "folder",
        listing.get("file", ""),
        listing.get("response", ""),
        extra=extra,
        content_hash="sha256:"
        + hashlib.sha256(
            f"{folder.drive_id} {folder.modified or ''} {entries}".encode()
        ).hexdigest(),
    )


def unsaved_entity(
    owner: Owner, item: Item, mode: Mode, state: str, reason: str | None
) -> dict[str, Any]:
    """Metadata of an item that was not saved: it stays visible with its reason."""
    extra = _extra(item, mode)
    extra["not_saved"] = f"{state}:{reason}"
    return _entity(
        owner,
        item,
        item.kind,
        item.listing.get("file", ""),
        item.listing.get("response", ""),
        extra=extra,
        content_hash="sha256:"
        + hashlib.sha256(f"{item.drive_id} {state}:{reason}".encode()).hexdigest(),
    )


PARTIAL_EXPORT = "partial_export: "


def join_errors(errors: dict[str, str]) -> str:
    """The reason of a document that some formats could not be exported to."""
    return PARTIAL_EXPORT + "; ".join(f"{f}={r}" for f, r in errors.items())


def split_errors(reason: str | None) -> dict[str, str]:
    """What :func:`join_errors` joined. A reason has words of Google and may have a ``;``."""
    if reason is None or not reason.startswith(PARTIAL_EXPORT):
        return {}
    formats = "|".join(EXPORT_MIME)
    _, *parts = re.split(rf"(?:^|; )({formats})=", reason.removeprefix(PARTIAL_EXPORT))
    return dict(zip(parts[::2], parts[1::2], strict=True))


_FILENAME_STAR = re.compile(r"filename\*\s*=\s*([\w!#$%&+^`{}~-]*)'[^']*'([^;\s]+)", re.IGNORECASE)
_FILENAME = re.compile(r'filename\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;\s]+))', re.IGNORECASE)


def disposition_name(value: str | None) -> str | None:
    """The file name of ``Content-Disposition``, ``filename*`` first (RFC 6266).

    Drive puts the real title only there: its plain ``filename`` drops spaces and letters
    outside ASCII. The name is returned as sent; paths make it safe themselves.
    """
    if not value:
        return None
    match = _FILENAME_STAR.search(value)
    if match:
        charset = match.group(1) or "utf-8"
        try:
            name = unquote(match.group(2), encoding=charset, errors="replace")
        except LookupError:
            name = unquote(match.group(2))
        return name.strip() or None
    match = _FILENAME.search(value)
    if match:
        name = match.group(1) if match.group(1) is not None else match.group(2)
        return re.sub(r"\\(.)", r"\1", name).strip() or None
    return None


__all__ = [
    "PLATFORM",
    "Child",
    "Export",
    "Item",
    "Mode",
    "body_mime",
    "checksum_match",
    "children_of_answer",
    "children_of_page",
    "disposition_name",
    "document_entities",
    "export_id",
    "export_url",
    "file_entity",
    "folder_entity",
    "join_errors",
    "listed_mark",
    "saved_mark",
    "split_errors",
    "unsaved_entity",
]
