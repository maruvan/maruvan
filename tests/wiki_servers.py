"""Small fake wikis for strategy tests: each one answers like the API of its engine."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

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
        pairs = list(headers.items() if isinstance(headers, dict) else headers)
        known = self.headers.get("If-None-Match")
        if status == 200 and known is not None and ("ETag", known) in pairs:
            status, payload = 304, b""
        self.send_response(status)
        for name, value in pairs:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = _serve
    do_POST = _serve
    do_PROPFIND = _serve


@contextmanager
def serve_app(app: App) -> Iterator[tuple[str, list[tuple[str, str, bytes]]]]:
    """Run ``app`` on a local port; yields the base URL and the request log."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    log: list[tuple[str, str, bytes]] = []
    server.app = app  # type: ignore[attr-defined]
    server.log = log  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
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
        self.pages = MW_PAGES
        self.files: dict[str, bytes | int] = {"Logo.png": LOGO, "Huge.bin": 10**12}
        """Uploaded files: the content, or the size of one that nobody downloads."""
        self.uploaded: dict[str, str] = {}
        """When a file was uploaded, if not on 2 January 2020."""

    def __call__(self, method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        if path in ("/", "/wiki/Main_Page"):
            return html_reply(
                "<html><head><title>Main Page - Test Wiki</title>"
                '<meta name="generator" content="MediaWiki 1.39.5">'
                '<link rel="EditURI" type="application/rsd+xml" '
                f'href="{self.base}/w/api.php?action=rsd"></head>'
                "<body>wiki</body></html>"
            )
        content = self.files.get(path.removeprefix("/images/"))
        if path.startswith("/images/") and isinstance(content, bytes):
            return 200, [("Content-Type", "image/png"), *self.file_headers], content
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
        if query.get("prop") in ("info|revisions", "info"):
            return self._revisions(query)
        if query.get("list") == "allimages":
            images = [self._image(name, content) for name, content in self.files.items()]
            return self._list("allimages", "aicontinue", images, query)
        if query.get("list") == "logevents":
            return json_reply(
                self._wrap(
                    "logevents",
                    [{"logid": 1, "type": "upload", "action": "upload", "title": "File:Logo.png"}],
                )
            )
        return json_reply({"error": {"code": "badvalue", "info": f"unknown request {query}"}})

    def _image(self, name: str, content: bytes | int) -> dict[str, Any]:
        found = {"name": name, "url": f"{self.base}/images/{name}"}
        if isinstance(content, int):
            mime = "application/octet-stream"
            return {**found, "size": content, "sha1": "0" * 40, "mime": mime}
        return {
            **found,
            "descriptionurl": f"{self.base}/wiki/File:{name}",
            "size": len(content),
            "sha1": hashlib.sha1(content).hexdigest(),
            "mime": "image/png",
            "timestamp": self.uploaded.get(name, "2020-01-02T00:00:00Z"),
            "user": "Admin",
        }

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
            for p in self.pages
            if p["ns"] == ns
        ]
        return self._list("allpages", "apcontinue", pages, query)

    def _list(
        self, name: str, follow: str, items: list[dict[str, Any]], query: dict[str, str]
    ) -> Reply:
        start = int(query.get(follow) or 0)
        data: dict[str, Any] = self._wrap(name, items[start : start + self.page_size])
        if start + self.page_size < len(items):
            nxt = str(start + self.page_size)
            if self.legacy:
                data["query-continue"] = {name: {follow: nxt}}
            else:
                data["continue"] = {follow: nxt, "continue": "-||"}
        return json_reply(data)

    def _revisions(self, query: dict[str, str]) -> Reply:
        ids = [int(i) for i in query["pageids"].split("|")]
        result = []
        cont: str | None = None
        for page in self.pages:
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
            if "revisions" in query["prop"]:
                item["revisions"] = revisions
            result.append(item)
        for missing in set(ids) - {p["pageid"] for p in self.pages}:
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
        self.spaces = {"DOC": "Docs", "OTHER": "Other"}
        self.attachments: dict[str, dict[str, tuple[str, bytes]]] = {
            "101": {"att9": ("spec.pdf", SPEC_PDF)}
        }
        """Files of a page by their id: the name and the content."""
        self.uploads: dict[str, int] = {}
        """How many versions a file has, if not one."""
        self.comments = {"101": ["Nice"]}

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
        if path.startswith("/confluence/download/attachments/"):
            return self._download(path.removeprefix("/confluence/"))
        prefix = "/confluence/rest/api/"
        if not path.startswith(prefix):
            return 404, {}, b""
        route = path.removeprefix(prefix)
        if route == "space":
            spaces = [
                {"id": number, "key": key, "name": name, "type": "global"}
                for number, (key, name) in enumerate(self.spaces.items(), 1)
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
            atts = [
                {
                    "id": one,
                    "title": name,
                    "extensions": {"fileSize": len(content), "mediaType": "application/pdf"},
                    "version": {"number": self._uploads(one), "when": self._time(one)},
                    "_links": {"download": f"/download/attachments/{key}/{name}?api=v2"},
                }
                for one, (name, content) in self.attachments.get(key, {}).items()
            ]
            return self._paged(atts, query, f"/rest/api/content/{key}/child/attachment")
        if parts[2:] == ["child", "comment"]:
            comments = [
                {
                    "id": f"c{number}",
                    "body": {"storage": {"value": f"<p>{text}</p>"}},
                    "history": {
                        "createdBy": {"displayName": "Bob", "username": "bob"},
                        "createdDate": "2023-02-01T00:00:00.000Z",
                    },
                }
                for number, text in enumerate(self.comments.get(key, ()), 1)
            ]
            return self._paged(comments, query, f"/rest/api/content/{key}/child/comment")
        return json_reply({"statusCode": 404}, 404)

    def _uploads(self, file: str) -> int:
        return self.uploads.get(file, 1)

    def _time(self, file: str) -> str:
        return f"2023-01-{self._uploads(file):02}T00:00:00.000Z"

    def _download(self, path: str) -> Reply:
        _, _, page, name = path.split("/")
        for one, content in self.attachments.get(page, {}).values():
            if one == name:
                return 200, {"Content-Type": "application/pdf"}, content
        return 404, {}, b""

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
                "when": f"2023-{number:02}-01T00:00:00.000Z",
                "by": {"displayName": "Alice", "username": "alice", "userKey": "k1"},
                "message": f"edit {number}",
                "minorEdit": number == 2,
            },
            "history": {
                "createdBy": {"displayName": "Alice", "username": "alice"},
                "createdDate": page.get("created", "2023-01-01T00:00:00.000Z"),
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
        if path.startswith("/wiki/download/attachments/"):
            return self._download(path.removeprefix("/wiki/"))
        route = path.removeprefix("/wiki/api/v2/")
        parts = route.split("/")
        spaces = {str(number): one for number, one in enumerate(self.spaces.items(), 1)}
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
                    "createdAt": page.get("created", "2023-01-01T00:00:00.000Z"),
                    "version": {
                        "number": number,
                        "createdAt": f"2023-{number:02}-01T00:00:00.000Z",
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
                items = [
                    {
                        "id": one,
                        "title": name,
                        "mediaType": "application/pdf",
                        "fileSize": len(content),
                        "version": {"number": self._uploads(one), "createdAt": self._time(one)},
                        "downloadLink": f"/download/attachments/{key}/{name}?version=1&api=v2",
                    }
                    for one, (name, content) in self.attachments.get(key, {}).items()
                ]
                return self._cursor(items, query, path, root)
            if parts[2] == "footer-comments":
                items = [
                    {
                        "id": f"c{number}",
                        "version": {"createdAt": "2023-02-01T00:00:00Z", "authorId": "acc-2"},
                        "body": {"storage": {"value": f"<p>{text}</p>"}},
                    }
                    for number, text in enumerate(self.comments.get(key, ()), 1)
                ]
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
        self.media = {
            "wiki:logo.png": DW_LOGO,
            "unused.pdf": b"unused.pdf",
            "wiki:sub:diagram.svg": b"wiki:sub:diagram.svg",
        }
        self.fail: dict[str, Reply] = {}
        """Answers instead of the right ones: by page, media id or ``call=NAME&ns=NS``."""
        self.rewrite = False
        """Links of media as with ``userewrite``: ``/dokuwiki/_media/wiki/logo.png``."""
        self.old = {
            "start": [
                (1650000000, "== Start ==", "fix heading", "alice", True),
                (1600000000, "first", "created", "admin", False),
            ],
        }
        self.edited: dict[str, int] = {}
        """When the current text of a page was written, if not at the time of ``start``."""
        self.tells_time = True
        """The list of revisions has that time, as since 2022."""
        self.saved: dict[str, int] = {}
        """When a media file was saved: ``fetch.php`` tells it, and answers a request for a newer
        version than that."""

    def __call__(self, method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        if path == "/dokuwiki/lib/exe/fetch.php":
            media = query.get("media", "")
            if media in self.fail:
                return self.fail[media]
            if media in self.media:
                kind = "image/png" if media.endswith(".png") else "application/octet-stream"
                headers = {"Content-Type": kind}
                if media in self.saved:
                    when = formatdate(self.saved[media], usegmt=True)
                    headers["Last-Modified"] = when
                    headers["ETag"] = f'"{hashlib.md5(when.encode()).hexdigest()}"'
                return 200, headers, self.media[media]
            return 404, {"Content-Type": "text/plain"}, b"Not Found"
        if path == "/dokuwiki/lib/exe/ajax.php" and method == "POST":
            form = {k: v[-1] for k, v in parse_qs(body.decode(), keep_blank_values=True).items()}
            call, ns = form.get("call"), form.get("ns", "")
            if (known := f"call={call}&ns={ns}") in self.fail:
                return self.fail[known]
            if call == "medialist":
                return html_reply(self._media_list(ns))
            if call == "medians":
                return html_reply(self._media_tree(ns))
            return html_reply(f"AJAX call '{call}' unknown!\n")
        if path != "/dokuwiki/doku.php":
            return 404, {}, b""
        page = query.get("id", "start")
        action = query.get("do")
        if action == "export_raw":
            if page in self.fail:
                return self.fail[page]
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
            written = self.edited.get(page, 1672567200) if self.tells_time else "current"
            current = (
                '<li class=""><div class="li">'
                f'<input type="checkbox" name="rev2[]" value="{written}" /> '
                '<span class="date">2023/01/01 10:00</span> '
                f'<a href="/dokuwiki/doku.php?id={page}" class="wikilink1">{page}</a> '
                '<span class="sum"> – current text</span> '
                '<span class="user"><bdi>bob</bdi></span></div></li>'
                if first == -1 and (page in self.old or page in self.edited)
                else ""
            )
            # the template "vector" has such links to the current version in its menus
            menu = f'<ul><li><a href="/dokuwiki/{page}?rev={written}">Permanent link</a></li></ul>'
            return html_reply(
                '<form id="page__revisions" class="changes"><div class="no"><ul>'
                f"{current}{rows}</ul></div></form>{nav}{menu if self.tells_time else ''}"
            )
        return html_reply(
            "<html><head><title>start [Test DokuWiki]</title>"
            '<meta name="generator" content="DokuWiki"/>'
            '<link rel="stylesheet" href="/dokuwiki/lib/exe/css.php?t=dokuwiki&amp;tseed=1"/>'
            '</head><body><div id="dokuwiki__site">start</div></body></html>'
        )

    def _media_list(self, ns: str) -> str:
        """``media_filelist`` of DokuWiki: a row for every file, or the words that there is none."""

        def row(media: str) -> str:
            link = f"lib/exe/fetch.php?media={media}"
            if self.rewrite:
                link = "_media/" + media.replace(":", "/")
            name = media.rsplit(":", 1)[-1]
            return (
                f'<div class="odd" title="{media}"><a id="h_:{media}" class="select mediafile '
                f'mf_png">{name}</a> <span class="info">(2023/01/01 10:00 1 KB)</span> '
                f'<a href="/dokuwiki/{link}" target="_blank"><img src="magnifier.png" /></a>'
                '<div class="clearer"></div></div>'
            )

        rows = "".join(row(m) for m in sorted(self.media) if m.rpartition(":")[0] == ns)
        return f'<h1 id="media__ns">:{ns}</h1>' + (rows or '<div class="nothing">No files</div>')

    def _media_tree(self, ns: str) -> str:
        start = f"{ns}:" if ns else ""
        names = {
            start + media.removeprefix(start).split(":", 1)[0]
            for media in self.media
            if media.startswith(start) and ":" in media.removeprefix(start)
        }
        items = "".join(
            f'<li class="media level1 closed"><img src="plus.gif" alt="+" /><div class="li">'
            f'<a href="/dokuwiki/lib/exe/mediamanager.php?ns={one.replace(":", "%3A")}" '
            f'class="idx_dir">{one.rsplit(":", 1)[-1]}</a></div></li>'
            for one in sorted(names)
        )
        return f'\n<ul class="idx">\n{items}</ul>\n' if items else ""

    def _index(self, idx: str) -> str:
        """``do=index``: the tree opened down to ``idx``, whose pages it shows."""
        if (known := f"idx={idx}") in self.fail:
            return self.fail[known][2].decode()

        def page(pid: str) -> str:
            name = pid.rsplit(":", 1)[-1]
            return (
                f'<li class="level1"><div class="li"><a href="/dokuwiki/doku.php?id={pid}" '
                f'class="wikilink1" title="{pid}" data-wiki-id="{pid}">{name}</a></div></li>'
            )

        def ns(name: str, inner: str) -> str:
            return (
                f'<li class="{"open" if inner else "closed"}"><div class="li">'
                f'<a href="/dokuwiki/doku.php?id=start&amp;idx={name.replace(":", "%3A")}" '
                f'title="{name}" class="idx_dir">'
                f"<strong>{name.rsplit(':', 1)[-1]}</strong></a></div>{inner}</li>"
            )

        def tree(of: str) -> str:
            start = f"{of}:" if of else ""
            below = [p for p in sorted(self.sources) if p.startswith(start)]
            names = {
                start + p.removeprefix(start).split(":")[0]
                for p in below
                if ":" in p.removeprefix(start)
            }
            found = "".join(
                ns(one, tree(one) if f"{idx}:".startswith(f"{one}:") else "")
                for one in sorted(names)
            )
            found += "".join(page(p) for p in below if ":" not in p.removeprefix(start))
            return f'<ul class="idx">{found}</ul>'

        return (
            '<html><body><div id="dokuwiki__aside"><a href="/dokuwiki/doku.php?id=sidebar" '
            'class="wikilink1" title="sidebar">sidebar</a></div>'
            f'<div id="index__tree" class="index__tree">{tree("")}</div>'
            "</body></html>"
        )


# --- XWiki ----------------------------------------------------------------------------------

XW_LOGO = b"\x89PNG xwiki logo"


SECRET = "xwiki:Secret.WebHome"


class FakeXWiki:
    """XWiki 16.10 at /xwiki with nested spaces and a page the guest may not view.

    It answers as the source of XWiki does: rights come before existence (401, then 404), the
    list of pages leaves out closed ones without a word after it cut the window, the history and
    the list of attachments know nothing of a page that is absent and answer an empty list, and
    that list leaves out the attachments of hidden pages."""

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
        self.attachments: dict[str, dict[str, bytes]] = {
            "xwiki:Main.WebHome": {"logo.png": XW_LOGO}
        }
        self.uploads: dict[str, int] = {}
        """How many versions an attachment has, by its id, if not one."""
        self.objects = {"xwiki:Blog.Post": {"title": "Release notes", "content": "We **shipped**."}}
        """The texts of the object of a page."""
        self.closed = {SECRET}
        """Pages that a guest may not view, whether they exist or not."""
        self.closed_rows = 1
        """How many rows of closed pages stand together in the list."""
        self.closed_at = 1
        """The row where they begin; the end of the list when it is shorter."""
        self.most_rows = 1000
        """The most rows of a window, a setting of XWiki since 16.10.11."""
        self.version = "16.10.5"
        self.keeps_versions = True
        """An administrator may switch the versions off."""

    @property
    def rest(self) -> str:
        return f"{self.base}/xwiki/rest"

    @property
    def _known_since(self) -> tuple[int, ...]:
        return tuple(int(part) for part in self.version.split(".")[:2])

    def _download(self, path: str) -> Reply:
        for key, files in self.attachments.items():
            for name, content in files.items():
                if unquote(path) == f"{self._folder(self.pages[key])}/{name}":
                    return 200, {"Content-Type": "image/png"}, content
        return 404, {}, b""

    @staticmethod
    def _folder(page: dict[str, Any]) -> str:
        return "/".join(unquote(one) for one in page["path"].split("/")[1::2])

    def __call__(self, method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        if path == "/xwiki/bin/view/Main/":
            return html_reply(
                '<html data-xwiki-reference="xwiki:Main.WebHome" data-xwiki-wiki="xwiki" '
                'data-xwiki-version="2.1" '
                'data-xwiki-rest-url="/xwiki/rest/wikis/xwiki/spaces/Main/pages/WebHome">'
                "<head><title>Home - XWiki</title></head><body>Home</body></html>"
            )
        if path.startswith("/xwiki/bin/download/"):
            return self._download(path.removeprefix("/xwiki/bin/download/"))
        if not path.startswith("/xwiki/rest/"):
            return 404, {}, b""
        if query.get("media") != "json":
            return 406, {}, b"json only in this fake"
        headers = {"XWiki-Version": self.version}
        route = path.removeprefix("/xwiki/rest/")
        if route == "":
            return json_reply({"version": self.version}, headers=headers)
        if route == "wikis/xwiki/pages":
            start, number = int(query.get("start", "0")), int(query.get("number", "25"))
            rows = []
            for key, page in self.pages.items():
                summary = self._summary(key, page)
                rows.append(summary)
                if key == "xwiki:Main.WebHome":
                    rows.append(dict(summary))  # a translation row of the same page
            if number > self.most_rows:
                return 400, headers, b"Invalid limit value"
            rows[self.closed_at : self.closed_at] = [{"id": SECRET}] * self.closed_rows
            # view rights are checked after the limit: the window comes back shorter
            window = [r for r in rows[start : start + number] if r["id"] not in self.closed]
            return json_reply({"pageSummaries": window}, headers=headers)
        found = re.fullmatch(r"wikis/([^/]+)/(spaces/.+/pages/[^/]+?)(/(?:history|att).*)?", route)
        if found is None:
            return 404, headers, b""
        wiki, place, rest = found[1], unquote(found[2]), found[3] or ""
        key = next((one for one, page in self.pages.items() if unquote(page["path"]) == place), "")
        if wiki != "xwiki" or key in self.closed or place == "spaces/Secret/pages/WebHome":
            return 401, headers, b"Unauthorized"
        start, number = int(query.get("start", "0")), int(query.get("number", "25"))
        if rest == "/history":
            versions = self.pages[key]["versions"] if key and self.keeps_versions else []
            items = [
                {"version": v, "modified": 1700000000000 + i, "modifier": "XWiki.Admin"}
                for i, (v, _) in enumerate(versions)
            ]
            items.reverse()
            return json_reply({"historySummaries": items[start : start + number]}, headers=headers)
        if rest == "/attachments" and self._known_since >= (13, 10):
            atts = [] if not key or self.pages[key].get("hidden") else self._attachments(key)
            return json_reply({"attachments": atts[start : start + number]}, headers=headers)
        if not key:
            return 404, headers, b"Not Found"
        page = self.pages[key]
        if rest == "":
            data = self._page(key, page, page["versions"][-1])
            if query.get("attachments") == "true" and self._known_since >= (7, 3):
                data["attachments"] = {"links": [], "attachments": self._attachments(key)}
            return json_reply(data, headers=headers)
        if rest == "/attachments":
            atts = self._attachments(key)
            return json_reply({"attachments": atts[start : start + number]}, headers=headers)
        version = next(v for v in page["versions"] if v[0] == rest.removeprefix("/history/"))
        return json_reply(self._page(key, page, version), headers=headers)

    def file_reference(self, name: str) -> str:
        """The name of an attachment in its id."""
        return name.replace("@", r"\@") if self._known_since >= (11, 5) else name

    def _attachments(self, key: str) -> list[dict[str, Any]]:
        folder = f"{self.base}/xwiki/bin/download/{quote(self._folder(self.pages[key]))}"
        return [
            {
                "id": f"{key}@{self.file_reference(name)}",
                "name": name,
                "longSize": len(content),
                "mimeType": "image/png",
                "authorName": "Admin",
                "date": 1700000000000 + (number - 1) * 1000,
                "version": f"{number}.1",
                "xwikiAbsoluteUrl": f"{folder}/{quote(name)}?rev={number}.1",
            }
            for name, content in self.attachments.get(key, {}).items()
            for number in [self.uploads.get(f"{key}@{self.file_reference(name)}", 1)]
        ]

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
            "hidden": page.get("hidden", False),
            "attachments": None,
            "created": 1690000000000,
            "modified": 1700000000000 + major * 10_000 + minor * 1000,
            "creator": "XWiki.Admin",
            "creatorName": "Admin",
            "modifier": "XWiki.Admin",
            "modifierName": "Admin",
            "comment": f"v{number}",
            "xwikiAbsoluteUrl": f"{self.base}/xwiki/bin/view/{page['space'].replace('.', '/')}/",
            **({"objects": self._objects(key)} if self._objects(key) else {}),
        }

    def _objects(self, key: str) -> dict[str, Any] | None:
        if key not in self.objects:
            return None
        attrs = [{"name": "prettyName", "value": "x"}] * 3  # class data REST repeats
        texts = self.objects[key]
        props = [
            {"name": "title", "type": "String", "value": texts["title"], "attributes": attrs},
            {
                "name": "content",
                "type": "TextArea",
                "value": texts["content"],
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
        self.folders = {3: (0, "docs")}
        """Folders of assets by id: the one above and the name."""
        self.assets = {
            5: (0, "logo.png", WJ_LOGO),
            6: (3, "manual.pdf", b"%PDF manual"),
            7: (3, "notes.md", b"abc"),
        }
        """Assets by id: the folder, the name and the content."""
        self.updated: dict[int, str] = {}
        """When an asset was saved; the list has no time for the others."""
        self.comments = {"home": ["Nice"]}

    def __call__(self, method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        if path == "/graphql" and method == "POST":
            request = json.loads(body)
            return json_reply(self._graphql(request["query"], request.get("variables") or {}))
        for folder, name, content in self.assets.values():
            if path == f"{self._folder(folder)}/{name}" and not name.endswith(".md"):
                kind = "image/png" if name.endswith(".png") else "application/pdf"
                return 200, {"Content-Type": kind}, content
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

    def _folder(self, folder: int) -> str:
        if not folder:
            return ""
        above, slug = self.folders[folder]
        return f"{self._folder(above)}/{slug}"

    @staticmethod
    def _version_date(number: int) -> str:
        return f"{2024 + (number - 10) // 12}-{(number - 10) % 12 + 1:02}-01T00:00:00.000Z"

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
                    "updatedAt": p.get("updated", "2024-03-01T00:00:00.000Z"),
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
                    "versionDate": self._version_date(v),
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
                "versionDate": self._version_date(found[0]),
                "title": "Home",
            }
            return {"data": {"pages": {"version": version}}}
        if "comments" in query:
            comments = [
                {
                    "id": number,
                    "render": f"<p>{text}</p>",
                    "authorName": "Cid",
                    "createdAt": "2024-04-01",
                }
                for number, text in enumerate(self.comments.get(variables["path"], ()), 7)
            ]
            return {"data": {"comments": {"list": comments}}}
        if "folders(" in query:
            folders = [
                {"id": one, "slug": slug, "name": slug.title()}
                for one, (above, slug) in self.folders.items()
                if above == variables["parent"]
            ]
            return {"data": {"assets": {"folders": folders}}}
        if "assets { list(" in query:
            mimes = {"png": "image/png", "pdf": "application/pdf", "md": "text/markdown"}
            assets = [
                {
                    "id": one,
                    "filename": name,
                    "mime": mimes[name.rsplit(".", 1)[-1]],
                    "fileSize": len(content),
                    **({"updatedAt": self.updated[one]} if one in self.updated else {}),
                }
                for one, (folder, name, content) in self.assets.items()
                if folder == variables["folder"]
            ]
            return {"data": {"assets": {"list": assets}}}
        return {"errors": [{"message": f"unknown query {query}"}]}
