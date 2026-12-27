"""A local server that answers like the public API of Yandex Disk, and a fake ydiskarc.

The server serves ``/v1/disk/public/resources`` (``public_key``, ``path``, ``limit``,
``offset``), ``/v1/disk/public/resources/download`` and the download links it hands out.
Resources are keyed by their public link (``https://disk.yandex.ru/d/...``) and, as in the
real API, found by the same path on any host of Yandex Disk: tests never reach Yandex. The
fake ydiskarc behaves like ydiskarc 1.1 (``sync``, ``full``, ``version``, the hosts it
takes) and talks to the server named in ``FAKE_YDISKARC_API``.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

CREATED = "2024-05-01T10:00:00+00:00"
MODIFIED = "2024-06-02T12:30:00+00:00"

Tree = dict[str, Any]
"""Folder: name to ``bytes`` (a file) or ``dict`` (a folder)."""


@dataclass
class PublicResource:
    root: Tree | bytes
    name: str = "Архив"
    checksums: dict[str, dict[str, str]] = field(default_factory=dict)
    """Path to checksums the API reports instead of the real ones, such as ``{"md5": …}``."""
    broken_downloads: set[str] = field(default_factory=set)
    """Paths whose download link answers 404 (ydiskarc logs it and goes on)."""
    broken_lists: set[str] = field(default_factory=set)
    """Folders that the API answers Maruvan about with an error, and ydiskarc not."""
    hidden: dict[str, int] = field(default_factory=dict)
    """Folder to a number of items that the API counts there and does not list."""
    dates: dict[str, datetime] = field(default_factory=dict)
    """Path of a file to the time of its last change."""
    revision: int = 1714557600000000


@dataclass
class YandexConfig:
    resources: dict[str, PublicResource]
    requests: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


def _known_link(config: YandexConfig, link: str) -> str:
    """The configured link with the key of ``link``, whatever the host."""
    path = urlsplit(link).path
    return next((known for known in config.resources if urlsplit(known).path == path), link)


def _node(resource: PublicResource, path: str) -> Tree | bytes | None:
    node: Tree | bytes = resource.root
    for part in [p for p in path.split("/") if p]:
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _resource_id(link: str, path: str) -> str:
    return "1130000001:" + hashlib.sha256(f"{link}{path}".encode()).hexdigest()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def log_message(self, format: str, *args: object) -> None:
        pass

    @property
    def config(self) -> YandexConfig:
        return self.server.config

    @property
    def origin(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host!s}:{port}"

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        with self.config.lock:
            self.config.requests.append(f"GET {parts.path} {json.dumps(query, sort_keys=True)}")
        if "Authorization" in self.headers:
            self.json(400, {"error": "UnexpectedAuthorization", "description": "no token"})
            return
        link = _known_link(self.config, query.get("public_key", ""))
        resource = self.config.resources.get(link)
        path = query.get("path") or "/"
        node = _node(resource, path) if resource is not None else None
        if parts.path.startswith("/v1/disk/public/") and (resource is None or node is None):
            self.json(
                404,
                {
                    "message": "Не удалось найти запрошенный ресурс.",
                    "description": "Resource not found.",
                    "error": "DiskNotFoundError",
                },
            )
            return
        if parts.path == "/v1/disk/public/resources":
            assert resource is not None and node is not None
            tool = "urllib" in (self.headers.get("User-Agent") or "")
            if path in resource.broken_lists and not tool:
                self.json(500, {"error": "InternalServerError", "description": "Try later."})
                return
            limit = int(query.get("limit") or 20)
            offset = int(query.get("offset") or 0)
            self.json(200, self.describe(link, resource, path, node, limit, offset))
        elif parts.path == "/v1/disk/public/resources/download":
            href = f"{self.origin}/dl?public_key={quote(link, safe='')}&path={quote(path, safe='')}"
            self.json(200, {"href": href, "method": "GET", "templated": False})
        elif parts.path == "/dl":
            if resource is None or not isinstance(node, bytes) or path in resource.broken_downloads:
                self.send(404, b"not found", "text/plain")
                return
            self.send(200, node, "application/octet-stream")
        else:
            self.send(404, b"not found", "text/plain")

    def describe(
        self,
        link: str,
        resource: PublicResource,
        path: str,
        node: Tree | bytes,
        limit: int,
        offset: int,
        *,
        nested: bool = False,
    ) -> dict[str, Any]:
        name = resource.name if path == "/" else path.rstrip("/").rsplit("/", 1)[-1]
        data: dict[str, Any] = {
            "name": name,
            "path": path,
            "created": CREATED,
            "modified": resource.dates[path].isoformat() if path in resource.dates else MODIFIED,
            "resource_id": _resource_id(link, path),
            "revision": resource.revision,
        }
        if path == "/":
            data["public_key"] = link
            data["public_url"] = link
        if isinstance(node, bytes):
            sums = {
                "md5": hashlib.md5(node, usedforsecurity=False).hexdigest(),
                "sha256": hashlib.sha256(node).hexdigest(),
                **resource.checksums.get(path, {}),
            }
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
            data.update(
                {
                    "type": "file",
                    "size": len(node),
                    "mime_type": mime,
                    "media_type": "document",
                    "antivirus_status": "clean",
                    "file": f"{self.origin}/dl?public_key={quote(link, safe='')}"
                    f"&path={quote(path, safe='')}",
                    **sums,
                }
            )
            return data
        data["type"] = "dir"
        if nested:
            return data
        names = list(node)
        items = []
        for child in names[offset : offset + limit]:
            child_path = path.rstrip("/") + "/" + child
            items.append(self.describe(link, resource, child_path, node[child], 0, 0, nested=True))
        data["_embedded"] = {
            "items": items,
            "limit": limit,
            "offset": offset,
            "total": len(names) + resource.hidden.get(path, 0),
            "path": path,
            "public_key": link,
            "sort": "",
        }
        return data

    def json(self, status: int, body: dict[str, Any]) -> None:
        self.send(status, json.dumps(body, ensure_ascii=False).encode(), "application/json")

    def send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, config: YandexConfig) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.config = config


@contextmanager
def serve_yandex(config: YandexConfig) -> Iterator[str]:
    """Run the server; yields the API root ``http://127.0.0.1:<port>/v1/disk``."""
    server = _Server(config)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host!s}:{port}/v1/disk"
    finally:
        server.shutdown()
        server.server_close()


FAKE_YDISKARC = r"""
import json, os, re, sys, urllib.error, urllib.parse, urllib.request

args = sys.argv[1:]
if args == ["version"]:
    print(os.environ.get("FAKE_YDISKARC_VERSION", "ydiskarc 1.1.0"))
    sys.exit(0)
if os.environ.get("FAKE_YDISKARC_ARGS"):
    with open(os.environ["FAKE_YDISKARC_ARGS"], "a") as fh:
        fh.write(json.dumps(args) + "\n")
API = os.environ.get("FAKE_YDISKARC_API")
if not API:  # never reach the real service from tests
    print("Error: FAKE_YDISKARC_API is not set", file=sys.stderr)
    sys.exit(1)
LIMIT = int(os.environ.get("FAKE_YDISKARC_LIMIT", "1000"))
STOP_AFTER = int(os.environ.get("FAKE_YDISKARC_STOP_AFTER", "0"))
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
command, url, rest = args[0], args[1], args[2:]
if not re.match(r"https://disk\.yandex\.(ru|com)/[di]/[A-Za-z0-9_-]+", url):
    print(f"Invalid Yandex.Disk URL: {url}", file=sys.stderr)
    sys.exit(1)
opts = {"update": False, "nofiles": False, "metadata": False, "verbose": False}
output = filename = None
i = 0
while i < len(rest):
    arg = rest[i]
    if arg in ("-o", "--output"):
        output = rest[i + 1]; i += 2; continue
    if arg in ("-f", "--filename"):
        filename = rest[i + 1]; i += 2; continue
    if arg == "--parallel":
        i += 2; continue
    key = {"--update": "update", "-n": "nofiles", "--nofiles": "nofiles", "-m": "metadata",
           "--metadata": "metadata", "-v": "verbose", "--verbose": "verbose"}.get(arg)
    if key is None:
        print(f"Error: no such option: {arg}", file=sys.stderr)
        sys.exit(2)
    opts[key] = True
    i += 1
output = output or url.rsplit("/d/", 1)[-1]
saved = 0


def log(text):
    if opts["verbose"]:
        print(f"2026-12-03 10:00:00 - ydiskarc - ERROR - {text}", file=sys.stderr)


def get(address):
    with opener.open(address, timeout=30) as response:
        return response.read()


def api(method, **params):
    return get(f"{API}/public/{method}?" + urllib.parse.urlencode(params))


def download(href, target):
    global saved
    body = get(href)
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    if STOP_AFTER and saved >= STOP_AFTER:
        with open(target, "wb") as fh:
            fh.write(body[: len(body) // 2])
        print("Error: Connection reset by peer", file=sys.stderr)
        sys.exit(1)
    with open(target, "wb") as fh:
        fh.write(body)
    saved += 1


def local(path):
    return os.path.join(output, *[p.rstrip() for p in path.split("/") if p.strip()])


def scan(path):
    data = json.loads(api("resources", public_key=url, path=path, limit=LIMIT))
    count = size = 0
    for item in data.get("_embedded", {}).get("items", []):
        if item["type"] == "dir":
            c, s = scan(item["path"])
            count, size = count + c, size + s
        elif not (opts["update"] and os.path.exists(local(item["path"]))):
            count, size = count + 1, size + item.get("size", 0)
    return count, size


def store(path):
    body = api("resources", public_key=url, path=path, limit=LIMIT)
    folder = local(path)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "_metadata.json"), "wb") as fh:
        fh.write(body)
    for item in json.loads(body).get("_embedded", {}).get("items", []):
        if item["type"] == "dir":
            try:
                store(item["path"])
            except Exception as exc:
                log(f"folder {item['path']}: {exc}")
            continue
        if opts["nofiles"]:
            continue
        target = local(item["path"])
        if opts["update"] and os.path.exists(target):
            continue
        try:
            download(item["file"], target)
        except urllib.error.URLError as exc:
            log(f"file {item['path']}: {exc}")


try:
    if command == "sync":
        if not opts["nofiles"]:
            count, size = scan("")
            print(f"Total files to download: {count}")
            print(f"Total size: {size / 1024:.2f} KB")
            if count == 0:
                done = "All files are already up to date."
                print(done if opts["update"] else "No files found to download.")
                sys.exit(0)
        store("")
    elif command == "full":
        os.makedirs(output, exist_ok=True)
        body = api("resources", public_key=url)
        if opts["metadata"]:
            with open(os.path.join(output, "_metadata.json"), "wb") as fh:
                fh.write(body)
        href = json.loads(api("resources/download", public_key=url))["href"]
        download(href, os.path.join(output, filename or "dump.zip"))
    else:
        print(f"Error: no such command {command}", file=sys.stderr)
        sys.exit(2)
except urllib.error.HTTPError as exc:
    print(f"Error: {exc.code} Client Error: {exc.reason} for url: {exc.url}", file=sys.stderr)
    sys.exit(1)
"""


def install_ydiskarc(directory: Path) -> Path:
    """The fake ydiskarc as ``directory/ydiskarc``; returns the script."""
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "ydiskarc"
    script.write_text(f"#!{sys.executable}\n{FAKE_YDISKARC}", encoding="utf-8")
    script.chmod(0o755)
    return script
