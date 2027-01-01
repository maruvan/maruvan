"""Plugin API of Maruvan, version 0.x (unstable until 1.0).

Strategies, detectors and normalizers are provided by Python distributions through entry
points (FR-PLG-01). This module defines what the core expects from them.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .languages import translated

if TYPE_CHECKING:
    from .context import JobContext
    from .detect import ProbeContext
    from .normalize import CaptureReader

PLUGIN_API_VERSION = "0.3"
"""Version of this API, ``MAJOR.MINOR`` (FR-PLG-02). A plugin names the version it is written
for as ``plugin_api``, a class attribute of a strategy, detector or crawl hook; without one
it counts as ``0.1``. Maruvan loads plugins written for :data:`OLDEST_PLUGIN_API` up to this
version and disables the others with the reason: a newer one needs a newer Maruvan, an
older one an updated plugin. Until 1.0 a minor version may change the API, so the oldest
supported one moves when an old shape is dropped. 0.2 added ``ctx.pace``,
``ctx.disk_guard``, ``plugin_api``, ``permissions``, ``pros``, ``cons``, :class:`Rating` and
:class:`Normalizer`; 0.3 ``RunOutput.checked`` and ``RunOutput.mode``."""
OLDEST_PLUGIN_API = "0.1"

PERMISSIONS = ("network", "browser", "docker")
"""What a strategy may declare in ``permissions`` besides ``credentials:<kind>`` (FR-PLG-03).
The core enforces the credential kinds (FR-PLG-04); the others tell the user what the
plugin does."""
CREDENTIALS_PERMISSION = "credentials:"
DEFAULT_PERMISSIONS: frozenset[str] = frozenset({"network"})
"""Permissions of a strategy that declares none, such as one written for API 0.1."""

STRATEGY_ENTRY_POINT_GROUP = "maruvan.strategies"
DETECTOR_ENTRY_POINT_GROUP = "maruvan.detectors"
NORMALIZER_ENTRY_POINT_GROUP = "maruvan.normalizers"
IGNORE_SET_ENTRY_POINT_GROUP = "maruvan.ignore_sets"
"""Ignore sets of crawls (FR-CRW-04): a callable or iterable giving mappings with ``id``,
``description``, ``source`` and ``patterns``."""
CRAWL_PROFILE_ENTRY_POINT_GROUP = "maruvan.crawl_profiles"
"""Crawl profiles of content management systems (FR-DET-14): a callable or iterable giving mappings
with the fields of the files in ``maruvan_strategies/cms/profiles``."""
CRAWL_HOOK_ENTRY_POINT_GROUP = "maruvan.crawl_hooks"
"""Hooks of the built-in crawler (FR-CRW-15): subclasses of :class:`CrawlHook`."""
TOOL_ENTRY_POINT_GROUP = "maruvan.tools"
"""External tools (FR-TOOL-01): :class:`maruvan_core.tools.ToolSpec` objects. A strategy
refers to one as ``tool:<name>`` in ``requires`` or in the optional ``optional_requires``."""

Capability = Literal[
    "resumable",
    "incremental",
    "warc_output",
    "evidence_mode",
    "needs_auth",
    "needs_browser",
    "needs_docker",
]


class ResourceCandidate(BaseModel):
    """One candidate resource found by detection (detection schema, $defs/candidate)."""

    candidate_id: str
    resource_type: str
    scope: str
    canonical_url: str
    platform: str | None = None
    title: str | None = None
    confidence: float
    evidence: list[str] = Field(default_factory=list)
    access: dict[str, Any] = Field(default_factory=dict)
    estimate: dict[str, Any] = Field(default_factory=dict)
    attributes: dict[str, Any] = Field(default_factory=dict)


Text = str | dict[str, str]
"""A text for people: by language, ``{"ru": "…", "en": "…"}``, or in one language only. For the
other languages of the interface the core looks for the English text in its catalogs."""

NEEDS_NOTHING = 1.0
"""``Rating.access`` of a strategy that can start now."""
NEEDS_INSTALL = 0.5
"""``Rating.access`` when a tool, a library or a browser has to be installed first."""
NEEDS_ACCOUNT = 0.2
"""``Rating.access`` when the source asks for an account or a key of the user."""

RATING_WEIGHTS: dict[str, float] = {
    "completeness": 0.35,
    "access": 0.30,
    "reliability": 0.20,
    "speed": 0.15,
}
"""Share of each criterion in the score (FR-STR-04). Access weighs so much that a strategy
with an account is not recommended while one without it saves most of the resource."""


class Rating(BaseModel):
    """How good a strategy is for a candidate by the criteria of the recommendation
    (FR-STR-04), each from 0 (worst) to 1 (best)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    completeness: float = Field(ge=0, le=1)
    """How much of the resource it saves: 1 is everything the source gives."""
    speed: float = Field(ge=0, le=1)
    """How few requests it makes for that: 1 is about one per file or a hundred records."""
    access: float = Field(default=NEEDS_NOTHING, ge=0, le=1)
    """What the user has to give first: ``NEEDS_NOTHING``, ``NEEDS_INSTALL``,
    ``NEEDS_ACCOUNT``; 0 when the source is closed to this strategy."""
    reliability: float = Field(ge=0, le=1)
    """How sure the result is: documented interfaces and checked files are near 1."""

    @property
    def score(self) -> float:
        total = sum(weight * getattr(self, name) for name, weight in RATING_WEIGHTS.items())
        return round(float(total), 3)


class Assessment(BaseModel):
    """How well a strategy fits a candidate (detection schema, $defs/assessment)."""

    applicable: bool
    score: float = 0.0
    """From 0 to 1; computed from ``rating`` when there is one (FR-STR-04)."""
    rating: Rating | None = None
    pros: Sequence[Text] = Field(default_factory=list)
    """Pros for this candidate, besides the ``pros`` of the strategy (FR-STR-15)."""
    cons: Sequence[Text] = Field(default_factory=list)
    warnings: Sequence[Text] = Field(default_factory=list)
    estimate: dict[str, Any] = Field(default_factory=dict)
    """What detection already knows: ``requests``, ``bytes``, ``duration_s`` and counts
    (FR-STR-16). Leave out what is unknown; without ``duration_s`` the core computes it."""
    requires: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _score_of_rating(self) -> Assessment:
        if self.rating is not None:
            self.score = self.rating.score
        return self


def localized(text: Text, language: str = "en") -> str:
    """The text in ``language``, else in English, else in the language there is (FR-STR-15)."""
    if isinstance(text, str):
        return text
    english = text.get("en", "")
    return (
        text.get(language)
        or (english and translated(english, language))
        or english
        or next(iter(text.values()), "")
    )


@dataclass
class RunOutput:
    """What a strategy returns after writing its artifacts."""

    entities: Iterable[dict[str, Any]] = field(default_factory=list)
    """Normalized entities: a list, or a generator when there are too many to keep in memory."""
    stats: dict[str, Any] = field(default_factory=dict)
    coverage: dict[str, Any] = field(default_factory=lambda: {"complete": True})
    """``coverage`` of the manifest. ``checked`` in it lists the areas of the source that the
    run looked through as a whole (``coverage.checked`` of the manifest schema, FR-VER-04): a
    known object there that is neither among ``entities`` nor in :attr:`checked` counts as
    deleted. An area that a limit or an error cut short has no place in it, but as ``by: part``,
    which proves nothing and tells what the project chose (``only``). The list, also an
    empty one, says that :attr:`checked` names all that is known to be there and is not saved:
    an attachment without a line was taken off. ``None`` when it does not name all."""
    checked: Iterable[dict[str, Any]] | None = None
    """The objects that the source named or answered about and that are not among
    ``entities``: lines of the ``checked`` schema (``kind``, ``native_id``, ``state``,
    ``reason``, ``parent``), a list or a generator. ``None``: the strategy does not say what
    it left out."""
    status: Literal["complete", "partial"] = "complete"
    exit_code: int = 0
    message: str | None = None
    robots_policy: str | None = None
    """Policy applied to the source, or None when robots.txt does not apply."""
    software: list[dict[str, str]] = field(default_factory=list)
    """Tools the strategy used besides Maruvan, such as a browser: name and version (FR-TOOL-05)."""
    environment: dict[str, Any] = field(default_factory=dict)
    """Additions to ``environment`` of the manifest, such as the browser's User-Agent."""
    parent_capture_id: str | None = None
    """The capture an incremental capture continues (``ctx.previous.parent``);
    ``parent_capture_id`` of the manifest."""
    mode: Literal["full", "incremental"] | None = None
    """``mode`` of the manifest (ADR-0049): ``incremental`` when what did not change since
    ``parent_capture_id`` is not in the capture. A capture without a parent is full; one with
    a parent has to say what it is, or the manifest has no mode."""


@dataclass(frozen=True)
class ArtifactFormat:
    """Files of a capture in one format of the strategy (FR-ENT-08).

    ``pattern`` is a path under ``data/`` in shell style, where ``*`` also matches ``/``.
    ``schema`` names the format: ``urn:maruvan:schema:...`` when a JSON Schema of it is
    in ``maruvan-schemas``, ``urn:maruvan:format:...`` for a format described in the
    documentation, or the URL of an outside specification. The runner writes it into
    ``schema`` of every matching artifact of the manifest.
    """

    pattern: str
    schema: str
    description: str = ""


@dataclass(frozen=True)
class Produces:
    """What a strategy writes, so that a viewer knows how to show it (FR-ENT-09)."""

    kinds: frozenset[str]
    """Kinds of the normalized entities (``kind`` of the entity schema)."""
    platform: str | None = None
    """``platform`` of the entities; None for the open web."""
    extra_schema: str | None = None
    """``$id`` of the JSON Schema of ``extra``: one definition per kind in its ``$defs``."""
    formats: tuple[ArtifactFormat, ...] = ()
    """Raw files whose structure the MIME type does not tell."""


def _version(value: str) -> tuple[int, int]:
    major, minor, *_ = (int(part) for part in value.split("."))
    return major, minor


def plugin_api_of(obj: object) -> str:
    """The plugin API a plugin is written for; ``0.1`` when it does not say."""
    return str(getattr(obj, "plugin_api", None) or OLDEST_PLUGIN_API)


def plugin_api_problem(obj: object) -> str | None:
    """Why this Maruvan cannot load the plugin, or ``None`` when it can (FR-PLG-02)."""
    declared = plugin_api_of(obj)
    try:
        wanted = _version(declared)
    except ValueError:
        return f"plugin_api {declared!r} is not a version such as {PLUGIN_API_VERSION}"
    current, oldest = _version(PLUGIN_API_VERSION), _version(OLDEST_PLUGIN_API)
    if wanted > current:
        return (
            f"written for plugin API {declared}, newer than the {PLUGIN_API_VERSION} of this "
            "Maruvan: update maruvan"
        )
    if wanted < oldest:
        return (
            f"written for plugin API {declared}; this Maruvan supports {OLDEST_PLUGIN_API} to "
            f"{PLUGIN_API_VERSION}: update the plugin"
        )
    return None


def permissions_of(cls: object) -> frozenset[str]:
    """What a strategy declares it does (FR-PLG-03); ``network`` when it declares nothing."""
    declared = getattr(cls, "permissions", None)
    return frozenset(declared) if declared is not None else DEFAULT_PERMISSIONS


def points_of(strategy: type, name: Literal["pros", "cons"]) -> dict[str, list[str]]:
    """``pros`` or ``cons`` of a strategy by language; empty without them (FR-STR-15)."""
    declared: Mapping[str, Iterable[str]] = getattr(strategy, name, None) or {}
    return {language: [str(text) for text in texts] for language, texts in declared.items()}


def saves_changes_only(cls: type[Strategy]) -> bool:
    """Whether a strategy makes incremental captures (FR-VER-02): in a run with
    ``ctx.previous.incremental`` it saves nothing again that did not change. A strategy that has
    an option ``incremental`` decides by that option and not by the run."""
    return "incremental" in cls.capabilities and "incremental" not in cls.Options.model_fields


def adjustable_options_of(cls: object) -> frozenset[str]:
    """Options an interrupted capture of a strategy takes a new value of (FR-JOB-17).

    Any other option that differs starts a new capture. A strategy that does not declare
    ``adjustable_options`` has none; a name that is not an option of it is left out.
    """
    declared = getattr(cls, "adjustable_options", None) or ()
    fields = getattr(getattr(cls, "Options", None), "model_fields", {})
    return frozenset(str(name) for name in declared if name in fields)


def checks_source(cls: object) -> bool:
    """Whether a strategy finds out by itself that the address of a resumed capture leads to
    another source than the one it was begun with (FR-JOB-06). For any other strategy the
    address may not change: another one starts a new capture."""
    return bool(getattr(cls, "checks_source", False))


def credential_kinds(cls: object) -> frozenset[str]:
    """Kinds of credentials a strategy may use: its ``credentials:<kind>`` (FR-PLG-04)."""
    return frozenset(
        p.removeprefix(CREDENTIALS_PERMISSION)
        for p in permissions_of(cls)
        if p.startswith(CREDENTIALS_PERMISSION)
    )


def produces_of(cls: type[Any]) -> Produces | None:
    """``produces`` of a strategy class, or None for a plugin that does not declare it."""
    produces = getattr(cls, "produces", None)
    return produces if isinstance(produces, Produces) else None


@runtime_checkable
class Strategy(Protocol):
    """An archiving strategy (spec section 7, FR-STR-01)."""

    id: ClassVar[str]
    version: ClassVar[str]
    title: ClassVar[dict[str, str]]
    description: ClassVar[dict[str, str]]
    resource_types: ClassVar[frozenset[str]]
    capabilities: ClassVar[frozenset[Capability]]
    experimental: ClassVar[bool]
    requires: ClassVar[tuple[str, ...]]
    """Hard dependencies: ``tool:<name>`` (an external tool, FR-STR-11), ``browser``,
    ``telethon`` (a Python extra), ``credential:<kind>`` (a login of this machine).

    A strategy may also define ``optional_requires``: tools it uses when they are
    installed, such as readpst for PST files of ``import.mail``. Without a required tool
    the strategy is shown as unavailable and does not start (FR-TOOL-07).

    A strategy should also define ``produces``, a :class:`Produces`: the kinds of its
    entities, its platform, the schema of their ``extra`` and the formats of its raw files.
    ``describe`` shows it and the manifest names the schemas of the artifacts (FR-ENT-09).

    A strategy should also define ``plugin_api``, the version of this API it is written for
    (FR-PLG-02), and ``permissions``: ``network``, ``browser``, ``docker`` and
    ``credentials:<kind>`` for each kind of credentials it uses (FR-PLG-03). A project that
    lists credentials of a kind the strategy does not declare is refused (FR-PLG-04); a
    strategy without ``permissions`` gets ``network`` only.

    ``pros`` and ``cons`` say what always speaks for and against the strategy, as lists by
    language, ``{"ru": (...), "en": (...)}`` (FR-STR-15); what depends on the candidate goes
    into ``assess``.

    A ``resumable`` strategy may define ``adjustable_options``: the names of the options
    that an interrupted capture can be resumed with a new value of, such as its size
    limits (FR-JOB-17). Declare only options the strategy reads again in every run and
    that do not change what is already saved; a change of any other option starts a new
    capture.

    ``checks_source = True`` of a ``resumable`` strategy lets an interrupted capture go on
    when the address in the project changed, such as that of a chat that has another name.
    Declare it only if ``run`` of a resumed capture compares the source behind the address with
    the one it was begun with, by something that no other source has, and raises when it is
    another one: nobody else notices then."""
    Options: ClassVar[type[BaseModel]]

    def assess(self, candidate: ResourceCandidate) -> Assessment: ...

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        """Plan for ``--dry-run``: requests, bytes, warnings. Must not write artifacts."""
        ...

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        """Write artifacts through ``ctx.package`` and report progress through ``ctx.events``."""
        ...


@runtime_checkable
class Detector(Protocol):
    """Recognizes resources behind a URL (spec section 6, FR-DET-02, FR-DET-12)."""

    id: ClassVar[str]
    priority: ClassVar[int]
    """Higher runs first. Generic detectors use low values."""
    generic: ClassVar[bool]
    """A generic detector (plain website or page) only adds candidates as a fallback."""

    def match_url(self, url: str) -> float:
        """Static check without network: 0 means not mine, more means worth probing."""
        ...

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        """Network probing within the limits of ``ctx``."""
        ...


@dataclass(frozen=True)
class HookResponse:
    """A response as hooks see it: read only. ``body`` is ``None`` before it is read."""

    url: str
    kind: str
    depth: int
    status: int
    mime: str
    headers: tuple[tuple[str, str], ...]
    body: bytes | None = None


@runtime_checkable
class Normalizer(Protocol):
    """Makes the entities of a finished capture again from its raw layer (FR-ENT-07).

    ``maruvan normalize`` runs it for captures of the strategies in ``handles``. The result
    depends on the package only: no request, no time, no random ids. Ids come from
    ``capture.ids``, which gives an entity the id it already has in the package.
    """

    id: ClassVar[str]
    version: ClassVar[str]
    handles: ClassVar[frozenset[str]]
    """Ids of the strategies whose captures it reads, those of its own package."""

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        """Entities in the order of the capture, best as a generator."""
        ...


class CrawlHook:
    """Extension point of the built-in crawler ``web.site.http`` (FR-CRW-15).

    A project turns hooks on by name (strategy option ``hooks``). Hooks can narrow the
    crawl and suggest URLs, but cannot widen it past the protections of the tool
    (FR-AGT-07): suggested URLs still pass scope, robots.txt, ignore sets, trap guards
    and limits, and a hook can only add to the politeness delay. Every method is
    optional; the defaults change nothing. An exception in a hook is logged and ignored.
    """

    def accept_url(self, url: str, kind: str, via: str | None) -> bool:
        """``False`` skips a URL before it is queued (reason ``hook:<name>``)."""
        return True

    def check_response(self, response: HookResponse) -> str | None:
        """A reason to skip a response by its headers, before the body is read."""
        return None

    def extra_urls(self, response: HookResponse) -> list[tuple[str, str]]:
        """More ``(url, kind)`` pairs from a saved response; ``kind`` is page or requisite."""
        return []

    def on_response(self, response: HookResponse) -> None:
        """Called for every recorded response."""

    def on_error(self, url: str, error: str) -> None:
        """Called when a request fails: ``error`` is dns, refused, timeout or network."""

    def wait_time(self, url: str) -> float:
        """Extra seconds to wait before requesting ``url`` (at most 60)."""
        return 0.0
