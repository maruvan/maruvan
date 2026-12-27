"""A small local server that answers like Google Drive for ``cloud.gdrive.public`` tests.

One server stands for all of Google's hosts; ``drive_endpoints(url)`` gives the
:class:`Endpoints` that point there. It serves:

- the web side: ``/embeddedfolderview`` (the folder list), ``/open`` (a redirect to the item
  page), ``/download`` (files, with the virus-scan page for large ones and the quota page),
  the export endpoints of Docs, Sheets, Slides and Drawings (a redirect, then the body);
- Drive API v3 under ``/drive/v3``: ``files.get`` (metadata, ``alt=media``), ``files.list``
  (paged by ``page_size`` of the config), ``files.export`` (10 MB limit simulated);
- the sign-in page under ``/accounts``: private items redirect there.

Items with a resource key answer only when the key comes with the request
(``resourcekey=`` on the web, ``X-Goog-Drive-Resource-Keys`` in the API).
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from maruvan_strategies.gdrive.links import EXPORT_MIME, Endpoints

MODIFIED = "2024-05-01T10:00:00.000Z"
API_KEY = "AIzaTestKey-0123456789abcdefghijklmn"
GOOGLE_MIME = {
    "folder": "application/vnd.google-apps.folder",
    "document": "application/vnd.google-apps.document",
    "spreadsheet": "application/vnd.google-apps.spreadsheet",
    "presentation": "application/vnd.google-apps.presentation",
    "drawing": "application/vnd.google-apps.drawing",
    "form": "application/vnd.google-apps.form",
    "shortcut": "application/vnd.google-apps.shortcut",
    "site": "application/vnd.google-apps.site",
}
DOC_PATHS = {
    "document": "document",
    "spreadsheet": "spreadsheets",
    "presentation": "presentation",
    "drawing": "drawings",
    "form": "forms",
}


@dataclass
class Node:
    id: str
    name: str
    kind: str = "file"
    """``folder``, ``file``, a Google kind (``document`` …), ``form``, ``site``, ``shortcut``."""
    body: bytes = b""
    children: list[Node] = field(default_factory=list)
    mime: str = "application/octet-stream"
    public: bool = True
    resource_key: str | None = None
    large: bool = False
    """The web download first shows the "can't scan for viruses" page."""
    quota: int = 0
    """So many download attempts answer "quota exceeded" before the file comes."""
    no_download: bool = False
    """The owner disabled downloads for viewers."""
    export_too_large: bool = False
    """``files.export`` answers ``exportSizeLimitExceeded``."""
    target: str | None = None
    """The id a shortcut points to."""
    modified: str = MODIFIED
    checksum: str | None = None
    """An MD5 the API reports instead of the real one."""
    cut: bool = False
    """The API says that it did not look for all children (``incompleteSearch``)."""

    def export(self, fmt: str) -> bytes:
        return f"{self.kind} {self.name} as {fmt}\n".encode() * 20


def folder(node_id: str, name: str, *children: Node, **kwargs: Any) -> Node:
    return Node(node_id, name, "folder", children=list(children), **kwargs)


@dataclass
class DriveConfig:
    root: Node
    """Every node reachable from here (and loose ``extra`` nodes) can be asked for by id."""
    extra: list[Node] = field(default_factory=list)
    page_size: int = 2
    rate_limit_once: bool = False
    quota_after: int | None = None
    """API calls left before every one answers 403 with ``quota_reason``."""
    quota_reason: str = "dailyLimitExceeded"
    requests: list[str] = field(default_factory=list)
    headers: list[dict[str, str]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)
    nodes: dict[str, Node] = field(default_factory=dict)
    parents: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.index()

    def index(self) -> None:
        self.nodes.clear()
        self.parents.clear()

        def walk(node: Node, parent: str | None) -> None:
            self.nodes[node.id] = node
            if parent:
                self.parents[node.id] = parent
            for child in node.children:
                walk(child, node.id)

        walk(self.root, None)
        for node in self.extra:
            walk(node, None)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def log_message(self, format: str, *args: object) -> None:
        pass

    @property
    def config(self) -> DriveConfig:
        return self.server.config

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        with self.config.lock:
            self.config.requests.append(f"GET {self.path}")
            self.config.headers.append(dict(self.headers.items()))
        path = parts.path
        if path.startswith("/drive/v3/"):
            self.api(path[len("/drive/v3/") :], query)
        elif path == "/embeddedfolderview":
            self.folder_view(query)
        elif path == "/open":
            self.open(query)
        elif path == "/download":
            self.download(query)
        elif path.startswith("/docstext/"):
            self.export_body(path[len("/docstext/") :])
        elif path.startswith("/accounts/"):
            self.send(200, b"<html><title>Sign in</title></html>", "text/html")
        else:
            self.web_page(path, query)

    # --- web ---------------------------------------------------------------------------

    def lookup(self, node_id: str | None, resource_key: str | None) -> Node | None:
        node = self.config.nodes.get(node_id or "")
        if node is None or (node.resource_key and node.resource_key != resource_key):
            return None
        return node

    def sign_in(self) -> None:
        target = f"{self.base}/accounts/ServiceLogin?" + urlencode({"continue": self.path})
        self.redirect(302, target)

    def folder_view(self, query: dict[str, str]) -> None:
        node = self.lookup(query.get("id"), query.get("resourcekey"))
        if node is None:
            self.send(404, b"<html><title>Error 404 (Not Found)!!1</title></html>", "text/html")
            return
        if not node.public:
            self.sign_in()
            return
        entries = "".join(self.entry(child) for child in node.children)
        body = (
            f"<!DOCTYPE html><html><head><title>{escape(node.name)}</title></head>"
            '<body><div class="flip-embedded"><div class="flip-contents flip-list-view">'
            f'<div class="flip-entries">{entries}</div></div></div></body></html>'
        )
        self.send(200, body.encode(), "text/html; charset=utf-8")

    def entry(self, node: Node) -> str:
        if node.kind == "shortcut":
            node = self.config.nodes[node.target or ""]
        key = f"&resourcekey={node.resource_key}" if node.resource_key else ""
        if node.kind == "folder":
            href = f"https://drive.google.com/drive/folders/{node.id}" + (
                f"?resourcekey={node.resource_key}" if node.resource_key else ""
            )
            icon = '<div aria-label="Folder" class="drive-sprite-folder-list-shared-icon"></div>'
        elif node.kind in DOC_PATHS:
            href = f"https://docs.google.com/{DOC_PATHS[node.kind]}/d/{node.id}/edit?usp=drive_web{key}"
            icon = f'<img src="https://drive-thirdparty.googleusercontent.com/16/type/{GOOGLE_MIME[node.kind]}">'
        else:
            href = f"https://drive.google.com/file/d/{node.id}/view?usp=drive_web{key}"
            icon = f'<img src="https://drive-thirdparty.googleusercontent.com/16/type/{node.mime}">'
        return (
            f'<div class="flip-entry" id="entry-{node.id}" tabindex="0" role="link">'
            f'<div class="flip-entry-info"><a href="{escape(href)}" target="_blank">'
            f'<div class="flip-entry-list-icon">{icon}</div>'
            f'<div class="flip-entry-title">{escape(node.name)}</div></a></div>'
            '<div class="flip-entry-last-modified"><div>5/1/24</div></div></div>'
        )

    def open(self, query: dict[str, str]) -> None:
        node = self.lookup(query.get("id"), query.get("resourcekey"))
        if node is None:
            self.send(404, b"<html><title>Not Found</title></html>", "text/html")
            return
        if not node.public:
            self.sign_in()
            return
        if node.kind == "folder":
            page = f"/drive/folders/{node.id}"
        elif node.kind in DOC_PATHS:
            page = f"/{DOC_PATHS[node.kind]}/d/{node.id}/edit"
        else:
            page = f"/file/d/{node.id}/view"
        self.redirect(307, self.base + page)

    def download(self, query: dict[str, str]) -> None:
        node = self.lookup(query.get("id"), query.get("resourcekey"))
        if node is None or node.kind != "file":
            self.send(404, b"<html><title>Error 404 (Not Found)!!1</title></html>", "text/html")
            return
        if not node.public:
            self.sign_in()
            return
        if node.no_download:
            page = (
                "<html><title>Google Drive - Access denied</title><body>"
                '<p class="uc-error-caption">You need permission to download this file</p>'
                "</body></html>"
            )
            self.send(403, page.encode(), "text/html; charset=utf-8")
            return
        if node.quota > 0:
            node.quota -= 1
            page = (
                "<html><title>Google Drive - Quota exceeded</title><body>"
                '<p class="uc-error-caption">Sorry, you can&#39;t view or download this file at '
                'this time.</p><p class="uc-error-subcaption">Too many users have viewed or '
                "downloaded this file recently. Please try accessing the file again later."
                "</p></body></html>"
            )
            self.send(200, page.encode(), "text/html; charset=utf-8")
            return
        if node.large and query.get("confirm") != "t":
            page = (
                "<!DOCTYPE html><html><head><title>Google Drive - Virus scan warning</title>"
                '</head><body><p class="uc-warning-caption">Google Drive can&#39;t scan this '
                'file for viruses.</p><p class="uc-warning-subcaption"><span class="uc-name-size">'
                f'<a href="/open?id={node.id}">{escape(node.name)}</a> (476M)</span> is too large'
                " for Google to scan for viruses.</p>"
                f'<form id="download-form" action="{self.base}/download" method="get">'
                '<input type="submit" id="uc-download-link" value="Download anyway">'
                f'<input type="hidden" name="id" value="{node.id}">'
                '<input type="hidden" name="export" value="download">'
                '<input type="hidden" name="confirm" value="t">'
                '<input type="hidden" name="uuid" value="c85af5e2-bcf0-46e5-b65a-99d208702039">'
                + (
                    f'<input type="hidden" name="resourcekey" value="{node.resource_key}">'
                    if node.resource_key
                    else ""
                )
                + "</form></body></html>"
            )
            self.send(200, page.encode(), "text/html; charset=utf-8")
            return
        self.send(200, node.body, node.mime, name=node.name)

    def web_page(self, path: str, query: dict[str, str]) -> None:
        """Item pages and the export endpoints of Docs."""
        segments = [s for s in path.split("/") if s]
        if segments[:2] == ["drive", "folders"] or segments[:1] == ["file"]:
            self.send(200, b"<html><title>Drive</title></html>", "text/html")
            return
        kinds = {v: k for k, v in DOC_PATHS.items()}
        if len(segments) >= 4 and segments[0] in kinds and segments[1] == "d":
            node = self.lookup(segments[2], query.get("resourcekey"))
            if node is None or node.kind != kinds[segments[0]]:
                self.send(404, b"<html><title>Not Found</title></html>", "text/html")
                return
            if not node.public:
                self.sign_in()
                return
            if segments[3] == "edit":
                self.send(200, b"<html><title>Docs</title></html>", "text/html")
                return
            if segments[3] == "export":
                fmt = segments[4] if len(segments) > 4 else query.get("format", "")
                if fmt not in EXPORT_MIME:
                    self.send(400, b"bad format", "text/plain")
                    return
                if node.no_download:
                    self.send(403, b"<html><title>Forbidden</title></html>", "text/html")
                    return
                self.redirect(307, f"{self.base}/docstext/{node.id}.{fmt}")
                return
        self.send(404, b"<html><title>Not Found</title></html>", "text/html")

    def export_body(self, name: str) -> None:
        node_id, _, fmt = name.rpartition(".")
        node = self.config.nodes.get(node_id)
        if node is None:
            self.send(404, b"gone", "text/plain")
            return
        self.send(200, node.export(fmt), EXPORT_MIME[fmt], name=f"{node.name}.{fmt}")

    # --- API ---------------------------------------------------------------------------

    def api_error(self, status: int, reason: str, message: str) -> None:
        body = {
            "error": {
                "code": status,
                "message": message,
                "errors": [{"message": message, "domain": "global", "reason": reason}],
            }
        }
        self.send(status, json.dumps(body).encode(), "application/json; charset=UTF-8")

    def resource_keys(self) -> dict[str, str]:
        value = self.headers.get("X-Goog-Drive-Resource-Keys") or ""
        pairs = [item.split("/", 1) for item in value.split(",") if "/" in item]
        return {node_id.strip(): key.strip() for node_id, key in pairs}

    def api_node(self, node_id: str) -> Node | None:
        node = self.config.nodes.get(node_id)
        if node is None or not node.public:
            return None
        if node.resource_key and self.resource_keys().get(node_id) != node.resource_key:
            return None
        return node

    def metadata(self, node: Node) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "id": node.id,
            "name": node.name,
            "mimeType": GOOGLE_MIME.get(node.kind, node.mime),
            "createdTime": "2024-04-01T09:00:00.000Z",
            "modifiedTime": node.modified,
            "owners": [{"displayName": "Archive Team"}],
            "capabilities": {"canDownload": not node.no_download},
        }
        if node.resource_key:
            doc["resourceKey"] = node.resource_key
        if node.kind == "file":
            doc["size"] = str(len(node.body))
            doc["md5Checksum"] = (
                node.checksum or hashlib.md5(node.body, usedforsecurity=False).hexdigest()
            )
            doc["sha256Checksum"] = hashlib.sha256(node.body).hexdigest()
        if node.kind == "shortcut" and node.target:
            target = self.config.nodes[node.target]
            doc["shortcutDetails"] = {
                "targetId": target.id,
                "targetMimeType": GOOGLE_MIME.get(target.kind, target.mime),
            }
        return doc

    def api(self, rest: str, query: dict[str, str]) -> None:
        if query.get("key") != API_KEY:
            message = "API key not valid. Please pass a valid API key."
            self.api_error(400, "badRequest", message)
            return
        if self.config.rate_limit_once:
            self.config.rate_limit_once = False
            self.api_error(403, "userRateLimitExceeded", "User rate limit exceeded.")
            return
        if self.config.quota_after is not None:
            if self.config.quota_after <= 0:
                self.api_error(403, self.config.quota_reason, "Quota exceeded.")
                return
            self.config.quota_after -= 1
        if rest == "files":
            self.api_list(query)
            return
        node_id, _, action = rest.removeprefix("files/").partition("/")
        node = self.api_node(node_id)
        if node is None:
            self.api_error(404, "notFound", f"File not found: {node_id}.")
            return
        if action == "export":
            self.api_export(node, query)
        elif query.get("alt") == "media":
            self.api_media(node)
        else:
            self.send(200, json.dumps(self.metadata(node)).encode(), "application/json")

    def api_list(self, query: dict[str, str]) -> None:
        q = query.get("q", "")
        parent_id = q.split("'")[1] if q.count("'") >= 2 else ""
        node = self.api_node(parent_id)
        if node is None:
            self.api_error(404, "notFound", f"File not found: {parent_id}.")
            return
        start = int(query.get("pageToken") or 0)
        size = self.config.page_size
        visible = [child for child in node.children if child.public]  # as for anyone
        page = visible[start : start + size]
        doc: dict[str, Any] = {"files": [self.metadata(child) for child in page]}
        if node.cut:
            doc["incompleteSearch"] = True
        if start + size < len(visible):
            doc["nextPageToken"] = str(start + size)
        self.send(200, json.dumps(doc).encode(), "application/json")

    def api_media(self, node: Node) -> None:
        if node.kind != "file":
            self.api_error(403, "fileNotDownloadable", "Only files with binary content.")
        elif node.no_download:
            self.api_error(403, "cannotDownloadFile", "This file cannot be downloaded by the user.")
        elif node.quota > 0:
            node.quota -= 1
            message = "The download quota for this file has been exceeded."
            self.api_error(403, "downloadQuotaExceeded", message)
        else:
            self.send(200, node.body, node.mime)

    def api_export(self, node: Node, query: dict[str, str]) -> None:
        mime = query.get("mimeType", "")
        fmt = next((f for f, m in EXPORT_MIME.items() if m == mime), None)
        if node.kind not in DOC_PATHS or fmt is None:
            self.api_error(400, "badRequest", "Export only supports Docs Editors files.")
        elif node.export_too_large:
            self.api_error(403, "exportSizeLimitExceeded", "This file is too large to be exported.")
        else:
            self.send(200, node.export(fmt), mime)

    # --- plumbing ----------------------------------------------------------------------

    def redirect(self, status: int, location: str) -> None:
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send(self, status: int, body: bytes, content_type: str, name: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if name:
            ascii_name = name.encode("ascii", "ignore").decode().replace(" ", "") or "file"
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}",
            )
        self.end_headers()
        self.wfile.write(body)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, config: DriveConfig) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.config = config


def drive_endpoints(url: str) -> Endpoints:
    return Endpoints(
        drive=url, docs=url, usercontent=url, api=f"{url}/drive/v3", accounts=f"{url}/accounts"
    )


@contextmanager
def serve_drive(config: DriveConfig) -> Iterator[str]:
    """Run the server in a thread; yields ``http://127.0.0.1:PORT``."""
    server = _Server(config)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
