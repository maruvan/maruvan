"""The settings of a project in the pages of ``maruvan serve`` and in a real browser (FR-VIEW-04,
FR-PRJ-03, FR-UI-08, AC-29, ADR-0055). What the server does is in ``test_project_settings.py``."""

# ruff: noqa: F811 -- the fixtures of the other files are parameters here

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from browser_fixture import browser_available
from maruvan_cli.serve import Interface
from maruvan_core.storage import read_id
from test_project_settings import FILE, base_url  # noqa: F401
from test_serve import wait_for
from test_ui_browser import axe, chromium, interface, page  # noqa: F401
from test_ui_schedules import command

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")


@pytest.fixture
def path(interface: Interface, base_url: str, page: Any) -> Iterator[Path]:
    """The project file; the page shows its settings."""
    mine = interface.root.parent / "mine.yaml"
    mine.write_text(FILE.replace("{url}", base_url), encoding="utf-8")
    command(interface.root, "run", str(mine))
    folder = interface.root / "collections" / "default" / "projects" / "desk"
    project = read_id((folder / "project.yaml").read_text(encoding="utf-8"))
    page.get_by_role("heading", name="Save").wait_for()
    page.goto(f"{interface.server.origin}/projects/{project}?tab=settings")
    page.get_by_label("Title").wait_for()
    yield folder / "project.yaml"


def written(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_ac_29_the_form_and_the_text_write_the_same_file(page: Any, path: Path) -> None:
    first = written(path)
    save = page.get_by_role("button", name="Save the settings")
    assert page.get_by_label("Title").input_value() == "Files of the desk"
    assert page.get_by_label("Tags").input_value() == "press\ncity"
    assert save.is_disabled() and axe(page) == []
    page.get_by_label("Title").fill("Files of the library")
    page.get_by_label("Tags").fill("press\ncity")  # the caret is behind it then
    page.get_by_label("Tags").press_sequentially("\nold maps\n")
    page.get_by_label("Rights").fill("CC0-1.0")
    page.get_by_role("group", name="Limits of the project").get_by_label("Time at most").fill("1h")
    page.get_by_text("All settings of the strategy").click()
    page.get_by_label("payload_policy").select_option("auto")
    page.get_by_text("Network", exact=True).click()
    page.get_by_label("Requests a second to one site").fill("0.5")
    save.click()
    page.get_by_role("status").get_by_text("Saved. The next capture").wait_for()
    by_form = written(path)
    page.get_by_role("heading", name="Files of the library").wait_for()
    assert save.is_disabled() and axe(page) == []
    by_hand = (
        first.replace("Files of the desk", "Files of the library")
        .replace("[press,  city]\n", "[press, city, old maps]\nrights: CC0-1.0\n")
        .replace("  max_bytes: 10MB\n", "  max_bytes: 10MB\n  max_duration: 1h\n")
        .replace(
            "  options:\n    # they want the file as it is\n    payload_policy: files-only\n",
            "network:\n  per_host_rps: 0.5\n",
        )
    )
    assert by_form == by_hand

    # the same by typing it, from the same file
    path.write_text(first, encoding="utf-8")
    page.reload()
    page.get_by_role("link", name="Text of the file").click()
    editor = page.get_by_label("Project file")
    assert editor.input_value() == first and save.is_disabled() and axe(page) == []
    editor.fill(by_hand)
    save.click()
    page.get_by_role("status").get_by_text("Saved. The next capture").wait_for()
    assert written(path) == by_form
    page.get_by_role("link", name="Form", exact=True).click()
    assert page.get_by_label("Rights").input_value() == "CC0-1.0"


def test_ac_29_an_error_has_its_place(page: Any, path: Path) -> None:
    first = written(path)
    save = page.get_by_role("button", name="Save the settings")
    limits = page.get_by_role("group", name="Limits of the project")
    limits.get_by_label("Size at most").fill("much")
    save.click()
    alert = page.get_by_role("alert")
    alert.get_by_text("limits.max_bytes").wait_for()
    assert written(path) == first and axe(page) == []
    page.get_by_role("button", name="Discard the changes").click()
    assert limits.get_by_label("Size at most").input_value() == "10MB" and alert.count() == 0

    page.get_by_role("link", name="Text of the file").click()
    editor = page.get_by_label("Project file")
    editor.fill(first.replace("10MB", "much"))
    save.click()
    line = first.splitlines().index("  max_bytes: 10MB") + 1
    alert.get_by_role("button", name=f"Line {line}").click()
    chosen = editor.evaluate("(one) => one.value.slice(one.selectionStart, one.selectionEnd)")
    assert chosen == "  max_bytes: much" and written(path) == first
    assert axe(page) == []
    # what is typed stays while the user looks at something else
    page.get_by_role("tab", name="Captures").click()
    page.get_by_role("table", name="Captures").wait_for()
    page.get_by_role("tab", name="Settings").click()
    page.get_by_text("The text of the file has changes that are not saved").wait_for()
    page.get_by_role("link", name="Text of the file").click()
    assert "much" in editor.input_value()
    page.get_by_role("button", name="Discard the changes").click()
    assert editor.input_value() == first and save.is_disabled()


def test_fr_prj_03_somebody_else_writes_the_file(page: Any, path: Path) -> None:
    first = written(path)
    save = page.get_by_role("button", name="Save the settings")
    page.get_by_label("Title").fill("Mine")
    path.write_text(first.replace("Small ones", "All of them"), encoding="utf-8")
    save.click()
    page.get_by_role("alert").get_by_text("changed meanwhile").wait_for()
    # the form shows the new file with the edit in it
    wait_for(
        lambda: page.get_by_label("Description").input_value() == "All of them", "the new file"
    )
    assert page.get_by_label("Title").input_value() == "Mine"
    save.click()
    page.get_by_role("status").get_by_text("Saved.").wait_for()
    assert written(path) == first.replace("Small ones", "All of them").replace(
        "Files of the desk", "Mine"
    )

    page.get_by_role("link", name="Text of the file").click()
    editor = page.get_by_label("Project file")
    mine = written(path).replace("Mine", "Ours")
    editor.fill(mine)
    path.write_text(first, encoding="utf-8")
    save.click()
    page.get_by_text("The file was changed after you began").wait_for()
    assert editor.input_value() == mine and written(path) == first and save.is_disabled()
    assert axe(page) == []
    page.get_by_role("button", name="Keep my text").click()
    save.click()
    page.get_by_role("status").get_by_text("Saved.").wait_for()
    assert written(path) == mine
    # a form of the same page writes the same file, and the text follows
    page.get_by_role("button", name="Save by a schedule").click()
    page.get_by_role("button", name="Save the schedule").click()
    wait_for(lambda: "schedule:" in editor.input_value(), "the text with the schedule")
    assert editor.input_value() == written(path)


def test_fr_ui_08_the_form_is_below_the_choice(page: Any, path: Path) -> None:
    """In every language: beside it, when the texts are short enough, the choice is a column."""
    choice = page.get_by_role("navigation", name="How to change the settings")
    form = page.locator("form").filter(has=page.get_by_label("Title"))
    for width in (1200, 1900, 375):
        page.set_viewport_size({"width": width, "height": 900})
        above, below = choice.bounding_box(), form.bounding_box()
        assert above["height"] < 60 and above["y"] + above["height"] <= below["y"], width
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_fr_job_08_a_change_names_the_interrupted_capture(page: Any, path: Path) -> None:
    waits = page.get_by_text("An interrupted capture waits to go on")
    page.get_by_label("Title").fill("Mine")
    assert waits.count() == 0
    partial = path.parent / "captures" / "20261228T100000Z-0000.partial"
    partial.mkdir()
    about = {"capture_id": "cap_0", "strategy": "file.http", "started_at": "2026-12-28T10:00:00Z"}
    (partial / "maruvan-resume.json").write_text(json.dumps(about), encoding="utf-8")
    page.reload()  # which the browser asks about, and Playwright says yes
    page.get_by_label("Title").wait_for()
    assert waits.count() == 0  # nothing is changed yet
    page.get_by_label("Title").fill("Mine")
    waits.wait_for()
    page.get_by_role("link", name="Text of the file").click()
    assert waits.count() == 0
    page.get_by_label("Project file").fill(written(path).replace("10MB", "20MB"))
    waits.wait_for()


def test_fr_prj_03_a_broken_file_is_mended_in_the_text(page: Any, path: Path) -> None:
    first = written(path)
    path.write_text(first.replace("[press,", "[press: {"), encoding="utf-8")
    page.reload()
    page.get_by_text("so there is no form").wait_for()
    assert axe(page) == []
    page.get_by_role("link", name="Text of the file").click()
    page.get_by_role("alert").get_by_role("button", name="Line").first.wait_for()
    page.get_by_label("Project file").fill(first)
    page.get_by_role("button", name="Save the settings").click()
    page.get_by_role("status").get_by_text("Saved.").wait_for()
    assert written(path) == first
    page.get_by_role("link", name="Form", exact=True).click()
    assert page.get_by_label("Title").input_value() == "Files of the desk"
