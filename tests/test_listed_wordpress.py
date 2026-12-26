"""What ``cms.wordpress.api`` asks the site about the records that a capture does not have, and
what the history finds with it (FR-VER-04, FR-VER-05, ADR-0049)."""

from __future__ import annotations

import base64
import gzip
import json
import random
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

import wordpress_fixture as wp
from blog_fixture import KINDS, Answer, Blog
from maruvan_core import previous
from maruvan_core.credentials import AppPassword, CredentialStore
from maruvan_core.errors import StorageUnavailable, Unreachable
from maruvan_core.exitcodes import ExitCode
from maruvan_core.history import HistoryUnavailable, open_history
from maruvan_core.http import HttpSession
from maruvan_strategies.wordpress.absent import ROUTES, AbsentRecords
from maruvan_strategies.wordpress.api import WordpressCapture
from maruvan_strategies.wordpress.wparc import Site

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake wparc is a script")

ALL = (
    *(f"posts/{one}" for one in range(1, 8)),
    *("pages/11", "pages/12", "media/21", "media/22", "media/23"),
    *("comments/31", "comments/32", "users/41", "users/42"),
    *("categories/5", "categories/6", "tags/5", "tags/6"),
)


@pytest.fixture
def blog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Blog]:
    source = Blog(tmp_path)
    with source.serve(monkeypatch):
        source.put(*ALL)
        yield source


_ONE_PAGE = {"X-WP-TotalPages": "1"}
_NOTHING: Answer = 200, [], {"X-WP-Total": "0", "X-WP-TotalPages": "0"}


def lost(blog: Blog) -> set[str]:
    events = blog.events()
    return events.get("gone", set()) | events.get("missing", set())


def test_fr_ver_05_exactly_what_was_deleted_is_gone(blog: Blog) -> None:
    result = blog.run()
    assert result.exit_code == 0, result.message
    assert blog.events() == {"new": set(ALL)}
    assert blog.areas == [] and blog.asked == [] and blog.lines == {}
    assert not (blog.capture_dir / "data/api").exists()  # nothing to ask about
    blog.run()
    assert blog.events() == {} and blog.asked == []
    # one of every kind goes; the tag 5 stays when the category 5 is deleted
    gone = {
        *("posts/3", "pages/12", "media/22", "comments/32", "users/42"),
        *("categories/5", "tags/6"),
    }
    blog.drop(*gone)
    blog.put(*blog.records, "posts/9", posts_1="Another title")
    result = blog.run()
    assert result.exit_code == 0, result.message
    assert blog.events() == {"gone": gone, "new": {"posts/9"}, "changed": {"posts/1"}}
    assert blog.lines == dict.fromkeys(gone, "gone") and blog.areas == []
    assert set(blog.reasons.values()) == {"not_in_the_answer"}
    assert blog.there() == blog.there_now()
    # what is known to be gone is not asked about again
    blog.asked.clear()
    blog.run()
    assert blog.asked == [] and blog.events() == {}
    blog.put(*blog.records, "posts/3")
    blog.run()
    assert blog.events() == {"returned": {"posts/3"}}


def test_fr_ver_04_the_questions_are_in_the_package(blog: Blog) -> None:
    blog.run()
    blog.drop("posts/3", "posts/5")
    blog.run()
    assert blog.asked == [
        (
            "posts",
            {
                "include": "3,5,1",
                "per_page": "100",
                "orderby": "id",
                "order": "asc",
                "_fields": "id",
            },
            None,
        )
    ]
    [warc] = (blog.capture_dir / "data/api").glob("wordpress-*.warc.gz")
    text = gzip.decompress(warc.read_bytes()).decode()
    assert f"WARC-Target-URI: {wp.PUBLIC}/wp-json/wp/v2/posts?include=3,5,1&" in text
    assert '[{"id": 1}]' in text and "X-WP-Total: 1" in text


def test_fr_ver_05_what_a_visitor_may_not_read_is_not_gone(blog: Blog) -> None:
    """WordPress leaves it out of the list without a word: a file of a draft, for example."""
    blog.featured["posts/1"] = 22
    blog.run()
    blog.hidden = {"media/22", "comments/31"}
    result = blog.run()
    assert result.exit_code == 0, result.message
    assert blog.events() == {}
    assert blog.reasons == {"media/22": "not_public", "comments/31": "not_public"}
    assert blog.areas == []
    # some closed and some deleted in one answer: which is which takes more questions
    blog.hidden = {"posts/2", "posts/5"}
    blog.drop("posts/3", "posts/4", "posts/7")
    blog.asked.clear()
    blog.run()
    assert blog.events() == {"gone": {"posts/3", "posts/4", "posts/7"}}
    assert {name for name, why in blog.reasons.items() if why == "not_public"} == blog.hidden
    assert len(blog.asked) > 1 and blog.areas == []


def test_fr_ver_05_an_empty_page_ends_the_list_of_wparc(blog: Blog) -> None:
    """All of a page is closed: wparc stops there and does not say so."""
    blog.run()
    blog.hidden = {"posts/4", "posts/5", "posts/6"}
    result = blog.run()
    assert blog.events() == {}
    assert blog.reasons == {
        **dict.fromkeys(blog.hidden, "not_public"),
        "posts/7": "not_in_the_list",
    }
    # the capture lacks what the site shows, and says so
    assert result.exit_code == 3 and "1 records that the site shows" in str(result.message)
    coverage = blog.manifest["coverage"]
    assert coverage["complete"] is False
    assert {"reason": "not_in_the_list", "count": 1} in coverage["skipped"]


def test_fr_ver_05_records_move_over_the_edge_of_a_page(blog: Blog) -> None:
    """One is deleted while wparc reads: the first of the next page moves up to the page
    that was read already."""
    blog.put(*ALL, "posts/8")
    blog.run()

    def delete(word: str, query: dict[str, str]) -> None:
        if word == "posts" and query.get("page") == "2":
            blog.records.pop("posts/2", None)

    blog.before = delete
    result = blog.run()
    assert blog.events() == {}  # posts/2 was there when it was read
    assert blog.reasons == {"posts/4": "not_in_the_list"} and result.exit_code == 3
    result = blog.run()
    assert result.exit_code == 0 and blog.events() == {"gone": {"posts/2"}}


@pytest.mark.parametrize(
    "odd",
    [
        # ``include`` is ignored
        lambda query, answer: (200, [{"id": one} for one in range(1, 8)], {**answer[2]}),
        # other records, the right number of them
        lambda query, answer: (200, [{"id": 1}, {"id": 99}], {"X-WP-Total": "2"} | _ONE_PAGE),
        # the record that is surely there is not in the answer
        lambda query, answer: _NOTHING,
        # no numbers, odd numbers, more than one page
        lambda query, answer: (200, answer[1], {}),
        lambda query, answer: (200, answer[1], {**answer[2], "X-WP-Total": "many"}),
        lambda query, answer: (200, answer[1], {**answer[2], "X-WP-Total": "0"}),
        lambda query, answer: (200, answer[1], {**answer[2], "X-WP-Total": "50"}),
        lambda query, answer: (200, answer[1], {**answer[2], "X-WP-TotalPages": "2"}),
        # not a list of records
        lambda query, answer: (200, {"code": "error"}, answer[2]),
        lambda query, answer: (200, [*answer[1], None], {"X-WP-Total": "2"} | _ONE_PAGE),
        lambda query, answer: (200, [{"id": 1}, {"id": 1}], {"X-WP-Total": "2"} | _ONE_PAGE),
        lambda query, answer: (200, [{"id": 1}, {"id": "3"}], {"X-WP-Total": "2"} | _ONE_PAGE),
        # refused
        lambda query, answer: (400, {"code": "rest_invalid_param"}, {}),
        lambda query, answer: (401, {"code": "rest_forbidden"}, {}),
        lambda query, answer: (404, {"code": "rest_no_route"}, {}),
        lambda query, answer: (302, [], {"Location": f"{wp.PUBLIC}/"}),
    ],
)
def test_fr_ver_05_an_answer_that_proves_nothing(blog: Blog, odd: object) -> None:
    blog.run()
    blog.drop("posts/3", "pages/12")
    blog.odd["posts"] = odd  # type: ignore[assignment]
    result = blog.run()
    assert result.exit_code == 0, result.message
    assert blog.events() == {"gone": {"pages/12"}}  # the other routes are asked
    assert blog.areas is None  # not every record that was known has an answer
    del blog.odd["posts"]
    blog.run()
    assert blog.events() == {"gone": {"posts/3"}} and blog.areas == []


@pytest.mark.parametrize("status", [403, 429, 451])
def test_fr_job_15_a_refusal_ends_the_questions(blog: Blog, status: int) -> None:
    blog.run()
    blog.drop("posts/3", "pages/12", "tags/6")
    refused = {"Retry-After": "100000"}  # so long that no request waits for it
    blog.odd["posts"] = lambda query, answer: (status, {"code": "no"}, refused)
    result = blog.run()
    assert result.exit_code == 0, result.message
    assert [word for word, _, _ in blog.asked] == ["posts"]
    assert blog.events() == {} and blog.areas is None


def test_fr_ver_05_a_site_that_goes_away_costs_only_the_answers(
    blog: Blog, monkeypatch: pytest.MonkeyPatch
) -> None:
    blog.run()
    blog.drop("posts/3", "pages/12")
    asked = []

    async def unreachable(self: HttpSession, url: str, **kwargs: object) -> None:
        asked.append(url)
        raise Unreachable("cannot be reached")

    with monkeypatch.context() as patch:
        patch.setattr(HttpSession, "capture", unreachable)
        result = blog.run()
    assert result.exit_code == 0 and len(asked) == 1
    assert blog.events() == {} and blog.areas is None
    blog.run()
    assert blog.events() == {"gone": {"posts/3", "pages/12"}}


def test_fr_sto_14_a_storage_that_goes_away_stops_the_capture(
    blog: Blog, monkeypatch: pytest.MonkeyPatch
) -> None:
    blog.run()
    blog.drop("posts/3")

    async def lost_disk(self: HttpSession, url: str, **kwargs: object) -> None:
        raise StorageUnavailable("the disk is not connected")

    monkeypatch.setattr(HttpSession, "capture", lost_disk)
    assert blog.run().exit_code == ExitCode.UNAVAILABLE


def test_fr_ver_03_the_image_of_a_post(blog: Blog) -> None:
    blog.featured["posts/1"] = 22
    blog.run()
    blog.drop("media/22")
    # what became of the image is not known: the post is not another version of it
    blog.odd["media"] = lambda query, answer: _NOTHING
    blog.run()
    assert blog.events() == {} and blog.areas is None
    blog.odd.clear()
    blog.run()
    assert blog.events() == {"gone": {"media/22"}}
    blog.featured["posts/2"] = 21
    blog.run()
    blog.drop("media/21")
    blog.run()
    assert blog.events() == {"gone": {"media/21"}, "changed": {"posts/2"}}


INDEX = "https://blog.example.test/wp-json/wp/v2/posts"


@pytest.mark.parametrize(
    ("link", "url", "login"),
    [
        ([{"href": INDEX}], INDEX, True),
        ({"href": INDEX}, INDEX, True),
        (INDEX.replace("wp-json", "api"), INDEX.replace("wp-json", "api"), True),
        # the site moved to ``www.``: the login is only for the host it was given for
        ([{"href": INDEX.replace("blog.", "www.blog.")}], INDEX.replace("//", "//www."), False),
        ([{"href": INDEX.replace("https", "http")}], INDEX, True),
        # never another site, nor an address that cannot take a query
        ([{"href": INDEX.replace("blog.", "evil.")}], INDEX, True),
        ([{"href": "https://blog.example.test/?rest_route=/wp/v2/posts"}], INDEX, True),
        ([], INDEX, True),
        (None, INDEX, True),
        (17, INDEX, True),
    ],
)
def test_fr_ver_04_where_the_site_is_asked(
    tmp_path: Path, link: object, url: str, login: bool
) -> None:
    index = {"routes": {"/wp/v2/posts": {"_links": {"self": link}}}}
    (tmp_path / "wp-json.json").write_text(json.dumps(index), encoding="utf-8")
    site = Site.from_url("https://blog.example.test/")
    asked = AbsentRecords(SimpleNamespace(), site, tmp_path, AppPassword("blog", "me", "a b"))  # type: ignore[arg-type]
    assert asked._url(ROUTES[0]) == url
    assert bool(asked._auth(url)) is login
    assert not asked._auth(url.replace("https", "http"))


def test_fr_ver_05_the_witness_is_deleted_a_moment_ago(blog: Blog) -> None:
    blog.run()
    blog.drop("posts/7")

    def delete(word: str, query: dict[str, str]) -> None:
        if "include" in query:
            blog.records.pop("posts/1", None)

    blog.before = delete
    blog.run()
    assert [query["include"] for _, query, _ in blog.asked] == ["7,1", "7,2"]
    assert blog.events() == {"gone": {"posts/7"}} and blog.areas == []
    blog.run()
    assert blog.events() == {"gone": {"posts/1"}}


def test_fr_ver_05_all_records_of_a_kind_are_deleted(blog: Blog) -> None:
    blog.run()
    blog.drop("pages/11", "pages/12", "tags/5", "tags/6")
    blog.odd["tags"] = lambda query, answer: (200, [], {"X-WP-Total": "2"} | _ONE_PAGE)
    blog.run()
    assert [query for _, query, _ in blog.asked] == [{"per_page": "1", "_fields": "id"}] * 2
    assert blog.events() == {"gone": {"pages/11", "pages/12"}}
    assert blog.reasons == dict.fromkeys(("pages/11", "pages/12"), "none_left")
    assert blog.areas is None  # the site says that it has tags, and shows none
    blog.odd.clear()
    blog.run()
    assert blog.events() == {"gone": {"tags/5", "tags/6"}}


def test_fr_ver_05_a_route_that_is_closed_proves_nothing(
    blog: Blog, monkeypatch: pytest.MonkeyPatch
) -> None:
    blog.run()
    blog.drop("users/42", "posts/3")
    monkeypatch.setattr(wp.Handler, "users_need_login", True)
    blog.run()
    assert blog.events() == {"gone": {"posts/3"}} and blog.areas is None
    assert [word for word, _, _ in blog.asked] == ["posts"]
    monkeypatch.setattr(wp.Handler, "users_need_login", False)
    blog.run()
    assert blog.events() == {"gone": {"users/42"}}


def test_fr_ver_05_a_route_that_fails_proves_nothing(blog: Blog) -> None:
    blog.run()
    blog.drop("comments/31")
    whole = blog._answer

    def broken(route: str, query: dict[str, str]) -> Answer | None:
        return (500, {}, {}) if route.endswith("comments") else whole(route, query)

    wp.Handler.answer = broken
    result = blog.run()
    assert result.exit_code == 3 and blog.events() == {} and blog.asked == []
    assert blog.areas is None
    wp.Handler.answer = whole
    blog.run()
    assert blog.events() == {"gone": {"comments/31"}}


def test_fr_ver_05_a_mass_disappearance_waits_for_the_next_capture(blog: Blog) -> None:
    blog.put(*(f"posts/{one}" for one in range(1, 251)))
    blog.options["page_size"] = 100
    blog.run()
    blog.drop(*(f"posts/{one}" for one in range(1, 241)))
    blog.run()
    gone = {f"posts/{one}" for one in range(1, 241)}
    assert blog.events() == {"missing": gone}
    # no more records in a question than WordPress gives in an answer
    assert [len(query["include"].split(",")) for _, query, _ in blog.asked] == [100, 100, 43]
    blog.asked.clear()
    blog.run()
    assert len(blog.asked) == 3 and blog.events() == {"gone": gone}


def test_fr_auth_11_the_login_goes_only_to_its_site(
    blog: Blog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MARUVAN_CRED_BLOG", f"{wp.LOGIN}:{wp.PASSWORD}")
    CredentialStore().bind_secret("app_password", "blog", [wp.HOST])
    blog.credentials = ["app_password:blog"]
    blog.options["app_password"] = "app_password:blog"
    blog.run()
    blog.drop("posts/3")
    blog.run()
    pair = f"{wp.LOGIN}:{wp.PASSWORD.replace(' ', '')}".encode()
    [(_, _, authorization)] = blog.asked
    assert authorization == f"Basic {base64.b64encode(pair).decode()}"
    assert blog.events() == {"gone": {"posts/3"}}
    for file in blog.capture_dir.rglob("*"):
        if file.is_file():
            data = file.read_bytes()
            data = gzip.decompress(data) if file.suffix == ".gz" else data
            assert base64.b64encode(pair) not in data, file
    # a visitor without the login does not see what it saw: nothing to ask about
    blog.credentials = []
    del blog.options["app_password"]
    blog.drop("posts/5")
    blog.asked.clear()
    blog.run()
    assert "gone" not in blog.events()
    assert blog.asked == []


def test_fr_ver_05_other_sites_and_strategies_are_not_asked_about(blog: Blog) -> None:
    """The number of a record means nothing on another site."""
    blog.run()
    with open_history(blog.storage, blog.project_dir)[0] as history:
        source = "blog.example.test"
        known = set(history.known(blog.strategy, "", source))
        assert known == {blog.of(name) for name in ALL}
        assert set(history.known(blog.strategy, "app_password:blog", source)) == known
        assert not set(history.known("web.site.http", "", source))
        assert not set(history.known(blog.strategy, "", "other.example.test"))


def test_fr_ver_04_without_a_history_the_capture_goes_on(
    blog: Blog, monkeypatch: pytest.MonkeyPatch
) -> None:
    blog.run()
    blog.drop("posts/3")

    def broken(*args: object) -> None:
        raise HistoryUnavailable("the disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(previous, "open_history", broken)
        result = blog.run()
    assert result.exit_code == 0 and blog.areas is None and blog.asked == []
    assert blog.events() == {}
    blog.run()
    assert blog.events() == {"gone": {"posts/3"}}


def test_fr_job_06_a_resumed_capture_keeps_the_answers(
    blog: Blog, monkeypatch: pytest.MonkeyPatch
) -> None:
    blog.run()
    blog.drop("posts/3")
    blog.options["download_media"] = True

    async def interrupted(self: WordpressCapture) -> dict[str, int]:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(WordpressCapture, "_files", interrupted)
        with pytest.raises(KeyboardInterrupt):
            blog.run()
    assert len(blog.asked) == 1
    blog.run()
    assert len(blog.asked) == 1 and blog.events() == {"gone": {"posts/3"}}


@pytest.mark.parametrize("seed", range(6))
def test_fr_ver_05_no_false_deletion_in_a_random_site(blog: Blog, seed: int) -> None:
    """Records come and go between captures and while wparc reads, some are closed, some
    answers are odd."""
    chance = random.Random(seed)
    odd = [
        lambda query, answer: (500, {}, {}),
        # of a question without a witness this would be true
        lambda query, answer: _NOTHING if "include" in query else answer,
        lambda query, answer: (200, answer[1][:-1], answer[2]),
    ]
    for step in range(5):
        names = sorted(blog.records)
        blog.drop(*chance.sample(names, chance.randint(0, 3)))
        blog.put(*blog.records, f"posts/{chance.randint(1, 12)}", f"media/{chance.randint(1, 30)}")
        now = sorted(blog.records)
        blog.hidden = {one for one in now if chance.random() < chance.choice([0.05, 0.4])}
        blog.odd = {word: chance.choice(odd) for word in KINDS if chance.random() < 0.15}
        victims = chance.sample(now, 2)
        there = set(now)

        def meanwhile(word: str, query: dict[str, str], victims: list[str] = victims) -> None:
            if chance.random() < 0.1 and victims:
                blog.records.pop(victims.pop(), None)

        blog.before = meanwhile
        blog.run()
        blog.before = lambda word, query: None
        assert not lost(blog) & blog.there_now(), (seed, step)
        assert lost(blog) <= set(blog.names.values()) - (there & blog.there_now())
    blog.hidden, blog.odd = set(), {}
    blog.run()
    blog.run()
    assert blog.there() == blog.there_now()
