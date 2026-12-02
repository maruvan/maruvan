"""Small fake wikis for strategy tests: each one answers like the API of its engine."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

Reply = tuple[int, dict[str, str] | list[tuple[str, str]], bytes]
"""Status, headers (a list of pairs may repeat a name) and body."""
App = Callable[[str, str, dict[str, str], bytes], Reply]


def json_reply(data: Any, status: int = 200, headers: dict[str, str] | None = None) -> Reply:
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    return status, {"Content-Type": "application/json; charset=utf-8", **(headers or {})}, body


def html_reply(text: str, status: int = 200) -> Reply:
    return status, {"Content-Type": "text/html; charset=utf-8"}, text.encode("utf-8")


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _serve(self) -> None:
        parts = urlsplit(self.path)
        query = {k: v[-1] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        server: Any = self.server
        server.log.append((self.command, self.path, body))
        status, headers, payload = server.app(self.command, parts.path, query, body)
        self.send_response(status)
        for name, value in headers.items() if isinstance(headers, dict) else headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = _serve
    do_POST = _serve


@contextmanager
def serve_app(app: App) -> Iterator[tuple[str, list[tuple[str, str, bytes]]]]:
    """Run ``app`` on a local port; yields the base URL and the request log."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    log: list[tuple[str, str, bytes]] = []
    server.app = app  # type: ignore[attr-defined]
    server.log = log  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", log
    finally:
        server.shutdown()
        server.server_close()


# --- MediaWiki ------------------------------------------------------------------------------

LOGO = b"\x89PNG\r\n\x1a\n" + b"logo" * 100
MW_PAGES: list[dict[str, Any]] = [
    {
        "pageid": 1,
        "ns": 0,
        "title": "Main Page",
        "revisions": [
            {
                "revid": 10,
                "parentid": 0,
                "user": "Admin",
                "userid": 1,
                "timestamp": "2020-01-01T00:00:00Z",
                "comment": "Created page",
                "size": 12,
                "sha1": hashlib.sha1(b"Hello & <wiki>").hexdigest(),
                "content": "Hello & <wiki>",
            },
            {
                "revid": 11,
                "parentid": 10,
                "user": "192.0.2.1",
                "userid": 0,
                "anon": True,
                "minor": True,
                "timestamp": "2020-02-01T00:00:00Z",
                "comment": "typo",
                "size": 20,
                "sha1": hashlib.sha1(b"Hello & <wiki> [[Logo.png]]").hexdigest(),
                "content": "Hello & <wiki> [[Logo.png]]",
            },
            {
                "revid": 12,
                "parentid": 11,
                "user": "Editor",
                "userid": 2,
                "timestamp": "2021-03-01T00:00:00Z",
                "comment": "Обновление",
                "size": 30,
                "sha1": hashlib.sha1("Привет, вики [[File:Logo.png]]".encode()).hexdigest(),
                "content": "Привет, вики [[File:Logo.png]]",
            },
        ],
    },
    {
        "pageid": 2,
        "ns": 0,
        "title": "Second",
        "revisions": [
            {
                "revid": 20,
                "parentid": 0,
                "user": "Admin",
                "userid": 1,
                "timestamp": "2022-01-01T00:00:00Z",
                "comment": "",
                "size": 6,
                "sha1": hashlib.sha1(b"second").hexdigest(),
                "content": "second",
            }
        ],
    },
    {
        "pageid": 3,
        "ns": 1,
        "title": "Talk:Main Page",
        "revisions": [
            {
                "revid": 30,
                "parentid": 0,
                "userhidden": True,
                "commenthidden": True,
                "timestamp": "2022-02-01T00:00:00Z",
                "size": 4,
                "sha1": hashlib.sha1(b"talk").hexdigest(),
                "content": "talk",
            }
        ],
    },
    {
        "pageid": 4,
        "ns": 6,
        "title": "File:Logo.png",
        "revisions": [
            {
                "revid": 40,
                "parentid": 0,
                "user": "Admin",
                "userid": 1,
                "timestamp": "2020-01-02T00:00:00Z",
                "comment": "upload",
                "size": 4,
                "sha1": hashlib.sha1(b"logo").hexdigest(),
                "content": "logo",
            }
        ],
    },
]


class FakeMediaWiki:
    """MediaWiki 1.39 with ``formatversion=2``, or 1.19 (``legacy``) with ``query-continue``."""

    def __init__(self, *, legacy: bool = False, page_size: int = 2, private: bool = False) -> None:
        self.legacy = legacy
        self.page_size = page_size
        self.private = private
        self.base = ""
        self.lag_once = True
        self.file_headers: list[tuple[str, str]] = []

    def __call__(self, method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        if path in ("/", "/wiki/Main_Page"):
            return html_reply(
                "<html><head><title>Main Page - Test Wiki</title>"
                '<meta name="generator" content="MediaWiki 1.39.5">'
                '<link rel="EditURI" type="application/rsd+xml" '
                f'href="{self.base}/w/api.php?action=rsd"></head>'
                "<body>wiki</body></html>"
            )
        if path == "/images/Logo.png":
            return 200, [("Content-Type", "image/png"), *self.file_headers], LOGO
        if path != "/w/api.php":
            return 404, {}, b""
        if self.private:
            return json_reply({"error": {"code": "readapidenied", "info": "You need read rights"}})
        if query.get("maxlag") and self.lag_once and query.get("list") == "allimages":
            self.lag_once = False
            return json_reply(
                {"error": {"code": "maxlag", "info": "Waiting for db: 6 seconds lagged"}},
                headers={"Retry-After": "0", "MediaWiki-API-Error": "maxlag"},
            )
        if query.get("meta") == "siteinfo":
            return json_reply(self._siteinfo())
        if query.get("list") == "allpages":
            return self._allpages(query)
        if query.get("prop") == "info|revisions":
            return self._revisions(query)
        if query.get("list") == "allimages":
            return json_reply(
                self._wrap(
                    "allimages",
                    [
                        {
                            "name": "Logo.png",
                            "url": f"{self.base}/images/Logo.png",
                            "descriptionurl": f"{self.base}/wiki/File:Logo.png",
                            "size": len(LOGO),
                            "sha1": hashlib.sha1(LOGO).hexdigest(),
                            "mime": "image/png",
                            "timestamp": "2020-01-02T00:00:00Z",
                            "user": "Admin",
                        },
                        {
                            "name": "Huge.bin",
                            "url": f"{self.base}/images/Huge.bin",
                            "size": 10**12,
                            "sha1": "0" * 40,
                            "mime": "application/octet-stream",
                        },
                    ],
                )
            )
        if query.get("list") == "logevents":
            return json_reply(
                self._wrap(
                    "logevents",
                    [{"logid": 1, "type": "upload", "action": "upload", "title": "File:Logo.png"}],
                )
            )
        return json_reply({"error": {"code": "badvalue", "info": f"unknown request {query}"}})

    def _wrap(self, name: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {"batchcomplete": True, "query": {name: items}}

    def _siteinfo(self) -> dict[str, Any]:
        namespaces = {
            "-2": {"id": -2, "case": "first-letter", "name": "Media", "canonical": "Media"},
            "-1": {"id": -1, "case": "first-letter", "name": "Special", "canonical": "Special"},
            "0": {"id": 0, "case": "first-letter", "name": "", "content": True},
            "1": {"id": 1, "case": "first-letter", "name": "Talk", "canonical": "Talk"},
            "6": {"id": 6, "case": "first-letter", "name": "File", "canonical": "File"},
        }
        if self.legacy:
            for ns in namespaces.values():
                ns["*"] = ns.pop("name")
                if ns.pop("content", False):
                    ns["content"] = ""
        return {
            "query": {
                "general": {
                    "sitename": "Test Wiki",
                    "generator": "MediaWiki 1.19.1" if self.legacy else "MediaWiki 1.39.5",
                    "lang": "ru",
                    "base": f"{self.base}/wiki/Main_Page",
                    "server": self.base,
                    "articlepath": "/wiki/$1",
                    "case": "first-letter",
                    "wikiid": "testwiki",
                },
                "namespaces": namespaces,
                "statistics": {"pages": 4, "articles": 2, "edits": 6, "images": 2},
            }
        }

    def _allpages(self, query: dict[str, str]) -> Reply:
        ns = int(query.get("apnamespace", "0"))
        pages = [
            {"pageid": p["pageid"], "ns": p["ns"], "title": p["title"]}
            for p in MW_PAGES
            if p["ns"] == ns
        ]
        start = int(query.get("apcontinue") or 0)
        chunk = pages[start : start + self.page_size]
        data: dict[str, Any] = self._wrap("allpages", chunk)
        if start + self.page_size < len(pages):
            nxt = str(start + self.page_size)
            if self.legacy:
                data["query-continue"] = {"allpages": {"apcontinue": nxt}}
            else:
                data["continue"] = {"apcontinue": nxt, "continue": "-||"}
        return json_reply(data)

    def _revisions(self, query: dict[str, str]) -> Reply:
        ids = [int(i) for i in query["pageids"].split("|")]
        result = []
        cont: str | None = None
        for page in MW_PAGES:
            if page["pageid"] not in ids:
                continue
            item = {k: v for k, v in page.items() if k != "revisions"}
            item.update(
                fullurl=f"{self.base}/wiki/{page['title'].replace(' ', '_')}",
                lastrevid=page["revisions"][-1]["revid"],
                contentmodel="wikitext",
                pagelanguage="ru",
                length=page["revisions"][-1]["size"],
            )
            revisions = [self._revision(r) for r in page["revisions"]]
            if "rvlimit" in query:  # history of one page: two revisions per answer
                if query.get("rvdir") == "older":
                    revisions.reverse()
                start = int(query.get("rvcontinue") or 0)
                if start + 2 < len(revisions):
                    cont = str(start + 2)
                revisions = revisions[start : start + 2]
            else:
                revisions = revisions[-1:]
            item["revisions"] = revisions
            result.append(item)
        for missing in set(ids) - {p["pageid"] for p in MW_PAGES}:
            result.append({"pageid": missing, "missing": True})
        if self.legacy:
            for item in result:
                if item.get("missing"):
                    item["missing"] = ""
        pages: Any = {str(p["pageid"]): p for p in result} if self.legacy else result
        data: dict[str, Any] = {"query": {"pages": pages}}
        if cont is not None:
            if self.legacy:
                data["query-continue"] = {"revisions": {"rvcontinue": cont}}
            else:
                data["continue"] = {"rvcontinue": cont, "continue": "||"}
        return json_reply(data)

    def _revision(self, rev: dict[str, Any]) -> dict[str, Any]:
        rev = dict(rev)
        content = rev.pop("content")
        if self.legacy:  # 1.19: content in "*", flags as empty strings, no slots
            rev["*"] = content
            rev["contentmodel"] = "wikitext"
            rev["contentformat"] = "text/x-wiki"
            for name in ("minor", "anon", "userhidden", "commenthidden"):
                if rev.get(name) is True:
                    rev[name] = ""
        else:
            rev["slots"] = {
                "main": {
                    "contentmodel": "wikitext",
                    "contentformat": "text/x-wiki",
                    "content": content,
                }
            }
        return rev


# --- Confluence -----------------------------------------------------------------------------

SPEC_PDF = b"%PDF-1.4 spec" * 50


class FakeConfluence:
    """Confluence Server 7.19 under the context path ``/confluence``."""

    def __init__(self) -> None:
        self.base = ""
        bodies = ["<p>v1</p>", "<p>v2 &amp; more</p>", '<p>Home <ac:link ri:page="x"/>now</p>']
        self.pages: dict[str, dict[str, Any]] = {
            "101": {"title": "Home", "type": "page", "space": "DOC", "versions": bodies},
            "102": {
                "title": "Child",
                "type": "page",
                "space": "DOC",
                "versions": ["<p>child</p>"],
                "ancestors": ["101"],
            },
            "201": {"title": "News", "type": "blogpost", "space": "DOC", "versions": ["<p>n</p>"]},
            "301": {"title": "Other", "type": "page", "space": "OTHER", "versions": ["<p>o</p>"]},
        }

    @property
    def root(self) -> str:
        return f"{self.base}/confluence"

    def __call__(self, method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        if path.startswith(("/wiki/", "/media/")):
            return self._cloud(path, query)
        if path == "/confluence/display/DOC/Home":
            return html_reply(
                "<html><head><title>Home - Docs</title>"
                f'<meta name="ajs-base-url" content="{self.root}">'
                '<meta name="ajs-version-number" content="7.19.0">'
                "</head><body>Home</body></html>"
            )
        if path == "/confluence/download/attachments/101/spec.pdf":
            return 200, {"Content-Type": "application/pdf"}, SPEC_PDF
        prefix = "/confluence/rest/api/"
        if not path.startswith(prefix):
            return 404, {}, b""
        route = path.removeprefix(prefix)
        if route == "space":
            spaces = [
                {"id": 1, "key": "DOC", "name": "Docs", "type": "global"},
                {"id": 2, "key": "OTHER", "name": "Other", "type": "global"},
            ]
            return self._paged(spaces, query, "/rest/api/space")
        if route == "content":
            items = [
                {"id": k, "title": p["title"], "type": p["type"]}
                for k, p in self.pages.items()
                if p["space"] == query.get("spaceKey") and p["type"] == query.get("type")
            ]
            return self._paged(items, query, "/rest/api/content")
        parts = route.split("/")
        if parts[0] != "content" or parts[1] not in self.pages:
            return json_reply({"statusCode": 404, "message": "not found"}, 404)
        key = parts[1]
        if len(parts) == 2:
            return json_reply(self._content(key, query))
        if parts[2:] == ["child", "attachment"]:
            atts = []
            if key == "101":
                atts.append(
                    {
                        "id": "att9",
                        "title": "spec.pdf",
                        "extensions": {"fileSize": len(SPEC_PDF), "mediaType": "application/pdf"},
                        "version": {"number": 1, "when": "2023-01-01T00:00:00.000Z"},
                        "_links": {"download": "/download/attachments/101/spec.pdf?api=v2"},
                    }
                )
            return self._paged(atts, query, f"/rest/api/content/{key}/child/attachment")
        if parts[2:] == ["child", "comment"]:
            comments = []
            if key == "101":
                comments.append(
                    {
                        "id": "c1",
                        "body": {"storage": {"value": "<p>Nice</p>"}},
                        "history": {
                            "createdBy": {"displayName": "Bob", "username": "bob"},
                            "createdDate": "2023-02-01T00:00:00.000Z",
                        },
                    }
                )
            return self._paged(comments, query, f"/rest/api/content/{key}/child/comment")
        return json_reply({"statusCode": 404}, 404)

    def _paged(self, items: list[dict[str, Any]], query: dict[str, str], route: str) -> Reply:
        limit = min(int(query.get("limit", "25")), 1)  # one item per answer: exercise paging
        start = int(query.get("start", "0"))
        chunk = items[start : start + limit]
        links: dict[str, Any] = {"base": self.root, "context": "/confluence"}
        if start + limit < len(items):
            links["next"] = f"{route}?{urlencode({**query, 'start': start + limit})}"
        return json_reply(
            {"results": chunk, "start": start, "limit": limit, "size": len(chunk), "_links": links}
        )

    def _content(self, key: str, query: dict[str, str]) -> dict[str, Any]:
        page = self.pages[key]
        versions = page["versions"]
        number = len(versions)
        if query.get("status") == "historical":
            number = int(query["version"])
        return {
            "id": key,
            "type": page["type"],
            "title": page["title"],
            "space": {"key": page["space"]},
            "version": {
                "number": number,
                "when": f"2023-0{number}-01T00:00:00.000Z",
                "by": {"displayName": "Alice", "username": "alice", "userKey": "k1"},
                "message": f"edit {number}",
                "minorEdit": number == 2,
            },
            "history": {
                "createdBy": {"displayName": "Alice", "username": "alice"},
                "createdDate": "2023-01-01T00:00:00.000Z",
            },
            "ancestors": [{"id": a} for a in page.get("ancestors", [])],
            "metadata": {"labels": {"results": [{"name": "howto"}]}},
            "body": {"storage": {"value": versions[number - 1], "representation": "storage"}},
            "_links": {"webui": f"/pages/viewpage.action?pageId={key}", "base": self.root},
        }

    # Confluence Cloud: REST v2 under /wiki/api/v2, cursors in _links.next with /wiki

    def _cloud(self, path: str, query: dict[str, str]) -> Reply:
        root = f"{self.base}/wiki"
        if path == "/media/file/1/binary":
            return 200, {"Content-Type": "application/pdf"}, SPEC_PDF
        if path == "/wiki/download/attachments/101/spec.pdf":  # a signed media redirect
            media = f"{self.base}/media/file/1/binary?token=SECRETJWT&client=c1&name=spec.pdf"
            return 302, {"Location": media}, b""
        route = path.removeprefix("/wiki/api/v2/")
        parts = route.split("/")
        spaces = {"1": ("DOC", "Docs"), "2": ("OTHER", "Other")}
        if route == "spaces":
            items = [
                {"id": k, "key": v[0], "name": v[1], "type": "global"} for k, v in spaces.items()
            ]
            return self._cursor(items, query, path, root)
        if parts[0] == "spaces" and len(parts) == 3:
            key = spaces[parts[1]][0]
            kind = parts[2].removesuffix("s")
            items = [
                {"id": k, "title": p["title"], "status": "current"}
                for k, p in self.pages.items()
                if p["space"] == key and p["type"] == kind
            ]
            return self._cursor(items, query, path, root)
        if parts[0] in ("pages", "blogposts") and parts[1] in self.pages:
            key = parts[1]
            page = self.pages[key]
            if len(parts) == 2:
                number = int(query.get("version") or len(page["versions"]))
                data: dict[str, Any] = {
                    "id": key,
                    "title": page["title"],
                    "parentId": (page.get("ancestors") or [None])[-1],
                    "authorId": "acc-1",
                    "createdAt": "2023-01-01T00:00:00.000Z",
                    "version": {
                        "number": number,
                        "createdAt": f"2023-0{number}-01T00:00:00.000Z",
                        "authorId": "acc-1",
                        "message": f"edit {number}",
                        "minorEdit": number == 2,
                    },
                    "body": {"storage": {"value": page["versions"][number - 1]}},
                    "_links": {"webui": f"/spaces/DOC/pages/{key}", "base": root},
                }
                if query.get("include-labels") == "true":
                    data["labels"] = {"results": [{"name": "howto"}]}
                return json_reply(data)
            if parts[2] == "attachments":
                items = []
                if key == "101":
                    items.append(
                        {
                            "id": "att9",
                            "title": "spec.pdf",
                            "mediaType": "application/pdf",
                            "fileSize": len(SPEC_PDF),
                            "version": {"number": 1, "createdAt": "2023-01-01T00:00:00Z"},
                            "downloadLink": "/download/attachments/101/spec.pdf?version=1&api=v2",
                        }
                    )
                return self._cursor(items, query, path, root)
            if parts[2] == "footer-comments":
                items = []
                if key == "101":
                    items.append(
                        {
                            "id": "c1",
                            "version": {"createdAt": "2023-02-01T00:00:00Z", "authorId": "acc-2"},
                            "body": {"storage": {"value": "<p>Nice</p>"}},
                        }
                    )
                return self._cursor(items, query, path, root)
        return json_reply({"errors": [{"status": 404}]}, 404)

    def _cursor(
        self, items: list[dict[str, Any]], query: dict[str, str], path: str, root: str
    ) -> Reply:
        start = int(query.get("cursor") or 0)
        chunk = items[start : start + 1]
        links: dict[str, Any] = {"base": root}
        if start + 1 < len(items):
            rest = {k: v for k, v in query.items() if k != "cursor"}
            links["next"] = f"{path}?{urlencode({**rest, 'cursor': start + 1})}"
        return json_reply({"results": chunk, "_links": links})


# --- DokuWiki -------------------------------------------------------------------------------

DW_LOGO = b"\x89PNG dokuwiki logo"


class FakeDokuWiki:
    """DokuWiki 2024-02-06 "Kaos" in /dokuwiki/ without URL rewriting."""

    def __init__(self) -> None:
        self.sources = {
            "start": "====== Start ======\n{{wiki:logo.png?200|Logo}} {{:missing.png}}\n",
            "wiki:welcome": "Welcome [[wiki:sub:deep]]",
            "wiki:syntax": "**bold**",
            "wiki:sub:deep": "deep {{ .:diagram.svg |}}",
        }
        self.old = {
            "start": [
                (1650000000, "== Start ==", "fix heading", "alice", True),
                (1600000000, "first", "created", "admin", False),
            ],
        }

    def __call__(self, method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        if path == "/dokuwiki/lib/exe/fetch.php":
            media = query.get("media", "")
            if media == "wiki:logo.png":
                return 200, {"Content-Type": "image/png"}, DW_LOGO
            if media in ("unused.pdf", "wiki:sub:diagram.svg"):
                return 200, {"Content-Type": "application/octet-stream"}, media.encode()
            return 404, {"Content-Type": "text/plain"}, b"Not Found"
        if path == "/dokuwiki/lib/exe/ajax.php" and method == "POST":
            form = {k: v[-1] for k, v in parse_qs(body.decode(), keep_blank_values=True).items()}
            if form.get("call") != "medialist":
                return 400, {}, b""
            ns = form.get("ns", "")
            items = {"": ["unused.pdf"], "wiki": ["wiki:logo.png"]}.get(ns, [])
            links = "".join(
                f'<a href="/dokuwiki/lib/exe/detail.php?id=start&amp;media={m}" '
                f'class="mediafile mf_png">{m}</a>'
                for m in items
            )
            return html_reply(f'<div id="media__content"><ul>{links}</ul></div>')
        if path != "/dokuwiki/doku.php":
            return 404, {}, b""
        page = query.get("id", "start")
        action = query.get("do")
        if action == "export_raw":
            if page not in self.sources:
                return 404, {"Content-Type": "text/plain"}, b""
            text = self.sources[page]
            if "rev" in query:
                text = next(t for ts, t, *_ in self.old[page] if str(ts) == query["rev"])
            return 200, {"Content-Type": "text/plain; charset=utf-8"}, text.encode()
        if action == "index":
            return html_reply(self._index(query.get("idx", "")))
        if action == "revisions":
            old = self.old.get(page, [])
            first = int(query.get("first", "-1"))
            items = old[:1] if first == -1 else old[1:] if first == 1 else []
            nav = (
                f'<a href="/dokuwiki/doku.php?id={page}&amp;do=revisions&amp;first=1">next</a>'
                if first == -1 and len(old) > 1
                else ""
            )
            if first > 1:  # a too large offset shows the first page again
                items, nav = old[:1], ""
            rows = "".join(
                f'<li class="{"minor" if minor else ""}"><div class="li">'
                f'<input type="checkbox" name="rev2[]" value="{ts}" /> '
                f'<span class="date">2022/04/15 05:20</span> '
                f'<a href="/dokuwiki/doku.php?id={page}&amp;rev={ts}" class="wikilink1">{page}</a> '
                f'<span class="sum"> – {summary}</span> '
                f'<span class="user"><bdi>{user}</bdi></span></div></li>'
                for ts, _text, summary, user, minor in items
            )
            current = (
                '<li class=""><div class="li">'
                '<input type="checkbox" name="rev2[]" value="1672567200" /> '
                '<span class="date">2023/01/01 10:00</span> '
                f'<a href="/dokuwiki/doku.php?id={page}" class="wikilink1">{page}</a> '
                '<span class="sum"> – current text</span> '
                '<span class="user"><bdi>bob</bdi></span></div></li>'
                if first == -1 and page in self.old
                else ""
            )
            return html_reply(
                '<form id="page__revisions" class="changes"><div class="no"><ul>'
                f"{current}{rows}</ul></div></form>{nav}"
            )
        return html_reply(
            "<html><head><title>start [Test DokuWiki]</title>"
            '<meta name="generator" content="DokuWiki"/>'
            '<link rel="stylesheet" href="/dokuwiki/lib/exe/css.php?t=dokuwiki&amp;tseed=1"/>'
            '</head><body><div id="dokuwiki__site">start</div></body></html>'
        )

    def _index(self, idx: str) -> str:
        def page(pid: str) -> str:
            name = pid.rsplit(":", 1)[-1]
            return (
                f'<li class="level1"><div class="li"><a href="/dokuwiki/doku.php?id={pid}" '
                f'class="wikilink1" title="{pid}" data-wiki-id="{pid}">{name}</a></div></li>'
            )

        def ns(name: str) -> str:
            return (
                f'<li class="closed"><div class="li"><a href="/dokuwiki/doku.php?id=start&amp;'
                f'idx={name.replace(":", "%3A")}" title="{name}" class="idx_dir">'
                f"<strong>{name.rsplit(':', 1)[-1]}</strong></a></div></li>"
            )

        tree = ns("wiki") + page("start")
        if idx in ("wiki", "wiki:sub"):
            tree += page("wiki:syntax") + page("wiki:welcome") + ns("wiki:sub")
        if idx == "wiki:sub":
            tree += page("wiki:sub:deep")
        return (
            '<html><body><div id="dokuwiki__aside"><a href="/dokuwiki/doku.php?id=sidebar" '
            'class="wikilink1" title="sidebar">sidebar</a></div>'
            f'<div id="index__tree" class="index__tree"><ul class="idx">{tree}</ul></div>'
            "</body></html>"
        )


# --- XWiki ----------------------------------------------------------------------------------

XW_LOGO = b"\x89PNG xwiki logo"


class FakeXWiki:
    """XWiki 16.10 at /xwiki with nested spaces and a page the guest may not view."""

    def __init__(self) -> None:
        self.base = ""
        self.pages: dict[str, dict[str, Any]] = {
            "xwiki:Main.WebHome": {
                "space": "Main",
                "name": "WebHome",
                "path": "spaces/Main/pages/WebHome",
                "versions": [
                    ("1.1", "= Home ="),
                    ("1.2", "= Home = typo"),
                    ("2.1", "= Home =\nv2"),
                ],
            },
            "xwiki:Help.Guide.WebHome": {
                "space": "Help.Guide",
                "name": "WebHome",
                "path": "spaces/Help/spaces/Guide/pages/WebHome",
                "versions": [("1.1", "**guide**")],
            },
            "xwiki:Blog.Post": {
                "space": "Blog",
                "name": "Post",
                "path": "spaces/Blog/pages/Post",
                "versions": [("1.1", "")],
            },
            "xwiki:XWiki.XWikiPreferences": {
                "space": "XWiki",
                "name": "XWikiPreferences",
                "path": "spaces/XWiki/pages/XWikiPreferences",
                "versions": [("1.1", "")],
            },
        }

    @property
    def rest(self) -> str:
        return f"{self.base}/xwiki/rest"

    def __call__(self, method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        if path == "/xwiki/bin/view/Main/":
            return html_reply(
                '<html data-xwiki-reference="xwiki:Main.WebHome" data-xwiki-wiki="xwiki" '
                'data-xwiki-version="2.1" '
                'data-xwiki-rest-url="/xwiki/rest/wikis/xwiki/spaces/Main/pages/WebHome">'
                "<head><title>Home - XWiki</title></head><body>Home</body></html>"
            )
        if path == "/xwiki/bin/download/Main/WebHome/logo.png":
            return 200, {"Content-Type": "image/png"}, XW_LOGO
        if not path.startswith("/xwiki/rest/"):
            return 404, {}, b""
        if query.get("media") != "json":
            return 406, {}, b"json only in this fake"
        headers = {"XWiki-Version": "16.10.5"}
        route = path.removeprefix("/xwiki/rest/")
        if route == "":
            return json_reply({"version": "16.10.5"}, headers=headers)
        if route == "wikis/xwiki/pages":
            start, number = int(query.get("start", "0")), int(query.get("number", "25"))
            rows = []
            for key, page in self.pages.items():
                summary = self._summary(key, page)
                rows.append(summary)
                if key == "xwiki:Main.WebHome":
                    rows.append(dict(summary))  # a translation row of the same page
            rows.insert(1, {"id": "xwiki:Secret.WebHome"})
            # view rights are checked after the limit: the window comes back shorter
            window = [r for r in rows[start : start + number] if r["id"] != "xwiki:Secret.WebHome"]
            return json_reply({"pageSummaries": window}, headers=headers)
        for key, page in self.pages.items():
            prefix = f"wikis/xwiki/{page['path']}"
            if not route.startswith(prefix):
                continue
            rest = route.removeprefix(prefix)
            if rest == "":
                return json_reply(self._page(key, page, page["versions"][-1]), headers=headers)
            if rest == "/history":
                items = [
                    {"version": v, "modified": 1700000000000 + i, "modifier": "XWiki.Admin"}
                    for i, (v, _) in enumerate(page["versions"])
                ]
                items.reverse()
                start = int(query.get("start", "0"))
                return json_reply({"historySummaries": items[start:]}, headers=headers)
            if rest.startswith("/history/"):
                version = rest.removeprefix("/history/")
                found = next(v for v in page["versions"] if v[0] == version)
                return json_reply(self._page(key, page, found), headers=headers)
            if rest == "/attachments":
                atts = []
                if key == "xwiki:Main.WebHome" and int(query.get("start", "0")) == 0:
                    atts.append(
                        {
                            "id": "xwiki:Main.WebHome@logo.png",
                            "name": "logo.png",
                            "longSize": len(XW_LOGO),
                            "mimeType": "image/png",
                            "authorName": "Admin",
                            "date": 1700000000000,
                            "version": "1.1",
                            "xwikiAbsoluteUrl": (
                                f"{self.base}/xwiki/bin/download/Main/WebHome/logo.png?rev=1.1"
                            ),
                        }
                    )
                return json_reply({"attachments": atts}, headers=headers)
        return 404, {}, b""

    def _summary(self, key: str, page: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": key,
            "fullName": key.split(":", 1)[1],
            "space": page["space"],
            "name": page["name"],
            "title": page["name"],
            "links": [
                {
                    "rel": "http://www.xwiki.org/rel/page",
                    "href": f"{self.rest}/wikis/xwiki/{page['path']}",
                }
            ],
        }

    def _page(self, key: str, page: dict[str, Any], version: tuple[str, str]) -> dict[str, Any]:
        number, content = version
        major, minor = (int(x) for x in number.split("."))
        return {
            "id": key,
            "fullName": key.split(":", 1)[1],
            "space": page["space"],
            "title": "Home" if page["space"] == "Main" else page["name"],
            "version": number,
            "majorVersion": major,
            "minorVersion": minor,
            "content": content,
            "syntax": "xwiki/2.1",
            "created": 1690000000000,
            "modified": 1700000000000 + major * 10 + minor,
            "creator": "XWiki.Admin",
            "creatorName": "Admin",
            "modifier": "XWiki.Admin",
            "modifierName": "Admin",
            "comment": f"v{number}",
            "xwikiAbsoluteUrl": f"{self.base}/xwiki/bin/view/{page['space'].replace('.', '/')}/",
            **({"objects": self._objects(key)} if self._objects(key) else {}),
        }

    def _objects(self, key: str) -> dict[str, Any] | None:
        if key != "xwiki:Blog.Post":
            return None
        attrs = [{"name": "prettyName", "value": "x"}] * 3  # class data REST repeats
        props = [
            {"name": "title", "type": "String", "value": "Release notes", "attributes": attrs},
            {
                "name": "content",
                "type": "TextArea",
                "value": "We **shipped**.",
                "attributes": attrs,
            },
            {"name": "published", "type": "Boolean", "value": "1", "attributes": attrs},
        ]
        summary = {"className": "Blog.BlogPostClass", "number": 0, "guid": "g1", "headline": "h"}
        return {"objectSummaries": [{**summary, "properties": props}]}


# --- Wiki.js --------------------------------------------------------------------------------

WJ_LOGO = b"\x89PNG wikijs logo"


class FakeWikiJs:
    """Wiki.js 2.5: guests read pages, assets and comments; source and history by flags."""

    def __init__(self, *, source: bool = False, history: bool = False) -> None:
        self.source = source
        self.history = history
        self.pages = {
            1: {"path": "home", "title": "Home", "body": "# Home\n\nWelcome & hello"},
            2: {"path": "guide/install", "title": "Install", "body": "Run `npm i`."},
        }
        self.versions = {1: [(10, "initial", "# Home v1"), (11, "edit", "# Home v2")]}

    def __call__(self, method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        if path == "/graphql" and method == "POST":
            request = json.loads(body)
            return json_reply(self._graphql(request["query"], request.get("variables") or {}))
        if path == "/logo.png":
            return 200, {"Content-Type": "image/png"}, WJ_LOGO
        if path == "/docs/manual.pdf":
            return 200, {"Content-Type": "application/pdf"}, b"%PDF manual"
        for page_id, page in self.pages.items():
            if path == f"/s/en/{page['path']}":
                if not self.source:
                    return html_reply("<h1>Unauthorized</h1>", 403)
                code = page["body"].replace("&", "&amp;").replace("<", "&lt;")
                return html_reply(
                    f'<div id="root"><page-source page-id="{page_id}" locale="en" '
                    f'path="{page["path"]}"><code v-pre>{code}</code></page-source></div>'
                )
            if path in (f"/en/{page['path']}", f"/{page['path']}"):
                rendered = f"<div><h1>{page['title']}</h1><p>Welcome &amp; hello</p></div>"
                return html_reply(
                    "<html><head><title>Docs</title>"
                    '<script>var siteConfig = {"title":"Docs Wiki","lang":"en","theme":{}};'
                    "</script><script src='/_assets/js/app.js'></script></head><body>"
                    f'<div id="root"><page title="{page["title"]}" author-name="Bob" '
                    f'author-id="2" locale="en" path="{page["path"]}">'
                    f'<template slot="contents">{rendered}</template></page></div></body></html>'
                )
        return html_reply("not found", 404)

    def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        forbidden = {"errors": [{"message": "You are not authorized to view the history."}]}
        if "list(limit: 1)" in query:
            return {"data": {"pages": {"list": [{"id": 1}]}}}
        if "list(orderBy" in query:
            items = [
                {
                    "id": k,
                    "path": p["path"],
                    "locale": "en",
                    "title": p["title"],
                    "description": "",
                    "contentType": "markdown",
                    "isPublished": True,
                    "isPrivate": False,
                    "privateNS": None,
                    "createdAt": "2024-01-01T00:00:00.000Z",
                    "updatedAt": "2024-03-01T00:00:00.000Z",
                    "tags": ["start"] if k == 1 else [],
                }
                for k, p in self.pages.items()
            ]
            return {"data": {"pages": {"list": items}}}
        if "history(" in query:
            if not self.history:
                return {**forbidden, "data": {"pages": {"history": None}}}
            trail = [
                {
                    "versionId": v,
                    "authorId": 1,
                    "authorName": "Ann",
                    "actionType": action,
                    "versionDate": f"2024-0{v - 9}-01T00:00:00.000Z",
                }
                for v, action, _ in reversed(self.versions.get(variables["id"], []))
            ]
            return {"data": {"pages": {"history": {"trail": trail, "total": len(trail)}}}}
        if "version(" in query:
            found = next(
                x for x in self.versions[variables["pageId"]] if x[0] == variables["versionId"]
            )
            version = {
                "versionId": found[0],
                "action": found[1],
                "content": found[2],
                "contentType": "markdown",
                "authorId": 1,
                "authorName": "Ann",
                "versionDate": f"2024-0{found[0] - 9}-01T00:00:00.000Z",
                "title": "Home",
            }
            return {"data": {"pages": {"version": version}}}
        if "comments" in query:
            comments = []
            if variables.get("path") == "home":
                comments.append(
                    {
                        "id": 7,
                        "render": "<p>Nice</p>",
                        "authorName": "Cid",
                        "createdAt": "2024-04-01",
                    }
                )
            return {"data": {"comments": {"list": comments}}}
        if "folders(" in query:
            folders = (
                [{"id": 3, "slug": "docs", "name": "Docs"}] if variables["parent"] == 0 else []
            )
            return {"data": {"assets": {"folders": folders}}}
        if "assets { list(" in query:
            assets = {
                0: [
                    {"id": 5, "filename": "logo.png", "mime": "image/png", "fileSize": len(WJ_LOGO)}
                ],
                3: [
                    {"id": 6, "filename": "manual.pdf", "mime": "application/pdf", "fileSize": 11},
                    {"id": 7, "filename": "notes.md", "mime": "text/markdown", "fileSize": 3},
                ],
            }.get(variables["folder"], [])
            return {"data": {"assets": {"list": assets}}}
        return {"errors": [{"message": f"unknown query {query}"}]}
