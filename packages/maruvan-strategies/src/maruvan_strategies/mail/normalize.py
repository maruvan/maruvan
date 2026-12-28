"""The normalizer of ``import.mail``: messages from their EML files (FR-ENT-07).

``raw/mail/`` has the folders and the messages in the order of the import, with the names and
marks they had in the source. Captures of Maruvan 0.1 do not have it: for them the same lines
come from the entities of the package. Every message is parsed again, and the links between
messages (threads, replies, copies) are found among all of them, as during the import.
"""

from __future__ import annotations

import posixpath
from collections import Counter
from collections.abc import Iterator
from typing import Any, ClassVar

from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION

from ..file_http import safe_filename, shown_name
from .message import ParsedMessage
from .storage import (
    FOLDERS,
    MESSAGES,
    MailState,
    attachment_id,
    attachments_of,
    folder_id,
    iter_entities,
    message_id,
    message_values,
    read_message,
)

Row = dict[str, Any]


class MailNormalizer:
    id: ClassVar[str] = "import.mail"
    version: ClassVar[str] = "1.1"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"import.mail"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        state = MailState(capture.tmp / "mail.sqlite")
        try:
            state.db.execute("BEGIN")
            root = _Mail(capture, state).read()
            state.db.execute("COMMIT")
            yield from iter_entities(capture, state.path, root)
        finally:
            state.close()


class _Mail:
    def __init__(self, capture: CaptureReader, state: MailState) -> None:
        self.capture = capture
        self.state = state
        extracted = capture.options.get("extract_attachments")
        self.files = set(capture.artifacts("mail/")) if extracted else set()
        # copies of a message share their native_id
        self.seen: Counter[tuple[str, str]] = Counter()

    def read(self) -> str:
        """The mail into the state; returns the entity of the root folder."""
        folders: dict[str, str] = {}
        for row in self._rows(FOLDERS, "folder"):
            path = row["path"]
            folders[path] = self.state.add_folder(
                path,
                folders[posixpath.dirname(path)] if path else None,
                row["title"],
                row["directory"].removeprefix("data/"),
                self._id("folder", folder_id(path)),
            )
        for row in self._rows(MESSAGES, "message"):
            self._message(row)
        return folders[""]

    def _rows(self, name: str, kind: str) -> Iterator[Row]:
        if self.capture.path(name).is_file():
            yield from (row for _, row in self.capture.rows(name))
            return
        for entity in self.capture.package_entities():
            if entity["kind"] == kind:
                yield _FROM_ENTITY[kind](entity)

    def _id(self, kind: str, native_id: str) -> str:
        nth = self.seen[kind, native_id]
        self.seen[kind, native_id] += 1
        return self.capture.ids.of(kind, native_id, nth)

    def _message(self, row: Row) -> None:
        local = row["file"].removeprefix("data/")
        parsed = read_message(self.capture.sound(local), row["size"])
        native = message_id(parsed.message_id, row["sha256"])
        self.state.reserve(
            row["source"], row["source"], row["folder"], local, self._id("message", native)
        )
        attachments = list(self._attachments(parsed, local, native))
        self.state.finish(row["source"], **message_values(parsed, row, attachments))

    def _attachments(self, parsed: ParsedMessage, local: str, message: str) -> Iterator[Row]:
        found = attachments_of(parsed, local)
        if any(safe_filename(one.name) != shown_name(one.name) for one in parsed.attachments):
            # up to 0.4 a file could have such a name in the package too
            older = list(attachments_of(parsed, local, shown_name))
            found = iter(older) if all(path in self.files for _, path, _ in older) else found
        for item, path, entry in found:
            if path in self.files and self.capture.file_info(path)["sha256"] == entry["sha256"]:
                native = attachment_id(message, item.name)
                entry.update(local=path, entity_id=self._id("file", native))
            yield entry


def _folder_row(entity: dict[str, Any]) -> Row:
    extra = entity["extra"]
    return {"path": extra["path"], "title": entity["title"], "directory": extra["local"]}


def _message_row(entity: dict[str, Any]) -> Row:
    extra, file = entity["extra"], entity["file"]
    return {
        "source": extra["source"],
        "folder": extra["folder"],
        "file": file["path"],
        "size": file["size"],
        "sha256": file["sha256"],
        "flags": extra.get("flags") or [],
        "mbox_from": extra.get("mbox_from"),
    }


_FROM_ENTITY = {"folder": _folder_row, "message": _message_row}


__all__ = ["MailNormalizer"]
