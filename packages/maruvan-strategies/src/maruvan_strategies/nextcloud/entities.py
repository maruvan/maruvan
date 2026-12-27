"""Entities of ``cloud.nextcloud.public``: folders and files of a share."""

from __future__ import annotations

import hashlib
import posixpath
from typing import Any

from ..saved_files import Owner, SavedBody, entity
from .share import DavEntry, Share

PLATFORM = "nextcloud"
VERIFIED = ("sha1", "md5")
"""Algorithms of ``oc:checksums`` that are checked; Adler-32 is only kept."""


def native_id(share: Share, entry: DavEntry) -> str:
    """The server's file id when known (stable across renames), else the share path."""
    if entry.file_id:
        return f"{share.origin}{share.root}#fileid={entry.file_id}"
    return f"{share.page_url}?path={entry.path}"


def folder_entity(
    owner: Owner,
    entity_id: str,
    share: Share,
    entry: DavEntry,
    url: str,
    *,
    parent: str | None,
    entries: int,
    warc_file: str,
    record_id: str,
) -> dict[str, Any]:
    """``entry`` is the folder as the listing of its parent has it."""
    native = native_id(share, entry)
    extra: dict[str, Any] = {"path": entry.path, "entries": entries}
    if entry.size is not None:
        extra["size"] = entry.size
    if entry.file_id:
        extra["file_id"] = entry.file_id
    return entity(
        owner,
        entity_id,
        "folder",
        native,
        platform=PLATFORM,
        warc_file=warc_file,
        record_id=record_id,
        url=url,
        parent_id=parent,
        title=posixpath.basename(entry.path) or share.token,
        extra=extra,
        content_hash="sha256:"
        + hashlib.sha256(f"{native} {entry.etag or ''}".encode()).hexdigest(),
    )


def checksum_match(entry: DavEntry, computed: dict[str, str]) -> tuple[dict[str, str], bool | None]:
    """The checksums of the server that can be checked and whether the file has them."""
    expected = {a: v for a, v in entry.checksums.items() if a in VERIFIED}
    return expected, all(computed[a] == v for a, v in expected.items()) if expected else None


def file_entity(
    owner: Owner,
    entity_id: str,
    share: Share,
    entry: DavEntry,
    url: str,
    *,
    parent: str | None,
    title: str,
    computed: dict[str, str],
    body: SavedBody,
) -> dict[str, Any]:
    """``computed`` has the SHA-1 and the MD5 of the saved file."""
    expected, match = checksum_match(entry, computed)
    extra: dict[str, Any] = {"path": entry.path}
    if entry.size is not None:
        extra["listed_size"] = entry.size
    if entry.etag:
        extra["etag"] = entry.etag
    if entry.file_id:
        extra["file_id"] = entry.file_id
    if entry.checksums:
        extra["server_checksums"] = entry.checksums
    return entity(
        owner,
        entity_id,
        "file",
        native_id(share, entry),
        platform=PLATFORM,
        warc_file=body.warc_file,
        record_id=body.record_id,
        url=url,
        parent_id=parent,
        created_at=entry.modified,
        title=title,
        file=body.file_info(expected, match),
        extra=extra,
        content_hash=f"sha256:{body.sha256}",
    )


def listed_mark(entry: DavEntry) -> list[Any] | None:
    """What the server says of the version of a file. The path is in it, because the address of
    a file is its number, which it keeps when it is moved."""
    version = entry.etag or entry.modified
    return [entry.path, version, entry.size] if version and entry.size is not None else None


def saved_mark(entity: dict[str, Any]) -> list[Any] | None:
    """The same of a saved file; ``None`` when it changed after the listing or is damaged."""
    extra, file = entity.get("extra") or {}, entity.get("file") or {}
    version, size = extra.get("etag") or entity.get("created_at"), extra.get("listed_size")
    if not version or size is None or file.get("size", size) != size:
        return None
    return None if file.get("checksum_match") is False else [extra.get("path"), version, size]


__all__ = [
    "PLATFORM",
    "VERIFIED",
    "checksum_match",
    "file_entity",
    "folder_entity",
    "listed_mark",
    "native_id",
    "saved_mark",
]
