"""A list of links in the interface (FR-UI-01, FR-DET-11, FR-RUL-03, ADR-0066): what each link is,
what the policies choose, one project for each, a stop and another try."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

import maruvan_core.detect as detect_module
from http_server import serve
from maruvan_cli.serve import Interface, batches
from maruvan_cli.serve import detections as detections_module
from maruvan_core.project import load_project
from maruvan_schemas import load
from test_serve import ask, finished, listening, wait_for


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture
def interface(tmp_path: Path) -> Iterator[Interface]:
    with Interface(tmp_path / "storage", verify_every=0) as running:
        yield running


def ready(interface: Interface, batch_id: str, language: str = "en") -> dict[str, Any]:
    def done() -> dict[str, Any] | None:
        status, batch = ask(interface, "GET", f"/batches/{batch_id}?language={language}")
        assert status == 200, batch
        return batch if batch["state"] == "done" else None

    return wait_for(done, "the batch")


def recognized(interface: Interface, *lines: str) -> dict[str, Any]:
    status, batch = ask(interface, "POST", "/batches", {"text": "\n".join(lines)})
    assert status == 202, batch
    return ready(interface, batch["batch_id"])


def order(link: dict[str, Any], policy: str = "recommended", **fields: Any) -> dict[str, Any]:
    """The request of the page for a project by the policy."""
    return {"detection_id": link["detection_id"], **link["choices"][policy], **fields}


def test_fr_ui_01_every_line_is_a_detection(interface: Interface, base_url: str) -> None:
    lines = [
        "# campaign 2026",
        f"{base_url}/file.bin  # the file",
        "",
        f"{base_url}/missing",
        "not a link",
        f"{base_url}/file.bin?utm_source=mail",
    ]
    with listening(interface) as events:
        batch = recognized(interface, *lines)
        events.wait("detect.batch", batch_id=batch["batch_id"], state="done")
    file, missing, wrong = batch["links"]
    assert [(one["line"], one["state"]) for one in batch["links"]] == [
        (2, "done"),
        (4, "done"),
        (5, "failed"),
    ]
    assert wrong["error"]["code"] == "usage" and wrong["result"] is wrong["choices"] is None
    assert missing["result"]["availability"] == "not_found"
    assert missing["choices"] == {"recommended": None, "warc_only": None}

    (candidate,) = file["result"]["candidates"]
    assert candidate["resource_type"] == "file" and "evidence" not in candidate
    way = {"candidate_id": candidate["candidate_id"], "strategy_id": "file.http"}
    assert file["choices"]["recommended"] == {**way, "options": {}}
    assert file["choices"]["warc_only"] == {**way, "options": {"payload_policy": "warc-only"}}
    Draft202012Validator(load("detection")).validate(file["result"])

    # the card of one link has all of it, in the language of the user
    path = f"/detect/{file['detection_id']}?language=ru"
    status, whole = ask(interface, "GET", path)
    assert status == 200 and whole["url"] == f"{base_url}/file.bin"
    assert whole["result"]["language"] == "ru" and whole["result"]["candidates"][0]["evidence"]
    assert ready(interface, batch["batch_id"], "ru")["links"][0]["result"]["language"] == "ru"


def test_fr_prj_09_a_project_for_every_link(
    interface: Interface, base_url: str, tmp_path: Path
) -> None:
    batch = recognized(interface, f"{base_url}/file.bin", f"{base_url}/plain/data.csv")
    first, second = batch["links"]
    status, made = ask(interface, "POST", "/projects", order(first, "warc_only", name="same"))
    assert status == 201 and finished(interface, made["job"]["job_id"])["state"] == "completed"
    # a name that is taken: refused for one link, numbered in a list
    request = order(second, name="same", run=False)
    assert ask(interface, "POST", "/projects", request)[1]["error"]["code"] == "project_exists"
    status, other = ask(interface, "POST", "/projects", {**request, "free_name": True})
    assert status == 201 and other["project"]["name"] == "same-2"
    folder = tmp_path / "storage/collections/default/projects/same"
    options = load_project(folder / "project.yaml").data["strategy"]["options"]
    assert options == {"payload_policy": "warc-only"}

    links = ready(interface, batch["batch_id"])["links"]
    assert [one["project"]["project_id"] for one in links] == [
        made["project"]["project_id"],
        other["project"]["project_id"],
    ]
    # another list says what is saved already
    (again,) = recognized(interface, f"{base_url}/file.bin")["links"]
    (candidate,) = again["result"]["candidates"]
    assert again["project"] is None
    assert again["known"] == {
        candidate["candidate_id"]: {
            "project_id": made["project"]["project_id"],
            "title": made["project"]["title"],
        }
    }


def test_fr_ui_02_a_batch_is_cancelled_and_goes_on(
    interface: Interface, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, blocked = detect_module._detect, threading.Event()
    blocked.set()

    async def slow(value: str, **more: Any) -> dict[str, dict[str, Any]]:
        while blocked.is_set() and value.endswith(".csv"):
            await asyncio.sleep(0.02)
        return await real(value, **more)

    monkeypatch.setattr(detect_module, "_detect", slow)
    text = f"{base_url}/file.bin\n{base_url}/plain/data.csv"
    batch_id = ask(interface, "POST", "/batches", {"text": text})[1]["batch_id"]

    def states() -> list[str]:
        links = ask(interface, "GET", f"/batches/{batch_id}")[1]["links"]
        return [one["state"] for one in links]

    wait_for(lambda: states() == ["done", "running"], "the first link")
    ids = [one["detection_id"] for one in ask(interface, "GET", f"/batches/{batch_id}")[1]["links"]]
    path, body = f"/batches/{batch_id}/again", {"detection_ids": ids[1:]}
    assert ask(interface, "POST", path, body)[1]["error"]["code"] == "busy"
    status, batch = ask(interface, "DELETE", f"/batches/{batch_id}")
    assert status == 200 and [one["state"] for one in batch["links"]] == ["done", "cancelled"]
    assert ready(interface, batch_id)["links"][0]["choices"]["recommended"]

    blocked.clear()
    status, batch = ask(interface, "POST", path, body)
    assert status == 202
    batch = ready(interface, batch_id)
    assert [(one["detection_id"], one["state"]) for one in batch["links"]] == [
        (ids[0], "done"),
        (ids[1], "done"),
    ]
    unknown = {"detection_ids": ["det_none"]}
    assert ask(interface, "POST", path, unknown)[1]["error"]["code"] == "not_found"


def test_a_list_that_cannot_be_taken(interface: Interface, monkeypatch: pytest.MonkeyPatch) -> None:
    status, document = ask(interface, "POST", "/batches", {"text": "# nothing\n\n"})
    assert (status, document["error"]["code"]) == (400, "usage")
    monkeypatch.setattr(detections_module, "MAX_LINKS", 2)
    status, document = ask(interface, "POST", "/batches", {"text": "a b\nc d\ne f"})
    assert (status, document["error"]["code"]) == (422, "too_many_links")
    assert document["error"]["details"] == {"links": 3, "limit": 2}
    assert ask(interface, "GET", "/batches/bat_none")[0] == 404


def test_the_last_lists_are_kept(interface: Interface, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(detections_module, "KEPT_BATCHES", 2)
    made = [recognized(interface, f"{word} is no link") for word in ("one", "two", "three")]
    found = [ask(interface, "GET", f"/batches/{batch['batch_id']}")[0] for batch in made]
    assert found == [404, 200, 200]
    gone = made[0]["links"][0]["detection_id"]
    assert ask(interface, "GET", f"/detect/{gone}")[0] == 404


def _candidate(name: str, *offers: tuple[str, list[str]]) -> dict[str, Any]:
    return {
        "candidate_id": name,
        "resource_type": name,
        "scope": "site",
        "canonical_url": f"https://{name}.example/",
        "strategies": [
            {"strategy_id": strategy, "recommended": place == 0, "requires": requires}
            for place, (strategy, requires) in enumerate(offers)
        ],
    }


@pytest.mark.parametrize(
    ("candidates", "recommended", "warc_only"),
    [
        # the best way needs a login: the next one that works is taken
        (
            [_candidate("a", ("x.api", ["credential:x"]), ("web.site.http", []))],
            "web.site.http",
            "web.site.http",
        ),
        # a video is not saved as a page because its tool is not there
        (
            [_candidate("a", ("video.ytdlp", ["tool:yt-dlp"])), _candidate("b", ("web.page", []))],
            None,
            "web.page",
        ),
        ([_candidate("a"), _candidate("b", ("x.feed", []))], "x.feed", None),
        ([], None, None),
    ],
)
def test_fr_rul_03_policies_take_what_works_here(
    candidates: list[dict[str, Any]], recommended: str | None, warc_only: str | None
) -> None:
    def usable(offer: dict[str, Any]) -> bool:
        return not offer["requires"]

    detection = {"normalized_url": "https://a.example/", "candidates": candidates}
    found = batches.choices(detection, usable)
    assert [found[one] and found[one]["strategy_id"] for one in ("recommended", "warc_only")] == [
        recommended,
        warc_only,
    ]


def test_usable_here_knows_logins_and_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    strategies = [{"id": "a", "available": True}, {"id": "b", "available": False}]
    monkeypatch.setattr(batches, "describe", lambda: {"strategies": strategies})
    usable = batches.usable_here()
    assert usable({"strategy_id": "a", "requires": ["browser"]})
    assert not usable({"strategy_id": "a", "requires": ["credential:telegram"]})
    assert not usable({"strategy_id": "b"})
