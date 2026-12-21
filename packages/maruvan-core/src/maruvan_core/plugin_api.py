"""Plugin API of Maruvan, version 0.x (unstable until 1.0).

Strategies, detectors and normalizers are provided by Python distributions through entry
points (FR-PLG-01). This module defines what the core expects from them.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from .context import JobContext
    from .detect import ProbeContext

PLUGIN_API_VERSION = "0.2"
"""Version of this API, ``MAJOR.MINOR`` (FR-PLG-02). A plugin names the version it is written
for as ``plugin_api``, a class attribute of a strategy, detector or crawl hook; without one
it counts as ``0.1``. Maruvan loads plugins written for :data:`OLDEST_PLUGIN_API` up to this
version and disables the others with the reason: a newer one needs a newer Maruvan, an
older one an updated plugin. Until 1.0 a minor version may change the API, so the oldest
supported one moves when an old shape is dropped. 0.2 added ``ctx.pace``,
``ctx.disk_guard``, ``plugin_api`` and ``permissions``."""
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


class Assessment(BaseModel):
    """How well a strategy fits a candidate (detection schema, $defs/assessment)."""

    applicable: bool
    score: float
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    estimate: dict[str, Any] = Field(default_factory=dict)
    requires: list[str] = Field(default_factory=list)


@dataclass
class RunOutput:
    """What a strategy returns after writing its artifacts."""

    entities: Iterable[dict[str, Any]] = field(default_factory=list)
    """Normalized entities: a list, or a generator when there are too many to keep in memory."""
    stats: dict[str, Any] = field(default_factory=dict)
    coverage: dict[str, Any] = field(default_factory=lambda: {"complete": True})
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
    """The capture an incremental capture continues; ``parent_capture_id`` of the manifest."""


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


def adjustable_options_of(cls: object) -> frozenset[str]:
    """Options an interrupted capture of a strategy takes a new value of (FR-JOB-17).

    Any other option that differs starts a new capture. A strategy that does not declare
    ``adjustable_options`` has none; a name that is not an option of it is left out.
    """
    declared = getattr(cls, "adjustable_options", None) or ()
    fields = getattr(getattr(cls, "Options", None), "model_fields", {})
    return frozenset(str(name) for name in declared if name in fields)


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

    A ``resumable`` strategy may define ``adjustable_options``: the names of the options
    that an interrupted capture can be resumed with a new value of, such as its size
    limits (FR-JOB-17). Declare only options the strategy reads again in every run and
    that do not change what is already saved; a change of any other option starts a new
    capture."""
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
