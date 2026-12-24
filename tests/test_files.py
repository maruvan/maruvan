"""The folders and files of a capture in the core (FR-VIEW-30 to FR-VIEW-33), and documents as
data (NFR-SEC-02, ADR-0042)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from channel_fixture import Channel
from folder_fixture import LISTED, LOG, Folder
from maruvan_core.document import Node, from_html, from_markdown
from maruvan_core.errors import UsageError
from maruvan_core.files import MAX_PAGE, TEXT_BYTES, Files, is_files, natural, type_of
from maruvan_core.opened import CaptureClosed
from maruvan_core.storage import Storage


@pytest.fixture(scope="module")
def folder(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Storage]:
    storage = tmp_path_factory.mktemp("files") / "storage"
    return Folder(250).write(storage), Storage(storage)


@pytest.fixture
def files(folder: tuple[Path, Storage]) -> Iterator[Files]:
    opened = Files(*folder)
    yield opened
    opened.close()


@pytest.fixture
def opened(tmp_path: Path) -> Iterator[Callable[[Folder], Files]]:
    """Opens a capture made by the test."""
    kept: list[Files] = []

    def make(made: Folder) -> Files:
        kept.append(Files(made.write(tmp_path / "storage"), Storage(tmp_path / "storage")))
        return kept[-1]

    yield make
    for one in kept:
        one.close()


def names(page: dict[str, Any] | None) -> list[str]:
    assert page is not None
    return [entry["name"] for entry in page["entries"]]


def details(files: Files, entity_id: str, **more: Any) -> dict[str, Any]:
    found = files.item(entity_id, **more)
    assert found is not None
    return found


def content(files: Files, entity_id: str) -> dict[str, Any]:
    found = files.content(entity_id)
    assert found is not None
    return found


# --- which captures -------------------------------------------------------------------------


def test_fr_view_06_captures_of_files_are_told_by_their_kinds(
    folder: tuple[Path, Storage], tmp_path: Path
) -> None:
    assert is_files(folder[0])
    assert not is_files(Channel().write(tmp_path / "channel"))
    mail = Folder()
    mail.entities.append({"id": "ent_m", "kind": "message", "native_id": "m"})
    assert not is_files(mail.write(tmp_path / "mail"))


# --- folders --------------------------------------------------------------------------------


def test_fr_view_30_the_folders_and_what_is_in_them(files: Files) -> None:
    about = files.about()
    assert about["start"] == "ent_root"
    assert (about["folders"], about["differ"]) == (7, 1)
    assert about["files"] - about["saved"] == 1  # huge.zip
    assert names(files.page(folder="ent_root")) == ["deep", "docs", "Many", "photos", "README.md"]
    tree = files.folders("ent_root")
    assert [(one["name"], one["folders"]) for one in tree["folders"]] == [
        ("deep", 1),
        ("docs", 0),
        ("Many", 0),
        ("photos", 0),
    ]
    assert tree["total"] == 4
    assert files.page(folder="ent_nothing") is None
    assert files.page(folder="ent_docs_log.txt") is None


def test_fr_view_30_a_folder_counts_what_is_in_the_folders_inside_it(files: Files) -> None:
    page = files.page(folder="ent_root")
    assert page is not None
    known = {entry["name"]: entry for entry in page["entries"]}
    deep = known["deep"]
    assert (deep["folders"], deep["files"], deep["size"]) == (1, 1, 5)
    assert (known["Many"]["files"], known["Many"]["folders"]) == (250, 0)
    assert details(files, "ent_root")["files"] == files.about()["files"]
    assert details(files, "ent_root")["size"] == files.about()["bytes"]


@pytest.mark.parametrize(
    ("sort", "reverse", "expected"),
    [
        ("name", False, ["drawing.svg", "horn.wav", "photo 1.png", "photo 2.png", "photo 10.png"]),
        ("name", True, ["scan.tiff", "photo 10.png", "photo 2.png", "photo 1.png", "horn.wav"]),
        ("date", False, ["photo 1.png", "photo 2.png", "photo 10.png", "drawing.svg", "scan.tiff"]),
        ("date", True, ["horn.wav", "scan.tiff", "drawing.svg", "photo 10.png", "photo 2.png"]),
        ("size", True, ["horn.wav"]),
        ("type", False, ["horn.wav", "photo 1.png", "photo 2.png", "photo 10.png", "drawing.svg"]),
    ],
)
def test_fr_view_30_files_are_sorted(
    files: Files, sort: Any, reverse: bool, expected: list[str]
) -> None:
    found = names(files.page(folder="ent_photos", sort=sort, reverse=reverse))
    assert found[: len(expected)] == expected and len(found) == 6
    # the place of a file and its neighbors are those of the same order
    for place, name in enumerate(found):
        one = details(files, f"ent_photos_{name.replace(' ', '_')}", sort=sort, reverse=reverse)
        assert one["place"] == place
        assert (one["previous"] or {}).get("name") == (found[place - 1] if place else None)
        assert (one["next"] or {}).get("name") == (
            found[place + 1] if place + 1 < len(found) else None
        )


def test_fr_view_30_folders_come_first_in_every_order(files: Files) -> None:
    for sort in ("name", "size", "date", "type"):
        for reverse in (False, True):
            page = files.page(folder="ent_root", sort=sort, reverse=reverse)  # type: ignore[arg-type]
            assert names(page)[-1] == "README.md"
    assert details(files, "ent_root_README.md")["place"] == 4
    with pytest.raises(UsageError, match="unknown order"):
        files.page(folder="ent_root", sort="smell")  # type: ignore[arg-type]


def test_fr_view_30_a_long_folder_is_read_in_parts(files: Files) -> None:
    whole: list[str] = []
    for offset in range(0, 250, 40):
        page = files.page(folder="ent_many", offset=offset, limit=40)
        assert page is not None and page["total"] == 250
        whole += names(page)
    assert whole == [f"record {n}.txt" for n in range(250)]
    assert len(names(files.page(folder="ent_many", limit=10_000))) == MAX_PAGE
    assert names(files.page(folder="ent_many", offset=9999)) == []
    # a page over the border of folders and files
    assert names(files.page(folder="ent_root", offset=3, limit=2)) == ["photos", "README.md"]


def test_fr_view_30_a_search_goes_through_all_folders(files: Files) -> None:
    page = files.page(query="TXT treas")
    assert names(page) == ["treasure.txt"]
    assert page is not None
    assert [one["name"] for one in page["entries"][0]["path"]] == [
        "Archive",
        "deep",
        "deeper",
        "deepest",
    ]
    assert names(files.page(query="deep")) == ["deep", "deeper", "deepest"]
    assert names(files.page(query="100%")) == []
    # other forms of a document are found through the document
    assert names(files.page(query="plan")) == ["Plan"]


def test_wrong_parents_hide_nothing(opened: Callable[[Folder], Files]) -> None:
    """FR-IMP-06: the entities of an imported package say anything."""
    made = Folder()
    made.folder("one", "two")
    made.folder("two", "one")
    made.folder("self", "self")
    made.file("one", "in a circle.txt", b"x")
    made.file("gone", "orphan.txt", b"x")
    inside = made.file("docs", "part.txt", b"x")
    inside["parent_id"] = "ent_docs_Plan.pdf"  # in another form of a document
    inside["id"] = "ent_part"
    made.entities.append(dict(made.entities[0]))  # the same id twice
    made.file("docs", "never.txt", b"x")["created_at"] = "0000-99-99"
    made.entities.append({"id": "ent_bad", "kind": "file", "file": {"path": "../../etc/passwd"}})
    files = opened(made)
    found = names(files.page())
    assert set(found) >= {"Archive", "one", "two", "self", "orphan.txt", "part.txt", "passwd"}
    assert names(files.page(folder="ent_one")) == ["in a circle.txt"]
    assert files.about()["start"] is None
    never = details(files, "ent_docs_never.txt")
    assert (never["date"], never["created_at"]) == (None, None)
    assert files.file("ent_bad") is None
    assert details(files, "ent_bad")["state"] == "lost"
    assert details(files, "ent_one_in_a_circle.txt")["path"] == [{"id": "ent_one", "name": "one"}]


# --- one file -------------------------------------------------------------------------------


def test_fr_view_32_what_is_known_of_a_file(files: Files) -> None:
    one = details(files, "ent_docs_changed.txt")
    assert (one["match"], one["differs"]) == (False, True)
    assert one["source_checksums"] == [{"name": "MD5", "value": "b" * 32}]
    assert (one["sha256"], one["size"], one["listed_size"]) == ("a" * 64, 10, 12)
    assert (one["author"], one["description"]) == ("Keeper", "The version of May.")
    assert one["created_at"] == "2024-05-07T09:00:00+00:00"
    assert one["saved_as"] == "data/files/docs/changed.txt"
    assert one["address"] == "/docs/changed.txt"
    assert one["url"] == "https://cloud.example.org/s/lighthouse/docs/changed.txt"
    assert [place["name"] for place in one["path"]] == ["Archive", "docs"]
    assert details(files, "ent_docs_same.txt")["match"] is True
    assert details(files, "ent_docs_log.txt")["match"] is None
    assert files.item("ent_nothing") is None


def test_fr_view_32_a_file_that_was_not_saved_says_why(files: Files) -> None:
    huge = details(files, "ent_docs_huge.zip")
    assert (huge["state"], huge["reason"], huge["size"]) == (
        "missing",
        "max_file_size",
        5_000_000_000,
    )
    assert huge["preview"] == "none" and files.content("ent_docs_huge.zip") is None
    # not a file of its own, but the WARC file has it
    listed = details(files, "ent_docs_listed.zip")
    assert (listed["state"], listed["size"]) == ("record", len(LISTED))
    copy = files.file("ent_docs_listed.zip")
    assert copy is not None and copy[0].read_bytes() == LISTED


def test_other_forms_belong_to_their_document(files: Files) -> None:
    plan = details(files, "ent_docs_Plan")
    assert [one["name"] for one in plan["others"]] == ["Plan.pdf", "Plan.txt"]
    assert "Plan.pdf" not in names(files.page(folder="ent_docs", limit=100))
    form = details(files, "ent_docs_Plan.pdf")
    assert [one["name"] for one in form["path"]] == ["Archive", "docs", "Plan"]
    assert form["preview"] == "pdf" and form["place"] is None


@pytest.mark.parametrize(
    ("entity_id", "kind", "preview"),
    [
        ("ent_photos_photo_1.png", "image", "image"),
        ("ent_photos_drawing.svg", "image", "image"),
        ("ent_photos_scan.tiff", "image", "none"),
        ("ent_photos_horn.wav", "audio", "audio"),
        ("ent_docs_report.pdf", "pdf", "pdf"),
        ("ent_root_README.md", "text", "markdown"),
        ("ent_docs_parts.csv", "table", "table"),
        ("ent_docs_page.html", "text", "text"),
        ("ent_docs_notes", "other", "text"),
        ("ent_docs_blob.xyz", "other", "none"),
        ("ent_docs_setup.exe", "program", "none"),
        ("ent_docs_huge.zip", "archive", "none"),
    ],
)
def test_fr_view_31_what_shows_a_file(
    files: Files, entity_id: str, kind: str, preview: str
) -> None:
    one = details(files, entity_id)
    assert (one["type"], one["preview"]) == (kind, preview)
    assert one["program"] is (kind == "program")


@pytest.mark.parametrize(
    ("name", "mime", "expected"),
    [
        ("Report.PDF", "text/html", "pdf"),
        ("photo", "image/jpeg", "image"),
        ("run.sh", "text/plain", "program"),
        ("archive.tar.gz", None, "archive"),
        ("form", "application/pdf; charset=binary", "pdf"),
        ("ends with a dot.", None, "other"),
        ("Plan", "application/msword", "document"),
        ("drawing", "image/svg+xml", "image"),
        ("feed", "application/atom+xml", "text"),
    ],
)
def test_the_type_of_a_file(name: str, mime: str | None, expected: str) -> None:
    file = {"path": f"data/files/{name}", "mime": mime}
    assert type_of({"kind": "file", "title": name, "file": file}) == expected


def test_names_are_sorted_as_people_do() -> None:
    names = ["Ёлка", "ель 10", "Ель 2", "a", "B", "Жук", "12", "3"]
    assert sorted(names, key=natural) == ["3", "12", "a", "B", "Ёлка", "Ель 2", "ель 10", "Жук"]


# --- content --------------------------------------------------------------------------------


def test_fr_view_31_a_text_in_an_old_encoding(files: Files) -> None:
    log = content(files, "ent_docs_log.txt")
    assert (log["kind"], log["cut"], log["text"]) == ("text", False, LOG)
    assert log["encoding"] in ("windows-1251", "cp1251")


def test_fr_view_31_of_a_long_text_the_beginning(files: Files) -> None:
    log = content(files, "ent_docs_long.log")
    assert log["cut"] and log["size"] <= TEXT_BYTES
    assert log["text"].endswith("a line of the log\n")
    # HTML is a text too, and never a page
    assert content(files, "ent_docs_page.html")["text"].startswith("<script>")
    with pytest.raises(UsageError, match="is not a text"):
        files.content("ent_docs_blob.xyz")
    assert files.content("ent_docs") is None


def test_fr_view_31_a_table(files: Files) -> None:
    table = content(files, "ent_docs_parts.csv")
    assert table["kind"] == "table" and not table["cut"]
    assert table["rows"] == [
        ["part", "year", "about; more"],
        ["lamp", "1901", 'brass, "heavy"'],
        ["stairs", "1899", ""],
    ]


def test_a_wide_and_long_table_is_cut(opened: Callable[[Folder], Files]) -> None:
    made = Folder()
    made.file("docs", "long.tsv", b"a\tb,c\n" * 2000)
    made.file("docs", "wide.csv", (",".join("x" * 300) + "\n").encode())
    made.file("docs", "cell.csv", b"a,b\n1," + b"y" * 200_000 + b"\n")
    made.file("docs", "empty.csv", b"")
    files = opened(made)
    long = content(files, "ent_docs_long.tsv")
    assert (len(long["rows"]), long["cut"], long["rows"][0]) == (1000, True, ["a", "b,c"])
    wide = content(files, "ent_docs_wide.csv")
    assert (len(wide["rows"][0]), wide["cut"]) == (100, True)
    assert content(files, "ent_docs_cell.csv")["kind"] == "text"  # a cell without an end
    assert content(files, "ent_docs_empty.csv")["rows"] == []


def test_utf_16_is_a_text(opened: Callable[[Folder], Files]) -> None:
    made = Folder()
    made.file("docs", "windows.txt", "Маяк\r\nогонь\r\n".encode("utf-16"))
    assert content(opened(made), "ent_docs_windows.txt")["text"] == "Маяк\nогонь\n"


def test_nfr_sec_02_markdown_comes_as_data(files: Files) -> None:
    nodes = content(files, "ent_root_README.md")["nodes"]
    kinds = [node["kind"] for node in nodes]
    assert kinds == ["heading", "text", "image", "table", "list", "code", "text"]
    runs = {run["text"]: run for run in nodes[1]["runs"]}
    assert runs["photos"]["marks"] == ["italic"]
    assert runs["the log"]["item"] == "ent_docs_log.txt"  # a file of the same capture
    assert runs["https://example.org/tower"]["href"] == "https://example.org/tower"
    assert nodes[2]["item"] == "ent_photos_photo_2.png"
    assert [cell["header"] for cell in nodes[3]["children"][0]["children"]] == [True, True]
    assert nodes[5]["runs"][0]["text"] == 'echo "light"'
    # no script, and a picture from elsewhere is only a link
    assert nodes[6]["runs"] == [
        {"text": "tracker", "marks": [], "href": "https://evil.example/track.png", "item": None}
    ]
    assert "alert" not in str(nodes)


def text_of(nodes: list[Node]) -> str:
    return " ".join([node.text for node in nodes] + [text_of(node.children) for node in nodes])


def test_documents_of_hostile_html() -> None:
    deep = from_html("<blockquote>" * 5000 + "deep" + "</blockquote>" * 5000 + "after")
    assert [node.kind for node in deep] == ["quote", "text"]
    assert "deep" in text_of(deep) and deep[1].text == "after"
    nodes = from_html(
        "<li>alone</li><td>cell</td><table><tr><td>a<td>b<tr><td>c</table>"
        "<style>x</style><svg onload=alert(1)>x</svg><a href='javascript:alert(1)'>bad</a>"
        "<ul><li>x<li>y</ul><ol start=3><li>z</ol><hr><p></p><h2> </h2>"
    )
    assert [node.kind for node in nodes] == [
        "text",
        "text",
        "table",
        "text",
        "list",
        "list",
        "rule",
    ]
    assert [len(row.children) for row in nodes[2].children] == [2, 1]
    assert nodes[3].runs[0].href is None
    assert [len(node.children) for node in nodes[4:6]] == [2, 1]
    assert (nodes[5].ordered, nodes[5].start) == (True, 3)
    assert from_markdown("") == []


def test_fr_view_41_documents_with_media_and_captions() -> None:
    known = {"a.png": "ent_a", "b.mp4": "ent_b", "c.mp3": "ent_c", "/page": "ent_page"}

    def medium(address: str, kind: str) -> str | None:
        return known.get(address) if address != "/page" else None

    nodes = from_html(
        "<figure><img src=a.png alt=A><figcaption>One <b>two</b></figcaption></figure>"
        "<p>before <a href=/page><img src=a.png></a> after</p>"
        "<a href=https://example.com/x><img src=a.png alt=out></a>"
        "<video src=b.mp4></video><audio controls src=c.mp3></audio>"
        "<video src=gone.mp4></video><img src=gone.png alt=gone>",
        known.get,
        medium,
    )
    assert [(node.kind, node.item) for node in nodes[:2]] == [("image", "ent_a"), ("caption", None)]
    assert nodes[1].text == "One two"
    pictures = [node for node in nodes if node.kind == "image"]
    assert [node.item for node in pictures] == ["ent_a"] * 3
    assert pictures[1].runs[0].item == "ent_page"
    assert pictures[2].runs[0].href == "https://example.com/x"
    assert [node.item for node in nodes if node.kind in ("video", "audio")] == ["ent_b", "ent_c"]
    assert "gone" in text_of(nodes)  # what is not in the capture is said


def test_cells_that_take_more_than_one_place() -> None:
    (table,) = from_html(
        "<table><tr><td colspan=2 rowspan=3>a<td colspan=0>b<td colspan=99999>c<td colspan=x>d"
        "</table>"
    )
    cells = table.children[0].children
    assert [(cell.columns, cell.rows) for cell in cells] == [(2, 3), (1, 1), (100, 1), (1, 1)]


def test_links_of_a_document_stay_in_the_capture(opened: Callable[[Folder], Files]) -> None:
    made = Folder()
    made.file(
        "docs",
        "links.md",
        b"[up](../README.md) [here](./log.txt) [root](/photos) [out](../../../x) "
        b"[gone](nothing.txt) [part](log.txt#end) [mail](mailto:a@example.org) [file](file:///x)",
    )
    runs = content(opened(made), "ent_docs_links.md")["nodes"][0]["runs"]
    found = {run["text"].strip(): run["item"] or run["href"] for run in runs if run["text"].strip()}
    assert found["up"] == "ent_root_README.md"
    assert found["here"] == found["part"] == "ent_docs_log.txt"
    assert found["root"] == "ent_photos"
    assert not found.get("out") and not found.get("gone") and not found.get("file")


# --- the file itself ------------------------------------------------------------------------


def test_files_are_closed_with_their_temporary_folder(folder: tuple[Path, Storage]) -> None:
    files = Files(*folder)
    workdir = files.workdir
    assert workdir.is_dir()
    files.close()
    assert not workdir.exists()
    with pytest.raises(CaptureClosed):
        files.about()


def test_nfr_perf_08_a_big_folder(tmp_path: Path) -> None:
    storage = tmp_path / "storage"
    made = Folder(20_000)
    for path in [path for path in made.files if "/many/" in path]:
        del made.files[path]  # their entities are enough
    capture = made.write(storage)
    began = time.monotonic()
    files = Files(capture, Storage(storage))
    try:
        assert time.monotonic() - began < 10
        files.page(folder="ent_many", sort="date")  # makes the index of this order
        began = time.monotonic()
        page = files.page(folder="ent_many", sort="date", reverse=True, offset=15_000)
        details(files, "ent_many_record_19999.txt", sort="date")
        files.page(query="record 1999")
        assert time.monotonic() - began < 1
        assert page is not None and page["total"] == 20_000
    finally:
        files.close()
