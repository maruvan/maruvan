"""``cms.wordpress.hybrid``: the data of the REST API and a web copy of what it lists.

Two steps in one capture (catalog 1.4, FR-STR-10, ADR-0064):

1. ``cms.wordpress.api`` saves the records and the media files.
2. The crawl of :mod:`..web_copy` saves the page of every post and page, by the ``link`` of its
   record, and the home page, each with its pictures and styles.

The entities are those of the first step. A post or a page that the web copy has names it in
``extra.web_copy``, so a viewer can open the record as it looked (FR-VIEW-42).
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Iterator
from typing import Any, ClassVar, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ByteSize, Field, model_validator

from maruvan_core.context import JobContext
from maruvan_core.errors import Blocked, ConnectionLost, MaruvanError, Unavailable, Unreachable
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import (
    Assessment,
    Capability,
    Produces,
    ResourceCandidate,
    RunOutput,
)

from .. import browser as browsers
from ..formats import WPARC_FORMATS, extra_schema
from ..web_copy import (
    ROBOTS,
    ListedCrawl,
    Renderer,
    Results,
    joined,
    listed_crawl,
    reasons,
    web_copy_of,
)
from ..web_site_browser import SECONDS_PER_PAGE
from .api import (
    ESTIMATED_KINDS,
    CmsWordpressApi,
    CmsWordpressApiOptions,
    WordpressCapture,
    count_records,
)
from .wparc import Site

Include = Literal["posts", "pages", "home", "categories", "tags", "authors"]
LISTS: dict[Include, tuple[str, str]] = {
    "pages": ("wp_v2_pages.jsonl", "pages"),
    "posts": ("wp_v2_posts.jsonl", "posts"),
    "categories": ("wp_v2_categories.jsonl", "categories"),
    "tags": ("wp_v2_tags.jsonl", "tags"),
    "authors": ("wp_v2_users.jsonl", "users"),
}
"""The file of wparc and the route of the API for each kind of pages, in the order they are
saved."""
ARCHIVES = frozenset({"categories", "tags", "authors"})
RECORDS = frozenset({"posts", "pages"})
"""Every one of them should have a page in the web copy (AC-06)."""
PAGES_FILE = "web-pages.tsv"
"""``.tmp/web-pages.tsv``: what the crawl is to save, a kind and an address in a line."""
OTHER_SITE = "other_site"
NO_WEB_COPY = "no_web_copy"
REFUSED = "web_refused"
"""The step of ``.tmp/wordpress.json`` that says: the site refused its pages in an earlier run."""
LONG_COPY_PAGES = 5_000


class CmsWordpressHybridOptions(CmsWordpressApiOptions):
    web_include: list[Include] = Field(
        default=["posts", "pages", "home"],
        min_length=1,
        description=(
            "Pages of the web copy: posts, pages, home, and the archives categories, tags and "
            "authors, which show the same posts again."
        ),
    )
    taxonomy_pagination: bool = Field(
        default=False,
        description=(
            "Save all numbered pages of the archives in web_include (/category/news/page/2/), "
            "not only the first one."
        ),
    )
    web_renderer: Renderer = Field(
        default="http",
        description=(
            "How the web copy is made: http, as web.site.http does, or browser for a site that "
            "builds its pages with JavaScript, about ten times slower."
        ),
    )
    skip_types: list[str] = Field(
        default_factory=list,
        description=(
            "Files of pages that the web copy leaves out, by class or MIME type, such as video "
            "or 'audio/*'. Media files of the API are chosen by media_types."
        ),
    )
    max_pages: int = Field(default=50_000, ge=1, description="Pages of the web copy.")
    max_bytes: ByteSize = Field(
        default=ByteSize(20_000_000_000), description="Size of the web copy."
    )
    max_duration: str = Field(
        default="24h",
        pattern=r"^[0-9]+(s|m|h|d)$",
        description="Time for the web copy, after the data of the API.",
    )
    max_file_bytes: ByteSize = Field(
        default=ByteSize(500_000_000), description="Size of one file of the web copy."
    )

    @model_validator(mode="after")
    def _has_archives(self) -> CmsWordpressHybridOptions:
        if self.taxonomy_pagination and not ARCHIVES & set(self.web_include):
            raise ValueError("taxonomy_pagination needs categories, tags or authors in web_include")
        return self

    def of_crawl(self) -> dict[str, Any]:
        """The options that the crawl of the pages has under the same names."""
        names = ("skip_types", "max_pages", "max_bytes", "max_duration", "max_file_bytes")
        return {name: getattr(self, name) for name in names}


class CmsWordpressHybrid(CmsWordpressApi):
    id: ClassVar[str] = "cms.wordpress.hybrid"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "WordPress: данные API и веб-копия",
        "en": "WordPress: API data and a web copy",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Записи, комментарии и медиафайлы WordPress через REST API и веб-копия каждой записи "
            "и страницы в одном снимке, без повторов из архивов по датам и меткам"
        ),
        "en": (
            "WordPress posts, comments and media through the REST API and a web copy of every "
            "post and page in one capture, without the repeats of date and tag archives"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "И данные JSON, и вид каждой записи и страницы, в одном снимке",
            "Веб-копия без повторов: адреса берутся из API, а не по ссылкам",
        ),
        "en": (
            "Both the JSON data and the look of every post and page, in one capture",
            "A web copy without repeats: the addresses come from the API, not from links",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Дольше, чем только данные: каждая запись открывается отдельно",
            "Картинки сохраняются дважды: файлами и в веб-копии",
        ),
        "en": (
            "Takes longer than the data alone: every post is opened",
            "Pictures are saved twice: as files and in the web copy",
        ),
    }
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {"warc_output", "resumable", "incremental"}
    )
    permissions: ClassVar[frozenset[str]] = CmsWordpressApi.permissions | {"browser"}
    # as in web.site.http: how fast and how far, read again in every run
    adjustable_options: ClassVar[frozenset[str]] = frozenset({"max_bytes", "max_duration"})
    produces: ClassVar[Produces] = Produces(
        kinds=CmsWordpressApi.produces.kinds,
        platform="wordpress",
        extra_schema=extra_schema("cms.wordpress.hybrid"),
        formats=WPARC_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = CmsWordpressHybridOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        found = super().assess(candidate)
        if not found.applicable or found.rating is None:
            return found
        rating = found.rating.model_copy(update={"completeness": 1.0, "speed": 0.4})
        estimate = dict(found.estimate)
        pages = [estimate[kind] for kind in ("posts", "pages") if kind in estimate]
        if pages and "requests" in estimate:  # and the files of the pages, which nobody counts
            estimate["requests"] += sum(pages) + 1
        new = {"rating": rating, "score": rating.score, "estimate": estimate}
        return found.model_copy(update=new)

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = CmsWordpressHybridOptions.model_validate(options.model_dump())
        site = Site.from_url(candidate.canonical_url)
        plan = await self._plan(ctx, site, opts)
        counts: dict[str, Any] = plan["estimate"]
        warnings: list[str] = plan["warnings"]
        routes = [LISTS[one][1] for one in opts.web_include if one != "home"]
        if counts["requests"] is not None and (more := set(routes) - set(ESTIMATED_KINDS)):
            found, _ = await count_records(ctx, site, sorted(more))
            counts = {**(found or {}), **counts}
        known = [counts[route] for route in routes if route in counts]
        pages = None
        if len(known) == len(routes):
            pages = sum(known) + ("home" in opts.web_include)
        if counts["requests"] is not None and pages is not None:
            counts["requests"] += pages
        plan["estimate"] = {**counts, "web_pages": pages}
        home = [f"{site.origin}/"]
        crawl = listed_crawl(ctx, candidate, lambda: home, options=opts.of_crawl(), dry_run=True)
        warnings += await crawl.robots_warnings(
            "robots.txt disallows the pages of the site: the capture will have the data of the "
            "API only (network.robots_policy: ignore saves the pages too, ADR-0006)"
        )
        if pages is not None and pages > opts.max_pages:
            warnings.append(
                f"the web copy ends at max_pages ({opts.max_pages}), the site has {pages} pages"
            )
        if opts.web_renderer == "browser":
            if not browsers.playwright_installed():
                warnings.append(f"Playwright is needed: {browsers.INSTALL_PLAYWRIGHT}")
            if pages is not None and pages > LONG_COPY_PAGES:
                hours = min(pages, opts.max_pages) * SECONDS_PER_PAGE / 2 / 3600
                warnings.append(f"a browser needs about {hours:.0f} hours for {pages} pages")
        plan["web"] = {
            "renderer": opts.web_renderer,
            "include": opts.web_include,
            "robots_policy": crawl.robots_policy,
            "limits": {"max_pages": opts.max_pages, "max_bytes": int(opts.max_bytes)},
        }
        return plan

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = CmsWordpressHybridOptions.model_validate(options.model_dump())
        if opts.web_renderer == "browser":
            browsers.require_playwright()  # before the data of the API, which may take hours
        with self._capture(ctx, candidate, opts) as capture:
            data = await capture.run()
            # the User-Agent of wparc is its own, that of the pages is the one of the project
            data.environment = {f"wparc_{key}": one for key, one in data.environment.items()}
            ctx.end_step()
            return await WebCopyStep(ctx, candidate, opts, capture).run(data)


class WebCopyStep:
    """The second step: the pages of the records that the first one saved."""

    def __init__(
        self,
        ctx: JobContext,
        candidate: ResourceCandidate,
        opts: CmsWordpressHybridOptions,
        capture: WordpressCapture,
    ) -> None:
        self.ctx = ctx
        self.candidate = candidate
        self.opts = opts
        self.capture = capture
        self.package: PackageWriter = capture.package
        self.file = self.package.tmp / PAGES_FILE

    async def run(self, data: RunOutput) -> RunOutput:
        state = self.capture.state
        if not state.done("pages"):
            others = self._list_pages()
            state.finish("pages", other_site=others)
            if others:
                self.ctx.events.warning(
                    f"{others} records have their pages at another site: they are not saved"
                )
        if next(iter(self.pages()), None) is None:
            self._note("the site has no pages for a web copy")
            return data
        crawl = listed_crawl(
            self.ctx,
            self.candidate,
            lambda: (url for _, url in self.pages()),
            renderer=self.opts.web_renderer,
            options=self.opts.of_crawl(),
            next_pages=self.opts.taxonomy_pagination,
        )
        try:
            copy = await crawl.run()
        except (Blocked, ConnectionLost, Unavailable, Unreachable) as exc:
            if not exc.nothing_saved or not state.done(REFUSED):
                if exc.nothing_saved:
                    state.finish(REFUSED)  # a refusal may pass: the next run asks once more
                raise
            copy = self._refused(exc)
        about, without = self._summary(crawl, copy)
        output = joined(data, copy, name="web", about=about)
        if without:
            left = {"reason": NO_WEB_COPY, "count": without}
            output.coverage["skipped"] = [*output.coverage["skipped"], left]
        return output

    def _note(self, message: str) -> None:
        self.ctx.events.emit("log", level="info", message=message)

    # --- what to save --------------------------------------------------------------------

    def pages(self) -> Iterator[tuple[str, str]]:
        """The kind and the address of every page, one by one."""
        with self.file.open(encoding="utf-8") as fh:
            for line in fh:
                kind, _, url = line.rstrip("\n").partition("\t")
                yield kind, url

    def _list_pages(self) -> int:
        """Write the list; how many records name a page of another site."""
        others = 0
        tmp = self.file.with_name(self.file.name + ".tmp")
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            if "home" in self.opts.web_include:
                fh.write(f"home\t{self.capture.site.origin}/\n")
            for kind, (name, _) in LISTS.items():
                for url in self._links(name) if kind in self.opts.web_include else ():
                    if self._is_own(url):
                        fh.write(f"{kind}\t{url}\n")
                    else:
                        others += 1
        os.replace(tmp, self.file)
        return others

    def _links(self, name: str) -> Iterator[str]:
        """The pages of a list of wparc. A draft, which only a login shows, has none."""
        path = self.capture.data_dir / name
        if not path.is_file():
            return
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(item, dict) or item.get("status", "publish") != "publish":
                    continue
                link = item.get("link")
                if isinstance(link, str) and link.split() == [link]:
                    yield link

    def _is_own(self, url: str) -> bool:
        """A page of the site itself: a plugin may send a post to any address."""
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        host = (parts.hostname or "").lower()
        bare = self.capture.site.host.removeprefix("www.")
        return parts.scheme in ("http", "https") and (host == bare or host.endswith(f".{bare}"))

    # --- what came of it -----------------------------------------------------------------

    def _refused(self, exc: MaruvanError) -> RunOutput:
        """Nothing of the pages for the second time: the data of the API is a capture."""
        return RunOutput(
            coverage={"complete": False},
            status="partial",
            message=f"the pages of the site were not saved, only the data of the API: {exc}",
            robots_policy=str(self.ctx.network.get("robots_policy") or "pages"),
        )

    def _summary(self, crawl: ListedCrawl, copy: RunOutput) -> tuple[dict[str, Any], int]:
        """Which pages the web copy has, and how many posts and pages have none. These make it
        partial, unless robots.txt is the reason: the project has chosen to follow it."""
        listed: Counter[str] = Counter()
        saved: Counter[str] = Counter()
        missing: Counter[str] = Counter()
        without = lost = 0
        web = self.package.data / "web"
        with Results(self.package) as results:
            for kind, url in self.pages():
                listed[kind] += 1
                if web_copy_of(web, url) is not None:
                    saved[kind] += 1
                    continue
                reason = results.reason(crawl.canonical(url, profile=False) or url)
                missing[reason] += 1
                without += kind in RECORDS
                lost += kind in RECORDS and reason != ROBOTS
        if others := int(self.capture.state.data.get("other_site") or 0):
            missing[OTHER_SITE] += others
        if lost:
            copy.status = "partial"
            copy.coverage = {**copy.coverage, "complete": False}
            copy.message = copy.message or (
                f"{lost} of {listed['posts'] + listed['pages']} posts and pages have no web "
                "copy: see coverage.web.missing and data/web/logs/"
            )
        about = {
            "renderer": self.opts.web_renderer,
            "listed": dict(listed),
            "saved": dict(saved),
            "missing": reasons(missing),
        }
        return about, without


__all__ = ["CmsWordpressHybrid", "CmsWordpressHybridOptions", "WebCopyStep"]
