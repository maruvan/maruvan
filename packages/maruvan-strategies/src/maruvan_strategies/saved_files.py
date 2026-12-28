"""What the strategies that save files share: names under ``files/`` and file entities.

The crawl of a strategy and its normalizer (FR-ENT-07) build their entities with the same
functions, from a :class:`SavedBody`: the crawl gets it from what it has just written, the
normalizer from the WARC files (:mod:`maruvan_core.warcindex`) and the manifest.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Protocol

from maruvan_core.errors import MaruvanError
from maruvan_core.normalize import CaptureReader
from maruvan_core.warcindex import WarcRecord


class Owner(Protocol):
    """What an entity belongs to: the context of a running capture, or its reader."""

    @property
    def project_id(self) -> str: ...
    @property
    def capture_id(self) -> str: ...


@dataclass(frozen=True)
class SavedBody:
    """The body of a file: its copy under ``files/``, if there is one, and its record."""

    local: str | None
    """``files/…``; ``None`` when only WARC has the body."""
    size: int
    mime: str | None
    sha256: str
    warc_file: str
    """Name of the WARC file in ``data/api/``."""
    record_id: str

    def file_info(
        self, checksums: dict[str, str] | None = None, match: bool | None = None
    ) -> dict[str, Any] | None:
        """``file`` of the entity: ``checksums`` of the source, and whether they match."""
        if self.local is None:
            return None
        return {
            "path": f"data/{self.local}",
            "size": self.size,
            "mime": self.mime,
            "sha256": self.sha256,
            "source_checksums": checksums or {},
            "checksum_match": match,
        }


def entity(
    owner: Owner,
    entity_id: str,
    kind: str,
    native_id: str,
    *,
    platform: str | None,
    warc_file: str,
    record_id: str,
    **fields: Any,
) -> dict[str, Any]:
    """A file or a folder that a record in ``data/api/`` describes."""
    return {
        "id": entity_id,
        "project_id": owner.project_id,
        "kind": kind,
        "platform": platform,
        "native_id": native_id,
        "parent_id": None,
        "author": None,
        "created_at": None,
        "file": None,
        "raw_ref": {
            "capture_id": owner.capture_id,
            "artifact": f"data/api/{warc_file}",
            "locator": record_id,
        },
        "first_seen_capture_id": owner.capture_id,
        "last_seen_capture_id": owner.capture_id,
        "deleted_detected_at": None,
        **fields,
    }


def numbered_names(path: str) -> Iterator[str]:
    """``path``, then ``path`` with ``-1``, ``-2`` and so on before its extension: the names
    to try for a file whose own name is taken (FR-STO-12)."""
    yield path
    stem, dot, ext = path.rpartition(".")
    if not dot or "/" in ext:
        stem, ext = path, ""
    counter = 1
    while True:
        yield f"{stem}-{counter}.{ext}" if ext else f"{stem}-{counter}"
        counter += 1


class SavedFiles:
    """The files of a finished capture, for its normalizer.

    A response with its body says nothing about the copy in ``files/``. The copy has the name
    the strategy wanted, or the first of :func:`numbered_names` that was free, and the
    SHA-256 of the body in the manifest.
    """

    def __init__(self, capture: CaptureReader) -> None:
        self.capture = capture
        self.left = set(capture.artifacts("files/"))
        self.typed = set(capture.artifacts("files/", role="file"))
        # README and readme are one file on the disks of macOS and Windows
        self.names = {_folded(path) for path in self.left}

    def body(
        self, record: WarcRecord, desired: str, older: str, *, mime: str | None = None
    ) -> SavedBody:
        """The body of ``record``; ``desired`` is the name it would have if none was taken, and
        ``older`` the one that Maruvan up to 0.4 gave it (:func:`.file_http.shown_name`).

        The manifest has the MIME type of the copy. ``mime`` is for captures that Maruvan 0.1
        resumed: it forgot the role and the type of the files saved before the stop."""
        if record.stored_at is not None:
            local: str | None = record.stored_at
            self.left.discard(record.stored_at)
        elif self.capture.options.get("payload_policy") == "warc-only":
            local = None
        else:
            # no capture of today has a name that only the older rules allow
            local = self._take(older, record.sha256) or self._take(desired, record.sha256)
            if local is None:
                raise MaruvanError(
                    f"the package has no data/{desired} with SHA-256 {record.sha256}"
                )
        if local in self.typed:
            mime = self.capture.file_info(local)["mime"]
        return SavedBody(local, record.size, mime, record.sha256, record.file, record.id)

    def _take(self, desired: str, sha256: str) -> str | None:
        for name in numbered_names(desired):
            if _folded(name) not in self.names:
                return None
            if name in self.left and self.capture.file_info(name)["sha256"] == sha256:
                self.left.remove(name)
                return name
        raise AssertionError("numbered_names has no end")


def _folded(path: str) -> str:
    return unicodedata.normalize("NFC", path).casefold()


__all__ = ["Owner", "SavedBody", "SavedFiles", "entity", "numbered_names"]
