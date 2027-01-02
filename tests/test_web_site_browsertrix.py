"""Strategy ``web.site.browsertrix``: Browsertrix Crawler in a container (ADR-0068).

The engine and the crawler are fakes (``container_fixture``). Maruvan asks a local server itself,
for robots.txt and for where the start URL leads; the host of the project has its address from
``network.host_overrides``, because ``localhost`` is another computer in a container.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest
from warcio.archiveiterator import ArchiveIterator

from bandwidth_fixture import Counted
from container_fixture import FakeEngine
from maruvan_core import __version__
from maruvan_core.containers import ENGINE_ENV
from maruvan_core.context import JobContext
from maruvan_core.events import Emitter
from maruvan_core.http import HttpSession
from maruvan_core.normalize import normalize_capture
from maruvan_core.plugin_api import ResourceCandidate
from maruvan_core.registry import discover_normalizers
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.tools import Tool
from maruvan_strategies.browsertrix import settings as settings_module
from maruvan_strategies.browsertrix import strategy as strategy_module
from maruvan_strategies.browsertrix.expressions import any_of, javascript
from maruvan_strategies.browsertrix.settings import Pace, Planner, resolver_rules
from maruvan_strategies.browsertrix.strategy import (
    WebSiteBrowsertrix,
    WebSiteBrowsertrixOptions,
    container_name,
)
from maruvan_strategies.external_tools import BROWSERTRIX
from maruvan_strategies.web_site_browser import WebSiteBrowser
from maruvan_strategies.web_site_http import WebSiteHttp, WebSiteHttpOptions
from wiki_servers import Reply, html_reply, serve_app

HOST = "site.example"
NETWORK = f"host_overrides: {{{HOST}: 127.0.0.1}}"
assert BROWSERTRIX.image is not None
IMAGE = BROWSERTRIX.image.reference


class Site:
    """A local server, of which Maruvan reads the first page and robots.txt."""

    def __init__(self, port: int, log: list[tuple[str, str, bytes]], answers: dict[str, Any]):
        self.url = f"http://{HOST}:{port}"
        self.log = log
        self.answers = answers

    @property
    def asked(self) -> list[str]:
        return [path for _, path, _ in self.log]


@pytest.fixture
def site() -> Iterator[Site]:
    answers: dict[str, Reply] = {"/": html_reply("<title>Home</title><div id=root></div>")}

    def app(method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        return answers.get(path, html_reply("<title>No such page</title>", 404))

    with serve_app(app) as (base, log):
        yield Site(urlsplit(base).port or 0, log, answers)


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeEngine:
    fake = FakeEngine(tmp_path)
    fake.has(IMAGE)
    monkeypatch.setenv(ENGINE_ENV, str(fake.path))
    monkeypatch.setattr(Tool, "terminate_grace", 4.0)
    return fake


def run(
    tmp_path: Path, url: str, options: str = "", network: str = NETWORK, **kwargs: Any
) -> RunResult:
    project = tmp_path / "site.yaml"
    project.write_text(
        'maruvan: "1.2"\nkind: project\nname: site\ntitle: Site\ndescription: A site.\n'
        f"target:\n  url: {url}\nnetwork: {{{network}}}\n"
        f"strategy:\n  id: web.site.browsertrix\n  options: {{{options}}}\n",
        encoding="utf-8",
    )
    kwargs.setdefault("events", Emitter())
    return run_project(RunRequest(path=project, storage_root=tmp_path / "storage", **kwargs))


def capture_of(result: RunResult, code: int = 0) -> Path:
    assert result.exit_code == code, result.message
    assert result.capture_dir is not None
    return result.capture_dir


def entities(capture: Path) -> dict[str, dict[str, Any]]:
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        found = [json.loads(line) for line in fh]
    return {urlsplit(one["url"]).path: one for one in found}


def manifest(result: RunResult) -> dict[str, Any]:
    assert result.manifest is not None
    return result.manifest


def settings(engine: FakeEngine, capture: Path) -> dict[str, Any]:
    text = (capture / "data/raw/browsertrix-crawler/settings.yaml").read_text(encoding="utf-8")
    found: dict[str, Any] = json.loads(text)
    return found


def option(call: list[str], name: str) -> str:
    return call[call.index(name) + 1]


def partial(tmp_path: Path) -> list[Path]:
    return list((tmp_path / "storage").rglob("*.tmp")) + list(
        (tmp_path / "storage").rglob("*.partial")
    )


def three(site: Site, **more: Any) -> list[dict[str, Any]]:
    return [
        {
            "url": f"{site.url}/",
            "title": "Home",
            "body": "<title>Home</title><div id=root></div>",
            "text": "Loading",
            "final": "Welcome. And what came with scrolling",
            "loads": [{"url": f"{site.url}/logo.png", "mime": "image/png", "body": "png"}],
        },
        {
            "url": f"{site.url}/about",
            "title": "About us",
            "body": "<title>App</title><div id=root></div>",
            "text": "Written by a script",
            **more,
        },
        {"url": f"{site.url}/report.pdf", "mime": "application/pdf", "body": "%PDF-1.4 report"},
    ]


# --- a whole capture ------------------------------------------------------------------------


def test_fr_str_02_a_site(tmp_path: Path, site: Site, engine: FakeEngine) -> None:
    engine.site(
        *three(site),
        {"url": f"{site.url}/gone", "title": "404", "status": 404, "body": "<h1>404</h1>"},
        {"url": f"{site.url}/dead", "title": "", "status": 0},
        {"url": "https://elsewhere.example/"},
    )
    result = run(tmp_path, f"{site.url}/")
    capture = capture_of(result)
    found = entities(capture)
    assert {path: one["kind"] for path, one in found.items()} == {
        "/": "page",
        "/about": "page",
        "/report.pdf": "file",
    }
    # the title and the text that the browser showed, the text as it was after the scrolling
    assert found["/about"]["title"] == "About us"
    assert found["/about"]["text"] == "Written by a script"
    assert found["/"]["text"] == "Welcome. And what came with scrolling"
    about = manifest(result)
    assert about["status"] == "complete"
    software = {one["name"]: one for one in about["software"]}
    assert software["browsertrix-crawler"]["image"] == IMAGE
    assert software["browsertrix-crawler"]["version"] == "1.15.6"
    assert software["docker"]["version"] == "29.8.2"
    assert about["coverage"]["skipped"] == [{"reason": "scope", "count": 1}]
    assert about["coverage"]["pages"] == {"failed": 2, "without_record": 0}
    assert about["stats"]["pages"] == 2 and about["stats"]["statuses"] == {"200": 3, "404": 1}
    lists = {path.name for path in (capture / "data/raw/browsertrix-crawler").iterdir()}
    assert lists == {"pages.jsonl", "extraPages.jsonl", "skippedPages.jsonl", "settings.yaml"}
    listed = (capture / "data/web/pages/pages.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["url"] for line in listed[1:]] == [
        f"{site.url}/",
        f"{site.url}/about",
        f"{site.url}/report.pdf",
    ]
    index = (capture / "data/web/indexes/index.cdxj").read_text(encoding="utf-8")
    assert "/logo.png" in index and "/gone" in index
    warcs = sorted((capture / "data/web/archive").iterdir())
    assert len(warcs) == 2
    with warcs[0].open("rb") as file:  # as the crawler wrote it
        first = next(iter(ArchiveIterator(file)))
        assert b"Browsertrix-Crawler 1.15.6" in first.raw_stream.read()


def test_fr_ent_07_the_entities_can_be_made_again(
    tmp_path: Path, site: Site, engine: FakeEngine
) -> None:
    engine.site(*three(site))
    capture = capture_of(run(tmp_path, f"{site.url}/"))
    before = entities(capture)
    normalize_capture(capture, discover_normalizers())
    assert entities(capture) == before


def test_fr_plg_04_it_says_that_it_runs_a_container() -> None:
    assert "needs_docker" in WebSiteBrowsertrix.capabilities
    assert WebSiteBrowsertrix.permissions == {"network", "docker"}  # and no login


def test_what_the_container_gets(tmp_path: Path, site: Site, engine: FakeEngine) -> None:
    engine.site(*three(site))
    result = run(
        tmp_path,
        f"{site.url}/",
        "concurrency: 4, max_bytes: 1GB, max_duration: 2h, max_pages: 50, max_depth: 3",
        f"{NETWORK}, per_host_rps: 1",
    )
    capture = capture_of(result)
    [call] = engine.runs
    assert option(call, "--pull") == "never"
    assert option(call, "--name") == container_name(manifest(result)["capture_id"])
    # the address of this computer is another one in the container
    assert option(call, "--add-host") == f"{HOST}:host-gateway"
    assert option(call, "--workers") == "4" and option(call, "--pageExtraDelay") == "4"
    assert option(call, "--sizeLimit") == "1000000000" and option(call, "--timeLimit") == "7200"
    assert option(call, "--diskUtilization") == "0"  # the tests turn the reserve off
    assert option(call, "--userAgentSuffix") == f"Maruvan/{__version__}"
    assert "--userAgent" not in call
    told = settings(engine, capture)
    assert told["pageLimit"] == 50 and told["depth"] == 3
    assert told["useRobots"] is True and told["robotsAgent"] == "Maruvan"
    assert told["scopeType"] == "custom" and told["saveState"] == "always"
    assert told["seeds"][0] == {"url": f"{site.url}/", "sitemap": True}
    # a container of an earlier run that was killed is removed before, and this one after
    removed = (engine.home / "removed").read_text().split()
    assert removed == [container_name(manifest(result)["capture_id"])] * 2


def test_fr_net_02_a_proxy_of_this_computer(
    tmp_path: Path, site: Site, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = context(tmp_path, {"proxy": "socks5://user:s3cr3t@127.0.0.1:1080"})
    monkeypatch.setattr(settings_module, "disk_share", lambda ctx: 90)
    opts = WebSiteBrowsertrixOptions()
    args, hosts, secrets = settings_module.arguments(
        job, opts, Pace(1, 1), "/crawls/x", public=False
    )
    assert option(args, "--proxyServer") == "socks5://user:s3cr3t@host.docker.internal:1080"
    assert hosts == {"host.docker.internal": "host-gateway"} and secrets == ["s3cr3t"]
    agent = {"user_agent": "Agent/1"}
    args, _, _ = settings_module.arguments(
        context(tmp_path, agent), opts, Pace(1, 1), "x", public=False
    )
    assert option(args, "--userAgent") == "Agent/1" and "--userAgentSuffix" not in args


@pytest.mark.parametrize("system", ["darwin", "linux"])
def test_fr_net_07_the_crawler_goes_through_the_gate(
    tmp_path: Path, site: Site, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch, system: str
) -> None:
    Counted(monkeypatch, tmp_path)
    monkeypatch.setattr(strategy_module, "sys", SimpleNamespace(platform=system))
    engine.site(*three(site))
    events: list[dict[str, Any]] = []
    capture_of(run(tmp_path, f"{site.url}/", events=Emitter(events.append)))
    [call] = engine.runs
    told = [e for e in events if "the bandwidth limit does not hold" in str(e.get("message"))]
    if system == "linux":
        # its container does not reach a port of 127.0.0.1: the user is told
        assert len(told) == 1 and "--proxyServer" not in call
        return
    assert told == []
    way = urlsplit(option(call, "--proxyServer"))
    assert way.scheme == "socks5" and way.hostname == "maruvan-gate" and way.password
    assert "maruvan-gate:host-gateway" in call
    assert way.password not in json.dumps(events)
    # the rules for the pages of a public site leave the gate alone
    assert "maruvan-gate" not in resolver_rules() and "*.internal" in resolver_rules()


# --- scope and rules ------------------------------------------------------------------------


def context(tmp_path: Path, network: dict[str, Any] | None = None) -> JobContext:
    return JobContext(
        project_id="p",
        capture_id="c",
        http=HttpSession(user_agent="Maruvan-test"),
        events=Emitter(),
        network=network or {},
        project_dir=tmp_path,
    )


def planner(tmp_path: Path, url: str, **options: Any) -> Planner:
    candidate = ResourceCandidate(
        candidate_id="c",
        resource_type="website",
        canonical_url=url,
        confidence=1.0,
        scope="site",
    )
    opts = WebSiteHttpOptions(**options)
    return Planner(context(tmp_path), candidate, opts, hash_routes=False)


@pytest.mark.parametrize(
    ("options", "inside", "outside"),
    [
        (
            {"scope": "host"},
            ["https://example.org/", "http://www.example.org/a?b=1", "https://example.org/x#/y"],
            ["https://a.example.org/", "https://example.org.evil.net/", "https://example.orgs/"],
        ),
        (
            {"scope": "domain"},
            ["https://example.org/", "https://a.b.example.org/c", "http://a.example.org:8080/"],
            ["https://notexample.org/", "https://evil.net/?u=https://example.org/"],
        ),
        (
            {"scope": "prefix"},
            ["https://example.org/docs/", "https://example.org/docs/a/b"],
            ["https://example.org/", "https://example.org/news/docs/"],
        ),
        (
            {"scope": "host", "include": ["/news/", r"\.pdf$"]},
            ["https://example.org/news/1", "https://example.org/files/a.pdf"],
            ["https://example.org/shop/", "https://evil.net/news/1"],
        ),
    ],
)
def test_the_scope_as_an_expression(
    tmp_path: Path, options: dict[str, Any], inside: list[str], outside: list[str]
) -> None:
    plan = planner(tmp_path, "https://example.org/docs/", **options)
    rules = [re.compile(pattern) for pattern in settings_module.included(plan)]
    for url in inside:
        assert any(rule.search(url) for rule in rules), url
    for url in outside:
        assert not any(rule.search(url) for rule in rules), url


def test_what_is_left_out(tmp_path: Path) -> None:
    plan = planner(tmp_path, "https://example.org/", exclude=["новости", "/shop/"])
    rules = [re.compile(one) for one in settings_module.excluded(plan, hash_routes=True)]
    assert len(rules) < 8  # the crawler makes them anew for each start URL

    def out(url: str) -> bool:
        return any(rule.search(url) for rule in rules)

    assert out("https://example.org/shop/1")
    assert out("https://example.org/%D0%BD%D0%BE%D0%B2%D0%BE%D1%81%D1%82%D0%B8/")
    assert out("https://example.org/a/a/a/b") and out("https://example.org/" + "x" * 3000)
    assert out("https://example.org/page#top") and not out("https://example.org/#/about")
    assert not out("https://example.org/about")


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        (r"(?P<y>\d{4})/(?P=y)", r"(?<y>\d{4})/\k<y>"),
        (r"(?i)Foo[a-z]", r"[fF][oO][oO][a-zA-Z]"),
        (r"\Aabc\Z", "^abc$"),
        ("a{,3}", "a{0,3}"),
        ("[]x]", r"[\]x]"),
        ("x(?#a note)y", "xy"),
        ("a+?b", "a+?b"),
        ("й", "(?:й|%D0%B9|%d0%b9)"),
    ],
)
def test_expressions_of_python_in_javascript(pattern: str, expected: str) -> None:
    assert javascript(pattern) == expected


@pytest.mark.parametrize(
    "pattern", ["a++", "(?>a)", "(?i:a)", "(a)(?(1)b|c)", "(", r"\Ba\N{DIGIT ONE}"]
)
def test_expressions_that_the_crawler_cannot_read(pattern: str) -> None:
    with pytest.raises(ValueError):
        WebSiteBrowsertrixOptions(exclude=[pattern])


def test_one_of_many_expressions() -> None:
    assert any_of(["a|b", "c"]) == "(?:a|b)|(?:c)"


def test_options_are_checked_as_in_the_other_crawls() -> None:
    for wrong in ({"ignore_sets": ["no-such"]}, {"crawl_profile": "no-such"}, {"goal": "text"}):
        with pytest.raises(ValueError):
            WebSiteBrowsertrixOptions.model_validate(wrong)


def test_fr_crw_02_the_network_of_the_user(tmp_path: Path) -> None:
    public = planner(tmp_path, "https://example.org/")
    made = settings_module.settings(public, WebSiteBrowsertrixOptions(), "https://example.org/")
    [argument] = made["extraChromeArgs"]
    rules = argument.removeprefix("--host-resolver-rules=").split(",")
    assert "MAP localhost ~NOTFOUND" in rules
    inner = planner(tmp_path, "http://192.168.1.5/")
    assert "extraChromeArgs" not in settings_module.settings(
        inner, WebSiteBrowsertrixOptions(), "http://192.168.1.5/"
    )

    def blocked(host: str) -> bool:
        names = [rule.split()[1] for rule in resolver_rules().split(",")]
        return any(re.fullmatch(re.escape(n).replace(r"\*", ".*"), host) for n in names)

    for host in ("127.0.0.1", "10.1.2.3", "172.20.0.1", "192.168.1.1", "169.254.169.254", "::1"):
        assert blocked(host), host
    for host in ("100.64.0.9", "fd00::1", "host.docker.internal", "0.0.0.0"):
        assert blocked(host), host
    for host in ("10.media.example.org", "172.15.0.1", "100.63.1.1", "8.8.8.8", "0.cdn.a.com"):
        assert not blocked(host), host
    assert resolver_rules("10.0.0.5").startswith("EXCLUDE 10.0.0.5,")


def test_fr_crw_02_answers_of_the_network_are_told(
    tmp_path: Path, site: Site, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("maruvan_strategies.browsertrix.strategy.inside", lambda plan: False)
    page, *others = three(site)
    page["loads"] = [
        {"url": f"http://{host}/router.png", "mime": "image/png", "body": "x"}
        for host in ("192.168.1.1", "host.docker.internal")
    ]
    engine.site(page, *others)
    told: list[str] = []
    events = Emitter()
    monkeypatch.setattr(events, "warning", told.append)
    capture_of(run(tmp_path, f"{site.url}/", events=events))
    assert any("of this computer or of its network in the capture: 2" in one for one in told)
    [call] = engine.runs  # the names that the engine gives the computer lead nowhere
    assert "host.docker.internal:255.255.255.255" in call
    assert "host.containers.internal:255.255.255.255" in call


def test_files_that_did_not_come_whole_are_told(
    tmp_path: Path, site: Site, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The crawler leaves them out of the WARC and says so only in its log."""
    home, about, report = three(site)
    cut = {"errorText": "net::ERR_CONTENT_LENGTH_MISMATCH", "type": "Script", "status": 200}
    home["lost"] = [
        ("Request failed", {**cut, "url": f"{site.url}/app.js?token=SECRET4242"}),
        ("Request failed", {**cut, "url": f"{site.url}/app.js?token=SECRET4242"}),
        ("Failed to load response body", {"url": f"{site.url}/stuck.js", "message": "closed"}),
        # it came with the next page
        ("Request failed", {**cut, "url": f"{site.url}/later.css"}),
        # a page that could not be opened is counted as a page
        ("Request failed", {**cut, "url": f"{site.url}/gone"}),
        (
            "Async fetch: skipping, possible response size mismatch",
            {"url": f"{site.url}/film.mp4", "size": 16384, "expected": 50_000_000},
        ),
        ("Skipping Link; not in scope", {"url": "https://elsewhere.example/"}),
    ]
    about["loads"] = [{"url": f"{site.url}/later.css", "mime": "text/css", "body": "a{}"}]
    engine.site(home, about, report, {"url": f"{site.url}/gone", "status": 0})
    told: list[str] = []
    events = Emitter()
    monkeypatch.setattr(events, "warning", told.append)
    result = run(tmp_path, f"{site.url}/", events=events)
    capture_of(result)
    made = manifest(result)
    assert made["coverage"]["skipped"] == [
        {"reason": "failed:net::ERR_CONTENT_LENGTH_MISMATCH", "count": 1},
        {"reason": "failed:network", "count": 1},
        {"reason": "unfinished", "count": 1},
    ]
    assert made["coverage"]["pages"]["failed"] == 1 and made["stats"]["errors"] == 3
    [warning] = [one for one in told if "did not get whole" in one]
    assert "have them: 3, such as" in warning and "/stuck.js" in warning
    assert "token=<masked>" in warning and "SECRET4242" not in warning


def test_fr_crw_02_the_proxy_of_this_computer_stays_reachable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module, "disk_share", lambda ctx: 90)

    def names(proxy: str) -> dict[str, str]:
        job = context(tmp_path, {"proxy": proxy})
        opts = WebSiteBrowsertrixOptions()
        return settings_module.arguments(job, opts, Pace(1, 1), "x", public=True)[1]

    assert names("socks5://127.0.0.1:1080")["host.docker.internal"] == "host-gateway"
    assert "gateway.docker.internal" not in names("http://gateway.docker.internal:3128")
    assert names("http://proxy.example:3128")["host.docker.internal"] == "255.255.255.255"


def test_adr_0006_robots(tmp_path: Path, site: Site, engine: FakeEngine) -> None:
    site.answers["/robots.txt"] = (
        200,
        {"Content-Type": "text/plain"},
        b"User-agent: *\nDisallow: /private\nCrawl-delay: 7\n",
    )
    engine.site(
        *three(site), {"url": f"{site.url}/private", "title": "No", "body": "x", "robots": True}
    )
    result = run(tmp_path, f"{site.url}/")
    assert manifest(result)["coverage"]["skipped"] == [{"reason": "robots", "count": 1}]
    [call] = engine.runs
    # the site names the time between two pages: one window, and that pause
    assert option(call, "--workers") == "1" and option(call, "--pageExtraDelay") == "7"
    refused = run(tmp_path, f"{site.url}/private")
    assert refused.exit_code == 2 and "robots.txt disallows" in str(refused.message)
    assert len(engine.runs) == 1  # nothing was started
    ignored = run(tmp_path, f"{site.url}/", network=f"{NETWORK}, robots_policy: ignore")
    assert settings(engine, capture_of(ignored))["useRobots"] is False


@pytest.mark.parametrize(
    ("network", "said"),
    [
        ("robots_policy: all", "robots_policy: all"),
        ("headers: {Accept-Language: ru}", "network.headers"),
        ("mask_cookies: always", "mask_cookies"),
        ("mask_headers: [X-Session]", "mask_headers"),
        ("ip_family: ipv6", "ip_family"),
    ],
)
def test_fr_agt_07_what_it_cannot_do_is_refused(
    tmp_path: Path, site: Site, engine: FakeEngine, network: str, said: str
) -> None:
    result = run(tmp_path, f"{site.url}/", network=f"{NETWORK}, {network}")
    assert result.exit_code == 2 and said in str(result.message)
    assert "web.site.browser" in str(result.message)
    assert not engine.runs


def test_an_address_of_this_computer_is_refused(
    tmp_path: Path, site: Site, engine: FakeEngine
) -> None:
    port = urlsplit(site.url).port
    result = run(tmp_path, f"http://localhost:{port}/", network="")
    assert result.exit_code == 2 and "host.docker.internal" in str(result.message)
    assert not engine.runs


def test_a_site_that_cannot_be_reached(
    tmp_path: Path, engine: FakeEngine, refused_port: int
) -> None:
    result = run(tmp_path, f"http://{HOST}:{refused_port}/")
    # by Maruvan itself, which checks the certificate too: the crawler does not
    assert result.exit_code == 8 and not engine.runs


# --- limits and ends ------------------------------------------------------------------------


def test_fr_job_16_limits(tmp_path: Path, site: Site, engine: FakeEngine) -> None:
    engine.site(*three(site))
    result = run(tmp_path, f"{site.url}/", "max_pages: 2")
    capture_of(result, 3)
    assert result.stopped_by_limit == {"option": "max_pages", "value": 2}
    for code, name in ((14, "max_bytes"), (15, "max_duration")):
        engine.site(*three(site), exit=code)
        result = run(tmp_path, f"{site.url}/")
        assert result.stopped_by_limit is not None, result.message
        assert result.stopped_by_limit["option"] == name
        assert manifest(result)["status"] == "partial"


@pytest.mark.parametrize(
    ("status", "code", "said"),
    [(403, 7, "refuses it"), (404, 8, "HTTP 404"), (0, 8, "cannot be opened")],
)
def test_fr_job_15_a_list_of_errors_is_no_copy(
    tmp_path: Path, site: Site, engine: FakeEngine, status: int, code: int, said: str
) -> None:
    engine.site({"url": f"{site.url}/", "title": "Denied", "status": status, "body": "no"})
    result = run(tmp_path, f"{site.url}/")
    assert result.exit_code == code and said in str(result.message), result.message
    assert result.capture_dir is None and not partial(tmp_path)


@pytest.mark.parametrize(
    ("code", "expected", "said"),
    [
        (2, 2, "every page was left out"),
        (10, 1, "crashed"),
        (11, 1, "stopped from outside"),
        (16, 1, "the disk is nearly full"),
        (18, 7, "refuses more requests"),
        (21, 8, "proxy"),
        (137, 1, "memory"),
        (17, 1, "exit code 17: Something broke (a reason)"),
    ],
)
def test_fr_job_07_how_it_can_end(
    tmp_path: Path, site: Site, engine: FakeEngine, code: int, expected: int, said: str
) -> None:
    plan: dict[str, Any] = {"exit": code}
    if code == 17:
        plan["raw"] = engine_line("fatal", "Something broke", error="a reason")
    engine.site(*three(site), **plan)
    result = run(tmp_path, f"{site.url}/")
    assert result.exit_code == expected, result.message
    assert said in str(result.message), result.message


def engine_line(level: str, message: str, **details: Any) -> str:
    return json.dumps(
        {"logLevel": level, "context": "general", "message": message, "details": details}
    )


def test_an_engine_that_does_not_start_it(tmp_path: Path, site: Site, engine: FakeEngine) -> None:
    engine.site(
        engine_error="docker: Error response from daemon: mounts denied\n\n"
        "Run 'docker run --help' for more information"
    )
    result = run(tmp_path, f"{site.url}/")
    assert result.exit_code == 1 and "mounts denied" in str(result.message)


def test_fr_tool_07_without_the_image(tmp_path: Path, site: Site, engine: FakeEngine) -> None:
    engine.has()
    result = run(tmp_path, f"{site.url}/")
    assert result.exit_code == 4
    assert "maruvan tools install browsertrix-crawler" in str(result.message)
    assert not site.asked and not engine.runs


# --- interrupted captures -------------------------------------------------------------------


def test_fr_job_06_a_crawl_goes_on_from_its_queue(
    tmp_path: Path, site: Site, engine: FakeEngine
) -> None:
    engine.site(*three(site), exit=11, stop_after=1, torn=True)
    first = run(tmp_path, f"{site.url}/")
    assert first.exit_code == 1 and "run the same command again" in str(first.message)
    asked = len(site.asked)
    second = run(tmp_path, f"{site.url}/", "concurrency: 1, max_duration: 1h")
    capture = capture_of(second)
    before, after = engine.runs
    assert option(before, "--config") == "/crawls/settings.yaml"
    assert re.fullmatch(
        r"/crawls/collections/site/crawls/\d+-maruvan\.yaml", option(after, "--config")
    )
    assert option(after, "--workers") == "1" and option(after, "--timeLimit") == "3600"
    assert len(site.asked) == asked  # what was worked out stays
    assert set(entities(capture)) == {"/", "/about", "/report.pdf"}
    # the file that a kill cut is whole again
    assert manifest(second)["status"] == "complete"
    assert len(list((capture / "data/web/archive").iterdir())) == 3  # no empty file


def test_fr_job_06_without_a_saved_queue_it_starts_again(
    tmp_path: Path, site: Site, engine: FakeEngine
) -> None:
    engine.site(*three(site), exit=137, stop_after=1, no_state=True)
    assert run(tmp_path, f"{site.url}/").exit_code == 1
    engine.site(*three(site))
    capture = capture_of(run(tmp_path, f"{site.url}/"))
    assert option(engine.runs[1], "--config") == "/crawls/settings.yaml"
    assert set(entities(capture)) == {"/", "/about", "/report.pdf"}
    listed = (capture / "data/web/pages/pages.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(listed) == 4  # the first page once


def test_fr_job_13_a_cancelled_capture_ends_its_container(
    tmp_path: Path, site: Site, engine: FakeEngine
) -> None:
    engine.site(*three(site), hang=True)
    strategy = WebSiteBrowsertrix()
    original = strategy.run

    class Cancelled(WebSiteBrowsertrix):
        async def run(self, ctx: Any, candidate: Any, options: Any) -> Any:
            job = asyncio.ensure_future(original(ctx, candidate, options))
            for _ in range(600):
                await asyncio.sleep(0.05)
                log = ctx.package.path("logs/browsertrix-crawler.log")
                if log.is_file() and "waiting" in log.read_text(encoding="utf-8"):
                    break
            job.cancel()
            return await job

    with pytest.raises((asyncio.CancelledError, KeyboardInterrupt)):
        run(tmp_path, f"{site.url}/", strategies={Cancelled.id: Cancelled})
    assert (engine.home / "signals").read_text().split() == ["TERM"]
    (engine.home / "signals").unlink()
    engine.site(*three(site))
    capture = capture_of(run(tmp_path, f"{site.url}/"))
    assert "crawls/" in option(engine.runs[1], "--config")
    assert set(entities(capture)) == {"/", "/about", "/report.pdf"}


# --- the choice of the strategy -------------------------------------------------------------


def candidate(rendering: str | None, pages: int | None, kind: str = "website") -> ResourceCandidate:
    return ResourceCandidate(
        candidate_id="c",
        resource_type=kind,
        canonical_url="https://example.org/",
        confidence=1.0,
        scope="site",
        attributes={"rendering": rendering} if rendering else {},
        estimate={"pages": pages} if pages is not None else {},
    )


def scores(found: ResourceCandidate) -> dict[str, float]:
    made = {}
    for strategy in (WebSiteHttp(), WebSiteBrowser(), WebSiteBrowsertrix()):
        rating = strategy.assess(found).rating
        assert rating is not None
        made[strategy.id] = rating.score
    return made


def test_adr_0005_what_is_recommended(engine: FakeEngine) -> None:
    large = scores(candidate("javascript", 50_000))
    assert max(large, key=large.__getitem__) == "web.site.browsertrix"
    small = scores(candidate("javascript", 500))
    assert max(small, key=small.__getitem__) == "web.site.browser"
    static = scores(candidate(None, 50_000))
    assert max(static, key=static.__getitem__) == "web.site.http"
    assert min(static, key=static.__getitem__) == "web.site.browsertrix"
    engine.has()  # without the image the built-in crawl comes first, with a word about this one
    without = scores(candidate("javascript", 50_000))
    assert max(without, key=without.__getitem__) == "web.site.browser"
    told = WebSiteBrowsertrix().assess(candidate("javascript", 50_000)).warnings
    assert "maruvan tools status browsertrix-crawler" in told[0]["en"]


def test_only_a_large_site_asks_the_engine(engine: FakeEngine) -> None:
    for found in (candidate("javascript", 500), candidate(None, 50_000)):
        WebSiteBrowsertrix().assess(found)
    assert not engine.calls


def test_fr_str_05_a_dry_run(tmp_path: Path, site: Site, engine: FakeEngine) -> None:
    links = "".join(f"<url><loc>{site.url}/{n}</loc></url>" for n in range(3000))
    site.answers["/sitemap.xml"] = (
        200,
        {"Content-Type": "application/xml"},
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{links}</urlset>'.encode(),
    )
    result = run(tmp_path, f"{site.url}/", dry_run=True)
    assert result.exit_code == 0, result.message
    plan = result.plan or {}
    assert plan["estimate"]["pages"] == 3000
    assert plan["crawler"]["engine"] == {"name": "docker", "version": "29.8.2"}
    assert any("needs about 3 hours for 3000 pages" in one for one in plan["warnings"])
    engine.has()
    plan = run(tmp_path, f"{site.url}/", dry_run=True).plan or {}
    assert any("the capture cannot start yet" in one for one in plan["warnings"])
    assert not engine.runs


def test_pace() -> None:
    assert Pace.of({}, 2, 0.0) == Pace(2, 1)
    # whole seconds: the queue of the crawler takes no fraction
    assert Pace.of({"per_host_rps": 5}, 2, 0.0) == Pace(2, 1)
    assert Pace.of({}, 3, 0.0) == Pace(3, 2)
    assert Pace.of({"per_host_rps": 0.3}, 1, 0.0) == Pace(1, 4)
    assert Pace.of({"per_host_rps": 0.1}, 3, 0.0) == Pace(3, 30)
    assert Pace.of({}, 4, 0.2) == Pace(4, 2)
    assert Pace.of({}, 4, 2.5) == Pace(1, 3)
    assert Pace.of({}, 4, 100.0) == Pace(1, 30)
