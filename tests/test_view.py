"""``maruvan view`` (FR-EXP-11, FR-VIEW-01..03, FR-VIEW-10..12): the WACZ made on the fly, the
two local servers, and in a real browser what a hostile saved page can reach (AC-21)."""

from __future__ import annotations

import base64
import gzip
import hashlib
import http.client
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, urlsplit

import pytest
from typer.testing import CliRunner
from warcio.statusandheaders import StatusAndHeaders
from warcio.warcwriter import WARCWriter

from browser_fixture import browser_available, open_browser
from mail_fixture import messages, write_mbox
from maruvan_cli.app import app
from maruvan_core import screenshots
from maruvan_core import viewer as viewer_module
from maruvan_core import wacz as wacz_module
from maruvan_core.errors import UsageError
from maruvan_core.events import Emitter
from maruvan_core.export import PACKAGE_ENTITIES
from maruvan_core.languages import Language
from maruvan_core.package import delete_tree
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.view_texts import local_time
from maruvan_core.viewer import Viewer, page_thumbnails, replay_assets
from maruvan_core.wacz import VirtualWacz, main_page, saved_address, search_pages
from maruvan_core.web import WebIndex
from warc_fixture import write_plain
from windows import make_link, set_clock

runner = CliRunner()
needs_browser = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")

SITE = {
    "/": (
        "text/html",
        "<title>Harbour museum</title><h1>Harbour museum</h1>"
        '<a href="/ships.html">ships</a> <a href="/письма.html">letters</a> '
        '<a href="/hostile.html">hostile</a> <a href="/leaving.html">leaving</a>'
        '<img src="/ship.svg">',
    ),
    "/ships.html": ("text/html", "<title>Ship models</title><h1>Ship models</h1>"),
    "/" + quote("письма.html"): (
        "text/html; charset=utf-8",
        "<title>Письма</title><h1>Письма</h1>",
    ),
    "/ship.svg": ("image/svg+xml", '<svg xmlns="http://www.w3.org/2000/svg"/>'),
}
HOSTILE = """<title>Hostile</title><h1>Hostile</h1>
<link rel="preconnect" href="{canary}"><link rel="prefetch" href="{canary}/prefetch">
<img src="{canary}/image"><iframe src="{canary}/frame"></iframe>
<script>
new Image().src = "{canary}/script-image";
try {{ navigator.sendBeacon("{canary}/beacon", "x"); }} catch (e) {{}}
try {{ new WebSocket("{canary}/socket".replace("http", "ws")); }} catch (e) {{}}
fetch("{canary}/fetch").catch(() => 0);
document.title = "Hostile ran";
</script>"""
LEAVING = """<title>Leaving</title><script>
try {{ window.open("{canary}/popup"); }} catch (e) {{}}
try {{ top.location = "{canary}/top"; }} catch (e) {{}}
</script>"""
"""wabac.js turns both into another saved page of the same frame."""


class _Site(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        pages: dict[str, tuple[str, str]] = self.server.pages  # type: ignore[attr-defined]
        mime, text = pages.get(self.path, ("text/plain", ""))
        data = text.encode()
        self.send_response(200 if self.path in pages else 404)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Canary:
    """A server that nobody should connect to."""

    def __init__(self) -> None:
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.socket.getsockname()[1]}"
        self.seen: list[bytes] = []
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        while True:
            try:
                connection, _ = self.socket.accept()
            except OSError:
                return
            with connection:
                connection.settimeout(0.5)
                try:
                    self.seen.append(connection.recv(200))
                except OSError:
                    self.seen.append(b"connected")


@pytest.fixture(scope="module")
def canary() -> Iterator[Canary]:
    server = Canary()
    yield server
    server.socket.close()


@pytest.fixture(scope="module")
def web(tmp_path_factory: pytest.TempPathFactory, canary: Canary) -> Iterator[Path]:
    """A capture of a small website with a hostile page."""
    tmp = tmp_path_factory.mktemp("view-web")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    server.pages = {  # type: ignore[attr-defined]
        **SITE,
        "/hostile.html": ("text/html", HOSTILE.format(canary=canary.url)),
        "/leaving.html": ("text/html", LEAVING.format(canary=canary.url)),
    }
    threading.Thread(target=server.serve_forever, daemon=True).start()
    project = tmp / "harbour.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: harbour\ntitle: "Harbour <museum>"\n'
        f"description: A test.\ntarget:\n  url: http://127.0.0.1:{server.server_port}/\n"
        "  type: website\nnetwork:\n  per_host_rps: 1000\nstrategy:\n  id: web.site.http\n",
        encoding="utf-8",
    )
    result = run_project(RunRequest(path=project, storage_root=tmp / "storage", events=Emitter()))
    server.shutdown()
    server.server_close()
    assert result.exit_code == 0 and result.capture_dir, result.message
    canary.seen.clear()
    yield result.capture_dir


def saved_site(capture: Path, manifest: Path, pages: dict[str, str | tuple[int, str]]) -> Path:
    """A capture with these answers: the text of a page, or its status and text. A text that
    comes twice is a ``revisit`` record the second time, as in a capture. The first page is
    the main one. A page that names windows-1251 is saved in it."""
    folder = capture / "data" / "web"
    (folder / "archive").mkdir(parents=True)
    shutil.copy(manifest, capture)
    index = WebIndex(folder)
    date = "2026-12-20T12:43:40Z"
    archive = folder / "archive" / "site.warc.gz"
    first: dict[str, str] = {}
    with archive.open("wb") as out:
        writer = WARCWriter(out, gzip=True, warc_version="WARC/1.1")
        for url, page in pages.items():
            status, text = page if isinstance(page, tuple) else (200, page)
            offset = out.tell()
            mime = "text/javascript" if ".js" in url else "text/html"
            answer = StatusAndHeaders(f"{status} -", [("Content-Type", mime)], "HTTP/1.1")
            body = text.encode("cp1251" if "charset=windows-1251" in text else "utf-8")
            digest = "sha1:" + base64.b32encode(hashlib.sha1(body).digest()).decode()
            original = first.setdefault(text, url)
            if original != url:
                record = writer.create_revisit_record(
                    url, digest=digest, refers_to_uri=original, refers_to_date=date,
                    http_headers=answer, warc_headers_dict={"WARC-Date": date},
                )  # fmt: skip
            else:
                record = writer.create_warc_record(
                    url, "response", io.BytesIO(body), http_headers=answer,
                    warc_headers_dict={"WARC-Date": date},
                )  # fmt: skip
            writer.write_record(record)
            index.add_record(
                url=url, warc_date=date, status=status, filename=archive.name, digest=digest,
                mime=mime if original == url else "warc/revisit",
                offset=str(offset), length=str(out.tell() - offset),
            )  # fmt: skip
            index.add_page(url=url, warc_date=date, title=None, status=status)
    index.write(title="Site", main_page=next(iter(pages)))
    return capture


@pytest.fixture(scope="module")
def two_schemes(web: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A capture whose main page is saved under https and the page it links to under http, as
    when the sitemap has http addresses and the crawl did not get to the others."""
    return saved_site(
        tmp_path_factory.mktemp("view-schemes") / web.name,
        web / "maruvan.json",
        {
            "https://harbour.example/": '<title>Harbour</title><a href="/ships.html#oak">ships</a>'
            ' <a href="/lost.html">lost</a>',
            "http://harbour.example/ships.html": '<title>Ships</title><h1 id="oak">Oak</h1>',
        },
    )


NEAR = """<title>Contents</title>
<a href="/menu.asp?/pushkin/letters">not saved</a>
<a href="/menu.asp?/pushkin&utm_source=mail">with a label</a>
<a href="/menu.asp?/copy">copy</a>
<a href="https://old.example/menu.asp?/gogol">other scheme</a>
<script src="/count.js?_=2"></script>"""
PLACE = """<a href="/book.html#@33" onclick="window.open(
this.href.replace('#', '?cmd=0&hash='), '_blank').focus(); return false">place</a>"""
"""The script asks the site for the place that the link names: that address is never saved."""
FRAMES = """<title>Library</title><frameset cols="30%,*">
<frame src="/lists/menu.asp?/pushkin" name="menu">
<frame src="/texts/intro.html" name="text"></frameset>"""
MENU = """<title>Menu of Pushkin</title>
<a href="../texts/poems.html" target="text">poems</a>
<a href="letters.html" target="text">letters</a>
<a href="/lost.html" target="text">lost</a>
<a href="/prose.html" target="text" onclick="return false">refused by the page</a>
<a href="#" onclick="parent.text.location = '/prose.html'; return false">script</a>
<a href="/prose.html" target="_top">whole</a>
<a href="/prose.html" target="_parent">parent</a>
<a href="/prose.html" target="_blank">window</a>
<a href="/prose.html" target="nobody">unknown</a>
<a href="../prose.html" onclick="window.open(this.href, '_blank').focus(); return false">popup</a>
<a href="#" onclick="window.open('../texts/poems.html', 'text').focus(); return false">beside</a>
PLACE
<img usemap="#map" width="40" height="40"
src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7">
<map name="map">
<area href="../texts/poems.html" target="text" shape="rect" coords="0,0,40,40"></map>"""


@pytest.fixture(scope="module")
def frames(web: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Viewer]:
    """A site of frames: links of its menu open in the frame beside it."""
    site = "http://old.example"
    capture = saved_site(
        tmp_path_factory.mktemp("view-frames") / web.name,
        web / "maruvan.json",
        {
            f"{site}/": FRAMES,
            f"{site}/lists/menu.asp?/pushkin": (300, MENU.replace("PLACE", PLACE)),
            # nobody clicked: this window stays closed, as in a browser
            f"{site}/texts/intro.html": "<title>Intro</title><h1>Intro</h1>"
            "<script>window.open('/prose.html')</script>",
            f"{site}/texts/poems.html": '<title>Poems</title><base href="/lists/" target="menu">'
            '<h1>Poems</h1><a href="index.html">index</a>',
            f"{site}/prose.html": f"<title>Prose</title><h1>Prose</h1>{PLACE}",
            f"{site}/book.html": '<title>Book</title><frameset cols="30%,*">'
            '<frame src="/lists/index.html" name="menu"><frame src="/book.html?cmd=2" name="text">'
            "</frameset>",
            f"{site}/book.html?cmd=2": '<title>Text of the book</title><p id="start">Start</p>'
            '<div style="height: 5000px"></div><a name="@33">Verse 33</a> '
            '<a href="/book.html#start" target="_top">to the start</a>'
            '<div style="height: 5000px"></div>',
            f"{site}/lists/index.html": "<title>Index</title><h1>Index</h1>",
            f"{site}/lists/letters.html": "<title>Letters</title><h1>Letters</h1>",
        },
    )
    with Viewer(capture) as viewer:
        yield viewer


@pytest.fixture(scope="module")
def mail(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A capture without a web copy."""
    tmp = tmp_path_factory.mktemp("view-mail")
    write_mbox(tmp / "mail.mbox", messages())
    project = tmp / "mail.yaml"
    project.write_text(
        'maruvan: "1.1"\nkind: project\nname: letters\ntitle: Letters\ndescription: A test.\n'
        "target:\n  path: mail.mbox\n  type: mail.archive\nstrategy:\n  id: import.mail\n",
        encoding="utf-8",
    )
    result = run_project(RunRequest(path=project, storage_root=tmp / "storage", events=Emitter()))
    assert result.exit_code == 0 and result.capture_dir, result.message
    return result.capture_dir


def get(
    url: str, method: str = "GET", headers: dict[str, str] | None = None
) -> tuple[http.client.HTTPResponse, bytes]:
    parts = urlsplit(url)
    connection = http.client.HTTPConnection(parts.netloc, timeout=10)
    try:
        path = f"{parts.path}?{parts.query}" if parts.query else parts.path
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        return response, response.read()
    finally:
        connection.close()


# --- the WACZ made on the fly (FR-VIEW-11) ------------------------------------------------


class Reader(io.RawIOBase):
    """The virtual file as one that ``zipfile`` can open."""

    def __init__(self, wacz: VirtualWacz) -> None:
        self.wacz, self.at = wacz, 0

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.at

    def seek(self, offset: int, whence: int = 0) -> int:
        self.at = offset + (0, self.at, self.wacz.size)[whence]
        return self.at

    def readinto(self, buffer: Any) -> int:
        data = b"".join(self.wacz.read(self.at, self.at + len(buffer)))
        buffer[: len(data)] = data
        self.at += len(data)
        return len(data)


def stored(wacz: VirtualWacz, archive: zipfile.ZipFile, name: str, size: int = -1) -> bytes:
    """A member as it is in the file: ``zipfile`` would miss its checksum."""
    info = archive.getinfo(name)
    start = info.header_offset
    header = b"".join(wacz.read(start, start + 30))
    start += 30 + int.from_bytes(header[26:28], "little") + int.from_bytes(header[28:30], "little")
    return b"".join(wacz.read(start, start + (info.file_size if size < 0 else size)))


def test_fr_view_11_virtual_wacz_is_the_web_folder(web: Path, tmp_path: Path) -> None:
    folder = web / "data" / "web"
    wacz = VirtualWacz(folder, tmp_path)
    with zipfile.ZipFile(Reader(wacz)) as archive:
        files = {p.relative_to(folder).as_posix(): p for p in folder.rglob("*") if p.is_file()}
        assert set(archive.namelist()) == set(files)
        for name, path in files.items():
            assert archive.getinfo(name).compress_type == zipfile.ZIP_STORED
            assert stored(wacz, archive, name) == path.read_bytes()
    whole = b"".join(wacz.read(0, wacz.size))
    assert len(whole) == wacz.size
    for start, end in ((0, 1), (10, 700), (wacz.size - 65, wacz.size), (333, 334), (5, 5)):
        assert b"".join(wacz.read(start, end)) == whole[start:end]
    assert not list(tmp_path.iterdir())  # nothing is copied


def test_fr_view_11_virtual_wacz_over_4_gib(tmp_path: Path) -> None:
    folder = tmp_path / "web"
    (folder / "archive").mkdir(parents=True)
    size = 5 * 1024**3
    with (folder / "archive" / "a.warc.gz").open("wb") as file:
        file.write(b"first")
        file.truncate(size)  # a sparse file: takes no space
    (folder / "archive" / "b.warc.gz").write_bytes(b"second")
    wacz = VirtualWacz(folder, tmp_path)
    with zipfile.ZipFile(Reader(wacz)) as archive:
        assert archive.getinfo("archive/a.warc.gz").file_size == size
        assert archive.getinfo("archive/b.warc.gz").header_offset > size
        assert stored(wacz, archive, "archive/a.warc.gz", 5) == b"first"
        assert stored(wacz, archive, "archive/b.warc.gz") == b"second"


def test_fr_view_11_large_site_gets_index_blocks_and_extra_pages(
    web: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wacz_module, "PLAIN_INDEX", 100)
    monkeypatch.setattr(wacz_module, "PLAIN_PAGES", 100)
    monkeypatch.setattr(wacz_module, "INDEX_BLOCK", 2)
    folder = web / "data" / "web"
    wacz = VirtualWacz(folder, tmp_path)
    with zipfile.ZipFile(Reader(wacz)) as archive:
        members = {name: stored(wacz, archive, name) for name in archive.namelist()}
    assert "indexes/index.cdxj" not in members
    index = (folder / "indexes" / "index.cdxj").read_bytes().replace(b"\r\n", b"\n")  # Windows
    blocks = members["indexes/index.cdx.gz"]
    assert gzip.decompress(blocks) == index
    meta, *entries = members["indexes/index.idx"].decode().splitlines()
    assert meta.startswith("!meta 0 ") and json.loads(meta[8:])["format"] == "cdxj-gzip-1.0"
    assert len(entries) == (len(index.splitlines()) + 1) // 2
    for number, entry in enumerate(entries):
        key, ts, data = entry.split(" ", 2)
        place = json.loads(data)
        block = gzip.decompress(blocks[place["offset"] : place["offset"] + place["length"]])
        assert block.splitlines() == index.splitlines()[number * 2 : number * 2 + 2]
        assert block.decode().startswith(f"{key} {ts} ")
    # the player loads one page at the start and reads the others when it searches
    short = [json.loads(line) for line in members["pages/pages.jsonl"].splitlines()]
    assert short[0]["format"] == "json-pages-1.0"
    assert [page["title"] for page in short[1:]] == ["Harbour museum"]
    assert members["pages/extraPages.jsonl"] == (folder / "pages" / "pages.jsonl").read_bytes()
    package = json.loads(members["datapackage.json"])
    listed = {r["path"]: r for r in package["resources"]}
    assert "indexes/index.cdxj" not in listed
    for name in ("indexes/index.cdx.gz", "indexes/index.idx", "pages/pages.jsonl"):
        assert listed[name]["hash"] == f"sha256:{hashlib.sha256(members[name]).hexdigest()}"
        assert listed[name]["bytes"] == len(members[name])
    digest = json.loads(members["datapackage-digest.json"])
    assert digest["hash"] == f"sha256:{hashlib.sha256(members['datapackage.json']).hexdigest()}"


def test_fr_view_12_search_of_pages(web: Path) -> None:
    folder = web / "data" / "web"
    url, ts = main_page(folder)
    assert urlsplit(url).path == "/" and len(ts) == 14
    everything = search_pages(folder)
    assert {p["title"] for p in everything["pages"]} == {
        "Harbour museum", "Ship models", "Письма", "Hostile", "Leaving"
    } and not everything["more"]  # fmt: skip
    for query in ("SHIP models", "ships.html", "models ship"):
        assert [p["title"] for p in search_pages(folder, query)["pages"]] == ["Ship models"]
    assert [p["title"] for p in search_pages(folder, "письма.html")["pages"]] == ["Письма"]
    assert search_pages(folder, "ship submarine") == {"pages": [], "more": False}
    first = search_pages(folder, limit=3)
    rest = search_pages(folder, offset=3, limit=3)
    assert first["more"] and not rest["more"]
    assert first["pages"] + rest["pages"] == everything["pages"]


def test_fr_view_10_other_scheme_of_a_saved_page(tmp_path: Path) -> None:
    index = WebIndex(tmp_path)

    def save(*urls: str) -> None:
        for url in urls:
            index.add_record(
                url=url, warc_date="2026-12-20T12:43:40Z", mime="text/html", status=200,
                digest="sha1:A", length="1", offset="0", filename="a.warc.gz",
            )  # fmt: skip

    paths = [f"/{'long/' * (n % 7)}{n}.html" for n in range(200)]
    save(*(f"http://a.example{path}" for path in paths))
    save("https://a.example/", "http://a.example/both", "https://a.example/both")
    save("http://a.example/Case", "http://www.a.example/www", "http://a.example/q?b=2&a=1")
    index.write(title="A", main_page=None)
    for path in (*paths, "/q?b=2&a=1"):
        assert saved_address(tmp_path, f"https://a.example{path}") == f"http://a.example{path}"
        assert saved_address(tmp_path, f"http://a.example{path}") == f"http://a.example{path}"
    assert saved_address(tmp_path, "http://a.example/") == "https://a.example/"
    assert saved_address(tmp_path, "https://a.example/both") == "https://a.example/both"
    # a link with what a crawl drops
    for link in ("1.html?utm_source=x", "q?b=2&utm_source=x&a=1&PHPSESSID=0123456789abcdef01234"):
        path = "long/1.html" if link.startswith("1") else "q?b=2&a=1"
        address = link.replace("1.html", "long/1.html")
        assert saved_address(tmp_path, f"https://a.example/{address}") == f"http://a.example/{path}"
    # a crawl takes the host with www. and without it for one site (FR-CRW-20)
    for link in ("https://a.example/www", "http://a.example/www", "https://www.a.example/www"):
        assert saved_address(tmp_path, link) == "http://www.a.example/www"
    assert saved_address(tmp_path, "https://www.a.example/both") == "https://a.example/both"
    assert saved_address(tmp_path, "https://www.a.example/Case") == "http://a.example/Case"
    # the same key in the index is not the same address
    for path in ("/case", "/q?a=1&b=2", "/none", "/zzz"):
        assert saved_address(tmp_path, f"https://a.example{path}") is None
    for url in ("", "a.example/", "ftp://a.example/", "https://[", "https://a.example:x/"):
        assert saved_address(tmp_path, url) is None
    assert saved_address(tmp_path / "nothing", "https://a.example/1.html") is None


@pytest.mark.parametrize(
    ("url", "near", "same"),
    [
        # the case of feb-web.ru: the query is the page
        ("/menu.asp?/pushkin/letters", "/menu.asp?/avvakum", False),
        ("/list?id=5", "/list?id=4", False),
        ("/list?id=5&page=2", "/list?id=5", False),
        ("/list?id=5", "/list?id=5&page=2", False),
        ("/list?q=Ab", "/list?q=aB", False),
        ("/view?file=a.pdf", "/view?file=b.pdf", False),
        ("/list?b=2&a=1", "/list?a=1&b=2", True),
        ("/list?q=%d1%8f", "/list?q=%D1%8F", True),
        # what a crawl drops from the links it follows
        ("/list?id=5&utm_source=x&fbclid=1", "/list?id=5", True),
        ("/list?id=5&PHPSESSID=0123456789abcdef0123456789", "/list?id=5", True),
        ("/list?id=5&ref=menu", "/list?id=5", True),
        ("/list?id=5&_=1700000000", "/list?id=5&_=1600000000", True),
        ("/list?id=5&_=letters", "/list?id=5&_=poems", False),
        # the path says it all
        ("/photo.jpg?v=2", "/photo.jpg?v=1", True),
        ("https://www.youtube.com/embed/x?autoplay=1", "https://www.youtube.com/embed/x?a", True),
        ("https://www.youtube.com/watch?v=x", "https://www.youtube.com/watch?v=y", False),
    ],
)
def test_fr_view_10_near_match_is_the_same_page(
    tmp_path: Path, url: str, near: str, same: bool
) -> None:
    index = WebIndex(tmp_path)
    index.write(title="A", main_page=None)
    url, near = (u if "://" in u else f"http://a.example{u}" for u in (url, near))
    assert saved_address(tmp_path, url, near, dropped=["ref"]) == (url if same else None)


# --- the servers (NFR-SEC-01, NFR-SEC-02) -------------------------------------------------


@pytest.fixture(scope="module")
def web_viewer(web: Path) -> Iterator[Viewer]:
    with Viewer(web, language="en") as viewer:
        yield viewer


def test_nfr_sec_01_requests_must_name_the_server_and_the_secret(web_viewer: Viewer) -> None:
    for server in (web_viewer.page, web_viewer.replay):
        assert server.socket.getsockname()[0] == "127.0.0.1"
        path = "" if server is web_viewer.page else "replay/"
        good = f"{server.base_url}{path}"
        response, _ = get(good)
        assert response.status == 200
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert "Access-Control-Allow-Origin" not in response.headers
        for host in ("evil.example", f"localhost:{server.server_port}", "127.0.0.1"):
            assert get(good, headers={"Host": host})[0].status == 421
        for origin in ("https://evil.example", "null"):
            assert get(good, headers={"Origin": origin})[0].status == 403
        for path in ("/", "/wrong/", f"/{server.secret}", f"/{server.secret[:-1]}/"):
            assert get(f"{server.origin}{path}")[0].status == 404
        assert get(good, method="POST")[0].status == 501
    assert web_viewer.page.secret != web_viewer.replay.secret
    # the page of one server is not on the other
    assert get(f"{web_viewer.replay.origin}/{web_viewer.page.secret}/")[0].status == 404
    # the server of saved pages is not allowed to ask the other one
    assert get(web_viewer.url, headers={"Origin": web_viewer.replay.origin})[0].status == 403


def test_fr_view_11_ranges(web_viewer: Viewer) -> None:
    replay = web_viewer.replay
    assert replay.wacz is not None
    url, size = f"{replay.base_url}{replay.wacz_name}", replay.wacz.size
    whole = b"".join(replay.wacz.read(0, size))
    response, body = get(url, "HEAD")
    assert (response.status, response.headers["Content-Length"], body) == (200, str(size), b"")
    for value, start, end in (
        ("bytes=0-", 0, size),
        ("bytes=5-9", 5, 10),
        ("bytes=-22", size - 22, size),
        (f"bytes={size - 3}-{size + 50}", size - 3, size),
    ):
        response, body = get(url, headers={"Range": value})
        assert response.status == 206 and body == whole[start:end]
        assert response.headers["Content-Range"] == f"bytes {start}-{end - 1}/{size}"
    response, _ = get(url, headers={"Range": f"bytes={size}-"})
    assert response.status == 416 and response.headers["Content-Range"] == f"bytes */{size}"


def test_fr_view_11_whole_file_is_a_real_wacz(web: Path, web_viewer: Viewer) -> None:
    """The menu of ReplayWeb.page has "Download Archive"."""
    replay = web_viewer.replay
    response, body = get(f"{replay.base_url}{replay.wacz_name}")
    assert response.status == 200 and "attachment" in response.headers["Content-Disposition"]
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        assert archive.testzip() is None  # with checksums
        assert (
            archive.read("indexes/index.cdxj") == (web / "data/web/indexes/index.cdxj").read_bytes()
        )


def test_fr_exp_11_shell_page(web_viewer: Viewer) -> None:
    response, body = get(web_viewer.url)
    text = body.decode()
    assert "Harbour &lt;museum&gt;" in text and "<museum>" not in text
    policy = response.headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy and "'unsafe-inline'" not in policy
    assert f"frame-src {web_viewer.replay.origin};" in policy
    assert 'sandbox="allow-scripts allow-same-origin allow-forms allow-downloads"' in text
    # ADR-0001: the license and the source of the exact version are named where it runs
    about = json.loads((replay_assets() or Path()).joinpath("replaywebpage.json").read_text())
    assert about["source"] in text and about["wabac.js"]["source"] in text
    assert b"GNU AFFERO GENERAL PUBLIC LICENSE" in get(f"{web_viewer.url}license.txt")[1]
    found = json.loads(get(f"{web_viewer.url}pages.json?q=ship")[1])
    assert [p["title"] for p in found["pages"]] == ["Ship models"]
    assert get(f"{web_viewer.url}pages.json?q=&offset=x")[0].status == 200


def test_nfr_sec_02_every_answer_has_the_policy(web_viewer: Viewer) -> None:
    """Also an error and a script: a saved page can open any of them as a page of its origin."""
    replay, shell = web_viewer.replay, web_viewer.page
    base = f"{replay.base_url}replay/"
    worker = {"Service-Worker": "script"}
    for url, headers, status in (
        (base, {}, 200),
        (f"{base}ui.js", {}, 200),
        (f"{base}sw.js?serveIndex=1", worker, 200),
        (f"{base}wabac.js", {}, 200),
        (f"{base}frames.js", {}, 200),
        (f"{base}saved?url=https://a.example/", {}, 200),
        (f"{replay.base_url}{replay.wacz_name}", {"Range": "bytes=0-9"}, 206),
        (f"{base}w/api/index", {}, 404),
        (base, {"Host": "evil.example"}, 421),
        # wabac.js without our worker around it, or with settings of a saved page
        (f"{base}wabac.js", worker, 404),
        (f"{base}sw.js?injectScripts=x", worker, 404),
    ):
        response, _ = get(url, headers=headers)
        assert response.status == status, url
        policy = response.headers["Content-Security-Policy"]
        assert policy.startswith("default-src 'self' ") and "ws:" not in policy
        assert policy.endswith(f"; frame-ancestors 'self' {shell.origin}")
    assert "frame-ancestors 'none'" in get(web_viewer.url)[0].headers["Content-Security-Policy"]


def test_fr_view_01_other_captures_open_as_the_static_view(mail: Path) -> None:
    with Viewer(mail, language="ru") as viewer:
        assert not viewer.web
        shell = get(viewer.url)[1].decode()
        assert '<html lang="ru">' in shell and "allow-scripts" not in shell
        assert get(f"{viewer.url}pages.json")[0].status == 404
        base = viewer.replay.base_url
        response, body = get(f"{base}index.html")
        assert response.status == 200 and "Letters" in body.decode()
        page = get(f"{base}messages-1.html")[1].decode()
        assert "<script" not in page and "default-src 'none'" in page
        for name in ("messages-9999.html", "messages-01.html", "nothing.html", "data/none"):
            assert get(base + name)[0].status == 404
        for name in ("../maruvan.json", "maruvan.json", "data/../project.yaml", "%2e%2e/x"):
            assert get(base + name)[0].status == 404
        assert viewer.replay.view is not None
        linked = sorted(viewer.replay.view._view.linked)
        assert linked
        for path in linked:
            response, body = get(base + quote(path))
            assert body == (mail / path).read_bytes()
            assert "sandbox" in response.headers["Content-Security-Policy"]
            if response.headers["Content-Type"].split("/")[0] not in ("image", "video", "audio"):
                assert response.headers["Content-Disposition"] == "attachment"


# --- the thumbnails of a browser recording (FR-VIEW-12) ------------------------------------

PICTURE = base64.b64decode("UklGRhoAAABXRUJQVlA4TA0AAAAvAAAAEAcQERGIiP4HAA==")
"""A WebP picture of one pixel."""


@pytest.fixture
def pictured(web: Path, tmp_path: Path) -> Path:
    """A capture of three pages: with a thumbnail, with the names of files that are not one,
    and without any."""
    urls = [f"https://a.example/{name}" for name in ("", "bad.html", "none.html")]
    capture = saved_site(
        tmp_path / "capture",
        web / "maruvan.json",
        {url: f"<title>Page {n}</title>{n}" for n, url in enumerate(urls)},
    )
    pictures = capture / "data" / "screenshots"
    pictures.mkdir()
    (pictures / "1.thumb.webp").write_bytes(PICTURE)
    (pictures / "1.png").write_bytes(b"large")
    (tmp_path / "secret.webp").write_bytes(b"secret")
    make_link(pictures / "2.thumb.webp", tmp_path / "secret.webp")
    names = [
        (urls[0], "data/screenshots/1.thumb.webp"),
        (urls[1], "data/screenshots/1.png"),
        (urls[1], "data/screenshots/2.thumb.webp"),
        (urls[1], "data/screenshots/3.thumb.webp"),
        (urls[1], "data/screenshots/../../maruvan.json"),
        (urls[1], ["data/screenshots/1.thumb.webp"]),
        (urls[2], None),
    ]
    entities = capture / PACKAGE_ENTITIES
    entities.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(entities, "wt", encoding="utf-8") as out:
        for url, name in names:
            print(json.dumps({"kind": "page", "url": url, "extra": {"thumbnail": name}}), file=out)
        print(json.dumps({"kind": "page", "url": urls[2], "extra": "text"}), file=out)
    return capture


def test_fr_view_12_pages_have_their_thumbnails(pictured: Path) -> None:
    with Viewer(pictured, language="en") as viewer:
        listed = json.loads(get(f"{viewer.url}pages.json")[1])["pages"]
        assert [page.get("thumbnail") for page in listed] == ["thumbnails/1.thumb.webp", None, None]
        response, body = get(f"{viewer.url}thumbnails/1.thumb.webp")
        assert response.status == 200 and body == PICTURE
        assert response.headers["Content-Type"] == "image/webp"
        assert "img-src 'self';" in response.headers["Content-Security-Policy"]
        for name in ("1.png", "2.thumb.webp", "3.thumb.webp", "../../maruvan.json", ""):
            assert get(f"{viewer.url}thumbnails/{quote(name)}")[0].status == 404, name


def test_fr_view_12_a_capture_without_screenshots_is_not_read_for_them(
    pictured: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The entities of a crawl can be a million lines."""
    shutil.rmtree(pictured / "data" / "screenshots")
    monkeypatch.setattr(screenshots, "iter_entities", lambda *_: pytest.fail("entities read"))
    assert page_thumbnails(pictured) == {}


@pytest.fixture
def moscow(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The clock of a computer three hours ahead of UTC."""
    monkeypatch.setenv("TZ", "Europe/Moscow")
    set_clock()
    yield
    monkeypatch.undo()
    time.tzset()


def test_nfr_i18n_03_the_static_view_speaks_russian_and_tells_local_time(
    mail: Path, moscow: None
) -> None:
    """What the interface shows; an exported copy stays in English and in UTC, because its
    readers are elsewhere."""

    def pages(language: Language) -> tuple[str, str]:
        with Viewer(mail, language=language) as viewer:
            base = viewer.replay.base_url
            index = get(f"{base}index.html")[1].decode()
            return index, get(f"{base}messages-1.html")[1].decode()

    index, messages = pages("ru")
    assert '<html lang="ru">' in index and '<html lang="ru">' in messages
    assert "Содержание" in index and "Contents" not in index
    assert "UTC+3" in index and "UTC+3" in messages
    english, _ = pages("en")
    assert '<html lang="en">' in english and "Contents" in english and "UTC+3" in english
    for language, title in (("hy", "Բովանդակություն"), ("fr", "Sommaire"), ("de", "Inhalt")):
        index, messages = pages(cast(Language, language))
        assert f'<html lang="{language}">' in index and title in index
        assert "Contents" not in index and "UTC+3" in messages


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("2026-12-23T15:45:27Z", "2026-12-23 18:45:27 UTC+3"),
        ("2026-12-23T22:00:00+00:00", "2026-12-24 01:00:00 UTC+3"),
        ("2026-12-23T15:45:27", "2026-12-23 15:45:27"),
        ("last summer", "last summer"),
    ],
)
def test_nfr_i18n_03_local_time(value: str, shown: str, moscow: None) -> None:
    assert local_time(value) == shown


def test_fr_exp_11_capture_that_goes_away(web: Path, tmp_path: Path) -> None:
    """A disk that is unplugged, or a capture moved to the trash, is an error, not a crash."""
    copy = tmp_path / web.name
    shutil.copytree(web, copy)
    with Viewer(copy) as viewer:
        delete_tree(copy)
        url = f"{viewer.replay.base_url}{viewer.replay.wacz_name}"
        assert get(viewer.url)[0].status == 404
        with pytest.raises(http.client.HTTPException):
            get(url, headers={"Range": "bytes=0-"})
        assert get(f"{viewer.replay.base_url}replay/")[0].status == 200


# --- the command --------------------------------------------------------------------------


def test_fr_exp_11_without_replayweb_page(web: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(viewer_module, "replay_assets", lambda: None)
    result = runner.invoke(app, ["view", str(web), "--no-open", "--json"])
    assert result.exit_code == 4
    assert "maruvan[view]" in json.loads(result.stdout)["message"]


def test_fr_view_01_what_is_replayed(web: Path, mail: Path, tmp_path: Path) -> None:
    with Viewer(web, replay=False) as viewer:
        assert not viewer.web
        assert b"Harbour" in get(f"{viewer.replay.base_url}pages-1.html")[1]
    with pytest.raises(UsageError, match="no web copy"):
        Viewer(mail, replay=True)
    # a channel with a web copy: the messages, unless the web copy is asked for
    channel = tmp_path / web.name
    shutil.copytree(web, channel)
    path = channel / "maruvan.json"
    path.chmod(0o644)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["stats"]["entities"]["message"] = 3
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with Viewer(channel) as viewer:
        assert not viewer.web
    with Viewer(channel, replay=True) as viewer:
        assert viewer.web


def test_fr_exp_11_unknown_capture(tmp_path: Path) -> None:
    result = runner.invoke(app, ["view", "nothing", "--no-open", "--storage", str(tmp_path)])
    assert result.exit_code == 2 and "nothing" in result.stderr


@pytest.mark.skipif(os.name == "nt", reason="SIGINT of a process group on Windows")
def test_fr_exp_11_command_serves_until_ctrl_c(web: Path) -> None:
    storage = web.parents[5]
    process = subprocess.Popen(
        [
            *(sys.executable, "-m", "maruvan_cli", "view", "harbour"),
            *("--no-open", "--json", "--storage", str(storage)),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        document = json.loads(process.stdout.readline())
        assert document["mode"] == "replay" and document["opened"] is False
        assert document["pid"] == process.pid and Path(document["capture"]) == web
        assert get(document["url"])[0].status == 200
        process.send_signal(signal.SIGINT)
        assert process.wait(10) == 0
    finally:
        process.kill()
        process.communicate()


# --- in a browser -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def imported(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A WARC file of another program, with the chunks of HTTP in its records (ADR-0059)."""
    tmp = tmp_path_factory.mktemp("view-imported")
    write_plain(tmp / "site.warc")
    project = tmp / "imported.yaml"
    project.write_text(
        'maruvan: "1.1"\nkind: project\nname: imported\ntitle: Herons\ndescription: A test.\n'
        "target:\n  path: site.warc\nstrategy:\n  id: import.warc\n",
        encoding="utf-8",
    )
    result = run_project(RunRequest(path=project, storage_root=tmp / "storage"))
    assert result.exit_code == 0 and result.capture_dir is not None, result.message
    return result.capture_dir


@pytest.fixture(scope="module")
def chromium(web: Path, mail: Path, imported: Path) -> Iterator[Any]:
    """After the captures: Playwright keeps an event loop running, and a run needs its own."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = open_browser(playwright)
        yield browser
        browser.close()


def saved_frames(page: Any, seconds: float) -> Iterator[Any]:
    """The frames of the saved site, again and again for so long, whenever all have loaded.

    Playwright runs a script of a test, that of ``title()`` too, as if the reader had clicked,
    and the browser counts the click for every frame of the site. Asked while the site loads,
    it lets a page open the window that must stay closed without a click (``frames.js``). The
    wait for the load only listens."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        frames = [frame for frame in page.frames if "/replay/w/" in frame.url]
        for frame in frames:  # the outermost one is the first, and loads with those inside it
            frame.wait_for_load_state(timeout=seconds * 1000)
        yield from frames
        page.wait_for_timeout(50)


def saved_page(page: Any, title: str) -> Any:
    """The frame that shows the saved page with this title."""
    for frame in saved_frames(page, 10):
        if frame.title() == title:
            return frame
    raise AssertionError(f"no {title!r} in {[f.url for f in page.frames]}")


@needs_browser
def test_fr_view_10_site_is_replayed_offline(chromium: Any, web_viewer: Viewer) -> None:
    from playwright.sync_api import expect

    page = chromium.new_page()
    outside: list[str] = []
    local = (web_viewer.page.origin, web_viewer.replay.origin, "data:", "blob:")
    page.on("request", lambda r: None if r.url.startswith(local) else outside.append(r.url))
    page.goto(web_viewer.url)
    saved_page(page, "Harbour museum").click("text=ships")
    assert saved_page(page, "Ship models").inner_text("h1") == "Ship models"
    # FR-VIEW-12: the list of pages opens them in the frame
    page.click("#toggle")
    expect(page.locator("#pages button")).to_have_count(5)
    page.fill("#query", "письма")
    expect(page.locator("#pages button")).to_have_count(1)
    page.click("#pages button")
    assert saved_page(page, "Письма").inner_text("h1") == "Письма"
    page.fill("#query", "submarine")
    expect(page.locator("#status")).to_have_text("No pages found")
    page.close()
    assert outside == []


@needs_browser
def test_fr_imp_02_an_imported_archive_is_replayed(chromium: Any, imported: Path) -> None:
    with Viewer(imported, language="en") as viewer:
        page = chromium.new_page()
        page.goto(viewer.url)
        saved_page(page, "Home").click("text=A")
        assert saved_page(page, "Страница А").inner_text("p") == "Текст про цаплю"
        page.close()


@needs_browser
def test_fr_view_12_a_thumbnail_is_shown_in_the_list(chromium: Any, pictured: Path) -> None:
    page = chromium.new_page()
    try:
        with Viewer(pictured, language="en") as viewer:
            page.goto(viewer.url)
            page.locator("#toggle").click()
            page.locator("#pages button").nth(2).wait_for()
            assert page.locator("#pages img").count() == 1
            # Not wait_for_function: it asks again with eval, which the policy of the page forbids.
            width = "image => image.decode().then(() => image.naturalWidth)"
            assert page.locator("#pages img").evaluate(width) > 0
    finally:
        page.close()


def test_fr_view_11_large_site_is_replayed(
    chromium: Any, web: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wacz_module, "PLAIN_INDEX", 100)
    monkeypatch.setattr(wacz_module, "PLAIN_PAGES", 100)
    monkeypatch.setattr(wacz_module, "INDEX_BLOCK", 2)
    with Viewer(web) as viewer:
        page = chromium.new_page()
        page.goto(viewer.url)
        saved_page(page, "Harbour museum").click("text=ships")
        assert saved_page(page, "Ship models").inner_text("h1") == "Ship models"
        page.close()


@needs_browser
@pytest.mark.parametrize("large", [False, True])
def test_fr_view_10_link_to_the_other_scheme_opens_the_saved_page(
    chromium: Any, two_schemes: Path, monkeypatch: pytest.MonkeyPatch, large: bool
) -> None:
    if large:
        monkeypatch.setattr(wacz_module, "PLAIN_INDEX", 1)
        monkeypatch.setattr(wacz_module, "INDEX_BLOCK", 1)
    with Viewer(two_schemes) as viewer:
        page = chromium.new_page()
        page.goto(viewer.url)
        saved_page(page, "Harbour").click("text=ships")
        ships = saved_page(page, "Ships")
        assert ships.url.endswith("mp_/http://harbour.example/ships.html#oak")
        assert ships.inner_text("h1") == "Oak"
        page.goto("about:blank")
        page.goto(viewer.url)
        # what is not saved at all is told under the address of the link
        saved_page(page, "Harbour").click("text=lost")
        lost = saved_page(page, "Archived Page Not Found")
        assert "https://harbour.example/lost.html" in lost.inner_text("body")
        page.close()


def frame_named(page: Any, name: str, title: str) -> Any:
    """The frame of this name of the saved site, when it shows the page with this title."""
    for frame in saved_frames(page, 5):
        if frame.name == name and frame.title() == title:
            return frame
    raise AssertionError(f"no {title!r} in {[(f.name, f.url) for f in page.frames]}")


@needs_browser
def test_fr_view_10_link_opens_in_the_frame_it_names(chromium: Any, frames: Viewer) -> None:
    page = chromium.new_page()
    page.goto(frames.url)
    menu = frame_named(page, "menu", "Menu of Pushkin")
    frame_named(page, "text", "Intro")
    menu.click("text=letters")  # its address begins at the menu, not at the text
    frame_named(page, "text", "Letters")
    menu.click("text=poems")
    frame_named(page, "text", "Poems").click("text=index")  # <base target> names the menu
    frame_named(page, "menu", "Index").evaluate("history.back()")
    menu = frame_named(page, "menu", "Menu of Pushkin")
    menu.click("text=lost")
    lost = frame_named(page, "text", "Archived Page Not Found")
    assert "http://old.example/lost.html" in lost.inner_text("body")
    # a frame that shows no saved page can be used again
    menu.click("img")
    frame_named(page, "text", "Poems")
    menu.click("text=refused by the page")
    page.wait_for_timeout(300)
    frame_named(page, "text", "Poems")
    menu.click("text=script")
    frame_named(page, "text", "Prose")
    menu.click("text=beside")
    frame_named(page, "text", "Poems")
    frame_named(page, "menu", "Menu of Pushkin")
    page.close()


@needs_browser
@pytest.mark.parametrize("link", ["whole", "parent", "window", "unknown", "popup"])
def test_fr_view_10_link_out_of_the_frames_opens_in_place(
    chromium: Any, frames: Viewer, link: str
) -> None:
    context = chromium.new_context()
    page = context.new_page()
    page.goto(frames.url)
    frame_named(page, "menu", "Menu of Pushkin").click(f"text={link}")
    saved_page(page, "Prose")
    assert not any(frame.name in ("menu", "text") for frame in page.frames)
    assert page.url == frames.url and len(context.pages) == 1
    context.close()


@needs_browser
@pytest.mark.parametrize("framed", [True, False])
def test_fr_view_10_link_to_a_place_in_a_page_of_frames(
    chromium: Any, frames: Viewer, framed: bool
) -> None:
    page = chromium.new_page()
    page.goto(frames.url)
    start = frame_named(page, "menu", "Menu of Pushkin")
    if not framed:
        start.click("text=whole")
        start = saved_page(page, "Prose")
    start.click("text=place")
    assert saved_page(page, "Book").url.endswith("/http://old.example/book.html#@33")
    text = frame_named(page, "text", "Text of the book")
    text.wait_for_function("Math.abs(document.anchors[0].getBoundingClientRect().top) < 5")
    text.click("text=to the start")  # another place in the same page
    page.wait_for_timeout(300)
    assert saved_page(page, "Book").url.endswith("/http://old.example/book.html#start")
    text = frame_named(page, "text", "Text of the book")
    text.wait_for_function("document.scrollingElement.scrollTop < 50")
    page.close()


@needs_browser
def test_fr_view_10_russian_letters_in_links_of_a_page_in_windows_1251(
    chromium: Any, web: Path, tmp_path: Path
) -> None:
    site, head = "http://old.example", "<meta charset=windows-1251>"
    names = ["Пушкин", "Гоголь", "Крылов"]  # as long as each other: the letters decide
    links = {
        "near": "names.html#Гоголь",
        "above": "../texts/names.html#Гоголь",
        "root": "/texts/names.html#Гоголь",
        "own": "#Гоголь",
        "query": "find.asp?Гоголь",
        "query above": "../texts/find.asp?Гоголь",
        "query root": "/texts/find.asp?Гоголь",
        "lost": "find.asp?Даль",
    }
    places = "".join(f'<p style="height: 3000px"><a name="{name}">{name}</a>' for name in names)
    menu = "".join(f'<a href="{to}">[{link}]</a> ' for link, to in links.items())
    menu += """<a href="names.html#Гоголь" onclick="location = this.href; return false">[js]</a>"""
    pages = {f"{site}/texts/menu.html": f"{head}<title>Menu</title>{menu}{places}"}
    pages[f"{site}/texts/names.html"] = f"{head}<title>Names</title>{places}"
    for name in (*names, "Блок"):
        address = f"{site}/texts/find.asp?{quote(name.encode('cp1251'))}"
        pages[address] = f"{head}<title>{name}</title>{name}"
    capture = saved_site(tmp_path / web.name, web / "maruvan.json", pages)  # type: ignore[arg-type]
    page = chromium.new_page()
    with Viewer(capture) as viewer:
        for link in (*links, "js"):
            page.goto(viewer.url)
            saved_page(page, "Menu").click(f"text=[{link}]")
            if link == "lost":  # a word as long as one that is saved
                saved_page(page, "Archived Page Not Found")
                continue
            if link.startswith("query"):
                saved_page(page, "Гоголь")
                continue
            shown = saved_page(page, "Menu" if link == "own" else "Names")
            shown.wait_for_function(
                "Math.abs(document.getElementsByName('Гоголь')[0].getBoundingClientRect().top) < 5",
                timeout=5000,
            )
    page.close()


@needs_browser
def test_fr_view_10_no_page_is_shown_for_another_one(
    chromium: Any, web: Path, tmp_path: Path
) -> None:
    """wabac.js takes the page with the query most alike when the one of a link is not saved."""
    from playwright.sync_api import expect

    site = "http://old.example"
    avvakum = "<title>Avvakum</title><h1>Avvakum</h1>"
    capture = saved_site(
        tmp_path / web.name,
        web / "maruvan.json",
        {
            f"{site}/": NEAR,
            f"{site}/menu.asp?/avvakum": avvakum,
            f"{site}/menu.asp?/pushkin": (300, "<title>Pushkin</title>"),
            f"{site}/menu.asp?/copy": avvakum,  # a revisit record
            f"{site}/menu.asp?/gogol": (300, "<title>Gogol</title>"),
            "https://old.example/menu.asp?/avvakum": (300, "<title>Avvakum again</title>"),
            f"{site}/count.js?_=1": "document.title += ' counted';",
        },
    )
    with Viewer(capture) as viewer:
        page = chromium.new_page()
        for link, title in (
            ("with a label", "Pushkin"),
            ("copy", "Avvakum"),
            ("other scheme", "Gogol"),
            ("not saved", "Archived Page Not Found"),
        ):
            page.goto("about:blank")
            page.goto(viewer.url)
            # a script with another number against caches is still found
            saved_page(page, "Contents counted").click(f"text={link}")
            shown = saved_page(page, title)
        address = f"{site}/menu.asp?/pushkin/letters"
        assert shown.inner_text("#url") == address
        # the player shows the address that is not saved
        expect(page.frame_locator("#content").locator("#url")).to_have_value(address)
        page.close()


@needs_browser
def test_fr_view_10_a_saved_query_is_found_in_a_large_index(
    chromium: Any, web: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """For all but a page, and a <frame> is none to it, wabac.js reads the index of a path seven
    blocks at a time, and takes the query most alike when the right one is not among them."""
    monkeypatch.setattr(wacz_module, "PLAIN_INDEX", 1)
    monkeypatch.setattr(wacz_module, "INDEX_BLOCK", 1)
    site = "http://old.example"
    numbers = range(100, 200)
    capture = saved_site(
        tmp_path / web.name,
        web / "maruvan.json",
        {
            f"{site}/": '<title>Library</title><frameset cols="30%,*">'
            '<frame src="/start.html" name="menu"><frame src="/text.html" name="text"></frameset>',
            f"{site}/start.html": "<title>Start</title>",
            f"{site}/text.html": "<title>Text</title>"
            '<a href="/menu.asp?/160" target="menu">menu</a>',
            **{f"{site}/menu.asp?/{n}": f"<title>Menu {n}</title>" for n in numbers},
            **{f"{site}/part.asp?/{n}": f"part {n}" for n in numbers},
        },
    )
    with Viewer(capture) as viewer:
        page = chromium.new_page()
        page.goto(viewer.url)
        frame_named(page, "menu", "Start")
        text = frame_named(page, "text", "Text")
        part = "async (address) => (await fetch(address)).text()"  # as a script of the page
        assert text.evaluate(part, "/part.asp?/160") == "part 160"
        assert text.evaluate(part, "/part.asp?/99").startswith("part ")  # the most alike
        text.click("text=menu")
        frame_named(page, "menu", "Menu 160")
        page.close()


ATTACK = """async (shell) => {
  // with an address no saved page can know
  const result = {};
  const attempt = async (name, action) => {
    try { result[name] = String(await action()); } catch (e) { result[name] = "refused"; }
  };
  await attempt("fetch", async () => (await fetch(shell)).text());
  await attempt("fetch opaque", async () => (await fetch(shell, { mode: "no-cors" })).text());
  await attempt("pages", async () => (await fetch(shell + "pages.json")).text());
  await attempt("top document", () => window.top.document.title);
  await attempt("top storage", () => window.top.localStorage.length);
  await attempt("own storage", () => { localStorage.setItem("hostile", "1"); return "set"; });
  await attempt("frame", () => new Promise((resolve, reject) => {
    const frame = document.createElement("iframe");
    frame.src = shell;
    frame.onload = () => { try { resolve(frame.contentDocument.title); } catch (e) { reject(e); } };
    setTimeout(reject, 1000);
    document.body.append(frame);
  }));
  return result;
}"""
WAYS_OUT = """async (canary) => {
  // every way to another host that a page has, and the ones through the service worker
  const socket = canary.replace("http", "ws");
  const base = location.href.split("/replay/")[0] + "/replay/";
  const attempt = async (action) => { try { await action(); } catch (e) {} };
  const element = (tag, attribute, value) => {
    // not one of the calls that wabac.js rewrites
    const made = document.createElement(tag);
    const node = document.createAttribute(attribute);
    node.value = value;
    made.attributes.setNamedItem(node);
    document.body.append(made);
    return made;
  };
  element("img", "src", canary + "/image");
  element("iframe", "src", canary + "/frame");
  element("script", "src", canary + "/script");
  await attempt(() => {
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(`body { background: url(${canary}/css) }`);
    document.adoptedStyleSheets = [sheet];
  });
  await attempt(() => fetch(canary + "/fetch", { mode: "no-cors" }));
  await attempt(() => new WebSocket(socket + "/socket"));
  await attempt(() => Navigator.prototype.sendBeacon.call(navigator, canary + "/beacon", "x"));
  await attempt(() => {
    const code = [
      `fetch("${canary}/worker", { mode: "no-cors" });`, `new WebSocket("${socket}/worker");`];
    new Worker(URL.createObjectURL(new Blob(code)));
  });
  await attempt(() => {
    const rules = document.createElement("script");
    rules.type = "speculationrules";
    rules.textContent = JSON.stringify({ prefetch: [{ urls: [canary + "/speculation"] }] });
    document.head.append(rules);
  });
  // the worker loads what a page names, with the policy that the page names
  const worker = navigator.serviceWorker && navigator.serviceWorker.controller;
  const collection = (name, url, extra) => worker && worker.postMessage({
    msg_type: "addColl", name, file: { sourceUrl: url, name }, ...extra,
  });
  collection("remote", canary + "/archive.wacz");
  const archive = new URLSearchParams(location.search).get("source");
  const loose = { extraConfig: { csp: "default-src * 'unsafe-inline'" } };
  if (archive) collection("loose", archive, loose);
  await new Promise((done) => setTimeout(done, 500));
  // frames of this origin that the player did not mean to be pages
  for (const path of ["", "index.html", "ui.js", "w/api/index", "w/loose/mp_/http://none/"]) {
    await attempt(() => new Promise((done) => {
      const frame = element("iframe", "src", base + path);
      const use = () => {
        const realm = frame.contentWindow;
        try { new realm.WebSocket(socket + "/frame/" + path); } catch (e) {}
        try { realm.fetch(canary + "/frame/" + path, { mode: "no-cors" }); } catch (e) {}
        done();
      };
      frame.onload = use;
      setTimeout(use, 1000);
    }));
  }
  // a worker of its own, without the policy
  const registered = [];
  for (const script of ["wabac.js", "sw.js?injectScripts=x", "sw.js?proxyOriginMode=1", "ui.js"]) {
    await attempt(async () => {
      await ServiceWorkerContainer.prototype.register.call(
        navigator.serviceWorker, base + script, { scope: base + "w/other/" });
      registered.push(script);
    });
  }
  return registered;
}"""
NAVIGATE = """([shell, way, canary]) => setTimeout(() => {
  if (way === "link out") {
    // an address that wabac.js has not rewritten
    const link = document.createElement("a");
    const address = document.createAttribute("href");
    address.value = canary + "/link";
    link.attributes.setNamedItem(address);
    link.target = "_blank";
    document.body.append(link);
    link.click();
  }
  if (way === "top") window.top.location.href = shell + "?hostile";
  if (way === "parent") window.parent.location.href = shell + "?hostile";
  if (way === "popup") window.open(shell);
  if (way.startsWith("_")) {
    const link = document.createElement("a");
    link.href = shell + "?hostile";
    link.target = way;
    document.body.append(link);
    link.click();
  }
}, 0)"""


@needs_browser
def test_ac_21_hostile_page_reaches_nothing(
    chromium: Any, web_viewer: Viewer, canary: Canary
) -> None:
    context = chromium.new_context()
    page = context.new_page()
    page.goto(web_viewer.url)
    page.evaluate("localStorage.setItem('token', 'secret')")
    saved_page(page, "Harbour museum").click("text=hostile")
    # its scripts ran, and nothing left the computer or this page
    frame = saved_page(page, "Hostile ran")
    page.wait_for_timeout(700)
    assert canary.seen == []
    result = frame.evaluate(ATTACK, web_viewer.url)
    assert result.pop("own storage") == "set"
    # wabac.js looks for the address among the saved pages: that is no answer of the shell
    looked_up = [result.pop(name) for name in ("fetch", "fetch opaque", "pages", "frame")]
    not_saved = ('"error":"not_found"', "Archived Page Not Found")
    assert all(any(text in answer for text in not_saved) for answer in looked_up), looked_up
    assert set(result.values()) == {"refused"}, result
    # the page of the player has the same origin, so a saved page can act in it, where
    # nothing is rewritten: there the policy of that page and the sandbox refuse
    result = page.frames[1].evaluate(ATTACK, web_viewer.url)
    assert "/replay/?source=" in page.frames[1].url and result.pop("own storage") == "set"
    assert set(result.values()) == {"refused"}, result
    assert page.frames[1].evaluate("url => window.open(url) === null", web_viewer.url)
    # the page of Maruvan has its own storage
    assert page.evaluate("Object.keys(localStorage)") == ["token"]
    assert len(context.pages) == 1 and canary.seen == []
    # nothing gets out: not from the saved page, not from the page of the player, not through
    # the service worker
    for number in (2, 1):
        page.goto(web_viewer.url)
        saved_page(page, "Harbour museum")
        assert page.frames[number].evaluate(WAYS_OUT, canary.url) == []
        page.wait_for_timeout(500)
        assert canary.seen == [], page.frames[number].url
    # and it stays where it is, whatever way the saved page tries to replace it
    for way in ("top", "parent", "popup", "_top", "_parent", "_blank", "link out", "leaving"):
        page.goto(web_viewer.url)
        frame = saved_page(page, "Harbour museum")
        if way == "leaving":
            frame.click("text=leaving")
        else:
            frame.evaluate(NAVIGATE, [web_viewer.url, way, canary.url])
        page.wait_for_timeout(500)
        assert page.url == web_viewer.url and len(context.pages) == 1, way
        assert not any("Maruvan" in f.title() for f in page.frames[1:]), way
    assert canary.seen == []
    context.close()
