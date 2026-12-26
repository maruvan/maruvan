"""What ``web.site.http`` asks the site about the pages that no link leads to any more, and what
the history finds with it (FR-VER-04, FR-VER-05, ADR-0049)."""

from __future__ import annotations

import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from maruvan_core import previous
from maruvan_core.exitcodes import ExitCode
from maruvan_core.history import HistoryUnavailable
from maruvan_core.warc import MASK
from maruvan_strategies import site_absent as absent
from maruvan_strategies.web_site_http import Crawl, Frontier
from pages_fixture import HTML, Answer, Website, only
from test_crawl_memory import SITE, offline

FILE = "http://a.test/f.txt"
ALL = ("/a", "/b", "/c", "/d", "/files/one.txt", "/files/two.txt", "/list?page=2")


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Website]:
    source = Website(tmp_path)
    with source.serve(monkeypatch):
        source.put(*ALL)
        yield source


def test_fr_ver_05_exactly_what_was_deleted_is_gone(site: Website) -> None:
    result = site.run()
    assert result.exit_code == 0, result.message
    assert site.events() == {"new": {"/", *ALL}}
    assert site.areas == [] and site.lines == {}
    assert sorted(site.asked) == ["/", *ALL]  # nothing was known before
    site.asked.clear()
    site.run()
    assert site.events() == {} and sorted(site.asked) == ["/", *ALL]
    # a link still leads to one that is deleted, and none to the others
    gone = {"/b", "/list?page=2", "/files/two.txt"}
    site.drop(*gone)
    site.unlink("/list?page=2", "/files/two.txt")
    site.put("/new")
    site.pages["/a"] = "Another text"
    result = site.run()
    assert result.exit_code == 0, result.message
    assert site.events() == {"gone": gone, "new": {"/new"}, "changed": {"/a"}}
    assert site.lines == dict.fromkeys(gone, "gone") and site.areas == []
    assert set(site.reasons.values()) == {"status:404"}
    assert site.there() == site.there_now()
    # what is known to be gone is asked about only when a link leads to it
    site.asked.clear()
    site.run()
    assert not gone & set(site.asked) - {"/b"} and site.events() == {}
    site.put("/files/two.txt", "/b")
    site.run()
    assert site.events() == {"returned": {"/files/two.txt", "/b"}}


def test_fr_ver_05_a_page_that_lost_its_link_is_saved(site: Website) -> None:
    site.run()
    site.unlink("/b", "/c", "/files/one.txt")
    site.pages["/c"] = "Another text"
    result = site.run()
    assert result.exit_code == 0 and result.manifest is not None
    assert site.events() == {"changed": {"/c"}} and site.lines == {} and site.areas == []
    assert result.manifest["stats"]["entities"] == {"page": 6, "file": 2}
    # after everything that has a link
    assert set(site.asked[-3:]) == {"/b", "/c", "/files/one.txt"}
    via = {row["url"]: row["via"] for row in site.log("crawl.log")}
    assert {url for url, one in via.items() if one == absent.EARLIER} == set(site.asked[-3:])


NO_PROOF: list[Answer] = [
    *((status, HTML, "<p>closed</p>") for status in (401, 403, 500, 503)),
    (302, {"Location": "/"}, ""),
    (200, {"Content-Type": "application/json"}, "{}"),
]


@pytest.mark.parametrize("odd", NO_PROOF, ids=lambda odd: f"{odd[0]}")
@pytest.mark.parametrize("linked", [True, False])
def test_fr_ver_05_an_answer_that_proves_nothing(site: Website, odd: Answer, linked: bool) -> None:
    site.run()
    site.drop("/d")
    if not linked:
        site.unlink("/b", "/files/one.txt")
    site.odd = only(["/b", "/files/one.txt"], odd)
    result = site.run()
    assert result.exit_code == 0, result.message
    assert site.events() == {"gone": {"/d"}} and site.lines == {"/d": "gone"}
    assert site.areas is None  # two known addresses have no answer
    assert {"/b", "/files/one.txt"} <= set(site.asked)


def test_fr_ver_05_gone_for_good(site: Website) -> None:
    site.run()
    site.odd = only(["/b"], (410, HTML, "<p>gone</p>"))
    site.run()
    assert site.events() == {"gone": {"/b"}} and site.reasons == {"/b": "status:410"}


def test_fr_ver_05_a_site_without_a_page_proves_nothing(site: Website) -> None:
    site.run()
    site.odd = lambda path: (404, HTML, "<p>nothing here</p>")
    site.run()
    assert site.events() == {} and site.lines == {} and site.areas is None
    site.odd = lambda path: None
    site.drop("/b")
    site.run()
    assert site.events() == {"gone": {"/b"}}


def test_fr_ver_05_a_site_that_begins_to_answer_404_proves_nothing(site: Website) -> None:
    """It broke, or it takes the crawl for a robot: what it still says is of no use."""
    site.run()
    broken: list[str] = []

    def answer(path: str) -> Answer | None:
        if path == "/c":
            broken.append(path)
        return (404, HTML, "<p>nothing here</p>") if broken else None

    site.odd = answer
    site.run(concurrency=1)
    assert "/d" in site.asked and site.events() == {} and site.lines == {}
    assert site.areas is None
    log = (site.capture_dir / "data/logs/maruvan.jsonl").read_text(encoding="utf-8")
    assert "the page that opened last does not open now" in log


def test_fr_ver_07_a_mass_disappearance_waits_for_the_next_capture(site: Website) -> None:
    many = [f"/news/{one}" for one in range(30)]
    site.put(*many)
    site.run()
    site.drop(*many)
    site.unlink(*many)
    site.run()
    assert site.events() == {"missing": set(many)}
    site.asked.clear()
    site.run()  # what is not confirmed is asked about again
    assert set(many) <= set(site.asked) and site.events() == {"gone": set(many)}


def test_fr_ver_05_a_limit_ends_the_questions(site: Website) -> None:
    site.run()
    site.drop("/b", "/d")
    site.unlink("/c", "/d")
    site.asked.clear()
    result = site.run(max_pages=3, concurrency=1)
    assert result.exit_code == ExitCode.PARTIAL
    # /b was met before the limit, and one page is asked for once more to trust the answer
    assert site.asked == ["/", "/a", "/b", "/a"]
    assert site.events() == {"gone": {"/b"}} and site.areas is None
    # the rest of the links, without the addresses that nobody asked about
    assert site.manifest["coverage"]["queued_left"] == 3
    result = site.run()
    assert result.exit_code == 0
    assert site.events() == {"gone": {"/d"}} and site.areas == []


@pytest.mark.parametrize(
    ("options", "asked"),
    [
        ({"exclude": ["/b$"]}, {"/c", "/files/one.txt"}),
        ({"include": ["/$", "/b$"]}, {"/b"}),
        ({"skip_types": ["document"]}, {"/b", "/c"}),
        ({"scope": "page"}, set()),
        ({"max_depth": 1}, {"/b", "/c", "/files/one.txt"}),
    ],
)
def test_fr_ver_05_what_the_project_leaves_out_is_not_asked_about(
    site: Website, options: dict[str, Any], asked: set[str]
) -> None:
    site.run()
    site.unlink("/b", "/c", "/files/one.txt")
    site.drop("/b", "/c", "/files/one.txt")
    site.asked.clear()
    site.run(**options)
    assert {"/b", "/c", "/files/one.txt"} & set(site.asked) == asked
    assert site.lost() == asked
    site.run()
    assert site.lost() == {"/b", "/c", "/files/one.txt"} - asked and site.areas == []


@pytest.mark.parametrize("options", [{}, {"max_depth": 1}])
def test_fr_ver_05_the_links_of_a_page_that_lost_its_own(
    site: Website, options: dict[str, Any]
) -> None:
    """They are followed, but how deep the page is now nobody knows, so not with a limit."""
    site.run()
    site.unlink("/b")
    site.within["/b"] = '<a href="/deep"></a>'
    site.pages["/deep"] = "Only /b leads here"
    site.names["page", f"{site.origin}/deep"] = "/deep"
    site.run(**options)
    assert site.events() == ({} if options else {"new": {"/deep"}})


def test_fr_crw_04_robots_txt_may_forbid_the_questions(site: Website) -> None:
    site.run()
    site.robots = "User-agent: *\nDisallow: /b\n"
    site.unlink("/b", "/c")
    site.drop("/b", "/c")
    site.asked.clear()
    site.run()
    assert "/b" not in site.asked and site.events() == {"gone": {"/c"}}
    [row] = [row for row in site.log("skipped") if row["url"] == "/b"]
    assert (row["via"], row["reason"]) == (absent.EARLIER, "robots.txt")


def test_fr_ver_04_without_a_history_the_capture_goes_on(
    site: Website, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.run()
    site.drop("/b")

    def broken(*args: object) -> None:
        raise HistoryUnavailable("the disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(previous, "open_history", broken)
        assert site.run().exit_code == 0
    assert site.areas is None and site.lines == {} and site.events() == {}
    site.run()
    assert site.events() == {"gone": {"/b"}}


def test_fr_job_06_a_resumed_capture_asks_again(
    site: Website, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the site said before the interruption may not be true any more."""
    site.run()
    site.unlink("/b", "/c")
    site.drop("/b", "/c", "/d")

    def interrupted(*args: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(Crawl, "_settle_known", interrupted)
        with pytest.raises(KeyboardInterrupt):
            site.run()
    assert {"/b", "/c", "/d"} <= set(site.asked)
    site.pages["/c"] = "It was a mistake"
    site.asked.clear()
    site.run()
    assert sorted(site.asked[:-1]) == ["/b", "/c", "/d"]  # and the page that opened last
    assert site.events() == {"gone": {"/b", "/d"}, "changed": {"/c"}} and site.areas == []


def test_fr_job_08_the_answers_of_the_continued_capture_do_not_count_twice(site: Website) -> None:
    many = [f"/news/{one:02}" for one in range(30)]
    site.put(*many)
    site.run()
    site.drop(*many)
    site.run(max_pages=35, concurrency=1)
    assert site.events() == {"missing": set(many[:27])}
    # they come back, and the next capture begins with what the one before had
    for one in many[:20]:
        site.pages[one] = f"The text of{one}"
    site.asked.clear()
    site.run(continue_partial=True)
    assert set(many) <= set(site.asked)
    assert site.events()["gone"] == set(many[20:]) and site.there() == site.there_now()


def test_fr_job_15_a_site_that_refuses_the_questions(site: Website) -> None:
    many = [f"/news/{one}" for one in range(15)]
    site.put(*many)
    site.run()
    site.unlink(*many)
    site.drop(*many[:5])
    blocked = [False]

    def answer(path: str) -> Answer | None:
        blocked[0] = blocked[0] or path in many
        return (403, HTML, "<p>no robots</p>") if blocked[0] else None

    site.odd = answer
    assert site.run().exit_code == ExitCode.BLOCKED
    site.odd = lambda path: None
    result = site.run()  # goes on with the same capture
    assert result.exit_code == 0, result.message
    assert site.events() == {"gone": set(many[:5])}


def test_fr_ver_04_what_is_there_and_not_saved_is_named(site: Website) -> None:
    site.run()
    site.pages["/files/one.txt"] = "long " * 100
    site.unlink("/b")
    site.within["/a"] = '<iframe src="/b"></iframe>'
    site.run(max_file_bytes=450)
    assert site.reasons == {"/files/one.txt": "max_file_bytes", "/b": "requisite"}
    assert set(site.lines.values()) == {"present"} and site.areas == []
    assert not site.lost()


def test_fr_rec_02_an_address_with_a_masked_secret_is_not_asked_about(site: Website) -> None:
    site.put("/closed?token=abc")
    site.run()
    site.unlink("/closed?token=abc")
    site.drop("/closed?token=abc", "/b")
    site.asked.clear()
    site.run()
    assert not [path for path in site.asked if path.startswith("/closed")]
    assert site.events() == {"gone": {"/b"}} and site.areas is None


@pytest.mark.parametrize("seed", range(8))
def test_fr_ver_05_no_false_deletion_in_a_random_site(site: Website, seed: int) -> None:
    """Pages and links come and go, some answers are odd, the site breaks in the middle, and
    captures have limits and other options."""
    chance = random.Random(seed)
    every = [f"/p/{one}" for one in range(14)] + [f"/files/{one}.txt" for one in range(8)]
    site.drop(*ALL)
    site.unlink(*ALL)
    site.put(*every)
    for step in range(6):
        there = sorted(site.there_now() - {"/"})
        site.drop(*chance.sample(there, min(len(there), chance.randint(0, 4))))
        site.put(*chance.sample(every, chance.randint(0, 4)))
        site.linked = {one for one in every if chance.random() < chance.choice([0.5, 0.9])}
        closed = {one: chance.choice(NO_PROOF) for one in every if chance.random() < 0.1}
        breaks = chance.randint(3, 25) if chance.random() < 0.3 else 1000
        seen = len(site.asked)

        def answer(
            path: str,
            closed: dict[str, Answer] = closed,
            last: int = seen + breaks,
        ) -> Answer | None:
            if len(site.asked) > last:
                return 404, HTML, "<p>nothing here</p>"
            return closed.get(path)

        site.odd = answer
        options: dict[str, Any] = chance.choice(
            [{}, {}, {"max_pages": 9}, {"exclude": ["/p/[0-4]$"]}, {"skip_types": ["document"]}]
        )
        site.run(**options)
        assert not site.lost() & site.there_now(), (seed, step)
    site.odd = lambda path: None
    site.linked = set(every)
    site.run()
    site.run()
    assert site.there() == site.there_now()


def test_fr_ver_05_a_site_that_moved_to_https(tmp_path: Path) -> None:
    """Every page has another address then, and the old one redirects to it."""
    path = tmp_path / "frontier.sqlite"
    frontier = Frontier(path)
    here = ("http://site.test/a", "https://www.site.test/b", "http://site.test:81/a")
    for url, status in (*((one, 200) for one in here), ("https://site.test/c", 404)):
        frontier.add_result(url, "page", status, 9, "response", "", "text/html", None, None)
    for url in ("https://site.test/a", "http://www.site.test/a", "http://site.test/b"):
        assert absent.opens_elsewhere(frontier.db, url), url
    for url in ("http://site.test/a", "http://site.test/c", "https://site.test:81/a"):
        assert not absent.opens_elsewhere(frontier.db, url), url
    frontier.db.execute("INSERT INTO known (kind, url) VALUES ('page', 'https://site.test/a')")
    assert absent.settle(frontier.db, 0, {})
    frontier.close()
    [line] = absent.saved_lines(path)
    assert (line["state"], line["reason"]) == ("present", "saved_elsewhere")


class Before(previous.Previous):
    """What the captures before had, without a history."""

    def __init__(self, *known: tuple[str, str]) -> None:
        super().__init__()
        self.had = known

    def known(self) -> Iterator[tuple[str, str]]:
        yield from self.had


def test_fr_ver_04_only_pages_and_documents_are_asked_about(tmp_path: Path) -> None:
    path = tmp_path / "frontier.sqlite"
    frontier = Frontier(path)
    masked = ("page", f"http://a.test/?token={MASK}")
    absent.learn(path, Before(("page", "http://a.test/old")))
    # a resumed run learns again: what is known may be other things by now
    absent.learn(path, Before(("page", "http://a.test/"), ("folder", "x"), masked, ("file", FILE)))
    assert list(absent.unanswered(frontier.db, 0)) == [("http://a.test/", False), (FILE, False)]
    assert frontier.db.execute("SELECT count(*) FROM known").fetchone() == (3,)
    assert not absent.settle(frontier.db, 0, {})
    frontier.close()


def test_fr_ver_05_only_an_answer_of_this_run_counts(tmp_path: Path) -> None:
    """A limit may end a resumed run before it asks again."""
    path = tmp_path / "frontier.sqlite"
    frontier = Frontier(path)
    earlier, now, skipped = (f"http://a.test/{one}" for one in ("earlier", "now", "skipped"))
    for url in (earlier, now):
        frontier.add(url, "page", 1, "link")
        frontier.add_result(url, "page", 404, 9, "response", "", "text/html", None, None)
    frontier.skip(skipped, "page", 1, "link", "robots.txt")
    absent.learn(path, Before(*(("page", one) for one in (earlier, now, skipped))))
    assert list(absent.unanswered(frontier.db, 1)) == [(earlier, True)]
    assert absent.doubted_hosts(frontier.db, 1) == ["a.test"]
    assert absent.doubted_hosts(frontier.db, 2) == []
    for _ in range(2):  # the run was interrupted right after it
        assert not absent.settle(frontier.db, 1, {"a.test": True})
    frontier.close()
    assert [line["native_id"] for line in absent.saved_lines(path)] == [now]


def test_fr_ver_05_which_addresses_a_crawl_asks_about(tmp_path: Path) -> None:
    crawl, path = offline(tmp_path, external_links="depth1", strip_params=["from"])
    frontier = Frontier(path)
    crawl.frontier = frontier
    for scheme, name, status in (("https", "moved", 200), ("https", "closed", 403)):
        url = f"{scheme}://site.test/{name}"
        frontier.add_result(url, "page", status, 9, "response", "", "text/html", None, None)
    wanted = [f"{SITE}/{name}" for name in ("page", "closed")]
    others = [
        f"{SITE}/moved",  # it opened over HTTPS
        f"{SITE}/list?from=rss",  # the project leaves the parameter out now
        f"{SITE}/?_escaped_fragment_=/news",  # and the snapshots of AJAX pages
        "http://other.test/page",  # saved for a link that is not there any more
    ]
    absent.learn(path, Before(*(("page", url) for url in (*wanted, *others))))
    assert crawl._ask_about_known(frontier)
    rows = frontier.db.execute("SELECT url, via, state FROM urls ORDER BY id").fetchall()
    assert rows == [(url, absent.EARLIER, "queued") for url in wanted]
    assert frontier.db.execute("SELECT count(*) FROM offsite").fetchone() == (0,)
    assert not crawl._ask_about_known(frontier)
    frontier.close()
