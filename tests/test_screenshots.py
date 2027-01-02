"""The screenshots of a page in two captures (FR-DIFF-05, ADR-0071): in ``maruvan captures diff``
and in the API of ``maruvan serve``. How a browser takes them is in ``test_web_page_browser.py``,
the page that shows them in ``test_ui_diff.py``."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from channel_fixture import png
from history_fixture import SITE, Past
from maruvan_cli.serve import Interface
from maruvan_core import screenshots as module
from maruvan_core.compare import compare_captures
from maruvan_core.notify import _large_changes
from maruvan_core.screenshots import compare_screenshots
from maruvan_core.storage import Storage
from maruvan_core.viewer import page_thumbnails
from screenshot_fixture import shot_capture
from test_compare import cli
from test_serve import ask, wait_for
from test_serve_feed import get

RED, BLUE, GREEN = (200, 40, 40), (40, 40, 200), (40, 140, 60)
Document = dict[str, Any]


@pytest.fixture
def past(tmp_path: Path) -> Past:
    return Past(tmp_path / "storage")


def shown(past: Past, first: str, second: str) -> list[Document]:
    return compare_screenshots(past.folder(first), past.folder(second))


def sides(one: Document) -> tuple[str, bool, bool, bool]:
    return one["url"].removeprefix(SITE), one["same"], bool(one["before"]), bool(one["after"])


def test_fr_diff_05_the_pages_of_both_captures(past: Past) -> None:
    first = shot_capture(past, {"a": RED, "gone": RED, "b": BLUE, "lost": RED, "never": None})
    second = shot_capture(past, {"new": RED, "b": GREEN, "a": RED, "lost": None, "never": None})
    found = shown(past, first, second)
    # in the order of the later capture, then what only the earlier one has
    assert [sides(one) for one in found] == [
        ("new", False, False, True),
        ("b", False, True, True),
        ("a", True, True, True),
        ("gone", False, True, False),
        ("lost", False, True, False),
    ]
    assert found[1]["title"] == "Page b" and found[3]["title"] == "Page gone"
    picture = past.folder(second) / "data/screenshots/2.png"
    assert found[1]["after"] == {"path": str(picture), "width": 64, "height": 48, "whole": True}
    assert found[1]["before"]["path"] == str(past.folder(first) / "data/screenshots/3.png")


def test_fr_diff_05_a_page_is_the_address_that_was_asked_for(past: Past) -> None:
    asked = {"requested_url": f"{SITE}news"}
    first = shot_capture(past, {"2026/05": RED}, **{"2026/05": asked})
    second = shot_capture(past, {"2026/06": BLUE}, **{"2026/06": asked})
    assert [sides(one) for one in shown(past, first, second)] == [("news", False, True, True)]


@pytest.mark.parametrize("note", ["screenshot_cut", "screenshot_viewport_only", "other"])
def test_fr_diff_05_a_picture_that_is_not_whole_says_so(past: Past, note: str) -> None:
    capture = shot_capture(past, {"a": RED}, a={"notes": [note]})
    [found] = shown(past, capture, capture)
    assert found["after"]["whole"] == (note == "other")


@pytest.mark.parametrize(
    "name",
    [
        "../../maruvan.json",
        "data/screenshots/../../maruvan.json",
        "data/screenshots/1.png\n",
        "data/screenshots/7.png",
        "/etc/hosts",
        "data/screenshots/1.thumb.webp",
        ["data/screenshots/1.png"],
        None,
    ],
)
def test_fr_diff_05_an_imported_package_may_say_anything(past: Past, name: Any) -> None:
    capture = shot_capture(past, {"a": RED}, a={"screenshot": name})
    assert shown(past, capture, capture) == []


def test_fr_diff_05_only_a_picture_of_the_package_is_shown(past: Past, tmp_path: Path) -> None:
    capture = shot_capture(past, {"a": RED, "b": RED, "c": RED, "d": RED})
    folder = past.folder(capture) / "data/screenshots"
    (folder / "1.png").write_bytes(b"<html>")
    (folder / "2.png").write_bytes(png(64, 48, RED)[:20])
    (folder / "3.png").unlink()
    assert [sides(one)[0] for one in shown(past, capture, capture)] == ["d"]
    if sys.platform == "win32":
        return  # needs a right of its own
    (tmp_path / "other.png").write_bytes(png(64, 48, BLUE))
    (folder / "3.png").symlink_to(tmp_path / "other.png")
    assert [sides(one)[0] for one in shown(past, capture, capture)] == ["d"]
    folder.rename(tmp_path / "elsewhere")
    folder.symlink_to(tmp_path / "elsewhere")
    assert shown(past, capture, capture) == [] and page_thumbnails(past.folder(capture)) == {}


def test_fr_diff_05_a_capture_without_pictures_is_not_read(
    past: Past, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture = shot_capture(past, {"a": None})
    shutil.rmtree(past.folder(capture) / "data/screenshots")
    monkeypatch.setattr(module, "iter_entities", lambda _: pytest.fail("it was read"))
    assert shown(past, capture, capture) == []


def test_fr_diff_05_the_command_names_the_files(past: Past) -> None:
    first = shot_capture(past, {"a": RED, "b": BLUE})
    second = shot_capture(past, {"a": RED, "b": GREEN, "c": RED})
    said = json.loads(cli(past, "--json").stdout)
    assert said["screenshots"] == shown(past, first, second)
    assert said["counts"]["new"] == 1 and said["counts"]["changed"] == 0
    old, new = (past.folder(one) / "data/screenshots" for one in (first, second))
    assert cli(past).stdout.splitlines()[-9:] == [
        f"screenshots of {SITE}a, the same picture:",
        f"  from: {old / '1.png'}",
        f"  to:   {new / '1.png'}",
        f"screenshots of {SITE}b:",
        f"  from: {old / '2.png'}",
        f"  to:   {new / '2.png'}",
        f"screenshots of {SITE}c:",
        "  from: none",
        f"  to:   {new / '3.png'}",
    ]


def test_fr_diff_05_only_the_first_page_of_the_list_has_them(past: Past) -> None:
    shot_capture(past, {"a": RED})
    shot_capture(past, {name: RED for name in "abc"})
    said = json.loads(cli(past, "--limit", "1", "--json").stdout)
    assert len(said["screenshots"]) == 3
    rest = json.loads(cli(past, "--limit", "1", "--cursor", said["next_cursor"], "--json").stdout)
    assert len(rest["items"]) == 1 and rest["screenshots"] == []


def test_fr_diff_05_notifications_do_not_compare_pictures(
    past: Past, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = (shot_capture(past, {"a": color}) for color in (RED, BLUE))
    monkeypatch.setattr(module, "screenshots", lambda _: pytest.fail("they were compared"))
    assert _large_changes(Storage(past.storage), past.directory, first, second, 0.5) == 0
    with pytest.raises(pytest.fail.Exception):
        compare_captures(Storage(past.storage), past.directory, [first, second])


def test_fr_diff_05_the_interface_gets_the_pictures(past: Past) -> None:
    first = shot_capture(past, {"a": RED, "b": BLUE})
    second = shot_capture(past, {"a": GREEN})
    with Interface(past.storage, verify_every=0) as interface:
        wait_for(lambda: ask(interface, "GET", "/projects")[1]["projects"], "the project")
        status, found = ask(interface, "GET", f"/captures/{first}/diff/{second}")
        assert status == 200
        assert [(one["url"], one["same"]) for one in found["screenshots"]] == [
            (f"{SITE}a", False),
            (f"{SITE}b", False),
        ]
        both, old = found["screenshots"]
        assert set(both["before"]) == {"file_url", "width", "height", "whole"}
        for side, color in ((both["before"], RED), (both["after"], GREEN), (old["before"], BLUE)):
            answer, data = get(side["file_url"])
            assert (answer.status, data) == (200, png(64, 48, color))
            assert answer.headers["Content-Type"] == "image/png"
            assert answer.headers["Content-Disposition"].startswith("inline")
        assert old["after"] is None


def test_fr_diff_04_the_interface_gets_the_numbers(past: Past) -> None:
    for names in ("a", "ab", "abcd"):
        shot_capture(past, {name: RED for name in names})
    with Interface(past.storage, verify_every=0) as interface:
        wait_for(lambda: ask(interface, "GET", "/projects")[1]["projects"], "the project")
        path = f"/projects/{past.project_id}/timeline"
        status, found = ask(interface, "GET", path)
        assert (status, found["damaged"]) == (200, 0)
        assert [one["counts"]["there"] for one in found["captures"]] == [1, 2, 4]
        assert [one["kinds"]["page"]["changes"]["new"] for one in found["captures"]] == [1, 1, 2]
        assert ask(interface, "GET", "/projects/prj_0/timeline")[0] == 404
