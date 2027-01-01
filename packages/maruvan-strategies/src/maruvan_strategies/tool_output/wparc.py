"""Strategy ``import.wparc``: a WordPress site that wparc saved (FR-IMP-04, ADR-0061).

The source is ``target.path``: the folder ``DOMAIN/`` of wparc, or one that has a single such
folder. ``data/`` goes to ``data/raw/wparc/<host>/data/`` byte for byte and ``files/`` to
``data/files/``, as ``cms.wordpress.api`` has them, and the code of that strategy makes the
entities. Nothing is sent over the network, and wparc is not needed.
"""

from __future__ import annotations

import json
import mimetypes
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

from maruvan_core.context import JobContext
from maruvan_core.errors import MaruvanError, UsageError
from maruvan_core.normalize import CaptureReader
from maruvan_core.package import fitted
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

from ..formats import WPARC_FORMATS, extra_schema
from ..wordpress.api import select_media
from ..wordpress.content import wparc_path
from ..wordpress.entities import FILES, PRIVATE_FIELDS, WordPressEntities, rendered
from ..wordpress.wparc import Site
from .copies import Copies, skipped_counts, times_of, write_skipped
from .sources import INDEX, Tree, json_object, output_of

RAW = "raw/wparc"
MEDIA = "wp_v2_media.jsonl"
ROUTES = {name.removesuffix(".jsonl"): name for names in FILES.values() for name in names}
"""The routes that the entities come from: ``wp_v2_posts`` and its file."""
_HOST = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)+|localhost")
_PUBLIC_STATES = frozenset({"publish", "inherit", "approved", "closed"})
_TEXT_TYPES = ("text/", "application/xhtml")
JSON_TYPES = {".jsonl": "application/jsonl", ".json": "application/json"}
SNIFFED = 512


class ImportWparcOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- the site ----------------------------------------------------------------------------------


def site_at(url: Any) -> Site | None:
    """The site of an address that a file has: nobody checked it."""
    if not isinstance(url, str) or "://" not in url:
        return None
    try:
        site = Site.from_url(url)
    except UsageError:
        return None
    return site if _HOST.fullmatch(site.host) else None


def described_site(data: Path) -> Site | None:
    """The site that ``wp-json.json`` names: the address people open, else that of WordPress."""
    about = json_object(data / INDEX) or {}
    return site_at(about.get("home")) or site_at(about.get("url"))


def site_of(folder: Path, url: str | None) -> Site:
    """The site of an output of wparc."""
    data = folder / "data"
    found = described_site(data) or site_at(url) or site_at(f"https://{folder.name.lower()}/")
    found = found or next(
        (site for name in ROUTES.values() if (site := _linked_site(data / name))), None
    )
    if found is None:
        raise UsageError(
            f"{folder} does not say which site it is of: write the address of the site into "
            "target.url of a project"
        )
    return found


def _linked_site(path: Path) -> Site | None:
    """The site that the first record of a route links to."""
    for item in _records(path):
        return site_at(item.get("link")) if item is not None else None
    return None


def site_title(folder: Path) -> str:
    return " ".join(rendered((json_object(folder / "data" / INDEX) or {}).get("name")).split())


def _records(path: Path) -> Iterator[dict[str, Any] | None]:
    """The records of a route; ``None`` for a line that is damaged."""
    if not path.is_file():
        return
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if line.strip():
                try:
                    item = json.loads(line)
                except (ValueError, RecursionError):
                    item = None
                yield item if isinstance(item, dict) else None


# --- a first look ------------------------------------------------------------------------------


@dataclass
class Survey:
    """What an output has, before a file is copied."""

    folder: Path
    raw: list[Path] = field(default_factory=list)
    """The files of ``data/``."""
    records: dict[str, int] = field(default_factory=dict)
    damaged: dict[str, int] = field(default_factory=dict)
    """Lines that are not JSON, by file."""
    private: int = 0
    """Records that only a login shows: drafts, or with the email of their author."""
    not_dumped: list[str] = field(default_factory=list)
    """Routes of the site that the output does not have."""
    media: list[tuple[str, str, Path | None]] = field(default_factory=list)
    """Address, place in the package and file of each medium in the list."""
    unsafe: int = 0
    others: list[tuple[Path, str]] = field(default_factory=list)
    """Files that no medium in the list names, and their places."""
    has_files: bool = False
    """Whether ``wparc getfiles`` ran: otherwise nobody asked for the files."""

    @classmethod
    def of(cls, folder: Path) -> Survey:
        found = cls(folder)
        tree = Tree(folder)
        data, files = folder / "data", folder / "files"
        found.raw = [path for path in tree.files(data) if path.parent == data]
        for route, name in ROUTES.items():
            for item in _records(data / name):
                counts = found.damaged if item is None else found.records
                counts[route] = counts.get(route, 0) + 1
                found.private += item is not None and is_private(item)
        routes = (json_object(data / INDEX) or {}).get("routes")
        if isinstance(routes, dict):
            found.not_dumped = [
                path
                for route, name in ROUTES.items()
                if (path := "/" + route.replace("_", "/")) in routes and not (data / name).is_file()
            ]
        found.has_files = files.is_dir() and not files.is_symlink()
        selection = select_media(data / MEDIA, ())
        found.unsafe = selection.skipped["unsafe_url"]
        known: set[Path] = set()
        for url, local in selection.items:
            place = tree.find(str(wparc_path(url)).split("/"))
            if place is not None and not place.is_file():
                place = None
            found.media.append((url, local, place))
            if place is not None:
                known.add(place)
        if found.has_files:
            found.others = [
                (path, fitted(path.relative_to(folder).as_posix()))
                for path in tree.files(files)
                if path not in known
            ]
        return found

    def to_copy(self) -> list[tuple[Path, str]]:
        return [(path, local) for _, local, path in self.media if path is not None] + self.others

    @property
    def missing(self) -> int:
        return sum(path is None for _, _, path in self.media) if self.has_files else 0

    def problems(self) -> list[str]:
        """What makes a capture partial, as far as the lists say it."""
        found = []
        if self.not_dumped:
            found.append(
                f"wparc did not save {', '.join(self.not_dumped)}: it was stopped, or the site "
                "refused them"
            )
        if self.damaged:
            files = ", ".join(ROUTES[route] for route in self.damaged)
            found.append(f"{sum(self.damaged.values())} damaged lines in {files}")
        return found

    def warnings(self) -> list[str]:
        found = []
        if self.media and not self.has_files:
            found.append(
                f"the output has no media files, only a list of {len(self.media)}: "
                "`wparc getfiles` did not run"
            )
        if self.private:
            found.append(
                f"{self.private} records have what only a login shows, such as drafts and emails: "
                "look at them before you share the capture"
            )
        if self.others:
            found.append(f"{len(self.others)} files are not in the list of media; they are saved")
        return found


def is_private(item: dict[str, Any]) -> bool:
    """Whether the record came from a dump with a login: the site shows it to nobody else."""
    status = item.get("status")
    return not PRIVATE_FIELDS.isdisjoint(item) or (
        isinstance(status, str) and status not in _PUBLIC_STATES
    )


def is_error_page(path: Path, local: str) -> bool:
    """Whether a page is in the place of a medium: wparc of 2022 saved every answer of a server,
    "not found" too, under the name of the file."""
    guessed = mimetypes.guess_type(local)[0]
    if guessed is None or guessed.startswith(_TEXT_TYPES):
        return False
    with path.open("rb") as stream:
        head = stream.read(SNIFFED).removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    return head.startswith((b"<!doctype html", b"<html"))


# --- the strategy ------------------------------------------------------------------------------


class ImportWparc:
    id: ClassVar[str] = "import.wparc"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Импорт вывода wparc",
        "en": "Import of wparc output",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": "Импорт сайта WordPress, который сохранил wparc: записи, медиафайлы, сущности",
        "en": "Import a WordPress site that wparc saved: records, media files, entities",
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Работает без сети, в том числе для сайтов, которых уже нет",),
        "en": ("Works without the network, for sites that are gone too",),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Только то, что сохранил wparc: вида страниц нет",),
        "en": ("Only what wparc saved: not the look of the pages",),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"export.wparc"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset()
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"account", "comment", "media", "page", "post", "taxonomy"}),
        platform="wordpress",
        extra_schema=extra_schema("import.wparc"),
        formats=WPARC_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = ImportWparcOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if candidate.resource_type != "export.wparc":
            return Assessment(applicable=False)
        return Assessment(
            applicable=True, rating=Rating(completeness=0.8, speed=1, reliability=0.95)
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        folder = output_of(source_path(candidate, self.id), "wparc")
        found = Survey.of(folder)
        files = found.to_copy()
        sizes = [path.stat().st_size for path in [*found.raw, *(path for path, _ in files)]]
        missing = [f"media files that the list has and the output not: {found.missing}"]
        return {
            "site": site_of(folder, candidate.canonical_url).origin,
            "estimate": {
                "records": sum(found.records.values()),
                "files": len(files),
                "bytes": sum(sizes),
                "requests": 0,
            },
            "warnings": [
                *found.problems(),
                *(missing if found.missing else []),
                *found.warnings(),
            ],
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        folder = output_of(source_path(candidate, self.id), "wparc")
        return WparcImport(ctx, candidate, folder).run()


def source_path(candidate: ResourceCandidate, strategy: str) -> Path:
    path = candidate.attributes.get("path")
    if not path:
        raise UsageError(
            f'{strategy} reads local files: set target.path (maruvan: "1.1") to the folder that '
            "the tool wrote"
        )
    return Path(str(path))


class WparcImport:
    def __init__(self, ctx: JobContext, candidate: ResourceCandidate, folder: Path) -> None:
        self.ctx = ctx
        self.folder = folder
        self.site = site_of(folder, candidate.canonical_url)
        self.url = mask_url(candidate.canonical_url)

    def run(self) -> RunOutput:
        self.ctx.events.emit(
            "log", level="info", message=f"reading the output of wparc of {self.site.origin}"
        )
        survey = Survey.of(self.folder)
        for warning in survey.warnings():
            self.ctx.events.warning(warning)
        copies = Copies(self.ctx)
        raw = [(path, fitted(f"{RAW}/{self.site.host}/data/{path.name}")) for path in survey.raw]
        copies.need([*raw, *survey.to_copy()])
        for path, local in raw:
            copies.add(path, local, JSON_TYPES.get(path.suffix), "raw")
        return self._output(survey, copies, *self._files(survey, copies))

    def _files(self, survey: Survey, copies: Copies) -> tuple[int, list[tuple[str, str, str]]]:
        """Copy the files; how many are saved, and the media that the output does not have."""
        saved = 0
        lost: list[tuple[str, str, str]] = []
        media = [*survey.media, *((None, local, path) for path, local in survey.others)]
        for number, (url, local, path) in enumerate(media, 1):
            reason = ""
            if path is None:
                reason = "missing" if survey.has_files else ""
            elif is_error_page(path, local):
                reason = "error_page"
            elif copies.add(path, local, mimetypes.guess_type(local)[0]) is None:
                reason = "name_taken"
            else:
                saved += 1
            if reason:
                lost.append((local, url or "", reason))
            if number % 200 == 0 or number == len(media):
                self.ctx.events.progress(
                    "import", done=number, total=len(media), bytes_=copies.bytes
                )
        return saved, lost

    def _output(
        self, survey: Survey, copies: Copies, saved: int, lost: list[tuple[str, str, str]]
    ) -> RunOutput:
        if lost:
            write_skipped(self.ctx, lost)
        skipped = skipped_counts(lost)
        if survey.not_dumped:
            skipped.append(
                {
                    "reason": "route_not_saved",
                    "count": len(survey.not_dumped),
                    "routes": survey.not_dumped,
                }
            )
        damaged = sum(survey.damaged.values())
        if damaged:
            skipped.append({"reason": "damaged", "count": damaged})
        if survey.media and not survey.has_files:
            skipped.append({"reason": "files_not_downloaded", "count": len(survey.media)})
        if survey.unsafe:
            skipped.append({"reason": "unsafe_url", "count": survey.unsafe})
        notes = survey.problems()
        if lost:
            notes.append(
                f"{len(lost)} media files are not in the output: see data/logs/skipped.tsv"
            )
        complete = not notes
        records = WordPressEntities(CaptureReader.running(self.ctx, self.url), self.site)
        coverage: dict[str, Any] = {
            "complete": complete,
            "site": self.site.origin,
            "media": {
                "listed": len(survey.media),
                "saved": saved,
                "not_listed": len(survey.others),
            },
            "skipped": skipped,
            # the output may be older than the captures that the project has: nothing is gone
            # because it is not there
            "checked": [],
        }
        if survey.private:
            coverage["private_records"] = survey.private
        written = times_of(survey.raw)
        if written is not None:
            coverage["files_written"] = written
        return RunOutput(
            entities=records.entities(),
            stats={
                "entities": records.counts,  # filled while the runner writes the entities
                "routes": len(survey.raw),
                "media_files": saved,
                "bytes": copies.bytes,
                "errors": len(lost) + damaged + len(survey.not_dumped),
            },
            coverage=coverage,
            status="complete" if complete else "partial",
            message="; ".join(notes) or None,
        )


class WparcOutputNormalizer:
    """``import.wparc``: the records as ``cms.wordpress.api`` makes them."""

    id: ClassVar[str] = "wparc.output"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"import.wparc"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        folders = [one for one in (capture.data / RAW).glob("*") if (one / "data").is_dir()]
        if len(folders) != 1:
            raise MaruvanError(f"data/{RAW} has no output of wparc")
        [folder] = folders
        site = described_site(folder / "data") or site_at(capture.url)
        if site is None or site.host != folder.name:
            site = Site.from_url(f"https://{folder.name}/")
        yield from WordPressEntities(capture, site).entities()


__all__ = [
    "ImportWparc",
    "ImportWparcOptions",
    "Survey",
    "WparcOutputNormalizer",
    "site_of",
    "site_title",
    "source_path",
]
