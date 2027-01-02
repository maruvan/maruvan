"""Strategy ``web.site.browsertrix``: a large site in Browsertrix Crawler (ADR-0005, ADR-0068).

The crawler runs in a container of Docker or Podman, from an image that is fixed by its digest.
Maruvan works out the scope, the start URLs and the rules (:mod:`.settings`), starts it, and makes
the capture from what it leaves (:mod:`.result`).

Its working folder is ``.tmp/browsertrix/``, where it saves its queue every minute: an interrupted
capture goes on from there.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from copy import copy
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ByteSize, ConfigDict, Field, field_validator

from maruvan_core.containers import HOST_NAMES
from maruvan_core.context import JobContext
from maruvan_core.errors import (
    Blocked,
    ConnectionLost,
    MaruvanError,
    Unavailable,
    Unreachable,
    UsageError,
)
from maruvan_core.gate import Gate
from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import (
    NEEDS_INSTALL,
    NEEDS_NOTHING,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
    Text,
)
from maruvan_core.tools import Tool, ToolFailed, ToolMissing, ToolResult, find_tool
from maruvan_core.warc import mask_url, mask_urls_in_text, mask_written_url
from maruvan_core.web import WebIndex

from ..external_tools import BROWSERTRIX
from ..formats import BROWSERTRIX_FORMATS, extra_schema
from ..web_site_http import (
    PLATFORM_NOTE,
    Crawl,
    Scope,
    WebSiteHttp,
    WebSiteHttpOptions,
    _known,
    needs_browser,
)
from ..webarchive.entities import WebArchiveEntities
from ..webarchive.state import saved_entities
from .expressions import javascript
from .result import LISTS, RAW, SKIPPED, SOURCE, CrawlState, Site, take_warcs
from .settings import (
    COLLECTION,
    GATE,
    SETTINGS,
    WORK,
    Pace,
    Planner,
    arguments,
    http_options,
    inside,
    refuse,
    settings,
)

LARGE_SITE = 10_000
"""More pages than this, and the site is for this crawler (ADR-0005)."""
SECONDS_PER_PAGE = 6.0
"""What a page takes with the default behaviors, besides the pause after it."""
REFUSALS = frozenset({401, 403, 429, 451})
LOST_NAMED = 3
"""How many lost files the warning names."""
Behavior = Literal["autoplay", "autofetch", "autoscroll", "autoclick", "siteSpecific"]
BEHAVIORS: tuple[Behavior, ...] = ("autoplay", "autofetch", "autoscroll", "siteSpecific")

# the exit codes of the crawler (its src/util/constants.ts), and of the engine from 125 on
ALL_SKIPPED, NO_SPACE, NO_PAGES = 2, 3, 9
CRASHED, INTERRUPTED, FORCED = 10, 11, 13
SIZE, TIME, DISK, RATE_LIMITED, PROXY = 14, 15, 16, 18, 21
ENGINE_ERROR, KILLED = 125, 137
LIMITS = {SIZE: "max_bytes", TIME: "max_duration"}
AGAIN = "run the same command again to continue"


def _same(name: str) -> Any:
    """An option of ``web.site.http`` that means the same here."""
    return copy(WebSiteHttpOptions.model_fields[name])


class WebSiteBrowsertrixOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Scope = _same("scope")
    seeds: list[str] = _same("seeds")
    seeds_file: str | None = _same("seeds_file")
    include: list[str] = _same("include")
    exclude: list[str] = _same("exclude")
    max_depth: int = _same("max_depth")
    max_pages: int = _same("max_pages")
    max_bytes: ByteSize = _same("max_bytes")
    max_duration: str = _same("max_duration")
    use_sitemaps: bool = _same("use_sitemaps")
    ignore_sets: list[str] = _same("ignore_sets")
    crawl_profile: str = _same("crawl_profile")
    concurrency: int = Field(
        default=2, ge=1, le=8, description="Browser windows that open pages at the same time."
    )
    hash_routes: bool = Field(
        default=False,
        description=(
            "Take addresses such as /#/about and /#!/news as pages of their own. On by itself "
            "when the start URL is such an address."
        ),
    )
    behaviors: list[Behavior] = Field(
        default=list(BEHAVIORS),
        description=(
            "What is done on each page: autoplay (start video and audio), autofetch (images for "
            "other screens), autoscroll, autoclick (click what may open something), siteSpecific "
            "(steps for social networks that the crawler knows)."
        ),
    )
    behavior_timeout: int = Field(
        default=90, ge=1, le=3600, description="Seconds that the behaviors take on a page at most."
    )
    page_timeout: int = Field(
        default=90, ge=1, le=600, description="Seconds to wait until a page is loaded."
    )
    wait_after_load: int = Field(
        default=0, ge=0, le=600, description="Seconds to wait on a loaded page before the rest."
    )
    block_ads: bool = Field(default=False, description="Do not load advertising.")

    @field_validator("include", "exclude")
    @classmethod
    def _readable(cls, value: list[str]) -> list[str]:
        for pattern in value:
            javascript(pattern)  # a ValueError says what the crawler cannot read
        return value

    @field_validator("ignore_sets")
    @classmethod
    def _known_sets(cls, value: list[str]) -> list[str]:
        return WebSiteHttpOptions._known_sets(value)

    @field_validator("crawl_profile")
    @classmethod
    def _known_profile(cls, value: str) -> str:
        return WebSiteHttpOptions._known_profile(value)


class WebSiteBrowsertrix(WebSiteHttp):
    id: ClassVar[str] = "web.site.browsertrix"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Веб-копия сайта (Browsertrix Crawler)",
        "en": "Website copy (Browsertrix Crawler)",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Обход сайта программой Browsertrix Crawler в контейнере Docker или Podman: каждая "
            "страница открывается в браузере, прокручивается и проигрывает видео; WARC в "
            "раскладке WACZ"
        ),
        "en": (
            "Crawl a website with Browsertrix Crawler in a container of Docker or Podman: each "
            "page is opened in a browser, scrolled, and plays its videos; WARC with a WACZ layout"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Лучше всех сохраняет сложные сайты на JavaScript, видео и бесконечные ленты",
            "Рассчитан на десятки тысяч страниц",
        ),
        "en": (
            "The best copy of difficult JavaScript sites, of videos and endless feeds",
            "Made for tens of thousands of pages",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Нужен Docker или Podman и образ: загрузка около 1 ГБ, на диске около 3 ГБ",
            "Не проверяет сертификаты сайтов, входа по учётной записи нет",
        ),
        "en": (
            "Needs Docker or Podman and an image: a download of about 1 GB, about 3 GB on the disk",
            "Does not check the certificates of sites, and has no login",
        ),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"website"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {"warc_output", "resumable", "needs_docker"}
    )
    requires: ClassVar[tuple[str, ...]] = (f"tool:{BROWSERTRIX.name}",)
    permissions: ClassVar[frozenset[str]] = frozenset({"network", "docker"})
    adjustable_options: ClassVar[frozenset[str]] = frozenset(
        {"concurrency", "max_bytes", "max_duration"}
    )
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"page", "file"}),
        platform=None,
        extra_schema=extra_schema("web.site.browsertrix"),
        formats=BROWSERTRIX_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = WebSiteBrowsertrixOptions
    disallowed_note: ClassVar[str] = (
        "robots.txt disallows the start URL: the capture will not open it, unless the project "
        "says network.robots_policy: ignore (ADR-0006)"
    )

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        cons: list[Text] = []
        warnings: list[Text] = []
        access = NEEDS_INSTALL
        pages = _known(candidate, "pages") or 0
        if candidate.resource_type != "website":  # a platform: its API saves the sources
            rating = {"completeness": 0.5, "speed": 0.05, "reliability": 0.55}
            cons.append(PLATFORM_NOTE)
        elif needs_browser(candidate) and pages > LARGE_SITE:
            rating = {"completeness": 0.95, "speed": 0.15, "reliability": 0.8}
            # only here the answer changes the recommendation: an engine that hangs takes long
            status = find_tool(BROWSERTRIX)
            if status.usable:
                access = NEEDS_NOTHING
            else:
                warnings.append(
                    {
                        "ru": (
                            f"Сайт больше {LARGE_SITE} страниц: лучше всего его сохранит "
                            "Browsertrix Crawler, но он не готов к работе. Проверьте командой "
                            f"maruvan tools status {BROWSERTRIX.name}"
                        ),
                        "en": (
                            f"The site has more than {LARGE_SITE} pages: Browsertrix Crawler "
                            "would save it best, but it is not ready. Check with maruvan tools "
                            f"status {BROWSERTRIX.name}"
                        ),
                    }
                )
        elif needs_browser(candidate):
            rating = {"completeness": 0.9, "speed": 0.1, "reliability": 0.7}
        else:
            rating = {"completeness": 0.8, "speed": 0.05, "reliability": 0.7}
            cons.append(
                {
                    "ru": "Сайт без JavaScript HTTP-обход сохранит не хуже и быстрее",
                    "en": "A site without JavaScript is saved equally well over HTTP, and faster",
                }
            )
        return Assessment(
            applicable=True,
            rating=Rating(access=access, **rating),
            cons=cons,
            warnings=warnings,
            requires=list(self.requires),
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = _options(options)
        refuse(ctx.network or {}, self.crawl(ctx, candidate, options).start_urls())
        plan = await super().estimate(ctx, candidate, options)
        warnings: list[str] = plan["warnings"]
        status = find_tool(BROWSERTRIX)
        engine = status.engine.software() if status.engine is not None else None
        plan["crawler"] = {"name": BROWSERTRIX.name, "version": status.version, "engine": engine}
        if not status.usable:
            warnings.append(f"the capture cannot start yet: {status.message}")
        pages = plan["estimate"]["pages"]
        if pages is not None:
            count = min(pages, opts.max_pages)
            pace = Pace.of(ctx.network or {}, opts.concurrency, 0.0)
            hours = count * (SECONDS_PER_PAGE + pace.delay) / pace.workers / 3600
            if hours >= 1:
                warnings.append(f"a browser needs about {hours:.0f} hours for {count} pages")
        return plan

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        planner = self.crawl(ctx, candidate, options, dry_run=True)
        refuse(ctx.network or {}, planner.start_urls())
        status = find_tool(BROWSERTRIX)
        if not status.usable:
            raise ToolMissing(
                f"{self.id} cannot start: {status.message}; check with "
                f"`maruvan tools status {BROWSERTRIX.name}`",
                tool=BROWSERTRIX.name,
            )
        return await Run(ctx, candidate, _options(options), status.tool(), planner).run()

    def crawl(
        self,
        ctx: JobContext,
        candidate: ResourceCandidate,
        options: BaseModel,
        *,
        dry_run: bool = False,
    ) -> Planner:
        opts = _options(options)
        return Planner(ctx, candidate, http_options(opts), hash_routes=opts.hash_routes)


def _options(options: BaseModel) -> WebSiteBrowsertrixOptions:
    return WebSiteBrowsertrixOptions.model_validate(options.model_dump(exclude_unset=True))


# --- one run --------------------------------------------------------------------------------


@dataclass
class Listener:
    """What the crawler says: a line of JSON for everything that it does."""

    ctx: JobContext
    errors: list[str] = field(default_factory=list)
    other: list[str] = field(default_factory=list)
    """Lines of the container engine."""
    limit_hit: bool = False

    def __call__(self, stream: str, line: str) -> None:
        try:
            said = json.loads(line) if line.startswith("{") else None
        except ValueError:
            said = None
        if not isinstance(said, dict):
            if line.strip():
                self.other.append(line.strip())
                del self.other[:-20]
            return
        details = said.get("details")
        details = details if isinstance(details, dict) else {}
        if said.get("context") == "crawlStatus" and "crawled" in details:
            limit = details.get("limit")
            self.limit_hit |= isinstance(limit, dict) and bool(limit.get("hit"))
            pages = details.get("pendingPages")
            self.ctx.events.progress(
                "crawl",
                done=_number(details.get("crawled")),
                total=_number(details.get("total")),
                current=_address(pages[0]) if isinstance(pages, list) and pages else None,
            )
        elif said.get("logLevel") in ("error", "fatal", "interrupt"):
            about = next((details[k] for k in ("error", "msg", "message", "e") if k in details), "")
            self.errors.append(f"{said.get('message')}{f' ({about})' if about else ''}"[:500])
            del self.errors[:-20]

    @property
    def last(self) -> str:
        """The last error, for a person."""
        said = self.errors or self.other
        return mask_urls_in_text(said[-1]) if said else ""


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) else None


def _address(pending: Any) -> str | None:
    """The address of a page that is open now: the crawler gives it as JSON in JSON."""
    try:
        page = json.loads(pending) if isinstance(pending, str) else pending
    except ValueError:
        return None
    url = page.get("url") if isinstance(page, dict) else None
    return mask_written_url(url) if isinstance(url, str) else None


class Run:
    def __init__(
        self,
        ctx: JobContext,
        candidate: ResourceCandidate,
        opts: WebSiteBrowsertrixOptions,
        tool: Tool,
        planner: Planner,
    ) -> None:
        self.ctx = ctx
        self.candidate = candidate
        self.opts = opts
        self.tool = tool
        self.planner = planner
        self.package = ctx.require_package()
        self.work = self.package.tmp / "browsertrix"
        self.site = Site(self.work / "collections" / COLLECTION)
        self.plan_file = self.work / "plan.json"
        """What the first run worked out, for those that continue it."""
        self.end_file = self.work / "end.json"
        """How the crawl ended: a run that was killed after that does not crawl again."""

    async def run(self) -> RunOutput:
        self.work.mkdir(parents=True, exist_ok=True)
        resumed = self.plan_file.is_file()
        if not resumed:
            await self._prepare()
        plan = json.loads(self.plan_file.read_text(encoding="utf-8"))
        if not self.end_file.is_file():
            stopped_by = await self._crawl(plan, resumed=resumed)
            self.end_file.write_text(json.dumps({"stopped_by": stopped_by}), encoding="utf-8")
        end = json.loads(self.end_file.read_text(encoding="utf-8"))
        return self._output(plan, end["stopped_by"], torn=self.ctx.resume)

    # --- before the crawl -------------------------------------------------------------------

    async def _prepare(self) -> None:
        """Ask the site itself what the rules of the crawl depend on, and write them down."""
        plan = self.planner
        for seed in plan.start_urls():
            await self._check_robots(plan, seed)
        end = await plan.follow_start()
        # the crawler does not check certificates: this request was the only one that did
        if isinstance(plan.start_failure, Unreachable) and not inside(plan):
            raise plan.start_failure
        made = settings(plan, self.opts, end)
        (self.work / SETTINGS).write_text(  # JSON is YAML too
            json.dumps(made, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        about = {
            "scope": plan.scope,
            "robots_policy": plan.robots_policy,
            "crawl_delay": plan.crawl_delay(plan.first_seed),
            "crawl_profile": plan.cms.profile.id if plan.cms is not None else None,
            "first_seed": plan.first_seed,
            "inside": inside(plan),
        }
        self.plan_file.write_text(json.dumps(about), encoding="utf-8")
        self.ctx.events.emit(
            "log",
            level="info",
            message=(
                f"crawling {mask_url(plan.first_seed)} with {self.tool.name} {self.tool.version} "
                f"(scope {plan.scope}, robots {plan.robots_policy}; limits: "
                f"{self.opts.max_pages} pages, "
                f"{self.opts.max_bytes.human_readable(decimal=True, separator=' ')}, "
                f"{self.opts.max_duration})"
            ),
        )

    async def _check_robots(self, plan: Crawl, seed: str) -> None:
        await plan.robots_for(seed)
        if plan.allowed(seed, "page"):
            return
        refused = plan.robots_refusal(seed)
        if refused is not None:
            refused.nothing_saved = True
            raise refused
        raise UsageError(
            f"robots.txt disallows {mask_url(seed)}: start at a page that it allows, or set "
            "network.robots_policy: ignore (ADR-0006)"
        )

    # --- the crawl --------------------------------------------------------------------------

    async def _crawl(self, plan: dict[str, Any], *, resumed: bool) -> str | None:
        """Run the crawler. Returns the limit that ended the crawl, if one did."""
        state = self.site.saved_state() if resumed else None
        if resumed:
            self.ctx.events.emit(
                "log",
                level="info",
                message="resuming the crawl from its saved queue"
                if state is not None
                else "the interrupted crawl saved no queue: it starts again",
            )
        file = state if state is not None else self.work / SETTINGS
        pace = Pace.of(self.ctx.network or {}, self.opts.concurrency, plan["crawl_delay"])
        public = not plan["inside"]
        listener = Listener(self.ctx)
        # the computer of the user is no site: the gate does not lead a page there either
        names = {name: "127.0.0.1" for name in HOST_NAMES}
        async with Gate(self.ctx.network, public=public, names=names) as gate:
            args, hosts, secrets = arguments(
                self.ctx,
                self.opts,
                pace,
                f"{WORK}/{file.relative_to(self.work).as_posix()}",
                public=public,
                gate=await self._counted(gate),
            )
            result = await self.tool.run_container(
                args,
                self.ctx,
                name=container_name(self.ctx.capture_id),
                folders={self.work: WORK},
                hosts=hosts,
                secrets=secrets,
                on_line=listener,
            )
        error = self._error(result, listener)
        if error is not None:
            error.nothing_saved = not self.site.has_pages()
            raise error
        start = self.site.refused_start()
        if start is not None:  # FR-JOB-15: a page that says "access denied" is no copy of a site
            raise self._refused(start.url, start.status)
        if result.returncode in LIMITS:
            return LIMITS[result.returncode]
        left = any(reason == "max_pages" for _, reason in self.site.skipped())
        return "max_pages" if listener.limit_hit or left else None

    async def _counted(self, gate: Gate) -> str | None:
        """The proxy of the crawler under the bandwidth limit of the user (FR-NET-07)."""
        if not gate.limited:
            return None
        if sys.platform.startswith("linux"):
            # a container there reaches the address of its bridge, where the gate does not
            # listen, and a firewall may close it
            self.ctx.events.warning(
                "the bandwidth limit does not hold for Browsertrix Crawler on Linux: the crawl "
                "downloads as fast as it can. Another strategy, such as web.site.browser, keeps it"
            )
            return None
        proxy = (self.ctx.network or {}).get("proxy") or None
        return await gate.way(proxy, scheme="socks5", host=GATE)

    def _error(self, result: ToolResult, said: Listener) -> MaruvanError | None:
        """Why the crawl did not come to an end; ``None`` when it did, or when it came to a
        limit of the project."""
        code, last = result.returncode, said.last
        about = f": {last}" if last else ""
        if code == 0 or code in LIMITS:
            return None
        if code == NO_PAGES:
            start = self.site.refused_start()
            if start is not None:
                return self._refused(start.url, start.status)
            return Unavailable(f"the site cannot be opened, nothing was saved{about}")
        if code == ALL_SKIPPED:
            return UsageError(
                "every page was left out: exclude, the ignore sets or robots.txt forbid all of "
                "them, also where the start URL leads"
            )
        if code == RATE_LIMITED:
            return Blocked(
                f"the site refuses more requests (HTTP 429 or 503); {AGAIN}, later and with a "
                "lower network.per_host_rps"
            )
        if code == PROXY:
            return Unreachable(f"the proxy of the project does not answer{about}")
        if code in (NO_SPACE, DISK):
            return ConnectionLost(f"the disk is nearly full: free some space and {AGAIN}")
        if code == CRASHED:
            return ConnectionLost(f"the browser of the crawler crashed{about}; {AGAIN}")
        if code in (INTERRUPTED, FORCED):
            return ConnectionLost(f"the crawler was stopped from outside; {AGAIN}")
        if code == KILLED:
            return ConnectionLost(
                "the container was killed, which often means that it had too little memory: give "
                f"the container engine more, or lower the option concurrency; then {AGAIN}"
            )
        if code >= ENGINE_ERROR and said.other:
            # the last line of Docker is the advice to read its help
            lines = [line for line in said.other if not line.startswith(("Run '", "See '"))]
            return ToolFailed(
                f"the container did not start: {mask_urls_in_text((lines or said.other)[-1])}",
                tool=self.tool.name,
                returncode=code,
            )
        return ToolFailed(
            f"{self.tool.name} ended with exit code {code}{about}; see {result.log}",
            tool=self.tool.name,
            returncode=code,
        )

    def _refused(self, url: str, status: int | None) -> MaruvanError:
        """The error when not one page of the site came."""
        error: MaruvanError
        if status in REFUSALS:
            error = self.ctx.http.refusal(url, status)
        elif status is not None:
            error = Unavailable(f"HTTP {status} for {mask_url(url)}: nothing was saved")
        else:
            error = Unavailable(f"{mask_url(url)} cannot be opened, nothing was saved")
        error.nothing_saved = True
        return error

    # --- the capture ------------------------------------------------------------------------

    def _output(self, plan: dict[str, Any], stopped_by: str | None, *, torn: bool) -> RunOutput:
        self.ctx.events.progress("index", message="the index and the list of pages")
        database = self.package.tmp / "browsertrix.sqlite"
        state = CrawlState(database)
        try:
            self._keep_lists()
            if not state.is_done(SOURCE):
                with state.batch():
                    state.take_lists(self.site)
            damaged = take_warcs(self.site, state, self.package, torn=torn)
            with state.batch():
                state.settle_requests()
                _, missing, _ = state.settle_pages(False)
            written = WebIndex(self.package.data / "web").write(
                title=self.ctx.warc_info.get("description", "Website"),
                main_page=mask_url(plan["first_seed"]),
                entries=state.index(),
                pages=state.page_lines(),
            )
            roles = {"pages.jsonl": "pages", "index.cdxj": "cdxj"}
            for path in written:
                name = path.relative_to(self.package.data).as_posix()
                self.package.register(name, roles.get(path.name, "raw"))
            entities = WebArchiveEntities(
                CaptureReader.running(self.ctx, mask_url(self.candidate.canonical_url))
            )
            try:
                with state.batch():
                    counts = state.set_entities(entities.read())
            finally:
                entities.close()
            output = self._told(plan, stopped_by, state, counts, damaged, missing)
        finally:
            state.close()
        output.entities = saved_entities(database)
        return output

    def _keep_lists(self) -> None:
        """The lists of the crawler and its settings, as it made them."""
        places = [
            *(self.site.folder / "pages" / name for name in LISTS),
            self.site.folder / "reports" / SKIPPED,
            self.work / SETTINGS,
        ]
        for path in places:
            if path.is_file():
                relpath = f"{RAW}/{path.name}"
                self.package.save_file(relpath, path)
                self.package.register(relpath, "raw")

    def _told(
        self,
        plan: dict[str, Any],
        stopped_by: str | None,
        state: CrawlState,
        counts: dict[str, int],
        damaged: int,
        missing: int,
    ) -> RunOutput:
        statuses = state.statuses()
        failed = sum(n for status, n in statuses.items() if status == 0 or status >= 400)
        records = state.record_counts()
        lost = state.lost()
        skipped = Counter(state.skipped_counts()) + Counter(reason for _, reason in lost)
        coverage: dict[str, Any] = {
            "complete": stopped_by is None and not damaged,
            "scope": plan["scope"],
            "skipped": [
                {"reason": reason, "count": count} for reason, count in sorted(skipped.items())
            ],
            "checked": None,  # it does not say of each known page whether it is still there
            "pages": {"failed": failed, "without_record": missing},
        }
        if plan["crawl_profile"]:
            coverage["crawl_profile"] = plan["crawl_profile"]
        messages = []
        if stopped_by is not None:
            coverage["stopped_by"] = stopped_by
            messages.append(
                f"stopped: {stopped_by} reached; raise the limit in the strategy options to save "
                "more"
            )
        if damaged:
            messages.append(f"damaged places in the WARC files: {damaged}")
        broken = [url for url, reason in lost if reason != "unfinished"]
        if lost:
            first = broken + [url for url, reason in lost if reason == "unfinished"]
            named = ", ".join(mask_url(url) for url in first[:LOST_NAMED])
            self.ctx.events.warning(
                "files that the pages asked for and did not get whole, so the capture does not "
                f"have them: {len(lost)}, such as {named}. All are in the log of the crawler"
            )
        private = state.internal_answers() if not plan["inside"] else 0
        if private:
            self.ctx.events.warning(
                f"answers of this computer or of its network in the capture: {private}. A page of "
                "the site named such addresses: look at them before you give the capture to "
                "somebody"
            )
        return RunOutput(
            stats={
                "entities": counts,
                "pages": counts.get("page", 0),
                "requests": records.get("response", 0) + records.get("revisit", 0),
                "bytes": sum(
                    path.stat().st_size
                    for path in self.package.path("web/archive").glob("*.warc.gz")
                ),
                "errors": failed + damaged + len(broken),
                "statuses": {str(k): v for k, v in sorted(statuses.items()) if k},
            },
            coverage=coverage,
            status="complete" if coverage["complete"] else "partial",
            robots_policy=plan["robots_policy"],
            software=[self.tool.software()],
            message="; ".join(messages) or None,
        )


def container_name(capture_id: str) -> str:
    """The name of the container of a capture, by which a later run finds one left behind."""
    return "maruvan-" + re.sub(r"[^A-Za-z0-9_.-]", "-", capture_id)


__all__ = ["WebSiteBrowsertrix", "WebSiteBrowsertrixOptions"]
