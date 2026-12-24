"""The search over the whole storage in the API of ``maruvan serve``, and captures opened at a
result (FR-SRCH-02, FR-SRCH-04, FR-SRCH-05, FR-SRCH-06, ADR-0045)."""

# ruff: noqa: F811 -- the fixtures of the other file are parameters here

from __future__ import annotations

import http.client
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import pytest

from documents_fixture import pdf, with_documents
from library_fixture import BLOG, CHANNEL, FOLDER, PAGE, PAGES, write_library
from maruvan_cli.serve import Interface
from maruvan_core import doctext
from maruvan_core.package import delete_tree
from maruvan_core.search import SearchIndex, update
from maruvan_core.storage import Storage
from maruvan_core.viewer import replay_assets
from papers_site import CHARTER, save_papers
from search_fixture import capture, entity
from test_serve import Events, ask, save, send, wait_for, website  # noqa: F401
from test_serve_feed import get


@pytest.fixture
def interface(tmp_path: Path) -> Iterator[Interface]:
    write_library(tmp_path / "storage")
    with Interface(tmp_path / "storage", verify_every=0) as running:
        yield running


def find(interface: Interface, q: str, **more: Any) -> dict[str, Any]:
    status, document = ask(interface, "GET", f"/search?{urlencode({'q': q, **more})}")
    assert status == 200, document
    return document


def ready(interface: Interface) -> None:
    def done() -> bool:
        document = find(interface, "lighthouse")
        return not document["pending"] and not document["unread_documents"]

    wait_for(done, "the index")


def open_at(interface: Interface, capture_id: str, item: str, **more: Any) -> dict[str, Any]:
    status, view = ask(
        interface, "POST", f"/captures/{capture_id}/view", {"item": item, "language": "en", **more}
    )
    assert status == 200, view
    return view


def text_of(url: str) -> str:
    parts = urlsplit(url)
    connection = http.client.HTTPConnection(str(parts.hostname), parts.port or 80, timeout=30)
    try:
        connection.request("GET", f"{parts.path}?{parts.query}")
        response = connection.getresponse()
        assert response.status == 200, url
        return response.read().decode("utf-8")
    finally:
        connection.close()


def test_fr_srch_02_everything_is_found(interface: Interface) -> None:
    ready(interface)
    document = find(interface, "storm")
    assert document["total"] == len(document["results"]) and document["pending"] == 0
    assert {one["capture_id"] for one in document["results"]} >= {BLOG, PAGES}
    page = next(one for one in document["results"] if one["entity_id"] == PAGE)
    assert page["project_title"] == "Pages" and page["collection"] == "work"
    assert ask(interface, "GET", f"/projects/{page['project_id']}")[0] == 200
    assert page["title_runs"] == [{"text": "Harbour 1", "marks": [], "href": None, "item": None}]
    assert [run["text"] for run in page["runs"] if run["marks"] == ["found"]] == ["storm"]
    assert page["url"] == "https://pages.example.com/1" and page["captures"] == 1
    # the pages of the interface get no path, no HTML and no whole text
    assert "content_html" not in page and "text" not in page


def test_fr_srch_04_facets_and_filters(interface: Interface) -> None:
    ready(interface)
    document = find(interface, "storm")
    assert set(document["facets"]) == {
        *("collection", "project", "kind", "platform", "type", "author", "year"),
    }
    projects = {one["title"]: one for one in document["facets"]["project"]["values"]}
    assert projects["Pages"]["count"] == 3 and projects["Pages"]["value"].startswith("prj_")
    narrowed = find(interface, "storm", project=projects["Pages"]["value"])
    assert narrowed["total"] == 3
    assert find(interface, "storm", collection="work", kind="page")["total"] == 3
    assert find(interface, "storm", since="2021-01-01", until="2021-12-31")["total"] == 1
    assert find(interface, "type:pdf")["total"] >= 2


def test_pages_of_the_results(interface: Interface) -> None:
    ready(interface)
    first = find(interface, "storm", limit=2)
    second = find(interface, "storm", limit=2, cursor=first["next_cursor"])
    assert second["facets"] is None and second["total"] == first["total"]
    ids = [one["entity_id"] for one in first["results"] + second["results"]]
    assert len(set(ids)) == 4
    capture(interface.root, "new", [entity("1", "storm")])
    update(Storage(interface.root))
    path = f"/search?{urlencode({'q': 'storm', 'limit': 2, 'cursor': first['next_cursor']})}"
    status, document = ask(interface, "GET", path)
    assert (status, document["error"]["code"]) == (409, "search_changed")


def test_a_search_that_cannot_be(interface: Interface) -> None:
    for path, status, code in (
        ("/search", 422, "invalid_request"),
        ("/search?q=%20", 400, "usage"),
        ("/search?q=-storm", 400, "usage"),
        ("/search?q=type:poem", 400, "usage"),
        ("/search?q=storm&kind=poem", 400, "usage"),
        ("/search?q=storm&since=2026-02-30", 400, "usage"),
        ("/search?q=storm&since=may", 422, "invalid_request"),
        ("/search?q=storm&sort=best", 422, "invalid_request"),
        ("/search?q=storm&cursor=x", 400, "usage"),
        ("/search?q=storm&project=prj_none", 404, "not_found"),
        (f"/search?q={quote('я' * 1001)}", 422, "invalid_request"),
    ):
        answer, document = ask(interface, "GET", path)
        assert (answer, document["error"]["code"]) == (status, code), path
    response, _ = send(interface, "GET", "/api/v1/search?q=storm")
    assert response.status == 401


# --- the index follows the storage (FR-SRCH-06) -----------------------------------------------


def test_fr_srch_06_the_index_follows_the_captures(interface: Interface, website: str) -> None:
    ready(interface)
    assert find(interface, "keeper site:127.0.0.1")["total"] == 0
    events = Events(interface)
    job = save(interface, website)
    assert events.wait("search.updated", pending=1)
    wait_for(lambda: find(interface, "keeper site:127.0.0.1")["total"], "the new capture")
    found = find(interface, "keeper site:127.0.0.1")
    assert found["pending"] == 0
    assert {one["capture_id"] for one in found["results"]} == {job["capture_id"]}


def test_fr_srch_02_documents_are_read_in_the_background(interface: Interface) -> None:
    ready(interface)
    events = Events(interface)
    documents = {"charter.pdf": pdf("The charter", "The dues of a keeper"), "scan.pdf": pdf("")}
    with_documents(interface.root, "papers", documents)
    interface.searches.look()

    assert events.wait("search.updated", pending=0, unread_documents=2, ready=True)
    assert events.wait("search.updated", pending=0, unread_documents=0, ready=True)
    document = find(interface, "dues")
    (found,) = document["results"]
    assert (found["page"], document["unread_documents"]) == (2, 0)
    assert [run["text"] for run in found["runs"]] == ["The ", "dues", " of a keeper"]


def test_a_document_that_takes_long_does_not_hold_the_interface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The search answers meanwhile, and the interface closes at once."""
    asked = threading.Event()
    original = subprocess.Popen

    def popen(args: list[str], **kwargs: Any) -> Any:
        asked.set()
        return original([sys.executable, "-c", "import time; time.sleep(60)"], **kwargs)

    root = tmp_path / "storage"
    with_documents(root, "papers", {"charter.pdf": pdf("The dues of a keeper")})
    monkeypatch.setattr(doctext.subprocess, "Popen", popen)
    with Interface(root, verify_every=0) as running:
        assert asked.wait(20)
        document = find(running, "charter")
        assert (document["total"], document["unread_documents"]) == (1, 1)
        started = time.monotonic()
    assert time.monotonic() - started < 8
    with SearchIndex(Storage(root)) as index:
        assert index.unread() == 1  # it is read when the interface is opened again


def test_a_search_does_not_wait_for_the_index(interface: Interface) -> None:
    ready(interface)
    # somebody else reads a large capture into the index
    with SearchIndex(Storage(interface.root)) as other:
        other.db.execute("BEGIN IMMEDIATE")
        capture(interface.root, "new", [entity("1", "storm")])
        document = find(interface, "storm")
        assert document["pending"] == 1 and document["total"] > 0
        other.db.execute("ROLLBACK")


def test_the_search_ends_with_the_storage(interface: Interface, tmp_path: Path) -> None:
    ready(interface)
    interface.root.rename(tmp_path / "away")
    try:
        status, document = ask(interface, "GET", "/search?q=storm")
        assert (status, document["error"]["code"]) == (503, "storage")
        interface.searches.look()
        assert not interface.root.exists()
    finally:
        (tmp_path / "away").rename(interface.root)


# --- a capture opens at the result (FR-SRCH-05) -----------------------------------------------


@pytest.mark.parametrize(
    ("capture_id", "query", "mode"),
    [
        (CHANNEL, "type:message", "feed"),
        (CHANNEL, "type:comment", "feed"),
        (CHANNEL, "type:channel", "static"),
        (BLOG, "type:post storm", "posts"),
        (BLOG, "type:comment", "posts"),
        (BLOG, "type:media", "posts"),
        (BLOG, "type:taxonomy storms", "static"),
        (FOLDER, "type:pdf", "files"),
        (FOLDER, "type:folder many", "files"),
        (PAGES, "type:page harbour", "static"),
    ],
)
def test_fr_srch_05_the_viewer_that_shows_the_result(
    interface: Interface, capture_id: str, query: str, mode: str
) -> None:
    ready(interface)
    results = [one for one in find(interface, query)["results"] if one["capture_id"] == capture_id]
    assert results, query
    view = open_at(interface, capture_id, results[0]["entity_id"])
    assert (view["mode"], view["missing"]) == (mode, False)
    asked = {
        "feed": ("feed/place", {"item": results[0]["entity_id"]}),
        "posts": ("posts/place", {"item": results[0]["entity_id"]}),
        "files": ("files/item", {"item": results[0]["entity_id"]}),
    }.get(mode)
    if asked is not None:  # the viewer knows the place too
        path = f"/captures/{capture_id}/{asked[0]}?{urlencode(asked[1])}"
        assert ask(interface, "GET", path)[0] == 200


def test_fr_srch_05_the_static_view_opens_at_the_entity(interface: Interface) -> None:
    view = open_at(interface, PAGES, PAGE)
    shell = text_of(f"{interface.server.origin}{view['url']}")
    source = shell.partition('<iframe id="content"')[2].partition('src="')[2].partition('"')[0]
    page, _, anchor = source.partition("#")
    assert f'id="{anchor}"' in text_of(page)
    # the capture is open already: another entity is only another place in it
    again = open_at(interface, PAGES, "ent_page_2")
    assert urlsplit(again["url"]).path == urlsplit(view["url"]).path and again != view
    assert open_at(interface, PAGES, PAGE, mode="static")["url"] == view["url"]
    gone = open_at(interface, PAGES, "ent_nobody")
    assert gone["missing"] and gone["url"] == urlsplit(view["url"]).path
    assert open_at(interface, FOLDER, "ent_nobody")["missing"]


@pytest.mark.skipif(replay_assets() is None, reason="needs maruvan-replay")
def test_fr_srch_05_a_web_copy_opens_at_the_page(interface: Interface, website: str) -> None:
    job = save(interface, website)
    wait_for(lambda: find(interface, "keeper site:127.0.0.1")["total"] == 2, "the site")
    result = next(
        one
        for one in find(interface, "keeper site:127.0.0.1")["results"]
        if str(one["url"]).endswith("/keeper.html")
    )
    view = open_at(interface, job["capture_id"], result["entity_id"])
    assert view["mode"] == "replay" and not view["missing"]
    shell = text_of(f"{interface.server.origin}{view['url']}").replace("&amp;", "&")
    source = shell.partition('<iframe id="content"')[2].partition('src="')[2].partition('"')[0]
    assert parse_qs(source.partition("#")[2])["url"] == [f"{website}keeper.html"]
    # a page that the web copy lost is still in the static view
    for name in (interface.root / "collections").rglob("index.cdx*"):
        name.parent.chmod(0o755)
        name.chmod(0o644)
        name.write_bytes(b"")
    lost = open_at(interface, job["capture_id"], result["entity_id"])
    assert (lost["mode"], lost["missing"]) == ("static", False)
    assert open_at(interface, job["capture_id"], result["entity_id"], mode="replay")["missing"]


def test_fr_srch_05_a_document_of_a_site_opens_as_a_file(tmp_path: Path) -> None:
    """The site itself opens as a site, and the documents are files of it (ADR-0047)."""
    capture_id = "cap_" + save_papers(tmp_path).name.partition("cap_")[2]
    with Interface(tmp_path / "storage", verify_every=0) as interface:

        def found() -> list[dict[str, Any]]:
            document = find(interface, "dues")
            return [] if document["unread_documents"] else document["results"]

        results = wait_for(found, "the documents")
        assert {(one["title_runs"][0]["text"], one["page"]) for one in results} == {
            ("charter.pdf", 3),
            ("charter-2.pdf", 3),
        }
        for one in results:
            view = open_at(interface, capture_id, one["entity_id"])
            assert (view["mode"], view["missing"], view["url"]) == ("files", False, None)
            path = f"/captures/{capture_id}/files/item?item={one['entity_id']}"
            status, item = ask(interface, "GET", path)
            assert (status, item["state"], item["preview"]) == (200, "record", "pdf")
            response, body = get(item["file_url"])
            assert (response.status, body) == (200, CHARTER)
            assert response.headers["Content-Type"] == "application/pdf"
            response, body = get(item["file_url"], Range="bytes=0-7")
            assert (response.status, body) == (206, CHARTER[:8])
        # without a place it is the site, or its plain pages without the player
        status, site = ask(interface, "POST", f"/captures/{capture_id}/view", {"language": "en"})
        assert status == 200 and site["mode"] in ("replay", "static")
        assert site["can_files"] and site["can_replay"]
        status, files = ask(interface, "POST", f"/captures/{capture_id}/view", {"mode": "files"})
        assert (status, files["mode"]) == (200, "files")
        status, listed = ask(interface, "GET", f"/captures/{capture_id}/files/list?q=charter")
        assert [one["name"] for one in listed["entries"]] == ["charter-2.pdf", "charter.pdf"]


def test_a_capture_that_is_gone_leaves_the_search(interface: Interface) -> None:
    ready(interface)
    folder = next((interface.root / "collections/work/projects/pages/captures").iterdir())
    delete_tree(folder)
    interface.searches.look()
    wait_for(lambda: find(interface, "harbour")["total"] == 0, "the capture to go")
