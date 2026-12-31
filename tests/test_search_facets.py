"""The fields of a query, the filters, the order and the facets of the search (FR-SRCH-04,
FR-SRCH-05, FR-SRCH-07, ADR-0045)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from maruvan_cli.app import app
from maruvan_core import search as search_module
from maruvan_core.errors import UsageError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.query import excerpt, parse_query, tags_of
from maruvan_core.search import (
    Filters,
    SearchIndex,
    SearchIndexBusy,
    SearchIndexChanged,
    entity_summary,
    entity_twin,
    find,
    matching_entities,
    search,
    update,
)
from maruvan_core.storage import Storage
from search_fixture import capture, entity, entity_ids
from windows import set_clock

runner = CliRunner()


@pytest.fixture
def storage(tmp_path: Path) -> Storage:
    return Storage(tmp_path / "storage")


def file(native_id: str, name: str, mime: str | None = None, **fields: Any) -> dict[str, Any]:
    return entity(
        native_id,
        title=name,
        kind="file",
        file={"path": f"data/files/{name}", "mime": mime} if mime else None,
        **{"url": f"https://files.example.org/{native_id}", **fields},
    )


def found(storage: Storage, query: str, **kwargs: Any) -> list[str]:
    """``native_id`` of the results, in their order."""
    return [str(r["url"]).rsplit("/", 1)[-1] for r in search(storage, query, **kwargs)["results"]]


def counts(document: dict[str, Any], name: str) -> dict[str, int]:
    return {one["value"]: one["count"] for one in document["facets"][name]["values"]}


@pytest.fixture
def mixed(storage: Storage) -> Storage:
    """Three projects in two collections."""
    capture(
        storage.root,
        "channel",
        [
            entity("1", "Маяк и буря", kind="message", author="Анна Маяк"),
            entity(
                "2",
                "Маяк днём",
                kind="message",
                author="Борис Свет",
                created_at="2025-07-01T10:00:00+03:00",
            ),
            entity("3", "Маяк ночью", kind="comment", author="Анна Маяк", created_at=None),
        ],
    )
    capture(
        storage.root,
        "site",
        [
            entity(
                "4",
                "Маяк на сайте",
                kind="page",
                platform=None,
                url="https://www.example.org/4",
                created_at="2024-02-01T00:00:00Z",
            ),
            entity("5", "Остров", kind="page", platform=None, url="https://example.com/5"),
        ],
        collection="work",
    )
    capture(
        storage.root,
        "files",
        [
            file("6", "маяк.pdf", "application/pdf", platform="nextcloud"),
            file("7", "маяк.png", "image/png", platform="nextcloud"),
            file("8", "маяк.docx", platform="nextcloud"),
        ],
        collection="work",
    )
    return storage


# --- fields (FR-SRCH-07) --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ('author:"Анна Маяк"', "13"),
        ("author:анна", "13"),
        ("author:Бор*", "2"),
        ("author:бор", ""),  # a name has no word forms
        ("маяк -author:анна", "24678"),
        ("site:example.org", "4678"),
        ("site:www.example.org", "4"),
        ("site:https://files.example.org/", "678"),
        ("site:ample.org", ""),
        ("site:t.me OR site:example.com", "1235"),
        ("type:message", "12"),
        ("type:pdf", "6"),
        ("type:document", "8"),  # by the name, without a MIME type
        ("type:application/pdf", "6"),
        ("type:image/*", "7"),
        ("type:page маяк", "4"),
        ("TYPE:file -type:pdf", "78"),
        ("type:pdf OR type:image", "67"),
        ("маяк author:анна type:comment", "3"),
    ],
)
def test_fr_srch_07_fields(mixed: Storage, query: str, expected: str) -> None:
    assert "".join(sorted(found(mixed, query))) == "".join(sorted(expected))


@pytest.mark.parametrize(
    "query",
    ["type:nonsense", "type:", "type:/x", "site:", "site:example.org/page", 'site:"a b"',
     "site:example.org?x=1", "author:", 'author:"—"', "-type:pdf"],
)  # fmt: skip
def test_fr_srch_07_a_field_that_means_nothing_is_refused(mixed: Storage, query: str) -> None:
    with pytest.raises(UsageError):
        search(mixed, query)


def test_a_word_with_a_colon_is_not_a_field(storage: Storage) -> None:
    capture(storage.root, "c", [entity("1", "Адрес host:8080, note: site map")])
    assert found(storage, "host:8080") == ["1"]
    assert found(storage, '"note: site"') == ["1"]
    assert found(storage, "site") == ["1"]


def test_a_text_cannot_look_like_a_fact(storage: Storage) -> None:
    """The facts are words of the index too; a text with such a word is not found by a field."""
    fact = tags_of(entity("1", kind="message"))[0]
    capture(storage.root, "c", [entity("1", f"{fact} маяк")])
    assert found(storage, "type:message") == []
    assert found(storage, "type:post") == ["1"]


def test_domains_of_a_site() -> None:
    sites = {
        "https://Блог.Example.org:8080/x": ["xn--90aexm.example.org", "example.org"],
        "http://127.0.0.1/": ["127.0.0.1"],
        "https://[::1]/": ["::1"],
        "mailto:a@example.org": [],
        "not an address": [],
        "https://[broken/": [],
    }
    for url, names in sites.items():
        tags = [one for one in tags_of({"kind": "page", "url": url}) if one.startswith("site")]
        texts = [bytes.fromhex(one.removeprefix("sitex")).decode() for one in tags]
        assert [name for name in texts if name != "org"] == names, url


def test_a_query_of_fields_shows_the_newest_first(mixed: Storage) -> None:
    assert not parse_query("site:t.me").ranked
    assert found(mixed, "site:t.me") == ["1", "2", "3"]  # without a date at the end
    result = search(mixed, "type:pdf")["results"][0]
    assert (result["title"], result["snippet"], result["type"]) == ("маяк.pdf", "маяк.pdf", "pdf")


# --- filters and the order (FR-SRCH-04) -----------------------------------------------------


def test_fr_srch_04_filters(mixed: Storage) -> None:
    assert found(mixed, "маяк", collection="work", sort="oldest")[0] == "4"
    assert set(found(mixed, "маяк", platform="nextcloud")) == set("678")
    assert found(mixed, "маяк", type="pdf") == ["6"]
    assert set(found(mixed, "маяк", author="Анна Маяк")) == set("13")
    assert found(mixed, "маяк", author="Анна") == []  # a filter takes the whole name
    assert found(mixed, "маяк", kind="comment", author="Анна Маяк") == ["3"]
    assert found(mixed, "маяк", platform="vk") == []
    for wrong in (
        {"kind": "poem"},
        {"type": "poem"},
        {"since": "tomorrow"},
        {"until": "2026-02-30"},
        {"sort": "best"},
    ):
        with pytest.raises(UsageError):
            search(mixed, "маяк", **wrong)


def test_fr_srch_04_the_period_is_in_days_of_this_computer(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    set_clock()
    try:
        capture(
            storage.root,
            "c",
            [
                entity("1", "маяк", created_at="2025-12-31T14:59:59Z"),
                entity("2", "маяк", created_at="2025-12-31T15:00:00Z"),
                entity("3", "маяк", created_at="2026-01-01T23:59:59+09:00"),
                entity("4", "маяк", created_at="2026-01-02T00:00:00+09:00"),
                entity("5", "маяк", created_at="someday"),
                entity("6", "маяк", created_at="0001-01-01T00:00:00+14:00"),
            ],
        )
        day = {"since": "2026-01-01", "until": "2026-01-01"}
        assert found(storage, "маяк", sort="oldest", **day) == ["2", "3"]
        assert set(found(storage, "маяк", until="2025-12-31")) >= {"1"}
        assert found(storage, "маяк", since="2026-01-02", until="9999-12-31") == ["4"]
        years = counts(search(storage, "маяк", facets=True), "year")
        assert years["2025"] == 1 and years["2026"] == 3
    finally:
        monkeypatch.undo()
        time.tzset()


def test_the_order_of_the_results(mixed: Storage) -> None:
    capture(mixed.root, "more", [entity("9", "Остров", title="Маяк", created_at="2020-01-01")])
    assert found(mixed, "маяк")[0] in "9678"  # a title weighs more
    assert found(mixed, "маяк", sort="newest")[-1] == "3"
    assert found(mixed, "маяк", sort="oldest")[:3] == ["9", "4", "2"]
    assert found(mixed, "маяк", sort="oldest")[-1] == "3"


# --- facets (FR-SRCH-04) --------------------------------------------------------------------


def test_fr_srch_04_facets(mixed: Storage) -> None:
    document = search(mixed, "маяк", facets=True)
    assert document["total"] == 7
    assert counts(document, "collection") == {"work": 4, "default": 3}
    assert counts(document, "project") == {"default/channel": 3, "work/files": 3, "work/site": 1}
    assert counts(document, "kind") == {"file": 3, "message": 2, "comment": 1, "page": 1}
    assert counts(document, "platform") == {"nextcloud": 3, "telegram": 3}
    assert counts(document, "type") == {"document": 1, "image": 1, "pdf": 1}
    assert counts(document, "author") == {"Анна Маяк": 2, "Борис Свет": 1}
    assert list(counts(document, "year")) == ["2026", "2025", "2024"]
    assert "facets" not in search(mixed, "маяк")


def test_fr_srch_04_a_facet_says_what_another_value_would_find(mixed: Storage) -> None:
    document = search(mixed, "маяк", kind="message", facets=True)
    assert document["total"] == 2
    assert counts(document, "kind") == {"file": 3, "message": 2, "comment": 1, "page": 1}
    assert counts(document, "project") == {"default/channel": 2}
    for kind, count in counts(document, "kind").items():
        assert search(mixed, "маяк", kind=kind)["total"] == count
    # the project does not narrow the collections, because it is in one of them
    document = search(mixed, "маяк", project="files", kind="file", facets=True)
    assert counts(document, "collection") == {"work": 3}
    assert counts(document, "project") == {"work/files": 3}
    document = search(mixed, "маяк", since="2025-01-01", until="2025-12-31", facets=True)
    assert document["total"] == 1 and len(counts(document, "year")) == 3


def test_a_chosen_value_stays_in_its_facet(mixed: Storage) -> None:
    document = search(mixed, "остров", author="Анна Маяк", kind="folder", facets=True)
    assert document["total"] == 0
    assert counts(document, "author") == {"Анна Маяк": 0}
    assert counts(document, "kind") == {"folder": 0}


def test_a_long_facet_is_cut(storage: Storage, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_module, "FACET_VALUES", 3)
    capture(storage.root, "c", [entity(str(n), "маяк", author=f"Автор {n % 8}") for n in range(20)])
    facet = search(storage, "маяк", facets=True)["facets"]["author"]
    assert facet["total"] == 8
    assert [one["value"] for one in facet["values"]] == ["Автор 0", "Автор 1", "Автор 2"]
    facet = search(storage, "маяк", author="Автор 7", facets=True)["facets"]["author"]
    assert facet["values"][-1] == {"value": "Автор 7", "count": 2} and facet["total"] == 8


def test_versions_of_an_entity_are_one_result(storage: Storage) -> None:
    """An edited post is one result and counts once, as its latest version that matches."""
    old = capture(storage.root, "c", [entity("1", "Маяк", author="Анна"), entity("2", "Маяк")])
    new = capture(
        storage.root,
        "c",
        [entity("1", "Маяк и буря", kind="post", author="Борис"), entity("2", "Маяк")],
        started="2026-02-02T03:04:05Z",
    )
    document = search(storage, "маяк", facets=True)
    assert document["total"] == 2
    assert counts(document, "author") == {"Борис": 1}
    results = {str(one["url"])[-1]: one for one in document["results"]}
    assert results["1"]["snippet"] == "**Маяк** и буря" and results["1"]["captures"] == 2
    assert results["2"]["captures"] == 2
    assert {one["capture_id"] for one in results.values()} == {new.name.split("-", 1)[1]}
    # the version of a capture that is gone goes with it, and the older one counts again
    import shutil

    from maruvan_core.package import delete_tree

    shutil.copytree(old, storage.root / "kept")
    delete_tree(new)
    document = search(storage, "маяк", facets=True)
    assert counts(document, "author") == {"Анна": 1}
    assert {one["capture_id"] for one in document["results"]} == {old.name.split("-", 1)[1]}
    with SearchIndex(storage) as index:
        assert index.db.execute("SELECT count(*) FROM facts").fetchone() == (2,)


# --- an index that is brought up to date by somebody else (FR-SRCH-06) ------------------------


def test_find_without_a_sync_says_what_is_missing(mixed: Storage) -> None:
    first = find(mixed, "маяк", sync=False, facets=True)
    assert (first.matches.total, first.stats.pending) == (0, 3)
    seen: list[dict[str, Any]] = []
    assert update(mixed, progress=seen.append).added == 3
    assert [one["done"] for one in seen] == [0, 1, 2] and seen[0]["total"] == 3
    found_ = find(mixed, "маяк", sync=False)
    assert (found_.matches.total, found_.stats.pending) == (7, 0)


def test_update_stops_between_entities(storage: Storage, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_module, "STOP_EVERY", 5)
    capture(storage.root, "a", [entity("1", "маяк")])
    capture(storage.root, "b", [entity(str(n), "маяк") for n in range(50)])
    asked = []

    def stop() -> bool:
        asked.append(1)
        return len(asked) > 3

    assert update(storage, stop=stop).added <= 1
    assert find(storage, "маяк", sync=False).stats.pending >= 1
    # nothing of the half capture stays, not even the names
    assert update(storage).busy is False
    assert search(storage, "маяк", facets=True)["total"] == 51


def test_a_changed_index_ends_the_pages(mixed: Storage) -> None:
    first = search(mixed, "маяк", limit=2)
    capture(mixed.root, "new", [entity("9", "маяк")])
    update(mixed)
    with pytest.raises(SearchIndexChanged):
        search(mixed, "маяк", limit=2, cursor=first["next_cursor"])


def test_a_capture_that_is_not_indexed_yet_is_busy(storage: Storage) -> None:
    path = capture(storage.root, "c", [entity("1", "маяк")])
    with SearchIndex(storage) as other:
        other.db.execute("BEGIN IMMEDIATE")
        with pytest.raises(SearchIndexBusy):
            matching_entities(storage, path, parse_query("маяк"))
        other.db.execute("ROLLBACK")
    assert matching_entities(storage, path, parse_query("маяк")) == list(entity_ids(path).values())


def test_entity_summary(storage: Storage) -> None:
    path = capture(storage.root, "c", [entity("1", "маяк", kind="message")])
    wanted = {"kind": "message", "url": "https://t.me/example/1"}
    one = entity_ids(path)["1"]
    assert entity_summary(storage, path, one) == wanted  # from the package
    assert entity_summary(storage, path, "ent_none") is None
    update(storage)
    assert entity_summary(storage, path, one) == wanted
    assert entity_summary(storage, path, "ent_none") is None


def twin(storage: Storage, path: Path, entity_id: str) -> str | None:
    found = entity_twin(storage, path, entity_id)
    return found[0] if found is not None else None


def test_fr_view_13_the_same_object_in_another_capture(storage: Storage) -> None:
    first = capture(storage.root, "c", [entity("1", "маяк"), entity("2", "остров")])
    second = capture(storage.root, "c", [entity("1", "маяк и буря", kind="page")])
    third = capture(storage.root, "c", [entity("1", "маяк и буря"), entity("2", "остров")])
    other = capture(storage.root, "d", [entity("1", "маяк")])
    ids = {path: entity_ids(path) for path in (first, second, third, other)}
    assert entity_twin(storage, third, ids[first]["1"]) is None  # not in the index yet
    update(storage)
    for name in ("1", "2"):  # with another text and with the same
        assert twin(storage, third, ids[first][name]) == ids[third][name]
        assert twin(storage, first, ids[third][name]) == ids[first][name]
    # another kind is another object, and so is one of another project
    assert entity_twin(storage, second, ids[first]["1"]) is None
    assert entity_twin(storage, other, ids[first]["1"]) is None
    assert entity_twin(storage, first, "ent_none") is None


# --- the pieces of a text (FR-SRCH-05) --------------------------------------------------------


def test_fr_srch_05_excerpt() -> None:
    query = parse_query("маяк")
    text = "Слово " * 100 + "старый маяк и маяки у моря " + "ещё " * 100
    parts = excerpt(text, query, 60)
    assert [part for part, found in parts if found] == ["маяк", "маяки"]
    assert parts[0] == ("…", False) and parts[-1][0].endswith("…")
    assert len("".join(part for part, _ in parts)) <= 64
    assert excerpt("", query) == [] and excerpt(None, query) == []
    assert excerpt("<b>нет</b>", query) == [("<b>нет</b>", False)]


# --- the command ------------------------------------------------------------------------------


def test_cli_search_filters_and_facets(mixed: Storage) -> None:
    base = ["search", "маяк", "--storage", str(mixed.root)]
    result = runner.invoke(
        app, [*base, "--platform", "telegram", "--since", "2025-01-01", "--until", "2025-12-31",
              "--sort", "newest", "--facets", "--json"],
    )  # fmt: skip
    assert result.exit_code == ExitCode.OK, result.output
    document = json.loads(result.stdout)
    assert document["total"] == 1 and counts(document, "platform") == {"telegram": 1}
    text = runner.invoke(app, [*base, "--facets"]).stdout
    assert "kind: file (3), message (2), comment (1), page (1)" in text
    for wrong in (["--sort", "best"], ["--since", "yesterday"]):
        assert runner.invoke(app, [*base, *wrong]).exit_code == ExitCode.USAGE


def test_filters_are_checked() -> None:
    Filters(kind="page", type="pdf", since="2026-01-01").check()
    with pytest.raises(UsageError, match="unknown file type"):
        Filters(type="page").check()


@pytest.mark.parametrize("zone", ["UTC", "Asia/Yerevan", "America/New_York"])
def test_years_are_those_of_the_clock_here(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, zone: str
) -> None:
    """The first and the last second of a year, the years before 1990 and the ones to come."""
    monkeypatch.setenv("TZ", zone)
    set_clock()
    try:
        moments = [
            datetime(1969, 7, 20, 12),
            datetime(1989, 12, 31, 23, 59, 59),
            datetime(1990, 1, 1),
            datetime(2023, 12, 31, 23, 59, 59),
            datetime(2024, 1, 1),
            datetime(2024, 12, 31, 23, 59, 59),
            datetime(datetime.now().year + 40, 6, 1),
        ]
        entities = [
            entity(str(n), "storm", created_at=moment.astimezone().isoformat())
            for n, moment in enumerate(moments)
        ]
        capture(
            tmp_path / "storage", "clock", [*entities, entity("none", "storm", created_at=None)]
        )
        found = counts(search(Storage(tmp_path / "storage"), "storm", facets=True), "year")
    finally:
        monkeypatch.undo()
        time.tzset()
    assert found == {
        str(moments[-1].year): 1, "2024": 2, "2023": 1, "1990": 1, "1989": 1, "1969": 1,
    }  # fmt: skip


def test_nfr_perf_08_the_measurement_knows_the_index() -> None:
    """``scripts/measure_search.py`` fills the tables of the index by itself."""
    script = Path(__file__).parent.parent / "scripts/measure_search.py"
    done = subprocess.run(
        [sys.executable, str(script), "--documents", "2000"],
        capture_output=True, text=True, timeout=60, env=dict(os.environ), check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.startswith("2000 documents") and "p95" in done.stdout
