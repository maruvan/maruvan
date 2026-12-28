"""The normalizer of ``file.http``: the file from its WARC record (FR-ENT-07)."""

from __future__ import annotations

import posixpath
from collections import deque
from collections.abc import Iterator
from typing import Any, ClassVar

from maruvan_core.errors import MaruvanError
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION
from maruvan_core.warcindex import ANSWERS, WarcIndex

from .file_http import FileHttpOptions, file_entity, filename_from, mime_of, title_of
from .saved_files import SavedBody


class FileHttpNormalizer:
    id: ClassVar[str] = "file.http"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"file.http"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        with WarcIndex(capture) as index:
            # redirects and the parts of a resumed download come before the file itself
            last = deque(index.records(*ANSWERS), maxlen=1)
        if not last:
            raise MaruvanError("data/api/ has no record of the file")
        record = last[0]
        disposition = record.header("content-disposition")
        mime = mime_of(record.header("content-type"))
        local = next(iter(capture.artifacts("files/", role="file")), None)
        name = posixpath.basename(local) if local else filename_from(record.url, disposition)
        # a body with a content coding is decoded in files/: its digest is not that of WARC
        info = capture.file_info(local) if local else {}
        size, sha256 = info.get("size", record.size), info.get("sha256", record.sha256)
        body = SavedBody(local, size, mime, sha256, record.file, record.id)
        expected = capture.options_as(FileHttpOptions).expected_sha256
        yield file_entity(
            capture,
            capture.ids.of("file", record.url),
            record.url,
            status=record.status,
            redirects=(capture.manifest.get("coverage") or {}).get("redirects") or [],
            last_modified=record.header("last-modified"),
            title=title_of(name, record.url, disposition),
            body=body,
            checksum_match=None if expected is None else expected == body.sha256,
        )


__all__ = ["FileHttpNormalizer"]
