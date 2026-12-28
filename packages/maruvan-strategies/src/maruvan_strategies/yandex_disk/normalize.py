"""The normalizer of ``cloud.yandex_disk.public``: the resource from the recorded answers of
the API and the records of its files (FR-ENT-07)."""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Iterator
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlsplit

from maruvan_core.chain import is_incremental
from maruvan_core.checked import SAME
from maruvan_core.errors import MaruvanError
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION
from maruvan_core.warcindex import SAVED_FILES, WarcIndex, WarcRecord

from ..file_http import shown_name
from ..saved_files import SavedFiles
from .api import item_url, public_link
from .entities import checksum_match, entities, native_id
from .listing import Entry, Listing, root_entry
from .storage import INVENTORY, CloudYandexDiskPublicOptions

API_PATH = "/public/resources"


class YandexDiskNormalizer:
    id: ClassVar[str] = "cloud.yandex_disk"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"cloud.yandex_disk.public"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        link = public_link(capture.url)
        opts = capture.options_as(CloudYandexDiskPublicOptions)
        with WarcIndex(capture) as index:
            listing = _Answers(index, link).listing()
            for entry in listing.entries:
                entry.entity_id = capture.ids.of(entry.kind, native_id(link, entry))
            if opts.metadata_only:
                saved = {e.path: {"state": "metadata_only"} for e in listing.files}
            else:
                files, held = SavedFiles(capture), _unchanged(capture)
                saved = {
                    e.path: {"state": SAME}
                    if e.path in held
                    else _outcome(listing, e, index, files, verify=opts.verify_checksums)
                    for e in listing.files
                }
            yield from entities(capture, capture.data, listing, saved)


def _unchanged(capture: CaptureReader) -> set[str]:
    """The files that an earlier capture has."""
    if not is_incremental(capture.manifest):
        return set()
    return {str(row["path"]) for _, row in capture.rows(INVENTORY) if row.get("state") == SAME}


class _Answers:
    """The answers of the API by the path and the offset they were asked for. An interrupted
    listing starts again, so the last answer counts."""

    def __init__(self, index: WarcIndex, link: str) -> None:
        self.index = index
        self.link = link
        self.records: dict[tuple[str, int], WarcRecord] = {}
        for record in index.records("response"):
            parts = urlsplit(record.url)
            query = parse_qs(parts.query)
            if parts.path.endswith(API_PATH) and query.get("public_key") == [link]:
                offset = int(query.get("offset", ["0"])[0])
                self.records[query.get("path", ["/"])[0], offset] = record

    def page(self, path: str, offset: int = 0) -> tuple[dict[str, Any], dict[str, str]] | None:
        record = self.records.get((path, offset))
        if record is None or not record.ok:
            return None
        try:
            document = json.loads(self.index.body(record).decode("utf-8", errors="replace"))
        except ValueError:
            return None
        if not isinstance(document, dict):
            return None
        return document, {"file": record.file, "response": record.id}

    def listing(self) -> Listing:
        first = self.page("/")
        if first is None:
            raise MaruvanError(f"data/api/ has no answer of the API about {self.link}")
        root = root_entry(self.link, *first)
        listing = Listing(self.link, root.kind, [root])
        queue = deque([root] if root.kind == "folder" else [])
        while queue:
            folder = queue.popleft()
            offset = 0
            while (page := self.page(folder.path, offset)) is not None:
                document, ref = page
                if offset == 0:
                    folder.ref = ref
                added = listing.add_page(folder, document, ref)
                queue.extend(entry for entry in added if entry.kind == "folder")
                offset += len(added)
                if not added or folder.total is None or offset >= folder.total:
                    break
        listing.assign_local()
        return listing


def _outcome(
    listing: Listing, entry: Entry, index: WarcIndex, files: SavedFiles, *, verify: bool
) -> dict[str, Any]:
    """What became of a file, as the strategy notes it during the capture."""
    record = index.last(item_url(listing.link, entry.path), *SAVED_FILES)
    if record is None or entry.local is None:
        return {"state": "not_downloaded"}
    body = files.body(record, entry.local, listing.local_name(entry, shown_name))
    expected, match = checksum_match(entry, index.digests(record), verify=verify)
    return {
        "state": "saved",
        "local": body.local,
        "size": body.size,
        "mime": body.mime,
        "sha256": body.sha256,
        "expected": expected,
        "checksum_match": match,
        "warc_file": body.warc_file,
        "record_id": body.record_id,
    }


__all__ = ["YandexDiskNormalizer"]
