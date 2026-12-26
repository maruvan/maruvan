"""What the wiki strategies say of the lists they read, and what the history finds with it
(FR-VER-04, FR-VER-05, ADR-0049)."""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from maruvan_strategies.wiki.base import PageItem, PageResult, WikiCapture
from maruvan_strategies.wiki.confluence import ConfluenceCapture
from maruvan_strategies.wiki.dokuwiki import DokuWikiCapture
from maruvan_strategies.wiki.mediawiki import MediaWikiCapture
from maruvan_strategies.wiki.wikijs import WikiJsCapture
from maruvan_strategies.wiki.xwiki import XWikiCapture
from wikis_fixture import WIKIS, Wiki

CAPTURES: dict[str, type[WikiCapture]] = {
    "wiki.mediawiki.api": MediaWikiCapture,
    "wiki.dokuwiki.api": DokuWikiCapture,
    "wiki.confluence.api": ConfluenceCapture,
    "wiki.xwiki.api": XWikiCapture,
    "wiki.wikijs.graphql": WikiJsCapture,
}

PAGES = {
    "main/home": "Home",
    "main/guide": "Guide",
    "main/old": "Old",
    "talk/home": "Talk",
}
FILES = {
    "main/home/a.png": b"a",
    "main/home/b.png": b"b" * 50,
    "main/guide/c.pdf": b"c",
    "main/old/d.pdf": b"d",
}


@pytest.fixture(params=WIKIS, ids=lambda one: one.__name__)
def wiki(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Wiki]:
    source: Wiki = request.param(tmp_path)
    with source.serve(monkeypatch):
        source.put(PAGES, FILES)
        yield source


def test_fr_ver_05_exactly_what_was_deleted_is_gone(wiki: Wiki) -> None:
    result = wiki.run()
    assert result.exit_code == 0, result.message
    assert wiki.listed == wiki.whole and wiki.lines == {}
    assert wiki.events() == {"new": wiki.there_now()}
    wiki.put(PAGES, FILES)
    wiki.run()
    assert wiki.events() == {}
    pages = {**PAGES, "main/guide": "Guide, another text", "talk/new": "New"}
    files = {**FILES, "main/home/a.png": b"another", "talk/new/e.pdf": b"e"}
    del pages["main/old"], files["main/old/d.pdf"], files["main/home/b.png"]
    wiki.put(pages, files)
    wiki.run()
    gone = {"main/old", "main/old/d.pdf", "main/home/b.png"}
    assert wiki.events() == {
        "new": {"talk/new", "talk/new/e.pdf"},
        "changed": {"main/guide", "main/home/a.png"},
        **({"gone": gone} if wiki.finds else {}),
    }
    assert wiki.there() == wiki.there_now() | (set() if wiki.finds else gone)


def test_fr_ver_05_what_could_not_be_read_is_there(wiki: Wiki) -> None:
    wiki.run()
    wiki.denied = {"main/guide", "main/home/a.png"}
    wiki.run()
    left = {"main/guide", "main/home/a.png"}
    if wiki.attached:  # the attachments of a page are listed with it
        assert wiki.listed == {"page": set(), "file": {"main/guide"}}
    else:
        assert wiki.listed == wiki.whole
    assert wiki.lines == dict.fromkeys(left, "present")
    assert wiki.events() == {} and wiki.there() == wiki.there_now()
    wiki.denied = set()
    wiki.put({name: PAGES[name] for name in PAGES if name != "main/guide"}, FILES)
    if wiki.attached:
        del wiki.files["main/guide/c.pdf"]
    wiki.run()
    assert wiki.events() == ({"gone": set(PAGES | FILES) - wiki.there_now()} if wiki.finds else {})


def test_fr_ver_05_a_list_that_max_pages_cut_proves_nothing(wiki: Wiki) -> None:
    wiki.run()
    pages = {name: PAGES[name] for name in PAGES if name != "main/old"}
    files = {name: FILES[name] for name in FILES if name != "main/old/d.pdf"}
    wiki.put(pages, files)
    result = wiki.run(max_pages=2)
    assert result.exit_code == 3 and wiki.listed == {}
    assert wiki.events() == {} and wiki.there() == set(PAGES | FILES)
    wiki.run(max_pages=3)  # as many as there are
    gone = {"main/old", "main/old/d.pdf"}
    assert wiki.events() == ({"gone": gone} if wiki.finds else {})


def test_fr_ver_05_a_capture_that_stopped_after_its_lists(wiki: Wiki) -> None:
    """The pages were listed and nothing of them was saved: only what the list does not have is
    gone. No list of files was read."""
    wiki.run()
    wiki.put({name: PAGES[name] for name in PAGES if name != "main/old"}, FILES)
    wiki.run(max_bytes=1)
    assert wiki.lines == dict.fromkeys(wiki.pages, "present")
    unread = {"file": set(wiki.pages)} if wiki.attached else {}
    assert wiki.listed == ({"page": set(), **unread} if wiki.finds else {})
    gone = {"main/old"} | ({"main/old/d.pdf"} if wiki.attached else set())
    assert wiki.events() == ({"gone": gone} if wiki.finds else {})


def test_fr_ver_05_a_project_without_files_says_nothing_of_them(wiki: Wiki) -> None:
    wiki.run()
    wiki.put(PAGES, {})
    wiki.run(files=False)
    assert wiki.listed == ({"page": set()} if wiki.finds else {}) and wiki.lines == {}
    assert wiki.events() == {} and wiki.there() == set(PAGES | FILES)


def test_fr_ver_05_a_file_that_was_never_saved_can_be_deleted_too(wiki: Wiki) -> None:
    wiki.run(max_file_bytes=10)
    assert wiki.lines == {"main/home/b.png": "present"}
    assert wiki.there() == wiki.there_now()
    wiki.denied = {"main/home"}  # its page cannot be read, so nobody knows of the file
    wiki.run(max_file_bytes=10)
    assert wiki.events() == {}
    wiki.denied = set()
    wiki.put(PAGES, {name: FILES[name] for name in FILES if name != "main/home/b.png"})
    wiki.run(max_file_bytes=10)
    assert wiki.events() == ({"gone": {"main/home/b.png"}} if wiki.finds else {})


@pytest.mark.parametrize("what", ["pages", "files"])
def test_fr_ver_05_an_answer_that_is_no_list_proves_nothing(wiki: Wiki, what: str) -> None:
    """A proxy, an extension or an error of the wiki may answer HTTP 200 without the list."""
    wiki.run()
    wiki.put({"main/home": "Home"}, {"main/home/a.png": b"a"})
    wiki.odd = {what: wiki.without_list}
    wiki.run()
    kind = what.removesuffix("s")
    if what == "files" and wiki.attached:
        assert wiki.listed == {"page": set(), "file": {"main/home"}}
        gone = set(PAGES | FILES) - {"main/home", "main/home/a.png", "main/home/b.png"}
    elif wiki.attached or not wiki.finds:
        assert wiki.listed == {}
        gone = set()
    else:
        assert wiki.listed == {one: set() for one in ("page", "file") if one != kind}
        lost = {"page": FILES, "file": PAGES}[kind]
        gone = set(lost) - wiki.there_now()
    assert wiki.events().get("gone", set()) == gone


@pytest.mark.parametrize("what", ["pages", "files"])
def test_fr_ver_05_an_item_nobody_understands_makes_the_list_doubtful(
    wiki: Wiki, what: str
) -> None:
    """The list has something that the strategy cannot name, so it may be what is missing."""
    wiki.run()
    wiki.odd = {what: wiki.with_an_odd_item}
    wiki.put(PAGES, FILES)
    wiki.run()
    kind = what.removesuffix("s")
    if what == "files" and wiki.attached:
        assert wiki.listed == {"page": set(), "file": set(PAGES)}
    else:
        assert kind not in wiki.listed
    assert not wiki.events().get("gone")


def test_fr_ver_05_the_spaces_that_the_project_chose(wiki: Wiki) -> None:
    """After a change of the project what is outside of its spaces is not gone."""
    if not wiki.space_option:
        pytest.skip("this engine has no spaces")
    wiki.run()
    wiki.run(**wiki.choice("main"))
    assert wiki.events() == {} and wiki.there() == wiki.there_now()
    wiki.run(**wiki.choice("talk"))
    assert wiki.events() == {}
    wiki.run(**wiki.choice("main"))
    wiki.put({name: PAGES[name] for name in PAGES if name != "main/old"}, FILES)
    wiki.run(**wiki.choice("main"))
    gone = {"main/old"} | ({"main/old/d.pdf"} if wiki.attached else set())
    assert wiki.events() == ({"gone": gone} if wiki.finds else {})
    wiki.put({"main/home": "Home", "main/guide": "Guide"}, FILES)
    wiki.run(**wiki.choice("main", "talk"))
    assert wiki.events() == ({"gone": {"talk/home"}} if wiki.finds else {})


def test_fr_ver_04_a_capture_begun_by_an_earlier_version(
    wiki: Wiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its state does not say whether the lists were read as a whole."""
    wiki.run()
    engine, calls = CAPTURES[wiki.strategy], 0
    real = engine.capture_pages

    async def interrupted(self: WikiCapture, items: list[PageItem]) -> list[PageResult]:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        return await real(self, items)

    wiki.put({name: PAGES[name] for name in PAGES if name != "main/old"}, FILES)
    monkeypatch.setattr(engine, "capture_pages", interrupted)
    with pytest.raises(KeyboardInterrupt):
        wiki.run()
    [partial] = wiki.project_dir.glob("captures/*.partial")
    with sqlite3.connect(partial / ".tmp/wiki.sqlite") as db:
        assert db.execute("DELETE FROM kv WHERE key = 'pages_whole'").rowcount == 1
    result = wiki.run()
    assert result.exit_code == 0 and "page" not in wiki.listed
    assert "main/old" not in wiki.events().get("gone", ())
    monkeypatch.setattr(engine, "capture_pages", real)
    wiki.put(wiki.pages, FILES)
    wiki.run()
    if wiki.finds:
        assert "main/old" in wiki.events()["gone"]


def test_fr_ver_04_an_interrupted_capture_knows_its_lists(
    wiki: Wiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki.run()
    engine = CAPTURES[wiki.strategy]
    real = engine.capture_pages

    async def interrupted(self: WikiCapture, items: list[PageItem]) -> list[PageResult]:
        raise KeyboardInterrupt

    wiki.put({name: PAGES[name] for name in PAGES if name != "main/old"}, FILES)
    monkeypatch.setattr(engine, "capture_pages", interrupted)
    with pytest.raises(KeyboardInterrupt):
        wiki.run()
    monkeypatch.setattr(engine, "capture_pages", real)
    wiki.run()
    assert wiki.listed == wiki.whole
    gone = {"main/old"} | ({"main/old/d.pdf"} if wiki.attached else set())
    assert wiki.events() == ({"gone": gone} if wiki.finds else {})


@pytest.mark.parametrize("seed", range(2))
def test_fr_ver_05_no_false_deletion_in_a_random_wiki(wiki: Wiki, seed: int) -> None:
    """Pages and files come and go, some cannot be read, some captures stop early."""
    chance = random.Random(f"{type(wiki).__name__} {seed}")
    pages, files = dict(PAGES), dict(FILES)
    for step in range(6):
        for name in chance.sample(sorted(pages), 2):
            action = chance.choice(["delete", "edit", "keep"])
            if action == "delete" and len(pages) > 2:
                del pages[name]
                files = {one: files[one] for one in files if not one.startswith(f"{name}/")}
            elif action == "edit":
                pages[name] += f" {step}"
        space = chance.choice(["main", "talk"])
        name = f"{space}/{chance.choice(['new', 'guide', 'old', f'page{step}'])}"
        pages[name] = f"text {step}"
        files[f"{name}/{chance.choice('xyz')}.png"] = b"x" * chance.randint(1, 60)
        for one in chance.sample(sorted(files), min(2, len(files))):
            if chance.random() < 0.5:
                del files[one]
        wiki.put(pages, files)
        wiki.denied = {one for one in sorted(wiki.there_now()) if chance.random() < 0.15}
        options = chance.choice(
            [
                *({}, {}, {"max_pages": 3}, {"max_bytes": 3000}, {"max_file_bytes": 30}),
                *({"files": False}, wiki.choice(space) if wiki.space_option else {}),
            ]
        )
        wiki.run(**options)
        events = wiki.events()
        gone = events.get("gone", set()) | events.get("missing", set())
        assert not gone & wiki.there_now(), (seed, step, options, wiki.denied)
        assert wiki.finds or not gone
    wiki.denied = set()
    wiki.run()
    assert wiki.there() >= wiki.there_now()
    if wiki.finds:
        assert wiki.there() == wiki.there_now()
