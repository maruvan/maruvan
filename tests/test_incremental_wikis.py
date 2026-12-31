"""Incremental captures of wikis (FR-VER-02, FR-VER-08, AC-25, ADR-0049)."""

from __future__ import annotations

import gzip
import json
import random
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from chain_fixture import captures, plain, warnings
from databases import database
from maruvan_core.chain import HELD, whole_entities
from maruvan_core.checked import CHECKED, read_checked
from maruvan_core.compare import compare_captures
from maruvan_core.export import has_entities, iter_entities
from maruvan_core.history import open_history
from maruvan_core.storage import Storage
from maruvan_core.timeline import object_history, project_state
from maruvan_core.trash import CaptureNeeded, trash_capture
from maruvan_strategies.wiki.base import PageItem, PageResult, WikiCapture
from test_listed_wikis import CAPTURES, FILES, PAGES
from wikis_fixture import (
    WIKIS,
    Confluence,
    ConfluenceCloud,
    DokuWiki,
    MediaWiki,
    OldMediaWiki,
    OldXWiki,
    Wiki,
    WikiJs,
    XWiki,
)

EVERYTHING = set(PAGES | FILES)


def start(engine: type[Wiki], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    source: Any = engine(tmp_path)
    with source.serve(monkeypatch):
        source.mode = "incremental"
        source.put(PAGES, FILES)
        yield source


@pytest.fixture(params=WIKIS, ids=lambda one: one.__name__)
def wiki(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:
    yield from start(request.param, tmp_path, monkeypatch)


@pytest.fixture(params=(MediaWiki, DokuWiki, Confluence, XWiki, WikiJs), ids=lambda o: o.__name__)
def engine(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:
    """One of every strategy."""
    yield from start(request.param, tmp_path, monkeypatch)


@pytest.fixture
def one(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:
    yield from start(request.param, tmp_path, monkeypatch)


def only(*engines: type[Wiki]) -> pytest.MarkDecorator:
    return pytest.mark.parametrize("one", engines, indirect=True, ids=lambda one: one.__name__)


def saved(wiki: Wiki) -> set[str]:
    """The pages and files that the last capture has itself."""
    return {wiki.names[entity["kind"], entity["native_id"]] for entity in own(wiki)}


def own(wiki: Wiki) -> list[dict[str, Any]]:
    return list(iter_entities(wiki.capture_dir)) if has_entities(wiki.capture_dir) else []


def parent_in_history(wiki: Wiki, name: str) -> str | None:
    """What the history of the project says a file belongs to."""
    with open_history(wiki.storage, wiki.project_dir)[0] as history:
        row = history.db.execute(
            "SELECT p.native_id FROM objects o JOIN objects p ON p.id = o.parent "
            "WHERE o.kind = 'file' AND o.native_id = ?",
            (wiki.file_id(name),),
        ).fetchone()
    return None if row is None else str(row[0])


def same(wiki: Wiki) -> dict[str, str]:
    """What did not change by the last capture, and the capture that has it."""
    path = wiki.capture_dir / "data" / CHECKED
    return {
        wiki.names[line.kind, line.native_id]: line.capture
        for line in (read_checked(path) if path.exists() else ())
        if line.capture is not None
    }


def shown(capture: Path) -> dict[tuple[str, str], Any]:
    """Everything that a capture shows of the wiki, with the bytes of the files."""
    entities = list(whole_entities(capture))
    names = {entity["id"]: entity["native_id"] for entity in entities}
    assert len(names) == len(entities)
    left = ("id", "project_id", "raw_ref", "first_seen_capture_id", "last_seen_capture_id", HELD)
    found = {}
    for entity in entities:
        about = {name: value for name, value in entity.items() if name not in left}
        if entity["kind"] == "file":
            folder = Path((entity.get(HELD) or {"folder": capture})["folder"])
            about["file"] = {**entity["file"], "path": None}
            about["content"] = (folder / entity["file"]["path"]).read_bytes()
        # no versions: a wiki makes its pages again, or has the same file with another date.
        # A file that an earlier capture has too is not in WARC once more (FR-STO-07)
        no_version = ("touched", "validators", "payload_policy")
        about["extra"] = {k: v for k, v in entity["extra"].items() if k not in no_version}
        about["parent_id"] = names[entity["parent_id"]] if entity["parent_id"] else None
        found[entity["kind"], entity["native_id"]] = about
    return found


def revisions(capture: Path) -> dict[str, list[str]]:
    """The texts of all versions of the pages that a capture has itself."""
    found: dict[str, list[str]] = {}
    with gzip.open(capture / "data/wiki/revisions.jsonl.gz", "rt", encoding="utf-8") as lines:
        for line in lines:
            row = json.loads(line)
            found.setdefault(row["page"], []).append(row["content"])
    return found


def asked(wiki: Wiki) -> list[str]:
    """The addresses that were asked for since the last call."""
    found = [f"{path} {body.decode()}" for _, path, body in wiki.log]
    wiki.log.clear()
    return found


# --- AC-25 --------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(3))
def test_ac_25_a_chain_is_the_same_as_full_captures(wiki: Any, seed: int) -> None:
    chance = random.Random(f"{type(wiki).__name__} {seed}")
    chain, full = wiki.storage, wiki.storage.parent / "full"
    pages, files = dict(PAGES), dict(FILES)
    have: dict[str, Any] = {}

    def version(name: str) -> Any:
        # DokuWiki has no list with dates: a file that it sends again is known by its content
        by_content = isinstance(wiki, DokuWiki) and name in wiki.files
        return wiki.files[name] if by_content else wiki.since(name)

    for turn in range(5):
        wiki.put(pages, files)
        results = {}
        for storage, mode in ((full, "full"), (chain, "incremental")):
            wiki.storage, wiki.mode = storage, mode
            results[storage] = wiki.run()
            assert results[storage].exit_code == 0, results[storage].message
            if storage == full:
                everything, events = shown(wiki.capture_dir), wiki.events()
        assert wiki.manifest["mode"] == ("incremental" if turn else "full")
        assert shown(wiki.capture_dir) == everything and wiki.events() == events
        assert results[chain].changes == results[full].changes
        # a page is saved when it was edited, a file when it was uploaded again
        fresh = {name for name in wiki.there_now() if have.get(name) != version(name)}
        assert saved(wiki) == fresh and set(same(wiki)) == wiki.there_now() - fresh
        have |= {name: version(name) for name in wiki.there_now()}
        for page, texts in revisions(wiki.capture_dir).items():  # each with all its history
            assert texts == [text for _, text in wiki.trail[wiki.names["page", page]]]

        for name in chance.sample(sorted(pages), len(pages)):
            if chance.random() < 0.25:
                pages[name] += f" {turn}"
            elif chance.random() < 0.15 and len(pages) > 2:
                del pages[name]
                files = {of: files[of] for of in files if not of.startswith(f"{name}/")}
        for name in sorted(files):
            if chance.random() < 0.3:
                files[name] = bytes(reversed(files[name])) + chance.choice([b"", b"!"])
            elif chance.random() < 0.2:
                del files[name]
        new = f"{chance.choice(['main', 'talk'])}/{chance.choice(['new', 'old', 'guide'])}"
        pages.setdefault(new, f"Made {turn}")
        files.setdefault(f"{chance.choice(sorted(pages))}/{chance.choice('xy')}.png", b"x" * 9)

    projects = [
        (Storage(root), root / wiki.project_dir.relative_to(chain)) for root in (full, chain)
    ]
    ours, theirs = (captures(folder) for _, folder in projects)
    for n, pair in enumerate(zip(ours, theirs, strict=True)):
        states = [
            project_state(*project, at=str(folder), state=state, limit=1000)
            for project, folder in zip(projects, pair, strict=True)
            for state in (None, "gone")
        ]
        assert plain(states[:2]) == plain(states[2:]) and not states[2]["errors"]
        for before in range(n):
            differences = [
                compare_captures(*project, [str(made[before]), str(made[n])], limit=1000)
                for project, made in zip(projects, (ours, theirs), strict=True)
            ]
            assert plain(differences[0]) == plain(differences[1])
    for kind, native_id in wiki.names:
        lives = [object_history(*project, native_id, kind=kind) for project in projects]
        assert plain(lives[0]) == plain(lives[1])


# --- what is asked for and what is saved --------------------------------------------------


def test_fr_ver_02_nothing_changed(wiki: Any) -> None:
    wiki.run()
    first = wiki.capture_id
    everything, whole = shown(wiki.capture_dir), len(asked(wiki))
    wiki.put(PAGES, FILES)
    result = wiki.run()
    assert result.exit_code == 0 and wiki.manifest["status"] == "complete"
    assert same(wiki) == dict.fromkeys(EVERYTHING, first) and saved(wiki) == set()
    assert shown(wiki.capture_dir) == everything and wiki.events() == {}
    assert wiki.manifest["parent_capture_id"] == first
    assert wiki.manifest["stats"]["unchanged"] == {"page": len(PAGES), "file": len(FILES)}
    assert wiki.listed == wiki.whole and not list(wiki.capture_dir.glob("data/files/**/*.*"))
    requests = asked(wiki)
    assert len(requests) < whole
    if not isinstance(wiki, DokuWiki):  # its lists do not tell the versions of files
        assert not [one for one in requests if ".png" in one or ".pdf" in one]


def test_fr_ver_02_an_edited_page_is_saved_with_its_history(wiki: Any) -> None:
    wiki.put({**PAGES, "main/home": "Home, second"}, FILES)
    wiki.run()
    wiki.put({**PAGES, "main/home": "Home, third"}, FILES)
    first = wiki.capture_id
    wiki.run()
    assert saved(wiki) == {"main/home"}
    texts = revisions(wiki.capture_dir)
    assert texts == {wiki.page_id("main/home"): ["Home", "Home, second", "Home, third"]}
    assert same(wiki) == dict.fromkeys(EVERYTHING - {"main/home"}, first)
    assert wiki.events() == {"changed": {"main/home"}}


def test_fr_ver_02_a_text_that_was_changed_back(wiki: Any) -> None:
    """The text is that of the earlier capture, but the page has two versions more."""
    wiki.run()
    wiki.put({**PAGES, "main/home": "Another"}, FILES)
    wiki.put(PAGES, FILES)
    wiki.run()
    assert saved(wiki) == {"main/home"}
    assert revisions(wiki.capture_dir)[wiki.page_id("main/home")] == ["Home", "Another", "Home"]


def test_fr_ver_02_a_page_that_comes_back_is_not_saved_twice(wiki: Any) -> None:
    wiki.run()
    first, trail = wiki.capture_id, dict(wiki.trail)
    wiki.put({name: PAGES[name] for name in PAGES if name != "main/old"}, FILES)
    if wiki.attached:
        del wiki.files["main/old/d.pdf"]
    wiki.run()
    assert "main/old" in wiki.events()["gone"]
    wiki.trail |= trail  # an administrator restored it
    wiki.put(PAGES, FILES)
    wiki.run()
    assert "main/old" in wiki.events()["returned"]
    assert same(wiki)["main/old"] == first and saved(wiki) == set()


def test_fr_ver_02_a_new_file_of_a_page_that_did_not_change(wiki: Any) -> None:
    """The capture has the file and not its page: it is shown on the page all the same."""
    wiki.run()
    first = wiki.capture_dir
    files = {**FILES, "main/home/new.png": b"new"}
    wiki.put(PAGES, files)
    wiki.run()
    assert saved(wiki) == {"main/home/new.png"} and wiki.events() == {"new": {"main/home/new.png"}}
    [file] = iter_entities(wiki.capture_dir)
    pages = {one["native_id"]: one["id"] for one in iter_entities(first) if one["kind"] == "page"}
    shown_file = next(one for one in whole_entities(wiki.capture_dir) if one["id"] == file["id"])
    if wiki.attached:
        page = wiki.page_id("main/home")
        assert file["parent_id"] not in (None, pages[page])
        assert shown_file["parent_id"] == pages[page]
        assert parent_in_history(wiki, "main/home/new.png") == page
        # also when the capture with the page is not there any more
        shutil.move(first, wiki.storage.parent / "away")
        entities = {one["id"]: one for one in whole_entities(wiki.capture_dir)}
        assert entities[entities[file["id"]]["parent_id"]]["native_id"] == page
    else:
        assert file["parent_id"] is None and shown_file["parent_id"] is None


def test_fr_ver_02_the_line_says_what_the_object_is(engine: Any) -> None:
    """Without the earlier capture the lines are all that is known of what did not change."""
    engine.run()
    before = shown(engine.capture_dir)
    first = engine.capture_dir
    engine.run()
    shutil.move(first, engine.storage.parent / "away")
    entities = {(one["kind"], one["native_id"]): one for one in whole_entities(engine.capture_dir)}
    assert set(entities) == set(before)
    for key, entity in entities.items():
        for name in ("title", "url", "created_at", "edited_at"):
            assert entity[name] == before[key].get(name), (key, name)
        if entity["kind"] == "file":
            assert entity["extra"] == {"listed_size": before[key]["file"]["size"]}


def test_fr_ver_02_three_captures_name_the_one_with_the_content(engine: Any) -> None:
    engine.run()
    first = engine.capture_id
    engine.put({**PAGES, "main/guide": "Guide 2"}, FILES)
    engine.run()
    second = engine.capture_id
    engine.put({**PAGES, "main/guide": "Guide 2", "talk/home": "Talk 2"}, FILES)
    engine.run()
    assert saved(engine) == {"talk/home"} and same(engine)["main/guide"] == second
    assert {holder for name, holder in same(engine).items() if name != "main/guide"} == {first}


# --- options ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "options", [{"history": False}, {"max_revisions": 2}], ids=["history", "max_revisions"]
)
def test_fr_ver_02_other_options_save_other_pages(engine: Any, options: dict[str, Any]) -> None:
    """The pages of the earlier capture have not what this project wants; its files are files."""
    engine.put({**PAGES, "main/home": "Home 2"}, FILES)
    engine.put({**PAGES, "main/home": "Home 3"}, FILES)
    engine.run()
    engine.run(**options)
    assert saved(engine) == set(PAGES) and set(same(engine)) == set(FILES)
    saved_texts = revisions(engine.capture_dir)[engine.page_id("main/home")]
    assert saved_texts == ["Home", "Home 2", "Home 3"][-options.get("max_revisions", 1) :]
    engine.run(**options)
    assert saved(engine) == set() and set(same(engine)) == EVERYTHING


def test_fr_ver_02_only_the_current_versions(wiki: Any) -> None:
    wiki.options = {**wiki.options, "history": False}
    wiki.run()
    pages = {**PAGES, "main/home": "Home 2"}
    wiki.put(pages, FILES)
    wiki.run()
    assert saved(wiki) == {"main/home"} and set(same(wiki)) == EVERYTHING - {"main/home"}


@pytest.mark.parametrize("change", [{"files": False}, {"payload_threshold": 5}])
def test_fr_ver_02_options_that_change_no_page(engine: Any, change: dict[str, Any]) -> None:
    engine.run()
    engine.run(**change)
    # the media of a page of DokuWiki are found in its text only when files are wanted
    pages = set(PAGES) if isinstance(engine, DokuWiki) and "files" in change else set()
    assert saved(engine) == pages
    assert set(same(engine)) == (EVERYTHING if "files" not in change else set(PAGES)) - pages


def test_fr_ver_02_max_pages_counts_what_did_not_change(engine: Any) -> None:
    engine.run()
    result = engine.run(max_pages=2)
    assert result.exit_code == 3 and "2 pages saved" in str(result.message)
    assert len([name for name in same(engine) if name in PAGES]) == 2 and not saved(engine)
    assert engine.events() == {}
    engine.run()
    assert set(same(engine)) == EVERYTHING


@pytest.mark.parametrize("dated", [True, False])
def test_fr_ver_02_files_that_are_only_in_the_warc(engine: Any, dated: bool) -> None:
    engine.options = {**engine.options, "payload_policy": "warc-only"}
    if not dated:
        engine.fake.saved = engine.fake.updated = {}
    engine.run()
    first = engine.capture_id
    engine.run()
    assert same(engine) == dict.fromkeys(EVERYTHING, first)
    engine.put(PAGES, {**FILES, "main/home/a.png": b"z"})
    if not dated:
        engine.fake.saved = engine.fake.updated = {}
    engine.run()
    assert saved(engine) == {"main/home/a.png"}


# --- what each engine tells ---------------------------------------------------------------


@only(MediaWiki, OldMediaWiki)
def test_fr_ver_02_mediawiki_is_asked_about_many_pages_at_once(one: Any) -> None:
    pages = {f"main/page{number}": f"Text {number}" for number in range(120)}
    one.put(pages, {})
    one.run()
    asked(one)
    pages["main/page7"] = "Edited"
    one.put(pages, {})
    one.run()
    requests = [path for path in asked(one) if "pageids=" in path]
    assert len([path for path in requests if "prop=info&" in path]) == 3
    assert len(requests) == 4 and "revisions" in requests[-1]
    assert saved(one) == {"main/page7"}


@only(MediaWiki)
def test_fr_ver_02_mediawiki_without_the_answer_about_versions(one: Any) -> None:
    """The pages are read again then, and are not saved twice."""
    one.run()
    everything = shown(one.capture_dir)
    fake = one.fake

    def broken(method: str, path: str, query: dict[str, str], body: bytes) -> Any:
        if query.get("prop") == "info":
            return 500, {}, b""
        return fake(method, path, query, body)

    broken.base = fake.base  # type: ignore[attr-defined]
    one.fake = broken
    told = warnings(one)
    assert one.run().exit_code == 0
    assert [text for text in told if "it is not known which pages did not change" in text]
    assert saved(one) == set() and shown(one.capture_dir) == everything


@only(MediaWiki)
def test_fr_ver_02_an_edit_while_the_revisions_are_read(one: Any) -> None:
    """The answer names a revision that the capture does not have: the next one reads it."""
    fake = one.fake

    def racing(method: str, path: str, query: dict[str, str], body: bytes) -> Any:
        status, headers, answer = fake(method, path, query, body)
        if "revisions" in query.get("prop", "") and query["pageids"] == one.page_id("main/home"):
            data = json.loads(answer)
            data["query"]["pages"][0]["lastrevid"] = one.number("main/home 2")
            answer = json.dumps(data).encode()
        return status, headers, answer

    racing.base = fake.base  # type: ignore[attr-defined]
    one.fake = racing
    one.run()
    one.fake = fake
    one.put({**PAGES, "main/home": "Edited"}, FILES)
    one.run()
    assert saved(one) == {"main/home"}


@only(Confluence, ConfluenceCloud, WikiJs)
def test_fr_ver_02_a_new_comment_is_a_change_of_its_page(one: Any) -> None:
    """It makes no version of the page, and only the page has it."""
    one.run()
    key = "main/home" if isinstance(one, WikiJs) else one.page_id("main/home")
    one.fake.comments = {key: ["Well done"]}
    one.run()
    assert saved(one) == {"main/home"}
    [page] = iter_entities(one.capture_dir)
    assert "Well done" in json.dumps(page["extra"]["comments"])
    one.run(comments=False)
    assert saved(one) == {"main/home"}  # the others have none


@only(XWiki, OldXWiki)
def test_fr_ver_02_objects_of_xwiki(one: Any) -> None:
    """A page without a text of its own: its texts are in its objects."""
    page = one.page_id("main/home")
    one.put({**PAGES, "main/home": ""}, FILES)
    one.fake.objects = {page: {"title": "News", "content": "First"}}
    one.run()
    one.run()
    assert saved(one) == set()
    one.fake.objects[page]["content"] = "Second"
    one.run()
    assert saved(one) == {"main/home"}
    [entity] = iter_entities(one.capture_dir)
    assert entity["text"] == "News\n\nSecond"
    one.run(objects=False)
    assert saved(one) == set(PAGES)


@only(XWiki)
def test_fr_ver_02_known_pages_that_the_list_of_xwiki_left_out(one: Any) -> None:
    """They are asked about one by one; what opens and did not change is not saved again."""
    one.run()
    first = one.capture_id
    fake, left_out = one.fake, one.page_id("main/guide")

    def shorter(method: str, path: str, query: dict[str, str], body: bytes) -> Any:
        status, headers, answer = fake(method, path, query, body)
        if path.endswith("/wikis/xwiki/pages"):
            rows = json.loads(answer)["pageSummaries"]
            left = [row for row in rows if row["id"] != left_out]
            answer = json.dumps({"pageSummaries": left}).encode()
        return status, headers, answer

    shorter.base = fake.base  # type: ignore[attr-defined]
    one.fake = shorter
    one.run()
    assert same(one) == dict.fromkeys(EVERYTHING, first) and one.events() == {}


@only(WikiJs)
def test_fr_ver_02_what_a_guest_of_wikijs_may_read(one: Any) -> None:
    """The list of the pages is the same when the rights change."""
    one.run()
    asked(one)
    one.run()
    # the first page tells the rights, the others are not opened
    assert len([path for path in asked(one) if path.startswith("/s/en/")]) == 1
    one.fake.history = False
    one.run()
    assert saved(one) == set(PAGES)
    one.run()
    assert saved(one) == set()
    one.fake.source = False
    one.run()
    assert saved(one) == set(PAGES)
    assert {page["extra"]["source"] for page in iter_entities(one.capture_dir)} == {"rendered"}
    one.run()
    assert saved(one) == set()
    one.fake.source = one.fake.history = True
    one.run()
    assert saved(one) == set(PAGES)


@only(WikiJs)
def test_fr_ver_02_the_details_of_a_page_of_wikijs(one: Any) -> None:
    one.run()
    one.fake.pages[one.number("main/home")]["title"] = "New title"
    one.run()
    assert saved(one) == {"main/home"}


@only(DokuWiki)
def test_fr_ver_02_dokuwiki_before_2022_does_not_tell_the_time(one: Any) -> None:
    one.fake.tells_time = False
    one.put({**PAGES, "main/home": "Another"}, FILES)
    one.run()
    one.run()
    assert saved(one) == set()
    one.put(PAGES, FILES)
    one.run()
    assert saved(one) == {"main/home"}
    # with a limit the number of versions says nothing
    one.options = {"max_revisions": 2}
    one.run()
    one.run()
    assert saved(one) == set()
    one.put({**PAGES, "main/home": "Another"}, FILES)
    one.put(PAGES, FILES)
    one.run()
    assert saved(one) == {"main/home"}


@only(DokuWiki)
def test_fr_ver_02_dokuwiki_reads_a_page_with_a_missing_version_again(one: Any) -> None:
    one.put({**PAGES, "main/home": "Home 2"}, FILES)
    fake = one.fake

    def failing(method: str, path: str, query: dict[str, str], body: bytes) -> Any:
        if "rev" in query:
            return 500, {}, b""
        return fake(method, path, query, body)

    failing.base = fake.base  # type: ignore[attr-defined]
    one.fake = failing
    one.run()
    [home] = [entity for entity in own(one) if entity["native_id"] == "main:home"]
    assert home["extra"]["history"] == "truncated" and home["created_at"] is None
    one.fake = fake
    one.run()
    assert saved(one) == {"main/home"}
    assert revisions(one.capture_dir) == {"main:home": ["Home", "Home 2"]}
    one.run()
    assert saved(one) == set()


@only(DokuWiki)
def test_fr_ver_02_media_in_the_text_of_an_unchanged_page(one: Any) -> None:
    """The text is not read again, but the wiki is asked for the files that it names."""
    pages = {**PAGES, "main/home": "{{main:home:a.png}} {{main:home:lost.png}}"}
    one.put(pages, FILES)
    one.names["file", "main:home:lost.png"] = "main/home/lost.png"
    one.run()
    assert one.lines == {"main/home/lost.png": "gone"}
    one.put(pages, {**FILES, "main/home/lost.png": b"found"})
    one.run()
    assert saved(one) == {"main/home/lost.png"}
    [file] = iter_entities(one.capture_dir)
    page = next(e for e in whole_entities(one.capture_dir) if e["native_id"] == "main:home")
    shown_file = next(e for e in whole_entities(one.capture_dir) if e["id"] == file["id"])
    assert shown_file["parent_id"] == page["id"]


# --- files whose list has no dates --------------------------------------------------------


def statuses(wiki: Wiki, name: str) -> list[int | None]:
    """How the wiki answered about a file in the last capture."""
    found = []
    for path in sorted((wiki.capture_dir / "data").glob("**/*.warc.gz")):
        with gzip.open(path, "rb") as warc:
            data = warc.read()
        for record in data.split(b"WARC/1."):
            if name.encode() + b"\r\n" not in record.partition(b"\r\n\r\n")[0] + b"\r\n":
                continue  # the address of a record is a line of its head
            if b"WARC-Type: response" in record:
                found.append(int(record.split(b"HTTP/1.1 ", 1)[1][:3]))
            elif b"WARC-Type: metadata" in record:
                assert b"payload-stored-in: cap_" in record or b"payload-stored-at" in record
                found.append(None)
    return found


@only(DokuWiki)
def test_fr_ver_02_dokuwiki_is_asked_for_a_newer_file(one: Any) -> None:
    one.run()
    first, media = one.capture_id, "main:home:a.png"
    assert statuses(one, media) == [200]
    one.run()
    assert statuses(one, media) == [304] and same(one)["main/home/a.png"] == first
    one.put(PAGES, {**FILES, "main/home/a.png": b"z"})
    one.run()
    assert statuses(one, media) == [200] and saved(one) == {"main/home/a.png"}
    [file] = iter_entities(one.capture_dir)
    assert set(file["extra"]["validators"]) == {"If-None-Match", "If-Modified-Since"}


@only(DokuWiki)
def test_fr_ver_02_the_same_file_with_another_date(one: Any) -> None:
    """It was copied to another server: it is sent once more, and then asked for by the new date."""
    one.run()
    first, media = one.capture_id, "main:home:a.png"
    one.fake.saved = {name: when + 3600 for name, when in one.fake.saved.items()}
    one.run()
    assert statuses(one, media) == [None] and same(one)["main/home/a.png"] == first
    for _ in range(2):
        one.run()
        assert statuses(one, media) == [304] and saved(one) == set()
    assert same(one)["main/home/a.png"] == first


@only(DokuWiki, WikiJs)
def test_fr_ver_02_a_file_that_is_sent_again_is_not_saved_twice(one: Any) -> None:
    """Neither the list nor the answer tells the version."""

    def without_dates() -> None:
        one.fake.saved = one.fake.updated = {}

    without_dates()
    one.run()
    everything = shown(one.capture_dir)
    one.run()
    assert saved(one) == set() and shown(one.capture_dir) == everything
    name = "main:home:a.png" if isinstance(one, DokuWiki) else "/main/home/a.png"
    assert statuses(one, name)[-1] is None
    assert not list((one.capture_dir / "data").glob("files/**/*.*"))
    one.put(PAGES, {**FILES, "main/home/a.png": b"z"})
    without_dates()
    one.run()
    assert saved(one) == {"main/home/a.png"}


# --- runs that do not go smoothly ---------------------------------------------------------


def test_fr_ver_02_what_cannot_be_read_now_is_there(wiki: Any) -> None:
    wiki.run()
    wiki.denied = {"main/guide", "main/home/a.png"}
    wiki.put({**PAGES, "main/guide": "Guide 2"}, {**FILES, "main/home/a.png": b"another"})
    wiki.run()
    assert wiki.events() == {} and not saved(wiki)
    assert {name for name, state in wiki.lines.items() if state == "present"} == wiki.denied
    wiki.denied = set()
    wiki.run()
    assert saved(wiki) == {"main/guide", "main/home/a.png"}
    assert wiki.events() == {"changed": {"main/guide", "main/home/a.png"}}


def interrupt(
    wiki: Wiki, monkeypatch: pytest.MonkeyPatch, method: str = "capture_pages", at: int = 2
) -> None:
    """The next run ends as by Ctrl+C at a call of the engine."""
    engine, calls = CAPTURES[wiki.strategy], 0
    real = getattr(engine, method)

    async def interrupted(self: WikiCapture, items: list[PageItem]) -> list[PageResult]:
        nonlocal calls
        calls += 1
        if calls == at:
            raise KeyboardInterrupt
        answer: list[PageResult] = await real(self, items)
        return answer

    with monkeypatch.context() as patched:
        patched.setattr(engine, method, interrupted)
        with pytest.raises(KeyboardInterrupt):
            wiki.run()


def test_an_interrupted_incremental_capture_goes_on(
    engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine.run()
    first = engine.capture_dir
    held = engine.capture_id
    pages = {**PAGES, "main/home": "Home 2", "talk/home": "Talk 2"}
    engine.put(pages, FILES)
    interrupt(engine, monkeypatch)
    [partial] = engine.project_dir.glob("captures/*.partial")
    with pytest.raises(CaptureNeeded):  # it goes on from the first
        trash_capture(Storage(engine.storage), first)
    engine.mode = None  # it goes on as it was begun
    assert engine.run().exit_code == 0
    assert engine.capture_dir.name == partial.name.removesuffix(".partial")
    assert engine.manifest["mode"] == "incremental"
    assert saved(engine) == {"main/home", "talk/home"}
    assert same(engine) == dict.fromkeys(EVERYTHING - {"main/home", "talk/home"}, held)
    assert engine.events() == {"changed": {"main/home", "talk/home"}}


def test_an_incremental_capture_begun_by_an_earlier_version(
    engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its state has no table of what did not change. The capture is a full one: that version
    made no others."""
    engine.mode = None
    interrupt(engine, monkeypatch)
    [partial] = engine.project_dir.glob("captures/*.partial")
    with database(partial / ".tmp/wiki.sqlite") as db:
        db.execute("DROP TABLE same")
    assert engine.run().exit_code == 0
    assert saved(engine) == EVERYTHING and engine.manifest["mode"] == "full"


def test_a_damaged_earlier_capture_is_named_and_not_needed(engine: Any) -> None:
    engine.run()
    entities = engine.capture_dir / "data/normalized/entities.jsonl.gz"
    entities.chmod(0o644)
    whole = entities.read_bytes()
    entities.write_bytes(whole[: len(whole) // 2])
    told = warnings(engine)
    engine.run()
    assert [text for text in told if "cannot be read" in text]
    assert saved(engine) | set(same(engine)) == EVERYTHING and saved(engine)


def test_pages_without_their_revisions_are_saved_again(engine: Any) -> None:
    """The texts of the old versions are only there."""
    engine.run()
    revisions = engine.capture_dir / "data/wiki/revisions.jsonl.gz"
    revisions.chmod(0o644)  # Windows does not delete a read-only file
    revisions.unlink()
    engine.run()
    assert saved(engine) == set(PAGES) and set(same(engine)) == set(FILES)
