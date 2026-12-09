"""Search within the captures of the storage (FR-SRCH-01, FR-SRCH-03, FR-SRCH-06, ADR-0030)
and ``maruvan search``."""

from __future__ import annotations

import gzip
import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from maruvan_cli.app import app
from maruvan_core import search as search_module
from maruvan_core.errors import UsageError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.search import (
    INDEX_DIR,
    INDEX_FILE,
    SearchIndex,
    find_entity,
    parse_query,
    search,
    snippet,
)
from maruvan_core.storage import Storage
from search_fixture import capture, entity, entity_ids

runner = CliRunner()


@pytest.fixture
def storage(tmp_path: Path) -> Storage:
    return Storage(tmp_path / "storage")


def found(storage: Storage, query: str, **kwargs: Any) -> list[str]:
    """``native_id`` of the results, in their order."""
    return [str(r["url"]).rsplit("/", 1)[-1] for r in search(storage, query, **kwargs)["results"]]


def test_fr_srch_03_russian_and_english_word_forms(storage: Storage) -> None:
    capture(
        storage.root,
        "channel",
        [
            entity("1", "Наш архив открыт для всех"),
            entity("2", "Новые архивы библиотек"),
            entity("3", "Ёлка и щётка"),
            entity("4", "Archiving websites with crawlers"),
            entity("5", "Архитектура зданий"),
        ],
    )
    # Snowball cuts "архив" to "арх" and "архивы" to "архив": both forms find both posts
    assert sorted(found(storage, "архив")) == ["1", "2"]
    assert sorted(found(storage, "архивов")) == ["1", "2"]
    assert sorted(found(storage, "АРХИВЫ")) == ["1", "2"]
    assert found(storage, "елка щетка") == ["3"]  # ё and е are one letter
    assert found(storage, "archives crawler") == ["4"]


def test_query_syntax(storage: Storage) -> None:
    capture(
        storage.root,
        "channel",
        [
            entity("1", "Веб-архивы сайтов и каналов"),
            entity("2", "Архив сайтов закрыт"),
            entity("3", "Каналы Telegram"),
            entity("4", "e-mail archives"),
        ],
    )
    assert found(storage, '"архив сайтов"') == ["2"]  # the exact words in order
    assert sorted(found(storage, "сайтов")) == ["1", "2"]
    assert found(storage, "сайтов -закрыт") == ["1"]
    assert sorted(found(storage, "закрыт OR telegram")) == ["2", "3"]
    assert sorted(found(storage, "канал*")) == ["1", "3"]
    assert found(storage, "e-mail") == ["4"]
    for bad in ("", "   ", "-закрыт", '""'):
        with pytest.raises(UsageError):
            search(storage, bad)
    with pytest.raises(UsageError):
        search(storage, "слово " * 40)


def test_parse_query_builds_safe_expressions() -> None:
    query = parse_query('a"b OR c) -"d NEAR(e"')
    assert query.match.count('"') % 2 == 0
    assert "NEAR(" not in query.match  # words only, quoted: no FTS5 operators of the user
    assert parse_query("архив").words == {"архив", "арх"}


def test_title_ranks_above_text_and_snippet_marks_matches(storage: Storage) -> None:
    capture(
        storage.root,
        "channel",
        [
            entity("1", "В конце длинного текста упоминается " + "слово " * 80 + "маяк."),
            entity("2", "Про другое.", title="Маяк на острове"),
        ],
    )
    document = search(storage, "маяк")
    assert [r["url"].rsplit("/", 1)[-1] for r in document["results"]] == ["2", "1"]
    text_hit = document["results"][1]["snippet"]
    assert text_hit.startswith("…") and "**маяк**" in text_hit
    assert document["results"][0]["title"] == "Маяк на острове"


def test_snippet_strips_control_characters() -> None:
    query = parse_query("ok")
    text = "evil \x1b[31mred\x1b[0m ‮text‬ ok\n\nend"
    assert snippet(text, query) == "evil [31mred [0m text **ok** end"


def test_filters_and_paging(storage: Storage) -> None:
    capture(storage.root, "news", [entity(str(n), f"новость номер {n}") for n in range(5)])
    capture(storage.root, "files", [entity("f", "новость в файле", kind="file")])
    capture(storage.root, "other", [entity("o", "новость другой коллекции")], collection="work")
    assert search(storage, "новость")["total"] == 7
    assert search(storage, "новость", project="news")["total"] == 5
    assert found(storage, "новость", kind="file") == ["f"]
    assert found(storage, "новость", collection="work") == ["o"]
    first = search(storage, "новость", project="news", limit=2)
    second = search(storage, "новость", project="news", limit=2, cursor=first["next_cursor"])
    last = search(storage, "новость", project="news", limit=2, cursor="4")
    seen = [r["entity_id"] for r in first["results"] + second["results"] + last["results"]]
    assert len(set(seen)) == 5 and last["next_cursor"] is None
    with pytest.raises(UsageError):
        search(storage, "новость", kind="tweet")
    with pytest.raises(UsageError):
        search(storage, "новость", cursor="minus")


def test_one_result_per_entity_across_captures(storage: Storage) -> None:
    """The same post in three captures: one result, from the latest capture."""
    old = capture(storage.root, "channel", [entity("1", "маяк")], started="2026-01-01T00:00:00Z")
    capture(storage.root, "channel", [entity("1", "маяк")], started="2026-02-01T00:00:00Z")
    new = capture(
        storage.root,
        "channel",
        [entity("1", "маяк погас"), entity("2", "маяк")],
        started="2026-03-01T00:00:00Z",
    )
    document = search(storage, "маяк")
    by_id = {r["url"].rsplit("/", 1)[-1]: r for r in document["results"]}
    assert document["total"] == 2
    assert by_id["1"]["entity_id"] == entity_ids(new)["1"] and by_id["1"]["captures"] == 3
    # the old text is kept by the index once for both captures that hold it
    db = sqlite3.connect(storage.root / INDEX_DIR / INDEX_FILE)
    try:
        assert db.execute("SELECT count(*) FROM docs WHERE native_id = '1'").fetchone()[0] == 2
    finally:
        db.close()
    # a version that only an older capture holds is still found
    capture(storage.root, "channel", [entity("1", "другой текст")], started="2026-04-01T00:00:00Z")
    assert (
        search(storage, "маяк", capture=str(old))["results"][0]["entity_id"]
        == (entity_ids(old)["1"])
    )


def test_fr_srch_06_index_follows_the_captures(storage: Storage) -> None:
    first = capture(storage.root, "channel", [entity("1", "маяк")])
    document = search(storage, "маяк")
    assert document["index"]["added"] == 1 and document["index"]["entities"] == 1
    again = search(storage, "маяк")["index"]
    assert again["added"] == 0 and again["removed"] == 0 and again["captures"] == 1
    capture(storage.root, "channel", [entity("2", "маяк")], started="2026-05-01T00:00:00Z")
    assert search(storage, "маяк")["total"] == 2
    shutil.rmtree(first)
    gone = search(storage, "маяк")
    assert gone["index"]["removed"] == 1 and gone["total"] == 1


def test_damaged_index_is_built_again(storage: Storage) -> None:
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    index = storage.root / INDEX_DIR / INDEX_FILE
    for suffix in ("-wal", "-shm"):
        Path(f"{index}{suffix}").unlink(missing_ok=True)
    index.write_bytes(b"not a database" * 100)
    assert search(storage, "маяк")["total"] == 1


def test_damaged_entities_file_is_reported(storage: Storage) -> None:
    good = capture(storage.root, "channel", [entity("1", "маяк")])
    bad = capture(storage.root, "channel", [entity("2", "маяк")], started="2026-05-01T00:00:00Z")
    (bad / "data/normalized/entities.jsonl.gz").write_bytes(b"\x1f\x8b broken")
    document = search(storage, "маяк")
    assert document["total"] == 1 and document["results"][0]["capture_id"] in good.name
    assert [e["capture"] for e in document["index"]["errors"]] == [str(bad)]
    # noted once: the next search does not read the damaged file again
    assert search(storage, "маяк")["index"]["errors"] == []


def test_busy_index_is_searched_as_it_is(storage: Storage, monkeypatch: pytest.MonkeyPatch) -> None:
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    capture(storage.root, "channel", [entity("2", "маяк")], started="2026-05-01T00:00:00Z")
    monkeypatch.setattr(search_module, "BUSY_TIMEOUT", 0.1)
    db = sqlite3.connect(storage.root / INDEX_DIR / INDEX_FILE, isolation_level=None)
    db.execute("BEGIN IMMEDIATE")  # another process updates the index
    try:
        document = search(storage, "маяк")
    finally:
        db.execute("ROLLBACK")
        db.close()
    assert document["index"]["busy"] is True and document["total"] == 1


def test_find_entity_by_id_and_capture(storage: Storage) -> None:
    path = capture(storage.root, "channel", [entity("1", "маяк", title="Остров")])
    entity_id = entity_ids(path)["1"]
    located, item = find_entity(storage, entity_id)
    assert located == path and item["title"] == "Остров"
    _, same = find_entity(storage, entity_id, capture=path.name.rsplit("-", 1)[-1])
    assert same == item
    with pytest.raises(UsageError):
        find_entity(storage, "ent_missing")
    with pytest.raises(UsageError):
        find_entity(storage, "ent_missing", capture="channel")


def test_index_is_shared_by_two_handles(storage: Storage) -> None:
    capture(storage.root, "channel", [entity("1", "маяк")])
    with SearchIndex(storage) as one, SearchIndex(storage) as two:
        assert one.sync().added == 1
        assert two.sync().added == 0


@pytest.mark.parametrize("contentless", [True, False])
def test_index_with_and_without_a_copy_of_the_columns(
    storage: Storage, monkeypatch: pytest.MonkeyPatch, contentless: bool
) -> None:
    """SQLite before 3.43 has no contentless_delete: the index keeps a copy of the columns."""
    if not contentless:
        monkeypatch.setattr(search_module, "CONTENTLESS", ", no_such_option = 1")
    first = capture(storage.root, "channel", [entity("1", "маяк"), entity("2", "остров")])
    assert search(storage, "маяк")["total"] == 1
    shutil.rmtree(first)  # deletes its rows from the full-text table
    capture(storage.root, "channel", [entity("3", "маяк")], started="2026-05-01T00:00:00Z")
    assert found(storage, "маяк") == ["3"]
    db = sqlite3.connect(storage.root / INDEX_DIR / INDEX_FILE)
    try:
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name = 'fts'").fetchone()[0]
        rows = db.execute("SELECT count(*) FROM fts").fetchone()[0]
    finally:
        db.close()
    assert ("contentless_delete" in sql) is contentless
    assert rows == 1


def test_cli_search(storage: Storage) -> None:
    path = capture(storage.root, "channel", [entity("1", "Маяк на острове", author="Смотритель")])
    result = runner.invoke(app, ["search", "маяк", "--storage", str(storage.root), "--json"])
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["total"] == 1
    hit = document["results"][0]
    assert hit["entity_id"] == entity_ids(path)["1"] and hit["author"] == "Смотритель"
    human = runner.invoke(app, ["search", "смотритель", "--storage", str(storage.root)])
    assert human.exit_code == 0
    assert "1 result for 'смотритель'" in human.stdout
    assert "channel" in human.stdout and entity_ids(path)["1"] in human.stdout
    # a query that starts with "-" follows "--", or it would be read as an option
    bad = runner.invoke(app, ["search", "--storage", str(storage.root), "--json", "--", "-маяк"])
    assert bad.exit_code == ExitCode.USAGE
    assert json.loads(bad.stdout)["exit_code"] == ExitCode.USAGE
    missing = runner.invoke(
        app, ["search", "маяк", "--project", "nope", "--storage", str(storage.root)]
    )
    assert missing.exit_code == ExitCode.USAGE


def test_entities_without_text_are_located(storage: Storage) -> None:
    path = capture(storage.root, "files", [entity("f", None, kind="file", title=None)])
    with gzip.open(path / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        entity_id = json.loads(fh.readline())["id"]
    assert find_entity(storage, entity_id)[0] == path
