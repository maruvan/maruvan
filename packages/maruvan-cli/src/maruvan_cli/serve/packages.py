"""The files of a package, the job log and the records of WARC files (FR-VIEW-60, FR-VIEW-61,
ADR-0044).

The pages get everything as data, also the HTML of a record, which they show as its source.
Pictures, films, sounds and downloads come from the server that has only files (:mod:`.opened`).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from maruvan_core.package_files import PackageFiles
from maruvan_core.records import Records
from maruvan_core.storage import Storage

from .failures import NotFound
from .models import (
    FileContent,
    PackageAbout,
    PackageLog,
    PackageLogQuery,
    RecordContentQuery,
    RecordDetail,
    RecordList,
    RecordListQuery,
    RecordQuery,
)
from .opened import FilesServer
from .trees import FileTrees


class Packages(FileTrees[PackageFiles]):
    PART = "package"

    def __init__(self, storage: Storage, locate: Callable[[str], Path], files: FilesServer) -> None:
        super().__init__(
            storage, locate, files, kind=PackageFiles, fits=lambda _: True, what="a package"
        )
        files.contents["record"] = self._payload

    def about(self, capture_id: str) -> PackageAbout:
        return PackageAbout.model_validate(self.use(capture_id, PackageFiles.about))

    def log(self, capture_id: str, query: PackageLogQuery) -> PackageLog:
        found = self.use(
            capture_id,
            lambda package: package.log(part=query.part, offset=query.offset, limit=query.limit),
        )
        if found is None:
            raise NotFound("the capture has no job log")
        return PackageLog.model_validate(found)

    def records(self, capture_id: str, query: RecordListQuery) -> RecordList:
        return RecordList.model_validate(
            self._ask(
                capture_id,
                query.file,
                lambda records: records.page(
                    query=query.q, kind=query.type, offset=query.offset, limit=query.limit
                ),
            )
        )

    def record(self, capture_id: str, query: RecordQuery) -> RecordDetail:
        found = self._ask(
            capture_id,
            query.file,
            lambda records: records.item(query.record, query=query.q, kind=query.type),
        )
        if found["size"]:
            key = quote(f"{found['offset']}:{query.file}", safe="")
            found["file_url"] = self.files.address(capture_id, "record", key, found["name"])
        else:
            found["file_url"] = None
        return RecordDetail.model_validate(found)

    def record_content(self, capture_id: str, query: RecordContentQuery) -> FileContent:
        return FileContent.model_validate(
            self._ask(capture_id, query.file, lambda records: records.content(query.record))
        )

    def _payload(
        self, capture_id: str, key: str, query: dict[str, list[str]]
    ) -> tuple[Path, str, str] | None:
        offset, _, file = unquote(key).partition(":")

        def work(package: PackageFiles) -> tuple[Path, str, str] | None:
            records = package.records(file)
            return None if records is None else records.payload(f"offset:{offset}")

        return self.use(capture_id, work)

    def _ask(
        self, capture_id: str, file: str, work: Callable[[Records], dict[str, Any] | None]
    ) -> dict[str, Any]:
        def inside(package: PackageFiles) -> dict[str, Any]:
            records = package.records(file)
            if records is None:
                raise NotFound("the package has no such file")
            found = work(records)
            if found is None:
                raise NotFound("the file has no such record")
            return found

        return self.use(capture_id, inside)


__all__ = ["Packages"]
