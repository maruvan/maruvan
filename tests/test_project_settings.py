"""The settings of a project over the API of ``maruvan serve`` (FR-PRJ-03, FR-PRJ-15, FR-VIEW-04,
AC-29, ADR-0055): the form and the text write the same file, and no edit is lost."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from http_server import serve
from maruvan_cli.serve import Interface
from maruvan_core.errors import ConflictError
from maruvan_core.registry import discover_strategies
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.scheduler import is_paused, pause
from maruvan_core.storage import Storage, read_id
from maruvan_core.transfer import (
    FileChanged,
    InvalidProject,
    change_stored,
    read_stored,
    store_project,
)
from test_serve import ask, finished, interface, storage

__all__ = ["interface", "storage"]  # fixtures

FILE = """\
# The press of the city, asked by the library
maruvan: "1.0"
kind: project
name: desk
title: "Files of the desk"  # as on the door
description: Small ones
tags: [press,  city]

target:
  url: {url}/file.bin
  type: file

# not more than the mail takes
limits:
  max_bytes: 10MB
strategy:
  id: file.http
  options:
    # they want the file as it is
    payload_policy: files-only
"""


STRATEGIES = {entry.strategy.id: entry.strategy for entry in discover_strategies()}


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def stored(interface: Interface, base_url: str, text: str = FILE) -> tuple[str, Path]:
    """The project of a file that the user wrote."""
    mine = interface.root.parent / "mine.yaml"
    mine.write_text(text.replace("{url}", base_url), encoding="utf-8")
    result = run_project(RunRequest(path=mine, storage_root=interface.root))
    assert result.exit_code == 0, result
    folder = interface.root / "collections" / "default" / "projects" / "desk"
    return str(read_id((folder / "project.yaml").read_text(encoding="utf-8"))), folder


def text_of(interface: Interface, project: str) -> dict[str, Any]:
    status, document = ask(interface, "GET", f"/projects/{project}/yaml")
    assert status == 200, document
    return document


def test_ac_29_the_form_and_the_text_write_the_same_file(
    interface: Interface, base_url: str
) -> None:
    project, folder = stored(interface, base_url)
    path = folder / "project.yaml"
    first = text_of(interface, project)
    assert first["text"] == path.read_text(encoding="utf-8") and first["problems"] == []
    assert first["project"]["limits"] == {"max_bytes": "10MB"}
    # what the form sends: only what the user changed
    change = {
        "title": "Files of the library",
        "tags": ["press", "city", "2026"],
        "rights": "CC0-1.0",
        "limits": {"max_duration": "1h"},
        "strategy": {"options": {"payload_policy": None, "max_bytes": 5_000_000}},
    }
    body = {"change": change, "sha256": first["sha256"]}
    status, by_form = ask(interface, "PATCH", f"/projects/{project}", body)
    assert status == 200, by_form
    assert by_form["text"] == path.read_text(encoding="utf-8")
    # what the user would type
    by_hand = (
        first["text"]
        .replace("Files of the desk", "Files of the library")
        .replace("[press,  city]\n", "[press, city, '2026']\nrights: CC0-1.0\n")
        .replace("  max_bytes: 10MB\n", "  max_bytes: 10MB\n  max_duration: 1h\n")
        .replace("    payload_policy: files-only\n", "    max_bytes: 5000000\n")
    )
    assert by_form["text"] == by_hand
    # and the same file through the text
    path.write_text(first["text"], encoding="utf-8")
    body = {"text": by_hand, "sha256": first["sha256"]}
    status, by_text = ask(interface, "PUT", f"/projects/{project}/yaml", body)
    assert status == 200 and by_text == by_form
    # the list of projects has the new title, and the captures are still there
    status, listed = ask(interface, "GET", "/projects?q=library")
    assert [one["title"] for one in listed["projects"]] == ["Files of the library"]
    status, detail = ask(interface, "GET", f"/projects/{project}")
    assert detail["title"] == "Files of the library" and len(detail["captures"]) == 1
    assert detail["resource_type"] == "file" and detail["last_capture_at"]
    # the next capture is made with it
    status, started = ask(interface, "POST", f"/projects/{project}/run", {})
    job = finished(interface, started["job"]["job_id"])
    assert job["state"] == "completed", job
    newest = max((folder / "captures").iterdir(), key=lambda one: one.name)
    assert "Files of the library" in (newest / "project.yaml").read_text(encoding="utf-8")


def test_ac_29_a_file_with_an_error_is_not_written(interface: Interface, base_url: str) -> None:
    project, folder = stored(interface, base_url)
    path = folder / "project.yaml"
    before = path.read_text(encoding="utf-8")
    now = text_of(interface, project)

    def put(text: str) -> dict[str, Any]:
        body = {"text": text, "sha256": now["sha256"]}
        status, answer = ask(interface, "PUT", f"/projects/{project}/yaml", body)
        assert status == 422 and answer["error"]["code"] == "invalid", answer
        assert path.read_text(encoding="utf-8") == before
        return dict(answer["error"]["problems"][0])

    line = before.splitlines().index("limits:") + 1
    assert "'limit' does not match" in put(before.replace("limits:", "limit:"))["message"]
    wrong = put(before.replace("10MB", "much"))
    assert wrong["path"] == "limits.max_bytes" and wrong["line"] == line + 1
    wrong = put(before.replace("tags: [press,", "tags: [press: {"))
    assert wrong["line"]
    wrong = put(before.replace("  max_bytes: 10MB", "  max_bytes: 10MB: 1"))
    assert wrong["line"] == line + 1
    assert put("")["message"].startswith("project file must be a mapping")
    # no secret comes into the file, whoever writes it
    assert "secrets are not allowed" in put(before + "x-mine:\n  password: abc\n")["message"]
    for change in ({"title": None}, {"limits": {"max_bytes": "much"}}, {"colour": "red"}):
        body = {"change": change, "sha256": now["sha256"]}
        status, answer = ask(interface, "PATCH", f"/projects/{project}", body)
        assert status == 422 and answer["error"]["problems"], (change, answer)
        assert path.read_text(encoding="utf-8") == before


def test_fr_prj_12_the_file_stays_that_of_this_project(interface: Interface, base_url: str) -> None:
    project, folder = stored(interface, base_url)
    now = text_of(interface, project)
    other = "prj_01JZZZZZZZZZZZZZZZZZZZZZZZ"
    for old, new, path in (
        (project, other, "id"),
        ("name: desk\n", "name: chair\n", "name"),
        ("name: desk\n", "name: desk\ncollection: news\n", "collection"),
    ):
        body = {"text": now["text"].replace(old, new), "sha256": now["sha256"]}
        status, answer = ask(interface, "PUT", f"/projects/{project}/yaml", body)
        assert status == 422, answer
        problem = answer["error"]["problems"][0]
        line = next(n for n, one in enumerate(body["text"].splitlines(), 1) if one.startswith(path))
        assert problem["path"] == path and problem["line"] == line
    # the collection that it has may be written
    body = {
        "text": now["text"].replace("name: desk\n", "name: desk\ncollection: default\n"),
        "sha256": now["sha256"],
    }
    assert ask(interface, "PUT", f"/projects/{project}/yaml", body)[0] == 200
    assert read_stored(folder).problems == []
    assert ask(interface, "GET", "/projects/prj_none/yaml")[0] == 404


def test_fr_prj_03_a_change_of_somebody_else_is_not_lost(
    interface: Interface, base_url: str
) -> None:
    project, folder = stored(interface, base_url)
    path = folder / "project.yaml"
    seen = text_of(interface, project)
    path.write_text(seen["text"].replace("Small ones", "All of them"), encoding="utf-8")
    now = path.read_text(encoding="utf-8")
    for method, where, body in (
        ("PATCH", "", {"change": {"title": "Mine"}}),
        ("PUT", "/yaml", {"text": seen["text"].replace("desk", "door")}),
    ):
        request = {**body, "sha256": seen["sha256"]}
        status, answer = ask(interface, method, f"/projects/{project}{where}", request)
        assert status == 409 and answer["error"]["code"] == "file_changed", answer
        assert path.read_text(encoding="utf-8") == now
    # with the file as it is now the form changes its own fields only
    body = {"change": {"title": "Mine"}, "sha256": text_of(interface, project)["sha256"]}
    status, answer = ask(interface, "PATCH", f"/projects/{project}", body)
    assert answer["project"]["title"] == "Mine"
    assert answer["project"]["description"] == "All of them"


def test_fr_prj_15_the_file_of_the_user_does_not_undo_an_edit(
    interface: Interface, base_url: str
) -> None:
    """Also after a run from the storage, by a schedule or by a click: it said before that both
    files are the same again."""
    project, folder = stored(interface, base_url)
    path, mine = folder / "project.yaml", interface.root.parent / "mine.yaml"
    body = {"change": {"rights": "CC0-1.0"}, "sha256": text_of(interface, project)["sha256"]}
    assert ask(interface, "PATCH", f"/projects/{project}", body)[0] == 200
    assert run_project(RunRequest(path=path, storage_root=interface.root)).exit_code == 0
    refused = run_project(RunRequest(path=mine, storage_root=interface.root))
    assert refused.exit_code == 6 and "--force" in str(refused.message)
    assert "rights: CC0-1.0" in path.read_text(encoding="utf-8")
    # nor does an agent with `replace` of the MCP server
    theirs = mine.read_text(encoding="utf-8").replace("Small ones", "Theirs")
    with pytest.raises(ConflictError):
        store_project(Storage(interface.root), theirs, STRATEGIES, replace=True)
    assert "rights: CC0-1.0" in path.read_text(encoding="utf-8")
    # the user writes it into the own file: both are the same again, and that file leads
    mine.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    assert run_project(RunRequest(path=mine, storage_root=interface.root)).exit_code == 0
    mine.write_text(mine.read_text(encoding="utf-8").replace("CC0-1.0", "CC-BY-4.0"), "utf-8")
    assert run_project(RunRequest(path=mine, storage_root=interface.root)).exit_code == 0
    assert "CC-BY-4.0" in path.read_text(encoding="utf-8")


def test_fr_sch_01_a_schedule_in_the_text_runs(interface: Interface, base_url: str) -> None:
    project, folder = stored(interface, base_url)
    now = text_of(interface, project)
    # far enough that this test does not wait for a run
    text = now["text"] + "schedule:\n  every: 30d\n"
    pause(folder, "agent")
    body = {"text": text, "sha256": now["sha256"]}
    status, now = ask(interface, "PUT", f"/projects/{project}/yaml", body)
    assert status == 200 and not is_paused(folder)
    status, schedule = ask(interface, "GET", f"/schedules/{project}")
    assert schedule["schedule"]["every"] == "30d" and schedule["next_run_at"], schedule
    # another field says nothing about it: a pause stays
    pause(folder)
    body = {"change": {"rights": "CC0-1.0"}, "sha256": now["sha256"]}
    status, now = ask(interface, "PATCH", f"/projects/{project}", body)
    assert status == 200 and is_paused(folder)
    body = {"change": {"schedule": None}, "sha256": now["sha256"]}
    status, now = ask(interface, "PATCH", f"/projects/{project}", body)
    assert status == 200 and "schedule" not in now["project"] and not is_paused(folder)
    assert "every" not in now["text"]


def test_fr_prj_03_a_broken_file_can_be_mended(interface: Interface, base_url: str) -> None:
    project, folder = stored(interface, base_url)
    path = folder / "project.yaml"
    good = path.read_text(encoding="utf-8")
    path.write_text(good.replace("tags: [press,", "tags: [press: {"), encoding="utf-8")
    broken = text_of(interface, project)
    assert broken["project"] is None and broken["problems"][0]["severity"] == "error"
    assert broken["problems"][0]["line"]
    # a field cannot be changed in it, and the error says why
    body: dict[str, Any] = {"change": {"title": "Mine"}, "sha256": broken["sha256"]}
    status, answer = ask(interface, "PATCH", f"/projects/{project}", body)
    assert status == 422 and answer["error"]["problems"][0]["line"], answer
    status, answer = ask(interface, "PUT", f"/projects/{project}/keep", {"last": 3})
    assert status == 422 and answer["error"]["code"] == "invalid", answer
    body = {"text": good, "sha256": broken["sha256"]}
    status, mended = ask(interface, "PUT", f"/projects/{project}/yaml", body)
    assert status == 200 and mended["problems"] == [] and mended["project"]["title"]


def test_fr_prj_03_a_project_in_json(interface: Interface, base_url: str) -> None:
    text = json.dumps(
        {
            "maruvan": "1.0",
            "kind": "project",
            "name": "desk",
            "title": "Desk",
            "description": "Small ones",
            "target": {"url": f"{base_url}/file.bin"},
            "strategy": {"id": "file.http"},
        }
    )
    project, folder = stored(interface, base_url, text)
    now = text_of(interface, project)
    body = {"change": {"limits": {"max_bytes": "5MB"}}, "sha256": now["sha256"]}
    status, answer = ask(interface, "PATCH", f"/projects/{project}", body)
    assert status == 200, answer
    assert json.loads((folder / "project.yaml").read_text())["limits"] == {"max_bytes": "5MB"}


def test_fr_prj_03_a_running_capture_does_not_hold_the_file(
    interface: Interface, base_url: str
) -> None:
    """The edit is for the next capture: a run reads the file when it starts."""
    project, folder = stored(interface, base_url)
    with Storage.lock(folder):
        now = text_of(interface, project)
        body = {"change": {"title": "Mine"}, "sha256": now["sha256"]}
        assert ask(interface, "PATCH", f"/projects/{project}", body)[0] == 200
    with pytest.raises(FileChanged):
        change_stored(folder, lambda text: text + "\n", expected=now["sha256"])
    with pytest.raises(InvalidProject):
        change_stored(folder, lambda text: text.replace("name: desk", "name: door"))
