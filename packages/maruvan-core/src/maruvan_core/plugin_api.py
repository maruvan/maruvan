"""Plugin API of Maruvan, version 0.x (unstable until 1.0).

Strategies, detectors and normalizers are provided by Python distributions through entry
points (FR-PLG-01). This module defines what the core expects from them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from .context import JobContext
    from .detect import ProbeContext

PLUGIN_API_VERSION = "0.1"

STRATEGY_ENTRY_POINT_GROUP = "maruvan.strategies"
DETECTOR_ENTRY_POINT_GROUP = "maruvan.detectors"
NORMALIZER_ENTRY_POINT_GROUP = "maruvan.normalizers"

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

    entities: list[dict[str, Any]] = field(default_factory=list)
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
