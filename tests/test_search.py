"""Search within the captures of the storage (FR-SRCH-01, FR-SRCH-03, FR-SRCH-06, ADR-0030)
and ``maruvan search``."""

from __future__ import annotations

import errno
import gzip
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from maruvan_cli.app import app
from maruvan_core import search as search_module
from maruvan_core.errors import MaruvanError, UsageError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.query import parse_query, snippet
from maruvan_core.search import (
    INDEX_DIR,
    INDEX_FILE,
    SearchIndex,
    SearchIndexBusy,
    SearchUnavailable,
    find_entity,
    index_path,
    reindex,
    search,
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
    last = search(storage, "новость", project="news", limit=2, cursor=second["next_cursor"])
    seen = [r["entity_id"] for r in first["results"] + second["results"] + last["results"]]
    assert len(set(seen)) == 5 and last["next_cursor"] is None
    with pytest.raises(UsageError):
        search(storage, "новость", kind="tweet")
    for cursor in ("minus", "4", "4:zz", "-1:" + "0" * 12):
        with pytest.raises(UsageError, match="invalid cursor"):
            search(storage, "новость", cursor=cursor)


def test_pages_read_the_index_of_the_first_page(storage: Storage) -> None:
    """A page never repeats or skips a result: when a capture lands between pages, the next
    page fails instead of reading a changed index."""
    capture(storage.root, "news", [entity(str(n), f"новость номер {n}") for n in range(5)])
    first = search(storage, "новость", limit=2)
    capture(storage.root, "news", [entity("9", "новость")], started="2026-05-01T00:00:00Z")
    # the next pages do not bring the index up to date, so this one still matches
    second = search(storage, "новость", limit=2, cursor=first["next_cursor"])
    assert second["total"] == 5 and second["index"]["added"] == 0
    assert search(storage, "новость")["total"] == 6  # a first page brings it up to date
    with pytest.raises(UsageError, match="changed since the first page"):
        search(storage, "новость", limit=2, cursor=second["next_cursor"])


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


def failing_entities(
    monkeypatch: pytest.MonkeyPatch, bad: Path, error: BaseException, *, times: int = 1_000
) -> None:
    """Make reading the entities of ``bad`` fail after its first entity, ``times`` times."""
    real = search_module.iter_entities
    left = [times]

    def iter_entities(path: Path) -> Iterator[dict[str, Any]]:
        for number, item in enumerate(real(path)):
            if number and path.resolve() == bad.resolve() and left[0] > 0:
                left[0] -= 1
                raise error
            yield item

    monkeypatch.setattr(search_module, "iter_entities", iter_entities)


def test_damaged_deflate_stream_is_reported(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bad deflate block raises zlib.error, which is not an OSError or a ValueError."""
    good = capture(storage.root, "channel", [entity("1", "маяк")])
    bad = capture(
        storage.root,
        "channel",
        [entity("2", "маяк"), entity("3", "маяк")],
        started="2026-05-01T00:00:00Z",
    )
    failing_entities(monkeypatch, bad, zlib.error("invalid distance too far back"))
    document = search(storage, "маяк")
    assert [r["capture_id"] for r in document["results"]] == [good.name.rsplit("-", 1)[-1]]
    [error] = document["index"]["errors"]
    assert error["capture"] == str(bad) and error["error"].startswith("zlib.error: ")
    with pytest.raises(MaruvanError, match="cannot read the entities"):
        find_entity(storage, entity_ids(bad)["3"], capture=str(bad))


def test_unreadable_capture_is_tried_again(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read error that may pass (a network drive, a lock) does not record the capture."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    bad = capture(
        storage.root,
        "channel",
        [entity("2", "маяк"), entity("3", "маяк")],
        started="2026-05-01T00:00:00Z",
    )
    failing_entities(monkeypatch, bad, PermissionError("locked by another program"), times=1)
    first = search(storage, "маяк")
    assert first["total"] == 1 and first["index"]["captures"] == 1
    assert [e["capture"] for e in first["index"]["errors"]] == [str(bad)]
    second = search(storage, "маяк")
    assert second["total"] == 3 and second["index"]["added"] == 1
    assert second["index"]["errors"] == []


def test_unfinished_captures_are_not_indexed(storage: Storage) -> None:
    """A folder still named .partial (finalize writes the manifest before the rename) or
    .abandoned is not a finished capture."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    for number, suffix in enumerate((".partial", ".abandoned"), 2):
        folder = capture(
            storage.root, "channel", [entity(str(number), "маяк")], started=f"2026-0{number}-01"
        )
        folder.rename(folder.with_name(folder.name + suffix))
    document = search(storage, "маяк")
    assert found(storage, "маяк") == ["1"] and document["index"]["captures"] == 1


def test_index_damaged_inside_is_built_again(storage: Storage) -> None:
    """Damage past the header shows only in the queries; the index is built again."""
    capture(storage.root, "channel", [entity(str(i), f"маяк текст {i} " * 30) for i in range(400)])
    assert search(storage, "маяк")["total"] == 400
    index = storage.root / INDEX_DIR / INDEX_FILE
    data = bytearray(index.read_bytes())
    assert len(data) > 16 * 4096
    for start in range(2 * 4096, len(data) - 4096, 4096):  # the first two pages stay
        data[start : start + 400] = b"\xab" * 400
    index.write_bytes(bytes(data))
    assert search(storage, "маяк")["total"] == 400
    assert search(storage, "маяк -текст")["total"] == 0


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions, not root"
)
def test_read_only_storage_keeps_the_index_in_the_user_cache(
    storage: Storage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture(storage.root, "channel", [entity("1", "маяк")])
    cache = tmp_path / "cache"
    monkeypatch.setattr(search_module, "user_cache_root", lambda: cache)
    storage.root.chmod(0o555)
    try:
        document = search(storage, "маяк")
    finally:
        storage.root.chmod(0o755)
    assert document["total"] == 1
    assert Path(document["index"]["path"]).is_relative_to(cache)
    assert not (storage.root / INDEX_DIR).exists()
    # an index made while the storage could be written, then the storage made read-only
    shutil.rmtree(cache)
    assert Path(search(storage, "маяк")["index"]["path"]).parent == storage.root / INDEX_DIR
    folder = storage.root / INDEX_DIR
    folder.chmod(0o555)
    try:
        document = search(storage, "маяк")
    finally:
        folder.chmod(0o755)
    assert document["total"] == 1
    assert Path(document["index"]["path"]).is_relative_to(cache)


def test_newer_index_is_left_alone(storage: Storage) -> None:
    """An index of a newer Maruvan is refused, not dropped: that Maruvan may still use it."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    index = storage.root / INDEX_DIR / INDEX_FILE
    db = sqlite3.connect(index)
    db.execute(f"PRAGMA user_version = {search_module.SCHEMA_VERSION + 1}")
    db.close()
    with pytest.raises(search_module.SearchUnavailable, match="newer Maruvan") as info:
        search(storage, "маяк")
    assert info.value.exit_code == ExitCode.NEEDS_ACCESS
    db = sqlite3.connect(index)
    assert db.execute("SELECT count(*) FROM captures").fetchone()[0] == 1
    db.close()


def test_phrase_does_not_run_across_title_text_and_author(storage: Storage) -> None:
    capture(
        storage.root,
        "channel",
        [entity("1", "архив обновлён смотритель", title="Новости веб", author="Смотритель маяка")],
    )
    assert found(storage, '"новости веб"') == ["1"]
    assert found(storage, '"смотритель маяка"') == ["1"]
    assert found(storage, '"веб архив"') == []
    assert found(storage, '"смотритель смотритель"') == []


def test_result_fields_from_the_entity_are_cleaned(storage: Storage) -> None:
    capture(
        storage.root,
        "channel",
        [entity("1", "маяк", created_at="2026-01-01\x1b]0;title\x07", platform="tg\u202e")],
    )
    [result] = search(storage, "маяк")["results"]
    assert result["created_at"] == "2026-01-01 ]0;title" and result["platform"] == "tg"


def test_snippet_of_a_long_text_finds_a_late_match() -> None:
    text = "обычное слово " * 70_000 + "маяки светят"
    assert snippet(text, parse_query("маяк")).endswith("**маяки** светят")
    assert snippet(text, parse_query("свет*")).endswith("маяки **светят**")
    assert "**" not in snippet(text, parse_query("остров"))


def test_pages_of_a_project_ignore_other_projects(storage: Storage) -> None:
    """The cursor follows the captures in the scope of the search only."""
    capture(storage.root, "news", [entity(str(n), f"новость номер {n}") for n in range(5)])
    first = search(storage, "новость", project="news", limit=2)
    capture(storage.root, "other", [entity("o", "новость")], started="2026-05-01T00:00:00Z")
    assert search(storage, "новость", project="other")["index"]["added"] == 1
    second = search(storage, "новость", project="news", limit=2, cursor=first["next_cursor"])
    assert second["total"] == 5
    capture(storage.root, "news", [entity("9", "новость")], started="2026-06-01T00:00:00Z")
    assert search(storage, "новость", project="news")["total"] == 6
    with pytest.raises(UsageError, match="changed since the first page"):
        search(storage, "новость", project="news", limit=2, cursor=second["next_cursor"])


def test_missing_storage_is_not_created(tmp_path: Path) -> None:
    missing = Storage(tmp_path / "typo")
    with pytest.raises(UsageError, match="no storage at"):
        search(missing, "маяк")
    with pytest.raises(UsageError, match="no storage at"):
        find_entity(missing, "ent_x")
    assert not missing.root.exists()


def test_failed_commit_does_not_leave_the_transaction_open() -> None:
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
    db.execute(
        "CREATE TABLE child (parent INTEGER REFERENCES parent (id) DEFERRABLE INITIALLY DEFERRED)"
    )
    with pytest.raises(sqlite3.IntegrityError), search_module._Transaction(db):
        db.execute("INSERT INTO child VALUES (1)")  # COMMIT fails on the deferred key
    assert not db.in_transaction
    db.close()


def test_value_sqlite_cannot_store_does_not_hide_the_capture(storage: Storage) -> None:
    """A lone surrogate from a JSON escape cannot be encoded as UTF-8; it becomes U+FFFD."""
    path = capture(storage.root, "channel", [entity("1", "маяк BAD"), entity("2", "маяк")])
    entities = path / "data/normalized/entities.jsonl.gz"
    with gzip.open(entities, "rt", encoding="utf-8") as fh:
        text = fh.read().replace("BAD", "\\udc80")
    with gzip.open(entities, "wt", encoding="utf-8") as fh:
        fh.write(text)
    document = search(storage, "маяк")
    assert document["total"] == 2 and document["index"]["errors"] == []
    assert sorted(found(storage, "маяк")) == ["1", "2"]


def test_snippet_of_decomposed_letters() -> None:
    """Text in NFD (mail and files from macOS) gets its matches marked like composed text."""
    text = "Это мой маяк".replace("й", "и\u0306")
    assert snippet(text, parse_query("мой")) == "Это **мой** маяк"


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions, not root"
)
def test_index_folder_that_cannot_be_written(
    storage: Storage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The index file can be written but its folder cannot, so SQLite cannot make -wal
    there: the index goes to the user cache, and is removed from it once the storage can
    be written again."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    cache = tmp_path / "cache"
    monkeypatch.setattr(search_module, "user_cache_root", lambda: cache)
    folder = storage.root / "search"
    assert search(storage, "маяк")["total"] == 1
    folder.chmod(0o555)
    try:
        document = search(storage, "маяк")
    finally:
        folder.chmod(0o755)
    assert document["total"] == 1
    assert Path(document["index"]["path"]).is_relative_to(cache)
    again = search(storage, "маяк")
    assert again["index"]["path"] == str(folder / "index.sqlite")
    assert not any(cache.rglob("*.sqlite"))


def test_write_check_writes_nothing_once_the_index_exists(storage: Storage) -> None:
    """No file is made or removed in search/ to learn whether it can be written."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    folder = storage.root / "search"
    before = (folder.stat().st_mtime_ns, sorted(p.name for p in folder.iterdir()))
    assert index_path(storage.root) == folder / "index.sqlite"
    assert (folder.stat().st_mtime_ns, sorted(p.name for p in folder.iterdir())) == before


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX advisory locks")
def test_opening_the_index_keeps_the_locks_of_the_process(storage: Storage) -> None:
    """Closing a file drops every POSIX lock the process holds on it, SQLite's too
    (sqlite.org/howtocorrupt.html, 2.2): opening the index must not close a file of it
    behind the back of another connection of the process (an MCP server runs tools in
    threads)."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    path = storage.root / "search" / "index.sqlite"
    writer = sqlite3.connect(path, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    try:
        SearchIndex(storage).close()
        other = (
            "import sqlite3, sys\n"
            "db = sqlite3.connect(sys.argv[1], timeout=0, isolation_level=None)\n"
            "try:\n"
            "    db.execute('BEGIN IMMEDIATE')\n"
            "    print('got the lock')\n"
            "except sqlite3.OperationalError as exc:\n"
            "    print(exc)\n"
        )
        done = subprocess.run(
            [sys.executable, "-c", other, str(path)], capture_output=True, text=True, check=True
        )
        assert done.stdout.strip() == "database is locked"
    finally:
        writer.execute("ROLLBACK")
        writer.close()


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions, not root"
)
def test_read_only_index_is_used_until_it_must_change(
    storage: Storage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite opens a read-only index for reading: it serves searches as it is, and when a
    new capture must go in, the index in the user cache takes over, for the next pages
    too, until the storage can be written again. A search whose scope needs no change
    keeps that copy: removing it would make the next search build it again."""
    cache = tmp_path / "cache"
    monkeypatch.setattr(search_module, "user_cache_root", lambda: cache)
    capture(storage.root, "channel", [entity(str(n), "маяк") for n in range(3)])
    capture(storage.root, "other", [entity("o", "маяк")])
    assert search(storage, "маяк")["total"] == 4
    path = storage.root / "search" / "index.sqlite"
    path.chmod(0o444)
    try:
        assert search(storage, "маяк")["index"]["path"] == str(path)
        capture(storage.root, "channel", [entity("9", "маяк")], started="2026-05-01T00:00:00Z")
        first = search(storage, "маяк", limit=2)
        assert first["total"] == 5
        assert Path(first["index"]["path"]).is_relative_to(cache)
        other = search(storage, "маяк", project="other")
        assert Path(other["index"]["path"]).is_relative_to(cache)
        second = search(storage, "маяк", limit=2, cursor=first["next_cursor"])
        assert len(second["results"]) == 2
        assert search(storage, "маяк")["index"]["added"] == 0
    finally:
        for file in path.parent.iterdir():  # SQLite makes -wal and -shm as the file is
            file.chmod(0o644)
    back = search(storage, "маяк")
    assert back["index"]["path"] == str(path) and back["index"]["added"] == 1
    assert not any(cache.rglob("*.sqlite"))


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions, not root"
)
def test_damaged_index_in_the_storage_is_built_again_after_the_cache(
    storage: Storage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the index lives in the cache, a damaged index in a storage that can be written
    again is built again there, not taken for one that cannot be written."""
    cache = tmp_path / "cache"
    monkeypatch.setattr(search_module, "user_cache_root", lambda: cache)
    capture(storage.root, "channel", [entity("1", "маяк")])
    folder = storage.root / "search"
    folder.mkdir(mode=0o555)
    try:
        assert Path(search(storage, "маяк")["index"]["path"]).is_relative_to(cache)
    finally:
        folder.chmod(0o755)
    (folder / "index.sqlite").write_bytes(b"<html>not a database</html>" * 10)
    document = search(storage, "маяк")
    assert document["index"]["path"] == str(folder / "index.sqlite")
    assert document["total"] == 1
    assert not any(cache.rglob("*.sqlite"))


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions, not root"
)
def test_index_in_the_cache_is_the_only_one_brought_up_to_date(
    storage: Storage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the index lives in the user cache, a search lists the captures once: it does
    not sync the read-only index in the storage first."""
    monkeypatch.setattr(search_module, "user_cache_root", lambda: tmp_path / "cache")
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    path = storage.root / "search" / "index.sqlite"
    path.chmod(0o444)
    try:
        capture(storage.root, "channel", [entity("2", "маяк")], started="2026-05-01T00:00:00Z")
        search(storage, "маяк")
        listed: list[Path] = []
        real = search_module.capture_dirs

        def counted(directory: Path) -> Any:
            listed.append(directory)
            return real(directory)

        monkeypatch.setattr(search_module, "capture_dirs", counted)
        capture(storage.root, "channel", [entity("3", "маяк")], started="2026-06-01T00:00:00Z")
        document = search(storage, "маяк")
    finally:
        for file in path.parent.iterdir():
            file.chmod(0o644)
    assert document["total"] == 3 and document["index"]["added"] == 1
    assert len(listed) == 1


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions, not root"
)
def test_index_cannot_be_made_in_a_read_only_folder(
    storage: Storage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    monkeypatch.setattr(search_module, "user_cache_root", lambda: cache)
    capture(storage.root, "channel", [entity("1", "маяк")])
    folder = storage.root / "search"
    folder.mkdir(mode=0o555)
    try:
        document = search(storage, "маяк")
    finally:
        folder.chmod(0o755)
    assert document["total"] == 1
    assert Path(document["index"]["path"]).is_relative_to(cache)
    assert list(folder.iterdir()) == []


def test_passing_error_does_not_send_the_index_to_the_cache(
    storage: Storage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLITE_CANTOPEN where files can be made (no free file handles) is reported, not
    taken for a read-only storage that needs a second index."""
    cache = tmp_path / "cache"
    monkeypatch.setattr(search_module, "user_cache_root", lambda: cache)
    capture(storage.root, "channel", [entity("1", "маяк")])

    def cannot_open(self: SearchIndex) -> sqlite3.Connection:
        exc = sqlite3.OperationalError("unable to open database file")
        exc.sqlite_errorcode = sqlite3.SQLITE_CANTOPEN  # type: ignore[attr-defined]
        raise exc

    monkeypatch.setattr(SearchIndex, "_connect", cannot_open)
    with pytest.raises(SearchUnavailable, match="cannot open the search index"):
        search(storage, "маяк")
    assert not cache.exists()
    assert sorted(p.name for p in (storage.root / "search").iterdir()) == []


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
    known = sqlite3.sqlite_version_info >= (3, 43)  # Debian 12 has 3.40
    assert ("contentless_delete" in sql) is (contentless and known)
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


def test_fr_srch_06_reindex_builds_the_index_again(storage: Storage) -> None:
    """``reindex`` reads every capture again, also one changed by hand (its manifest kept
    its time), in the same file, so other connections to the index go on with it."""
    path = capture(storage.root, "channel", [entity("1", "маяк")])
    capture(storage.root, "channel", [entity("2", "маяк")], started="2026-05-01T00:00:00Z")
    search(storage, "маяк")
    index = storage.root / INDEX_DIR / INDEX_FILE
    inode = index.stat().st_ino
    other = sqlite3.connect(index, isolation_level=None)
    entities = path / "data/normalized/entities.jsonl.gz"
    with gzip.open(entities, "rt", encoding="utf-8") as fh:
        text = fh.read().replace("маяк", "маяк смотритель")
    with gzip.open(entities, "wt", encoding="utf-8") as fh:
        fh.write(text)
    assert search(storage, "смотритель")["total"] == 0  # the manifest did not change
    events: list[dict[str, Any]] = []
    document = reindex(storage, progress=events.append)
    assert document["search"]["captures"] == 2 and document["search"]["added"] == 2
    assert [(e["done"], e["total"]) for e in events] == [(0, 2), (1, 2)]
    assert search(storage, "смотритель")["total"] == 1
    assert index.stat().st_ino == inode
    assert other.execute("SELECT count(*) FROM captures").fetchone()[0] == 2
    other.close()


def test_reindex_waits_for_no_one(storage: Storage, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another process changing the index for longer than the busy timeout: exit code 6,
    and the index is left as it was."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    monkeypatch.setattr(search_module, "BUSY_TIMEOUT", 0.1)
    writer = sqlite3.connect(storage.root / INDEX_DIR / INDEX_FILE, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(SearchIndexBusy, match="another process") as raised:
            reindex(storage)
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    assert raised.value.exit_code == ExitCode.CONFLICT
    assert search(storage, "маяк")["total"] == 1


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions, not root"
)
def test_reindex_of_a_read_only_storage_builds_the_copy_in_the_cache(
    storage: Storage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    monkeypatch.setattr(search_module, "user_cache_root", lambda: cache)
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    index = storage.root / INDEX_DIR / INDEX_FILE
    index.chmod(0o444)
    try:
        document = reindex(storage)
    finally:
        for file in index.parent.iterdir():
            file.chmod(0o644)
    assert Path(document["search"]["path"]).is_relative_to(cache)
    assert document["search"]["captures"] == 1


def test_cli_reindex(storage: Storage, monkeypatch: pytest.MonkeyPatch) -> None:
    good = capture(storage.root, "channel", [entity("1", "маяк")])
    bad = capture(
        storage.root,
        "channel",
        [entity("2", "маяк"), entity("3", "маяк")],
        started="2026-05-01T00:00:00Z",
    )
    result = runner.invoke(app, ["reindex", "--search-only", "--storage", str(storage.root)])
    assert result.exit_code == 0, result.output
    assert "search index: 2 captures, 3 entities" in result.stdout
    failing_entities(monkeypatch, bad, OSError("network drive is gone"))
    partial = runner.invoke(app, ["reindex", "--storage", str(storage.root), "--json"])
    assert partial.exit_code == ExitCode.PARTIAL
    document = json.loads(partial.stdout)
    assert document["exit_code"] == ExitCode.PARTIAL
    assert [e["capture"] for e in document["search"]["errors"]] == [str(bad)]
    assert document["search"]["captures"] == 1 and good.exists()
    missing = runner.invoke(app, ["reindex", "--storage", str(storage.root / "typo"), "--json"])
    assert missing.exit_code == ExitCode.USAGE
    assert not (storage.root / "typo").exists()


def test_searches_read_the_old_index_while_it_is_rebuilt(storage: Storage) -> None:
    """Other connections read the whole old index until the rebuild is committed, so a search
    meanwhile neither misses results nor indexes the captures itself; an interrupted rebuild
    leaves the old index."""
    for number in range(3):
        capture(
            storage.root,
            "channel",
            [entity(str(number), "маяк")],
            started=f"2026-05-0{number + 1}T00:00:00Z",
        )
    search(storage, "маяк")
    other = sqlite3.connect(storage.root / INDEX_DIR / INDEX_FILE, isolation_level=None)
    seen: list[int] = []

    def watch(event: dict[str, Any]) -> None:
        seen.append(other.execute("SELECT count(*) FROM captures").fetchone()[0])

    try:
        reindex(storage, progress=watch)
        assert seen == [3, 3, 3]

        def stop(event: dict[str, Any]) -> None:
            if event["done"] == 2:
                raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            reindex(storage, progress=stop)
        assert other.execute("SELECT count(*) FROM captures").fetchone()[0] == 3
    finally:
        other.close()
    again = search(storage, "маяк")
    assert again["total"] == 3 and again["index"]["added"] == 0


def test_cursor_of_a_search_before_reindex_is_refused(storage: Storage) -> None:
    """The rows of a rebuilt index may come back the same, but its content may not: the next
    page of a search made before is refused, not served from a new order."""
    capture(storage.root, "channel", [entity(str(n), "маяк") for n in range(3)])
    first = search(storage, "маяк", limit=1)
    assert first["next_cursor"]
    reindex(storage)
    with pytest.raises(UsageError, match="changed since the first page"):
        search(storage, "маяк", limit=1, cursor=first["next_cursor"])


def test_reindex_waits_for_the_storage_instead_of_rebuilding_the_cache_copy(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While a copy of the index is in the user cache, a storage index that is busy is not
    a read-only one: reindex waits for it, and does not rebuild the copy that the next
    search would drop for the storage index."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    with SearchIndex(storage, cache=True) as copy:
        copy.sync()
    SearchIndex(storage).close()
    assert search_module.cache_in_use(storage.root)
    monkeypatch.setattr(search_module, "BUSY_TIMEOUT", 0.1)
    writer = sqlite3.connect(storage.root / INDEX_DIR / INDEX_FILE, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(SearchIndexBusy):
            reindex(storage)
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    document = reindex(storage)
    assert Path(document["search"]["path"]) == storage.root / INDEX_DIR / INDEX_FILE
    assert document["search"]["captures"] == 1
    assert not search_module.cache_in_use(storage.root)


def test_reindex_drops_every_table_of_the_index(storage: Storage) -> None:
    """A table the index no longer declares does not survive a rebuild."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    db = sqlite3.connect(storage.root / INDEX_DIR / INDEX_FILE, isolation_level=None)
    db.execute("CREATE TABLE leftover (value TEXT)")
    db.close()
    reindex(storage)
    db = sqlite3.connect(storage.root / INDEX_DIR / INDEX_FILE, isolation_level=None)
    try:
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
    finally:
        db.close()
    assert "leftover" not in names and "captures" in names


def test_reindex_of_tables_this_sqlite_cannot_open(storage: Storage) -> None:
    """An FTS5 table made by a newer SQLite, with an option this one does not know, cannot
    be dropped: reindex makes the index files again instead of failing."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    index = storage.root / INDEX_DIR / INDEX_FILE
    db = sqlite3.connect(index, isolation_level=None)
    db.execute("PRAGMA writable_schema = ON")
    db.execute(
        "UPDATE sqlite_master SET sql = replace(sql, 'tokenize', 'newer_option = 1, tokenize') "
        "WHERE name = 'fts'"
    )
    db.close()
    document = reindex(storage)
    assert document["search"]["captures"] == 1
    assert search(storage, "маяк")["total"] == 1


def test_cli_reindex_clears_the_progress_line_when_stopped(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io

    from maruvan_cli import app as app_module
    from maruvan_cli.console import CLEAR_LINE, Console

    capture(storage.root, "channel", [entity("1", "маяк")])
    terminal = io.StringIO()

    def console(**kwargs: Any) -> Console:
        return Console(terminal, tty=True, **kwargs)

    def stopped(store: Storage, *, progress: Any) -> dict[str, Any]:
        progress({"event": "progress", "phase": "search index", "done": 0, "total": 1})
        raise KeyboardInterrupt

    monkeypatch.setattr(app_module, "Console", console)
    monkeypatch.setattr(app_module, "reindex_storage", stopped)
    result = runner.invoke(app, ["reindex", "--search-only", "--storage", str(storage.root)])
    assert result.exit_code != 0
    assert "search index: 0/1" in terminal.getvalue()
    assert terminal.getvalue().endswith(CLEAR_LINE)


def test_reindex_on_a_full_disk_says_so_and_keeps_the_old_index(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite rolls the whole transaction back on a full disk: the error said is that one,
    not a ROLLBACK with nothing left to undo, and the old index stays."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    text = " ".join(f"слово{n}" for n in range(400))
    capture(
        storage.root,
        "channel",
        [entity(str(n), f"маяк {text}") for n in range(2, 300)],
        started="2026-05-01T00:00:00Z",
    )
    real = SearchIndex._connect

    def no_room(self: SearchIndex) -> sqlite3.Connection:
        db = real(self)
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        db.execute(f"PRAGMA max_page_count = {pages + 5}")
        return db

    monkeypatch.setattr(SearchIndex, "_connect", no_room)
    with pytest.raises(search_module.SearchIndexFull, match="no room on the disk") as raised:
        reindex(storage)
    assert "left as it was" in str(raised.value)
    assert raised.value.exit_code == ExitCode.ERROR
    monkeypatch.setattr(SearchIndex, "_connect", real)
    again = search(storage, "маяк")
    assert again["index"]["added"] == 1 and again["total"] == 299


def test_unreadable_table_that_cannot_be_dropped_sends_the_index_to_the_cache(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A table this SQLite cannot open makes the files again, as a damaged index does; when
    the storage refuses that, the index is rebuilt in the user cache."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    db = sqlite3.connect(storage.root / INDEX_DIR / INDEX_FILE, isolation_level=None)
    db.execute("PRAGMA writable_schema = ON")
    db.execute(
        "UPDATE sqlite_master SET sql = replace(sql, 'tokenize', 'newer_option = 1, tokenize') "
        "WHERE name = 'fts'"
    )
    db.close()
    real = SearchIndex._drop

    def refused(self: SearchIndex) -> None:
        if not self.in_cache:
            raise PermissionError(errno.EACCES, "in use by another process", str(self.path))
        real(self)

    monkeypatch.setattr(SearchIndex, "_drop", refused)
    document = reindex(storage)
    assert Path(document["search"]["path"]).parent == search_module.cache_folder(storage.root)
    assert document["search"]["captures"] == 1
    # the storage takes writes again, but its index is still unreadable: searches keep to
    # the copy instead of failing on the storage index
    found = search(storage, "маяк")
    assert found["total"] == 1
    assert Path(found["index"]["path"]).parent == search_module.cache_folder(storage.root)


def test_reindex_without_the_module_of_the_index_leaves_it(storage: Storage) -> None:
    """A SQLite that lacks the module of the index (a Python built without FTS5) gets exit
    code 4, and the index stays for the Python that can use it."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    index = storage.root / INDEX_DIR / INDEX_FILE
    db = sqlite3.connect(index, isolation_level=None)
    db.execute("PRAGMA writable_schema = ON")
    db.execute("UPDATE sqlite_master SET sql = replace(sql, 'fts5(', 'fts9(') WHERE name = 'fts'")
    db.close()
    inode = index.stat().st_ino
    with pytest.raises(SearchUnavailable, match="FTS5") as raised:
        reindex(storage)
    assert raised.value.exit_code == ExitCode.NEEDS_ACCESS
    assert index.stat().st_ino == inode
    db = sqlite3.connect(index, isolation_level=None)
    try:
        assert db.execute("SELECT count(*) FROM captures").fetchone()[0] == 1
    finally:
        db.close()


def _rewrite_fts(index: Path, old: str, new: str) -> None:
    db = sqlite3.connect(index, isolation_level=None)
    try:
        db.execute("PRAGMA writable_schema = ON")
        db.execute(
            "UPDATE sqlite_master SET sql = replace(sql, ?, ?) WHERE name = 'fts'", (old, new)
        )
    finally:
        db.close()


def test_search_builds_again_an_index_this_sqlite_cannot_read(storage: Storage) -> None:
    """An FTS5 table made by a newer SQLite, with an option this one does not know, is
    found when the index is opened: the index is made again, not a failed search."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    index = storage.root / INDEX_DIR / INDEX_FILE
    _rewrite_fts(index, "tokenize", "newer_option = 1, tokenize")
    found = search(storage, "маяк")
    assert found["total"] == 1 and found["index"]["added"] == 1


def test_search_without_the_module_of_the_index_says_so(storage: Storage) -> None:
    """A SQLite without the module of the index (a Python without FTS5): exit code 4 with
    the way out, and the index is left for a Python that has it."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    search(storage, "маяк")
    index = storage.root / INDEX_DIR / INDEX_FILE
    _rewrite_fts(index, "fts5(", "fts9(")
    inode = index.stat().st_ino
    with pytest.raises(SearchUnavailable, match="FTS5") as raised:
        search(storage, "маяк")
    assert raised.value.exit_code == ExitCode.NEEDS_ACCESS
    assert index.stat().st_ino == inode


def test_get_entity_without_the_module_of_the_index_reads_what_it_knows(
    storage: Storage,
) -> None:
    """Without the FTS5 module the index still says where an entity is, as long as nothing
    has to change in it; a new capture to index needs the module (exit code 4)."""
    capture(storage.root, "channel", [entity("1", "маяк")])
    entity_id = search(storage, "маяк")["results"][0]["entity_id"]
    _rewrite_fts(storage.root / INDEX_DIR / INDEX_FILE, "fts5(", "fts9(")
    assert find_entity(storage, entity_id)[1]["id"] == entity_id
    capture(storage.root, "channel", [entity("2", "маяк")], started="2026-05-01T00:00:00Z")
    with pytest.raises(SearchUnavailable, match="FTS5"):
        find_entity(storage, entity_id)
