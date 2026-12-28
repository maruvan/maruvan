"""The normalizer of ``storage.ftp``: folders and files from the WARC records (FR-ENT-07).

The record of each folder has its listing as the server sent it. The walk goes over the
listings from the start folder on and takes every entry the capture has a record of: what
was skipped or failed has none.
"""

from __future__ import annotations

import posixpath
from collections import deque
from collections.abc import Iterator
from typing import Any, ClassVar

from maruvan_core.errors import MaruvanError
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION
from maruvan_core.warcindex import SAVED_FILES, WarcIndex, WarcRecord

from ..file_http import shown_name
from ..saved_files import SavedFiles
from .client import FtpTarget
from .entities import file_entity, folder_entity
from .listing import Entry, parse_listing
from .storage import StorageFtpOptions, guess_mime, local_name

FORMAT = "ftp-listing-format"


class FtpNormalizer:
    id: ClassVar[str] = "storage.ftp"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"storage.ftp"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        with WarcIndex(capture) as index:
            yield from _Walk(capture, index).entities()


class _Walk:
    def __init__(self, capture: CaptureReader, index: WarcIndex) -> None:
        self.capture = capture
        self.index = index
        self.encoding = capture.options_as(StorageFtpOptions).encoding
        self.target = FtpTarget.from_url(capture.url, self.encoding)
        self.files = SavedFiles(capture)

    def entities(self) -> Iterator[dict[str, Any]]:
        start = self.target.path
        record = self._listing(start)
        if record is None:
            name = posixpath.basename(start.rstrip("/")) or "download"
            saved = self._file(start, name, None, Entry(name, "file"))
            if saved is None:
                raise MaruvanError(f"no record of {self.target.url(start)} in data/api/")
            yield saved
            return
        # path, path relative to the start folder, parent, record of the listing
        queue: deque[tuple[str, str, WarcRecord]] = deque([(start, "", record)])
        yield self._folder(start, None, record)
        while queue:
            path, rel, record = queue.popleft()
            parent = self._folder_id(path)
            names = set()
            for entry in self._entries(record, self.index.body(record)):
                if "/" in entry.name or entry.name in names:
                    continue
                names.add(entry.name)
                inner = posixpath.join(path, entry.name)
                inner_rel = posixpath.join(rel, entry.name) if rel else entry.name
                if entry.kind == "dir":
                    listing = self._listing(inner)
                    if listing is not None:
                        yield self._folder(inner, parent, listing)
                        queue.append((inner, inner_rel, listing))
                elif entry.kind == "file":
                    saved = self._file(inner, inner_rel, parent, entry)
                    if saved is not None:
                        yield saved

    def _listing(self, path: str) -> WarcRecord | None:
        record = self.index.last(self._folder_url(path), "resource")
        return record if record is not None and record.field(FORMAT) else None

    def _folder_url(self, path: str) -> str:
        return self.target.url(path.rstrip("/") + "/")

    def _folder_id(self, path: str) -> str:
        return self.capture.ids.of("folder", self._folder_url(path))

    def _entries(self, record: WarcRecord, listing: bytes) -> list[Entry]:
        text = listing.decode(self.encoding, "surrogateescape")
        return parse_listing(text, record.field(FORMAT) == "mlsd")[0]

    def _folder(self, path: str, parent: str | None, record: WarcRecord) -> dict[str, Any]:
        listing = self.index.body(record)
        return folder_entity(
            self.capture,
            self._folder_id(path),
            path,
            self._folder_url(path),
            parent=parent,
            encoding=self.encoding,
            listing=listing,
            listing_format=str(record.field(FORMAT)),
            entries=len(self._entries(record, listing)),
            warc_file=record.file,
            record_id=record.id,
        )

    def _file(
        self, path: str, rel: str, parent: str | None, listed: Entry
    ) -> dict[str, Any] | None:
        url = self.target.url(path)
        record = self.index.last(url, *SAVED_FILES)
        if record is None:
            return None
        return file_entity(
            self.capture,
            self.capture.ids.of("file", url),
            path,
            url,
            parent=parent,
            encoding=self.encoding,
            listed=listed,
            body=self.files.body(
                record,
                local_name(rel, self.encoding),
                local_name(rel, self.encoding, shown_name),
                mime=guess_mime(path, self.encoding),
            ),
        )


__all__ = ["FtpNormalizer"]
