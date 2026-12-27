"""Entities of ``storage.s3.public``: objects and the virtual folders of their keys."""

from __future__ import annotations

import hashlib
import posixpath
from typing import Any

from ..saved_files import Owner, SavedBody, entity
from .bucket import BucketRef, ObjectInfo, md5_etag

PLATFORM = "s3"


def folder_url(ref: BucketRef, prefix: str) -> str:
    return ref.folder_url(prefix) if prefix else f"{ref.base}/"


def folder_entity(
    owner: Owner,
    entity_id: str,
    ref: BucketRef,
    prefix: str,
    *,
    parent: str | None,
    warc_file: str,
    record_id: str,
) -> dict[str, Any]:
    """The folder of a key prefix; the record is the listing page that showed it first."""
    url = folder_url(ref, prefix)
    if parent is None:
        title = prefix.rstrip("/").rsplit("/", 1)[-1] or ref.name
    else:
        title = prefix.removesuffix("/").rsplit("/", 1)[-1] or "/"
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
        title=title,
        extra={"bucket": ref.name, "prefix": prefix},
        # a virtual folder has no content of its own: its address identifies it
        content_hash=f"sha256:{hashlib.sha256(url.encode('utf-8')).hexdigest()}",
    )


def checksum_match(
    listed: ObjectInfo, etag: str | None, md5: str
) -> tuple[str | None, bool | None]:
    """The MD5 the storage gives in an ETag, that of the answer first, and whether the
    object has it; ``None`` when no ETag is an MD5."""
    expected = md5_etag(etag) or md5_etag(listed.etag)
    return expected, None if expected is None else md5 == expected


def file_entity(
    owner: Owner,
    entity_id: str,
    ref: BucketRef,
    listed: ObjectInfo,
    *,
    parent: str | None,
    etag: str | None,
    md5: str,
    body: SavedBody,
) -> dict[str, Any]:
    """``listed`` is the object in the listing, ``etag`` comes from the answer to the GET."""
    url = ref.object_url(listed.key)
    expected, match = checksum_match(listed, etag, md5)
    extra: dict[str, Any] = {"bucket": ref.name, "key": listed.key, "md5": md5}
    if etag or listed.etag:
        extra["etag"] = etag or listed.etag
    if listed.etag and etag and listed.etag != etag:
        extra["changed_since_listing"] = True
    if listed.size is not None:
        extra["listed_size"] = listed.size
    if listed.storage_class:
        extra["storage_class"] = listed.storage_class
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
        created_at=listed.last_modified,
        title=posixpath.basename(listed.key),
        file=body.file_info({"md5": expected} if expected else None, match),
        extra=extra,
        content_hash=f"sha256:{body.sha256}",
    )


def listed_mark(listed: ObjectInfo) -> list[Any] | None:
    """What the listing says of the version of an object. Without an ETag it cannot tell."""
    return [listed.etag, listed.size] if listed.etag and listed.size is not None else None


def saved_mark(entity: dict[str, Any]) -> list[Any] | None:
    """The same of a saved object; ``None`` when it changed after the listing or is damaged."""
    extra, file = entity.get("extra") or {}, entity.get("file") or {}
    etag, size = extra.get("etag"), extra.get("listed_size")
    if not etag or size is None or extra.get("changed_since_listing"):
        return None
    if file.get("checksum_match") is False or file.get("size", size) != size:
        return None
    return [etag, size]


__all__ = [
    "PLATFORM",
    "checksum_match",
    "file_entity",
    "folder_entity",
    "folder_url",
    "listed_mark",
    "saved_mark",
]
