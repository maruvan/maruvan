"""Without Playwright the browser strategy stays listed with an install hint (FR-TOOL-07)."""

from __future__ import annotations

from pathlib import Path

import pytest

from maruvan_core.describe import describe
from maruvan_core.exitcodes import ExitCode
from maruvan_core.plugin_api import ResourceCandidate, localized
from maruvan_core.runner import RunRequest, run_project
from maruvan_strategies import browser as browsers
from maruvan_strategies.web_page_browser import WebPageBrowser
from maruvan_strategies.web_site_http import WebSiteHttp


@pytest.fixture
def no_playwright(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browsers, "playwright_installed", lambda: False)


def test_listed_with_a_warning(no_playwright: None) -> None:
    ids = [s["id"] for s in describe()["strategies"]]
    assert "web.page.browser" in ids
    candidate = ResourceCandidate(
        candidate_id="cnd_1",
        resource_type="web.page",
        scope="page",
        canonical_url="https://example.org/a",
        confidence=0.6,
    )
    assessment = WebPageBrowser().assess(candidate)
    assert assessment.applicable
    assert assessment.score < WebSiteHttp().assess(candidate).score  # that one is recommended
    assert "maruvan[browser]" in localized(assessment.warnings[0])


def test_run_asks_to_install(no_playwright: None, tmp_path: Path) -> None:
    project = tmp_path / "page.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: no-browser\ntitle: No browser\n'
        "description: Test.\ntarget:\n  url: http://127.0.0.1:9/page\n"
        "strategy:\n  id: web.page.browser\n",
        encoding="utf-8",
    )
    result = run_project(RunRequest(path=project, storage_root=tmp_path / "storage"))
    assert result.exit_code == ExitCode.NEEDS_ACCESS
    assert "maruvan[browser]" in (result.message or "")
    captures = tmp_path / "storage/collections/default/projects/no-browser/captures"
    assert not any(captures.glob("*")) if captures.exists() else True
