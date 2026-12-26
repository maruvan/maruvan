"""What is particular to one wiki engine in what it says of its lists (FR-VER-04, ADR-0049).
What all engines have in common is in ``test_listed_wikis.py``."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

import pytest

from maruvan_strategies.wiki import base
from maruvan_strategies.wiki.dokuwiki import IndexParser, media_files, media_namespaces
from wiki_servers import html_reply
from wikis_fixture import (
    Confluence,
    ConfluenceCloud,
    DokuWiki,
    MediaWiki,
    WikiJs,
    XWiki,
    json_of,
)

PAGES = {"main/home": "Home", "main/old": "Old", "talk/home": "Talk"}
FILES = {"main/home/a.png": b"a", "main/old/d.pdf": b"d"}
LESS = {"main/home": "Home", "talk/home": "Talk"}
WHOLE: dict[str, set[str]] = {"page": set(), "file": set()}

Serve = Callable[[type[Any]], AbstractContextManager[Any]]


@pytest.fixture
def serve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Serve:
    """A wiki of one engine with ``PAGES`` and ``FILES`` that was captured once."""

    @contextmanager
    def serving(engine: type[Any]) -> Iterator[Any]:
        wiki = engine(tmp_path)
        with wiki.serve(monkeypatch):
            wiki.put(PAGES, FILES)
            wiki.run()
            assert wiki.lines == {} and wiki.there() == wiki.there_now()
            yield wiki

    return serving


# --- MediaWiki ------------------------------------------------------------------------------


def test_a_page_deleted_after_the_list_was_read(serve: Serve) -> None:
    """MediaWiki says of a page id that there is no such page. HTTP 404 of the others may be a
    page that is closed, so the list that names it is believed."""

    def and_old(data: Any) -> Any:
        items = data["query"]["allpages"]
        if items and items[0]["ns"] == 0:
            items.append({"pageid": wiki.number("main/old"), "ns": 0, "title": "main/old"})
        return data

    with serve(MediaWiki) as wiki:
        wiki.put(LESS, FILES)
        wiki.odd = {"pages": lambda reply: json_of(reply, and_old)}
        wiki.run()
        assert wiki.lines == {"main/old": "gone"} and wiki.events() == {"gone": {"main/old"}}


def test_a_page_that_the_list_names_and_nobody_may_open(serve: Serve) -> None:
    with serve(Confluence) as wiki:
        wiki.put(PAGES, FILES)
        del wiki.fake.attachments[wiki.page_id("main/old")]
        wiki.odd = {"main/old": lambda reply: (404, {}, b"{}")}
        wiki.run()
        assert wiki.lines == {"main/old": "present"}
        assert wiki.listed == {"page": set(), "file": {"main/old"}} and wiki.events() == {}


def test_a_list_whose_continuation_leads_nowhere(serve: Serve) -> None:
    with serve(MediaWiki) as wiki:
        wiki.put({"main/home": "Home"})
        again = {"continue": {"continue": ""}}
        wiki.odd = {"pages": lambda reply: json_of(reply, lambda data: {**data, **again})}
        wiki.run()
        assert wiki.listed == {"file": set()} and wiki.events() == {"gone": set(FILES)}
        wiki.odd = {"files": wiki.odd["pages"]}
        wiki.run()
        assert wiki.listed == {"page": set()}


def test_a_wiki_that_does_not_tell_its_namespaces(serve: Serve) -> None:
    with serve(MediaWiki) as wiki:
        info = wiki.fake._siteinfo()
        del info["query"]["namespaces"]
        wiki.fake._siteinfo = lambda: info
        wiki.run()  # only the main namespace is read
        assert wiki.listed == {"file": set()} and wiki.events() == {}
        assert "talk/home" in wiki.there()


def test_files_are_of_the_whole_wiki_whatever_the_namespaces(serve: Serve) -> None:
    with serve(MediaWiki) as wiki:
        wiki.put(PAGES, {"main/home/a.png": b"a"})
        wiki.run(**wiki.choice("talk"))
        assert wiki.listed == WHOLE and wiki.events() == {"gone": {"main/old/d.pdf"}}


# --- DokuWiki -------------------------------------------------------------------------------


def test_a_file_that_only_a_page_names(serve: Serve) -> None:
    """DokuWiki answers 404 for a file that there is not. The lists of the chosen namespaces do
    not have it, and nothing follows when no page names it any more."""
    with serve(DokuWiki) as wiki:
        links = {"main/home": "{{talk:x.png}} {{main:never.png}}", "talk/home": "Talk"}
        wiki.put(links, {"talk/x.png": b"x", "talk/y.png": b"y"})
        chosen = wiki.choice("main")
        wiki.run(**chosen)
        assert wiki.listed == {"page": set()} and wiki.lines == {"main:never.png": "gone"}
        assert "talk/x.png" in wiki.there() and "main:never.png" not in wiki.there()
        wiki.denied = {"talk/x.png"}  # any other answer says nothing
        wiki.run(**chosen)
        assert wiki.lines["talk/x.png"] == "present" and wiki.events() == {}
        wiki.denied = set()
        wiki.put({**links, "main/home": "no links"}, wiki.files)
        wiki.run(**chosen)
        assert wiki.events() == {"changed": {"main/home"}}
        wiki.put(links, {"talk/y.png": b"y"})
        wiki.run(**chosen)
        assert wiki.events() == {"changed": {"main/home"}, "gone": {"talk/x.png"}}


def test_a_file_in_the_list_that_answers_404_is_there(serve: Serve) -> None:
    with serve(DokuWiki) as wiki:
        wiki.put({**PAGES, "main/home": "{{main:home:a.png}}"}, FILES)
        wiki.fake.fail = {"main:home:a.png": (404, {}, b"Not Found")}
        wiki.run()
        assert wiki.lines == {"main/home/a.png": "present"} and "gone" not in wiki.events()


def test_a_wiki_that_rewrites_its_addresses_has_a_list_of_files(serve: Serve) -> None:
    with serve(DokuWiki) as wiki:
        wiki.fake.rewrite = True
        wiki.run()
        assert wiki.listed == WHOLE and wiki.events() == {}


def test_a_tree_that_does_not_open_the_namespace_proves_nothing(serve: Serve) -> None:
    """A cache in front of the wiki answers every ``idx`` with the tree of the root."""
    with serve(DokuWiki) as wiki:
        index = wiki.fake._index
        wiki.fake._index = lambda idx: index("")
        wiki.run()
        assert wiki.listed == {"file": set()} and wiki.events() == {}


@pytest.mark.parametrize("call", ["medialist", "medians"])
@pytest.mark.parametrize("status", [403, 500])
def test_a_media_manager_that_does_not_answer(serve: Serve, call: str, status: int) -> None:
    """The rest of its files are saved."""
    with serve(DokuWiki) as wiki:
        wiki.put(PAGES, {**FILES, "main/z.png": b"z"})
        wiki.fake.fail = {f"call={call}&ns=main:home": html_reply("no", status)}
        wiki.run()
        assert wiki.listed == {"page": set()} and wiki.events() == {"new": {"main/z.png"}}


def test_what_the_media_manager_answers() -> None:
    row = '<div class="odd" title="{0}"><a id="h_:{0}" class="select mediafile">x</a></div>'
    assert media_files(row.format("a:b.png") + row.format("a:c")) == ({"a:b.png", "a:c"}, True)
    assert media_files('<h1>:a</h1><div class="nothing">No files</div>') == (set(), True)
    assert media_files("AJAX call 'medialist' unknown!") == (set(), False)
    assert media_files("") == (set(), False)
    linked = '<a href="/lib/exe/detail.php?id=x&amp;media=a%3Ab.png">b</a>'
    assert media_files(linked) == ({"a:b.png"}, False)
    tree = '<ul class="idx"><li><a href="/lib/exe/mediamanager.php?ns={}" class="idx_dir">b</a>'
    for ns in ("a:b", "a%3Ab", "a/b", "a;b"):
        assert media_namespaces(tree.format(ns)) == {"a:b"}
    assert media_namespaces("\n") == set() and media_namespaces("Please log in") is None


def test_which_namespaces_a_tree_shows() -> None:
    def link(name: str) -> str:
        return f'<a href="/doku.php?id=start&amp;idx={name}" class="idx_dir">x</a>'

    tree = IndexParser.parse(
        '<div id="index__tree"><ul><li class="open"><div class="li">'
        f'{link("a")}</div><ul><li class="closed">{link("a%3Ab")}</li></ul></li>'
        f'<li class="closed">{link("c")}</li></ul></div>'
    )
    assert tree.understood and tree.opened == {"a"}
    assert [ns for ns in ("", "a", "a:b", "a:x", "a:b:c", "c", "c:d", "z") if tree.shows(ns)] == [
        *("", "a", "a:x", "z")
    ]
    other = '<div id="index__tree"><a href="/doku.php?do=admin">Admin</a></div>'
    assert not IndexParser.parse(other).understood


# --- Confluence -----------------------------------------------------------------------------


@pytest.mark.parametrize("engine", [Confluence, ConfluenceCloud])
def test_a_space_that_is_gone(serve: Serve, engine: type[Any]) -> None:
    with serve(engine) as wiki:
        both = wiki.choice("main", "talk")
        wiki.run(**both)
        wiki.spaces = ("main",)
        wiki.put(LESS, FILES)
        wiki.run(**both)  # what was read is less than what the project chose
        assert wiki.events() == {} and "talk/home" in wiki.there()
        wiki.run()
        gone = {"main/old", "main/old/d.pdf", "talk/home"}
        assert wiki.events() == {"gone": gone}


@pytest.mark.parametrize("engine", [Confluence, ConfluenceCloud])
def test_a_list_of_spaces_that_is_no_list(serve: Serve, engine: type[Any]) -> None:
    def one_is_odd(data: Any) -> Any:
        [space] = data["results"]
        return {**data, "results": [] if space["key"] == "talk" else ["?", space]}

    with serve(engine) as wiki:
        wiki.odd = {"spaces": lambda reply: json_of(reply, one_is_odd)}
        wiki.run()
        assert wiki.listed == {} and wiki.events() == {}
        wiki.run(**wiki.choice("main"))
        assert wiki.listed == WHOLE and wiki.events() == {}


def test_blog_posts_that_the_project_leaves_out(serve: Serve) -> None:
    with serve(Confluence) as wiki:
        wiki.put({**PAGES, "talk/blog": "Post"}, FILES)
        wiki.run()
        wiki.run(blog_posts=False)
        assert wiki.listed == WHOLE and wiki.events() == {}
        wiki.put(LESS, FILES)
        wiki.run(blog_posts=False)
        assert wiki.events() == {"gone": {"main/old", "main/old/d.pdf"}}
        wiki.run()
        assert wiki.events() == {"gone": {"talk/blog"}}


def test_more_unread_pages_than_a_manifest_holds(
    serve: Serve, monkeypatch: pytest.MonkeyPatch
) -> None:
    with serve(Confluence) as wiki:
        monkeypatch.setattr(base, "MOST_BRANCHES", 1)
        wiki.put(PAGES, {})
        wiki.denied = {"main/old", "talk/home"}
        wiki.run()
        assert wiki.listed == {"page": set()} and wiki.events() == {}
        wiki.denied = {"main/old"}
        wiki.run()
        assert wiki.events() == {"gone": {"main/home/a.png"}}


# --- XWiki, Wiki.js -------------------------------------------------------------------------


def test_closed_pages_that_look_like_the_end_of_the_list(serve: Serve) -> None:
    """XWiki leaves out what a guest may not view: 300 such pages in a row hide the rest."""
    with serve(XWiki) as wiki:
        wiki.fake.hidden = 300
        wiki.run()
        assert wiki.events() == {} and wiki.there() == wiki.there_now()
        assert {area["by"] for area in wiki.areas} == {"part"}


def test_a_wiki_that_closes_its_assets(serve: Serve) -> None:
    with serve(WikiJs) as wiki:
        closed = {"errors": [{"message": "Forbidden"}]}
        wiki.odd = {"files": lambda reply: json_of(reply, lambda data: closed)}
        wiki.run()
        assert wiki.listed == {"page": set()} and wiki.events() == {}


@pytest.mark.parametrize("name", ["list", "folders"])
def test_an_asset_or_a_folder_without_a_name(serve: Serve, name: str) -> None:
    def and_one(data: Any) -> Any:
        if name in data["data"]["assets"]:
            data["data"]["assets"][name].append({"slug": "?"})
        return data

    with serve(WikiJs) as wiki:
        wiki.odd = {"files": lambda reply: json_of(reply, and_one)}
        wiki.run()
        assert wiki.listed == {"page": set()} and wiki.events() == {}


def test_more_folders_than_the_strategy_reads(
    serve: Serve, monkeypatch: pytest.MonkeyPatch
) -> None:
    with serve(WikiJs) as wiki:
        monkeypatch.setattr("maruvan_strategies.wiki.wikijs.MAX_FOLDERS", 2)
        wiki.run()
        assert wiki.listed == {"page": set()} and wiki.events() == {}
