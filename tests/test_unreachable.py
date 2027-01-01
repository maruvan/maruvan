"""A server that cannot be reached ends a run with exit code 8 and no capture (FR-JOB-07).

DNS failures, refused connections and untrusted TLS certificates mean the server does not
answer at all (FR-CRW-09); timeouts and broken exchanges stay temporary network errors.
"""

from __future__ import annotations

import json
import ssl
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import trustme
from typer.testing import CliRunner

from maruvan_cli.app import app
from maruvan_core.errors import ConnectionLost, Unavailable, Unreachable
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import HttpSession, transport_failure
from maruvan_core.runner import RunRequest, RunResult, run_project

# strategy id, path of the target on the server, resource type
TARGETS = [
    ("file.http", "http", "/files/report.pdf", "file"),
    ("feed.rss", "http", "/feed.xml", "feed"),
    ("storage.s3.public", "http", "/bucket/", "storage.s3"),
    ("cloud.nextcloud.public", "http", "/s/Token1234567", "cloud.nextcloud"),
    ("wiki.mediawiki.api", "http", "/", "website.mediawiki"),
    ("wiki.dokuwiki.api", "http", "/doku.php", "website.dokuwiki"),
    ("wiki.confluence.api", "http", "/", "website.confluence"),
    ("wiki.wikijs.graphql", "http", "/", "website.wikijs"),
    ("wiki.xwiki.api", "http", "/", "website.xwiki"),
    ("telegram.channel.preview", "http", "/somechannel", "telegram.channel"),
    ("storage.ftp", "ftp", "/pub/", "storage.ftp"),
    ("web.site.http", "http", "/", "website"),
]


def write_project(directory: Path, strategy: str, url: str, rtype: str) -> Path:
    path = directory / "unreachable.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\n'
        "name: unreachable\ntitle: Gone\ndescription: A server that does not answer.\n"
        f"target:\n  url: {url}\n  type: {rtype}\n"
        "network:\n  per_host_rps: 1000\n"
        f"strategy:\n  id: {strategy}\n",
        encoding="utf-8",
    )
    return path


def run(path: Path, storage: Path) -> RunResult:
    return run_project(
        RunRequest(
            path=path,
            storage_root=storage,
            events=Emitter(None),
            http_backoff=0.0,
            http_retries=0,
        )
    )


def no_capture(storage: Path) -> bool:
    """Nothing was kept: neither a capture nor a partial one."""
    return not [p for p in storage.rglob("*") if p.is_dir() and p.parent.name == "captures"]


@pytest.mark.parametrize(("strategy", "scheme", "path", "rtype"), TARGETS)
def test_refused_connection_is_unavailable(
    tmp_path: Path, refused_port: int, strategy: str, scheme: str, path: str, rtype: str
) -> None:
    """FR-JOB-07: every URL strategy answers a refused connection with exit code 8."""
    url = f"{scheme}://127.0.0.1:{refused_port}{path}"
    storage = tmp_path / "storage"
    result = run(write_project(tmp_path, strategy, url, rtype), storage)
    assert result.exit_code == ExitCode.UNAVAILABLE, result.message
    assert result.message and "cannot connect" in result.message
    assert "refused" in result.message.lower()
    assert no_capture(storage)


def test_cli_exit_code(tmp_path: Path, refused_port: int, monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_pause(self: HttpSession, seconds: float, message: str) -> None:
        return None

    monkeypatch.setattr(HttpSession, "_pause", no_pause)  # the CLI retries 3 times
    url = f"http://127.0.0.1:{refused_port}/files/report.pdf"
    project = write_project(tmp_path, "file.http", url, "file")
    storage = tmp_path / "storage"
    result = CliRunner().invoke(
        app, ["run", str(project), "--json", "--storage", str(storage)], catch_exceptions=False
    )
    assert result.exit_code == ExitCode.UNAVAILABLE, result.output
    document = json.loads(result.stdout)
    assert document["exit_code"] == ExitCode.UNAVAILABLE


@pytest.fixture
def untrusted_server() -> Iterator[str]:
    """An HTTPS server whose certificate comes from a CA the client does not know."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, format: str, *args: object) -> None:
            pass

    ca = trustme.CA()
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert("127.0.0.1").configure_cert(context)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_untrusted_certificate_is_unavailable(tmp_path: Path, untrusted_server: str) -> None:
    project = write_project(tmp_path, "file.http", f"{untrusted_server}/report.pdf", "file")
    storage = tmp_path / "storage"
    result = run(project, storage)
    assert result.exit_code == ExitCode.UNAVAILABLE, result.message
    assert result.message and "network.ca_bundle" in result.message
    assert no_capture(storage)


def test_transport_failure_classes() -> None:
    """Only a failed connection is exit code 8; a timeout or a broken exchange is not."""
    refused = httpx.ConnectError("All connection attempts failed")
    refused.__cause__ = ConnectionRefusedError(61, "Connection refused")
    error = transport_failure("http://example.test/a?token=secret", refused)
    assert isinstance(error, Unreachable) and error.exit_code == ExitCode.UNAVAILABLE
    assert "(connection refused)" in str(error)
    assert "secret" not in str(error)  # FR-REC-02: messages reach events and logs
    # not a subclass of Unavailable: a page "deleted after listing" stays a 404
    assert not isinstance(error, Unavailable)

    for exc in (
        httpx.ConnectTimeout("connect timed out"),
        httpx.ReadTimeout("read timed out"),
        httpx.RemoteProtocolError("Server disconnected without sending a response"),
    ):
        error = transport_failure("http://example.test/", exc)
        assert type(error) is ConnectionLost and error.exit_code == ExitCode.ERROR
        assert str(error).startswith("network error for http://example.test/")
