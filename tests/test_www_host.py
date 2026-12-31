"""A host with ``www.`` and without it is one site (FR-CRW-20): links and sitemaps that name
the other form are crawled at the host of the project, and a sitemap that has moved is read."""

from __future__ import annotations

import gzip
import json
import threading
from collections import Counter
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from databases import database
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.wacz import saved_address
from maruvan_strategies import web_site_http
from maruvan_strategies.web_site_http import LINK_RULES, Crawl, Frontier

BARE, WWW, SUB = "site.test", "www.site.test", "sub.site.test"
ONE = "    concurrency: 1\n    priority: [page]\n"
MAP = '<?xml version="1.0"?><{kind} xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{items}</{kind}>'


class Site(BaseHTTPRequestHandler):
    """Pages by host and path: a string is a page, a tuple is a status and a place to go to."""

    pages: dict[tuple[str, str], str | tuple[int, str]]
    hits: Counter[tuple[str, str]]

    def do_GET(self) -> None:
        host = (self.headers["Host"] or "").partition(":")[0]
        self.hits[host, self.path] += 1
        found = self.pages.get((host, self.path), (404, ""))
        status, text = found if isinstance(found, tuple) else (200, found)
        body = b"" if isinstance(found, tuple) else text.encode()
        self.send_response(status)
        if status == 301:
            self.send_header("Location", text)
        kind = "application/xml" if self.path.endswith(".xml") else "text/html; charset=utf-8"
        self.send_header("Content-Type", "text/plain" if self.path == "/robots.txt" else kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def port() -> Iterator[int]:
    Site.pages, Site.hits = {}, Counter()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def page(title: str, *links: str) -> str:
    """Pages of different texts: a page like another one has its links left alone."""
    text = " ".join(f"{title}{n}" for n in range(40))
    anchors = "".join(f'<a href="{link}">{link}</a> ' for link in links)
    return f"<html><head><title>{title}</title></head><body>{text} {anchors}</body></html>"


def sitemap(*urls: str, index: bool = False) -> str:
    kind, item = ("sitemapindex", "sitemap") if index else ("urlset", "url")
    items = "".join(f"<{item}><loc>{url}</loc></{item}>" for url in urls)
    return MAP.format(kind=kind, items=items)


def project(tmp_path: Path, url: str, options: str = ONE) -> Path:
    path = tmp_path / "site.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: www-site\ntitle: Site\n'
        f"description: Two names of a site.\ntarget:\n  url: {url}\n"
        "network:\n  per_host_rps: 1000\n  per_host_connections: 4\n  host_overrides:\n"
        + "".join(f"    {host}: 127.0.0.1\n" for host in (BARE, WWW, SUB))
        + f"strategy:\n  id: web.site.http\n  options:\n{options}",
        encoding="utf-8",
    )
    return path


def run(path: Path, tmp_path: Path, **kwargs: Any) -> RunResult:
    storage = tmp_path / "storage"
    return run_project(RunRequest(path=path, storage_root=storage, http_backoff=0, **kwargs))


def crawl(tmp_path: Path, url: str, options: str = ONE) -> Path:
    result = run(project(tmp_path, url, options), tmp_path)
    assert result.exit_code == 0 and result.capture_dir, result.message
    return result.capture_dir


def saved(capture: Path) -> dict[str, str]:
    lines = (capture / "data/web/indexes/index.cdxj").read_text(encoding="utf-8").splitlines()
    rows = (json.loads(line.split(" ", 2)[2]) for line in lines)
    return {row["url"]: row["status"] for row in rows}


def left_out(capture: Path) -> dict[str, str]:
    lines = (capture / "data/web/logs/skipped.tsv").read_text(encoding="utf-8").splitlines()
    return {row[1]: row[3] for row in (line.split("\t") for line in lines[1:])}


@pytest.mark.parametrize(("own", "other"), [(BARE, WWW), (WWW, BARE)])
def test_fr_crw_20_links_and_sitemap_name_the_other_host(
    tmp_path: Path, port: int, own: str, other: str
) -> None:
    here, there = f"http://{own}:{port}", f"http://{other}:{port}"
    # the other host does not answer for the pages, as a name without a site of its own
    Site.pages |= {
        (own, "/"): page("home", f"{there}/linked", "/both", f"{there}/both", f"http://{SUB}:{port}/"),
        (own, "/sitemap.xml"): sitemap(f"{there}/listed", f"{there}/both"),
        **{(own, f"/{name}"): page(name) for name in ("linked", "both", "listed")},
    }  # fmt: skip
    capture = crawl(tmp_path, f"{here}/")
    pages = saved(capture)
    for name in ("", "linked", "both", "listed"):
        assert pages[f"{here}/{name}"] == "200", name
        assert Site.hits[own, f"/{name}"] == 1, name  # a page is not saved twice
    assert not [key for key in Site.hits if key[0] != own]
    assert left_out(capture) == {f"http://{SUB}:{port}/": "out_of_scope"}  # another site

    # the saved page has the link as it was: the reader is taken to the address that is saved
    web = capture / "data/web"
    assert saved_address(web, f"{there}/linked") == f"{here}/linked"
    assert saved_address(web, f"https://{other}:{port}/linked") == f"{here}/linked"
    assert saved_address(web, f"http://{SUB}:{port}/linked") is None


def test_fr_crw_20_redirect_to_the_other_host_is_followed(tmp_path: Path, port: int) -> None:
    here, there = f"http://{BARE}:{port}", f"http://{WWW}:{port}"
    Site.pages |= {
        (BARE, "/"): page("home", "/moved"),
        (BARE, "/moved"): (301, f"{there}/moved"),
        (WWW, "/moved"): page("moved", "next", f"{here}/moved"),
        (BARE, "/next"): page("next"),
    }
    pages = saved(crawl(tmp_path, f"{here}/"))
    # the target is saved where it is, and its links are those of a page of the site
    assert pages[f"{here}/moved"] == "301" and pages[f"{there}/moved"] == "200"
    assert pages[f"{here}/next"] == "200" and f"{there}/next" not in pages
    assert Site.hits[BARE, "/moved"] == Site.hits[WWW, "/moved"] == 1


def test_fr_crw_20_both_hosts_are_start_urls(tmp_path: Path, port: int) -> None:
    """A project that names both hosts takes each address as it is written."""
    here, there = f"http://{BARE}:{port}", f"http://{WWW}:{port}"
    Site.pages |= {
        (BARE, "/"): page("bare", "/one", f"{there}/two"),
        (WWW, "/"): page("www"),
        (BARE, "/one"): page("one"),
        (WWW, "/two"): page("two"),
    }
    pages = saved(crawl(tmp_path, f"{here}/", ONE + f"    seeds: ['{there}/']\n"))
    assert pages[f"{here}/one"] == pages[f"{there}/two"] == "200"
    assert f"{here}/two" not in pages


def test_fr_crw_20_prefix_and_exclude(tmp_path: Path, port: int) -> None:
    here, there = f"http://{BARE}:{port}", f"http://{WWW}:{port}"
    Site.pages |= {
        (BARE, "/news/"): page("news", f"{there}/news/1", f"{there}/news/2", f"{there}/about"),
        **{(BARE, path): page(path[1:]) for path in ("/news/1", "/news/2", "/about")},
    }
    options = ONE + "    scope: prefix\n    use_sitemaps: false\n    exclude: ['//www\\..*/2$']\n"
    capture = crawl(tmp_path, f"{here}/news/", options)
    pages = saved(capture)
    assert f"{here}/news/1" in pages
    assert f"{here}/about" not in pages  # not under the prefix
    assert f"{here}/news/2" not in pages  # a rule may name the address as the page has it
    assert set(left_out(capture).values()) == {"out_of_scope", "exclude"}


def test_fr_crw_20_files_of_the_other_host(tmp_path: Path, port: int) -> None:
    """A file of a page is fetched where the page has it, and is not of another site."""
    here, there = f"http://{BARE}:{port}", f"http://{WWW}:{port}"
    home = page("home") + f'<img src="{there}/a.gif"><img src="http://{SUB}:{port}/b.gif">'
    Site.pages |= {(BARE, "/"): home, (WWW, "/a.gif"): "GIF89a", (SUB, "/b.gif"): "GIF89a"}
    pages = saved(crawl(tmp_path, f"{here}/", ONE + "    external_requisites: false\n"))
    assert pages[f"{there}/a.gif"] == "200" and f"http://{SUB}:{port}/b.gif" not in pages


def test_fr_crw_12_dry_run_names_the_other_host(tmp_path: Path, port: int) -> None:
    Site.pages[BARE, "/"] = page("home")
    path = project(tmp_path, f"http://{BARE}:{port}/")
    result = run(path, tmp_path, dry_run=True)
    assert result.exit_code == 0 and result.plan
    rules = result.plan["rules"]
    assert rules["hosts"] == [f"{BARE}:{port}"] and rules["same_site"] == [f"{WWW}:{port}"]


def test_fr_crw_20_sitemap_that_has_moved(tmp_path: Path, port: int) -> None:
    """The sitemap in robots.txt and its parts name the other host, which does not answer, and
    are at other addresses of this one."""
    here, there = f"http://{BARE}:{port}", f"http://{WWW}:{port}"
    Site.pages |= {
        (BARE, "/robots.txt"): f"User-agent: *\nDisallow:\nSitemap: {there}/map.xml\n",
        (BARE, "/map.xml"): (301, "/moved.xml"),
        (BARE, "/moved.xml"): (301, f"{here}/sitemap.xml"),
        (BARE, "/sitemap.xml"): sitemap(f"{there}/part.xml", f"{there}/loop.xml", index=True),
        (BARE, "/part.xml"): (301, f"{here}/files/part.xml"),
        (BARE, "/loop.xml"): (301, f"{here}/loop.xml"),
        (BARE, "/files/part.xml"): sitemap(f"{there}/listed"),
        (BARE, "/"): page("home"),
        (BARE, "/listed"): page("listed"),
    }
    pages = saved(crawl(tmp_path, f"{here}/"))
    assert pages[f"{here}/listed"] == "200"
    assert pages[f"{here}/part.xml"] == "301" and pages[f"{here}/files/part.xml"] == "200"
    # the usual place is where the sitemap of robots.txt leads: it is read once
    assert {Site.hits[BARE, path] for path in ("/sitemap.xml", "/part.xml", "/loop.xml")} == {1}
    assert not [key for key in Site.hits if key[0] == WWW]


def test_fr_crw_20_start_url_redirects_to_the_other_host(tmp_path: Path, port: int) -> None:
    """Then both forms are known, and the pages of the sitemap are asked for where they are."""
    here, there = f"http://{BARE}:{port}", f"http://{WWW}:{port}"
    paths = ("/", "/sitemap.xml", "/listed")
    Site.pages |= {(BARE, path): (301, there + path) for path in paths}
    Site.pages |= {
        (WWW, "/"): page("home"),
        (WWW, "/sitemap.xml"): sitemap(f"{there}/listed"),
        (WWW, "/listed"): page("listed"),
    }
    capture = crawl(tmp_path, f"{here}/")
    pages = saved(capture)
    assert pages[f"{here}/"] == "301" and pages[f"{there}/listed"] == "200"
    assert f"{here}/listed" not in pages and left_out(capture) == {}
    assert Site.hits[WWW, "/listed"] == Site.hits[WWW, "/sitemap.xml"] == 1


def test_fr_crw_20_interrupted_capture_of_an_earlier_version(
    tmp_path: Path, port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resumed capture takes the addresses that the rules before left out."""
    here, there = f"http://{BARE}:{port}", f"http://{WWW}:{port}"
    Site.pages |= {
        (BARE, "/robots.txt"): f"User-agent: *\nDisallow:\nSitemap: {here}/map.xml\n",
        (BARE, "/map.xml"): sitemap(f"{there}/listed"),
        (BARE, "/"): page("home", f"{there}/linked", "/last"),
        **{(BARE, f"/{name}"): page(name) for name in ("listed", "linked", "last")},
    }

    class Stop(BaseException):
        """Ends a run in the middle, as a kill does."""

    follow = Crawl._follow

    def stopping(self: Crawl, frontier: Frontier, item: Any, *args: Any) -> None:
        if item.url.endswith("/last"):
            raise Stop
        follow(self, frontier, item, *args)

    path = project(tmp_path, f"{here}/")
    with monkeypatch.context() as patch:
        patch.setattr(web_site_http, "LINK_RULES", LINK_RULES - 1)
        patch.setattr(Crawl, "home", lambda self, url: url)
        patch.setattr(Crawl, "_follow", stopping)
        with pytest.raises(Stop):
            run(path, tmp_path)
    [partial] = (tmp_path / "storage").glob("collections/*/projects/*/captures/*.partial")
    with database(partial / ".tmp/frontier.sqlite") as db:
        lost = {row[0] for row in db.execute("SELECT url FROM offsite")}
    assert lost == {f"{there}/listed", f"{there}/linked"}

    result = run(path, tmp_path)
    assert result.exit_code == 0 and result.capture_dir, result.message
    pages = saved(result.capture_dir)
    assert {pages[f"{here}/{name}"] for name in ("listed", "linked", "last")} == {"200"}
    assert Site.hits[BARE, "/"] == Site.hits[BARE, "/map.xml"] == 1  # nothing is asked again
    assert not [url for url in left_out(result.capture_dir) if url.startswith(there)]


def test_fr_crw_20_continued_capture_knows_a_moved_sitemap(tmp_path: Path, port: int) -> None:
    """The pages of a moved sitemap are taken from the capture before, not downloaded again."""
    here, there = f"http://{BARE}:{port}", f"http://{WWW}:{port}"
    names = [f"n{number}" for number in range(4)]
    Site.pages |= {
        (BARE, "/robots.txt"): f"User-agent: *\nDisallow:\nSitemap: {there}/map.xml\n",
        (BARE, "/map.xml"): (301, f"{here}/files/map.xml"),
        (BARE, "/files/map.xml"): sitemap(*(f"{there}/{name}" for name in names)),
        (BARE, "/"): page("home"),
        **{(BARE, f"/{name}"): page(name) for name in names},
    }
    first = run(project(tmp_path, f"{here}/", ONE + "    max_pages: 3\n"), tmp_path)
    assert first.exit_code == 3 and first.capture_dir, first.message
    taken = [name for name in names if Site.hits[BARE, f"/{name}"]]
    assert len(taken) == 2

    capture = crawl(tmp_path, f"{here}/", ONE + "    continue_partial: true\n")
    assert capture != first.capture_dir
    pages = saved(capture)
    assert {pages[f"{here}/{name}"] for name in names} == {"200"}
    assert {Site.hits[BARE, f"/{name}"] for name in names} == {1}


def test_fr_crw_20_page_of_the_other_host_that_was_deleted(tmp_path: Path, port: int) -> None:
    """An address of an earlier capture is asked about as it is (FR-VER-04)."""
    here, there = f"http://{BARE}:{port}", f"http://{WWW}:{port}"
    Site.pages |= {
        (BARE, "/"): page("home", "/kept", "/moved"),
        (WWW, "/kept"): page("kept"),
        (WWW, "/moved"): page("moved"),
        **{(BARE, path): (301, f"{there}{path}") for path in ("/kept", "/moved")},
    }
    assert saved(crawl(tmp_path, f"{here}/"))[f"{there}/moved"] == "200"

    del Site.pages[BARE, "/moved"], Site.pages[WWW, "/moved"]
    Site.pages[BARE, "/"] = page("home", "/kept")
    capture = crawl(tmp_path, f"{here}/")
    with gzip.open(capture / "data/normalized/checked.jsonl.gz", "rt", encoding="utf-8") as file:
        lines = [json.loads(line) for line in file]
    assert [(line["native_id"], line["state"], line["reason"]) for line in lines] == [
        (f"{there}/moved", "gone", "status:404")
    ]
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    assert manifest["coverage"]["checked"] == []  # every known page has an answer
