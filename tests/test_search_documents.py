"""The search in the text of saved documents (FR-SRCH-02, FR-SRCH-05, ADR-0046)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from databases import database
from documents_fixture import document, docx, odt, pdf, with_documents
from maruvan_cli.app import app
from maruvan_core import doctext
from maruvan_core import search as search_module
from maruvan_core.doctext import DocumentText, TextReader
from maruvan_core.query import best_part, parse_query
from maruvan_core.search import (
    Filters,
    SearchIndex,
    document_text,
    find,
    matching_entities,
    read_documents,
    reindex,
    search,
    update,
)
from maruvan_core.storage import Storage
from search_fixture import capture, entity

runner = CliRunner()
CHARTER = pdf(
    "Устав общества смотрителей маяка", "Общие положения", "Взносы платят\nсмотрители и моряки"
)


@pytest.fixture
def storage(tmp_path: Path) -> Storage:
    return Storage(tmp_path / "storage")


@pytest.fixture
def readings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The names of the files that are read."""
    seen: list[str] = []
    original = TextReader.read

    def read(self: TextReader, path: Path, how: doctext.Format) -> DocumentText:
        seen.append(path.name)
        return original(self, path, how)

    monkeypatch.setattr(TextReader, "read", read)
    return seen


def titles(storage: Storage, query: str, **kwargs: Any) -> list[str]:
    return [one["title"] for one in search(storage, query, **kwargs)["results"]]


def test_fr_srch_02_finds_what_is_inside_documents(storage: Storage) -> None:
    with_documents(
        storage.root,
        "papers",
        {
            "charter.pdf": CHARTER,
            "lease.docx": docx("Договор аренды маяка"),
            "rules.odt": odt("Правила гавани"),
            "log.txt": "Ночь прошла спокойно".encode("cp1251"),
            "scan.pdf": pdf(""),
            "table.csv": "взносы;моряки".encode(),
        },
    )

    # any form of the word, as in every other text (FR-SRCH-03)
    assert titles(storage, "взнос моряка") == ["charter.pdf"]
    assert titles(storage, "аренда") == ["lease.docx"]
    assert titles(storage, '"правила гавани"') == ["rules.odt"]
    assert titles(storage, "ночь") == ["log.txt"]
    assert sorted(titles(storage, "маяк")) == ["charter.pdf", "lease.docx"]
    assert titles(storage, "type:pdf маяк") == ["charter.pdf"]
    assert titles(storage, "маяк -аренда") == ["charter.pdf"]
    # the name still finds a document
    assert titles(storage, "scan") == ["scan.pdf"]


def test_fr_srch_05_a_result_names_the_page_of_a_pdf(storage: Storage) -> None:
    with_documents(storage.root, "papers", {"charter.pdf": CHARTER, "a.docx": docx("взносы")})

    first, second = search(storage, "взносы")["results"]
    pages = {one["title"]: (one["page"], one["snippet"]) for one in (first, second)}
    assert pages == {
        "charter.pdf": (3, "**Взносы** платят смотрители и моряки"),
        "a.docx": (None, "**взносы**"),
    }
    # the name has the word, the text does not: its beginning, and no page
    (named,) = search(storage, "charter")["results"]
    assert (named["page"], named["snippet"]) == (None, "Устав общества смотрителей маяка")


def test_the_own_text_of_an_entity_comes_before_that_of_its_file(storage: Storage) -> None:
    data = pdf("first page", "The lamp of the tower")
    path = capture(
        storage.root, "papers", [document("a.pdf", data, text="A caption about the lamp")]
    )
    (path / "data/files").mkdir()
    (path / "data/files/a.pdf").write_bytes(data)

    (found,) = search(storage, "lamp")["results"]
    assert (found["page"], found["snippet"]) == (None, "A caption about the **lamp**")
    (found,) = search(storage, "tower")["results"]
    assert (found["page"], found["snippet"]) == (2, "The lamp of the **tower**")


def test_the_page_with_the_most_of_the_query() -> None:
    pages = [
        "the lease of a boat",
        "the keeper",
        "the keeper signs the lease",
        "a lease of the lighthouse and its keeper",
    ]

    def best(query: str) -> int | None:
        return best_part(pages, parse_query(query))

    assert best("lease") == 0
    assert best("leases keepers") == 2
    assert best('"lease of the lighthouse"') == 3
    assert best("keeper light*") == 3
    assert best("boat OR signs") == 0
    assert best("lease -boat") == 0
    assert best("captain") is None
    # a phrase that goes on over two pages: the first page with a word of it
    assert best('"boat the keeper"') == 0


def test_the_snippet_begins_where_the_phrase_is(storage: Storage) -> None:
    page = "\n".join(["Lamp oil is dear", *["Nothing here"] * 40, "Oil the lamp at dusk"])
    with_documents(storage.root, "papers", {"a.pdf": pdf("Title", page)})

    (found,) = search(storage, '"the lamp"')["results"]
    assert found["page"] == 2
    assert found["snippet"].endswith("Oil **the** **lamp** at dusk")


# --- when the texts are read ------------------------------------------------------------------


def test_fr_srch_06_a_document_is_found_by_its_name_before_it_is_read(
    storage: Storage, readings: list[str]
) -> None:
    with_documents(storage.root, "papers", {"charter.pdf": CHARTER, "b.txt": b"The lamp"})

    assert update(storage).unread == 2
    seen = find(storage, "charter", Filters(), sync=False)
    assert (seen.matches.total, seen.stats.unread, readings) == (1, 2, [])
    assert find(storage, "взносы", Filters(), sync=False).matches.total == 0

    events: list[dict[str, Any]] = []
    assert read_documents(storage, progress=events.append) == 0
    assert readings == ["charter.pdf", "b.txt"]
    assert [(one["done"], one["total"]) for one in events] == [(0, 2), (1, 2)]
    after = find(storage, "взносы", Filters(), sync=False)
    assert (after.matches.total, after.stats.unread) == (1, 0)
    assert read_documents(storage) == 0 and len(readings) == 2


def test_a_search_does_not_wait_for_all_documents(
    storage: Storage, monkeypatch: pytest.MonkeyPatch, readings: list[str]
) -> None:
    documents = {f"{n}.txt": f"The lamp {n}".encode() for n in range(4)}
    with_documents(storage.root, "papers", documents)
    monkeypatch.setattr(search_module, "READ_SECONDS", 0.0)

    found = search(storage, "lamp")
    assert (found["total"], found["index"]["unread_documents"], readings) == (0, 4, [])
    answers = iter([False, False, False, True])
    assert read_documents(storage, stop=lambda: next(answers)) == 1
    assert search(storage, "lamp")["total"] == 3
    monkeypatch.setattr(search_module, "READ_SECONDS", 60.0)
    found = search(storage, "lamp")
    assert (found["total"], found["index"]["unread_documents"]) == (4, 0)


def test_a_search_in_a_project_reads_the_documents_of_the_project(
    storage: Storage, readings: list[str]
) -> None:
    with_documents(storage.root, "one", {"one.txt": b"The lamp"})
    with_documents(storage.root, "two", {"two.txt": b"The lamp"})
    update(storage)

    assert titles(storage, "lamp", project="two") == ["two.txt"]
    assert readings == ["two.txt"]
    assert titles(storage, "lamp", collection="default") == ["one.txt", "two.txt"]


def test_the_same_file_is_read_once(storage: Storage, readings: list[str]) -> None:
    with_documents(storage.root, "one", {"charter.pdf": CHARTER, "copy.pdf": CHARTER})
    assert len(titles(storage, "взносы")) == 2
    with_documents(storage.root, "two", {"again.pdf": CHARTER})
    assert len(titles(storage, "взносы")) == 3
    # nor does a rebuild read it again (FR-SRCH-06)
    document = reindex(storage)["search"]
    assert document["documents"] == {"read": 3, "empty": 0, "failed": 0, "unread": 0}
    assert len(titles(storage, "взносы")) == 3
    assert readings == ["charter.pdf"]


def test_a_rebuild_tries_the_failed_ones_again(
    storage: Storage, readings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    documents = {"a.pdf": b"not a PDF", "b.pdf": pdf(""), "c.pdf": pdf("lamp")}
    with_documents(storage.root, "papers", documents)

    assert titles(storage, "lamp") == ["c.pdf"]
    assert search(storage, "lamp")["index"]["unread_documents"] == 0
    assert readings == ["a.pdf", "b.pdf", "c.pdf"]
    counts = reindex(storage)["search"]["documents"]
    assert counts == {"read": 1, "empty": 1, "failed": 1, "unread": 0}
    assert readings[3:] == ["a.pdf"]


def test_texts_of_other_rules_are_read_again(
    storage: Storage, readings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    with_documents(storage.root, "papers", {"a.txt": b"The lamp"})
    assert titles(storage, "lamp") == ["a.txt"]
    monkeypatch.setattr(search_module, "READER", doctext.READER + 1)
    reindex(storage)
    assert readings == ["a.txt", "a.txt"]
    assert titles(storage, "lamp") == ["a.txt"]


def test_another_file_of_the_same_entity_is_another_version(storage: Storage) -> None:
    """A letter names its attachment as before, and what is in it is not the same."""
    for started, data in (("2026-01-02T03:04:05Z", b"old"), ("2026-02-02T03:04:05Z", b"new")):
        path = capture(
            storage.root,
            "mail",
            [document("a.txt", data, content_hash=None)],
            started=started,
        )
        (path / "data/files").mkdir()
        (path / "data/files/a.txt").write_bytes(data)

    assert titles(storage, "old") == titles(storage, "new") == ["a.txt"]
    (found,) = search(storage, "a.txt")["results"]
    assert found["snippet"] == "new"


# --- what is gone -----------------------------------------------------------------------------


def texts(storage: Storage) -> int:
    with database(storage.root / "search/index.sqlite") as db:
        return int(db.execute("SELECT count(*) FROM texts").fetchone()[0])


def test_the_text_of_a_deleted_capture_does_not_stay(storage: Storage) -> None:
    first = with_documents(storage.root, "one", {"charter.pdf": CHARTER, "a.txt": b"The lamp"})
    second = with_documents(storage.root, "two", {"charter.pdf": CHARTER})
    assert len(titles(storage, "взносы")) == 2 and texts(storage) == 2

    shutil.rmtree(first)
    assert len(titles(storage, "взносы")) == 1
    assert texts(storage) == 1
    shutil.rmtree(second)
    assert titles(storage, "взносы") == []
    assert texts(storage) == 0


def test_a_document_that_is_not_there(storage: Storage, readings: list[str]) -> None:
    path = with_documents(storage.root, "papers", {"a.txt": b"The lamp", "b.txt": b"The tower"})
    update(storage)
    (path / "data/files/a.txt").unlink()
    assert read_documents(storage) == 0
    assert reindex(storage)["search"]["documents"]["failed"] == 1

    # its folder is gone, as when a disk is: the documents wait until it is back
    with SearchIndex(storage) as index:
        index.db.execute("UPDATE files SET waiting = 1")
        index.db.execute("DELETE FROM texts")
    moved = path.rename(path.with_name("elsewhere"))
    assert read_documents(storage) == 2
    moved.rename(path)
    assert read_documents(storage) == 0


def test_a_path_out_of_the_package_is_not_read(storage: Storage, readings: list[str]) -> None:
    secret = storage.root / "secret.txt"
    one = document("a.txt", b"x")
    one["file"]["path"] = "data/../../../../../../../secret.txt"
    capture(storage.root, "papers", [one])
    secret.write_text("The lamp")

    assert search(storage, "lamp")["total"] == 0
    assert readings == []


def test_another_process_that_changes_the_index_is_no_error(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_documents(storage.root, "papers", {"a.txt": b"The lamp"})
    update(storage)
    monkeypatch.setattr(search_module, "BUSY_TIMEOUT", 0.05)
    other = sqlite3.connect(storage.root / "search/index.sqlite", isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    assert read_documents(storage) == 1
    other.execute("ROLLBACK")
    other.close()
    assert read_documents(storage) == 0


def test_an_index_that_cannot_be_written_serves_as_it_is(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_documents(storage.root, "papers", {"a.txt": b"The lamp"})
    update(storage)

    def connect(self: SearchIndex) -> sqlite3.Connection:
        """As SQLite opens an index that it may only read."""
        return sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, isolation_level=None)

    monkeypatch.setattr(SearchIndex, "_connect", connect)
    found = search(storage, "a.txt")
    assert (found["total"], found["index"]["unread_documents"]) == (1, 1)
    assert not search_module.cache_in_use(storage.root)


def test_reading_can_be_stopped_in_a_document(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_documents(storage.root, "papers", {"a.txt": b"The lamp", "b.txt": b"The lamp too"})
    update(storage)
    with TextReader() as reader:
        reader.stop()
        assert read_documents(storage, reader=reader) == 2
    with TextReader() as reader:
        original = reader._start

        def start() -> Any:
            process = original()
            reader.stop()  # after the document was given to the process
            return process

        monkeypatch.setattr(reader, "_start", start)
        assert read_documents(storage, reader=reader) == 2  # it is not taken for unreadable
    assert read_documents(storage) == 0


# --- those that use it ------------------------------------------------------------------------


def test_the_filter_of_a_viewer_looks_inside_documents(storage: Storage) -> None:
    path = with_documents(storage.root, "papers", {"charter.pdf": CHARTER, "b.txt": b"The lamp"})
    update(storage)
    read_documents(storage)

    assert len(matching_entities(storage, path, parse_query("взносы"))) == 1


def test_the_text_of_one_document(storage: Storage, readings: list[str]) -> None:
    path = with_documents(storage.root, "papers", {"charter.pdf": CHARTER})
    one = document("charter.pdf", CHARTER)

    found = document_text(storage, path, one)  # the search has not read it yet
    assert found is not None and found.text.count("\f") == 2
    search(storage, "взносы")
    assert document_text(storage, path, one) == found
    assert readings == ["charter.pdf"] * 2
    assert document_text(storage, path, entity("1", "a message")) is None
    gone = document_text(storage, path, document("gone.txt", b"x"))
    assert gone is not None and gone.state == "failed"


def test_the_commands_say_what_was_not_read(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    documents = {"charter.pdf": CHARTER, "scan.pdf": pdf(""), "a.pdf": b"no PDF"}
    with_documents(storage.root, "papers", documents)
    monkeypatch.setattr(search_module, "READ_SECONDS", 0.0)
    place = ["--storage", str(storage.root)]

    result = runner.invoke(app, ["search", "charter", *place])
    assert result.exit_code == 0
    assert "3 documents are not read yet" in result.stderr
    assert "maruvan reindex" in result.stderr
    result = runner.invoke(app, ["search", "charter", "--json", *place])
    assert json.loads(result.stdout)["index"]["unread_documents"] == 3

    result = runner.invoke(app, ["reindex", *place])
    assert result.exit_code == 0, result.output
    assert "documents: 1 read, 1 without text, 1 not readable" in result.stdout
    result = runner.invoke(app, ["search", "взносы", *place])
    assert "· page 3" in result.stdout
    assert "not read yet" not in result.stderr
