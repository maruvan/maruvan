"""Strategy ``import.mirror``: a website that HTTrack or wget saved as files (FR-IMP-07, ADR-0065).

The source is ``target.path``: the unpacked folder of the mirror. Its files go to ``data/files/``
with the folders they are in, the pages and the documents among them become entities. The
addresses come from the cache of HTTrack, from the comments that it puts into the pages, or from
the names of the files, and ``data/raw/mirror/files.jsonl`` says which. What the tool keeps for
itself, such as cookies and the log with its command line, is not copied. Nothing is sent over
the network. An interrupted import copies only the files that are missing yet.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from typing import Any, ClassVar
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from maruvan_core.context import JobContext
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import (
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
)
from maruvan_core.warc import mask_url

from ..formats import MIRROR_FORMATS, extra_schema
from ..tool_output.copies import Copies, times_of
from ..tool_output.wparc import source_path
from .entities import MirrorNormalizer, kind_of
from .httrack import read_log
from .sources import PAGE_NAMES, Mirror, mirror_of
from .survey import ABOUT, CACHE_COPY, FILES, LISTED, Survey


class ImportMirrorOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ImportMirror:
    id: ClassVar[str] = "import.mirror"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Импорт зеркала сайта",
        "en": "Website mirror import",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Импорт сайта, который HTTrack или wget сохранили как папку с файлами: файлы с "
            "контрольными суммами, исходные адреса, страницы и документы для поиска"
        ),
        "en": (
            "Import a website that HTTrack or wget saved as a folder with files: the files with "
            "checksums, their original addresses, pages and documents for the search"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Работает без сети, в том числе для сайтов, которых больше нет",),
        "en": ("Works without the network, for sites that are gone too",),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Это файлы, а не веб-архив: ответов сервера нет, ссылки в страницах HTTrack изменены",
        ),
        "en": (
            "These are files and no web archive: the answers of the server are not there, and "
            "HTTrack changed the links in the pages",
        ),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"export.mirror"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset()
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"page", "file"}),
        platform=None,
        extra_schema=extra_schema("import.mirror"),
        formats=MIRROR_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = ImportMirrorOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if candidate.resource_type != "export.mirror":
            return Assessment(applicable=False)
        return Assessment(
            applicable=True, rating=Rating(completeness=0.7, speed=1, reliability=0.95)
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        url = site_url(candidate)
        mirror = mirror_of(source_path(candidate, self.id), _host(url))
        survey = Survey.of(mirror, url)
        return {
            "site": mask_url(survey.start) if survey.start else None,
            "estimate": {
                "files": len(survey.items),
                "pages": sum(one.path.suffix.lower() in PAGE_NAMES for one in survey.items),
                "bytes": sum(one.path.stat().st_size for one in survey.items),
                "requests": 0,
            },
            "warnings": survey.warnings(),
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        url = site_url(candidate)
        mirror = mirror_of(source_path(candidate, self.id), _host(url))
        return MirrorImport(ctx, candidate, mirror, url).run()


def site_url(candidate: ResourceCandidate) -> str | None:
    """``target.url`` of the project, which tells the host and the scheme of a mirror that does
    not say them."""
    url = candidate.canonical_url
    return url if url.lower().startswith(("http://", "https://")) else None


def _host(url: str | None) -> str | None:
    return urlsplit(url).netloc.rpartition("@")[2] or None if url else None


class MirrorImport:
    def __init__(
        self, ctx: JobContext, candidate: ResourceCandidate, mirror: Mirror, url: str | None
    ) -> None:
        self.ctx = ctx
        self.package = ctx.require_package()
        self.url = mask_url(candidate.canonical_url)
        self.mirror = mirror
        self.survey = Survey.of(mirror, url)
        self.kinds: Counter[str] = Counter()
        self.addresses: Counter[str] = Counter()

    def run(self) -> RunOutput:
        survey = self.survey
        self.ctx.events.emit(
            "log",
            level="info",
            message=f"reading the mirror in {self.mirror.folder.name}: {len(survey.items)} files",
        )
        for warning in survey.warnings():
            self.ctx.events.warning(warning)
        copies = Copies(self.ctx)
        cache = survey.cache_file
        files = [(item.path, item.local) for item in survey.items]
        copies.need([*files, *([(cache, CACHE_COPY)] if cache is not None else [])])
        if cache is not None:
            copies.add(cache, CACHE_COPY, "application/zip", "raw")
        taken: list[str] = []
        self.package.save_file(FILES, self._rows(copies, taken))
        self.package.register(FILES, "raw", "application/jsonl")
        self._save_about()
        return self._output(copies, taken)

    def _rows(self, copies: Copies, taken: list[str]) -> Iterator[bytes]:
        """Copy every file, and a line for each. ``taken`` gets those that have no name."""
        items = self.survey.items
        for number, item in enumerate(items, 1):
            row = self.survey.row(item)
            saved = copies.add(item.path, item.local, row.get("mime"))
            if saved is None:
                taken.append(item.source)
                continue
            if "url" in row:
                row["url"] = mask_url(row["url"])
                self.addresses[row["address_from"]] += 1
            row |= {"path": f"data/{saved.local}", "size": saved.size, "sha256": saved.sha256}
            kind = kind_of(row)
            if kind is not None:
                self.kinds[kind] += 1
            yield json.dumps(row, ensure_ascii=False).encode() + b"\n"
            if number % 200 == 0 or number == len(items):
                self.ctx.events.progress(
                    "import", done=number, total=len(items), bytes_=copies.bytes
                )

    def _save_about(self) -> None:
        survey = self.survey
        log = read_log(self.mirror.folder) if self.mirror.kind == "httrack" else None
        about: dict[str, Any] = {
            "folder": self.mirror.folder.name,
            "tool": "httrack" if self.mirror.kind == "httrack" else None,
            "files": len(survey.items),
            "left_out": survey.left_out[:LISTED],
            "links": survey.links[:LISTED],
        }
        if log is not None:
            about["version"] = log.version
            about["launched"] = log.date
            about["urls"] = [mask_url(url) for url in log.urls[:LISTED]]
        if self.mirror.kind == "httrack":
            about["cache"] = {
                "file": survey.cache,
                "addresses": survey.asked,
                "failed": survey.failed,
                "missing": [mask_url(url) for url in survey.missing[:LISTED]],
            }
        text = json.dumps(about, ensure_ascii=False, indent=2)
        self.package.save_file(ABOUT, [text.encode() + b"\n"])
        self.package.register(ABOUT, "raw", "application/json")

    def _output(self, copies: Copies, taken: list[str]) -> RunOutput:
        survey = self.survey
        coverage: dict[str, Any] = {
            "complete": not taken,
            "addresses": dict(sorted(self.addresses.items())),
            "skipped": [{"reason": "name_taken", "count": len(taken)}] if taken else [],
            # the mirror may be older than the captures that the project has: nothing is gone
            # because it is not there
            "checked": [],
        }
        if survey.failed:
            coverage["failed_addresses"] = survey.failed
        if survey.missing:
            coverage["missing_files"] = len(survey.missing)
        written = times_of([item.path for item in survey.items])
        if written is not None:
            coverage["files_written"] = written
        return RunOutput(
            # read by the runner from the raw files above, after `run` has returned
            entities=MirrorNormalizer().normalize(CaptureReader.running(self.ctx, self.url)),
            stats={
                "entities": dict(sorted(self.kinds.items())),
                "files": len(survey.items) - len(taken),
                "pages": self.kinds["page"],
                "bytes": copies.bytes,
                "errors": len(taken),
            },
            coverage=coverage,
            status="partial" if taken else "complete",
            message=f"{len(taken)} files have the name of another one on this disk"
            if taken
            else None,
        )


__all__ = ["ImportMirror", "ImportMirrorOptions", "site_url"]
