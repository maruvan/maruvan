"""Strategy ``cms.wordpress.api``: a WordPress site through its REST API with wparc (catalog 1.3).

wparc runs as a separate process through the tool adapter (FR-STR-11, ADR-0009):

1. ``wparc ping DOMAIN`` checks ``/wp-json/``; a closed or missing API is a clear error.
2. ``wparc dump DOMAIN`` writes every public route as JSONL into
   ``data/raw/wparc/DOMAIN/data/`` (the native output, kept as it is).
3. The site is asked about the records that the captures before had and this one does not
   have (:mod:`.absent`), because a list of wparc does not prove that something was deleted.
4. ``wparc getfiles DOMAIN`` downloads the media files, in an incremental capture only those
   that no capture before has (:mod:`.unchanged`). It gets a copy of the media list in
   ``.tmp/`` with only the files that are wanted (``media_types``) and whose URL path is
   safe, so a hostile URL cannot make wparc write outside the capture; the files then move
   to ``data/files/`` in the structure of their URL paths.

Entities come from the JSONL files (:mod:`.entities`). Routes that answer 401 or 403 are
not public and are skipped; other failed routes and media files that were not saved make
the capture partial. An interrupted capture continues: finished steps are not repeated and
``getfiles`` skips the files it has. robots.txt does not apply to an API (ADR-0006).
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import mimetypes
import os
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from maruvan_core.context import JobContext
from maruvan_core.credentials import APP_PASSWORD, NAME_PATTERN, AppPassword
from maruvan_core.errors import MaruvanError, UsageError
from maruvan_core.normalize import CaptureReader
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import (
    NEEDS_INSTALL,
    NEEDS_NOTHING,
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
    Text,
)
from maruvan_core.tools import ToolMissing, ToolResult

from ..formats import WPARC_FORMATS, extra_schema
from .absent import NOT_LISTED, AbsentRecords
from .content import media_path, wparc_path
from .entities import KINDS, WordPressEntities
from .unchanged import EarlierRecords
from .wparc import (
    USER_AGENT,
    RouteLog,
    Site,
    Wparc,
    compact_password,
    failure,
    find_endless,
    netrc_file,
)

STATE_FILE = "wordpress.json"
WORK_DIR = "wparc-files"
"""``.tmp/wparc-files/``: the working folder of ``getfiles``, outside ``data/``."""
ESTIMATED_KINDS = ("posts", "pages", "media", "comments")
LOGIN_WARNING = (
    "the application password gives wparc the rights of its account: use a separate account "
    "with the least role that can read what is needed (FR-AUTH-08)"
)


class CmsWordpressApiOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    download_media: bool = Field(
        default=True,
        description="Download the media files the API lists (wparc getfiles) into files/.",
    )
    media_types: list[str] = Field(
        default_factory=list,
        description=(
            "MIME types of media files to download, as glob patterns such as 'image/*' or "
            "'application/pdf'. Empty downloads all."
        ),
    )
    page_size: int = Field(
        default=100, ge=1, le=100, description="Records per API request (per_page)."
    )
    timeout: int = Field(
        default=360, ge=1, le=3600, description="Seconds to wait for one API response."
    )
    retry_count: int = Field(default=5, ge=1, le=20, description="Attempts for one API page.")
    workers: int = Field(
        default=1,
        ge=1,
        le=8,
        description=(
            "API routes read in parallel (wparc 1.0.10 or later); never more than "
            "network.per_host_connections."
        ),
    )
    app_password: str | None = Field(
        default=None,
        pattern=rf"^{APP_PASSWORD}:{NAME_PATTERN}$",
        description=(
            "Login with a WordPress application password for data that is closed to "
            "anonymous readers: a reference app_password:NAME, also listed in credentials. "
            "The secret comes from the OS keyring, where `maruvan auth add app_password` "
            "saves it, or as LOGIN:PASSWORD from the environment variable MARUVAN_CRED_NAME; "
            "it never goes into the project. HTTPS only."
        ),
    )


@dataclass
class MediaSelection:
    items: list[tuple[str, str]] = field(default_factory=list)
    """``(source_url, files/… path)`` of the files to download."""
    skipped: Counter[str] = field(default_factory=Counter)
    unchanged: int = 0
    """Media whose files an earlier capture has."""


def is_wanted(item: Mapping[str, Any], types: Sequence[str]) -> bool:
    """Whether the project wants the file of a medium by its type."""
    mime = item.get("mime_type") if isinstance(item.get("mime_type"), str) else None
    mime = mime or mimetypes.guess_type(urlsplit(str(item.get("source_url"))).path)[0] or ""
    return not types or any(fnmatch.fnmatchcase(mime, pattern) for pattern in types)


def select_media(
    media_jsonl: Path, types: Sequence[str], unchanged: Collection[int] = ()
) -> MediaSelection:
    """The media files to give ``getfiles``: wanted types, safe URLs, each path once, and not
    the ``unchanged`` media by their numbers."""
    selection = MediaSelection()
    if not media_jsonl.is_file():
        return selection
    paths: set[str] = set()
    with media_jsonl.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if not isinstance(item, dict) or not isinstance(item.get("source_url"), str):
                continue
            url = item["source_url"]
            if not is_wanted(item, types):
                selection.skipped["media_types"] += 1
                continue
            rel = media_path(url)
            if rel is None:
                selection.skipped["unsafe_url"] += 1
                continue
            number = item.get("id")
            if isinstance(number, int) and number in unchanged:
                selection.unchanged += 1
                continue
            if rel in paths:
                continue  # sizes of one image or a copy listed twice: one file
            paths.add(rel)
            selection.items.append((url, rel))
    return selection


class StepState:
    """Finished steps of a capture in ``.tmp/wordpress.json``, for resuming (FR-JOB-06)."""

    def __init__(self, path: Path, resume: bool) -> None:
        self.path = path
        self.data: dict[str, Any] = {}
        if resume and path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                loaded = {}
            self.data = loaded if isinstance(loaded, dict) else {}

    def done(self, step: str) -> bool:
        return bool(self.data.get("steps", {}).get(step))

    def finish(self, step: str, **values: Any) -> None:
        self.data.setdefault("steps", {})[step] = True
        self.data.update(values)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)


def count_requests(counts: Mapping[str, int], opts: CmsWordpressApiOptions) -> int:
    """Requests for these numbers of records: the index, ping, list pages and files."""
    pages = sum(-(-count // opts.page_size) or 1 for count in counts.values())
    media = counts.get("media", 0) if opts.download_media else 0
    return 2 + pages + media


class CmsWordpressApi:
    id: ClassVar[str] = "cms.wordpress.api"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "WordPress через REST API",
        "en": "WordPress through the REST API",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Записи, страницы, комментарии, медиафайлы, авторы и рубрики WordPress через REST "
            "API инструментом wparc: родной JSONL, файлы медиа и сущности для просмотра"
        ),
        "en": (
            "WordPress posts, pages, comments, media, authors and taxonomies through the REST "
            "API with the wparc tool: native JSONL, media files and entities for viewing"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            (
                "Все записи, страницы, комментарии и медиа как данные JSON, без дублей из "
                "архивов по датам и меткам"
            ),
            "Быстрее веб-копии: сотня записей на запрос",
        ),
        "en": (
            (
                "All posts, pages, comments and media as JSON data, without the duplicates of "
                "date and tag archives"
            ),
            "Faster than a web copy: a hundred records per request",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Вид страниц не сохраняется: для него нужна веб-копия (web.site.http)",),
        "en": ("The look of the pages is not saved: a web copy (web.site.http) does that",),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"website.wordpress"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"resumable", "incremental"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ("tool:wparc",)
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset(
        {
            "network",
            "credentials:app_password",
            "credentials:client_cert",
        }
    )
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"account", "comment", "media", "page", "post", "taxonomy"}),
        platform="wordpress",
        extra_schema=extra_schema("cms.wordpress.api"),
        formats=WPARC_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = CmsWordpressApiOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        try:
            site = Site.from_url(candidate.canonical_url)
        except UsageError as exc:
            return Assessment(applicable=False, cons=[str(exc)])
        api_root = str(candidate.attributes.get("api_root") or site.api_root)
        problems: list[Text] = [*site.problems()]
        if urlsplit(api_root).path != "/wp-json/" and not problems:
            problems.append(f"the REST API lives at {api_root}: wparc reads only DOMAIN/wp-json/")
        rest = candidate.access.get("rest_api", "unknown")
        if rest == "disabled":
            problems.append("the REST API is disabled or closed by a security plugin")
        if problems:
            return Assessment(applicable=False, cons=problems)
        warnings: list[Text] = []
        status = Wparc.status()
        if not status.usable:
            warnings.append(status.message)
        else:
            warnings += Wparc(status.tool()).warnings()
        if rest != "enabled":
            warnings.append(
                {
                    "ru": ("Распознавание не подтвердило REST API: задание сначала его проверит"),
                    "en": "detection did not confirm the REST API; the run checks it first",
                }
            )
        estimate = {k: v for k, v in candidate.estimate.items() if k in ESTIMATED_KINDS}
        if estimate:
            estimate["requests"] = count_requests(estimate, CmsWordpressApiOptions())
        return Assessment(
            applicable=True,
            rating=Rating(
                completeness=0.9,
                speed=0.9,
                access=NEEDS_NOTHING if status.usable else NEEDS_INSTALL,
                reliability=0.9 if rest == "enabled" else 0.5,
            ),
            warnings=warnings,
            estimate=estimate,
            requires=list(self.requires),
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = CmsWordpressApiOptions.model_validate(options.model_dump())
        return await self._plan(ctx, Site.from_url(candidate.canonical_url), opts)

    async def _plan(
        self, ctx: JobContext, site: Site, opts: CmsWordpressApiOptions
    ) -> dict[str, Any]:
        """What a dry run says of the records of the API."""
        warnings = site.problems()
        status = Wparc.status()
        tool: dict[str, Any] = {"name": "wparc", "state": status.state, "version": status.version}
        if status.usable:  # the runner adds the message of a missing tool itself
            warnings += Wparc(status.tool()).warnings()
        warnings += self._login_problems(ctx, site, opts)
        counts, problem = await self._count(ctx, site)
        if problem:
            warnings.append(problem)
        requests = None if counts is None else count_requests(counts, opts)
        return {
            "site": site.origin,
            "api_root": site.api_root,
            "tool": tool,
            "estimate": {
                **(counts or {}),
                "requests": requests,
                "bytes": None,
            },
            "warnings": warnings,
        }

    async def _count(self, ctx: JobContext, site: Site) -> tuple[dict[str, int] | None, str | None]:
        return await count_records(ctx, site, ESTIMATED_KINDS)

    def _login_problems(
        self, ctx: JobContext, site: Site, opts: CmsWordpressApiOptions
    ) -> list[str]:
        if not opts.app_password:
            return []
        try:
            self._login(ctx, site, opts)
        except MaruvanError as exc:
            return [str(exc)]
        return [LOGIN_WARNING]

    @staticmethod
    def _login(ctx: JobContext, site: Site, opts: CmsWordpressApiOptions) -> AppPassword | None:
        if not opts.app_password:
            return None
        if not site.https:
            raise UsageError(
                f"an application password is sent only over HTTPS: the target is {site.origin}"
            )
        return ctx.credentials.app_password(opts.app_password, site.host)

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = CmsWordpressApiOptions.model_validate(options.model_dump())
        with self._capture(ctx, candidate, opts) as capture:
            return await capture.run()

    @contextmanager
    def _capture(
        self, ctx: JobContext, candidate: ResourceCandidate, opts: CmsWordpressApiOptions
    ) -> Iterator[WordpressCapture]:
        """The capture of the records, with the tool and the login it needs."""
        site = Site.from_url(candidate.canonical_url)
        problems = site.problems()
        if problems:
            raise UsageError("; ".join(problems))
        status = Wparc.status()
        if not status.usable:
            raise ToolMissing(status.message, tool="wparc")
        wparc = Wparc(status.tool())
        login = self._login(ctx, site, opts)
        if login is not None:
            ctx.events.warning(LOGIN_WARNING)
        for warning in wparc.warnings():
            ctx.events.warning(warning)
        package = ctx.require_package()
        with netrc_file(login, site.host) as netrc:
            capture = WordpressCapture(ctx, package, wparc, site, opts, login, netrc)
            try:
                yield capture
            except BaseException:
                capture.close()
                raise


async def count_records(
    ctx: JobContext, site: Site, kinds: Iterable[str]
) -> tuple[dict[str, int] | None, str | None]:
    """Records of these routes from ``X-WP-Total``, for the dry run; not recorded."""
    try:
        index = await ctx.http.fetch(site.api_root + "?_fields=name,namespaces")
    except MaruvanError as exc:
        return None, f"{site.api_root} does not answer: {exc}"
    if index.status != 200:
        return None, f"{site.api_root} answers HTTP {index.status}: the REST API may be closed"
    try:
        document = index.json()
    except ValueError:
        document = None
    if not isinstance(document, dict) or "wp/v2" not in (document.get("namespaces") or []):
        return None, f"{site.api_root} is not a WordPress REST API with wp/v2"
    counts: dict[str, int] = {}
    for kind in kinds:
        try:
            page = await ctx.http.fetch(f"{site.api_root}wp/v2/{kind}?per_page=1&_fields=id")
        except MaruvanError:
            continue
        total = page.headers.get("x-wp-total", "")
        if page.status == 200 and total.isdigit():
            counts[kind] = int(total)
    return counts, None


class WordpressCapture:
    """One run of the strategy: wparc steps, media files, entities."""

    def __init__(
        self,
        ctx: JobContext,
        package: PackageWriter,
        wparc: Wparc,
        site: Site,
        opts: CmsWordpressApiOptions,
        login: AppPassword | None,
        netrc: str,
    ) -> None:
        self.ctx = ctx
        self.package = package
        self.wparc = wparc
        self.site = site
        self.opts = opts
        self.login = login
        self.secrets = [login.password, compact_password(login)] if login is not None else []
        self.env = {
            "NETRC": netrc,
            "TQDM_DISABLE": "1",  # progress bars with \r would flood the log
            "PYTHONUNBUFFERED": "1",
            "PYTHONIOENCODING": "utf-8",
        }
        self.raw = wparc.tool.raw_dir(ctx)
        self.data_dir = self.raw / site.host / "data"
        self.state = StepState(package.tmp / STATE_FILE, ctx.resume)
        self.earlier: EarlierRecords | None = None
        """What an incremental capture compares with."""
        self.records = WordPressEntities(CaptureReader.running(ctx, site.url), site)

    def close(self) -> None:
        if self.earlier is not None:
            self.earlier.close()

    async def run(self) -> RunOutput:
        network = self.ctx.network
        if not self.state.done("ping"):
            result = await self.wparc.tool.run(
                ["ping", *self.wparc.common(self.site, network, self.opts.timeout)],
                self.ctx,
                env=self.env,
                secrets=self.secrets,
            )
            if not result.ok:
                raise self._failure(result, "ping")
            self.state.finish("ping")
        if not self.state.done("dump"):
            await self._dump()
        if not self.state.done("absent"):
            answers = await AbsentRecords(self.ctx, self.site, self.data_dir, self.login).ask()
            self.state.finish("absent", absent={"lines": answers.lines, "whole": answers.whole})
        if self.ctx.previous.incremental:
            self.earlier = EarlierRecords(self.ctx, KINDS, self._wants)
            self.records.unchanged = self.earlier
        media: dict[str, int] = {}
        if self.opts.download_media:
            media = self.state.data.get("media") or {}
            if not self.state.done("files"):
                media = await self._files()
        return self._output(media)

    def _wants(self, item: dict[str, Any]) -> bool:
        return self.opts.download_media and is_wanted(item, self.opts.media_types)

    def _failure(self, result: ToolResult, step: str) -> MaruvanError:
        proxied = self.ctx.http.proxied(self.site.origin)
        return failure(result, self.site, step, login=bool(self.secrets), proxied=proxied)

    async def _dump(self) -> None:
        args = ["dump", *self.wparc.common(self.site, self.ctx.network, self.opts.timeout)]
        args += [
            "--page-size",
            str(self.opts.page_size),
            "--retry-count",
            str(self.opts.retry_count),
        ]
        if self.wparc.newer:
            connections = int(self.ctx.network.get("per_host_connections") or 2)
            workers = min(self.opts.workers, connections)
            if workers < self.opts.workers:
                self.ctx.events.warning(
                    f"workers {self.opts.workers} capped at network.per_host_connections "
                    f"({connections})"
                )
            args += ["--index", "--workers", str(workers)]
        elif self.opts.workers > 1:
            self.ctx.events.warning(
                f"wparc {self.wparc.version} reads one route at a time: workers is ignored"
            )
        routes = RouteLog()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        result = await self._run_dump(args, routes)
        if not result.ok:
            raise self._failure(result, "dump")
        cut_short = routes.cut_short
        if cut_short:
            self.ctx.events.warning(f"wparc stopped before the last page of {_pages(cut_short)}")
        self.state.finish(
            "dump",
            routes={
                "total": routes.total,
                "dumped": len(routes.started),
                "closed": routes.closed,
                "failed": routes.failed,
                "cut_short": cut_short,
            },
        )

    async def _run_dump(self, args: list[str], routes: RouteLog) -> ToolResult:
        # without ``watch``: wparc writes a file when its route is done, so the pages of
        # RouteLog say more, and one progress does not replace the other all the time
        dump = self.wparc.tool.run(
            args,
            self.ctx,
            env=self.env,
            secrets=self.secrets,
            on_line=routes.handler(self.ctx),
        )
        if self.wparc.ends_repeats:
            return await dump
        try:
            async with asyncio.TaskGroup() as group:
                guard = group.create_task(
                    find_endless(self.ctx, self.wparc, self.site, routes, self.opts.page_size)
                )
                result = await dump  # an endless route cancels it, which stops wparc
                guard.cancel()
        except BaseExceptionGroup as failed:
            raise failed.exceptions[0] from None
        return result

    async def _files(self) -> dict[str, int]:
        """Download the media files that no earlier capture has."""
        listed = self.data_dir / "wp_v2_media.jsonl"
        unchanged = self.records.unchanged_files()
        selection = select_media(listed, self.opts.media_types, unchanged)
        if selection.unchanged:
            self.ctx.events.emit(
                "log",
                level="info",
                message=f"{selection.unchanged} media files did not change since the captures "
                f"before and are not downloaded; {len(selection.items)} are new or changed",
            )
        work = self.package.tmp / WORK_DIR
        files = work / self.site.host / "files"
        workers = self.wparc.getfiles_workers(self.ctx.network)
        if self.ctx.resume:
            _drop_newest(files, workers)  # a file cut by the interruption is fetched again
        data = self.package.data
        pending = [(url, rel) for url, rel in selection.items if not (data / rel).is_file()]
        listing = work / self.site.host / "data" / "wp_v2_media.jsonl"
        listing.parent.mkdir(parents=True, exist_ok=True)
        with listing.open("w", encoding="utf-8") as fh:
            for url, _ in pending:  # files moved before an interruption are not fetched again
                fh.write(json.dumps({"source_url": url}, ensure_ascii=False) + "\n")
        if pending:
            args = ["getfiles", self.site.host]
            if self.ctx.network.get("tls_verify") is False:
                args.append("--no-verify-ssl")
            if self.wparc.newer:
                args += ["--workers", str(workers)]
            log = RouteLog()
            result = await self.wparc.tool.run(
                args,
                self.ctx,
                cwd=work,
                env=self.env,
                secrets=self.secrets,
                on_line=log.handler(self.ctx),
                watch=files,
            )
            if not result.ok:
                self.ctx.events.warning(
                    f"wparc getfiles ended with exit code {result.returncode}; see {result.log}"
                )
        saved = missing = size = 0
        for url, rel in selection.items:
            target = data / rel
            source = work / self.site.host / (wparc_path(url) or rel)
            if not target.is_file() and source.is_file() and not source.is_symlink():
                self.package.move_file(rel, source)
            if target.is_file():
                saved += 1
                size += target.stat().st_size
                self.package.register(rel, "file", mimetypes.guess_type(rel)[0])
            else:
                missing += 1
        media = {
            "listed": len(selection.items) + selection.unchanged + sum(selection.skipped.values()),
            "selected": len(selection.items) + selection.unchanged,
            "saved": saved,
            "missing": missing,
            "bytes": size,
            **({"unchanged": selection.unchanged} if self.earlier is not None else {}),
            **{f"skipped_{reason}": count for reason, count in selection.skipped.items()},
        }
        if selection.skipped["unsafe_url"]:
            self.ctx.events.warning(
                f"{selection.skipped['unsafe_url']} media URLs were not downloaded: not http(s) "
                "or a path that leaves the folder"
            )
        self.state.finish("files", media=media)
        return media

    def _output(self, media: dict[str, int]) -> RunOutput:
        routes: dict[str, Any] = self.state.data.get("routes") or {}
        closed: dict[str, int] = routes.get("closed") or {}
        failed: dict[str, str] = routes.get("failed") or {}
        cut_short: dict[str, Sequence[int]] = routes.get("cut_short") or {}
        missing = int(media.get("missing", 0))
        absent: dict[str, Any] = self.state.data.get("absent") or {}
        lines: list[dict[str, str]] = absent.get("lines") or []
        not_listed = sum(line["reason"] == NOT_LISTED for line in lines)
        skipped: list[dict[str, Any]] = []
        if closed:
            skipped.append({"reason": "not_public", "count": len(closed), "routes": sorted(closed)})
        if failed:
            skipped.append(
                {"reason": "route_failed", "count": len(failed), "routes": sorted(failed)}
            )
        if cut_short:
            skipped.append(
                {"reason": "route_cut_short", "count": len(cut_short), "routes": sorted(cut_short)}
            )
        if missing:
            skipped.append({"reason": "media_not_saved", "count": missing})
        if not_listed:
            skipped.append({"reason": NOT_LISTED, "count": not_listed})
        for key in ("skipped_media_types", "skipped_unsafe_url"):
            if media.get(key):
                skipped.append({"reason": key.removeprefix("skipped_"), "count": media[key]})
        complete = not (failed or cut_short or missing or not_listed)
        counts: dict[str, int] = self.records.counts  # filled while the runner writes entities
        stats: dict[str, Any] = {
            "entities": counts,
            "routes": routes.get("dumped", 0),
            "routes_not_public": len(closed),
            "media_files": media.get("saved", 0),
            "bytes": media.get("bytes", 0),
            "errors": len(failed) + len(cut_short) + missing + not_listed,
        }
        problems = []
        if failed:
            problems.append(f"{len(failed)} API routes failed")
        if cut_short:
            problems.append(f"wparc stopped before the last page of {_pages(cut_short)}")
        if missing:
            problems.append(f"{missing} of {media.get('selected', 0)} media files were not saved")
        if not_listed:
            problems.append(f"{not_listed} records that the site shows are not in its lists")
        message = "; ".join(problems) + "; see data/logs/wparc.log" if problems else None
        environment: dict[str, Any] = {}
        if self.wparc.tool.version and self.wparc.tool.version.startswith("1.0."):
            environment["user_agent"] = USER_AGENT  # wparc sends its own (FR-TOOL-05)
        else:
            environment["user_agent"] = f"set by wparc {self.wparc.version}"
        coverage: dict[str, Any] = {"complete": complete, "skipped": skipped, "media": media}
        # no list is known to be whole; each record that was known has been asked about, or not
        coverage["checked"] = [] if absent.get("whole") else None
        return RunOutput(
            entities=self.records.entities(),
            checked=lines if self.earlier is None else self._lines(lines, self.earlier),
            stats=stats,
            coverage=coverage,
            status="complete" if complete else "partial",
            message=message,
            robots_policy=None,
            environment=environment,
            parent_capture_id=self.ctx.previous.parent,
            mode=self.ctx.previous.mode,
        )

    @staticmethod
    def _lines(answers: list[dict[str, str]], earlier: EarlierRecords) -> Iterable[dict[str, Any]]:
        """Read after the entities were made: those that did not change are lines then."""
        yield from answers
        yield from earlier.lines()
        earlier.close()


def _pages(cut_short: Mapping[str, Sequence[int]]) -> str:
    """``/wp/v2/media (page 2 of 5)`` for every route that was cut short."""
    return ", ".join(
        f"{route} (page {last} of {count})" for route, (last, count) in sorted(cut_short.items())
    )


def _drop_newest(folder: Path, count: int) -> None:
    """Remove the ``count`` newest files: the ones an interrupted download may have cut."""
    if not folder.is_dir():
        return
    found = [p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()]
    found.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
    for path in found[:count]:
        path.unlink(missing_ok=True)


__all__ = ["CmsWordpressApi", "CmsWordpressApiOptions", "MediaSelection", "select_media"]
