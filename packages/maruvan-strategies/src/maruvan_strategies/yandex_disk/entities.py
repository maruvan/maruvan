"""Entities of ``cloud.yandex_disk.public``: folders and files of a public resource."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from maruvan_core.checked import SAME
from maruvan_core.package import fitted

from ..saved_files import Owner, SavedBody, entity
from .api import item_url
from .listing import Entry, Listing
from .ydiskarc import METADATA_FILE

PLATFORM = "yandex_disk"
RAW_TOOL_DIR = "raw/ydiskarc"
CHECKED = ("md5", "sha256")
"""Checksums of the API compared with the saved files."""


def native_id(link: str, entry: Entry) -> str:
    """``<link>#resource_id=<id>`` when the API gives one (stable on renames), else the
    address of the item."""
    resource_id = entry.item.get("resource_id")
    return f"{link}#resource_id={resource_id}" if resource_id else item_url(link, entry.path)


def checksum_match(
    entry: Entry, digests: dict[str, str], *, verify: bool
) -> tuple[dict[str, str], bool | None]:
    """The checksums the API lists for a file, and whether the saved one has them."""
    expected = {a: str(entry.item[a]).lower() for a in CHECKED if entry.item.get(a)}
    if not verify or not expected:
        return expected, None
    return expected, all(digests[a] == v for a, v in expected.items())


def listed_mark(entry: Entry) -> list[Any] | None:
    """What the API says of the version of a file. The path is in it, because the address of a
    file is its number, which it keeps when it is moved."""
    digest, size = entry.item.get("sha256") or entry.item.get("md5"), entry.item.get("size")
    return [entry.path, str(digest).lower(), size] if digest and size is not None else None


def saved_mark(entity: dict[str, Any]) -> list[Any] | None:
    """The same of a saved file; ``None`` when it is not what the API listed."""
    extra, file = entity.get("extra") or {}, entity.get("file")
    digest, size = extra.get("api_sha256") or extra.get("api_md5"), extra.get("api_size")
    if not file or not digest or size is None or file.get("checksum_match") is False:
        return None
    if file.get("size") != size or file.get("sha256") != (
        str(extra.get("api_sha256") or file.get("sha256")).lower()
    ):
        return None
    return [extra.get("path"), str(digest).lower(), size]


def metadata_file(data: Path, listing: Listing, folder_path: str | None) -> str | None:
    """``data/raw/ydiskarc/<folder>/_metadata.json`` that describes a folder, if written."""
    path = data / RAW_TOOL_DIR
    if listing.start != "file":
        path = path.joinpath(*(s.rstrip() for s in (folder_path or "/").split("/") if s.strip()))
    rel = (path / METADATA_FILE).relative_to(data).as_posix()
    # up to 0.4 the folder had the name that ydiskarc gave it
    return next((f"data/{name}" for name in (fitted(rel), rel) if (data / name).is_file()), None)


def entities(
    owner: Owner, data: Path, listing: Listing, saved: dict[str, dict[str, Any]]
) -> Iterator[dict[str, Any]]:
    """Everything the API listed, without the files that an earlier capture has (``same``);
    ``saved`` has the outcome of the download by path, and ``data`` is the payload folder of
    the package."""
    ids = {entry.path: entry.entity_id for entry in listing.entries}
    for entry in listing.entries:
        if saved.get(entry.path, {}).get("state") == SAME:
            continue
        native = native_id(listing.link, entry)
        version = hashlib.sha256(f"{native} {entry.item.get('modified') or ''}".encode())
        extra: dict[str, Any] = {"path": entry.path}
        for key in ("resource_id", "modified", "public_url", "revision"):
            if entry.item.get(key) is not None:
                extra[key] = entry.item[key]
        metadata = metadata_file(
            data, listing, entry.path if entry.kind == "folder" else entry.parent
        )
        if metadata:
            extra["ydiskarc_metadata"] = metadata
        file_info = None
        ref = entry.ref
        content_hash = version.hexdigest()
        if entry.kind == "folder":
            extra["items_total"] = entry.total
        else:
            outcome = saved.get(entry.path, {"state": "not_downloaded"})
            for key in ("size", "md5", "sha256"):
                if entry.item.get(key) is not None:
                    extra[f"api_{key}"] = entry.item[key]
            for key in ("mime_type", "media_type"):
                if entry.item.get(key) is not None:
                    extra[key] = entry.item[key]
            extra["state"] = outcome["state"]
            content_hash = str(outcome.get("sha256") or entry.item.get("sha256") or content_hash)
            if outcome["state"] == "saved":
                body = SavedBody(
                    outcome.get("local"),
                    outcome["size"],
                    outcome.get("mime"),
                    outcome["sha256"],
                    outcome["warc_file"],
                    outcome["record_id"],
                )
                ref = {"file": body.warc_file, "response": body.record_id}
                file_info = body.file_info(outcome.get("expected"), outcome.get("checksum_match"))
        yield entity(
            owner,
            entry.entity_id,
            entry.kind,
            native,
            platform=PLATFORM,
            warc_file=ref.get("file", ""),
            record_id=ref.get("response", ""),
            url=item_url(listing.link, entry.path),
            parent_id=ids.get(entry.parent) if entry.parent else None,
            created_at=entry.item.get("created"),
            edited_at=entry.item.get("modified"),
            title=entry.name,
            file=file_info,
            extra=extra,
            content_hash=f"sha256:{content_hash}",
        )


__all__ = [
    "PLATFORM",
    "RAW_TOOL_DIR",
    "checksum_match",
    "entities",
    "listed_mark",
    "metadata_file",
    "native_id",
    "saved_mark",
]
