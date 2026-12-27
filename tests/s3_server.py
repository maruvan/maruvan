"""A small local server that answers like S3 for ``storage.s3.public`` tests.

Buckets are addressed by path (``/bucket/key``) or, when the ``Host`` header starts with
``<bucket>.``, by host. It lists with ``ListObjectsV2`` (or only V1, as old servers do),
serves objects with MD5 ETags, and can refuse listing, answer 503 once, keep objects in
Glacier, send a multipart ETag or a body that does not match its ETag.
"""

from __future__ import annotations

import base64
import hashlib
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
from urllib.parse import parse_qs, quote, unquote, urlsplit
from xml.sax.saxutils import escape

LAST_MODIFIED = "2024-05-01T10:00:00.000Z"
NS = "http://s3.amazonaws.com/doc/2006-03-01/"


@dataclass
class S3Object:
    body: bytes
    storage_class: str = "STANDARD"
    etag: str | None = None
    """A fixed ETag instead of the MD5 of the body (multipart uploads, broken objects)."""
    modified: str | None = None
    size: int | None = None
    """A listed size instead of the body length: huge objects for dry runs, kept small."""


@dataclass
class S3Config:
    buckets: dict[str, dict[str, S3Object]]
    v1_only: bool = False
    closed: set[str] = field(default_factory=set)
    """Buckets whose listing is denied while objects stay readable."""
    private: set[str] = field(default_factory=set)
    """Buckets whose listing is public while every object is denied."""
    denied: set[str] = field(default_factory=set)
    """Keys that the listing names and nobody may read."""
    stuck: bool = False
    """The listing ends after its first page, and says that there is more."""
    slow_down_once: bool = False
    """Answer the next listing request with 503 SlowDown."""
    region: str | None = None
    """``host:port``: requests to any other host are redirected there, as S3 does when the
    bucket is in another region."""
    requests: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def etag(self, obj: S3Object) -> str:
        return obj.etag or hashlib.md5(obj.body, usedforsecurity=False).hexdigest()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server
    error_codes: ClassVar[dict[str, int]] = {
        "AccessDenied": 403,
        "NoSuchBucket": 404,
        "NoSuchKey": 404,
        "InvalidObjectState": 403,
        "SlowDown": 503,
    }

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        config = self.server.config
        with config.lock:
            config.requests.append(self.path)
        if config.region and self.headers.get("Host") != config.region:
            self.send_response(307)
            self.send_header("Location", f"http://{config.region}{self.path}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        parts = urlsplit(self.path)
        path = unquote(parts.path)
        host = (self.headers.get("Host") or "").split(":", 1)[0]
        bucket_name = next((b for b in config.buckets if host.startswith(b + ".")), None)
        if bucket_name is not None:
            key = path.lstrip("/")
        else:
            bucket_name, _, key = path.lstrip("/").partition("/")
        bucket = config.buckets.get(bucket_name)
        if bucket is None:
            self.error("NoSuchBucket", "The specified bucket does not exist")
            return
        query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        if not key:
            self.listing(bucket_name, bucket, query)
            return
        obj = bucket.get(key)
        if obj is not None and (bucket_name in config.private or key in config.denied):
            self.error("AccessDenied", "Access Denied")
            return
        if obj is None:
            self.error("NoSuchKey", "The specified key does not exist.")
            return
        if obj.storage_class in ("GLACIER", "DEEP_ARCHIVE"):
            self.error("InvalidObjectState", "The operation is not valid for the storage class")
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(obj.body)))
        self.send_header("ETag", f'"{config.etag(obj)}"')
        self.send_header("Last-Modified", "Wed, 01 May 2024 10:00:00 GMT")
        self.end_headers()
        self.wfile.write(obj.body)

    def listing(self, name: str, bucket: dict[str, S3Object], query: dict[str, str]) -> None:
        config = self.server.config
        if name in config.closed:
            self.error("AccessDenied", "Access Denied")
            return
        with config.lock:
            slow, config.slow_down_once = config.slow_down_once, False
        if slow:
            self.error("SlowDown", "Please reduce your request rate.")
            return
        prefix = query.get("prefix", "")
        max_keys = int(query.get("max-keys", "1000"))
        v2 = query.get("list-type") == "2" and not config.v1_only
        if v2:
            token = query.get("continuation-token")
            after = (
                base64.urlsafe_b64decode(token).decode() if token else query.get("start-after", "")
            )
        else:
            after = query.get("marker", "")
        keys = sorted(k for k in bucket if k.startswith(prefix) and k > after)
        page, rest = keys[:max_keys], keys[max_keys:]
        if config.stuck and after:
            page, rest = [], keys
        items = []
        for key in page:
            obj = bucket[key]
            size = len(obj.body) if obj.size is None else obj.size
            items.append(
                "<Contents>"
                f"<Key>{escape(key)}</Key>"
                f"<LastModified>{obj.modified or LAST_MODIFIED}</LastModified>"
                f"<ETag>&quot;{config.etag(obj)}&quot;</ETag><Size>{size}</Size>"
                f"<StorageClass>{obj.storage_class}</StorageClass>"
                "</Contents>"
            )
        head = [
            f"<Name>{escape(name)}</Name><Prefix>{escape(prefix)}</Prefix>",
            f"<MaxKeys>{max_keys}</MaxKeys>",
            f"<IsTruncated>{'true' if rest else 'false'}</IsTruncated>",
        ]
        if v2:
            head.append(f"<KeyCount>{len(page)}</KeyCount>")
            if rest and not config.stuck:
                token = base64.urlsafe_b64encode(page[-1].encode()).decode()
                head.append(f"<NextContinuationToken>{token}</NextContinuationToken>")
        else:
            head.append(f"<Marker>{escape(after)}</Marker>")
        body = (
            f'<?xml version="1.0" encoding="UTF-8"?>\n<ListBucketResult xmlns="{NS}">'
            + "".join(head)
            + "".join(items)
            + "</ListBucketResult>"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def error(self, code: str, message: str) -> None:
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f"<Error><Code>{code}</Code><Message>{escape(message)}</Message>"
            "<RequestId>TEST</RequestId></Error>"
        ).encode()
        self.send_response(self.error_codes.get(code, 400))
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, config: S3Config) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.config = config


def object_path(bucket: str, key: str) -> str:
    return f"/{bucket}/{quote(key, safe='/~')}"


@contextmanager
def serve_s3(config: S3Config) -> Iterator[str]:
    """Run the server in a thread; yields its ``http://127.0.0.1:PORT`` address."""
    server = _Server(config)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
