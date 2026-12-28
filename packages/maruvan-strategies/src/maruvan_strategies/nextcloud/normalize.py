"""The normalizer of ``cloud.nextcloud.public``: the share from its WARC records (FR-ENT-07).

The walk goes over the ``PROPFIND`` answers from the item the link points to, and takes
every entry the capture has an answer for: what was skipped has none, what failed has one
that is not a listing or a file.
"""

from __future__ import annotations

import posixpath
from collections import deque
from collections.abc import Iterator
from typing import Any, ClassVar

from maruvan_core.errors import MaruvanError
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION
from maruvan_core.warcindex import WarcIndex, WarcRecord

from ..file_http import mime_of, shown_name, shown_name_from
from ..saved_files import SavedFiles
from .entities import file_entity, folder_entity, native_id
from .share import DavEntry, Endpoint, NotMultistatus, Share, parse_multistatus
from .storage import CloudNextcloudPublicOptions, local_name


class NextcloudNormalizer:
    id: ClassVar[str] = "cloud.nextcloud"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"cloud.nextcloud.public"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        share = Share.from_url(capture.url)
        if share is None:
            raise MaruvanError(f"{capture.url} is not a share link")
        with WarcIndex(capture) as index:
            yield from _Walk(capture, index, share).entities()


class _Walk:
    def __init__(self, capture: CaptureReader, index: WarcIndex, share: Share) -> None:
        self.capture = capture
        self.index = index
        self.share = share
        self.files = SavedFiles(capture)
        self.endpoint, self.start = self._find()

    def _find(self) -> tuple[Endpoint, DavEntry]:
        """The endpoint that answered and the item the link points to."""
        choice = self.capture.options_as(CloudNextcloudPublicOptions).endpoint
        for endpoint in self.share.endpoints():
            if choice not in ("auto", endpoint.kind):
                continue
            _, entries = self._propfind(endpoint, endpoint.url(self.share.path)) or (None, [])
            for entry in entries:
                if entry.path == self.share.path:
                    return endpoint, entry
        raise MaruvanError("data/api/ has no answer about the share")

    def _propfind(self, endpoint: Endpoint, url: str) -> tuple[WarcRecord, list[DavEntry]] | None:
        record = self.index.answer(url, "PROPFIND")
        if record is None or record.status != 207 or record.truncated:
            return None
        try:
            return record, parse_multistatus(self.index.body(record), endpoint)
        except NotMultistatus:
            return None

    def _listing(self, folder: DavEntry) -> tuple[WarcRecord, list[DavEntry]] | None:
        found = self._propfind(self.endpoint, self.endpoint.url(folder.path, folder=True))
        if found is None:
            return None
        record, entries = found
        return record, [entry for entry in entries if entry.path != folder.path]

    def entities(self) -> Iterator[dict[str, Any]]:
        start = self.start
        if start.kind == "file":
            saved = self._file(start, posixpath.basename(start.path), None)
            if saved is not None:
                yield saved
            return
        found = self._listing(start)
        if found is None:
            return
        yield self._folder(start, None, *found)
        # the folder, its path relative to the start, its listing
        queue = deque([(start, "", found[1])])
        seen = {start.path}
        while queue:
            folder, rel, entries = queue.popleft()
            parent = self._id(folder)
            for entry in entries:
                name = posixpath.basename(entry.path)
                if not name or entry.path in seen:
                    continue
                seen.add(entry.path)
                inner = posixpath.join(rel, name) if rel else name
                if entry.kind == "file":
                    saved = self._file(entry, inner, parent)
                    if saved is not None:
                        yield saved
                    continue
                found = self._listing(entry)
                if found is not None:
                    yield self._folder(entry, parent, *found)
                    queue.append((entry, inner, found[1]))

    def _id(self, entry: DavEntry) -> str:
        return self.capture.ids.of(entry.kind, native_id(self.share, entry))

    def _folder(
        self, folder: DavEntry, parent: str | None, record: WarcRecord, entries: list[DavEntry]
    ) -> dict[str, Any]:
        return folder_entity(
            self.capture,
            self._id(folder),
            self.share,
            folder,
            self.endpoint.url(folder.path, folder=True),
            parent=parent,
            entries=len(entries),
            warc_file=record.file,
            record_id=record.id,
        )

    def _file(self, entry: DavEntry, rel: str, parent: str | None) -> dict[str, Any] | None:
        url = self.endpoint.url(entry.path)
        answer = self.index.answer(url)
        if answer is None or not answer.ok:
            return None
        # a share of one file has no name in its WebDAV path: the server sends it
        name = posixpath.basename(entry.path) or shown_name_from(
            answer.url, answer.header("content-disposition")
        )
        return file_entity(
            self.capture,
            self._id(entry),
            self.share,
            entry,
            url,
            parent=parent,
            title=name,
            computed=self.index.digests(answer),
            body=self.files.body(
                answer,
                local_name(rel or name),
                local_name(rel or name, shown_name),
                mime=mime_of(answer.header("content-type")) or entry.content_type,
            ),
        )


__all__ = ["NextcloudNormalizer"]
