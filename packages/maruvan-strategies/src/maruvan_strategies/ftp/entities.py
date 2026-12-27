"""Entities of ``storage.ftp``: a folder with its listing and a file (FR-ENT-01)."""

from __future__ import annotations

import hashlib
import posixpath
from typing import Any

from ..saved_files import Owner, SavedBody, entity
from .listing import Entry

PLATFORM = "ftp"


def printable(text: str, encoding: str, errors: str = "backslashreplace") -> str:
    """A server name as valid text: bytes the encoding cannot read become ``\\xNN``."""
    return text.encode(encoding, "surrogateescape").decode(encoding, errors)


def folder_entity(
    owner: Owner,
    entity_id: str,
    path: str,
    url: str,
    *,
    parent: str | None,
    encoding: str,
    listing: bytes,
    listing_format: str,
    entries: int,
    warc_file: str,
    record_id: str,
) -> dict[str, Any]:
    """``listing`` is the answer of the server, byte for byte."""
    return entity(
        owner,
        entity_id,
        "folder",
        url,
        platform=PLATFORM,
        warc_file=warc_file,
        record_id=record_id,
        url=url,
        parent_id=parent,
        title=printable(posixpath.basename(path.rstrip("/")) or "/", encoding),
        extra={
            "ftp_path": printable(path, encoding),
            "listing_format": listing_format,
            "entries": entries,
        },
        content_hash=f"sha256:{hashlib.sha256(listing).hexdigest()}",
    )


def file_entity(
    owner: Owner,
    entity_id: str,
    path: str,
    url: str,
    *,
    parent: str | None,
    encoding: str,
    listed: Entry,
    body: SavedBody,
) -> dict[str, Any]:
    """``listed`` is the line of the listing; it is empty for the file a link points to."""
    extra: dict[str, Any] = {"ftp_path": printable(path, encoding)}
    if listed.size is not None:
        extra["listed_size"] = listed.size
    if listed.listed_date:
        extra["listed_date"] = listed.listed_date
    if listed.mode:
        extra["mode"] = listed.mode
    return entity(
        owner,
        entity_id,
        "file",
        url,
        platform=PLATFORM,
        warc_file=body.warc_file,
        record_id=body.record_id,
        url=url,
        parent_id=parent,
        created_at=listed.modified,
        title=printable(posixpath.basename(path), encoding),
        file=body.file_info(),
        extra=extra,
        content_hash=f"sha256:{body.sha256}",
    )


def listed_mark(listed: Entry) -> list[Any] | None:
    """What a listing says of the version of a file; ``None`` when it cannot tell."""
    when = listed.modified or listed.listed_date
    return [listed.size, when] if listed.size is not None and when else None


def saved_mark(entity: dict[str, Any]) -> list[Any] | None:
    """The same of a saved file. One that had another size than the listing said was changed
    while it was downloaded."""
    extra = entity.get("extra") or {}
    size, when = extra.get("listed_size"), entity.get("created_at") or extra.get("listed_date")
    saved = (entity.get("file") or {}).get("size", size)
    return [size, when] if size is not None and when and saved == size else None


__all__ = ["PLATFORM", "file_entity", "folder_entity", "listed_mark", "printable", "saved_mark"]
