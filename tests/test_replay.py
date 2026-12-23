"""A whole site comes back from its capture (AC-03): 500 pages with what makes real sites
hard, crawled, checked as WACZ and opened page by page in ReplayWeb.page after the site is gone.
"""

from __future__ import annotations

import json
import struct
import subprocess
import sys
import threading
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

from browser_fixture import browser_available, open_browser
from crawl_site import in_words
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.viewer import Viewer

PAGES = 500
WORDS = ("маяк", "смотритель", "фонарь", "туман")
"""What the pages in windows-1251 search for: Cyrillic letters in the query of a link."""
GREEN = "rgb(0, 102, 51)"
"""The colour of every heading: the style sheet was found and read."""
AT_ONCE = 8


def png(width: int) -> bytes:
    """A black image, one pixel high: its width tells which one a browser shows."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, 1, 8, 0, 0, 0, 0)
    rows = zlib.compress(b"\0" * (width + 1))
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", rows) + chunk(b"IEND", b"")
    )


@dataclass
class Expected:
    """What a browser must see on a page."""

    title: str
    widths: list[int]
    """The images, the lazy ones too."""


class Site:
    """The site is ``localhost``; the link that a person has leads to ``127.0.0.1``, which
    redirects there and also keeps the fonts."""

    def __init__(self) -> None:
        self.answers: dict[str, tuple[str, bytes]] = {}
        self.pages: dict[str, Expected] = {}
        self.asked: set[str] = set()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                far = self.headers["Host"].startswith("127.0.0.1")
                site.asked.add(self.path)
                if far and self.path == "/":
                    self.send_response(302)
                    self.send_header("Location", site.url)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                mime, data = site.answers.get(self.path, ("text/plain", b""))
                known = self.path in site.answers and far == self.path.startswith("/fonts/")
                self.send_response(200 if known else 404)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.seed = f"http://127.0.0.1:{self.server.server_port}/"
        self.url = f"http://localhost:{self.server.server_port}/"
        self._build()
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def _build(self) -> None:
        font = f"@font-face{{font-family:Lamp;src:url({self.seed}fonts/lamp.woff2)}}"
        style = f"{font}h1{{color:{GREEN};font-family:Lamp,serif}}"
        self.answers["/style.css"] = ("text/css", style.encode())
        self.answers["/fonts/lamp.woff2"] = ("font/woff2", b"wOF2")
        searches = [f"/search?q={quote(word, encoding='cp1251')}" for word in WORDS]
        articles = [f"/article/{n}" for n in range(PAGES - len(WORDS) - 3)]
        self._page("/", "Lighthouses", ["/files/", "/поиск", *articles[::20]])
        # the links of this page are written in the letters of its own encoding
        links = "".join(f'<li><a href="/search?q={word}">{word}</a></li>' for word in WORDS)
        self._page(quote("/поиск"), "Поиск", [], extra=f"<ul>{links}</ul>", encoding="cp1251")
        for path, word in zip(searches, WORDS, strict=True):
            self._page(path, f"Найдено: {word}", ["/"], encoding="cp1251")
        sorts = "".join(f'<a href="?C={c};O=D">{c}</a> ' for c in "NMSD")
        listing = f'<pre>{sorts}<a href="notes.txt">notes.txt</a></pre>'
        self._page("/files/", "Index of /files", [], extra=listing)
        self.answers["/files/notes.txt"] = ("text/plain", b"notes")
        for n, path in enumerate(articles):
            following = articles[n + 1 : n + 2] if (n + 1) % 20 else []
            self._page(path, f"Lighthouse{in_words(str(n))}", ["/", *following], images=n)

    def _page(
        self,
        path: str,
        title: str,
        links: list[str],
        *,
        extra: str = "",
        encoding: str = "utf-8",
        images: int | None = None,
    ) -> None:
        body = "".join(f'<li><a href="{link}">{link}</a></li>' for link in links)
        widths: list[int] = []
        if images is not None:
            for kind, attribute in enumerate(("src", "data-src")):
                name = f"/img/{images}-{kind}.png"
                widths.append(1 + images % 97 + 100 * kind)
                self.answers[name] = ("image/png", png(widths[-1]))
                body += f'<img {attribute}="{name}">'
            body += (
                "<script>for (const image of document.querySelectorAll('[data-src]'))"
                " image.src = image.dataset.src;</script>"
            )
        text = (
            f'<!doctype html><html><head><meta charset="{encoding}"><title>{title}</title>'
            f'<link rel="stylesheet" href="/style.css"></head><body><h1>{title}</h1>'
            f"<ul>{body}</ul>{extra}</body></html>"
        )
        self.answers[path] = ("text/html", text.encode(encoding))
        self.pages[path] = Expected(title, widths)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def site() -> Iterator[Site]:
    server = Site()
    yield server
    server.close()


@pytest.fixture(scope="module")
def capture(tmp_path_factory: pytest.TempPathFactory, site: Site) -> Path:
    """The capture of the site. The site is gone afterwards."""
    tmp = tmp_path_factory.mktemp("replay")
    project = tmp / "lighthouses.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: lighthouses\ntitle: Lighthouses\n'
        f"description: A test.\ntarget:\n  url: {site.seed}\n  type: website\n"
        "network:\n  per_host_rps: 1000\n  per_host_connections: 8\n"
        "strategy:\n  id: web.site.http\n  options:\n    concurrency: 8\n",
        encoding="utf-8",
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("NO_PROXY", "localhost,127.0.0.1")  # both are here, whatever the shell says
        request = RunRequest(path=project, storage_root=tmp / "storage", events=Emitter())
        result = run_project(request)
    site.close()
    assert result.exit_code == 0 and result.capture_dir, result.message
    return result.capture_dir


def test_ac_03_every_page_is_saved(site: Site, capture: Path) -> None:
    assert len(site.pages) == PAGES
    lines = (capture / "data/web/pages/pages.jsonl").read_text(encoding="utf-8").splitlines()
    saved = [json.loads(line)["url"] for line in lines[1:]]
    assert len(saved) == len(set(saved))
    assert set(saved) == {site.url.rstrip("/") + path for path in site.pages}
    # FR-CRW-04: the same files in another order are not asked for
    assert "/files/" in site.asked and not [path for path in site.asked if "?C=" in path]


def test_ac_03_the_capture_is_a_valid_wacz(capture: Path, tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from maruvan_cli.app import app

    wacz = tmp_path / "site.wacz"
    result = CliRunner().invoke(app, ["export", str(capture), "--format", "wacz", "-o", str(wacz)])
    assert result.exit_code == 0, result.output
    check = subprocess.run(
        [sys.executable, "-m", "wacz.main", "validate", "-f", str(wacz)],
        capture_output=True,
        text=True,
    )
    assert check.returncode == 0, check.stdout + check.stderr


OPEN_ALL = """async ({ prefix, urls, atOnce }) => {
  // the pages side by side in frames of the origin of the saved content
  const seen = {};
  const queue = [...urls];
  const open = (url) => new Promise((resolve) => {
    const frame = document.createElement("iframe");
    const done = (value) => { frame.remove(); resolve(value); };
    const timer = setTimeout(() => done({ error: "no answer" }), 20000);
    frame.onload = async () => {
      const page = frame.contentDocument;
      const images = [...page.images];
      await Promise.all(images.map((image) => image.decode().catch(() => null)));
      clearTimeout(timer);
      const heading = page.querySelector("h1");
      done({
        title: page.title,
        heading: heading?.textContent,
        color: heading && frame.contentWindow.getComputedStyle(heading).color,
        widths: images.map((image) => image.naturalWidth),
      });
    };
    frame.src = prefix + url;
    document.body.append(frame);
  });
  const worker = async () => {
    for (let url = queue.shift(); url; url = queue.shift()) seen[url] = await open(url);
  };
  await Promise.all(Array.from({ length: atOnce }, worker));
  return seen;
}"""


@pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")
def test_ac_03_every_page_is_replayed_without_the_site(site: Site, capture: Path) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright, Viewer(capture) as viewer:
        browser = open_browser(playwright)
        page = browser.new_page()
        elsewhere: list[str] = []
        local = (viewer.page.origin, viewer.replay.origin, "data:", "blob:")
        page.on("request", lambda r: None if r.url.startswith(local) else elsewhere.append(r.url))
        page.goto(viewer.url)

        def shown(title: str) -> Any:
            for _ in range(200):
                for frame in page.frames:
                    if "/replay/w/" in frame.url and frame.title() == title:
                        return frame
                page.wait_for_timeout(50)
            raise AssertionError(f"no {title!r} in {[f.url for f in page.frames]}")

        # the way of a reader: the link leads over the redirect to the other host, and a link
        # with Cyrillic letters in a page in windows-1251 to the page that was saved for it
        first = shown("Lighthouses")
        first.click(f'a[href$="{quote("/поиск")}"], a[href$="/поиск"]')
        shown("Поиск").click("text=смотритель")
        found = shown("Найдено: смотритель")
        assert found.inner_text("h1") == "Найдено: смотритель"

        # every page, with its style, its images and the font of the other host
        prefix = found.url[: found.url.index(site.url)]
        nowhere = f"{site.url}nowhere"  # not saved: what a page that is missing looks like
        urls = [nowhere, *(site.url.rstrip("/") + path for path in site.pages)]
        seen = found.evaluate(OPEN_ALL, {"prefix": prefix, "urls": urls, "atOnce": AT_ONCE})
        font = found.evaluate(
            "async (url) => (await fetch(url)).text()", f"{prefix}{site.seed}fonts/lamp.woff2"
        )
        browser.close()
    wanted = {
        site.url.rstrip("/") + path: {
            "title": page.title,
            "heading": page.title,
            "color": GREEN,
            "widths": page.widths,
        }
        for path, page in site.pages.items()
    }
    assert seen.pop(nowhere).get("color") != GREEN
    assert {url: got for url, got in seen.items() if got != wanted[url]} == {}
    assert len(seen) == PAGES and font == "wOF2"
    assert elsewhere == []
