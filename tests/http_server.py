"""A small local HTTP server for strategy tests."""

from __future__ import annotations

import base64
import gzip
import json
import random
import re
import threading
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
from urllib.parse import parse_qsl

import telegram_fixture as tg

SESSION_HEADER_SECRET = "sessionheadersecret"
UPLOAD_TOKEN_SECRET = "uploadtokensecret"
FILE_BODY = bytes(range(256)) * 800  # 204 800 bytes
SESSION_SECRET = "sess-marker-7f3c9a1e"
"""Value of the login cookie of /auth/: it must never reach WARC (FR-AUTH-04, AC-13)."""
REFRESHED_SECRET = "sess-marker-refresh-42d8"
BIG_BODY = b"x" * 2_000_000
REPORT_NAME = "отчёт 2024.pdf"
TELEGRAM_PAGES = frozenset({f"/{tg.CHANNEL}", "/closedchan", "/busychan"})
PNG_PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
RANGE_BODY = random.Random(11).randbytes(3 * 1024 * 1024 + 12_345)
"""Body of ``/range/<id>/data.bin``, a few MB standing in for the 2 GB file of AC-11."""
RANGE_BODY_V2 = bytes(reversed(RANGE_BODY))
"""The same file after a change on the server (another ETag and Last-Modified)."""
RANGE_ETAGS = ('"range-v1"', '"range-v2"')
RANGE_MODIFIED = ("Mon, 02 Nov 2026 10:00:00 GMT", "Tue, 01 Dec 2026 10:00:00 GMT")


@dataclass
class RangeRule:
    """How ``/range/<id>/data.bin`` answers: Range support, validators and dropped
    connections (AC-11). Tests set one under :attr:`Handler.range_rules`."""

    drop_after: int | None = None
    """Bytes of each response before the server drops the connection."""
    drop_at: int | None = None
    """Byte of the file where every response drops the connection."""
    drops: int | None = None
    """How many responses drop the connection; ``None``: all of them."""
    ranges: bool = True
    """``Accept-Ranges: bytes`` and ``206`` answers to ``Range``."""
    etag: bool = True
    weak_etag: bool = False
    last_modified: bool = True
    honor_if_range: bool = True
    """``False``: a ``206`` even when ``If-Range`` names an older version."""
    changed_after: int | None = None
    """From this request on (counted from 0) the file is ``RANGE_BODY_V2``."""
    delay: float = 0.0
    """Seconds to wait after each 64 KiB chunk."""
    seen: list[dict[str, str | None]] = field(default_factory=list)
    dropped: int = 0

    def version(self) -> int:
        changed = self.changed_after is not None and len(self.seen) >= self.changed_after
        return 1 if changed else 0


JS_PAGE = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><title>JS page</title>
<link rel="stylesheet" href="/js/style.css"></head>
<body>
<p id="static">Статический текст</p>
<ul id="items"></ul>
<p id="search"></p>
<details><summary>Подробнее</summary><p>Скрытый текст</p></details>
<button class="more" type="button">Показать ещё</button>
<div id="extra"></div>
<video src="/js/clip.mp4" preload="none"></video>
<div style="height: 3000px">spacer</div>
<img id="lazy" loading="lazy" src="/js/lazy.png" alt="lazy">
<div id="feed"></div>
<div id="sentinel">loading…</div>
<script>
fetch("/js/api/items").then((r) => r.json()).then((data) => {
  for (const item of data.items) {
    const li = document.createElement("li");
    li.textContent = item;
    document.getElementById("items").append(li);
  }
});
fetch("/js/api/search", {method: "POST", headers: {"Content-Type": "application/json"},
  body: JSON.stringify({q: "архив"})}).then((r) => r.json()).then((data) => {
  document.getElementById("search").textContent = data.results[0];
});
document.querySelector("button.more").addEventListener("click", (event) => {
  event.target.remove();
  fetch("/js/api/extra").then((r) => r.json()).then((data) => {
    document.getElementById("extra").textContent = data.text;
  });
});
let page = 0;
let done = false;
const observer = new IntersectionObserver((entries) => {
  if (done || !entries.some((e) => e.isIntersecting)) return;
  page += 1;
  fetch("/js/api/more?page=" + page).then((r) => r.json()).then((data) => {
    const p = document.createElement("p");
    p.style.height = "1500px";
    p.textContent = data.text;
    document.getElementById("feed").append(p);
    if (data.last) {
      done = true;
      document.getElementById("sentinel").textContent = "end";
    }
  });
});
observer.observe(document.getElementById("sentinel"));
</script>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    flaky_hits = 0
    gone = True  # pages under /crw/gone/ get no answer while set (FR-CRW-09)
    stalls = 0  # requests under /crw/stall/ left without an answer
    hits: ClassVar[Counter[str]] = Counter()  # requests per path, for retry fixtures
    main_port = 0
    telegram_requests: ClassVar[list[str]] = []
    telegram_busy: ClassVar[set[str]] = set()  # ``?before=`` pages answered with 429
    range_rules: ClassVar[dict[str, RangeRule]] = {}  # ``/range/<id>/`` files of AC-11
    external_port = 0  # a second server: another netloc for "external" requisites

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _send(
        self, status: int, body: bytes, headers: dict[str, str] | list[tuple[str, str]]
    ) -> None:
        self.send_response(status)
        for name, value in headers.items() if isinstance(headers, dict) else headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/file.bin":
            self._send(
                200,
                FILE_BODY,
                {
                    "Content-Type": "application/pdf",
                    "Content-Disposition": (
                        "attachment; filename*=UTF-8''%D0%BE%D1%82%D1%87%D1%91%D1%82%202024.pdf"
                    ),
                    "Last-Modified": "Wed, 01 May 2024 10:00:00 GMT",
                    "Set-Cookie": "session=supersecret",
                },
            )
        elif path == "/session.bin":  # FR-REC-05: a secret header each way
            if self.headers.get("X-Session") != SESSION_HEADER_SECRET:
                self._send(403, b"no session", {"Content-Type": "text/plain"})
                return
            self._send(
                200,
                FILE_BODY,
                {
                    "Content-Type": "application/octet-stream",
                    "X-Upload-Token": UPLOAD_TOKEN_SECRET,
                    "Set-Cookie": "session=supersecret",
                },
            )
        elif path == "/cookies.bin":  # a header that repeats
            self._send(
                200,
                FILE_BODY,
                [
                    ("Content-Type", "application/octet-stream"),
                    ("Set-Cookie", "session=supersecret; Path=/"),
                    ("Set-Cookie", "lang=ru; Path=/"),
                ],
            )
        elif path == "/redirect":
            self._send(302, b"", {"Location": "/file.bin"})
        elif path == "/plain/data.csv":
            self._send(200, b"a,b\n1,2\n", {"Content-Type": "text/csv"})
        elif path == "/big.bin":
            self._send(200, BIG_BODY, {"Content-Type": "application/octet-stream"})
        elif path == "/missing":
            self._send(404, b"not found", {"Content-Type": "text/plain"})
        elif path == "/denied":
            self._send(403, b"forbidden", {"Content-Type": "text/plain"})
        elif path == "/flaky":
            Handler.flaky_hits += 1
            if Handler.flaky_hits == 1:
                self._send(503, b"busy", {"Retry-After": "0"})
            else:
                self._send(200, b"ok now", {"Content-Type": "text/plain"})
        elif path == "/robots.txt":
            port = self.server.server_address[1]
            body = (
                "User-agent: *\nDisallow: /site/private/\n"
                f"Sitemap: http://127.0.0.1:{port}/sitemap.xml\n"
            )
            self._send(200, body.encode(), {"Content-Type": "text/plain"})
        elif path == "/sitemap.xml":
            port = self.server.server_address[1]
            body = (
                '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                f"<url><loc>http://127.0.0.1:{port}/site/</loc></url>"
                f"<url><loc>http://127.0.0.1:{port}/site/from-sitemap</loc></url></urlset>"
            )
            self._send(200, body.encode(), {"Content-Type": "application/xml"})
        elif path.startswith("/site/") or path.startswith("/ext/"):
            self._site(path)
        elif path.startswith("/cont/"):
            self._continued(path)
        elif path.startswith("/hid/"):
            self._hidden(path)
        elif path.startswith("/var/"):
            self._one_script(path)
        elif path.startswith("/crw/"):
            self._crawl_rules(path)
        elif path.startswith("/js/"):
            self._browser(path)
        elif path.startswith(("/s/", "/tgmedia/", "/tgassets/")) or path in TELEGRAM_PAGES:
            self._telegram(path)
        elif path.startswith("/auth/"):
            self._auth(path)
        elif path.startswith("/range/"):
            self._range(path)
        else:
            self._send(404, b"", {})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/js/api/search":
            found = {"results": [f"Найдено: {data.get('q')}"]}
            self._send(200, json.dumps(found).encode(), {"Content-Type": "application/json"})
        else:
            self._send(404, b"", {})

    def _range(self, path: str) -> None:
        """A file served with Range and validators that can drop the connection (AC-11)."""
        rule = Handler.range_rules.get(path.split("/")[2])
        if rule is None:
            self._send(404, b"", {})
            return
        version = rule.version()
        body = (RANGE_BODY, RANGE_BODY_V2)[version]
        etag = ("W/" if rule.weak_etag else "") + RANGE_ETAGS[version]
        headers = [("Content-Type", "application/octet-stream")]
        if rule.etag:
            headers.append(("ETag", etag))
        if rule.last_modified:
            headers.append(("Last-Modified", RANGE_MODIFIED[version]))
        if rule.ranges:
            headers.append(("Accept-Ranges", "bytes"))
        requested = self.headers.get("Range")
        if_range = self.headers.get("If-Range")
        status, start = 200, 0
        found = re.fullmatch(r"bytes=(\d+)-", requested or "")
        current = if_range is None or if_range in (etag, RANGE_MODIFIED[version])
        if rule.ranges and found and (current or not rule.honor_if_range):
            start = int(found.group(1))
            if start >= len(body):
                rule.seen.append({"range": requested, "if_range": if_range, "status": "416"})
                self._send(416, b"", [*headers, ("Content-Range", f"bytes */{len(body)}")])
                return
            status = 206
            headers.append(("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}"))
        rule.seen.append({"range": requested, "if_range": if_range, "status": str(status)})
        payload = body[start:]
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command == "HEAD":
            return
        limit = len(payload)
        if rule.drops is None or rule.dropped < rule.drops:
            if rule.drop_after is not None:
                limit = min(limit, rule.drop_after)
            if rule.drop_at is not None:
                limit = min(limit, max(rule.drop_at - start, 0))
        dropping = limit < len(payload)
        if dropping:
            rule.dropped += 1
        try:
            for offset in range(0, limit, 65536):
                self.wfile.write(payload[offset : min(offset + 65536, limit)])
                if rule.delay:
                    time.sleep(rule.delay)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True  # the client went away (a killed run)
            return
        if dropping:
            self.close_connection = True  # the body stops short of Content-Length

    def _telegram(self, path: str) -> None:
        """A fake web preview of Telegram channels (telegram.channel.preview)."""
        query = dict(parse_qsl(self.path.split("?", 1)[1])) if "?" in self.path else {}
        Handler.telegram_requests.append(self.path)
        if path == f"/s/{tg.CHANNEL}" and query.get("before") in Handler.telegram_busy:
            self._send(429, b"Too Many Requests", {"Retry-After": "0"})
        elif path == f"/s/{tg.CHANNEL}":
            before = int(query["before"]) if query.get("before", "").isdigit() else None
            self._html(tg.feed_page(before))
        elif path == f"/{tg.CHANNEL}":
            self._html(tg.channel_page())
        elif path == "/s/closedchan":  # the web preview is off: back to the channel page
            self._send(302, b"", {"Location": "/closedchan"})
        elif path in ("/closedchan", "/busychan"):
            self._html(tg.closed_page(path.strip("/")))
        elif path == "/s/busychan":
            self._send(429, b"Too Many Requests", {"Retry-After": "0"})
        elif path.startswith("/tgmedia/"):
            if path.endswith(".mp4"):
                self._send(200, tg.MP4, {"Content-Type": "video/mp4"})
            elif path.endswith(".webp"):
                self._send(200, tg.WEBP, {"Content-Type": "image/webp"})
            elif path.endswith(".tgs"):
                self._send(200, tg.TGS, {"Content-Type": "application/octet-stream"})
            else:
                self._send(200, tg.PNG, {"Content-Type": "image/jpeg"})
        elif path == "/tgassets/widget.css":
            css = b"body{font-family:Roboto}@font-face{font-family:Roboto;src:url(font.woff2)}"
            self._send(200, css, {"Content-Type": "text/css"})
        elif path == "/tgassets/widget.js":
            self._send(200, b"window.TWidget={}", {"Content-Type": "application/javascript"})
        elif path == "/tgassets/font.woff2":
            self._send(200, b"wOF2", {"Content-Type": "font/woff2"})
        else:
            self._send(404, b"", {})

    def _browser(self, path: str) -> None:
        """Pages for web.page.browser: content from JavaScript and lazy loading (AC-05)."""
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        if path == "/js/":
            self._html(JS_PAGE)
        elif path == "/js/redirect":
            self._send(302, b"", {"Location": "/js/"})
        elif path == "/js/style.css":
            css = gzip.compress(b"body{font-family:sans-serif} #static{color:#333}")
            self._send(200, css, {"Content-Type": "text/css", "Content-Encoding": "gzip"})
        elif path == "/js/api/items":
            items = {"items": ["Пункт 1", "Пункт 2", "Пункт 3"]}
            self._send(200, json.dumps(items).encode(), {"Content-Type": "application/json"})
        elif path == "/js/api/more":
            page = int(query.split("=", 1)[1])
            body = json.dumps({"text": f"Порция {page}", "last": page >= 3}).encode()
            self._send(200, body, {"Content-Type": "application/json"})
        elif path == "/js/api/extra":
            body = json.dumps({"text": "Дополнительно"}).encode()
            self._send(200, body, {"Content-Type": "application/json"})
        elif path in ("/js/lazy.png", "/js/pixel.png"):
            self._send(200, PNG_PIXEL, {"Content-Type": "image/png"})
        elif path == "/js/clip.mp4":
            self._send(
                200, b"\x00\x00\x00\x18ftypmp42" + b"0" * 4000, {"Content-Type": "video/mp4"}
            )
        elif path == "/js/plain":
            self._html("<html><head><title>Plain</title></head><body><p>Просто</p></body></html>")
        elif path == "/js/go":
            self._send(302, b"", {"Location": f"/js/lite?{query}"})
        elif path == "/js/lite":
            self._html(
                "<html><head><title>Lite</title><link rel='stylesheet' href='/js/style.css'>"
                "</head><body><p>Лёгкая страница</p><img src='/js/pixel.png'></body></html>"
            )
        elif path == "/js/busy":
            self._send(429, b"slow down", {"Content-Type": "text/plain", "Retry-After": "60"})
        else:
            self._send(404, b"", {})

    def _auth(self, path: str) -> None:
        """A site with a login: a session cookie opens /auth/private (FR-AUTH-05)."""
        logged_in = f"sid={SESSION_SECRET}" in self.headers.get("Cookie", "")
        if path == "/auth/login":
            body = "<html><head><title>Logged in</title></head><body>Вход выполнен</body></html>"
            self._send(
                200,
                body.encode(),
                {
                    "Content-Type": "text/html; charset=utf-8",
                    # a session cookie: no Expires, the browser drops it on restart
                    "Set-Cookie": f"sid={SESSION_SECRET}; Path=/; HttpOnly",
                },
            )
        elif path == "/auth/private" and logged_in:
            body = (
                "<html><head><title>Private</title><link rel='stylesheet' href='/auth/style.css'>"
                "</head><body><p>Секретная страница</p></body></html>"
            )
            self._send(
                200,
                body.encode(),
                {
                    "Content-Type": "text/html; charset=utf-8",
                    "Set-Cookie": f"seen={REFRESHED_SECRET}; Path=/; Max-Age=3600",
                },
            )
        elif path == "/auth/style.css" and logged_in:
            self._send(200, b"p{color:#333}", {"Content-Type": "text/css"})
        elif path in ("/auth/private", "/auth/style.css"):
            self._html(
                "<html><head><title>Login required</title></head><body>Войдите</body></html>",
                status=403,
            )
        else:
            self._send(404, b"", {})

    def _html(self, body: str, status: int = 200) -> None:
        self._send(status, body.encode("utf-8"), {"Content-Type": "text/html; charset=utf-8"})

    def _continued(self, path: str) -> None:
        """A small site for a capture that continues another (FR-JOB-08): two pages with
        the same body, so the second is a revisit record, whose relative link leads each
        to a page of its own."""
        Handler.hits[path] += 1
        if path == "/cont/":
            self._html(
                "<html><head><title>Continue</title></head><body>"
                "<a href='x/twin'>x</a><a href='y/twin'>y</a></body></html>"
            )
        elif path in ("/cont/x/twin", "/cont/y/twin"):
            self._html(
                "<html><head><title>Twin</title></head><body><a href='leaf'>leaf</a></body></html>"
            )
        elif path in ("/cont/x/leaf", "/cont/y/leaf"):
            self._html(f"<html><head><title>Leaf</title></head><body>{path}</body></html>")
        else:
            self._send(404, b"", {})

    def _hidden(self, path: str) -> None:
        """A site whose files are named only by event handlers, ``javascript:`` links and
        ``background`` attributes (FR-CRW-14): no ``href`` or ``src`` leads to them."""
        Handler.hits[path] += 1
        files = {
            "/hid/bg.gif": "image/gif",
            "/hid/cell.gif": "image/gif",
            "/hid/pic/one.jpg": "image/jpeg",
            "/hid/pic/two.jpg": "image/jpeg",
            "/hid/docs/paper.pdf": "application/pdf",
            "/hid/audio/song.mp3": "audio/mpeg",
        }
        if path == "/hid/":
            self._html(
                "<html><head><title>Hidden</title></head><body background='bg.gif'>"
                "<a href='a.htm'>a</a> <a href='b.htm'>b</a> <a href='c.htm'>c</a></body></html>"
            )
        elif path == "/hid/a.htm":
            self._html(
                "<html><head><title>A</title></head><body><table><tr>"
                "<td background='/hid/cell.gif'>"
                "<a href='#' onclick=\"showimg('pic/one.jpg', 'A picture, with a caption.')\">1</a>"
                "</td></tr></table></body></html>"
            )
        elif path == "/hid/b.htm":
            self._html(
                "<html><head><title>B</title></head><body>"
                "<a href=\"javascript:openDoc('docs/paper.pdf')\">paper</a> "
                "<span onMouseOver='play(\"./audio/song.mp3\")'>song</span>"
                "<a href='#' onclick=\"go(base + n + '.jpg'); return false\">built</a>"
                "</body></html>"
            )
        elif path == "/hid/c.htm":
            self._html(
                "<html><head><title>C</title></head><body>"
                "<a href='#' onclick=\"showimg('pic/two.jpg')\">2</a></body></html>"
            )
        elif path in files:
            self._send(200, path.encode(), {"Content-Type": files[path]})
        else:
            self._send(404, b"", {})

    def _one_script(self, path: str) -> None:
        """A site that serves its pages from one script, ``item?id=N`` (FR-JOB-17): the
        start page links to the first item six times, the last page is ``c.htm``."""
        Handler.hits[self.path] += 1
        names = ("", "alder", "birch", "cedar", "dogwood", "elm", "fir", "ginkgo", "hazel")

        def items(*ids: int) -> str:
            return " ".join(f"<a href='item?id={n}'>{names[n]}</a>" for n in ids)

        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        if path == "/var/":
            links = items(1, 1, 1, 1, 1, 1, 2, 3, 4, 5) + " <a href='b.htm'>b</a>"
            self._html(f"<html><head><title>Trees</title></head><body>{links}</body></html>")
        elif path == "/var/b.htm":
            links = items(6, 7) + " <a href='c.htm'>c</a>"
            self._html(f"<html><head><title>More</title></head><body>{links}</body></html>")
        elif path == "/var/c.htm":
            self._html(f"<html><head><title>Last</title></head><body>{items(8)}</body></html>")
        elif path == "/var/item" and query.removeprefix("id=").isdigit():
            name = names[int(query.removeprefix("id="))]
            self._html(
                f"<html><head><title>{name}</title></head><body><p>A tree: {name}.</p>"
                "</body></html>"
            )
        else:
            self._send(404, b"", {})

    def _site(self, path: str) -> None:
        Handler.hits[self.path] += 1
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        if path == "/site/":
            self._html(
                "<html lang='ru'><head><title>Test site</title>"
                "<link rel='stylesheet' href='style.css'>"
                f"<script src='http://127.0.0.1:{Handler.external_port}/ext/lib.js'></script>"
                "</head><body>"
                + "".join(f"<a href='page{i}'>Page {i}</a>" for i in range(1, 6))
                + "<a href='dup1'>d1</a><a href='dup2'>d2</a><a href='redirect'>r</a>"
                "<a href='missing'>m</a><a href='private/secret'>s</a>"
                "<a href='calendar?day=1'>c</a><a href='mailto:a@example.org'>mail</a>"
                "<a href='javascript:void(0)'>js</a><a href='#top'>top</a>"
                "<a href='http://example.invalid/'>external</a>"
                "<img src='img/logo.png' srcset='img/logo.png 1x, img/logo2.png 2x'>"
                "<img src='private/pixel.png'><p>Главная страница</p></body></html>"
            )
        elif path.startswith("/site/page"):
            n = int(path.removeprefix("/site/page"))
            nxt = f"<a href='page{n + 1}'>next</a>" if n < 5 else ""
            if n == 5:  # requisites on a host that refuses connections
                nxt += "".join(f"<img src='http://127.0.0.1:9/i{i}.png'>" for i in range(5))
            self._html(
                f"<html lang='ru'><head><title>Page {n}</title>"
                "<link rel='stylesheet' href='style.css'>"
                f"</head><body><p>Текст страницы {n}</p>{nxt}<a href='/site/'>home</a>"
                "<img src='img/logo.png'></body></html>"
            )
        elif path == "/site/style.css":
            css = 'body{background:url("img/bg.png")} @import "extra.css";'
            self._send(200, css.encode(), {"Content-Type": "text/css"})
        elif path == "/site/extra.css":
            self._send(200, b"p{color:red}", {"Content-Type": "text/css"})
        elif path.startswith("/site/img/") or path == "/site/private/pixel.png":
            self._send(200, b"\x89PNG" + path.encode(), {"Content-Type": "image/png"})
        elif path in ("/site/dup1", "/site/dup2"):
            self._html("<html><head><title>Same</title></head><body>Same content</body></html>")
        elif path == "/site/redirect":
            self._send(301, b"", {"Location": "/site/page1"})
        elif path == "/site/missing":
            self._html("<html><body>Not found</body></html>", status=404)
        elif path == "/site/private/secret":
            self._html("<html><head><title>Secret</title></head><body>private</body></html>")
        elif path == "/site/calendar":
            day = int(query.split("=", 1)[1]) if "=" in query else 1
            self._html(f"<html><body><a href='calendar?day={day + 1}'>next day</a></body></html>")
        elif path == "/site/from-sitemap":
            self._html(
                "<html><head><title>From sitemap</title></head><body>only in sitemap</body></html>"
            )
        elif path == "/ext/lib.js":
            self._send(200, b"console.log(1)", {"Content-Type": "application/javascript"})
        else:
            self._send(404, b"", {})

    def _crawl_rules(self, path: str) -> None:
        """Pages for FR-CRW-01…05: redirects, requisites, encodings, ignore sets, lazy images."""
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        own = self.server.server_address[1]
        other = Handler.external_port if own != Handler.external_port else Handler.main_port
        far = f"http://127.0.0.1:{other}"
        if path == "/crw/move":
            self._send(301, b"", {"Location": f"http://127.0.0.1:{Handler.external_port}/crw/"})
        elif path.startswith("/crw/goal/"):
            self._goal(path)
        elif path == "/crw/":
            self._html(
                "<html><head><title>Rules</title>"
                f"<link rel='stylesheet' href='{far}/crw/fonts.css'></head><body>"
                "<iframe src='frame.html'></iframe>"
                "<img src='placeholder.gif' data-src='lazy.png'>"
                "<img data-srcset='s1.png 1x, s2.png 2x'><div data-bg='url(bg.png)'></div>"
                "<a href='cp1251'>1</a><a href='koi8'>2</a><a href='guess'>3</a>"
                "<a href='away'>4</a><a href='files/'>5</a><a href='loop'>6</a>"
                "<a href='chain?n=0'>7</a><a href='/wp-login.php?redirect_to=1'>8</a>"
                f"<a href='{far}/crw/elsewhere'>9</a><a href='gz'>10</a>"
                "</body></html>"
            )
        elif path == "/crw/fonts.css":
            self._send(200, b'@import "face.css";', {"Content-Type": "text/css"})
        elif path == "/crw/face.css":
            css = b"@font-face{font-family:x;src:url(font.woff2)}"
            self._send(200, css, {"Content-Type": "text/css"})
        elif path == "/crw/frame.html":
            self._html(
                "<html><body><img src='in-frame.png'><a href='from-frame'>x</a></body></html>"
            )
        elif path in ("/crw/from-frame", "/crw/only-from-far", "/crw/search"):
            self._html(f"<html><head><title>{path}</title></head><body>ok</body></html>")
        elif path == "/crw/cp1251":
            body = (
                '<html><head><meta charset="windows-1251"><title>Привет</title></head>'
                '<body><a href="search?q=привет">поиск</a></body></html>'
            )
            self._send(200, body.encode("cp1251"), {"Content-Type": "text/html"})
        elif path == "/crw/koi8":
            body = (
                '<html><head><meta http-equiv="Content-Type" content="text/html; charset=koi8-r">'
                '<title>Мир</title></head><body><a href="search?q=мир">поиск</a></body></html>'
            )
            self._send(200, body.encode("koi8_r"), {"Content-Type": "text/html"})
        elif path == "/crw/guess":
            body = (
                "<html><head><title>Угадай кодировку</title></head>"
                "<body><p>Русский текст без объявления кодировки</p></body></html>"
            )
            self._send(200, body.encode("cp1251"), {"Content-Type": "text/html"})
        elif path == "/crw/away":
            self._send(302, b"", {"Location": f"{far}/crw/far"})
        elif path == "/crw/far":
            main = f"http://127.0.0.1:{Handler.main_port}"
            self._html(
                "<html><head><title>Far</title></head><body><img src='far.png'>"
                f"<a href='{main}/crw/only-from-far'>back</a></body></html>"
            )
        elif path == "/crw/files/":
            self._html(
                "<html><head><title>Index of /crw/files</title></head><body>"
                "<a href='?C=N;O=D'>Name</a><a href='?C=M;O=A'>Last modified</a>"
                "<a href='data.txt'>data.txt</a></body></html>"
            )
        elif path == "/crw/files/data.txt":
            self._send(200, b"data", {"Content-Type": "text/plain"})
        elif path == "/crw/loop":
            self._send(302, b"", {"Location": "/crw/loop"})
        elif path == "/crw/chain":
            n = int(query.split("=", 1)[1])
            self._send(302, b"", {"Location": f"/crw/chain?n={n + 1}"})
        elif path.endswith((".png", ".gif", ".woff2")):
            self._send(200, b"\x89PNG" + path.encode(), {"Content-Type": "image/png"})
        else:
            self._crawl_rules_s(path, query)

    def _goal(self, path: str) -> None:
        """A small site for goal and priority (FR-CRW-18, FR-CRW-19): pages, a frame,
        documents, and requisites with and without an extension."""
        Handler.hits[path] += 1
        name = path.removeprefix("/crw/goal/")
        pages = {
            "": (
                "<html><head><title>Goal</title><link rel='stylesheet' href='style.css'>"
                "<link rel='icon' href='favicon.ico'><link rel='preload' as='font' href='font'>"
                "<script src='app.js'></script><script src='loader'></script></head><body>"
                "<img src='photo.jpg'><img src='img?id=1'><iframe src='frame'></iframe>"
                "<video src='clip.mp4'></video><a href='a'>a</a><a href='b'>b</a>"
                "<a href='report.pdf'>report</a><a href='data.csv'>data</a>"
                "<a href='files/scan.pdf'>scan</a></body></html>"
            ),
            "a": (
                "<html><head><title>Page a</title><link rel='stylesheet' href='style.css'>"
                "</head><body><img src='a.png'><a href='c'>c</a></body></html>"
            ),
            "b": "<html><head><title>Page b</title></head><body><a href='c'>c</a></body></html>",
            "c": "<html><head><title>Page c</title></head><body>last</body></html>",
            "frame": (
                "<html><head><title>Frame</title></head><body><img src='frame.png'>"
                "<p>framed text</p></body></html>"
            ),
        }
        files = {
            "style.css": (b"body{background:url(bg.png)}", "text/css"),
            "app.js": (b"var x = 1;", "application/javascript"),
            "loader": (b"var y = 2;", "application/javascript"),
            "font": (b"wOF2", "font/woff2"),
            "clip.mp4": (b"0123456789", "video/mp4"),
            "report.pdf": (b"%PDF-1.4", "application/pdf"),
            "files/scan.pdf": (b"%PDF-1.4 scan", "application/octet-stream"),
            "data.csv": (b"a,b\n1,2\n", "text/csv"),
        }
        if name in pages:
            self._html(pages[name])
        elif name in files:
            body, mime = files[name]
            self._send(200, body, {"Content-Type": mime})
        elif name in ("photo.jpg", "img", "a.png", "frame.png", "bg.png", "favicon.ico"):
            self._send(200, b"\x89PNG" + name.encode(), {"Content-Type": "image/png"})
        else:
            self._send(404, b"", {})

    def _stream(self, chunk: bytes, pause: float, seconds: float, headers: dict[str, str]) -> None:
        """A response without a length that goes on until the client leaves."""
        self.send_response(200)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        deadline = time.monotonic() + seconds
        try:
            while time.monotonic() < deadline:
                self.wfile.write(chunk)
                self.wfile.flush()
                time.sleep(pause)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _crawl_rules_s(self, path: str, query: str) -> None:
        """Pages for FR-CRW-06…12 and FR-NET-09…11."""
        Handler.hits[path] += 1
        hits = Handler.hits[path]
        if path == "/crw/elsewhere":
            self._html(
                "<html><head><title>Elsewhere</title></head><body>"
                "<img src='elsewhere.png'><a href='deeper'>deeper</a></body></html>"
            )
        elif path in (
            "/crw/deeper",
            "/crw/gz-child",
            "/crw/sess/a",
            "/crw/sess/b",
            "/crw/sess/c",
            "/crw/sess/d",
        ):
            self._html(f"<html><head><title>{path}</title></head><body>ok</body></html>")
        elif path == "/crw/gz":
            body = gzip.compress(b"<html><body><a href='gz-child'>child</a></body></html>")
            self._send(
                200, body, {"Content-Type": "text/html; charset=utf-8", "Content-Encoding": "gzip"}
            )
        elif path == "/crw/media/":
            self._html(
                "<html><body><a href='/crw/movie.mp4'>m</a><a href='/crw/clip'>c</a>"
                "<a href='/crw/stream'>s</a><a href='/crw/files/archive.zip'>z</a>"
                "<a href='/crw/doc.pdf'>d</a><a href='/crw/away'>r</a></body></html>"
            )
        elif path in ("/crw/movie.mp4", "/crw/clip"):
            self._send(200, b"0123456789", {"Content-Type": "video/mp4"})
        elif path == "/crw/files/archive.zip":
            self._send(200, b"PK\x03\x04", {"Content-Type": "application/zip"})
        elif path == "/crw/doc.pdf":
            self._send(200, b"%PDF-1.4", {"Content-Type": "application/pdf"})
        elif path == "/crw/stream":
            self._stream(
                b"\xff\xfb" * 512, 0.05, 10, {"Content-Type": "audio/mpeg", "icy-name": "t"}
            )
        elif path == "/crw/slowbody":
            self._stream(b"x" * 1000, 0.1, 10, {"Content-Type": "application/octet-stream"})
        elif path == "/crw/sess/":
            self._html(
                "<html><body><a href='a;jsessionid=ABC123?x=1'>a</a>"
                "<a href='b?PHPSESSID=0123456789abcdef0123456789'>b</a>"
                "<a href='c?sid=5'>c</a><a href='d?sid=0123456789abcdef0123456789abcdef'>d</a>"
                "<a href='insist'>i</a></body></html>"
            )
        elif path.startswith("/crw/sess/insist"):
            if ";jsessionid=" in path:
                self._html("<html><head><title>Insist</title></head><body>ok</body></html>")
            else:
                self._send(302, b"", {"Location": "/crw/sess/insist;jsessionid=XYZ"})
        elif path == "/crw/retry/":
            self._html(
                "<html><body><a href='flaky'>f</a><a href='always'>a</a>"
                "<a href='slow'>s</a></body></html>"
            )
        elif path == "/crw/retry/always" or (path == "/crw/retry/flaky" and hits == 1):
            self._send(503, b"busy", {"Retry-After": "0"})
        elif path == "/crw/retry/slow" and hits == 1:
            time.sleep(2)
            self._html("<html><body>late</body></html>")
        elif path in ("/crw/retry/flaky", "/crw/retry/slow"):
            self._html(f"<html><head><title>{path}</title></head><body>ok</body></html>")
        elif path == "/crw/lang":
            lang = self.headers.get("Accept-Language", "")
            self._html(f"<html><head><title>lang {lang}</title></head><body>ok</body></html>")
        elif path == "/crw/cookie/set":
            body = b"<html><body><a href='check'>check</a></body></html>"
            self._send(200, body, {"Content-Type": "text/html", "Set-Cookie": "lang=ru; Path=/"})
        elif path == "/crw/cookie/check":
            cookie = self.headers.get("Cookie", "")
            self._html(f"<html><head><title>cookie {cookie}</title></head><body>ok</body></html>")
        elif path == "/crw/ajax/":
            # the AJAX crawling scheme of 2009-2015: #! links and an HTML snapshot
            state = (
                query.split("_escaped_fragment_=", 1)[1] if "_escaped_fragment_=" in query else None
            )
            title = "Ajax app" if state is None else f"Snapshot {state or 'home'}"
            self._html(
                f"<html><head><title>{title}</title><meta name='fragment' content='!'></head>"
                "<body><a href='#!/news/1'>news</a></body></html>"
            )
        elif path == "/crw/cal/":
            # an endless calendar: every day looks the same apart from its numbers
            day = int(query.split("=", 1)[1]) if "=" in query else 0
            self._html(
                f"<html><head><title>Day {day}</title></head><body><h1>Events</h1>"
                f"<p>No events on 2024-05-{day:02d}</p>"
                f"<input type='hidden' name='csrf' value='{day * 7919:x}'>"
                f"<a href='?d={day + 1}'>next day</a></body></html>"
            )
        elif path == "/crw/js/":
            self._html(
                "<html><head><script src='app.js'></script><script>"
                "var img = \"/crw/js/from-inline.png\"; var page = '/crw/js/page.html';"
                'var api = "/crw/js/api/items"; var out = "http://example.invalid/x.png";'
                "</script></head><body>js</body></html>"
            )
        elif path == "/crw/js/app.js":
            body = b"load('/crw/js/from-file.css'); fetch(`/crw/js/${id}.png`);"
            self._send(200, body, {"Content-Type": "application/javascript"})
        elif path == "/crw/js/page.html":
            self._html("<html><head><title>From JS</title></head><body>ok</body></html>")
        elif path == "/crw/js/from-file.css":
            self._send(200, b"p{}", {"Content-Type": "text/css"})
        elif path == "/crw/gone/":
            links = "".join(f'<a href="/crw/gone/{i}">{i}</a>' for i in range(1, 6))
            self._html(f"<html><head><title>Going away</title></head><body>{links}</body></html>")
        elif path.startswith("/crw/gone/"):
            if Handler.gone:
                self.close_connection = True  # the host went away: no answer at all
            else:
                self._html(f"<html><head><title>{path}</title></head><body>back</body></html>")
        elif path == "/crw/stall/":
            links = "".join(f'<a href="/crw/stall/{i}">{i}</a>' for i in range(1, 6))
            self._html(f"<html><head><title>Stalling</title></head><body>{links}</body></html>")
        elif path.startswith("/crw/stall/"):
            if Handler.stalls > 0:
                Handler.stalls -= 1
                self.close_connection = True  # a short outage
            else:
                self._html(f"<html><head><title>{path}</title></head><body>ok</body></html>")
        elif path.startswith("/crw/n/"):
            self._html(f"<html><head><title>{path}</title></head><body>ok</body></html>")
        else:
            self._send(404, b"", {})


@contextmanager
def serve() -> Iterator[str]:
    servers = [ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
    Handler.main_port = servers[0].server_address[1]
    Handler.external_port = servers[1].server_address[1]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{servers[0].server_address[1]}"
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
