"""A small local server that answers like Nextcloud for ``cloud.nextcloud.public`` tests.

It serves share pages, ``status.php`` and public WebDAV in both forms: the current
``/public.php/dav/files/<token>/`` and the legacy ``/public.php/webdav/`` with the token as
the Basic user. Shares can be protected by a password, forbid downloads, hold one file, carry
server checksums, or live under a prefix such as ``/nextcloud``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import posixpath
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

LAST_MODIFIED = "Wed, 01 May 2024 10:00:00 GMT"

Tree = dict[str, Any]
"""Folder: name to ``bytes`` (a file) or ``dict`` (a folder)."""


@dataclass
class ShareConfig:
    root: Tree | bytes
    name: str = "shared"
    password: bool = False
    hide_download: bool = False
    checksums: dict[str, str] = field(default_factory=dict)
    """Path to the ``oc:checksums`` value, such as ``SHA1:…``."""
    denied: set[str] = field(default_factory=set)
    """Paths whose download is forbidden."""
    dates: dict[str, datetime] = field(default_factory=dict)
    """Path of a file to the time of its last change, which its ETag is made of too."""
    odd: set[str] = field(default_factory=set)
    """Paths that a listing names without any of their properties."""
    silent: set[str] = field(default_factory=set)
    """Folders whose listing is a ``multistatus`` with nothing in it."""


@dataclass
class NextcloudConfig:
    shares: dict[str, ShareConfig]
    prefix: str = ""
    """Path of the installation, such as ``/nextcloud``."""
    legacy: bool = False
    """Only ``/public.php/webdav`` (Nextcloud before 29, ownCloud 10)."""
    product: str = "Nextcloud"
    requests: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def log_message(self, format: str, *args: object) -> None:
        pass

    @property
    def config(self) -> NextcloudConfig:
        return self.server.config

    def do_GET(self) -> None:
        self.dispatch("GET")

    def do_PROPFIND(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        self.dispatch("PROPFIND")

    def dispatch(self, method: str) -> None:
        path = unquote(urlsplit(self.path).path)
        with self.config.lock:
            self.config.requests.append(f"{method} {path} depth={self.headers.get('Depth')}")
        prefix = self.config.prefix
        if not path.startswith(prefix + "/"):
            self.send(404, b"not found", "text/plain")
            return
        path = path[len(prefix) :]
        if path == "/status.php" and method == "GET":
            status = {"installed": True, "version": "29.0.4", "productname": self.config.product}
            self.send(200, json.dumps(status).encode(), "application/json")
            return
        for page in ("/s/", "/index.php/s/"):
            if path.startswith(page) and method == "GET":
                self.share_page(path[len(page) :].strip("/"))
                return
        if path.startswith("/public.php/dav/files/") and not self.config.legacy:
            token, _, inner = path[len("/public.php/dav/files/") :].partition("/")
            base = f"{prefix}/public.php/dav/files/{token}"
            self.dav(method, token, "/" + inner, base, authorized=True)
            return
        if path == "/public.php/webdav" or path.startswith("/public.php/webdav/"):
            token = self.basic_user()
            inner = path[len("/public.php/webdav") :] or "/"
            self.dav(method, token, inner, f"{prefix}/public.php/webdav", authorized=token != "")
            return
        self.send(404, b"not found", "text/plain")

    def basic_user(self) -> str:
        value = self.headers.get("Authorization") or ""
        if not value.startswith("Basic "):
            return ""
        user, _, _ = base64.b64decode(value[6:]).decode().partition(":")
        return user

    def share_page(self, token: str) -> None:
        share = self.config.shares.get(token)
        if share is None:
            self.send(404, b"<html><body>Share not found</body></html>", "text/html")
            return
        if share.password:
            action = f"{self.config.prefix}/s/{token}/authenticate/showShare"
            form = f'<form method="post" action="{action}"><input name="password"></form>'
            body = f'<html><body class="nextcloud">{form}</body></html>'
        else:
            mimetype = "httpd/unix-directory" if isinstance(share.root, dict) else "text/plain"
            body = (
                '<html><head><title>Nextcloud</title></head><body id="body-public">'
                f'<input type="hidden" name="sharingToken" value="{token}">'
                f'<input type="hidden" name="mimetype" value="{mimetype}">'
                "</body></html>"
            )
        self.send(200, body.encode(), "text/html; charset=utf-8")

    def dav(self, method: str, token: str, inner: str, base: str, *, authorized: bool) -> None:
        share = self.config.shares.get(token)
        if share is None:
            self.dav_error(404, "Sabre\\DAV\\Exception\\NotFound", "Share not found")
            return
        if not authorized or share.password:
            self.dav_error(401, "Sabre\\DAV\\Exception\\NotAuthenticated", "Password required")
            return
        inner = posixpath.normpath(inner) if inner not in ("", "/") else "/"
        node = self.lookup(share, inner)
        if node is None:
            self.dav_error(404, "Sabre\\DAV\\Exception\\NotFound", "File not found")
            return
        if method == "GET":
            if isinstance(node, dict):
                self.send(405, b"", "text/plain")
            elif share.hide_download or inner in share.denied:
                denied = "Access to this resource has been denied"
                self.dav_error(403, "Sabre\\DAV\\Exception\\Forbidden", denied)
            else:
                name = posixpath.basename(inner) or share.name
                self.send(200, node, "application/octet-stream", etag=_md5(node), name=name)
            return
        depth = self.headers.get("Depth", "1")
        items = [(inner, node)]
        if isinstance(node, dict) and depth == "1":
            items += [(posixpath.join(inner, name), child) for name, child in node.items()]
            items = [] if inner in share.silent else items
        responses = "".join(self.prop_response(base, path, item, share) for path, item in items)
        body = (
            '<?xml version="1.0"?>\n'
            '<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns" '
            'xmlns:s="http://sabredav.org/ns">' + responses + "</d:multistatus>"
        ).encode("utf-8")
        self.send(207, body, "application/xml; charset=utf-8")

    def prop_response(self, base: str, path: str, node: Any, share: ShareConfig) -> str:
        folder = isinstance(node, dict)
        href = base + quote(path.rstrip("/"), safe="/") + ("/" if folder else "")
        if path in share.odd:
            return (
                f"<d:response><d:href>{escape(href)}</d:href><d:propstat><d:prop><d:getetag/>"
                "</d:prop><d:status>HTTP/1.1 403 Forbidden</d:status></d:propstat></d:response>"
            )
        date = share.dates.get(path)
        modified = format_datetime(date, usegmt=True) if date else LAST_MODIFIED
        version = hashlib.sha1((path + (modified if date else "")).encode()).hexdigest()[:13]
        props = [
            f"<d:getlastmodified>{modified}</d:getlastmodified>",
            f'<d:getetag>"{version}"</d:getetag>',
            f"<oc:fileid>{file_id(path)}</oc:fileid>",
            "<oc:permissions>SR</oc:permissions>",
        ]
        missing = []
        if folder:
            props.append("<d:resourcetype><d:collection/></d:resourcetype>")
            props.append(f"<oc:size>{_size(node)}</oc:size>")
            missing.append("<d:getcontentlength/>")
        else:
            props.append("<d:resourcetype/>")
            props.append(f"<d:getcontentlength>{len(node)}</d:getcontentlength>")
            props.append("<d:getcontenttype>application/octet-stream</d:getcontenttype>")
            checksum = share.checksums.get(path)
            if checksum:
                props.append(f"<oc:checksums><oc:checksum>{checksum}</oc:checksum></oc:checksums>")
            else:
                missing.append("<oc:checksums/>")
        stat = (
            f"<d:propstat><d:prop>{''.join(props)}</d:prop>"
            "<d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
        )
        if missing:
            stat += (
                f"<d:propstat><d:prop>{''.join(missing)}</d:prop>"
                "<d:status>HTTP/1.1 404 Not Found</d:status></d:propstat>"
            )
        return f"<d:response><d:href>{escape(href)}</d:href>{stat}</d:response>"

    def lookup(self, share: ShareConfig, path: str) -> Any:
        node: Any = share.root
        for part in [p for p in path.split("/") if p]:
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return node

    def dav_error(self, status: int, exception: str, message: str) -> None:
        body = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<d:error xmlns:d="DAV:" xmlns:s="http://sabredav.org/ns">'
            f"<s:exception>{escape(exception)}</s:exception><s:message>{escape(message)}</s:message>"
            "</d:error>"
        ).encode()
        self.send(status, body, "application/xml; charset=utf-8")

    def send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        etag: str | None = None,
        name: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if etag:
            self.send_header("ETag", f'"{etag}"')
        if name:
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name)}")
        self.end_headers()
        self.wfile.write(body)


def file_id(path: str) -> int:
    return int(hashlib.sha1(path.encode()).hexdigest()[:12], 16)


def _size(node: Any) -> int:
    return sum(_size(child) for child in node.values()) if isinstance(node, dict) else len(node)


def _md5(body: bytes) -> str:
    return hashlib.md5(body, usedforsecurity=False).hexdigest()


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, config: NextcloudConfig) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.config = config


@contextmanager
def serve_nextcloud(config: NextcloudConfig) -> Iterator[str]:
    """Run the server in a thread; yields ``http://127.0.0.1:PORT`` plus the prefix."""
    server = _Server(config)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}{config.prefix}"
    finally:
        server.shutdown()
        server.server_close()
