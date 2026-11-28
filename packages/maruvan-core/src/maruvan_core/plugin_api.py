"""Plugin API of Maruvan, version 0.x (unstable until 1.0).

Strategies, detectors and normalizers are provided by Python distributions through entry
points (FR-PLG-01). This module defines what the core expects from them. Only strategy
metadata is used so far: it feeds ``maruvan describe`` (FR-AGT-01).
"""

from __future__ import annotations

from typing import Any, ClassVar, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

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

    async def run(self, ctx: Any, candidate: ResourceCandidate, options: BaseModel) -> Any:
        """Write artifacts through ``ctx`` and report progress.

        ``ctx`` gets a concrete type together with the job runner.
        """
        ...
