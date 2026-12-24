"""A site whose every URL is known: the reference for the crawl that is killed (AC-04).

The site is a table of paths and answers. Which URLs a complete capture has, and which ones
it leaves out and why, is written down together with the answers, not taken from a crawl.
The server counts the requests and can hold one of them until the test has killed the
process that sent it.
"""

from __future__ import annotations

import threading
from collections import Counter
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self
from urllib.parse import quote

QUERY_VARIANTS = 25
"""``max_query_variants`` the reference is made for: the site has more pages of one path."""
DIGITS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")


def in_words(path: str) -> str:
    """The numbers of a path in words: pages that differ in digits only count as copies of
    one page, and the links of a copy are not followed (FR-CRW-13)."""
    return "".join(f" {DIGITS[int(c)]}" if c in "0123456789" else c for c in path)


@dataclass
class Answer:
    status: int
    mime: str
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)


class CrawlSite:
    """``sections`` lists of ``articles`` pages each, with what a site has around them."""

    def __init__(self, sections: int, articles: int, listed: int) -> None:
        self.answers: dict[str, Answer] = {}
        self.saved: dict[str, int] = {}
        """The paths of a complete capture with their statuses."""
        self.pages: set[str] = set()
        """Those of them that are pages of the capture: HTML that opened."""
        self.documents: set[str] = set()
        """Those that are documents."""
        self.skipped: dict[str, str] = {}
        """The paths a crawl finds and leaves out, with the reasons."""
        self.requests: Counter[str] = Counter()
        self._lock = threading.Lock()
        self._hold_at = 0
        self.reached, self.release = threading.Event(), threading.Event()
        self._build(sections, articles, listed)

    # --- the site ---------------------------------------------------------------------------

    def _build(self, sections: int, articles: int, listed: int) -> None:
        self._add("/css/main.css", "text/css", '@import "/css/more.css";')
        self._add("/css/more.css", "text/css", "@font-face { src: url(/fonts/text.woff2) }")
        self._add("/fonts/text.woff2", "font/woff2", "font")
        self._add("/img/shared.png", "image/png", "shared")
        links = [f"/section/{n}/" for n in range(sections)]
        links += ["/copy/1", "/copy/2", "/list", quote("/статья")]
        for n in range(4):  # two documents, each at two addresses
            self._add(f"/files/rules-{n}.txt", "text/plain", f"Rules of the harbour, {n % 2}")
            self.documents.add(f"/files/rules-{n}.txt")
        links += sorted(self.documents)
        self._page("/", links)
        for n in range(sections):
            names = [f"{n}-{number}" for number in range(articles)]
            self._page(f"/section/{n}/", [f"/article/{name}" for name in names])
            for place, name in enumerate(names):
                after = names[(place + 1) % articles]
                links = [f"/article/{after}", f"/section/{n}/", "/"]
                if place % 10 == 0:
                    links += [f"/old/{name}", f"/missing/{name}", f"/closed/{name}"]
                    self._add(f"/old/{name}", "text/html", "", 301, f"/article/{after}")
                    self._add(f"/missing/{name}", "text/html", "<p>no such page</p>", 404)
                    self.skipped[f"/closed/{name}"] = "robots.txt"
                self._page(f"/article/{name}", links, images=[f"/img/{name}.png"])
                self._add(f"/img/{name}.png", "image/png", f"image {name}")
        self._page(quote("/статья"), ["/"])
        for n in (1, 2):  # the same page at two addresses: the second record is a revisit
            self._page(f"/copy/{n}", ["/"], title="Copy")
        variants = [f"/list?page={n}" for n in range(QUERY_VARIANTS + 15)]
        self._page("/list", variants)
        for path in variants[:QUERY_VARIANTS]:
            self._page(path, ["/list"])
        for path in variants[QUERY_VARIANTS:]:
            self.skipped[path] = "trap:query_variants"
        # pages that only the sitemaps name
        half = listed // 2
        for part, numbers in enumerate((range(half), range(half, listed))):
            self._sitemap(f"/sitemap-{part}.xml", "urlset", [f"/listed/{n}" for n in numbers])
            for n in numbers:
                self._page(f"/listed/{n}", ["/"])
        self._sitemap("/sitemaps.xml", "sitemapindex", ["/sitemap-0.xml", "/sitemap-1.xml"])
        self.saved["/sitemap.xml"] = 404  # the usual place is asked too
        self._add(
            "/robots.txt",
            "text/plain",
            "User-agent: *\nDisallow: /closed/\nSitemap: {origin}/sitemaps.xml\n",
        )
        # nothing links here: it must not be in the capture
        self.answers["/unlinked"] = Answer(200, "text/html", b"<p>nobody links here</p>")

    def _add(
        self, path: str, mime: str, body: str, status: int = 200, location: str | None = None
    ) -> None:
        headers = {"Location": location} if location else {}
        self.answers[path] = Answer(status, mime, body.encode(), headers)
        self.saved[path] = status

    def _page(
        self, path: str, links: list[str], *, images: list[str] | None = None, title: str = ""
    ) -> None:
        shown = "".join(f'<li><a href="{link}">{link}</a></li>' for link in links)
        shown += "".join(f'<img src="{src}">' for src in ["/img/shared.png", *(images or [])])
        title = title or f"Page{in_words(path)}"
        self._add(
            path,
            "text/html; charset=utf-8",
            f"<html><head><title>{title}</title>"
            '<link rel="stylesheet" href="/css/main.css"></head>'
            f"<body><h1>{title}</h1><ul>{shown}</ul></body></html>",
        )
        self.pages.add(path)

    def _sitemap(self, path: str, kind: str, paths: list[str]) -> None:
        item = "url" if kind == "urlset" else "sitemap"
        rows = "".join(f"<{item}><loc>{{origin}}{to}</loc></{item}>" for to in paths)
        name = "http://www.sitemaps.org/schemas/sitemap/0.9"
        self._add(path, "application/xml", f'<{kind} xmlns="{name}">{rows}</{kind}>')

    # --- the server -------------------------------------------------------------------------

    def __enter__(self) -> Self:
        site = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                site._count(self.path)
                answer = site.answers.get(self.path) or Answer(404, "text/plain", b"not found")
                body = answer.body.replace(b"{origin}", site.url.encode())
                try:
                    self.send_response(answer.status)
                    self.send_header("Content-Type", answer.mime)
                    for name, value in answer.headers.items():
                        self.send_header(name, value)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    self.close_connection = True  # the crawl was killed

            def handle_one_request(self) -> None:
                try:
                    super().handle_one_request()
                except OSError:
                    self.close_connection = True

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release.set()
        self._server.shutdown()
        self._server.server_close()

    def hold(self, number: int) -> None:
        """Keep the request ``number``, counted from the first one of the site, without an
        answer: ``reached`` is set when it comes, and it waits for ``release``."""
        with self._lock:
            assert self.requests.total() < number, "the crawl is past this request already"
            self._hold_at = number
            self.reached.clear()
            self.release.clear()

    def _count(self, path: str) -> None:
        with self._lock:
            self.requests[path] += 1
            held = self.requests.total() == self._hold_at
        if held:
            self.reached.set()
            self.release.wait(30)

    def repeated(self) -> dict[str, int]:
        """The paths that were asked more than once, with the number of repetitions."""
        return {path: count - 1 for path, count in self.requests.items() if count > 1}
