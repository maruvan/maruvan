"""Templates in ``maruvan serve``: ``GET /templates``, a project made of one, and the choice card
(FR-PRJ-11, FR-UI-04, AC-29, ADR-0054)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from browser_fixture import browser_available
from http_server import serve
from maruvan_cli.serve import Interface
from maruvan_core.languages import LANGUAGES
from maruvan_core.project import load_project
from maruvan_core.templates import save_template
from test_serve import ask, detected, order
from test_ui_browser import SlowSite, axe, chromium, interface, page, site

__all__ = ["chromium", "interface", "page", "site"]  # fixtures

MINE = (
    'maruvan: "1.0"\nkind: template\ntitle: Files of the desk\nfor: [file]\n'
    "collection: news\nrights: Public domain\nstrategy:\n  id: file.http\n  options:\n"
    "    max_bytes: 5MB  # small ones\nschedule:\n  every: 1d\n"
)


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture(autouse=True)
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MARUVAN_CONFIG", str(tmp_path / "settings" / "config.yaml"))


def stored(interface: Interface, created: dict[str, Any]) -> dict[str, Any]:
    project = created["project"]
    folder = interface.root / "collections" / project["collection"] / "projects" / project["name"]
    return load_project(folder / "project.yaml").data


def test_fr_prj_11_the_api_has_the_templates_in_every_language(interface: Interface) -> None:
    save_template("desk", MINE)
    broken = MINE.replace("1d", "often")
    (Path(save_template("other", MINE).path or "")).write_text(broken, encoding="utf-8")
    status, document = ask(interface, "GET", "/templates")
    assert status == 200
    found = {one["name"]: one for one in document["templates"]}
    # one with an error is for `maruvan templates list`
    assert set(found) == {"desk", "folder-daily", "page-daily", "site-weekly", "telegram-daily"}
    assert set(found["site-weekly"]["title"]) == set(LANGUAGES)
    assert found["site-weekly"]["types"] == ["website"] and not found["site-weekly"]["own"]
    desk = found["desk"]
    assert desk["own"] and desk["strategy"] == "file.http" and desk["collection"] == "news"
    assert desk["options"] == {"max_bytes": "5MB"} and desk["schedule"]["every"] == "1d"
    assert desk["sections"] == ["rights"] and desk["title"]["de"] == "Files of the desk"


def test_fr_prj_11_a_project_of_a_template_over_the_api(
    interface: Interface, base_url: str
) -> None:
    save_template("desk", MINE)
    detection = detected(interface, f"{base_url}/file.bin")
    status, created = ask(
        interface, "POST", "/projects", order(detection, template="desk", name="one")
    )
    assert status == 201, created
    data = stored(interface, created)
    assert data["collection"] == "news" and data["rights"] == "Public domain"
    assert data["schedule"] == {"every": "1d"}
    assert data["strategy"]["options"] == {"max_bytes": "5MB"}
    # what the form sends is what the user saw: nothing comes back from the template
    form = {"template": "desk", "name": "two", "options": {}, "collection": ""}
    status, created = ask(interface, "POST", "/projects", order(detection, **form))
    data = stored(interface, created)
    assert status == 201 and data["collection"] == "default" and "options" not in data["strategy"]

    for template, name in (("site-weekly", "three"), ("nothing", "four"), ("../desk", "five")):
        fields = {"template": template, "name": name}
        status, refused = ask(interface, "POST", "/projects", order(detection, **fields))
        assert status == 400, refused
        assert template in refused["error"]["message"]


@pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")
def test_ac_29_the_choice_card_fills_in_a_template(
    page: Any, interface: Interface, site: SlowSite
) -> None:
    from playwright.sync_api import expect

    site.go.set()
    save_template(
        "crawl",
        'maruvan: "1.0"\nkind: template\ntitle: Small crawl\ndescription: Two pages at most.\n'
        "for: [website]\ncollection: news\nrights: Public domain\nstrategy:\n"
        "  id: web.site.http\n  options:\n    max_pages: 2\nschedule:\n  every: 1w\n",
    )
    page.reload()
    page.locator("#link").fill(site.url)
    page.keyboard.press("Enter")
    page.locator(".strategy").first.wait_for(timeout=30_000)
    field = page.get_by_label("Template", exact=True)
    offered = ["Without a template", "Small crawl", "Website or wiki every week"]
    expect(field.locator("option")).to_have_text(offered)
    pages = page.get_by_label("Pages at most")
    pages.fill("7")

    field.select_option("Small crawl")
    card = page.get_by_role("group", name="Template")
    expect(card).to_contain_text("Two pages at most.")
    expect(card).to_contain_text("every week")
    expect(card).to_contain_text("rights")
    expect(pages).to_have_value("2")
    expect(page.get_by_label("Collection")).to_have_value("news")
    assert axe(page) == []
    # without it the form is as it was before the first choice
    field.select_option("Without a template")
    expect(page.get_by_label("Collection")).to_have_value("")
    expect(pages).to_have_value("")
    field.select_option("Small crawl")

    page.locator("form button[type=submit]").last.click()
    page.wait_for_url("**/projects/**")
    expect(page.get_by_role("region", name="Schedule")).to_contain_text("every week")
    [project] = ask(interface, "GET", "/projects")[1]["projects"]
    data = stored(interface, {"project": project})
    assert data["strategy"]["options"] == {"max_pages": 2} and data["collection"] == "news"
    assert data["schedule"] == {"every": "1w"} and data["rights"] == "Public domain"
