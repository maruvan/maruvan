"""Entities of a wiki capture, built from ``data/wiki/`` (FR-ENT-07)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from typing import Any

from maruvan_core.errors import MaruvanError
from maruvan_core.normalize import CaptureReader

MAX_TEXT = 1_000_000
"""Longest ``text`` of a page entity; the full source stays in ``revisions.jsonl.gz``."""

FILE_EXTRA = frozenset(
    {"status", "payload_policy", "listed_size", "listed_mime", "extra", "validators"}
)
"""Fields of ``files.jsonl`` that go into ``extra`` as they are."""

PageText = Callable[[dict[str, Any], str | None], str | None]
"""Text of a page for search, from its row and the source of its latest revision."""


def wiki_entities(
    capture: CaptureReader, platform: str, page_text: PageText
) -> Iterator[dict[str, Any]]:
    """Pages, then files. ``revisions.jsonl.gz`` has the revisions of each page together,
    oldest first, in the order of ``pages.jsonl``: only the latest one is kept in memory."""
    site = capture.json("wiki/site.json")
    revisions = (revision for _, revision in capture.rows("wiki/revisions.jsonl.gz"))
    revision = next(revisions, None)
    pages: set[str] = set()
    for line, row in capture.rows("wiki/pages.jsonl"):
        key = str(row["key"])
        latest: dict[str, Any] = {}
        while revision is not None and revision["page"] == key:
            latest, revision = revision, next(revisions, None)
        if row.get("status", "ok") != "ok":
            continue
        pages.add(key)
        yield {
            **_common(capture, platform, "page", key),
            **page_fields(row, latest, page_text),
            "lang": row.get("lang") or site.get("lang"),
            "raw_ref": capture.raw_ref("wiki/pages.jsonl", f"line:{line}"),
        }
    if revision is not None:
        raise MaruvanError(
            f"data/wiki/revisions.jsonl.gz has revisions of {revision['page']!r}, which "
            "data/wiki/pages.jsonl does not list in this place"
        )
    for line, row in capture.rows("wiki/files.jsonl"):
        if row.get("status") != "saved" and not row.get("path"):
            continue
        page = str(row.get("page") or "")
        # the page of a new file may not have changed: an earlier capture has it then
        there = page in pages or row.get("page_capture") is not None
        yield {
            **_common(capture, platform, "file", str(row["key"])),
            **file_fields(row),
            "parent_id": capture.ids.of("page", page) if there else None,
            "raw_ref": capture.raw_ref("wiki/files.jsonl", f"line:{line}"),
        }


def _common(capture: CaptureReader, platform: str, kind: str, native_id: str) -> dict[str, Any]:
    return {
        "id": capture.ids.of(kind, native_id),
        "project_id": capture.project_id,
        "kind": kind,
        "platform": platform,
        "native_id": native_id,
        "first_seen_capture_id": capture.capture_id,
        "last_seen_capture_id": capture.capture_id,
        "deleted_detected_at": None,
    }


def page_fields(row: dict[str, Any], latest: dict[str, Any], page_text: PageText) -> dict[str, Any]:
    """What an entity says of a page: ``row`` is its line of ``pages.jsonl``, ``latest`` its last
    revision."""
    content = latest.get("content")
    text = page_text(row, content if isinstance(content, str) else None)
    digest_source = content or json.dumps(row, sort_keys=True, ensure_ascii=False)
    author = latest.get("author") or None
    return {
        "url": row.get("url"),
        "parent_id": None,
        "author": {"native_id": author.get("id"), "name": author.get("name")}
        if isinstance(author, dict)
        else None,
        "created_at": row.get("created_at"),
        "edited_at": row.get("edited_at") or latest.get("timestamp"),
        "title": row.get("title"),
        "text": text[:MAX_TEXT] if text else None,
        "extra": {
            k: v
            for k, v in row.items()
            if k not in ("key", "title", "url", "created_at", "edited_at", "lang", "status")
        },
        "content_hash": "sha256:" + hashlib.sha256(digest_source.encode("utf-8")).hexdigest(),
    }


def file_fields(row: dict[str, Any]) -> dict[str, Any]:
    """What an entity says of a file: ``row`` is its line of ``files.jsonl``."""
    file_info = None
    if row.get("path"):
        file_info = {
            "path": row["path"],
            "size": int(row["size"]),
            "mime": row.get("mime"),
            "sha256": row["sha256"],
            "source_checksums": row.get("source_checksums") or {},
            "checksum_match": row.get("checksum_match"),
        }
    author = row.get("author")
    digest = (
        row.get("sha256")
        or hashlib.sha256(json.dumps(row, sort_keys=True).encode("utf-8")).hexdigest()
    )
    return {
        "url": row.get("url"),
        "author": {"native_id": None, "name": str(author)} if author else None,
        "created_at": row.get("timestamp"),
        "title": row.get("name"),
        "file": file_info,
        "extra": {k: v for k, v in row.items() if k in FILE_EXTRA},
        "content_hash": f"sha256:{digest}",
    }


__all__ = ["MAX_TEXT", "PageText", "file_fields", "page_fields", "wiki_entities"]
