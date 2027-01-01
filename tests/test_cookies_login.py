"""Cookies of a login from ``cookies.txt`` (FR-AUTH-12, ADR-0035)."""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import stat
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from maruvan_cli.app import app
from maruvan_core.cookies import StoredCookie, cookies_txt, ends_session, parse_cookies_txt
from maruvan_core.credentials import CREDENTIALS_ENV, CookieLogin, Credentials, CredentialStore
from maruvan_core.errors import AccessDenied, ConflictError, UsageError
from maruvan_core.http import HttpSession
from maruvan_core.plugin_api import credential_kinds
from maruvan_core.registry import discover_strategies
from maruvan_core.runner import RunRequest, run_project
from maruvan_strategies import file_http, web_site_http

SECRET = "sid-marker-51c0ffee"
RENEWED = "sid-marker-renewed-7788"
OTHER = "bank-marker-0badcafe"
FUTURE = int(time.time()) + 86_400
PAST = 1_000_000_000


def line(
    domain: str,
    name: str = "sid",
    value: str = SECRET,
    *,
    path: str = "/",
    secure: bool = False,
    expires: int | str = 0,
) -> str:
    subdomains = "TRUE" if domain.removeprefix("#HttpOnly_").startswith(".") else "FALSE"
    return "\t".join(
        (domain, subdomains, path, "TRUE" if secure else "FALSE", str(expires), name, value)
    )


def export(folder: Path, *lines: str, name: str = "cookies.txt") -> Path:
    path = folder / name
    path.write_text("\n".join(("# Netscape HTTP Cookie File", "", *lines, "")), encoding="utf-8")
    return path


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CredentialStore:
    monkeypatch.setenv(CREDENTIALS_ENV, str(tmp_path / "credentials"))
    return CredentialStore()


def test_fr_auth_12_cookies_txt_is_read_as_other_tools_write_it() -> None:
    text = "\r\n".join(
        (
            "\ufeff# HTTP Cookie File",
            "# a comment",
            "",
            line("#HttpOnly_.Example.org", value="a=b c", expires=FUTURE, secure=True),
            line("forum.example.org", "theme", "dark", expires=f"{FUTURE}.75", path="/f"),
            line("forum.example.org", "theme", "light", path="/f"),
            line("xn--e1afmkfd.xn--p1ai", "a", "1", expires=-1),
            line("пример.рф", "b", "2", expires=99999999999999),
            "forum.example.org\tFALSE\t/\tFALSE\t0\tempty",
            "forum.example.org FALSE / FALSE 0 spaces 1",
            line("forum.example.org", "bad", "x\x01y"),
            line("forum.example.org", "date", "x", expires="soon"),
        )
    )
    cookies, unreadable = parse_cookies_txt(text, "cookies.txt")
    by_name = {cookie.name: cookie for cookie in cookies}
    assert set(by_name) == {"sid", "theme", "a", "b", "empty"}
    sid = by_name["sid"]
    assert (sid.domain, sid.subdomains, sid.secure, sid.http_only) == (
        "example.org",
        True,
        True,
        True,
    )
    assert sid.value == "a=b c" and sid.expires == FUTURE
    assert by_name["theme"].value == "light" and by_name["theme"].expires is None
    assert by_name["a"].domain == by_name["b"].domain and by_name["a"].expires is None
    assert by_name["b"].expires == 253_402_300_799
    assert by_name["empty"].value == ""
    assert unreadable == [10, 11, 12]
    assert "a=b c" not in repr(sid)
    again, bad = parse_cookies_txt(cookies_txt(cookies), "copy")
    assert again == cookies and not bad

    with pytest.raises(UsageError, match="JSON"):
        parse_cookies_txt('[{"name": "sid"}]', "cookies.json")
    with pytest.raises(UsageError, match="separated with tabs"):
        parse_cookies_txt("example.org FALSE / FALSE 0 sid secret-value", "cookies.txt")


@pytest.mark.parametrize(
    ("domain", "subdomains", "host", "reaches"),
    [
        ("example.org", True, "example.org", True),
        ("example.org", True, "forum.example.org", True),
        ("example.org", False, "forum.example.org", False),
        ("forum.example.org", False, "example.org", False),
        ("example.org", True, "evilexample.org", False),
        ("example.org", True, "*.example.org", True),
        ("example.org", False, "*.example.org", False),
        ("a.example.org", False, "*.example.org", True),
        ("example.org", True, "*.wiki.example.org", True),
        ("example.net", True, "*.example.org", False),
    ],
)
def test_fr_auth_12_which_cookies_a_site_gets(
    domain: str, subdomains: bool, host: str, reaches: bool
) -> None:
    cookie = StoredCookie(domain, subdomains, "/", False, None, "sid", "x")
    assert cookie.reaches(host) is reaches


def test_fr_auth_12_only_the_cookies_of_the_named_sites_are_kept(
    store: CredentialStore, tmp_path: Path
) -> None:
    file = export(
        tmp_path,
        line("#HttpOnly_forum.example.org", expires=FUTURE),
        line(".example.org", "lang", "ru"),
        line("bank.example", "session", OTHER),
        line("mail.example.org", "session", OTHER),
    )
    with pytest.raises(UsageError, match="needs --host"):
        store.add_cookies("forum", file, [])
    done = store.add_cookies("forum", file, ["Forum.example.org"], ["web.site.http"])
    login = done.login
    assert (done.imported, done.ignored, done.unreadable_lines) == (2, 2, [])
    assert login.hosts == ["forum.example.org"]
    assert OTHER not in login.file.read_text()
    if os.name == "posix":
        assert stat.S_IMODE(login.path.stat().st_mode) == 0o700
        assert stat.S_IMODE(login.file.stat().st_mode) == 0o600
    shown = login.describe()
    assert (shown["cookies"], shown["expired"], shown["expires_at"]) == (2, 0, None)
    assert SECRET not in json.dumps(shown)
    assert store.strategies("cookies", "forum") == ["web.site.http"]
    assert [item.ref for item in store.cookie_logins()] == ["cookies:forum"]

    with pytest.raises(ConflictError, match="--replace"):
        store.add_cookies("forum", file, ["mail.example.org"])
    with pytest.raises(UsageError, match="no cookies for wiki"):
        store.add_cookies("forum", file, ["wiki.example.net"], replace=True)
    assert login.hosts == ["forum.example.org"], "a refused file changes nothing"
    store.add_cookies("forum", file, ["mail.example.org"], replace=True)
    assert SECRET not in login.file.read_text() and login.hosts == ["mail.example.org"]
    assert store.remove_cookies("forum") and not store.remove_cookies("forum")

    with pytest.raises(UsageError, match="have expired"):
        store.add_cookies("old", export(tmp_path, line("a.test", expires=PAST)), ["a.test"])
    assert not store.cookie_logins()


def test_fr_auth_12_strategies_that_take_a_login() -> None:
    """Only those whose requests all go through the HTTP session of the capture, and
    video.ytdlp, which gives yt-dlp the cookies of the named hosts only
    (test_fr_auth_11_cookies_go_only_to_their_sites)."""
    installed = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    taking = {name for name, cls in installed.items() if "cookies" in credential_kinds(cls)}
    wikis = {name for name in installed if name.startswith("wiki.")}
    assert wikis and taking == {"web.site.http", "file.http", "video.ytdlp", *wikis}


def login_of(store: CredentialStore, folder: Path, name: str, host: str, *lines: str) -> str:
    return store.add_cookies(name, export(folder, *lines), [host], replace=True).login.ref


def test_fr_auth_12_what_a_project_may_do_with_a_login(
    store: CredentialStore, tmp_path: Path
) -> None:
    ref = login_of(store, tmp_path, "forum", "forum.example.org", line(".example.org"))

    def ask(host: str = "forum.example.org", **options: Any) -> list[CookieLogin]:
        options = {"target_scheme": "https", **options}
        refs = options.pop("refs", (ref,))
        return Credentials(refs, store, target_host=host, **options).cookie_logins()

    assert [login.ref for login in ask()] == [ref]
    assert ask(refs=()) == []
    with pytest.raises(AccessDenied, match=r"only for forum\.example\.org.*about evil\.test"):
        ask("evil.test")
    with pytest.raises(AccessDenied, match="only for"):  # a neighbour of the same domain
        ask("www.example.org")
    with pytest.raises(UsageError, match="not sent: checks are off"):
        ask(unverified="checks are off")
    with pytest.raises(UsageError, match="without HTTPS"):
        ask(target_scheme="http", diverted=True)
    assert ask(diverted=True) and ask(target_scheme="http")
    with pytest.raises(UsageError, match="does not declare credentials:cookies"):
        ask(allowed=frozenset({"client_cert"}))
    with pytest.raises(AccessDenied, match=r"auth add cookies --label other .*--host HOST"):
        ask(refs=("cookies:other",))

    twin = login_of(store, tmp_path, "twin", "*.example.org", line(".example.org"))
    with pytest.raises(UsageError, match="for the same site"):
        ask(refs=(ref, twin))
    files = login_of(store, tmp_path, "files", "files.example.net", line("files.example.net"))
    assert [login.ref for login in ask(refs=(files, ref))] == [files, ref]

    login = store.cookie_login("forum")
    login.file.write_text(cookies_txt([StoredCookie("a.b", True, "/", True, PAST, "s", SECRET)]))
    with pytest.raises(AccessDenied, match="have expired") as error:
        ask()
    assert SECRET not in str(error.value)


def test_fr_auth_12_a_login_stays_on_its_sites(store: CredentialStore, tmp_path: Path) -> None:
    """The rules of cookies would send a cookie of .example.org to every subdomain."""
    seen: dict[str, str] = {}

    def answer(request: httpx.Request) -> httpx.Response:
        seen[str(request.url)] = request.headers.get("cookie", "")
        headers = {}
        if request.url.path == "/set":
            headers = {"set-cookie": f"new={request.url.host}; Domain=.example.org; Path=/"}
        return httpx.Response(200, headers=headers, content=b"ok")

    login_of(
        store,
        tmp_path,
        "forum",
        "forum.example.org",
        line(".example.org"),
        line("forum.example.org", "tls", "1", secure=True),
        line("forum.example.org", "имя".encode().hex(), "значение"),
        line("forum.example.org", "admin", "1", path="/admin"),
    )
    login = store.cookie_login("forum")

    async def visit(session: HttpSession, *urls: str) -> list[str]:
        return [seen[url] for url in urls if await session.fetch(url)]

    async def scenario() -> None:
        async with HttpSession(
            user_agent="t", transport=httpx.MockTransport(answer), cookie_logins=[login]
        ) as session:
            assert session.has_login("https://FORUM.example.org:8443/x")
            assert not session.has_login("https://www.example.org/")
            first, plain, admin = await visit(
                session,
                "https://forum.example.org/",
                "http://forum.example.org/",
                "https://forum.example.org/admin/users",
            )
            assert f"sid={SECRET}" in first and "tls=1" in first and "admin" not in first
            assert f"sid={SECRET}" in plain and "tls=1" not in plain
            assert "admin=1" in admin
            outside = ("https://www.example.org/", "https://a.forum.example.org/")
            assert await visit(session, *outside) == ["", ""]
            # what the site of the login sets stays there too, and the other way round
            await visit(session, "https://forum.example.org/set", "https://www.example.org/set")
            inside, neighbour = await visit(
                session, "https://forum.example.org/2", "https://wiki.example.org/2"
            )
            assert "new=forum.example.org" in inside and "new=www" not in inside
            assert neighbour == "new=www.example.org"
            session.save_cookies(tmp_path / "jar.lwp")
            saved = (tmp_path / "jar.lwp").read_text()
            assert "www.example.org" in saved
            assert SECRET not in saved and "new=forum" not in saved

        async with HttpSession(
            user_agent="t",
            transport=httpx.MockTransport(answer),
            host_overrides={"forum.example.org": "127.0.0.1"},
            cookie_logins=[login],
        ) as session:
            by_http, by_https = await visit(
                session, "http://forum.example.org/3", "https://forum.example.org/3"
            )
            assert by_http == "" and SECRET in by_https

    asyncio.run(scenario())


def test_fr_net_11_a_server_cookie_outside_ascii_is_sent_back() -> None:
    """``city=Москва`` of a site must not break the next request."""
    seen: list[bytes | None] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.headers.raw).get(b"Cookie"))
        return httpx.Response(200, headers=[(b"Set-Cookie", "city=Москва; Path=/".encode())])

    async def scenario() -> None:
        async with HttpSession(user_agent="t", transport=httpx.MockTransport(answer)) as session:
            await session.fetch("https://a.test/")
            await session.fetch("https://a.test/2")

    asyncio.run(scenario())
    assert seen == [None, "city=Москва".encode()]


@pytest.mark.parametrize(
    ("url", "ends"),
    [
        ("https://a.test/logout", True),
        ("https://a.test/user/logout/", True),
        ("https://a.test/users/sign_out", True),
        ("https://a.test/Account/LogOff.aspx", True),
        ("https://a.test/wp-login.php?action=logout&_wpnonce=1", True),
        ("https://a.test/index.php?action=logout;sesc=1", True),
        ("https://a.test/?logout=yes", True),
        ("https://a.test/index.php?option=com_users&task=user.logout", True),
        ("https://a.test/index.php?route=account%2Flogout", True),
        ("https://a.test/index.php?title=Special:UserLogout", True),
        ("https://a.test/wiki/%D0%A1%D0%BB%D1%83%D0%B6%D0%B5%D0%B1%D0%BD%D0%B0%D1%8F:"
         "%D0%97%D0%B0%D0%B2%D0%B5%D1%80%D1%88%D0%B5%D0%BD%D0%B8%D0%B5_"
         "%D1%81%D0%B5%D0%B0%D0%BD%D1%81%D0%B0", True),
        ("https://a.test/#/logout", True),
        ("https://a.test/app#!user?action=logout", True),
        ("https://a.test/help#logout", False),
        ("https://a.test/?title=Logout!", False),
        ("https://a.test/articles/how-to-log-out", False),
        ("https://a.test/blogout", False),
        ("https://logout.test/", False),
        ("https://a.test/login?next=/news", False),
        ("https://a.test/log-output.txt", False),
    ],
)  # fmt: skip
def test_fr_auth_12_links_that_log_out(url: str, ends: bool) -> None:
    assert ends_session(url) is ends


@dataclass
class Site:
    """A forum that opens with a session cookie; ``/logout`` ends the session."""

    server: ThreadingHTTPServer
    session: str = SECRET
    logouts: int = 0
    cookies: list[tuple[str, str, str]] = field(default_factory=list)
    """Host, path and ``Cookie`` of each request."""

    @property
    def port(self) -> int:
        return self.server.server_address[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


@pytest.fixture
def forum(monkeypatch: pytest.MonkeyPatch) -> Iterator[Site]:
    # a proxy of the system would take the requests to localhost
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")

    class Forum(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_HEAD(self) -> None:
            self.do_GET()

        def do_GET(self) -> None:
            cookie = self.headers.get("Cookie", "")
            site.cookies.append((self.headers["Host"].split(":")[0], self.path, cookie))
            headers = {"Content-Type": "text/html; charset=utf-8"}
            status, body = 200, "<title>Log in</title>Войдите"
            if self.path == "/robots.txt":
                status, body = 404, ""
            elif self.path == "/logout":
                site.logouts += 1
                site.session = ""
            elif self.path == "/pixel.png":
                headers["Content-Type"], body = "image/png", "png"
            elif not site.session or f"sid={site.session}" not in cookie:
                status = 403
            elif self.path == "/file.bin":
                headers["Content-Type"], body = "application/octet-stream", "members only"
            else:
                headers["Set-Cookie"] = f"seen={RENEWED}; Path=/"
                body = (
                    f"<title>Topic {self.path}</title><p>Для участников</p>"
                    "<a href='/logout'>Выйти</a> <a href='/topic/1'>1</a> <a href='/topic/2'>2</a>"
                    f"<img src='http://localhost:{site.port}/pixel.png'>"
                )
            data = body.encode()
            self.send_response(status)
            for name, value in {**headers, "Content-Length": str(len(data))}.items():
                self.send_header(name, value)
            self.end_headers()
            if self.command == "GET":
                self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Forum)
    site = Site(server)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield site
    server.shutdown()
    server.server_close()


def project(folder: Path, url: str, strategy: str, kind: str, credentials: str) -> Path:
    path = folder / f"{strategy}.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: forum\ntitle: Forum\ndescription: Members only.\n'
        f"target:\n  url: {url}\n  type: {kind}\n"
        + (f"credentials: [{credentials}]\n" if credentials else "")
        + f"strategy:\n  id: {strategy}\nnetwork:\n  per_host_rps: 200\n",
        encoding="utf-8",
    )
    return path


def capture(folder: Path, path: Path, strategy: Any) -> Path:
    result = run_project(
        RunRequest(
            path=path,
            storage_root=folder / "storage",
            strategies={strategy.id: strategy},
            http_backoff=0.01,
        )
    )
    assert result.exit_code == 0, result
    assert result.capture_dir is not None
    return result.capture_dir


def everything(folder: Path) -> bytes:
    """All bytes of a folder, WARC files unpacked."""
    found = []
    for item in sorted(folder.rglob("*")):
        if item.is_file():
            data = item.read_bytes()
            found.append(gzip.decompress(data) if item.suffix == ".gz" else data)
    return b"\n".join(found)


def test_fr_auth_12_a_site_is_crawled_with_the_login(
    store: CredentialStore, tmp_path: Path, forum: Site
) -> None:
    file = export(tmp_path, line("127.0.0.1"), line("bank.example", "session", OTHER))
    added = CliRunner().invoke(
        app,
        ["auth", "add", "cookies", "--label", "forum", "--file", str(file), "--host", "127.0.0.1"],
    )
    assert added.exit_code == 0, added.output
    assert "cookies:forum" in added.stdout and "other sites, left out: 1" in added.stderr
    assert "delete it" in added.stderr and SECRET not in added.output

    path = project(tmp_path, f"{forum.url}/", "web.site.http", "website", "cookies:forum")
    planned = CliRunner().invoke(
        app, ["run", str(path), "--dry-run", "--json", "--storage", str(tmp_path / "storage")]
    )
    assert planned.exit_code == 0, planned.output
    warnings = " ".join(json.loads(planned.stdout)["plan"]["warnings"])
    assert "made with a login" in warnings and "over http" in warnings

    root = capture(tmp_path, path, web_site_http.WebSiteHttp)
    assert forum.logouts == 0, "the link that logs out is not opened"
    pages = {p for host, p, cookie in forum.cookies if host == "127.0.0.1" and SECRET in cookie}
    assert {"/", "/topic/1", "/topic/2"} <= pages
    others = [cookie for host, _, cookie in forum.cookies if host == "localhost"]
    assert others and set(others) == {""}, "another host never gets the login"
    assert any(RENEWED in cookie for _, _, cookie in forum.cookies)

    saved = everything(tmp_path / "storage")
    assert "Для участников".encode() in saved
    for secret in (SECRET, RENEWED, OTHER):
        assert secret.encode() not in saved
    manifest = json.loads((root / "maruvan.json").read_text())
    assert manifest["environment"]["cookies"] == [
        {"credential": "cookies:forum", "hosts": ["127.0.0.1"]}
    ]
    assert "set-cookie" in manifest["environment"]["masked_headers"]
    assert b"maruvan-cookies: cookies:forum (127.0.0.1)" in saved
    skipped = next(root.rglob("skipped.tsv")).read_text()
    assert f"{forum.url}/logout" in skipped and "\tlogout" in skipped

    listed = CliRunner().invoke(app, ["auth", "list", "--json"])
    item = json.loads(listed.stdout)[0]
    assert item["credential"] == "cookies:forum" and item["last_used_at"] and item["cookies"] == 1


def test_fr_auth_12_without_a_login_the_link_is_a_page(
    store: CredentialStore, tmp_path: Path, forum: Site
) -> None:
    """The rule is for captures with imported cookies only: elsewhere nothing changes."""
    path = project(tmp_path, f"{forum.url}/logout", "web.site.http", "website", "")
    capture(tmp_path, path, web_site_http.WebSiteHttp)
    assert forum.logouts == 1


def test_fr_auth_12_a_file_for_members(store: CredentialStore, tmp_path: Path, forum: Site) -> None:
    url = f"{forum.url}/file.bin"
    login_of(store, tmp_path, "forum", "127.0.0.1", line("127.0.0.1"))
    root = capture(
        tmp_path, project(tmp_path, url, "file.http", "file", "cookies:forum"), file_http.FileHttp
    )
    assert b"members only" in everything(root) and SECRET.encode() not in everything(root)


def test_fr_auth_12_auth_commands(
    store: CredentialStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    file = export(tmp_path, line("forum.example.org", expires=FUTURE), "not a cookie")

    def run(*args: str) -> Any:
        return runner.invoke(app, ["auth", *args])

    base = ("add", "cookies", "--label", "forum", "--host", "forum.example.org")
    for args, message in (
        (base, "--file is required"),
        ((*base, "--file", str(tmp_path / "none.txt")), "is not a file"),
        ((*base, "--file", str(file), "--secret-stdin"), "cookies take only"),
        ((*base, "--file", str(file), "--strategy", "import.mail"), "it cannot use cookies"),
        (("add", "api_key", "--host", "a.test", "--file", str(file)), "--file is for cookies"),
        (("login", "cookies"), "auth add cookies"),
    ):
        result = run(*args)
        assert result.exit_code == 2 and message in " ".join(result.output.split()), result.output

    added = run(*base, "--file", str(file), "--strategy", "web.site.http", "--json")
    assert added.exit_code == 0, added.output
    document = json.loads(added.stdout)
    assert document["cookies"] == 1 and document["unreadable_lines"] == [4]
    assert document["project"] == {"credentials": ["cookies:forum"]}
    assert document["strategies"] == ["web.site.http"] and document["expires_at"]
    assert SECRET not in added.output

    shown = run("list")
    assert "cookies:forum  1 cookies, the last ends" in shown.stdout
    assert "only web.site.http" in shown.stdout and SECRET not in shown.output
    login = store.cookie_login("forum")
    login.file.write_text(cookies_txt([StoredCookie("a.b", True, "/", True, PAST, "s", SECRET)]))
    assert "cookies:forum  expired" in run("list").stdout

    removed = run("logout", "cookies:forum")
    assert removed.exit_code == 0 and "removed: cookies:forum" in removed.stdout
    assert not login.path.exists()
    assert run("logout", "cookies:forum").exit_code == 8
