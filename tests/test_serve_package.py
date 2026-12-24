"""The files of a package in the API of ``maruvan serve``, its job log and the records of its
WARC files (FR-VIEW-60, FR-VIEW-61, NFR-SEC-02, ADR-0044)."""

from __future__ import annotations

import statistics
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote, urlencode

import pytest

from channel_fixture import CAPTURE, Channel
from folder_fixture import Folder
from http_server import serve
from maruvan_cli.serve import Interface
from maruvan_cli.serve.routes import ROUTES
from package_fixture import ENTITIES, FILM, LOG, NOTES, PAGE, SITE, WARC, Package
from test_serve import ask, save
from test_serve_feed import get

PACKAGE = f"/captures/{CAPTURE}/package"


@pytest.fixture(scope="module")
def made() -> Package:
    return Package(120)


@pytest.fixture
def interface(tmp_path: Path, made: Package) -> Iterator[Interface]:
    made.write(tmp_path / "storage")
    with Interface(tmp_path / "storage", verify_every=0) as running:
        yield running


def of(path: str, **query: str) -> str:
    return f"{PACKAGE}{path}?{urlencode(query)}"


def test_fr_view_60_what_the_api_gives(interface: Interface) -> None:
    status, about = ask(interface, "GET", PACKAGE)
    assert (status, about["files"], about["folders"]) == (200, 10, 7)
    assert [one["role"] for one in about["main"]] == ["manifest", "project", "job_log"]
    _, page = ask(interface, "GET", of("/list", folder="data/web/archive"))
    entry = page["entries"][0]
    assert (entry["id"], entry["role"], entry["state"]) == (WARC, "warc", "saved")
    _, tree = ask(interface, "GET", of("/folders", parent="data/web"))
    assert [one["name"] for one in tree["folders"]] == ["archive"]
    _, item = ask(interface, "GET", of("/item", item=ENTITIES))
    assert (item["match"], item["preview"], item["format"]) == (
        True, "text", "urn:maruvan:schema:entity:1.0",
    )  # fmt: skip
    _, content = ask(interface, "GET", of("/content", item=NOTES))
    assert content["kind"] == "markdown"
    _, log = ask(interface, "GET", of("/log", part="problems"))
    assert (log["total"], log["events"][0]["message"]) == (2, "the lamp is out")
    # the path of a file is a part of its address
    _, item = ask(interface, "GET", of("/item", item=FILM))
    assert get(item["file_url"])[1] == b"\x00\x01film" * 10
    _, item = ask(interface, "GET", of("/item", item="maruvan.json"))
    response, data = get(item["file_url"])
    assert response.headers["Content-Disposition"].endswith("''maruvan.json")
    assert b"capture_id" in data


def test_fr_view_61_what_the_api_gives(interface: Interface, made: Package) -> None:
    _, page = ask(interface, "GET", of("/records", file=WARC, type="response", limit="2"))
    assert (page["total"], page["types"]["request"], len(page["records"])) == (128, 1, 2)
    _, found = ask(interface, "GET", of("/records", file=WARC, q="plain 11"))
    assert found["records"][0]["url"] == f"{SITE}/plain/11"
    here = {"file": WARC, "record": made.ids["page"]}
    _, record = ask(interface, "GET", of("/record", **here, type="response"))
    assert (record["place"], record["previous"], record["preview"]) == (0, None, "text")
    assert record["next"]["record"] == made.ids["json"]
    _, content = ask(interface, "GET", of("/record/content", **here))
    assert content["text"] == PAGE
    _, picture = ask(interface, "GET", of("/record", file=WARC, record=made.ids["picture"]))
    response, data = get(picture["file_url"])
    assert response.headers["Content-Type"] == "image/png" and data.startswith(b"\x89PNG")
    _, request = ask(interface, "GET", of("/record", file=WARC, record=made.ids["request"]))
    assert (request["file_url"], request["http_line"]) == (None, "GET / HTTP/1.1")


def test_nfr_sec_02_a_saved_page_is_never_given_as_one(interface: Interface, made: Package) -> None:
    for name in ("page", "program", "packed"):
        _, record = ask(interface, "GET", of("/record", file=WARC, record=made.ids[name]))
        assert record["file_url"].startswith(interface.files.base_url)
        response, _ = get(record["file_url"])
        assert response.headers["Content-Type"] == "application/octet-stream", name
        assert response.headers["Content-Disposition"].startswith("attachment;"), name
        assert "sandbox" in response.headers["Content-Security-Policy"]
    _, hostile = ask(interface, "GET", of("/record", file=WARC, record=made.ids["hostile"]))
    assert (hostile["url"], hostile["address"]) == ("javascript:alert(1)", None)
    base = f"{interface.files.base_url}{CAPTURE}"
    for path in (
        f"package/{quote(quote('../../project.yaml', safe=''), safe='')}/x",
        f"package/{quote(quote('/etc/passwd', safe=''), safe='')}/x",
        f"record/{quote(quote(f'0:{NOTES}', safe=''), safe='')}/x",
        f"record/{quote(quote('0:data/nothing.warc', safe=''), safe='')}/x",
        "record/x/x",
    ):
        assert get(f"{base}/{path}")[0].status == 404, path


def test_what_the_package_does_not_have_is_said(interface: Interface, made: Package) -> None:
    for path, status, code in (
        (of("/list", folder="data/nothing"), 404, "not_found"),
        (of("/item", item="data/nothing"), 404, "not_found"),
        (of("/item"), 422, "invalid_request"),
        (of("/content", item=FILM), 400, "usage"),
        (of("/log", part="smell"), 422, "invalid_request"),
        (of("/records"), 422, "invalid_request"),
        (of("/records", file="data/web/nothing.warc.gz"), 404, "not_found"),
        (of("/records", file=NOTES), 400, "usage"),
        (of("/record", file=WARC, record="urn:uuid:nothing"), 404, "not_found"),
        (of("/record/content", file=WARC, record="offset:3"), 404, "not_found"),
        ("/captures/cap_nothing/package", 404, "not_found"),
    ):
        answer = ask(interface, "GET", path)
        assert (answer[0], answer[1]["error"]["code"]) == (status, code), path


@pytest.mark.parametrize("other", [Channel, Folder])
def test_every_capture_has_its_files(tmp_path: Path, other: type[Channel] | type[Folder]) -> None:
    other(3).write(tmp_path / "storage")
    with Interface(tmp_path / "storage", verify_every=0) as interface:
        status, about = ask(interface, "GET", PACKAGE)
        assert status == 200 and about["files"] > 3
        assert ask(interface, "GET", of("/log"))[0] == 404


def test_fr_view_60_the_package_of_a_real_run(tmp_path: Path) -> None:
    """A file that the project keeps only in WARC opens from there (FR-VIEW-32)."""
    with serve() as base_url, Interface(tmp_path / "storage", verify_every=0) as interface:
        job = save(interface, f"{base_url}/file.bin")
        capture = f"/captures/{job['capture_id']}"
        _, files = ask(interface, "GET", f"{capture}/files")
        _, item = ask(interface, "GET", f"{capture}/files/item?item={quote(files['start'])}")
        _, about = ask(interface, "GET", f"{capture}/package")
        assert about["files"] == about["saved"] and about["differ"] == 0
        record = item["record"]
        _, found = ask(interface, "GET", f"{capture}/package/record?{urlencode(record)}")
        assert (found["type"], found["url"]) == ("response", f"{base_url}/file.bin")
        assert len(get(found["file_url"])[1]) == found["size"]
        _, log = ask(interface, "GET", f"{capture}/package/log")
        assert log["counts"]["messages"] > 3
        _, page = ask(interface, "GET", f"{capture}/package/list?folder=")
        assert {one["state"] for one in page["entries"] if one["type"] != "folder"} == {"saved"}


def test_nfr_perf_01_a_large_package_is_answered_fast(tmp_path: Path) -> None:
    """The paths of the package in ``ROUTES``, which ``test_serve.py`` leaves out."""
    made = Package(5000)
    made.write(tmp_path / "storage")
    last = made.ids[str(made.count)]
    queries: dict[str, list[dict[str, str]]] = {
        "/package": [{}],
        "/package/list": [{"folder": "data"}, {"q": "warc"}],
        "/package/folders": [{}, {"parent": "data"}],
        "/package/item": [{"item": WARC}, {"item": LOG}],
        "/package/content": [{"item": ENTITIES}, {"item": "maruvan.json"}],
        "/package/log": [{"part": "messages"}, {"offset": "200"}],
        "/package/records": [{"file": WARC, "offset": "4000"}, {"file": WARC, "q": "plain 49"}],
        "/package/record": [{"file": WARC, "record": last, "q": "plain"}],
        "/package/record/content": [{"file": WARC, "record": last}],
    }
    named = {
        route.path.partition("{capture_id}")[2] for route in ROUTES if "/package" in route.path
    }
    assert named == set(queries)
    paths = [
        f"/captures/{CAPTURE}{path}?{urlencode(query)}"
        for path, each in queries.items()
        for query in each
    ]
    times: dict[str, list[float]] = {}
    with Interface(tmp_path / "storage", verify_every=0) as interface:
        for path in paths:  # the first ones read the whole package and the WARC file
            assert ask(interface, "GET", path)[0] == 200, path
        for _ in range(10):
            for path in paths:
                began = time.monotonic()
                assert ask(interface, "GET", path)[0] == 200, path
                times.setdefault(path, []).append(time.monotonic() - began)
    everything = [seconds for each in times.values() for seconds in each]
    slowest = {path: round(max(each), 3) for path, each in times.items()}
    assert statistics.quantiles(everything, n=20)[-1] <= 0.2, slowest  # p95
