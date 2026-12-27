"""The normalizer of ``cloud.gdrive.public``: the inventory and the recorded answers of Drive
(FR-ENT-07).

``raw/gdrive/inventory.jsonl`` has the items in the order the crawl met them and what became
of each. The rest is in the WARC records: the listing that named an item first is its parent
and has its description and owners, the last answer to its download is its body.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlsplit

from maruvan_core.checked import SAME
from maruvan_core.errors import MaruvanError
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION
from maruvan_core.warcindex import ANSWERS, WarcIndex, WarcRecord

from ..saved_files import SavedBody
from .entities import (
    Child,
    Export,
    Item,
    Mode,
    body_mime,
    children_of_answer,
    children_of_page,
    document_entities,
    export_id,
    file_entity,
    folder_entity,
    split_errors,
    unsaved_entity,
)
from .links import DOC_KINDS, EXPORT_MIME, DriveLink
from .pages import parse_download_page, parse_folder_view
from .storage import INVENTORY, CloudGdrivePublicOptions

_FORMAT_OF = {mime: fmt for fmt, mime in EXPORT_MIME.items()}
_IN_PARENTS = re.compile(r"'([^']+)' in parents")
_API_FILE = re.compile(r"/files/([^/]+?)(/export)?$")
_WEB_EXPORT = re.compile(r"/d/([^/]+)/export(?:/([a-z]+))?$")


class GdriveNormalizer:
    id: ClassVar[str] = "cloud.gdrive"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"cloud.gdrive.public"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        with WarcIndex(capture) as index:
            yield from _Drive(capture, _Answers(index)).entities()


class _Answers:
    """The last answer to each question of the crawl: an interrupted one asks again."""

    def __init__(self, index: WarcIndex) -> None:
        self.index = index
        self.urls: dict[tuple[str, ...], str] = {}
        self.exports: dict[str, dict[str, str]] = {}
        """By document: the address of each format, in the order they were asked for."""
        for record in index.records(*ANSWERS):
            self._add(record.url)

    def _add(self, url: str) -> None:
        parts = urlsplit(url)
        query = {name: values[0] for name, values in parse_qs(parts.query).items()}
        if parts.path.endswith("/embeddedfolderview"):
            self.urls["folder", query.get("id", "")] = url
        elif parts.path.endswith("/download"):
            self.urls["file", query.get("id", "")] = url
        elif parts.path.endswith("/files") and (parent := _IN_PARENTS.search(query.get("q", ""))):
            self.urls["list", parent[1], query.get("pageToken", "")] = url
        elif match := _WEB_EXPORT.search(parts.path):
            self.exports.setdefault(match[1], {})[match[2] or query.get("format", "")] = url
        elif match := _API_FILE.search(parts.path):
            if match[2]:
                fmt = _FORMAT_OF.get(query.get("mimeType", ""), "")
                self.exports.setdefault(match[1], {})[fmt] = url
            else:
                self.urls["file" if query.get("alt") == "media" else "about", match[1]] = url

    def _answer(self, url: str | None) -> WarcRecord:
        record = self.index.answer(url) if url is not None else None
        if record is None or not record.ok:
            raise MaruvanError(f"data/api/ has no saved answer to {url or 'a request'}")
        return record

    def _text(self, record: WarcRecord) -> str:
        return self.index.body(record).decode("utf-8", errors="replace")

    def _document(self, record: WarcRecord) -> dict[str, Any]:
        document = json.loads(self._text(record))
        return document if isinstance(document, dict) else {}

    def about(self, drive_id: str) -> dict[str, Any] | None:
        """What the API said about the item of the link."""
        url = self.urls.get(("about", drive_id))
        return self._document(self._answer(url)) if url is not None else None

    def listing(
        self, folder: str, mode: Mode, *, follow_shortcuts: bool
    ) -> tuple[list[Child], int, dict[str, str]]:
        """The entries of a folder, the number of answers they came in and the first of them."""
        if mode == "web":
            record = self._answer(self.urls.get(("folder", folder)))
            page = parse_folder_view(self._text(record))
            if page is None:
                raise MaruvanError(f"{record.url}: the answer is not a Drive folder list")
            return children_of_page(page), 1, {"file": record.file, "response": record.id}
        children: list[Child] = []
        records: list[WarcRecord] = []
        token = ""
        while not records or token:
            records.append(self._answer(self.urls.get(("list", folder, token))))
            document = self._document(records[-1])
            children += children_of_answer(document, follow_shortcuts=follow_shortcuts)
            token = str(document.get("nextPageToken") or "")
        return children, len(records), {"file": records[0].file, "response": records[0].id}

    def file(self, drive_id: str) -> WarcRecord:
        record = self._answer(self.urls.get(("file", drive_id)))
        if self._is_page(record):  # "Download anyway" leads to an address of another form
            page = parse_download_page(self._text(record), record.url)
            if page.confirm_url is not None:
                record = self._answer(page.confirm_url)
        return record

    @staticmethod
    def _is_page(record: WarcRecord) -> bool:
        return (record.header("content-type") or "").startswith("text/html") and (
            "attachment" not in (record.header("content-disposition") or "").lower()
        )

    def export(self, drive_id: str, fmt: str) -> WarcRecord:
        return self._answer(self.exports[drive_id][fmt])


class _Drive:
    def __init__(self, capture: CaptureReader, answers: _Answers) -> None:
        self.capture = capture
        self.answers = answers
        self.opts = capture.options_as(CloudGdrivePublicOptions)
        self.mode: Mode = capture.manifest["coverage"]["mode"]
        self.places: dict[str, tuple[str | None, dict[str, str], dict[str, Any]]] = {}
        """By item: the entity of its folder, the listing that named it first and what the
        listing says about it that the inventory does not have."""

    def entities(self) -> Iterator[dict[str, Any]]:
        for line, row in self.capture.rows(INVENTORY):
            item = self._item(line, row)
            state = str(row["state"])
            if state in ("queued", SAME):
                continue  # a limit stopped the capture before its turn, or an earlier one has it
            if state != "done":
                yield unsaved_entity(self.capture, item, self.mode, state, row["reason"])
            elif item.kind == "folder":
                yield self._folder(item)
            elif item.gkind in DOC_KINDS:
                yield from self._document(item, row)
            else:
                yield self._file(item, row)

    def _item(self, line: int, row: dict[str, Any]) -> Item:
        drive_id, gkind = str(row["drive_id"]), str(row["kind"])
        if line == 1:
            self.places[drive_id] = (None, {}, self._about_start())
        if drive_id not in self.places:
            raise MaruvanError(f"data/{INVENTORY}, line {line}: no listing has {drive_id}")
        parent, listing, info = self.places[drive_id]
        link = DriveLink.from_url(row["url"])
        kind = "folder" if gkind == "folder" else "file"
        return Item(
            id=line,
            drive_id=drive_id,
            kind=kind,
            gkind=gkind,
            name=row["name"],
            rel=row["path"],
            depth=0,
            parent_entity=parent,
            entity_id=self.capture.ids.of(kind, drive_id),
            resource_key=link.resource_key if link is not None else None,
            mime=row["mime_type"],
            size=row["size"],
            checksums=row["drive_checksums"],
            created=row["created"],
            modified=row["modified"],
            info=info,
            attempts=0,
            listing=listing,
        )

    def _about_start(self) -> dict[str, Any]:
        link = DriveLink.from_url(self.capture.url)
        document = self.answers.about(link.id) if link is not None else None
        return Child.from_api(document, follow_shortcuts=True).info if document else {}

    def _folder(self, folder: Item) -> dict[str, Any]:
        children, pages, listing = self.answers.listing(
            folder.drive_id, self.mode, follow_shortcuts=self.opts.follow_shortcuts
        )
        for child in children:
            self.places.setdefault(child.drive_id, (folder.entity_id, listing, child.info))
        return folder_entity(self.capture, folder, self.mode, len(children), pages, listing)

    def _body(
        self, item: Item, row: dict[str, Any], n: int, record: WarcRecord, fmt: str | None = None
    ) -> SavedBody:
        """The ``n``-th body of an item: the inventory has no files under ``warc-only``."""
        local = None
        if files := row["files"]:
            local = str(files[n]["path"]).removeprefix("data/")
            if self.capture.file_info(local)["sha256"] != record.sha256:
                raise MaruvanError(f"data/{local} is not what the record {record.id} has")
        mime = body_mime(record.header("content-type"), item, fmt)
        return SavedBody(local, record.size, mime, record.sha256, record.file, record.id)

    def _file(self, item: Item, row: dict[str, Any]) -> dict[str, Any]:
        record = self.answers.file(item.drive_id)
        computed = self.answers.index.digests(record) if item.checksums else {}
        body = self._body(item, row, 0, record)
        return file_entity(self.capture, item, self.mode, body, computed)

    def _document(self, item: Item, row: dict[str, Any]) -> list[dict[str, Any]]:
        errors = split_errors(row["reason"])
        formats = [fmt for fmt in self.answers.exports.get(item.drive_id, {}) if fmt not in errors]
        if not formats:
            raise MaruvanError(f"data/api/ has no export of {item.url}")
        exports = [
            Export(fmt, self._body(item, row, n, self.answers.export(item.drive_id, fmt), fmt))
            for n, fmt in enumerate(formats)
        ]
        ids = [self.capture.ids.of("file", export_id(item, fmt)) for fmt in formats[1:]]
        return document_entities(self.capture, item, self.mode, exports, errors, ids)


__all__ = ["GdriveNormalizer"]
