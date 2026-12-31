"""Sites with mistakes and tricks that must not cost a crawl its pages: addresses that are not
addresses, damaged sitemaps, compressed robots.txt, links into the network of the user."""

from __future__ import annotations

import gzip
import json
import socket
import sys
import threading
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from maruvan_core.addresses import is_internal, names_internal
from maruvan_core.encoding import encode_url
from maruvan_core.hosts import readable_url
from maruvan_core.http import HttpSession
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_strategies.dupes import fingerprint
from maruvan_strategies.htmlparse import parse_html, parse_sitemap, parse_srcset
from maruvan_strategies.htmltree import parse as parse_tree
from maruvan_strategies.ignoresets import IgnoreRules, IgnoreSet

Answer = tuple[str, bytes, dict[str, str]]


@dataclass
class Site:
    """A server on 127.0.0.1; what it does not know is a page that names its own path."""

    port: int = 0
    answers: dict[str, Answer] = field(default_factory=dict)
    hits: Counter[str] = field(default_factory=Counter)

    def add(self, path: str, body: str | bytes, mime: str = "text/html", **headers: str) -> None:
        data = body.encode() if isinstance(body, str) else body
        self.answers[path] = (mime, data, {k.replace("_", "-"): v for k, v in headers.items()})

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


def _serve() -> tuple[Site, ThreadingHTTPServer]:
    site = Site()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            site.hits[self.path] += 1
            if self.path in ("/robots.txt", "/sitemap.xml") and self.path not in site.answers:
                self.send_error(404)
                return
            page = f"<title>{self.path}</title><p>{self.path}</p>".encode()
            mime, body, headers = site.answers.get(self.path, ("text/html", page, {}))
            self.send_response(int(headers.get("status", "200")))
            for name, value in {"Content-Type": mime, **headers}.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    site.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return site, server


@pytest.fixture
def site() -> Iterator[Site]:
    found, server = _serve()
    yield found
    server.shutdown()
    server.server_close()


@pytest.fixture
def router() -> Iterator[Site]:
    """Another server of the same computer: the device that a public page must not reach."""
    found, server = _serve()
    yield found
    server.shutdown()
    server.server_close()


def request(folder: Path, url: str, options: str = "", network: str = "") -> RunRequest:
    path = folder / "project.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: faults\ntitle: Faults\n'
        f"description: A site with mistakes.\ntarget:\n  url: {url}\n"
        f"network:\n  per_host_rps: 1000\n{network}"
        f"strategy:\n  id: web.site.http\n  options:\n    max_retries: 0\n{options}",
        encoding="utf-8",
    )
    return RunRequest(path=path, storage_root=folder / "storage", http_backoff=0)


def crawl(folder: Path, url: str, options: str = "", network: str = "") -> RunResult:
    return run_project(request(folder, url, options, network))


def saved(result: RunResult) -> set[str]:
    assert result.capture_dir, result.message
    index = result.capture_dir / "data/web/indexes/index.cdxj"
    lines = index.read_text(encoding="utf-8").splitlines()
    return {json.loads(line.split(" ", 2)[2])["url"] for line in lines}


def skipped(result: RunResult) -> dict[str, str]:
    assert result.capture_dir
    log = (result.capture_dir / "data/web/logs/skipped.tsv").read_text(encoding="utf-8")
    rows = [line.split("\t") for line in log.splitlines()[1:]]
    return {row[1]: row[3] for row in rows}


def warnings(result: RunResult) -> str:
    assert result.capture_dir
    log = (result.capture_dir / "data/logs/maruvan.jsonl").read_text(encoding="utf-8")
    events = map(json.loads, log.splitlines())
    return "\n".join(e["message"] for e in events if "warning" in (e.get("type"), e.get("level")))


# --- international host names (FR-CRW-01) ----------------------------------------------------


@pytest.mark.parametrize("host", ["пример.рф", "xn--e1afmkfd.xn--p1ai"])
def test_fr_crw_01_one_host_in_two_spellings(tmp_path: Path, site: Site, host: str) -> None:
    letters, ascii_ = f"http://пример.рф:{site.port}", f"http://xn--e1afmkfd.xn--p1ai:{site.port}"
    www = f"http://www.пример.рф:{site.port}"  # the same site too (FR-CRW-20)
    links = [f"{letters}/letters", f"{ascii_}/ascii", "/relative", f"{letters}/closed/x"]
    links.append(f"{www}/www")
    site.add("/robots.txt", f"Sitemap: {www}/карта.xml\n", "text/plain; charset=utf-8")
    site.add("/%D0%BA%D0%B0%D1%80%D1%82%D0%B0.xml", urlset(f"{www}/mapped"), "text/xml")
    site.add("/", "".join(f"<a href='{link}'>x</a>" for link in links), "text/html; charset=utf-8")
    result = crawl(
        tmp_path,
        f"http://{host}:{site.port}/",
        "    include: ['^http://пример\\.рф']\n    exclude: ['пример\\.рф:\\d+/closed/']\n",
        f"  host_overrides:\n    {host}: 127.0.0.1\n",
    )
    assert result.exit_code == 0, result.message
    paths = ("/", "/letters", "/ascii", "/relative", "/www", "/mapped")
    pages = {f"{ascii_}{path}" for path in paths}
    assert pages <= saved(result)
    assert not site.hits["/closed/x"]
    assert "out_of_scope" not in skipped(result).values()


def test_readable_url() -> None:
    url = "http://xn--e1afmkfd.xn--p1ai:8080/a?b=1"
    assert readable_url(url) == "http://пример.рф:8080/a?b=1"
    assert readable_url("http://example.org/xn--a") == "http://example.org/xn--a"
    assert readable_url("http://xn--\x7f/") == "http://xn--\x7f/"


# --- copies (FR-CRW-13) ----------------------------------------------------------------------


def test_fr_crw_13_gallery_is_not_a_trap(tmp_path: Path, site: Site) -> None:
    """Pages that differ only in the numbers of their links are not copies."""
    photos = [f"/photo/{100 + n}" for n in range(1, 51)]
    for page in range(5):
        shown = "".join(f"<a href='{link}'>photo</a>" for link in photos[page * 10 :][:10])
        pager = "".join(f"<a href='/gallery?page={n}'>{n}</a>" for n in range(5))
        site.add(f"/gallery?page={page}", f"<title>Gallery</title>{shown}{pager}")
    for link in photos:
        site.add(link, f"<title>Photo</title><img src='/img{link}.jpg'><a href='/gallery'>up</a>")
        site.add(f"/img{link}.jpg", link, "image/jpeg")
    result = crawl(tmp_path, f"{site.url}/gallery?page=0")
    assert result.exit_code == 0, result.message
    assert {f"{site.url}{link}" for link in photos} <= saved(result)


def test_fr_crw_13_what_tells_pages_apart() -> None:
    def page(url: str, *links: str) -> str | None:
        html = "".join(f"<a href='{link}'>1</a>" for link in links)
        return fingerprint(f"<p>Nothing on day 1</p>{html}", url, links)

    host = "http://s.org"
    # a calendar links to the days around, to today and to a counter of another site
    days = [
        page(
            f"{host}/cal?d={day}",
            f"{host}/cal?d={day - 1}",
            f"{host}/cal?d={day + 1}",
            f"{host}/cal?d=5",
            f"{host}/login?t={1717200000 + day}",
            f"http://share.org/to?u=cal%3Fd%3D{day}",
        )
        for day in (200, 201, 300)
    ]
    assert len(set(days)) == 1
    # one address in Cyrillic, one with an id, one of an image at another host
    for one, other in (
        (f"{host}/%D0%B0", f"{host}/%D0%B1"),
        (f"{host}/photo/5348271635", f"{host}/photo/5348271636"),
        ("http://cdn.org/1.jpg", "http://cdn.org/2.jpg"),
        (f"{host}/list?p=70", f"{host}/list?p=80"),
    ):
        assert page(f"{host}/list?p=1", one) != page(f"{host}/list?p=1", other)
    huge = "9" * 5000
    assert page(f"{host}/a/{huge}", f"{host}/a/1") != page(f"{host}/a/{huge}", f"{host}/a/2")


# --- links that are not addresses (FR-CRW-05) ------------------------------------------------


def test_bad_addresses_cost_only_themselves(tmp_path: Path, site: Site) -> None:
    bad = ["http://[::1/x", "http://ex.org:abc/", "//[bad/y"]
    links = "".join(f"<a href='{url}'>x</a><img src='{url}'>" for url in bad)
    site.add("/", f"{links}<style>a{{background:url(http://[::1/z)}}</style><a href='/css'>y</a>")
    site.add("/css", "<link rel=stylesheet href='/a.css'><a href='/moved'>z</a>")
    site.add("/a.css", "a{background:url(http://[::1/x)} b{background:url(/b.png)}", "text/css")
    site.add("/moved", "<base href='http://[::1/'><a href='/last'>z</a><p>the end</p>")
    result = crawl(tmp_path, f"{site.url}/")
    assert result.exit_code == 0, result.message
    assert {f"{site.url}{path}" for path in ("/", "/css", "/b.png", "/moved", "/last")} <= saved(
        result
    )
    assert "failed" not in json.dumps(result.manifest)


def test_text_after_a_bad_address_is_kept() -> None:
    assert parse_html("<a href='http://[::1/'>one</a> two", "http://a/").text == "one two"


# --- character references in attributes (FR-CRW-05) ------------------------------------------


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("?id=1&section=2&region=3&copy=4", "?id=1&section=2&region=3&copy=4"),
        ("?id=1&amp;section=2&#38;b=3", "?id=1&section=2&b=3"),
        ("?a=&times&b=&notit;", "?a=×&b=&notit;"),
        ("?a=1&lt;&copy;", "?a=1<©"),
    ],
)
def test_references_in_attributes(written: str, read: str) -> None:
    for quote in ("'", '"', ""):
        node = parse_tree(f"<p><a title='x > y' href={quote}{written}{quote}>z</a>").find("a")
        assert node is not None and node.get("href") == read
        assert node.get("title") == "x > y"
    links = parse_html(f"<a href='http://a.org/{written}'>z</a>", "http://a.org/").links
    assert links == [(encode_url(f"http://a.org/{read}"), "page")]


# --- robots.txt (FR-NET-06) ------------------------------------------------------------------


@pytest.mark.parametrize("packed", [False, True])
def test_fr_net_06_robots_that_is_packed_or_marked(
    tmp_path: Path, site: Site, packed: bool
) -> None:
    rules = f"\ufeffUser-agent: *\nDisallow: /secret/\nSitemap: {site.url}/map.xml\n".encode()
    if packed:
        site.add("/robots.txt", gzip.compress(rules), "text/plain", Content_Encoding="gzip")
    else:
        site.add("/robots.txt", rules, "text/plain")
    site.add("/map.xml", f"<urlset><url><loc>{site.url}/listed</loc></url></urlset>", "text/xml")
    site.add("/", "<a href='/secret/x'>x</a><a href='/open'>y</a>")
    result = crawl(tmp_path, f"{site.url}/")
    assert result.exit_code == 0, result.message
    assert not site.hits["/secret/x"]
    assert skipped(result)[f"{site.url}/secret/x"] == "robots.txt"
    assert {f"{site.url}/open", f"{site.url}/listed"} <= saved(result)


# --- sitemaps --------------------------------------------------------------------------------


def urlset(*urls: str) -> str:
    rows = "".join(f"<url><loc>{url}</loc></url>" for url in urls)
    return f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/x">{rows}</urlset>'


def test_sitemaps_with_mistakes() -> None:
    good = urlset("http://a/1", "http://a/2").encode()
    both = (["http://a/1", "http://a/2"], [])
    assert parse_sitemap(good) == both
    assert parse_sitemap(gzip.compress(good)) == both
    assert parse_sitemap(gzip.compress(good)[:-9]) == both
    assert parse_sitemap(b"\r\n " + good) == both
    assert parse_sitemap(good[:-30]) == (["http://a/1"], [])  # cut short
    assert parse_sitemap(urlset("http://a/?b=1&section=2&amp;c=3").encode()) == (
        ["http://a/?b=1&section=2&c=3"],
        [],
    )
    index = b"\n<sitemapindex>&<sitemap><loc><![CDATA[ http://a/m.xml?a&b ]]></loc></sitemap>"
    assert parse_sitemap(index) == ([], ["http://a/m.xml?a&b"])
    assert parse_sitemap(b"<urlset></urlset>") == ([], [])
    for other in (
        b"",
        b"<html><p>Not found",
        b"<rss><link>http://a/1</link></rss>",
        b"http://a/1\nhttp://a/2\n",
        b"\x1f\x8b broken",
    ):
        with pytest.raises(ValueError):
            parse_sitemap(other)


def test_sitemaps_that_cannot_be_read_are_named(tmp_path: Path, site: Site) -> None:
    at = site.url
    index = "<sitemapindex>{}</sitemapindex>"
    names = [f"{at}/all.xml", "http://[::1/x.xml", f"{at}/again.xml", f"{at}/round.xml"]
    names += [f"{at}/part-{n}.xml.gz" for n in range(12)]
    listed = "".join(f"<sitemap><loc>{url}</loc></sitemap>" for url in names)
    site.add("/robots.txt", f"Sitemap: {at}/all.xml\nSitemap: {at}/lost.xml\n", "text/plain")
    site.add("/again.xml", "", status="301", location="/all.xml")  # it was read
    site.add("/round.xml", "", status="301", location="/round.xml")
    site.add("/all.xml", index.format(listed), "text/xml")
    site.add("/lost.xml", "<p>moved</p>")
    for n in range(12):
        body = gzip.compress(urlset(f"{at}/listed/{n}").encode())
        site.add(f"/part-{n}.xml.gz", body, "application/x-gzip")

    plan = run_project(
        RunRequest(**{**vars(request(tmp_path, f"{at}/")), "dry_run": True})
    ).to_dict()
    broken = f"one in {at}/all.xml that is not an address"
    unread = f"could not be read: 3 ({broken}, {at}/lost.xml, {at}/round.xml)"
    assert unread in json.dumps(plan)
    site.hits.clear()

    result = crawl(tmp_path, f"{at}/")
    assert result.exit_code == 0, result.message
    assert {f"{at}/listed/{n}" for n in range(12)} <= saved(result)
    assert site.hits["/all.xml"] == 1  # an index that names itself
    assert unread in warnings(result)  # the usual /sitemap.xml is not named


# --- srcset (FR-CRW-05) ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "urls"),
    [
        ("a.png, b.png 2x", ["a.png", "b.png"]),
        ("a.png 1x,b.png 2x", ["a.png", "b.png"]),
        ("/w_3,h_2/a.png 300w, /w_6,h_4/a.png 600w", ["/w_3,h_2/a.png", "/w_6,h_4/a.png"]),
        ("a.png\t1x,\n b.png\n2x", ["a.png", "b.png"]),
        ("data:image/png;base64,AAAA 1x, b.png 2x", ["data:image/png;base64,AAAA", "b.png"]),
        (" , a.png,, b.png (x, y) 2x, c.png", ["a.png", "b.png", "c.png"]),
        ("a.png (x, y", ["a.png"]),
        ("", []),
        (" ,, ", []),
    ],
)
def test_fr_crw_05_srcset(value: str, urls: list[str]) -> None:
    assert parse_srcset(value) == urls


# --- the network of the user (FR-CRW-02) -----------------------------------------------------


def test_internal_addresses() -> None:
    for inside in ("127.0.0.1", "10.1.2.3", "192.168.1.1", "169.254.169.254", "::1", "fe80::1%en0"):
        assert is_internal(inside), inside
    assert is_internal("::ffff:127.0.0.1")
    for outside in ("93.184.216.34", "198.18.0.7", "2606:2800:220:1::1", "example.org", ""):
        assert not is_internal(outside), outside
    for host in ("localhost", "a.LOCALHOST.", "127.1", "0x7f000001", "2130706433", "[::1]"):
        assert names_internal(host), host
    for host in ("example.org", "localhost.org", "8.8.8.8", "пример.рф", "xn--p1ai", "cafe"):
        assert not names_internal(host), host


@pytest.mark.parametrize("public", [True, False])
def test_fr_crw_02_public_site_does_not_reach_the_network_of_the_user(
    tmp_path: Path, site: Site, router: Site, monkeypatch: pytest.MonkeyPatch, public: bool
) -> None:
    real = socket.getaddrinfo

    def resolve(host: Any, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else host
        return real("127.0.0.1" if name == "router.test" else host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    if public:
        monkeypatch.setattr(HttpSession, "_server_ip", lambda *args: "93.184.216.34")
    at = f"http://site.test:{site.port}"
    inside = [f"http://127.0.0.1:{router.port}/a.png", f"http://127.1:{router.port}/b.png"]
    named = f"http://router.test:{router.port}/c.png"
    site.add("/", "".join(f"<img src='{url}'>" for url in [*inside, named, "/own.png"]))
    result = crawl(tmp_path, f"{at}/", network="  host_overrides:\n    site.test: 127.0.0.1\n")
    assert result.exit_code == 0, result.message
    assert {f"{at}/", f"{at}/own.png"} <= saved(result)
    if public:
        assert not router.hits
        assert {skipped(result)[url] for url in [*inside, named]} == {"internal_address"}
    else:  # an intranet: its files may be on any of its hosts
        if sys.platform == "win32":
            inside.pop()  # it does not take 127.1 for an address
        assert {*inside, named} <= saved(result)


# --- ignore sets (FR-CRW-04) -----------------------------------------------------------------


def test_fr_crw_04_patterns_do_not_change_each_other() -> None:
    patterns = (
        "/(print|pdf)/",
        r"/([a-z]+)/\1/",
        r"(?P<year>\d{4})/(?P=year)",
        "(?i)/LOGIN",
        r"^https?://{seed_host}/(\w)/\1$",
        r"//пример\.рф/old/",
    )
    rules = IgnoreRules([IgnoreSet("mine", "", "", patterns)])
    rules.compile(["s.org"])
    for url in (
        "http://s.org/print/1",
        "http://s.org/x/news/news/",
        "http://s.org/2024/2024",
        "http://s.org/login",
        "http://s.org/a/a",
        "http://xn--e1afmkfd.xn--p1ai/old/1",
    ):
        assert rules.match(url) == "mine", url
    for url in ("http://s.org/PRINT/1", "http://s.org/news/print", "http://t.org/a/a"):
        assert rules.match(url) is None, url
