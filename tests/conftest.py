from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

import pytest
from pydantic import BaseModel, ConfigDict

from maruvan_core.plugin_api import Assessment, Capability, ResourceCandidate, RunOutput

FIXTURES = Path(__file__).parent / "fixtures"


class DummyOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    download_media: bool = True
    max_media_bytes: str = "500MB"
    web_include: list[str] = ["posts", "pages"]


class DummyStrategy:
    """Minimal strategy used to exercise the plugin API in tests."""

    id: ClassVar[str] = "cms.wordpress.hybrid"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "en": "WordPress: API and web copy",
        "ru": "WordPress: API и веб-копия",
    }
    description: ClassVar[dict[str, str]] = {"en": "Test strategy"}
    resource_types: ClassVar[frozenset[str]] = frozenset({"website.wordpress"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"resumable", "warc_output"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ("tool:wparc",)
    Options: ClassVar[type[BaseModel]] = DummyOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        return Assessment(applicable=True, score=0.9)

    async def estimate(
        self, ctx: Any, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        return {"estimate": {"requests": 1}}

    async def run(self, ctx: Any, candidate: ResourceCandidate, options: BaseModel) -> RunOutput:
        return RunOutput()


@pytest.fixture
def fixtures() -> Path:
    return FIXTURES
