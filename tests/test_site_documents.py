"""The documents of a crawled site: their entities, their place in the search and their content,
which only the WARC files have (FR-SRCH-02, FR-ENT-07, ADR-0047)."""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from typer.testing import CliRunner

from capture_contract import ENTITIES
from maruvan_cli.app import app
from maruvan_core.export import iter_entities
from maruvan_core.files import Files, folders_of, has_documents, is_files
from maruvan_core.opened import kinds_of
from maruvan_core.recorded import Contents, place_of
from maruvan_core.search import (
    SearchIndex,
    document_text,
    find_entity,
    read_documents,
    search,
    update,
)
from maruvan_core.storage import Storage
from maruvan_core.view import export_view
from maruvan_strategies.site_documents import document_name
from papers_site import CHARTER, DOCUMENTS, LEASE, crawl, save_papers, serve_papers

runner = CliRunner()


@pytest.fixture(scope="module")
def folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("papers")


@pytest.fixture(scope="module")
def capture(folder: Path) -> Path:
    """The site saved once. ``conftest.py`` has compared it with its normalizer."""
    return save_papers(folder)


@pytest.fixture(scope="module")
def storage(folder: Path, capture: Path) -> Storage:
    return Storage(folder / "storage")


def documents(capture: Path) -> list[dict[str, Any]]:
    return [one for one in iter_entities(capture) if one["kind"] == "file"]


def path_of(entity: dict[str, Any]) -> str:
    return "/" + str(entity["url"]).split("/", 3)[3]


def titles(storage: Storage, query: str) -> list[str]:
    return sorted(str(one["title"]) for one in search(storage, query)["results"])


# --- the entities ---------------------------------------------------------------------------


def test_fr_ent_07_the_documents_of_a_site_are_entities(capture: Path) -> None:
    found = documents(capture)
    papers = [one for one in found if one["title"] == "paper.txt"]
    assert {path_of(one): one["title"] for one in found if one not in papers} == DOCUMENTS
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    pages = sum(1 for one in iter_entities(capture) if one["kind"] == "page")
    assert manifest["stats"]["entities"] == {"page": pages, "file": len(found)}

    charter = next(one for one in found if one["title"] == "charter.pdf")
    assert charter["native_id"] == charter["url"] and charter["file"] is None
    assert charter["created_at"] == "2024-05-07T09:00:00Z"
    assert charter["extra"] == {
        "status": 200,
        "mime_type": "application/pdf",
        "size": len(CHARTER),
    }
    assert charter["raw_ref"]["artifact"].startswith("data/web/archive/")
    # the page that says that a document is gone is a page
    assert "Lost" in {one["title"] for one in iter_entities(capture) if one["kind"] == "page"}


def test_an_address_with_two_documents_has_two_entities(capture: Path) -> None:
    """They differ in a parameter that is masked."""
    first, second = (one for one in documents(capture) if one["title"] == "paper.txt")
    assert first["native_id"] == second["native_id"] and first["id"] != second["id"]
    with Contents() as contents:
        read = [
            contents.file(capture.resolve(), place).read_bytes()
            for one in (first, second)
            if (place := place_of(one)) is not None
        ]
    assert sorted(read) == [b"The first secret paper\n", b"The second secret paper\n"]


@pytest.mark.parametrize(
    ("url", "mime", "header", "name"),
    [
        ("/a/report.pdf", "application/pdf", None, "report.pdf"),
        ("/a/report.PDF?v=2", "application/octet-stream", None, "report.PDF"),
        ("/a/report.pdf", "", None, "report.pdf"),
        ("/view?id=1", "application/pdf", None, "view.pdf"),
        ("/", "application/pdf", None, "download.pdf"),
        ("/view", "application/msword", 'attachment; filename="a b.doc"', "a b.doc"),
        ("/view", "application/octet-stream", 'attachment; filename="a.xlsx"', "a.xlsx"),
        ("/a.docm", "application/octet-stream", None, "a.docm"),
        ("/notes", "text/plain", None, "notes"),
        ("/v1.2", "text/plain", None, "v1.2"),
        ("/robots.txt?old", "text/plain", None, "robots.txt"),
        ("/scan.djvu", "image/vnd.djvu", None, "scan.djvu"),
        # no documents
        ("/robots.txt", "text/plain", None, None),
        ("/a/report.pdf", "text/html", None, None),
        ("/a/report.pdf", "image/png", None, None),
        ("/a.txt", "application/json", None, None),
        ("/app.js", "text/plain", None, None),
        ("/run.sh", "text/plain", None, None),
        ("/site.xml", "text/xml", None, None),
        ("/feed", "application/rss+xml", None, None),
        ("/a.zip", "application/zip", None, None),
        ("/view?id=1", "application/octet-stream", None, None),
        ("/view", "application/octet-stream", 'attachment; filename="setup.exe"', None),
    ],
)
def test_what_a_document_is(url: str, mime: str, header: str | None, name: str | None) -> None:
    assert document_name(f"https://example.org{url}", mime, header) == name


def test_fr_job_08_a_continued_crawl_keeps_the_documents(tmp_path: Path) -> None:
    """The responses of the first capture are read back, revisit records among them."""
    with serve_papers() as url:
        first = crawl(tmp_path, url, max_pages=1, continue_partial=True)
        again = crawl(tmp_path, url, continue_partial=True)
        assert first.manifest is not None and again.manifest is not None, again.message
        assert again.manifest["parent_capture_id"] == first.manifest["capture_id"]
        assert again.capture_dir is not None and first.capture_dir is not None
        before = {one["url"] for one in documents(first.capture_dir)}
        found = documents(again.capture_dir)
    names = [one["title"] for one in found]
    assert sorted(names) == sorted([*DOCUMENTS.values(), "paper.txt", "paper.txt"])
    for one in found:
        seen = first if one["url"] in before and one["title"] != "paper.txt" else again
        if one["title"] != "paper.txt":
            assert seen.manifest is not None
            assert one["first_seen_capture_id"] == seen.manifest["capture_id"], one["title"]


# --- the search -----------------------------------------------------------------------------


def test_fr_srch_02_documents_of_a_site_are_found(storage: Storage) -> None:
    # by name
    assert titles(storage, "charter type:pdf") == ["charter-2.pdf", "charter.pdf"]
    assert titles(storage, "договор") == ["Договор.docx"]
    # by text: a revisit record, a name in a header, a compressed answer, no ending
    assert titles(storage, "dues") == ["charter-2.pdf", "charter.pdf"]
    assert titles(storage, "boathouse") == ["Договор.docx"]
    assert titles(storage, "harbour") == ["Правила.txt"]
    assert titles(storage, "schooners") == ["download.php.pdf"]
    assert titles(storage, "anchorage") == ["rules.odt"]
    assert titles(storage, "mermaid") == ["Опись.docx"]
    # two versions of one address, as the search has them everywhere
    for words, text in (("first paper", "The **first** secret **paper**"), ("second", None)):
        (paper,) = search(storage, words)["results"]
        assert paper["title"] == "paper.txt" and text in (None, paper["snippet"])
    # a table is found by its name, as everywhere (ADR-0046)
    assert titles(storage, "table") == ["table.csv"] and titles(storage, "1901") == []
    # scripts, logs, cut and refused answers are no documents
    assert titles(storage, "foghorn") == ["Lost", "README"]
    assert search(storage, "dues")["results"][0]["page"] == 3


def test_fr_srch_02_the_text_of_one_document(storage: Storage, capture: Path) -> None:
    lease = next(one for one in documents(capture) if one["title"] == "Договор.docx")
    folder, entity = find_entity(storage, lease["id"])
    text = document_text(storage, folder, entity)
    assert text is not None and (text.state, text.text) == ("read", "The lease of the boathouse")


def test_the_text_comes_from_any_capture_that_has_it(tmp_path: Path) -> None:
    """The same document in two captures has a record in each, at another place."""
    with serve_papers() as url:
        first, second = (crawl(tmp_path, url).capture_dir for _ in range(2))
    assert first is not None and second is not None
    storage = Storage(tmp_path / "storage")
    update(storage)
    with SearchIndex(storage) as index:
        places = index.db.execute("SELECT count(*) FROM places").fetchone()[0]
        assert places == 2 * index.db.execute("SELECT count(*) FROM files").fetchone()[0]
    for name in (first / "data/web/archive").iterdir():
        name.chmod(0o644)
        name.unlink()
    assert read_documents(storage) == 0
    assert titles(storage, "boathouse") == ["Договор.docx"]


# --- captures of an earlier version ---------------------------------------------------------


@pytest.fixture
def old(tmp_path: Path) -> Path:
    """The capture as a version without documents would have left it."""
    capture = save_papers(tmp_path)
    kept = [one for one in iter_entities(capture) if one["kind"] != "file"]
    for path in (capture / ENTITIES, capture / "maruvan.json"):
        path.chmod(0o644)
    with gzip.open(capture / ENTITIES, "wt", encoding="utf-8") as out:
        out.writelines(json.dumps(one, ensure_ascii=False) + "\n" for one in kept)
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    del manifest["stats"]["entities"]["file"]
    (capture / "maruvan.json").write_text(json.dumps(manifest), encoding="utf-8")
    return capture


def test_fr_ent_07_normalize_adds_the_documents_of_an_old_capture(
    old: Path, tmp_path: Path
) -> None:
    root = tmp_path / "storage"
    storage = Storage(root)
    assert titles(storage, "dues") == [] and not has_documents(old)

    done = runner.invoke(app, ["normalize", "papers", "--storage", str(root), "--json"])
    assert done.exit_code == 0, done.output
    (item,) = json.loads(done.stdout)["captures"]
    added = len(DOCUMENTS) + 2
    assert (item["status"], item["added"], item["changed"]) == ("rebuilt", added, 0)
    assert titles(storage, "dues") == ["charter-2.pdf", "charter.pdf"]
    # the interface learns of them too, though the manifest does not know them
    assert kinds_of(old)["file"] == added and has_documents(old)


# --- what the viewers get -------------------------------------------------------------------


@pytest.fixture
def files(storage: Storage, capture: Path) -> Iterator[Files]:
    opened = Files(capture, storage)
    yield opened
    opened.close()


def item(files: Files, title: str) -> dict[str, Any]:
    entity_id = next(one["id"] for one in documents(files.capture) if one["title"] == title)
    found = files.item(entity_id)
    assert found is not None
    return found


def test_fr_view_31_a_document_of_a_site_is_shown(files: Files, capture: Path) -> None:
    assert has_documents(capture) and not is_files(capture)
    about = files.about()
    assert about["files"] == about["saved"] == len(DOCUMENTS) + 2

    charter = item(files, "charter-2.pdf")
    assert (charter["state"], charter["preview"], charter["type"]) == ("record", "pdf", "pdf")
    assert charter["size"] == len(CHARTER) and charter["record"] is not None
    source, mime, name = files.file(charter["id"]) or (Path(), "", "")
    assert (source.read_bytes(), mime, name) == (CHARTER, "application/pdf", "charter-2.pdf")

    lease = item(files, "Договор.docx")
    source, mime, _ = files.file(lease["id"]) or (Path(), "", "")
    assert source.read_bytes() == LEASE and lease["preview"] == "none"

    readme = item(files, "README")
    assert readme["preview"] == "text"
    content = files.content(readme["id"])
    assert content is not None and content["text"] == "Where the foghorn is kept\n"
    table = files.content(item(files, "table.csv")["id"])
    assert table is not None and table["rows"] == [["part", "year"], ["lamp", "1901"]]


def test_fr_view_30_the_documents_of_a_site_are_in_the_folders_of_their_addresses(
    files: Files, capture: Path
) -> None:
    charter, copy = item(files, "charter.pdf"), item(files, "charter-2.pdf")
    site, folder = copy["path"]
    host = urlsplit(charter["url"]).netloc
    assert (site["name"], folder["name"]) == (host, "old") and charter["path"] == [site]
    assert files.about()["start"] == site["id"] and files.about()["folders"] == 2
    page = files.page(folder=site["id"])
    assert page is not None and page["total"] == len(DOCUMENTS) + 2
    assert (page["entries"][0]["name"], page["entries"][0]["files"]) == ("old", 1)
    # the next file is one of the same folder
    assert copy["previous"] is copy["next"] is None and charter["next"] is not None

    found = files.page(query="charter")
    assert found is not None
    assert {one["name"]: [step["name"] for step in one["path"]] for one in found["entries"]} == {
        "charter.pdf": [host],
        "charter-2.pdf": [host, "old"],
    }
    # the folders are only of the viewer: the entities say what the capture knows
    assert "parent_id" not in copy["entity"] and not list(
        one for one in iter_entities(capture) if one["kind"] == "folder"
    )


@pytest.mark.parametrize(
    ("url", "names"),
    [
        ("https://a.example/", ["a.example"]),
        ("https://A.example:8443/x//y/z.pdf?p=/q/r", ["a.example:8443", "x", "y"]),
        ("http://a.example/%D0%9E%D1%82%D1%87%D1%91%D1%82%D1%8B/1.pdf", ["a.example", "Отчёты"]),
        ("http://a.example/%CE%F2%F7%E5%F2%FB/1.pdf", ["a.example", "Отчеты"]),
        ("http://a.example" + "/x" * 500 + "/1.pdf", ["a.example"] + ["x"] * 63),
        ("ftp://a.example/x/1.pdf", []),
        ("http://[broken/x/1.pdf", []),
        ("", []),
        (None, []),
    ],
)
def test_the_folders_of_an_address(url: str | None, names: list[str]) -> None:
    found = folders_of(url)
    assert [one["title"] for one in found] == names
    assert [one["parent_id"] for one in found] == [None, *(one["id"] for one in found)][
        : len(found)
    ]
    if url and names:
        assert folders_of(url.replace("https:", "http:")) == found


def test_a_document_whose_warc_file_is_gone(tmp_path: Path) -> None:
    capture = save_papers(tmp_path)
    for name in (capture / "data/web/archive").iterdir():
        name.chmod(0o644)
        name.unlink()
    storage = Storage(tmp_path / "storage")
    opened = Files(capture, storage)
    try:
        found = item(opened, "charter.pdf")
        assert (found["state"], found["preview"]) == ("lost", "none")
        assert opened.file(found["id"]) is None and opened.content(found["id"]) is None
    finally:
        opened.close()
    assert titles(storage, "charter") == ["charter-2.pdf", "charter.pdf"]
    assert titles(storage, "dues") == []


def test_fr_exp_05_the_plain_pages_say_where_a_document_is(capture: Path, tmp_path: Path) -> None:
    export_view(capture, tmp_path / "view")
    page = (tmp_path / "view/files-1.html").read_text(encoding="utf-8")
    assert "charter-2.pdf" in page and "in the WARC files" in page
    assert "not downloaded" not in page


def test_a_crawl_of_one_document_opens_as_a_file(tmp_path: Path) -> None:
    with serve_papers() as url:
        capture = crawl(tmp_path, url, "/charter.pdf", goal="replay").capture_dir
    assert capture is not None and [one["title"] for one in documents(capture)] == ["charter.pdf"]
    assert is_files(capture) and not has_documents(capture)
