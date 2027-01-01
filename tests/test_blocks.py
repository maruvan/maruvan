"""Refusals of a site and used-up API quotas (FR-JOB-15)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from jsonschema import Draft202012Validator

import maruvan_schemas
from gdrive_server import API_KEY, DriveConfig, Node, drive_endpoints, folder, serve_drive
from maruvan_core.catalog.db import Catalog
from maruvan_core.catalog.jobs import list_jobs
from maruvan_core.credentials import CredentialStore
from maruvan_core.errors import AccessDenied, Blocked, MaruvanError, QuotaExceeded
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import HttpSession, refusal
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import Storage
from maruvan_core.tools import ToolResult
from maruvan_strategies.gdrive import links
from maruvan_strategies.gdrive import storage as gd_storage
from maruvan_strategies.wordpress.wparc import Site as WordpressSite
from maruvan_strategies.wordpress.wparc import failure
from maruvan_strategies.yandex_disk.api import ApiResponse, raise_for
from wiki_servers import FakeMediaWiki, Reply, serve_app

WORDS = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "theta", "iota", "kappa", "lambda"]
WORDS += ["omega", "sigma", "rho", "tau"]
PAGES = 43  # /0 (the start page is /) to /42, each with three links to the next ones


@dataclass
class Site:
    """A site of ``PAGES`` pages in a tree; ``refuse`` tells which requests it refuses."""

    refuse: Callable[[str, int], int | None] = lambda path, count: None
    requests: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def answer(self, path: str) -> tuple[int, str]:
        with self.lock:
            self.requests.append(path)
            count = len(self.requests)
        status = self.refuse(path, count)
        if status is not None:
            return status, "<title>Forbidden</title><p>Access denied</p>"
        number = httpx.URL(path).path.strip("/")
        if number and not number.isdigit():
            return 404, "<title>Not found</title>"
        n = int(number or 0)
        children = "".join(f'<a href="/{c}">page</a> ' for c in (3 * n + 1, 3 * n + 2, 3 * n + 3))
        text = f"{WORDS[n % 14]} {WORDS[n // 14 % 14]} {WORDS[(n * 5 + 3) % 14]}"
        return 200, f"<title>{text}</title><p>{text}</p>" + (children if 3 * n + 3 < PAGES else "")


@contextmanager
def serve_site(site: Site) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            status, body = site.answer(self.path)
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.do_GET()

        do_PROPFIND = do_POST

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def write_project(
    tmp_path: Path,
    url: str,
    strategy: str = "web.site.http",
    options: str = "",
    *,
    network: str = "",
    extra: str = "",
) -> Path:
    path = tmp_path / "blocked.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: blocked\ntitle: Blocked\ndescription: Test.\n'
        f"target:\n  url: {url}\nnetwork:\n  per_host_rps: 1000\n{network}{extra}"
        f"strategy:\n  id: {strategy}\n" + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def run(
    path: Path, tmp_path: Path, events: list[dict[str, Any]] | None = None, **request: Any
) -> RunResult:
    return run_project(
        RunRequest(
            path=path,
            storage_root=tmp_path / "storage",
            events=Emitter(events.append if events is not None else None),
            http_backoff=0.0,
            force=True,
            **request,
        )
    )


def partials(tmp_path: Path) -> list[Path]:
    folder = Storage(tmp_path / "storage").project_dir("default", "blocked") / "captures"
    return sorted(folder.glob("*.partial")) if folder.exists() else []


def index(capture: Path) -> dict[str, list[str]]:
    """Statuses of each path in the index of a web capture."""
    found: dict[str, list[str]] = {}
    for line in (capture / "data/web/indexes/index.cdxj").read_text(encoding="utf-8").splitlines():
        entry = json.loads(line.split(" ", 2)[2])
        found.setdefault(httpx.URL(entry["url"]).path, []).append(entry["status"])
    return found


# --- classes -------------------------------------------------------------------------------


def test_fr_job_15_a_refusal_is_a_block_with_a_proxy_hint() -> None:
    for status in (403, 451):
        error = refusal("https://example.org/?token=abc", status)
        assert isinstance(error, Blocked) and error.exit_code == ExitCode.BLOCKED
        assert error.error_class == "blocked"
        assert "network.proxy" in str(error) and "abc" not in str(error)
        assert "try another one" in str(refusal("https://example.org/", status, proxied=True))
    assert "legal reasons" in str(refusal("https://example.org/", 451))
    limited = refusal("https://example.org/", 429)
    assert isinstance(limited, Blocked) and "proxy" not in str(limited)


def test_fr_job_15_a_login_that_is_refused_is_not_a_block() -> None:
    for error in (
        refusal("https://example.org/", 401),
        refusal("https://example.org/", 403, login=True),
    ):
        assert isinstance(error, AccessDenied) and error.exit_code == ExitCode.NEEDS_ACCESS
        assert "proxy" not in str(error)
    # a country is closed to a login too
    assert isinstance(refusal("https://example.org/", 451, login=True), Blocked)


def test_fr_job_15_a_quota_is_a_class_of_its_own() -> None:
    error = QuotaExceeded("used up")
    assert isinstance(error, Blocked)  # temporary: the partial capture is kept
    assert (error.exit_code, error.error_class) == (ExitCode.BLOCKED, "quota")
    names = {cls.error_class for cls in (MaruvanError, AccessDenied, Blocked, QuotaExceeded)}
    assert len(names) == 4


def test_fr_job_15_the_session_knows_its_proxy() -> None:
    assert "try another one" in str(
        HttpSession(user_agent="t", proxy="http://127.0.0.1:9").refusal("https://e.org/", 403)
    )


# --- a file and the result of a run ---------------------------------------------------------


@pytest.mark.parametrize("status", [403, 451])
def test_fr_job_15_the_class_reaches_the_result_the_events_and_the_job(
    tmp_path: Path, status: int
) -> None:
    events: list[dict[str, Any]] = []
    with serve_site(Site(refuse=lambda path, count: status)) as url:
        result = run(write_project(tmp_path, f"{url}/a.bin", "file.http"), tmp_path, events)
    assert result.exit_code == ExitCode.BLOCKED and "network.proxy" in (result.message or "")
    assert result.to_dict()["error_class"] == "blocked"
    [finished] = [e for e in events if e["event"] == "finished"]
    assert finished["data"] == {"error_class": "blocked"}
    Draft202012Validator(maruvan_schemas.load("event")).validate(finished)
    with Catalog.open(tmp_path / "storage") as catalog:
        [job] = list_jobs(catalog)
    assert job["error"] == {"class": "blocked", "message": result.message}
    assert not partials(tmp_path)  # nothing of the file came: there is nothing to continue


# --- a site ---------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [403, 451])
def test_fr_job_15_a_page_that_says_access_denied_is_not_a_capture(
    tmp_path: Path, status: int
) -> None:
    site = Site(refuse=lambda path, count: None if path.endswith((".txt", ".xml")) else status)
    with serve_site(site) as url:
        result = run(write_project(tmp_path, url), tmp_path)
    assert result.exit_code == ExitCode.BLOCKED and result.error_class == "blocked"
    assert "network.proxy" in (result.message or "")
    assert not partials(tmp_path)


def test_fr_job_15_a_site_that_asks_for_a_login_needs_access(tmp_path: Path) -> None:
    site = Site(refuse=lambda path, count: None if path.endswith((".txt", ".xml")) else 401)
    with serve_site(site) as url:
        result = run(write_project(tmp_path, url), tmp_path)
    assert result.exit_code == ExitCode.NEEDS_ACCESS and result.error_class == "access"


def test_fr_job_15_a_refused_robots_txt_is_not_a_rule_of_the_site(tmp_path: Path) -> None:
    with serve_site(Site(refuse=lambda path, count: 403)) as url:
        project = write_project(tmp_path, url)
        plan = run(project, tmp_path, dry_run=True).plan
        result = run(project, tmp_path)
    assert plan is not None and any("network.proxy" in w for w in plan["warnings"])
    assert result.exit_code == ExitCode.BLOCKED
    assert "robots_policy: ignore" in (result.message or "")
    assert not partials(tmp_path)


def test_fr_job_15_a_ban_in_the_middle_keeps_the_queue(tmp_path: Path) -> None:
    site = Site()
    site.refuse = lambda path, count: 403 if count > 12 else None
    with serve_site(site) as url:
        project = write_project(tmp_path, url)
        result = run(project, tmp_path)
        assert result.exit_code == ExitCode.BLOCKED and result.error_class == "blocked"
        assert "Run the same command later" in (result.message or "")
        assert "network.proxy" in (result.message or "")
        # the crawl stops asking a site that refuses it; a slow computer lets some more requests
        # out while it asks again for pages that opened, but never the whole site
        assert len(site.requests) < PAGES
        [partial] = partials(tmp_path)

        # the ban still holds, robots.txt is refused too: the queue must not be lost
        site.refuse = lambda path, count: 403
        site.requests.clear()
        again = run(project, tmp_path)
        assert again.exit_code == ExitCode.BLOCKED and len(site.requests) < 5
        assert partials(tmp_path) == [partial]

        site.refuse = lambda path, count: None
        done = run(project, tmp_path)
    assert done.exit_code == 0, done.message
    assert done.manifest and done.capture_dir and not partials(tmp_path)
    assert done.manifest["stats"]["pages"] == PAGES
    assert "403" not in done.manifest["stats"]["statuses"]
    # the answer that counts is the page, not the refusal that came before it
    statuses = index(done.capture_dir)
    assert all(statuses[f"/{n}"] == ["200"] for n in range(1, PAGES))
    assert {"reason": "blocked", "count": 1} not in done.manifest["coverage"]["skipped"]


def test_fr_job_15_a_new_proxy_continues_the_same_capture(tmp_path: Path) -> None:
    site = Site()
    site.refuse = lambda path, count: 403 if count > 12 else None
    with serve_site(site) as url:
        assert run(write_project(tmp_path, url), tmp_path).exit_code == ExitCode.BLOCKED
        [partial] = partials(tmp_path)
        site.refuse = lambda path, count: None
        site.requests.clear()
        # the local site is its own proxy: a request through one has the whole URL in its line
        done = run(write_project(tmp_path, url, network=f"  proxy: {url}\n"), tmp_path)
    assert done.exit_code == 0, done.message
    assert site.requests and all(line.startswith("http://") for line in site.requests)
    assert done.capture_dir and done.capture_dir.name == partial.name.removesuffix(".partial")
    assert not list(done.capture_dir.parent.glob("*.abandoned"))
    assert done.manifest and done.manifest["stats"]["pages"] == PAGES


def test_fr_job_15_a_ban_on_the_last_urls_is_seen_too(tmp_path: Path) -> None:
    last = {f"/{n}" for n in range(PAGES - 3, PAGES)}
    site = Site()
    banned: list[str] = []

    def refuse(path: str, count: int) -> int | None:
        if path in last or banned:
            banned.append(path)
            return 403
        return None

    site.refuse = refuse
    with serve_site(site) as url:
        project = write_project(tmp_path, url, options="    concurrency: 1\n")
        result = run(project, tmp_path)
    assert result.exit_code == ExitCode.BLOCKED, result.message
    assert len(partials(tmp_path)) == 1


def test_fr_job_15_closed_pages_do_not_stop_the_crawl(tmp_path: Path) -> None:
    """More pages in a row answer 403 than the threshold, the others go on opening."""
    closed = {f"/{n}" for n in range(4, 28)}
    site = Site(refuse=lambda path, count: 403 if path in closed else None)
    with serve_site(site) as url:
        result = run(write_project(tmp_path, url, options="    concurrency: 1\n"), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.manifest and result.manifest["stats"]["statuses"]["403"] == 9  # /4 … /12
    assert result.manifest["coverage"]["complete"] is True


def test_fr_job_15_a_limit_finishes_a_blocked_capture(tmp_path: Path) -> None:
    """A limit that is reached ends the capture with what is saved; the next one goes on."""
    site = Site()
    site.refuse = lambda path, count: 403 if count > 12 else None
    with serve_site(site) as url:
        assert run(write_project(tmp_path, url), tmp_path).exit_code == ExitCode.BLOCKED
        options = "    max_duration: 1s\n"
        project = write_project(tmp_path, url, options=options)
        # the limit counts from the start of a run: one that is over at once needs no request
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("maruvan_strategies.web_site_http.parse_duration", lambda value: 0.0)
            result = run(project, tmp_path)
    assert result.exit_code == ExitCode.PARTIAL, result.message
    assert result.manifest and not partials(tmp_path)
    assert result.manifest["coverage"]["stopped_by"] == "max_duration"


def test_fr_job_15_a_continued_capture_asks_again_for_refused_urls(tmp_path: Path) -> None:
    site = Site()
    site.refuse = lambda path, count: 403 if count > 12 else None
    with serve_site(site) as url:
        project = write_project(tmp_path, url, options="    max_pages: 20\n    concurrency: 1\n")
        first = run(project, tmp_path)
        assert first.exit_code == ExitCode.PARTIAL, first.message
        site.refuse = lambda path, count: None
        options = "    continue_partial: true\n"
        second = run(write_project(tmp_path, url, options=options), tmp_path)
    assert first.manifest and first.manifest["coverage"]["blocked_hosts"]
    assert "started to refuse" in (first.message or "")
    assert second.exit_code == 0, second.message
    assert second.manifest and "403" not in second.manifest["stats"]["statuses"]


# --- a quota --------------------------------------------------------------------------------


@pytest.fixture
def drive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[DriveConfig]:
    tree = folder(
        "1RootFolder000",
        "Archive",
        *(Node(f"1File{n:09d}", f"{n}.txt", body=b"%d" % n, mime="text/plain") for n in range(3)),
    )
    config = DriveConfig(tree)
    monkeypatch.setenv("MARUVAN_CREDENTIALS_DIR", str(tmp_path / "credentials"))
    monkeypatch.setenv("MARUVAN_CRED_GOOGLE", API_KEY)
    CredentialStore().bind_secret("api_key", "google", ["127.0.0.1"])
    monkeypatch.setattr(gd_storage, "RATE_LIMIT_WAIT", 0.0)
    with serve_drive(config) as url:
        monkeypatch.setattr(links, "ENDPOINTS", drive_endpoints(url))
        yield config


@pytest.mark.parametrize("reason", ["dailyLimitExceeded", "userRateLimitExceeded"])
def test_fr_job_15_a_used_up_api_quota_keeps_the_capture(
    tmp_path: Path, drive: DriveConfig, reason: str
) -> None:
    project = write_project(
        tmp_path,
        "https://drive.google.com/drive/folders/1RootFolder000",
        "cloud.gdrive.public",
        extra="credentials:\n  - api_key:google\n",
    )
    drive.quota_after, drive.quota_reason = 3, reason
    result = run(project, tmp_path)
    assert result.exit_code == ExitCode.BLOCKED and result.error_class == "quota"
    assert reason in (result.message or "") and "proxy" not in (result.message or "")
    assert API_KEY not in (result.message or "")
    assert len(partials(tmp_path)) == 1

    drive.quota_after = None
    result = run(project, tmp_path)
    assert result.exit_code == 0, result.message
    assert result.manifest and result.manifest["stats"]["files"] == 3


# --- other strategies -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("strategy", "path"),
    [
        ("wiki.mediawiki.api", "/w/api.php"),
        ("wiki.dokuwiki.api", "/doku.php"),
        ("wiki.wikijs.graphql", "/"),
        ("wiki.xwiki.api", "/"),
        ("wiki.confluence.api", "/"),
        ("feed.rss", "/feed.xml"),
        ("storage.s3.public", "/bucket/"),
        ("cloud.nextcloud.public", "/s/Share1234567"),
        ("telegram.channel.preview", "/channel"),
    ],
)
@pytest.mark.parametrize("status", [403, 451])
def test_fr_job_15_every_strategy_reports_a_block_at_the_start(
    tmp_path: Path, strategy: str, path: str, status: int
) -> None:
    with serve_site(Site(refuse=lambda path, count: status)) as url:
        result = run(write_project(tmp_path, url + path, strategy), tmp_path)
    assert result.exit_code == ExitCode.BLOCKED, result.message
    assert result.error_class == "blocked"
    assert f"HTTP {status}" in (result.message or "") and "network.proxy" in (result.message or "")


def test_fr_job_15_yandex_disk_tells_its_api_from_a_block() -> None:
    link = "https://disk.yandex.ru/d/Folder0000"
    denied = {"error": "DiskForbiddenError", "description": "Forbidden."}
    with pytest.raises(AccessDenied, match="DiskForbiddenError"):
        raise_for(ApiResponse("https://api.example/", 403, denied, {}), link)
    with pytest.raises(Blocked, match=r"network\.proxy"):
        raise_for(ApiResponse("https://api.example/", 403, None, {}), link)
    with pytest.raises(Blocked, match="legal reasons"):
        raise_for(ApiResponse("https://api.example/", 451, denied, {}), link)


@pytest.mark.parametrize(
    ("status", "login", "error"),
    [(401, False, AccessDenied), (403, True, AccessDenied), (403, False, Blocked)],
)
def test_fr_job_15_a_closed_wordpress_api(
    status: int, login: bool, error: type[MaruvanError]
) -> None:
    line = f"{status} Client Error: No for url: https://blog.example/wp-json/"
    result = ToolResult("wparc", 1, ExitCode.ERROR, "data/logs/wparc.log", (line,))
    found = failure(result, WordpressSite.from_url("https://blog.example/"), "ping", login=login)
    assert type(found) is error and "web.site.http" in str(found)
    assert ("network.proxy" in str(found)) == (error is Blocked)


def test_fr_job_15_a_wiki_that_names_a_missing_right_needs_access(tmp_path: Path) -> None:
    def private(method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        answer = {"message": "Forbidden", "statusCode": 403}
        return 403, {"Content-Type": "application/json"}, json.dumps(answer).encode()

    with serve_app(private) as (url, _log):
        project = write_project(tmp_path, f"{url}/rest/api/space", "wiki.confluence.api")
        result = run(project, tmp_path)
    assert result.exit_code == ExitCode.NEEDS_ACCESS and result.error_class == "access"


def test_fr_job_15_a_wiki_that_limits_requests_keeps_its_pages(tmp_path: Path) -> None:
    app = FakeMediaWiki()
    limited = {"on": True}

    def busy(method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        if limited["on"] and "revisions" in query.get("prop", ""):
            return 429, {"Content-Type": "text/html", "Retry-After": "0"}, b"slow down"
        return app(method, path, query, body)

    with serve_app(busy) as (url, _log):
        app.base = url
        options = "    history: false\n    files: false\n"
        project = write_project(tmp_path, f"{url}/w/api.php", "wiki.mediawiki.api", options)
        first = run(project, tmp_path)
        assert first.exit_code == ExitCode.BLOCKED and len(partials(tmp_path)) == 1
        limited["on"] = False
        second = run(project, tmp_path)
    assert second.exit_code == 0, second.message
    assert second.manifest and second.manifest["stats"]["pages"] == 4
