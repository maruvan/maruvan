"""Pages and documents of an imported mirror, and its normalizer (FR-ENT-07, ADR-0065)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from typing import Any, ClassVar, Literal

from maruvan_core.encoding import decode, html_encoding
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION

from ..filetypes import HTML_TYPES
from ..htmlparse import parse_html
from ..site_documents import document_name
from .survey import FILES

MAX_PAGE_BYTES = 64 << 20
"""Of a longer page only the beginning is read."""

Row = dict[str, Any]


def kind_of(row: Row) -> Literal["page", "file"] | None:
    """What a file of the mirror is for the reader: ``None`` for an image, a style, a file of the
    tool, and for what the site answered with an error."""
    if row["role"] != "file" or row.get("status", 200) != 200 or not row["size"]:
        return None
    if row.get("mime") in HTML_TYPES:
        return "page"
    return "file" if _document(row) is not None else None


def _document(row: Row) -> str | None:
    # a file without an address is named by its path
    return document_name(str(row.get("url") or row["source"]), str(row.get("mime") or ""), None)


class MirrorNormalizer:
    id: ClassVar[str] = "web.mirror"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"import.mirror"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        seen: Counter[tuple[str, str]] = Counter()
        for line, row in capture.rows(FILES):
            kind = kind_of(row)
            if kind is None:
                continue
            native = str(row.get("url") or row["source"])
            nth = seen[kind, native]  # two files of one address: a guess, or a masked parameter
            seen[kind, native] += 1
            entity = {
                "id": capture.ids.of(kind, native, nth),
                "project_id": capture.project_id,
                "kind": kind,
                "platform": None,
                "native_id": native,
                "url": row.get("url"),
                "created_at": row.get("modified") if kind == "file" else None,
                "file": {
                    "path": row["path"],
                    "size": row["size"],
                    "mime": row.get("mime"),
                    "sha256": row["sha256"],
                    "source_checksums": {},
                    "checksum_match": None,
                },
                "extra": _extra(kind, row),
                "raw_ref": capture.raw_ref(FILES, f"line:{line}"),
                "first_seen_capture_id": capture.capture_id,
                "last_seen_capture_id": capture.capture_id,
                "deleted_detected_at": None,
                "content_hash": f"sha256:{row['sha256']}",
            }
            yield entity | (_page(capture, row) if kind == "page" else {"title": _document(row)})


def _extra(kind: str, row: Row) -> Row:
    found = {
        "mime" if kind == "page" else "mime_type": row.get("mime"),
        "path": row["source"],
        "address_from": row.get("address_from"),
    }
    for name in ("status", "modified", "recorded_at"):
        if row.get(name) is not None:
            found[name] = row[name]
    return found if kind == "page" else {**found, "size": row["size"]}


def _page(capture: CaptureReader, row: Row) -> Row:
    with capture.path(str(row["path"]).removeprefix("data/")).open("rb") as file:
        data = file.read(MAX_PAGE_BYTES)
    charset = row.get("charset")
    encoding = html_encoding(data, f"text/html; charset={charset}" if charset else None)
    parsed = parse_html(decode(data, encoding), str(row.get("url") or ""), encoding)
    return {"title": parsed.title, "text": parsed.text or None, "lang": parsed.lang}


__all__ = ["MirrorNormalizer", "kind_of"]
