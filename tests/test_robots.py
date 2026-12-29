"""robots.txt by RFC 9309 (FR-NET-06, ADR-0006): the matcher, and what the web strategies do
with a rule that has a wildcard."""

from __future__ import annotations

import json
import random
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from chats_fixture import Preview
from maruvan_core.exitcodes import ExitCode
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_strategies import web_site_http
from maruvan_strategies.robots import CLOSED, parse_robots, read_robots
from maruvan_strategies.web_site_http import Crawl
from pages_fixture import Website

SITE = "https://a.test"
GITHUB = """\
User-agent: baidu
crawl-delay: 1

User-agent: *

Disallow: /*/*/pulse
Disallow: /*/tree/
Disallow: /*/blame/
Disallow: /*/raw/
Disallow: /*/*/commits/
Disallow: /*/*/commits/*?author
Disallow: /*?tab=achievements&achievement=*
Disallow: /*.atom$
Disallow: /search$
Allow: /*?tab=achievements&achievement=*/open
"""


def allows(rules: str, path: str) -> bool:
    """What the rules, written in one line for everybody, say about a path."""
    lines = "\n".join(rules.split("; "))
    return parse_robots(f"User-agent: *\n{lines}\n".encode()).allows(SITE + path)


# --- the matcher -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("/microsoft/FreeHand/tree/main", False),
        ("/microsoft/FreeHand", True),
        ("/microsoft/FreeHand/blame/main/a.c", False),
        ("/microsoft/FreeHand/commits/main", False),
        ("/microsoft/commits/", True),  # one part less than the rule has
        ("/microsoft/FreeHand/commits.atom", False),
        ("/microsoft/FreeHand/commits.atom?token=1", True),
        ("/microsoft/FreeHand/tree", True),
        ("/search", False),
        ("/search/advanced", True),
        ("/someone?tab=achievements&achievement=x", False),
        ("/someone?tab=achievements&achievement=x/open", True),
        ("/someone?tab=repositories", True),
    ],
)
def test_fr_net_06_the_rules_of_a_real_site(path: str, allowed: bool) -> None:
    assert parse_robots(GITHUB.encode()).allows(f"https://github.com{path}") is allowed


@pytest.mark.parametrize(
    ("pattern", "closed", "open_"),
    [
        ("/fish", ["/fish", "/fish.html", "/fish/salmon", "/fish?id=1"], ["/Fish", "/catfish"]),
        ("/fish*", ["/fish", "/fish.html", "/fishheads/a"], ["/Fish", "/catfish"]),
        ("/fish/", ["/fish/", "/fish/?id=1", "/fish/a"], ["/fish", "/fish.html"]),
        ("/*.php", ["/a.php", "/a/b.php?x=1", "/a.php/", "/?a.php"], ["/", "/a.PHP"]),
        ("/*.php$", ["/a.php", "/a/b.php", "/a.php.php"], ["/a.php?x", "/a.php/", "/a.php5"]),
        ("/fish*.php", ["/fish.php", "/fishheads/a.php?x"], ["/Fish.php", "/a/fish.php"]),
        ("/a*bc*bc$", ["/abcbc", "/abcxbc", "/abcbcbc"], ["/abc", "/abcbcd"]),
        ("/a$", ["/a"], ["/a/", "/ab", "/", "/a?x=1"]),
        ("/*?", ["/?", "/a?", "/a?b=1"], ["/", "/a"]),
        ("/*?*sort=", ["/a?sort=1", "/a?b=1&sort=2"], ["/a", "/sort=1"]),
        ("/$", ["/", ""], ["/a", "/?a=1"]),
        ("*", ["/", "/a", "/a?b"], []),
        ("*.pdf$", ["/a.pdf", "/b/c.pdf"], ["/a.pdf?x"]),
        ("/a**b", ["/ab", "/a/b"], ["/a"]),
        ("/a$b", ["/a$b", "/a%24b"], ["/a", "/ab"]),  # only the last $ is the end
        ("fish", [], ["/fish", "/"]),  # no path begins like this
        ("", [], ["/", "/a"]),
    ],
)
def test_fr_net_06_wildcards_and_the_end(pattern: str, closed: list[str], open_: list[str]) -> None:
    for path in closed:
        assert not allows(f"Disallow: {pattern}", path), path
    for path in open_:
        assert allows(f"Disallow: {pattern}", path), path


@pytest.mark.parametrize(
    ("rules", "path", "allowed"),
    [
        # the examples of the RFC and of Google
        ("Allow: /example/page/; Disallow: /example/page/disallowed.gif", "/example/page/a", True),
        (
            "Allow: /example/page/; Disallow: /example/page/disallowed.gif",
            "/example/page/disallowed.gif",
            False,
        ),
        ("Allow: /p; Disallow: /", "/page", True),
        ("Allow: /folder; Disallow: /folder", "/folder/page", True),
        ("Allow: /page; Disallow: /*.htm", "/page.htm", False),
        ("Allow: /page; Disallow: /*.ph", "/page.php5", True),
        ("Allow: /$; Disallow: /", "/", True),
        ("Allow: /$; Disallow: /", "/page.htm", False),
        # an empty rule neither closes nor opens anything
        ("Disallow: ; Disallow: /a", "/a", False),
        ("Allow: ; Disallow: /a", "/a", False),
        # equal rules that are written in different ways have one length
        ("Disallow: /%7Ejoe/; Allow: /~joe/", "/~joe/", True),
        ("Disallow: /a%3Ab; Allow: /a:b", "/a:b", True),
        # robots.txt itself is never closed
        ("Disallow: /", "/robots.txt", True),
        ("Disallow: /", "/robots.txt?a", False),
    ],
)
def test_fr_net_06_the_longest_rule_wins_and_allow_a_tie(
    rules: str, path: str, allowed: bool
) -> None:
    assert allows(rules, path) is allowed
    turned = "; ".join(reversed(rules.split("; ")))
    assert allows(turned, path) is allowed, "the order of the lines says nothing"


@pytest.mark.parametrize(
    ("pattern", "path", "same"),
    [
        ("/foo/bar?baz=quz", "/foo/bar?baz=quz", True),
        ("/foo/bar?baz=https://foo.bar", "/foo/bar?baz=https%3A%2F%2Ffoo.bar", True),
        ("/foo/bar?baz=https%3a%2f%2ffoo.bar", "/foo/bar?baz=https://foo.bar", True),
        ("/foo/bar/ツ", "/foo/bar/%E3%83%84", True),
        ("/foo/bar/%e3%83%84", "/foo/bar/ツ", True),
        ("/foo/bar/%62%61%7A", "/foo/bar/baz", True),
        ("/foo/bar/baz", "/foo/bar/%62%61%7A", True),
        ("/*/дерево/", "/a/%D0%B4%D0%B5%D1%80%D0%B5%D0%B2%D0%BE/b", True),
        ("/a b", "/a%20b", True),
        ("/100%", "/100%25", True),
        ("/a%2Ab$", "/a*b", True),  # an escaped star is a star of the address
        ("/a%2Ab", "/axb", False),
        ("/a%24", "/a$b", True),
        ("/a%24", "/a", False),
        # what divides a query is not the same as its escape
        ("/*?", "/what%3F", False),
        ("/*%3F", "/a?b", False),
        ("/*&b=", "/a?c=1%26b=2", False),
        ("/*&b=", "/a?c=1&b=2", True),
        ("/a?q=%EF%F0", "/a?q=%ef%f0", True),  # a query in the encoding of an old page
    ],
)
def test_fr_net_06_percent_escapes(pattern: str, path: str, same: bool) -> None:
    assert allows(f"Disallow: {pattern}", path) is not same


def test_fr_net_06_random_rules_against_a_regular_expression() -> None:
    chance = random.Random(9309)

    def pattern() -> str:
        text = "".join(chance.choice("ab/*?") for _ in range(chance.randint(0, 6)))
        return f"/{text}{chance.choice(['', '', '$'])}"

    def fits(rule: str, path: str) -> bool:
        parts = map(re.escape, rule.removesuffix("$").split("*"))
        return re.match(".*".join(parts) + (r"\Z" if rule.endswith("$") else ""), path) is not None

    decided = 0
    for _ in range(3000):
        rules = [(pattern(), chance.random() < 0.5) for _ in range(chance.randint(1, 5))]
        path = "/" + "".join(chance.choice("ab/?") for _ in range(chance.randint(0, 8)))
        text = "; ".join(f"{'Allow' if allow else 'Disallow'}: {rule}" for rule, allow in rules)
        fitting = [(len(rule), allow) for rule, allow in rules if fits(rule, path)]
        decided += bool(fitting)
        assert allows(text, path) is (max(fitting)[1] if fitting else True), (text, path)
    assert decided > 1000


@pytest.mark.parametrize(
    "pattern",
    [
        "/" + "*a" * 100_000 + "b$",
        "/" + "*a" * 1000 + "*b",
        "/" + "*" * 200_000 + "b",
        "/*" + "a" * 1000 + "b",
        "/" + "*a?" * 1000 + "$",
    ],
)
def test_fr_net_06_many_stars_cost_little(pattern: str) -> None:
    rules = parse_robots(f"User-agent: *\nDisallow: {pattern}\n".encode())
    started = time.process_time()
    for _ in range(100):
        assert rules.allows(f"{SITE}/{'a' * 2000}")
    assert time.process_time() - started < 2  # with backtracking it would never end


# --- groups ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "closed"),
    [
        # the group of Maruvan counts and not the one for all, wherever it stands
        ("User-agent: *\nDisallow: /a\nUser-agent: maruvan\nDisallow: /b", "b"),
        ("User-agent: MARUVAN/0.5\nDisallow: /b\n\nUser-agent: *\nDisallow: /a", "b"),
        ("User-agent: Maruvan\nDisallow:\n\nUser-agent: *\nDisallow: /", ""),
        ("User-agent: *\nDisallow: /\n\nUser-agent: Maruvan", ""),
        # several groups of one agent are one
        (
            "User-agent: *\nDisallow: /a\n\nUser-agent: x\nDisallow: /c\n\n"
            "User-agent: *\nDisallow: /b",
            "ab",
        ),
        ("User-agent: maruvan\nDisallow: /a\nUser-agent: Maruvan\nDisallow: /b", "ab"),
        # one group of several agents
        ("User-agent: x\nUser-agent: *\nDisallow: /a", "a"),
        ("User-agent: x\n\nUser-agent: *\n\nDisallow: /a\n\nDisallow: /b", "ab"),
        ("User-agent: *\nSitemap: https://a.test/s.xml\nUser-agent: x\nDisallow: /a", "a"),
        # a part of a name is another name
        ("User-agent: maru\nDisallow: /a\nUser-agent: Maruvan-Images\nDisallow: /b", ""),
        ("User-agent:\nDisallow: /", ""),
        # what is before the first group, and what is not a rule
        ("Disallow: /a\nUser-agent: *\nDisallow: /b", "b"),
        ("<html><title>Not found</title>\n<p>user-agent: none</p>", ""),
        ("User-agent: *\nDisallow /a\nNoindex: /b\ndisallow : /c # why\r# all\rDISALLOW:/b", "bc"),
        ("\ufeffUser-agent: *\r\nDisallow: /a\r\n", "a"),
        ("", ""),
    ],
)
def test_fr_net_06_groups(text: str, closed: str) -> None:
    rules = parse_robots(text.encode())
    assert "".join(one for one in "abc" if not rules.allows(f"{SITE}/{one}/x")) == closed


def test_fr_net_06_crawl_delay_and_sitemaps() -> None:
    text = (
        "Sitemap: https://a.test/one.xml  # the first\n"
        "User-agent: *\nCrawl-delay: 10\n\nUser-agent: BadBot\nDisallow: /\n"
        "sitemap: https://a.test/карта.xml\nSitemap:\n"
    )
    rules = parse_robots(text.encode())
    # a site that only asks everybody to be slow does not close itself for everybody
    assert rules.allows(f"{SITE}/a") and rules.crawl_delay == 10
    assert rules.sitemaps == ("https://a.test/one.xml", "https://a.test/карта.xml")

    def delay(text: str) -> float:
        return parse_robots(text.encode()).crawl_delay

    assert delay("User-agent: Maruvan\nCrawl-delay: 1.5\nUser-agent: *\nCrawl-delay: 9") == 1.5
    assert delay("User-agent: Maruvan\nDisallow: /a\nUser-agent: *\nCrawl-delay: 9") == 0
    assert delay("User-agent: *\nCrawl-delay: 2\nUser-agent: *\nCrawl-delay: 1") == 2
    for value in ("", "soon", "-1", "1e9", "nan", "5 s", "²"):
        assert delay(f"User-agent: *\nCrawl-delay: {value}") == 0, value


def test_fr_net_06_the_answer_for_robots_txt() -> None:
    body = b"User-agent: *\nDisallow: /a"
    for status in (0, 404, 410, 451, 500, 503):
        assert read_robots(status, body) is None
    for status in (401, 403):
        assert read_robots(status, body) is CLOSED
    assert not CLOSED.allows(f"{SITE}/") and not CLOSED.allows(f"{SITE}/robots.txt")
    rules = read_robots(200, body)
    assert rules is not None and not rules.allows(f"{SITE}/a") and rules.allows(SITE)


# --- captures --------------------------------------------------------------------------------

WILD = (
    "User-agent: *\nDisallow: /*/tree/\nDisallow: /*.atom$\nDisallow: /*/raw/\nAllow: /*/raw/open\n"
)
OPEN = {"/", "/a/b", "/a/b.atom?all=1", "/a/raw/open"}
SHUT = {"/a/tree/main", "/a/b.atom", "/a/raw/x"}


class Stop(BaseException):
    """Ends a run in the middle, as a kill does."""


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Website]:
    source = Website(tmp_path)
    with source.serve(monkeypatch):
        source.put(*(OPEN | SHUT) - {"/"})
        source.robots = WILD
        yield source


def left_out(site: Website) -> set[str]:
    return {row["url"] for row in site.log("skipped") if row["reason"] == "robots.txt"}


def pages_of(site: Website) -> set[str]:
    """The pages that the last capture has itself."""
    text = (site.capture_dir / "data/web/pages/pages.jsonl").read_text(encoding="utf-8")
    pages = map(json.loads, text.splitlines()[1:])
    return {page["url"].removeprefix(site.origin) for page in pages}


def without_wildcards(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rules as Maruvan up to 0.5 read them: one with a wildcard fits nothing."""

    def earlier(status: int, body: bytes) -> Any:
        lines = (line for line in body.splitlines() if b"/*" not in line)
        return read_robots(status, b"\n".join(lines))

    monkeypatch.setattr(web_site_http, "read_robots", earlier)


def test_fr_net_06_a_wildcard_keeps_pages_out(site: Website) -> None:
    result = site.run()
    assert result.exit_code == 0, result.message
    assert set(site.asked) == OPEN and site.there() == OPEN
    assert left_out(site) == SHUT
    counted = {one["reason"]: one["count"] for one in site.manifest["coverage"]["skipped"]}
    assert counted["robots.txt"] == len(SHUT)


def test_fr_net_06_wildcards_and_the_parts_of_a_page(site: Website) -> None:
    """``pages`` leaves the parts of a page alone, ``all`` does not."""
    site.robots = "User-agent: *\nDisallow: /*.css$\n"
    site.pages["/parts/a.css"] = "p {}"
    site.within["/a/b"] = '<link rel="stylesheet" href="/parts/a.css">'
    site.run()
    assert "/parts/a.css" in site.asked
    site.asked.clear()
    site.network += "  robots_policy: all\n"
    site.run()
    assert "/parts/a.css" not in site.asked and left_out(site) == {"/parts/a.css"}


def dry_run(site: Website) -> RunResult:
    return run_project(RunRequest(path=site.file, storage_root=site.storage, dry_run=True))


def test_fr_net_06_a_start_url_that_a_wildcard_closes(site: Website) -> None:
    home, site.url = site.url, f"{site.origin}/a/tree/main"
    result = site.run()
    assert result.exit_code == ExitCode.USAGE
    assert "save_disallowed_seeds" in (result.message or "") and site.asked == []
    plan = dry_run(site).plan
    assert plan and any("robots.txt disallows the start URL" in one for one in plan["warnings"])
    # the start URL is saved when the user says so, and nothing else that is closed
    result = site.run(save_disallowed_seeds=True)
    assert result.exit_code == 0, result.message
    assert set(site.asked) == {"/a/tree/main", *OPEN}
    assert left_out(site) == SHUT - {"/a/tree/main"}
    site.url = home


def test_fr_net_06_a_resumed_capture_follows_the_rules_of_now(
    site: Website, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An earlier version queued pages that the site closes: they are not asked for."""
    process, one = Crawl._process, {"concurrency": 1}

    async def stopping(self: Crawl, frontier: Any, item: Any) -> None:
        if site.asked:  # the home page is saved, its links are in the queue
            raise Stop
        await process(self, frontier, item)

    with monkeypatch.context() as patch:
        without_wildcards(patch)
        patch.setattr(Crawl, "_process", stopping)
        with pytest.raises(Stop):
            site.run(**one)
    assert site.asked == ["/"]
    result = site.run(**one)
    assert result.exit_code == 0, result.message
    assert sorted(site.asked) == sorted(OPEN)  # each one once: the capture went on
    assert left_out(site) == SHUT and site.there() == OPEN


def test_fr_net_06_a_continued_capture_follows_the_rules_of_now(
    site: Website, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the earlier capture saved is not asked for again; what is closed now is no page."""
    options = {"concurrency": 1, "max_pages": 4}
    with monkeypatch.context() as patch:
        without_wildcards(patch)
        assert site.run(**options).exit_code == ExitCode.PARTIAL
    before = set(site.asked)
    assert len(before) == 4 and before & SHUT and OPEN - before
    site.asked.clear()
    result = site.run(concurrency=1, continue_partial=True)
    assert result.exit_code == 0, result.message
    assert set(site.asked) == OPEN - before
    assert left_out(site) == SHUT and pages_of(site) == OPEN
    # that the site closes a page does not say that it is gone
    assert site.events() == {"new": OPEN - before}


def test_fr_net_06_a_continued_capture_whose_start_is_closed_now(
    site: Website, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.url = f"{site.origin}/a/tree/main"
    with monkeypatch.context() as patch:
        without_wildcards(patch)
        assert site.run(concurrency=1, max_pages=2).exit_code == ExitCode.PARTIAL
    first = site.capture_dir
    result = site.run(concurrency=1, continue_partial=True)
    assert result.exit_code == ExitCode.USAGE and "robots.txt" in (result.message or "")
    # nothing is lost: the earlier capture is there, and a yes to the start URL goes on from it
    assert [path.name for path in first.parent.iterdir() if path.is_dir()] == [first.name]
    site.asked.clear()
    result = site.run(concurrency=1, continue_partial=True, save_disallowed_seeds=True)
    assert result.exit_code == 0, result.message
    assert "/a/tree/main" in site.there() and "/a/tree/main" not in site.asked


def test_fr_net_06_the_preview_of_a_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The feed is read page by page with a query, which a rule may close alone."""
    web = Preview(tmp_path)
    with web.serve(monkeypatch):
        web.put(1, 2, 3)
        for rule, closed in {"/s/*$": "", "/*?before=": "?before=1"}.items():
            web.robots = f"User-agent: *\nDisallow: {rule}\n"
            result = web.run()
            assert result.exit_code == ExitCode.USAGE
            assert f"{closed}; set network.robots_policy" in (result.message or "")
        web.robots = "User-agent: *\nDisallow: /*?q=\n"
        assert web.run().exit_code == 0
