"""The normalizer of ``storage.s3.public``: folders and objects from the WARC records
(FR-ENT-07).

The first listing in the WARC files is the request that found the bucket, the pages of the
listing follow it. An object belongs to the capture when it has an answer with its body.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, ClassVar
from urllib.parse import urlsplit

from maruvan_core.errors import MaruvanError
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION
from maruvan_core.warcindex import WarcIndex, WarcRecord

from ..file_http import mime_of, shown_name
from ..filetypes import TypeFilter
from ..saved_files import SavedFiles
from .bucket import BucketRef, NotAListing, ObjectInfo, Style, bucket_of, candidates, parse_listing
from .entities import file_entity, folder_entity, folder_url
from .storage import (
    StorageS3PublicOptions,
    answered_etag,
    folders_of,
    local_name,
    relative_key,
    skip_reason,
)


class S3Normalizer:
    id: ClassVar[str] = "storage.s3"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"storage.s3.public"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        with WarcIndex(capture) as index:
            bucket = _Bucket(capture, index)
            yield from bucket.folders()
            yield from bucket.objects()


class _Bucket:
    def __init__(self, capture: CaptureReader, index: WarcIndex) -> None:
        self.capture = capture
        self.index = index
        self.opts = capture.options_as(StorageS3PublicOptions)
        self.types = TypeFilter(self.opts.skip_types, self.opts.accept_types)
        self.files = SavedFiles(capture)
        self.ref, self.found = self._find()

    def _find(self) -> tuple[BucketRef, int]:
        """The bucket behind the link and the place of the request that found it."""
        style: Style | None = None if self.opts.style == "auto" else self.opts.style
        for guess in candidates(self.capture.url, style):
            for asked, record in self._answers(guess[0]):
                try:
                    ref = bucket_of(guess, parse_listing(self.index.body(record)))
                except NotAListing:
                    ref = None
                if ref is not None:
                    return ref, asked
        raise MaruvanError("data/api/ has no listing of the bucket")

    def _answers(self, base: str) -> Iterator[tuple[int, WarcRecord]]:
        """Answers to the listing requests for ``base``, with the place of the request. S3 may
        redirect a request to the region of the bucket."""
        for record in self.index.records("response"):
            if record.url.startswith(f"{base}/?"):
                answer = self.index.follow(record)
                if answer.ok:
                    yield record.n, answer

    def _pages(self) -> Iterator[WarcRecord]:
        """The pages of the listing. A capture stopped before it noted the bucket looks for it
        again: requests for one key are no pages, unless pages have one key."""
        size = f"max-keys={self.opts.page_size}"
        for asked, record in self._answers(self.ref.base):
            if asked > self.found and size in urlsplit(record.url).query.split("&"):
                yield record

    def _listed(self) -> Iterator[tuple[ObjectInfo, str, WarcRecord]]:
        """Objects the capture was to save, with their keys below the prefix, and the page
        that has them. A page saved again after an interruption brings nothing new."""
        seen = set()
        for record in self._pages():
            for info in parse_listing(self.index.body(record)).objects:
                rel = relative_key(info.key, self.ref.prefix)
                if info.key not in seen and not skip_reason(info, rel, self.opts, self.types):
                    yield info, rel, record
                seen.add(info.key)

    def _folder_id(self, prefix: str) -> str:
        return self.capture.ids.of("folder", folder_url(self.ref, prefix))

    def folders(self) -> Iterator[dict[str, Any]]:
        root = self.ref.prefix
        first = next(self._pages(), None)
        if first is None:
            return
        yield self._folder(root, None, first)
        made = {root}
        for _, rel, record in self._listed():
            parent = root
            for prefix in folders_of(rel, root):
                if prefix not in made:
                    made.add(prefix)
                    yield self._folder(prefix, self._folder_id(parent), record)
                parent = prefix

    def _folder(self, prefix: str, parent: str | None, record: WarcRecord) -> dict[str, Any]:
        return folder_entity(
            self.capture,
            self._folder_id(prefix),
            self.ref,
            prefix,
            parent=parent,
            warc_file=record.file,
            record_id=record.id,
        )

    def objects(self) -> Iterator[dict[str, Any]]:
        for info, rel, _ in self._listed():
            url = self.ref.object_url(info.key)
            answer = self.index.answer(url)
            if answer is None or not answer.ok:
                continue
            folder = [self.ref.prefix, *folders_of(rel, self.ref.prefix)][-1]
            yield file_entity(
                self.capture,
                self.capture.ids.of("file", url),
                self.ref,
                info,
                parent=self._folder_id(folder),
                etag=answered_etag(answer.header("etag")),
                md5=self.index.digests(answer)["md5"],
                body=self.files.body(
                    answer,
                    local_name(rel),
                    local_name(rel, shown_name),
                    mime=mime_of(answer.header("content-type")),
                ),
            )


__all__ = ["S3Normalizer"]
