"""A fake WordPress site and a fake wparc for tests of ``cms.wordpress.api``.

The site is served by a local HTTP server; its REST API follows WordPress 6.x (``/wp-json/``
index with routes, ``X-WP-Total`` and ``X-WP-TotalPages`` on lists, 401 for closed routes).
Records are made up for the tests.

The fake wparc is a Python script that mimics the CLI and the output of wparc 1.0.8: the
commands ``ping``, ``dump`` and ``getfiles``, the option checks of Typer (an unknown option
is exit code 2), log lines in the format of the logging module, ``DOMAIN/data/*.jsonl`` and
``DOMAIN/files/<URL path>``. ``FAKE_WPARC_VERSION=1.0.9`` adds the options of 1.0.9, and
``1.0.10`` also ends a route that repeats its list; older ones read it forever. Public
host names go to the local server through ``FAKE_WPARC_HOSTS``; a login comes from the file
named by ``NETRC``, as requests reads it. Every call is appended to ``FAKE_WPARC_CALLS``.
"""

from __future__ import annotations

import base64
import json
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qsl, urlsplit

HOST = "blog.example.test"
PUBLIC = f"https://{HOST}"
UPLOADS = f"{PUBLIC}/wp-content/uploads/2024/05"
LOGIN = "archivist@example.test"
PASSWORD = "abcd EFGH 1234 ijkl MNOP 5678"
"""An application password as WordPress shows it: with spaces."""
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
PDF = b"%PDF-1.4\n% fake report\n%%EOF\n"
FILES = {
    "/wp-content/uploads/2024/05/photo.png": (PNG, "image/png"),
    "/wp-content/uploads/2024/05/report.pdf": (PDF, "application/pdf"),
}

USERS = [
    {
        "id": 1,
        "name": "Анна Редактор",
        "url": "",
        "description": "<p>Пишет о городе</p>",
        "link": f"{PUBLIC}/author/anna/",
        "slug": "anna",
        "avatar_urls": {"24": "https://secure.gravatar.com/avatar/0?s=24"},
        "meta": [],
        "email": "anna@example.test",
        "_links": {"self": [{"href": f"{PUBLIC}/wp-json/wp/v2/users/1"}]},
    }
]
CATEGORIES = [
    {
        "id": 3,
        "count": 2,
        "description": "",
        "link": f"{PUBLIC}/category/news/",
        "name": "Новости",
        "slug": "news",
        "taxonomy": "category",
        "parent": 0,
    },
    {
        "id": 4,
        "count": 1,
        "description": "Городские новости",
        "link": f"{PUBLIC}/category/news/city/",
        "name": "Город",
        "slug": "city",
        "taxonomy": "category",
        "parent": 3,
    },
]
TAGS = [
    {
        "id": 7,
        "count": 1,
        "description": "",
        "link": f"{PUBLIC}/tag/archive/",
        "name": "архив",
        "slug": "archive",
        "taxonomy": "post_tag",
    }
]
MEDIA = [
    {
        "id": 20,
        "date_gmt": "2024-05-01T09:00:00",
        "modified_gmt": "2024-05-01T09:00:00",
        "link": f"{PUBLIC}/2024/05/first/photo/",
        "title": {"rendered": "Фото &#8212; площадь"},
        "author": 1,
        "post": 10,
        "alt_text": "Площадь",
        "caption": {"rendered": "<p>Площадь утром</p>"},
        "description": {"rendered": "<p><img src='x'></p>"},
        "media_type": "image",
        "mime_type": "image/png",
        "media_details": {
            "width": 1,
            "height": 1,
            "file": "2024/05/photo.png",
            "sizes": {
                "thumbnail": {
                    "file": "photo-150x150.png",
                    "source_url": f"{UPLOADS}/photo-150x150.png",
                }
            },
        },
        "source_url": f"{UPLOADS}/photo.png",
        "guid": {"rendered": f"http://{HOST}/wp-content/uploads/2024/05/photo.png"},
    },
    {
        "id": 21,
        "date_gmt": "2024-05-02T09:00:00",
        "modified_gmt": "2024-05-02T09:00:00",
        "link": f"{PUBLIC}/report/",
        "title": {"rendered": "Отчёт"},
        "author": 1,
        "post": 30,
        "alt_text": "",
        "caption": {"rendered": ""},
        "mime_type": "application/pdf",
        "media_type": "file",
        "source_url": f"{UPLOADS}/report.pdf",
    },
    {
        "id": 22,
        "title": {"rendered": "Hostile"},
        "author": 1,
        "post": 0,
        "mime_type": "text/plain",
        "source_url": f"{PUBLIC}/wp-content/../../../../escaped.txt",
    },
    {
        "id": 23,
        "title": {"rendered": "Lost"},
        "author": 1,
        "post": 0,
        "mime_type": "image/png",
        "source_url": f"{UPLOADS}/lost.png",
    },
]
POST_10 = (
    "<!-- wp:paragraph --><p style='color:red' onclick='steal()'>Первая запись "
    "<a href='https://example.org/'>ссылка</a> и <a href='javascript:alert(1)'>плохая</a>.</p>"
    "<script>alert('x')</script>"
    f"<figure><img src='{UPLOADS}/photo-150x150.png' alt='Площадь' width='150' "
    f"srcset='{UPLOADS}/photo-150x150.png 150w, {UPLOADS}/photo.png 1w'>"
    "<figcaption>Площадь</figcaption></figure>"
    f"<p><a href='/wp-content/uploads/2024/05/report.pdf'>Отчёт PDF</a></p>"
    "<img src='https://tracker.example.org/pixel.gif' alt='счётчик'>"
    "<iframe src='https://www.youtube.com/embed/xyz'></iframe>"
    "<table><tr><td colspan='2' style='x'>ячейка</td></tr></table>"
    "<form action='/x'><input name='q'></form>"
)
POSTS = [
    {
        "id": 10,
        "date_gmt": "2024-05-01T10:00:00",
        "modified_gmt": "2024-05-03T10:00:00",
        "slug": "first",
        "status": "publish",
        "type": "post",
        "link": f"{PUBLIC}/2024/05/first/",
        "title": {"rendered": "Первая &laquo;запись&raquo;"},
        "content": {"rendered": POST_10, "protected": False},
        "excerpt": {"rendered": "<p>Первая запись</p>", "protected": False},
        "author": 1,
        "featured_media": 20,
        "categories": [3, 4],
        "tags": [7],
        "_links": {"self": [{"href": f"{PUBLIC}/wp-json/wp/v2/posts/10"}]},
    },
    {
        "id": 11,
        "date_gmt": "2024-05-04T10:00:00",
        "modified_gmt": "2024-05-04T10:00:00",
        "slug": "second",
        "status": "publish",
        "type": "post",
        "link": f"{PUBLIC}/2024/05/second/",
        "title": {"rendered": "Вторая"},
        "content": {"rendered": "<p>Вторая запись</p>", "protected": False},
        "author": 1,
        "featured_media": 0,
        "categories": [3],
        "tags": [],
    },
    {
        "id": 12,
        "date_gmt": "2024-05-05T10:00:00",
        "modified_gmt": "2024-05-05T10:00:00",
        "slug": "closed",
        "status": "publish",
        "type": "post",
        "link": f"{PUBLIC}/2024/05/closed/",
        "title": {"rendered": "Под паролем"},
        "content": {"rendered": "", "protected": True},
        "author": 1,
        "featured_media": 0,
        "categories": [],
        "tags": [],
    },
]
PAGES = [
    {
        "id": 30,
        "date_gmt": "2024-01-01T10:00:00",
        "modified_gmt": "2024-01-01T10:00:00",
        "slug": "about",
        "link": f"{PUBLIC}/about/",
        "title": {"rendered": "О блоге"},
        "content": {"rendered": "<h2>О нас</h2><p>Блог о городе.</p>", "protected": False},
        "author": 1,
        "parent": 0,
        "menu_order": 0,
    },
    {
        "id": 31,
        "date_gmt": "2024-01-02T10:00:00",
        "modified_gmt": "2024-01-02T10:00:00",
        "slug": "team",
        "link": f"{PUBLIC}/about/team/",
        "title": {"rendered": "Команда"},
        "content": {"rendered": "<p>Мы</p>", "protected": False},
        "author": 1,
        "parent": 30,
        "menu_order": 1,
    },
]
COMMENTS = [
    {
        "id": 40,
        "post": 10,
        "parent": 0,
        "author": 0,
        "author_name": "Иван",
        "author_url": "",
        "author_email": "ivan@example.test",
        "author_ip": "192.0.2.7",
        "date_gmt": "2024-05-02T12:00:00",
        "content": {"rendered": "<p>Спасибо!<script>x()</script></p>"},
        "link": f"{PUBLIC}/2024/05/first/#comment-40",
        "status": "approved",
        "type": "comment",
    },
    {
        "id": 41,
        "post": 10,
        "parent": 40,
        "author": 1,
        "author_name": "Анна Редактор",
        "date_gmt": "2024-05-02T13:00:00",
        "content": {"rendered": "<p>Пожалуйста</p>"},
        "link": f"{PUBLIC}/2024/05/first/#comment-41",
        "status": "approved",
        "type": "comment",
    },
]
PLUGIN_ITEMS = [{"id": 1, "name": "item"}]
LISTS: dict[str, list[dict[str, Any]]] = {
    "/wp/v2/posts": POSTS,
    "/wp/v2/pages": PAGES,
    "/wp/v2/media": MEDIA,
    "/wp/v2/comments": COMMENTS,
    "/wp/v2/users": USERS,
    "/wp/v2/categories": CATEGORIES,
    "/wp/v2/tags": TAGS,
    "/myplugin/v1/items": PLUGIN_ITEMS,
}
LANGUAGES = [{"slug": slug, "locale": slug, "term_id": n} for n, slug in enumerate("abcde", 1)]
"""The route ``/pll/v1/languages`` of Polylang: a list without ``X-WP-TotalPages``."""
DICTS = {"/wp/v2/types": {"post": {"name": "Posts", "slug": "post"}}}
CLOSED = {"/wp/v2/settings"}
HOME = f"""<!DOCTYPE html><html><head><title>Городской блог</title>
<meta name="generator" content="WordPress 6.6">
<link rel='stylesheet' href='{PUBLIC}/wp-includes/css/style.css'></head>
<body><p>Блог</p></body></html>"""


def _route(path: str, *, paged: bool) -> dict[str, Any]:
    args = {"page": {}, "per_page": {}, "context": {}} if paged else {"context": {}}
    return {
        "namespace": path.split("/")[1] + "/" + path.split("/")[2] if path != "/" else "",
        "methods": ["GET"],
        "endpoints": [{"methods": ["GET"], "args": args}],
        "_links": {"self": [{"href": f"{PUBLIC}/wp-json{path}"}]},
    }


def index() -> dict[str, Any]:
    routes: dict[str, Any] = {"/": {"namespace": "", "methods": ["GET"], "endpoints": []}}
    for path in LISTS:
        routes[path] = _route(path, paged=True)
    if Handler.languages is not None:
        routes["/pll/v1/languages"] = _route("/pll/v1/languages", paged=True)
    for path in (*DICTS, *CLOSED):
        routes[path] = _route(path, paged=False)
    routes["/wp/v2/posts/(?P<id>[\\d]+)"] = {"namespace": "wp/v2", "endpoints": []}
    return {
        "name": "Городской блог",
        "url": PUBLIC,
        "namespaces": ["oembed/1.0", "wp/v2", "myplugin/v1"],
        "routes": routes,
    }


class Handler(BaseHTTPRequestHandler):
    """The fake site; class attributes switch behaviors between tests."""

    rest_api: ClassVar[bool] = True
    users_need_login: ClassVar[bool] = True
    languages: ClassVar[str | None] = None
    """The route of Polylang: ``None`` without it, ``same`` for a list that ignores ``page``,
    ``pages`` for one that follows it."""
    answer: ClassVar[Callable[[str, dict[str, str]], tuple[int, Any, dict[str, str]] | None]]
    """What the site says instead of a list (status, JSON, headers), or ``None``."""
    page: ClassVar[Callable[[str, Message], tuple[int, bytes, str, dict[str, str]] | None]]
    """What the site shows at a path that is not of its API: status, body, type, headers."""
    requests: ClassVar[list[tuple[str, str | None]]] = []
    """``(path with query, Authorization)`` of every request."""

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        auth = self.headers.get("Authorization")
        Handler.requests.append((self.path, auth))
        path = parts.path
        shown = None if path.startswith("/wp-json") else Handler.page(self.path, self.headers)
        if shown is not None:
            self._send(*shown)
        elif path == "/":
            link = f'<{PUBLIC}/wp-json/>; rel="https://api.w.org/"'
            self._send(200, HOME.encode(), "text/html; charset=utf-8", {"Link": link})
        elif path in FILES:
            body, mime = FILES[path]
            self._send(200, body, mime)
        elif path.startswith("/wp-json"):
            self._api(path.removeprefix("/wp-json") or "/", dict(parse_qsl(parts.query)), auth)
        else:
            self._send(404, b"not found", "text/plain")

    def _api(self, route: str, query: dict[str, str], auth: str | None) -> None:
        if not self.rest_api:
            self._json(404, {"code": "rest_no_route", "message": "No route"})
            return
        if route == "/":
            self._json(200, index())
            return
        if route in CLOSED or (route == "/wp/v2/users" and self.users_need_login):
            expected = (
                "Basic "
                + base64.b64encode(f"{LOGIN}:{PASSWORD.replace(' ', '')}".encode()).decode()
            )
            if route in CLOSED or auth != expected:
                self._json(401, {"code": "rest_forbidden", "message": "Sorry"})
                return
        if route in DICTS:
            self._json(200, DICTS[route])
            return
        if route == "/pll/v1/languages" and self.languages is not None:
            size = int(query.get("per_page", "10"))
            start = (int(query.get("page", "1")) - 1) * size
            same = self.languages == "same"
            self._json(200, LANGUAGES if same else LANGUAGES[start : start + size])
            return
        other = Handler.answer(route, query)
        if other is not None:
            self._json(*other)
            return
        items = LISTS.get(route)
        if items is None:
            self._json(404, {"code": "rest_no_route", "message": "No route"})
            return
        per_page = int(query.get("per_page", "10"))
        page = int(query.get("page", "1"))
        pages = max(1, -(-len(items) // per_page))
        if page > pages:
            self._json(400, {"code": "rest_post_invalid_page_number"})
            return
        chunk = items[(page - 1) * per_page : page * per_page]
        if query.get("_fields") == "id":
            chunk = [{"id": item["id"]} for item in chunk]
        headers = {"X-WP-Total": str(len(items)), "X-WP-TotalPages": str(pages)}
        self._json(200, chunk, headers)

    def _json(self, status: int, data: Any, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self._send(status, body, "application/json; charset=UTF-8", headers)

    def _send(
        self, status: int, body: bytes, mime: str, headers: dict[str, str] | None = None
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


Handler.answer = lambda route, query: None
Handler.page = lambda path, headers: None


@contextmanager
def serve() -> Iterator[str]:
    """The fake site on a local port; yields its origin."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


FAKE_WPARC = r"""
import base64, errno, json, logging, netrc, os, sqlite3, sys, time
import urllib.error, urllib.request
from urllib.parse import quote, urlparse, urlsplit

VERSION = os.environ.get("FAKE_WPARC_VERSION", "1.0.8")
NEWER = tuple(int(p) for p in VERSION.split(".")) >= (1, 0, 9)
ENDS_REPEATS = tuple(int(p) for p in VERSION.split(".")) >= (1, 0, 10)
HOSTS = json.loads(os.environ.get("FAKE_WPARC_HOSTS", "{}"))
UA = "Mozilla/5.0 (Linux; Android 6.0; Nexus 5 Build MRA58N) wparc-fake"
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
PUBLIC_LIST = {"/wp/v2/posts", "/wp/v2/pages", "/wp/v2/media", "/wp/v2/comments",
               "/wp/v2/users", "/wp/v2/categories", "/wp/v2/tags"}
PUBLIC_DICT = {"/wp/v2/types"}
PROTECTED = {"/wp/v2/settings"}

FLAGS = {"-v", "--verbose", "--no-verify-ssl"}
VALUES = set()
COMMANDS = {
    "ping": ({"--https", "--no-https"}, {"--timeout"}),
    "dump": ({"--https", "--no-https", "--all", "-a"},
             {"--timeout", "--page-size", "--retry-count"}),
    "getfiles": (set(), set()),
}
if NEWER:
    COMMANDS["ping"][1].update({"--user", "--password", "--proxy", "--rate-limit"})
    COMMANDS["dump"][0].add("--index")
    COMMANDS["dump"][1].update({"--user", "--password", "--proxy", "--rate-limit",
                                "--workers", "-w"})
    COMMANDS["getfiles"][0].add("--no-resume")
    COMMANDS["getfiles"][1].update({"--workers", "-w"})

args = sys.argv[1:]
calls = os.environ.get("FAKE_WPARC_CALLS")
if calls:
    netrc_path = os.environ.get("NETRC")
    text = None
    if netrc_path and os.path.isfile(netrc_path) and netrc_path != os.devnull:
        with open(netrc_path) as fh:
            text = fh.read()
    with open(calls, "a") as fh:
        fh.write(json.dumps({"argv": args, "cwd": os.getcwd(), "netrc": netrc_path,
                             "netrc_text": text}) + "\n")
if not args or args[0] not in COMMANDS:
    print("Usage: wparc [OPTIONS] COMMAND [ARGS]...", file=sys.stderr)
    sys.exit(2)
command, rest = args[0], args[1:]
flags, values = COMMANDS[command]
options, positional = {}, []
i = 0
while i < len(rest):
    word = rest[i]
    if word.startswith("-"):
        if word in FLAGS or word in flags:
            options[word] = True
        elif word in values:
            options[word] = rest[i + 1]
            i += 1
        else:
            print(f"Error: No such option: {word}", file=sys.stderr)
            sys.exit(2)
    else:
        positional.append(word)
    i += 1
if len(positional) != 1:
    print("Error: Missing argument 'DOMAIN'.", file=sys.stderr)
    sys.exit(2)
domain = positional[0]
if ":" in domain or "/" in domain:
    print(f"Error: Invalid domain: Invalid domain '{domain}'", file=sys.stderr)
    sys.exit(1)
scheme = "http" if "--no-https" in options else "https"


def auth_for(host):
    path = os.environ.get("NETRC")
    if not path or not os.path.isfile(path):
        return None
    try:
        found = netrc.netrc(path).authenticators(host)
    except (netrc.NetrcParseError, OSError):
        return None
    if not found:
        return None
    token = base64.b64encode(f"{found[0]}:{found[2]}".encode()).decode()
    return "Basic " + token


class HTTPError(Exception):
    def __init__(self, code, reason, url):
        self.code = code
        kind = "Client" if code < 500 else "Server"
        super().__init__(f"{code} {kind} Error: {reason} for url: {url}")


def get(url):
    parts = urlsplit(url)
    origin = HOSTS.get(parts.hostname)
    if origin is None:
        raise OSError(f"Failed to resolve '{parts.hostname}'")
    # requests, which wparc uses, encodes what is not ASCII
    real = origin + quote(parts.path, safe="/%:@!$&'()*+,;=~")
    real += f"?{parts.query}" if parts.query else ""
    request = urllib.request.Request(real, headers={"User-Agent": UA})
    auth = auth_for(parts.hostname)
    if auth:
        request.add_header("Authorization", auth)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.read(), dict(response.headers)
        except urllib.error.HTTPError as exc:
            raise HTTPError(exc.code, exc.reason, url) from None
        except urllib.error.URLError as exc:
            # macOS sometimes gives up a connection to 127.0.0.1 before it reaches the server
            if attempt == 2 or getattr(exc.reason, "errno", None) != errno.ETIMEDOUT:
                raise


def api_root():
    url = f"{scheme}://{domain}/wp-json/"
    try:
        body, _ = get(url)
    except HTTPError as exc:
        print(f"Error: WordPress API error for {url} (HTTP {exc.code}): {exc}", file=sys.stderr)
        sys.exit(1)
    except OSError as exc:
        print(f"Error: WordPress API error for {url}: {exc}", file=sys.stderr)
        sys.exit(1)
    return url, json.loads(body)


def self_url(info):
    links = info.get("_links", {}).get("self")
    if isinstance(links, list) and links:
        return links[0]["href"]
    return None


def dump_list(url, route, folder, size, retries):
    outfile = os.path.join(folder, route.strip("/").replace("/", "_") + ".jsonl")
    out, page, total_pages = [], 0, None
    while True:
        page += 1
        page_url = f"{url}?page={page}&order=asc&orderby=id&per_page={size}"
        for attempt in range(1, retries + 1):
            try:
                body, headers = get(page_url)
                break
            except (HTTPError, OSError) as exc:
                if attempt == retries:
                    logging.error(f"Failed to fetch page {page} after {retries} retries: {exc}")
                    return
                logging.warning(f"Retry {attempt}/{retries} for page {page}: {exc}")
        if page == 1:
            total_pages = int(headers.get("X-WP-TotalPages", "0") or 0) or None
        if total_pages:
            logging.info("Processing page %d of %d for %s" % (page, total_pages, route))
        else:
            logging.info("Processing page %d of %s" % (page, route))
            time.sleep(0.05)
        data = json.loads(body)
        if not isinstance(data, list) or not data:
            break
        if ENDS_REPEATS and not total_pages and out[-len(data):] == data:
            break
        out.extend(data)
        if total_pages and page >= total_pages:
            break
    with open(outfile, "w", encoding="utf8") as fh:
        for row in out:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def dump_dict(url, route, folder):
    body, _ = get(url)
    with open(os.path.join(folder, route.strip("/").replace("/", "_") + ".json"), "wb") as fh:
        fh.write(body)


if command == "ping":
    url, document = api_root()
    print(f"\n✓ Endpoint {url} is OK")
    print(f"✓ Total routes: {len(document['routes'])}")
    sys.exit(0)

if command == "dump":
    url, document = api_root()
    folder = os.path.join(domain, "data")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "wp-json.json"), "w", encoding="utf8") as fh:
        fh.write(json.dumps(document, ensure_ascii=False))
    routes = document["routes"]
    logging.info("Total routes %d" % len(routes))
    size = int(options.get("--page-size", 100))
    retries = int(options.get("--retry-count", 5))
    done = skipped = 0
    for route, info in routes.items():
        try:
            link = self_url(info)
            if route in PROTECTED:
                skipped += 1
            elif route in PUBLIC_LIST or ("?P" not in route and link and
                    "page" in (info.get("endpoints") or [{}])[0].get("args", {})):
                logging.info("Dump objects route %s" % route)
                dump_list(link, route, folder, size, retries)
                done += 1
            elif route in PUBLIC_DICT:
                logging.info("Dump dict route %s" % route)
                dump_dict(link, route, folder)
                done += 1
            elif "?P" in route:
                logging.info("[!] Route %s is unknown and has regexp. Skip" % route)
                skipped += 1
            else:
                skipped += 1
        except Exception as exc:
            logging.error(f"Error processing route {route}: {exc}")
            skipped += 1
    if "--index" in options:
        db = sqlite3.connect(os.path.join(domain, "index.sqlite3"))
        db.execute("CREATE TABLE IF NOT EXISTS records (id INTEGER, source_file TEXT)")
        db.commit()
        db.close()
    print(f"\n✓ Data collection complete: {done} routes processed, {skipped} skipped")
    sys.exit(0)

if command == "getfiles":
    media = os.path.join(domain, "data", "wp_v2_media.jsonl")
    if not os.path.exists(media):
        print(f"Error: Media file not found: {media}", file=sys.stderr)
        sys.exit(1)
    downloaded = failed = skipped = 0
    with open(media, encoding="utf8") as fh:
        urls = [json.loads(line)["source_url"] for line in fh if line.strip()]
    for url in urls:
        # as wparc 1.0.8: the URL path joined as it is, without any check
        target = os.path.join(domain, "files", urlparse(url).path.lstrip("/"))
        if os.path.exists(target):
            skipped += 1
            continue
        try:
            body, _ = get(url)
        except (HTTPError, OSError) as exc:
            logging.debug(f"Failed to download {url}: {exc}")
            failed += 1
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as out:
            out.write(body)
        downloaded += 1
    with open(os.path.join(domain, ".wparc_checkpoint.json"), "w") as fh:
        json.dump({"downloaded_files": [], "last_updated": time.time()}, fh)
    print(f"\n✓ File download complete: {downloaded} downloaded, {failed} failed, "
          f"{skipped} skipped")
    sys.exit(0)
"""


def install_wparc(root: Path, version: str = "1.0.8") -> Path:
    """The fake wparc in the managed layout ``root/wparc/<version>/bin/wparc`` with the
    ``wparc-<version>.dist-info`` that tells its version (as ``uv tool install`` leaves it)."""
    env = root / "wparc" / version
    script = env / "bin" / "wparc"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(f"#!{sys.executable}\n{FAKE_WPARC}", encoding="utf-8")
    script.chmod(0o755)
    python = f"python{sys.version_info.major}.{sys.version_info.minor}"
    info = env / "lib" / python / "site-packages" / f"wparc-{version}.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "METADATA").write_text(f"Name: wparc\nVersion: {version}\n", encoding="utf-8")
    return script


def calls(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
