"""Folders and files as a file manager, which the pages show themselves (FR-VIEW-30..33,
ADR-0042).

Texts, Markdown documents and tables go to the pages as data. Pictures, films, sounds and
everything that is downloaded come from the server that has only files (:mod:`.opened`).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from maruvan_core.files import Files, is_files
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
from .opened import FilesServer, Opened


class Trees(Opened[Files]):
    def __init__(self, storage: Storage, locate: Callable[[str], Path], files: FilesServer) -> None:
        super().__init__(
            storage, locate, files, kind=Files, fits=is_files, what="a folder or a file"
        )
        files.contents["saved"] = lambda capture_id, entity_id, _: self.use(
            capture_id, lambda tree: tree.file(entity_id)
        )

    def about(self, capture_id: str) -> FilesAbout:
        return FilesAbout.model_validate(self.use(capture_id, Files.about))

    def page(self, capture_id: str, query: FileListQuery) -> FileList:
        found = self.use(
            capture_id,
            lambda tree: tree.page(
                folder=query.folder,
                query=query.q,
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
            lambda tree: tree.item(query.item, sort=query.sort, reverse=query.reverse),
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
        self._add_pictures(capture_id, found["nodes"])
        return FileContent.model_validate(found)

    def _add_url(self, capture_id: str, entry: dict[str, Any]) -> None:
        saved = entry["state"] == "saved"
        entry["file_url"] = self._file(capture_id, entry["id"], entry["name"]) if saved else None

    def _add_pictures(self, capture_id: str, nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            if node["kind"] == "image":
                node["file_url"] = self._file(capture_id, node["item"], "image")
            self._add_pictures(capture_id, node["children"])

    def _file(self, capture_id: str, entity_id: str, name: str) -> str:
        return self.files.address(capture_id, "saved", entity_id, name)


__all__ = ["Trees"]
