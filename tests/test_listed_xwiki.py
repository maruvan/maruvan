"""XWiki proves nothing with its lists, so ``wiki.xwiki.api`` asks about every page that earlier
captures had and its list does not name (FR-VER-04, FR-VER-05, ADR-0049). What all engines have in
common is in ``test_listed_wikis.py``."""

from __future__ import annotations

import json
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from maruvan_core import previous
from maruvan_core.exitcodes import ExitCode
from maruvan_core.history import HistoryUnavailable
from maruvan_strategies.wiki.xwiki import XWikiCapture
from maruvan_strategies.wiki.xwiki_absent import (
    PageName,
    file_of,
    is_among,
    knows_nested_spaces,
    page_name,
)
from wiki_servers import SECRET, Reply, html_reply, json_reply
from wikis_fixture import OldXWiki, XWiki, json_of

PAGES = {"main/home": "Home", "main/old": "Old", "talk/home": "Talk"}
FILES = {"main/home/a.png": b"a", "main/old/d.pdf": b"d"}
OLD = {"main/old", "main/old/d.pdf"}
LONG_RUN = 6_000
"""Closed pages in a row that the capture takes for the end of the list (``test_xwiki_list.py``)."""


@pytest.fixture
def wiki(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[XWiki]:
    """A wiki with ``PAGES`` and ``FILES`` that was captured once."""
    source = XWiki(tmp_path)
    with source.serve(monkeypatch):
        source.put(PAGES, FILES)
        result = source.run()
        assert result.exit_code == 0 and source.lines == {} and source.areas == []
        assert source.there() == source.there_now()
        source.log.clear()
        yield source


def drop_old(wiki: XWiki) -> None:
    wiki.put({"main/home": "Home", "talk/home": "Talk"}, {"main/home/a.png": b"a"})


def drop_talk(wiki: XWiki) -> None:
    """Without the page that has no attachments."""
    wiki.put({"main/home": "Home", "main/old": "Old"}, FILES)


def is_part(wiki: XWiki) -> bool:
    """Whether the capture says that some known pages or attachments have no answer."""
    return {area["by"] for area in wiki.areas} == {"part"}


def questions(wiki: XWiki) -> list[str]:
    """The pages that were asked about: what was requested of a page that is not in the list."""
    found = []
    for _, address, _ in wiki.log:
        path = address.partition("?")[0]
        if path.endswith("/pages/WebHome") and "/spaces/" in path:
            name = "/".join(path.split("/spaces/", 1)[1].split("/")[:-2][::2])
            if name not in wiki.pages:
                found.append(name)
    return found


def log_of(wiki: XWiki) -> str:
    return (wiki.capture_dir / "data/logs/maruvan.jsonl").read_text(encoding="utf-8")


def captured(wiki: XWiki) -> set[str]:
    rows = (wiki.capture_dir / "data/wiki/pages.jsonl").read_text(encoding="utf-8").splitlines()
    return {wiki.named(json.loads(row)["key"]) for row in rows}


def test_fr_ver_04_every_known_page_and_attachment_has_an_answer(wiki: XWiki) -> None:
    drop_old(wiki)
    result = wiki.run()
    assert result.exit_code == 0 and wiki.areas == []
    assert wiki.lines == dict.fromkeys(OLD, "gone") and wiki.events() == {"gone": OLD}
    assert captured(wiki) == set(wiki.pages) and wiki.manifest["coverage"]["skipped"] == []
    wiki.log.clear()
    wiki.run()  # what is gone is not asked about again
    assert questions(wiki) == [] and wiki.lines == {} and wiki.events() == {}
    wiki.put(PAGES, FILES)
    wiki.run()
    assert wiki.events() == {"returned": OLD}


def test_fr_ver_05_pages_that_the_list_lost_are_saved(wiki: XWiki) -> None:
    """So many closed pages in a row look like the end of the list."""
    wiki.fake.closed_rows = LONG_RUN
    wiki.run()
    assert wiki.events() == {} and wiki.there() == wiki.there_now() == wiki.there()
    assert captured(wiki) == set(PAGES) and wiki.lines == {} and wiki.areas == []
    assert "the list of the wiki left out 2 known pages that open" in log_of(wiki)
    drop_old(wiki)
    wiki.files["main/home/new.png"] = b"new"
    wiki.put(wiki.pages, wiki.files)
    wiki.run()
    assert wiki.events() == {"gone": OLD, "new": {"main/home/new.png"}}


def test_fr_ver_05_a_page_that_was_closed_is_not_gone(wiki: XWiki) -> None:
    """XWiki answers 401 for a closed page, whether there is such a page or not."""
    for name in ("main/old", "talk/home"):
        wiki.fake.closed.add(wiki.page_id(name))
        result = wiki.run()
        assert result.exit_code == 0 and wiki.events() == {} and wiki.there() == wiki.there_now()
        assert wiki.lines == {} and is_part(wiki)
        wiki.fake.closed.discard(wiki.page_id(name))
    wiki.run()
    assert wiki.events() == {} and wiki.areas == []


@pytest.mark.parametrize(
    "answer",
    [
        html_reply("no", 403),
        html_reply("no", 500),
        (200, {"Content-Type": "text/html"}, b"<h1>Please log in</h1>"),
        (200, {"Content-Type": "application/json"}, b"[]"),
    ],
)
def test_fr_ver_05_other_answers_say_nothing(wiki: XWiki, answer: Reply) -> None:
    """They do not make the capture partial: the pages of its list are all saved."""
    drop_talk(wiki)
    wiki.odd = {"talk/home": lambda reply: answer}
    result = wiki.run()
    assert result.exit_code == 0 and wiki.manifest["coverage"]["complete"]
    assert wiki.events() == {} and is_part(wiki)
    wiki.odd = {}
    wiki.run()
    assert wiki.events() == {"gone": {"talk/home"}} and wiki.areas == []


@pytest.mark.parametrize("history", [html_reply("no", 404), json_reply({}), json_reply([])])
def test_fr_ver_05_a_history_that_is_no_list(wiki: XWiki, history: Reply) -> None:
    """Something between the wiki and the reader knows no such address: that is no deletion."""
    drop_talk(wiki)
    serve = type(wiki.fake).__call__

    def answer(fake: Any, method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        if path.endswith("/talk/spaces/home/pages/WebHome/history"):
            return history
        reply: Reply = serve(fake, method, path, query, body)
        return reply

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(type(wiki.fake), "__call__", answer)
        result = wiki.run()
    assert result.exit_code == 0 and wiki.events() == {} and is_part(wiki)


@pytest.mark.parametrize("odd", ["without_list", "with_an_odd_item"])
def test_fr_ver_05_a_page_whose_attachments_are_no_list(wiki: XWiki, odd: str) -> None:
    wiki.put(PAGES, {"main/old/d.pdf": b"d"})
    wiki.odd = {"files": getattr(wiki, odd)}
    wiki.run()
    assert wiki.events() == {} and is_part(wiki)
    wiki.odd = {}
    wiki.run()
    assert wiki.events() == {"gone": {"main/home/a.png"}} and wiki.areas == []


def test_fr_ver_05_spaces_that_the_project_left_out_are_not_asked_about(wiki: XWiki) -> None:
    drop_old(wiki)
    wiki.run(spaces=["main"])
    assert captured(wiki) == {"main/home"} and questions(wiki) == ["main/old"]
    assert wiki.events() == {"gone": OLD} and is_part(wiki)


def test_fr_ver_05_a_page_that_xwiki_could_not_load(
    wiki: XWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error of the database is a 404 too. The history of the page still has its versions."""
    wiki.fake.closed_rows = LONG_RUN
    wiki.odd = {"main/old": lambda reply: (404, {}, b"Not Found")}
    wiki.run()
    assert wiki.events() == {} and wiki.there() >= OLD
    assert captured(wiki) == {"main/home", "talk/home"}


def test_fr_ver_05_a_wiki_without_versions_proves_nothing(wiki: XWiki) -> None:
    """Every history is empty then, also that of a page that is there."""
    drop_talk(wiki)
    wiki.fake.keeps_versions = False
    result = wiki.run()
    assert result.exit_code == 0 and wiki.events() == {} and is_part(wiki)
    assert "1 known pages do not exist, but no saved page has a history" in log_of(wiki)
    wiki.fake.keeps_versions = True
    wiki.run()
    assert wiki.events() == {"gone": {"talk/home"}}


def test_fr_ver_05_a_witness_that_was_deleted_meanwhile(wiki: XWiki) -> None:
    """The page saved last is gone when the wiki is asked for its history: another one tells."""
    drop_old(wiki)
    wiki.put({**wiki.pages, "talk/zoo": "Zoo"}, wiki.files)
    serve = type(wiki.fake).__call__

    def without_zoo(fake: Any, method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        reply: Reply = serve(fake, method, path, query, body)
        if path.endswith("/old/pages/WebHome"):
            del fake.pages[wiki.page_id("talk/zoo")]
        return reply

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(type(wiki.fake), "__call__", without_zoo)
        wiki.run()
    assert wiki.events() == {"gone": OLD, "new": {"talk/zoo"}}


def test_fr_ver_05_the_answer_is_about_another_page(wiki: XWiki) -> None:
    drop_old(wiki)
    home = wiki.fake.pages[wiki.page_id("main/home")]
    other = json.dumps(wiki.fake._page(wiki.page_id("main/home"), home, ("1.1", "Home")))
    wiki.odd = {"main/old": lambda reply: (200, {}, other.encode())}
    wiki.run()
    assert wiki.events() == {} and wiki.there() >= OLD
    assert captured(wiki) == {"main/home", "talk/home"}


def test_fr_ver_05_five_failures_in_a_row_end_the_questions(wiki: XWiki) -> None:
    many = {f"many/p{number}": "text" for number in range(8)}
    wiki.put({**PAGES, **many}, FILES)
    wiki.run()
    wiki.put(PAGES, FILES)
    wiki.denied = set(many)
    wiki.log.clear()
    result = wiki.run()
    assert result.exit_code == 0 and len(set(questions(wiki))) == 5 and wiki.events() == {}
    gone = {"many/p3", "many/p7"}
    wiki.denied = set(many) - gone
    wiki.run()  # an answer between them begins the count again
    assert wiki.events() == {"gone": gone}
    wiki.denied = set()
    wiki.run()
    assert wiki.events() == {"gone": set(many) - gone}


def test_fr_ver_05_a_wiki_that_fails_is_not_asked(wiki: XWiki) -> None:
    """Five pages of the list could not be saved, one after the other."""
    many = {f"many/p{number}": "text" for number in range(6)}
    wiki.put({"main/home": "Home", **many}, {})
    wiki.denied = {"main/home", *many}
    result = wiki.run()
    assert result.exit_code == 3 and wiki.manifest["coverage"]["stopped_by"] == "errors"
    assert questions(wiki) == [] and wiki.events() == {"new": set(many)}


def test_fr_ver_05_hidden_pages_keep_their_attachments(wiki: XWiki) -> None:
    """The list of attachments leaves out those of hidden pages; the page itself has them."""
    wiki.fake.pages[wiki.page_id("main/old")]["hidden"] = True
    wiki.run()
    assert wiki.events() == {} and wiki.lines == {} and wiki.there() == wiki.there_now()
    wiki.put(PAGES, {"main/home/a.png": b"a"})
    wiki.fake.pages[wiki.page_id("main/old")]["hidden"] = True
    wiki.run()
    assert wiki.events() == {"gone": {"main/old/d.pdf"}}


def test_fr_ver_05_an_attachment_with_another_id_after_an_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """XWiki writes ``x@y.png`` as ``x\\@y.png`` since 11.5."""
    wiki = XWiki(tmp_path)
    with wiki.serve(monkeypatch):
        wiki.fake.version = "10.11"
        wiki.put(PAGES, {**FILES, "main/home/x@y.png": b"x"})
        wiki.run()
        wiki.fake.version = "16.10.5"
        wiki.run()
        assert wiki.lines == {"main/home/x@y.png": "present"}
        assert "gone" not in wiki.events() and "main/home/x@y.png" in wiki.there()
        wiki.put(PAGES, FILES)
        wiki.run()
        assert "main/home/x@y.png" in wiki.events()["gone"]


@pytest.mark.parametrize("name", ["v1.2 notes", "Помощь", "a:b", "back\\slash", "50% off", "a+b"])
def test_fr_ver_05_names_with_other_characters(wiki: XWiki, name: str) -> None:
    name = f"page {name}"
    pages, files = {**PAGES, f"main/{name}": "x"}, {**FILES, f"main/{name}/f.png": b"f"}
    wiki.put(pages, files)
    assert wiki.run().exit_code == 0 and wiki.there() == wiki.there_now()
    wiki.fake.closed_rows = LONG_RUN  # the list has only the first page
    assert wiki.run().exit_code == 0 and wiki.events() == {} and wiki.there() == wiki.there_now()
    sure = not {"%", "+", "\\"} & set(name)
    assert (f"main/{name}" in captured(wiki)) == sure
    wiki.put(PAGES, FILES)
    wiki.run()
    assert wiki.events() == ({"gone": {f"main/{name}", f"main/{name}/f.png"}} if sure else {})


def test_fr_ver_05_a_version_without_nested_spaces_is_not_asked(wiki: XWiki) -> None:
    """``A.B`` was the name of a space there, so the address of its page is another one."""
    drop_old(wiki)
    wiki.fake.version = "7.1.4"
    wiki.run()
    assert questions(wiki) == [] and wiki.events() == {}


def test_fr_ver_05_a_page_beyond_the_limit_is_not_saved(wiki: XWiki) -> None:
    wiki.fake.closed_rows = LONG_RUN  # the list has one page, the wiki three
    result = wiki.run(max_pages=2)
    assert result.exit_code == 3 and wiki.manifest["coverage"]["stopped_by"] == "max_pages"
    assert len(captured(wiki)) == 2 and wiki.events() == {}
    assert wiki.there() == wiki.there_now()
    wiki.fake.closed_rows = 1
    drop_old(wiki)
    result = wiki.run(max_pages=2)  # as many as there are, and one question
    assert result.exit_code == 0 and wiki.events() == {"gone": OLD}


def test_fr_job_06_a_resumed_capture_knows_that_the_wiki_has_more(
    wiki: XWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki.fake.closed_rows = LONG_RUN

    async def interrupted(*args: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(XWikiCapture, "_files", interrupted)
        with pytest.raises(KeyboardInterrupt):
            wiki.run(max_pages=2)
    result = wiki.run(max_pages=2)
    assert result.exit_code == 3 and wiki.manifest["coverage"]["stopped_by"] == "max_pages"


def test_fr_ver_05_a_list_that_the_limit_cut_is_not_followed_by_questions(wiki: XWiki) -> None:
    """Although one of its two pages could not be saved."""
    wiki.put({**PAGES, "main/a": "a"}, FILES)
    wiki.denied = {"main/a"}
    wiki.run(max_pages=2)
    assert captured(wiki) == {"main/home"} and wiki.lines == {"main/a": "present"}
    asked = [path for _, path, _ in wiki.log if "/talk/spaces/home/" in path or "/old/" in path]
    assert asked == [] and wiki.events() == {"new": {"main/a"}}


def test_fr_ver_05_a_limit_ends_the_questions(wiki: XWiki, monkeypatch: pytest.MonkeyPatch) -> None:
    drop_talk(wiki)
    real, calls = XWikiCapture.over_limit, 0

    def over_limit(self: XWikiCapture) -> str | None:
        nonlocal calls
        calls += 1
        return "max_duration" if calls > 3 else real(self)  # two pages and the end of the list

    monkeypatch.setattr(XWikiCapture, "over_limit", over_limit)
    result = wiki.run()
    assert result.exit_code == 3 and wiki.manifest["coverage"]["stopped_by"] == "max_duration"
    assert captured(wiki) == {"main/home", "main/old"} and questions(wiki) == []
    assert wiki.events() == {} and is_part(wiki)


def test_fr_job_06_a_run_that_was_blocked_or_killed_asks_again(
    wiki: XWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = {**PAGES, "talk/x": "x", "talk/y": "y"}
    wiki.put(pages, FILES)
    wiki.run()
    wiki.put({name: pages[name] for name in ("main/home", "talk/x")}, FILES)
    wiki.fake.closed_rows = LONG_RUN  # talk/x is not in the list
    wiki.odd = {"talk/y": lambda reply: (429, {}, b"")}
    result = wiki.run()
    assert result.exit_code == ExitCode.BLOCKED
    wiki.odd = {}
    real = XWikiCapture._still_answers

    async def killed(*args: object) -> bool:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(XWikiCapture, "_still_answers", killed)
        with pytest.raises(KeyboardInterrupt):
            wiki.run()
    assert XWikiCapture._still_answers is real
    assert len(list(wiki.project_dir.glob("captures/*.partial"))) == 1
    result = wiki.run()
    assert result.exit_code == 0 and wiki.areas == []
    assert wiki.events() == {"gone": {*OLD, "talk/home", "talk/y"}}
    assert captured(wiki) == {"main/home", "talk/x"}


def test_fr_job_06_a_resumed_capture_keeps_the_answers(
    wiki: XWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    drop_old(wiki)

    async def interrupted(*args: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(XWikiCapture, "_files", interrupted)
        with pytest.raises(KeyboardInterrupt):
            wiki.run()
    wiki.log.clear()
    wiki.run()
    assert questions(wiki) == [] and wiki.events() == {"gone": OLD}


def test_fr_ver_04_without_the_history_nothing_is_asked(
    wiki: XWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    drop_old(wiki)

    def broken(*args: object) -> None:
        raise HistoryUnavailable("the disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(previous, "open_history", broken)
        result = wiki.run()
    assert result.exit_code == 0 and questions(wiki) == [] and wiki.events() == {}
    assert "it is not known whether the missing pages are deleted" in log_of(wiki)
    wiki.run()
    assert wiki.events() == {"gone": OLD}


def test_fr_ver_05_most_of_the_wiki_is_gone_at_once(wiki: XWiki) -> None:
    """The next capture has to confirm it."""
    many = {f"many/p{number}": "text" for number in range(30)}
    wiki.put({**PAGES, **many}, FILES)
    wiki.run()
    wiki.put(PAGES, FILES)
    wiki.run()
    assert wiki.events() == {"missing": set(many)}
    wiki.log.clear()
    wiki.run()
    assert set(questions(wiki)) == set(many) and wiki.events() == {"gone": set(many)}


def test_fr_ver_05_the_list_of_attachments_of_an_old_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More than one window of them."""
    wiki = OldXWiki(tmp_path)
    many = {f"main/home/{number}.png": b"x" for number in range(130)}
    with wiki.serve(monkeypatch):
        wiki.put(PAGES, many)
        wiki.run()
        assert wiki.there() == wiki.there_now()
        del many["main/home/120.png"]
        wiki.put(PAGES, many)
        wiki.run()
        assert wiki.events() == {"gone": {"main/home/120.png"}}

        first: list[Any] = []

        def the_first_window(data: Any) -> Any:
            if len(data["attachments"]) == 100:
                first[:] = data["attachments"]
            return {"attachments": first}

        wiki.odd = {"files": lambda reply: json_of(reply, the_first_window)}
        wiki.run()  # a server that does not know the parameter: the same window again and again
        assert len(first) == 100 and wiki.events() == {}


@pytest.mark.parametrize("seed", range(3))
def test_fr_ver_05_no_false_deletion_whatever_xwiki_leaves_out(wiki: XWiki, seed: int) -> None:
    """Pages are closed, hidden and lost by the list, some are not loaded, some answers fail."""
    chance = random.Random(seed)
    pages, files = dict(PAGES), dict(FILES)
    for step in range(5):
        for name in chance.sample(sorted(pages), min(2, len(pages) - 1)):
            if chance.random() < 0.5:
                del pages[name]
                files = {one: files[one] for one in files if not one.startswith(f"{name}/")}
        for name in chance.sample(["main/new", "main/old", "talk/a", "talk/b", "z/z"], 2):
            pages[name] = f"text {step}"
            files[f"{name}/{chance.choice('x@')}.png"] = b"x"
        for one in chance.sample(sorted(files), min(2, len(files))):
            if chance.random() < 0.5:
                del files[one]
        wiki.put(pages, files)
        ids = {name: wiki.page_id(name) for name in sorted(pages)}
        wiki.fake.closed = {SECRET, *(one for one in ids.values() if chance.random() < 0.15)}
        for one in ids.values():
            wiki.fake.pages[one]["hidden"] = chance.random() < 0.2
        wiki.fake.closed_rows = chance.choice([1, 300, LONG_RUN])
        wiki.fake.keeps_versions = chance.random() < 0.9
        wiki.denied = {name for name in sorted({*pages, *files}) if chance.random() < 0.1}
        not_loaded = {name for name in ids if name not in wiki.denied and chance.random() < 0.1}
        wiki.odd = {name: lambda reply: (404, {}, b"Not Found") for name in not_loaded}
        options: dict[str, Any] = chance.choice([{}, {}, {"max_pages": 2}, {"spaces": ["main"]}])
        wiki.run(**options)
        events = wiki.events()
        lost = events.get("gone", set()) | events.get("missing", set())
        assert not lost & wiki.there_now(), (step, options)
    wiki.fake.closed, wiki.fake.closed_rows = {SECRET}, 1  # the list has all of them again
    wiki.fake.keeps_versions = True
    wiki.denied, wiki.odd = set(), {}
    wiki.run()
    assert wiki.there() == wiki.there_now()


# --- the names ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("native_id", "spaces", "name", "path"),
    [
        ("xwiki:Main.WebHome", ("Main",), "WebHome", "spaces/Main/pages/WebHome"),
        ("xwiki:A.B.C", ("A", "B"), "C", "spaces/A/spaces/B/pages/C"),
        (r"xwiki:v1\.2.a\.b", ("v1.2",), "a.b", "spaces/v1.2/pages/a.b"),
        (r"xwiki:a\:b.c:d", ("a:b",), "c:d", "spaces/a%3Ab/pages/c%3Ad"),
        ("xwiki:Два слова.X", ("Два слова",), "X", None),
    ],
)
def test_the_address_of_a_page(
    native_id: str, spaces: tuple[str, ...], name: str, path: str | None
) -> None:
    page = page_name(native_id, "xwiki")
    assert page == PageName(spaces, name) and page.reference("xwiki") == native_id
    if path is not None:
        assert page.path("xwiki") == f"wikis/xwiki/{path}"
    else:
        assert page.path("xwiki").isascii() and "%20" in page.path("xwiki")


@pytest.mark.parametrize(
    "native_id",
    [
        *("sub:Main.WebHome", "Main.WebHome", "xwiki:", "xwiki:WebHome", "xwiki:.WebHome"),
        *("xwiki:Main.", "xwiki:A..B", "xwiki:A.B\\", "xwiki:a:b.c", "xwiki:a/b.c", "xwiki:a.b%c"),
        *("xwiki:a.b+c", "xwiki:a.b;c", r"xwiki:a\\b.c", r"xwiki:\.\..c", r"xwiki:A.\."),
    ],
)
def test_no_address_for_a_name_that_is_not_sure(native_id: str) -> None:
    assert page_name(native_id, "xwiki") is None


def test_which_page_an_attachment_belongs_to() -> None:
    pages = {"xwiki:A.B", "xwiki:A.B@c", "xwiki:me@home.X"}
    assert file_of("xwiki:A.B@x.png", pages) == ("xwiki:A.B", "x.png")
    assert file_of("xwiki:me@home.X@y@z", pages) == ("xwiki:me@home.X", "y@z")
    assert file_of("xwiki:A.B@c@x.png", pages) is None  # of one page or the other
    assert file_of("xwiki:Z@x.png", pages) is None and file_of("xwiki:A.B", pages) is None
    assert is_among("x.png", ["x.png"]) and is_among(r"a\@b", ["a@b"])
    assert not is_among("a@b", ["ab"])


def test_the_version_that_knows_nested_spaces() -> None:
    known = [one for one in ("6.4", "7.1.4", "7.2", "7.10", "16.10.5", "") if one]
    assert [one for one in known if knows_nested_spaces(f"XWiki {one}")] == known[2:]
    assert not knows_nested_spaces("XWiki") and not knows_nested_spaces("None")
