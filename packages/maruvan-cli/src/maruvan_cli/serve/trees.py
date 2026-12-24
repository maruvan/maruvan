"""Folders and files as a file manager, which the pages show themselves (FR-VIEW-30..33,
ADR-0042), the media library of a site, which has no folders (FR-VIEW-43, ADR-0043), and the
documents of a crawled site (ADR-0047).

Texts, Markdown documents and tables go to the pages as data. Pictures, films, sounds and
everything that is downloaded come from the server that has only files (:mod:`.opened`).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import quote, unquote

from maruvan_core.files import Files, has_documents, is_files
from maruvan_core.posts import is_posts
from maruvan_core.storage import Storage

from .failures import NotFound
from .models import (
    FileContent,
    FileContentQuery,
    FileDetail,
    FileFolders,
    FileFoldersQuery,
    FileItemQuery,
    FileList,
    FileListQuery,
    FilesAbout,
)
from .opened import FilesServer, Opened, add_addresses


class FileTrees[T: Files](Opened[T]):
    """What the file manager asks for, whatever its files are."""

    PART: ClassVar[str]
    """The second part of the addresses of the files."""

    def __init__(
        self,
        storage: Storage,
        locate: Callable[[str], Path],
        files: FilesServer,
        *,
        kind: type[T],
        fits: Callable[[Path], bool],
        what: str,
    ) -> None:
        super().__init__(storage, locate, files, kind=kind, fits=fits, what=what)
        # an id may be a path, and the parts of an address are divided by slashes
        files.contents[self.PART] = lambda capture_id, key, _: self.use(
            capture_id, lambda tree: tree.file(unquote(key))
        )

    def page(self, capture_id: str, query: FileListQuery) -> FileList:
        found = self.use(
            capture_id,
            lambda tree: tree.page(
                folder=query.folder,
                query=query.q,
                kind=query.type,
                sort=query.sort,
                reverse=query.reverse,
                offset=query.offset,
                limit=query.limit,
            ),
        )
        if found is None:
            raise NotFound("the capture has no such folder")
        for entry in found["entries"]:
            self._add_url(capture_id, entry)
        return FileList.model_validate(found)

    def folders(self, capture_id: str, query: FileFoldersQuery) -> FileFolders:
        return FileFolders.model_validate(
            self.use(capture_id, lambda tree: tree.folders(query.parent))
        )

    def item(self, capture_id: str, query: FileItemQuery) -> FileDetail:
        found = self.use(
            capture_id,
            lambda tree: tree.item(
                query.item, kind=query.type, sort=query.sort, reverse=query.reverse
            ),
        )
        if found is None:
            raise NotFound("the capture has no such file or folder")
        for entry in (found, *found["others"]):
            self._add_url(capture_id, entry)
        return FileDetail.model_validate(found)

    def content(self, capture_id: str, query: FileContentQuery) -> FileContent:
        found = self.use(capture_id, lambda tree: tree.content(query.item))
        if found is None:
            raise NotFound("the capture does not have this file")
        add_addresses(found["nodes"], lambda item: self._file(capture_id, item, "file"))
        return FileContent.model_validate(found)

    def _add_url(self, capture_id: str, entry: dict[str, Any]) -> None:
        saved = entry["state"] in ("saved", "record", "extra")
        entry["file_url"] = self._file(capture_id, entry["id"], entry["name"]) if saved else None

    def _file(self, capture_id: str, entity_id: str, name: str) -> str:
        return self.files.address(capture_id, self.PART, quote(entity_id, safe=""), name)


class Trees(FileTrees[Files]):
    PART = "saved"

    def __init__(self, storage: Storage, locate: Callable[[str], Path], files: FilesServer) -> None:
        super().__init__(
            storage,
            locate,
            files,
            kind=Files,
            fits=lambda capture: any(fits(capture) for fits in (is_files, is_posts, has_documents)),
            what="a folder or a file",
        )

    def about(self, capture_id: str) -> FilesAbout:
        return FilesAbout.model_validate(self.use(capture_id, Files.about))


__all__ = ["FileTrees", "Trees"]
