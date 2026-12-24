"""Folders and files in the API of ``maruvan serve`` (FR-VIEW-06, FR-VIEW-30 to FR-VIEW-33) and
the server that gives the files (NFR-SEC-02, ADR-0042)."""

from __future__ import annotations

import statistics
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import pytest

from channel_fixture import CAPTURE
from folder_fixture import Folder
from maruvan_cli.serve import Interface
from maruvan_cli.serve.routes import ROUTES
from test_serve import ask, send
from test_serve_feed import get

FILES = f"/captures/{CAPTURE}/files"


@pytest.fixture
def interface(tmp_path: Path) -> Iterator[Interface]:
    Folder(120).write(tmp_path / "storage")
    with Interface(tmp_path / "storage", verify_every=0) as running:
        yield running


def url_of(interface: Interface, entity_id: str) -> str:
    _, item = ask(interface, "GET", f"{FILES}/item?item={quote(entity_id)}")
    return str(item["file_url"])


def test_fr_view_06_a_folder_opens_as_files(interface: Interface) -> None:
    status, view = ask(interface, "POST", f"/captures/{CAPTURE}/view", {"language": "en"})
    assert status == 200
    assert (view["mode"], view["url"]) == ("files", None)
    assert (view["can_files"], view["can_feed"], view["can_replay"]) == (True, False, False)
    _, plain = ask(interface, "POST", f"/captures/{CAPTURE}/view", {"mode": "static"})
    assert plain["mode"] == "static" and plain["url"] and plain["can_files"]
    status, document = ask(interface, "POST", f"/captures/{CAPTURE}/view", {"mode": "feed"})
    assert (status, document["error"]["code"]) == (400, "usage")
    assert ask(interface, "GET", f"/captures/{CAPTURE}/feed")[0] == 400


def test_fr_view_30_to_32_what_the_api_gives(interface: Interface) -> None:
    _, about = ask(interface, "GET", FILES)
    assert (about["start"], about["folders"]) == ("ent_root", 7)
    _, page = ask(interface, "GET", f"{FILES}/list?folder=ent_many&sort=date&reverse=true&limit=2")
    assert page["total"] == 120
    assert [one["name"] for one in page["entries"]] == ["record 119.txt", "record 118.txt"]
    _, found = ask(interface, "GET", f"{FILES}/list?q=treasure")
    assert [one["name"] for one in found["entries"][0]["path"]][-1] == "deepest"
    _, tree = ask(interface, "GET", f"{FILES}/folders?parent=ent_deep")
    assert tree == {"total": 1, "folders": [{"id": "ent_deeper", "name": "deeper", "folders": 1}]}
    _, item = ask(interface, "GET", f"{FILES}/item?item=ent_docs_changed.txt")
    assert item["match"] is False and item["entity"]["id"] == "ent_docs_changed.txt"
    assert item["next"]["name"] == "huge.zip"
    _, missing = ask(interface, "GET", f"{FILES}/item?item=ent_docs_huge.zip")
    assert (missing["file_url"], missing["reason"]) == (None, "max_file_size")
    _, text = ask(interface, "GET", f"{FILES}/content?item=ent_root_README.md")
    picture = next(node for node in text["nodes"] if node["kind"] == "image")
    assert get(picture["file_url"])[1].startswith(b"\x89PNG")


def test_what_the_capture_does_not_have_is_said(interface: Interface) -> None:
    for path, status, code in (
        (f"{FILES}/list?folder=ent_nothing", 404, "not_found"),
        (f"{FILES}/item?item=ent_nothing", 404, "not_found"),
        (f"{FILES}/item", 422, "invalid_request"),
        (f"{FILES}/content?item=ent_docs_huge.zip", 404, "not_found"),
        (f"{FILES}/content?item=ent_docs_blob.xyz", 400, "usage"),
        (f"{FILES}/list?sort=smell", 422, "invalid_request"),
        (f"{FILES}/list?limit=1000", 422, "invalid_request"),
        ("/captures/cap_nothing/files", 404, "not_found"),
    ):
        answer = ask(interface, "GET", path)
        assert (answer[0], answer[1]["error"]["code"]) == (status, code), path


def test_fr_view_33_nothing_is_opened_by_itself(interface: Interface) -> None:
    """Only pictures, sound, films and PDF are shown in place, on an origin of their own and
    without scripts; every other file is downloaded."""
    for name in ("page.html", "setup.exe", "log.txt", "blob.xyz"):
        response, _ = get(url_of(interface, f"ent_docs_{name}"))
        assert response.headers["Content-Type"] == "application/octet-stream", name
        assert response.headers["Content-Disposition"].startswith("attachment;"), name
    for entity_id, mime in (
        ("ent_docs_report.pdf", "application/pdf"),
        ("ent_photos_drawing.svg", "image/svg+xml"),
        ("ent_photos_horn.wav", "audio/wav"),
    ):
        address = url_of(interface, entity_id)
        assert address.startswith(interface.files.base_url)
        response, _ = get(address)
        assert response.headers["Content-Type"] == mime
        assert response.headers["Content-Disposition"].startswith("inline;")
        policy = response.headers["Content-Security-Policy"]
        assert "sandbox" in policy and "default-src 'none'" in policy
        response, _ = get(f"{address}?download")
        assert response.headers["Content-Disposition"].startswith("attachment;")
    # the pages may frame a PDF of this origin, and no other site
    policy = send(interface, "GET", "/")[0].headers["Content-Security-Policy"]
    assert f"frame-src 'self' {interface.files.origin};" in policy
    assert interface.files.origin != interface.server.origin
    # and the name of a file cannot write headers
    assert get(f"{interface.files.base_url}{CAPTURE}/saved/ent_nothing/x")[0].status == 404
    assert get(f"{interface.files.base_url}{CAPTURE}/file/ent_docs_log.txt/x")[0].status == 404


def test_nfr_perf_01_a_long_folder_is_answered_fast(tmp_path: Path) -> None:
    """The paths of files in ``ROUTES``, which ``test_serve.py`` leaves out: a site has none."""
    made = Folder(5000)
    for path in [path for path in made.files if "/many/" in path]:
        del made.files[path]  # their entities are enough
    made.write(tmp_path / "storage")
    queries = {
        "/files": [""],
        "/files/list": [
            "folder=ent_many&limit=60&offset=2500",
            "folder=ent_many&sort=size&reverse=true&limit=60&offset=1000",
            "q=record&limit=60&offset=4000",
        ],
        "/files/folders": ["", "parent=ent_root"],
        "/files/item": ["item=ent_many_record_4999.txt&sort=date", "item=ent_root"],
        "/files/content": ["item=ent_docs_long.log", "item=ent_root_README.md"],
    }
    named = {route.path.partition("{capture_id}")[2] for route in ROUTES if "/files" in route.path}
    assert named == set(queries)
    paths = [
        f"/captures/{CAPTURE}{path}?{query}" for path, each in queries.items() for query in each
    ]
    times: dict[str, list[float]] = {}
    with Interface(tmp_path / "storage", verify_every=0) as interface:
        for path in paths:  # the first one reads the whole capture
            assert ask(interface, "GET", path)[0] == 200, path
        for _ in range(10):
            for path in paths:
                began = time.monotonic()
                assert ask(interface, "GET", path)[0] == 200, path
                times.setdefault(path, []).append(time.monotonic() - began)
    everything = [seconds for each in times.values() for seconds in each]
    slowest = {path: round(max(each), 3) for path, each in times.items()}
    assert statistics.quantiles(everything, n=20)[-1] <= 0.2, slowest  # p95
