"""TLS client certificates as credentials (ADR-0021, FR-AUTH-10)."""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import socket
import ssl
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
import trustme
from cryptography.hazmat.primitives import serialization
from typer.testing import CliRunner

from maruvan_cli.app import app
from maruvan_core.credentials import CredentialStore
from maruvan_core.errors import (
    AccessDenied,
    ConflictError,
    ConnectionLost,
    MaruvanError,
    UsageError,
)
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import HttpSession, connection_broke, untrusted_certificate
from maruvan_core.runner import RunRequest, RunResult, run_project

PASSPHRASE = "s3cret-pass"


@dataclass
class Pki:
    ca: Path
    cert: Path
    key: Path
    encrypted_key: Path
    other_key: Path


@pytest.fixture(scope="module")
def pki(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Pki, trustme.CA]]:
    folder = tmp_path_factory.mktemp("pki")
    ca = trustme.CA()
    client = ca.issue_cert("client.test", common_name="Archivist")
    other = ca.issue_cert("other.test", common_name="Somebody else")
    paths = Pki(
        ca=folder / "ca.pem",
        cert=folder / "client.pem",
        key=folder / "client-key.pem",
        encrypted_key=folder / "client-key-encrypted.pem",
        other_key=folder / "other-key.pem",
    )
    ca.cert_pem.write_to_path(str(paths.ca))
    paths.cert.write_bytes(b"".join(blob.bytes() for blob in client.cert_chain_pems))
    client.private_key_pem.write_to_path(str(paths.key))
    other.private_key_pem.write_to_path(str(paths.other_key))
    key = serialization.load_pem_private_key(client.private_key_pem.bytes(), password=None)
    paths.encrypted_key.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(PASSPHRASE.encode()),
        )
    )
    yield paths, ca


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        peer = self.connection.getpeercert() or {}  # type: ignore[attr-defined]
        names = [
            value for rdn in peer.get("subject", ()) for key, value in rdn if key == "commonName"
        ]
        body = f"<html><head><title>Hello {', '.join(names)}</title></head><body>ok</body></html>"
        data = body.encode()
        self.send_response(200 if self.path != "/robots.txt" else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Set-Cookie", "session=from-server")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture(scope="module")
def server(pki: tuple[Pki, trustme.CA]) -> Iterator[str]:
    """An HTTPS server that accepts only clients with a certificate of the test CA."""
    _, ca = pki
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert("127.0.0.1").configure_cert(context)
    ca.configure_trust(context)
    context.verify_mode = ssl.CERT_REQUIRED
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    httpd.handle_error = lambda request, address: None  # type: ignore[method-assign]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"https://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def project(
    tmp_path: Path, url: str, ca: Path, credentials: str = "", strategy: str = "file.http"
) -> Path:
    path = tmp_path / "secure.yaml"
    options = (
        "  options:\n    scope: page\n    use_sitemaps: false\n" if strategy != "file.http" else ""
    )
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: secure\ntitle: Secure portal\n'
        f"description: Behind a client certificate.\ntarget:\n  url: {url}\n"
        f"network:\n  per_host_rps: 1000\n  ca_bundle: {ca}\n"
        + (f"credentials: [{credentials}]\n" if credentials else "")
        + f"strategy:\n  id: {strategy}\n"
        + options,
        encoding="utf-8",
    )
    return path


def run(path: Path, tmp_path: Path, store: CredentialStore) -> RunResult:
    return run_project(
        RunRequest(
            path=path,
            storage_root=tmp_path / "storage",
            credentials_root=store.root,
            http_backoff=0,
            http_retries=0,
        )
    )


def warc_bytes(capture: Path) -> bytes:
    return b"".join(gzip.decompress(w.read_bytes()) for w in capture.glob("data/**/*.warc.gz"))


def test_fr_auth_10_store_keeps_certificates_private(
    tmp_path: Path, pki: tuple[Pki, trustme.CA]
) -> None:
    paths, _ = pki
    store = CredentialStore(tmp_path / "credentials")
    cert = store.add_client_cert("archive", paths.cert, paths.key, ["127.0.0.1", "*.Example.org"])
    info = cert.describe()
    assert info["hosts"] == ["*.example.org", "127.0.0.1"]
    assert info["subject"] and "Archivist" in info["subject"] and info["not_after"]
    assert "PRIVATE KEY" not in json.dumps(info)
    if os.name == "posix":
        assert cert.path.stat().st_mode & 0o777 == 0o700
        assert (cert.path / "key.pem").stat().st_mode & 0o777 == 0o600
    with pytest.raises(ConflictError):
        store.add_client_cert("archive", paths.cert, paths.key, ["127.0.0.1"])
    with pytest.raises(UsageError, match="do not match"):
        store.add_client_cert("wrong", paths.cert, paths.other_key, ["127.0.0.1"])
    with pytest.raises(UsageError, match="--host"):
        store.add_client_cert("nohost", paths.cert, paths.key, [])
    with pytest.raises(UsageError, match="not a host name"):
        store.add_client_cert("badhost", paths.cert, paths.key, ["https://a.org/"])
    assert [c.name for c in store.client_certs()] == ["archive"]


def test_fr_auth_10_certificate_opens_the_site(
    tmp_path: Path, pki: tuple[Pki, trustme.CA], server: str
) -> None:
    paths, _ = pki
    store = CredentialStore(tmp_path / "credentials")
    store.add_client_cert("archive", paths.cert, paths.key, ["127.0.0.1"])
    path = project(tmp_path, f"{server}/report", paths.ca, "client_cert:archive")
    result = run(path, tmp_path, store)
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    [saved] = (result.capture_dir / "data/files").iterdir()
    assert b"Hello Archivist" in saved.read_bytes()
    environment = result.manifest["environment"]
    assert environment["client_certificates"] == [
        {"credential": "client_cert:archive", "hosts": ["127.0.0.1"]}
    ]
    assert "set-cookie" in environment["masked_headers"]  # a credential is in use
    records = warc_bytes(result.capture_dir)
    assert b"maruvan-client-certificates: client_cert:archive (127.0.0.1)" in records
    assert b"PRIVATE KEY" not in records and b"from-server" not in records
    assert store.client_cert("archive").info()["last_used_at"]


def test_fr_auth_10_crawl_with_a_certificate(
    tmp_path: Path, pki: tuple[Pki, trustme.CA], server: str
) -> None:
    paths, _ = pki
    store = CredentialStore(tmp_path / "credentials")
    store.add_client_cert("archive", paths.cert, paths.key, ["127.0.0.1"])
    path = project(tmp_path, f"{server}/", paths.ca, "client_cert:archive", "web.site.http")
    result = run(path, tmp_path, store)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    pages = (result.capture_dir / "data/web/pages/pages.jsonl").read_text(encoding="utf-8")
    assert "Hello Archivist" in pages


def test_fr_auth_10_certificate_only_for_its_hosts(
    tmp_path: Path, pki: tuple[Pki, trustme.CA], server: str
) -> None:
    paths, _ = pki
    store = CredentialStore(tmp_path / "credentials")
    store.add_client_cert("elsewhere", paths.cert, paths.key, ["portal.example.org"])
    listed = project(tmp_path, f"{server}/report", paths.ca, "client_cert:elsewhere")
    assert run(listed, tmp_path, store).exit_code != 0  # the server asked, nothing was sent
    store.add_client_cert("archive", paths.cert, paths.key, ["127.0.0.1"])
    unlisted = project(tmp_path, f"{server}/report", paths.ca)
    assert run(unlisted, tmp_path, store).exit_code != 0  # not in the project's credentials
    missing = project(tmp_path, f"{server}/report", paths.ca, "client_cert:absent")
    refused = run(missing, tmp_path, store)
    assert refused.exit_code != 0 and refused.message and "auth add client_cert" in refused.message


def test_fr_auth_10_encrypted_key_needs_the_variable(
    tmp_path: Path, pki: tuple[Pki, trustme.CA], server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, _ = pki
    store = CredentialStore(tmp_path / "credentials")
    with pytest.raises(UsageError, match="MARUVAN_CRED_LOCKED"):
        store.add_client_cert("locked", paths.cert, paths.encrypted_key, ["127.0.0.1"])
    monkeypatch.setenv("MARUVAN_CRED_LOCKED", PASSPHRASE)
    cert = store.add_client_cert("locked", paths.cert, paths.encrypted_key, ["127.0.0.1"])
    assert cert.describe()["encrypted_key"] is True
    assert PASSPHRASE not in json.dumps(cert.info())  # the passphrase is not stored
    path = project(tmp_path, f"{server}/report", paths.ca, "client_cert:locked")
    assert run(path, tmp_path, store).exit_code == 0
    monkeypatch.delenv("MARUVAN_CRED_LOCKED")
    refused = run(path, tmp_path, store)
    assert refused.exit_code == 2 and refused.message and "MARUVAN_CRED_LOCKED" in refused.message


def test_fr_auth_10_cli(
    tmp_path: Path, pki: tuple[Pki, trustme.CA], monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, _ = pki
    monkeypatch.setenv("MARUVAN_CREDENTIALS_DIR", str(tmp_path / "credentials"))
    cli = CliRunner()
    added = cli.invoke(
        app,
        [
            "auth", "add", "client_cert", "--label", "portal", "--cert", str(paths.cert),
            "--key", str(paths.key), "--host", "127.0.0.1", "--json",
        ],
    )  # fmt: skip
    assert added.exit_code == 0, added.output
    assert json.loads(added.output)["project"] == {"credentials": ["client_cert:portal"]}
    listed = json.loads(cli.invoke(app, ["auth", "list", "--json"]).output)
    assert [item["credential"] for item in listed] == ["client_cert:portal"]
    assert cli.invoke(app, ["auth", "login", "client_cert"]).exit_code == 2
    removed = cli.invoke(app, ["auth", "logout", "client_cert:portal", "--json"])
    assert removed.exit_code == 0 and json.loads(removed.output)["removed"] is True
    assert cli.invoke(app, ["auth", "logout", "client_cert:portal"]).exit_code != 0


# --- alerts after the handshake -------------------------------------------------------------------

CERTIFICATE_REQUIRED = "[SSL: TLSV13_ALERT_CERTIFICATE_REQUIRED] tlsv13 alert certificate required"
INTERNAL_ERROR = "[SSL: TLSV1_ALERT_INTERNAL_ERROR] tlsv1 alert internal error"


@pytest.fixture(scope="module")
def strict_server(pki: tuple[Pki, trustme.CA]) -> Iterator[str]:
    """A TLS 1.3 server that only refuses clients without a certificate.

    It reads what the client sent before it closes. ``server`` closes at once, and then the
    reset of the connection may come before the client has read the alert.
    """
    _, ca = pki
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    ca.issue_cert("127.0.0.1").configure_cert(context)
    ca.configure_trust(context)
    context.verify_mode = ssl.CERT_REQUIRED
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                plain, _ = listener.accept()
            except OSError:
                return  # the test is over
            with context.wrap_socket(
                plain, server_side=True, do_handshake_on_connect=False
            ) as connection:
                try:
                    connection.do_handshake()
                except ssl.SSLError:
                    connection.shutdown(socket.SHUT_WR)
                    while connection.recv(65536):
                        pass

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield f"https://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        listener.close()


@pytest.mark.parametrize(
    ("strategy", "exit_code"),
    [
        ("file.http", ExitCode.NEEDS_ACCESS),
        ("wiki.xwiki.api", ExitCode.NEEDS_ACCESS),
        ("wiki.wikijs.graphql", ExitCode.NEEDS_ACCESS),
        ("web.site.http", ExitCode.UNAVAILABLE),  # like every site that no page opens of
    ],
)
def test_fr_auth_10_a_run_says_that_the_server_wants_a_certificate(
    tmp_path: Path,
    pki: tuple[Pki, trustme.CA],
    strict_server: str,
    strategy: str,
    exit_code: ExitCode,
) -> None:
    paths, _ = pki
    path = project(tmp_path, f"{strict_server}/report", paths.ca)
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("id: file.http", f"id: {strategy}"), encoding="utf-8")
    result = run(path, tmp_path, CredentialStore(tmp_path / "credentials"))
    assert result.exit_code == exit_code, result.message
    assert result.message and "requires a TLS client certificate" in result.message
    assert "maruvan auth add client_cert" in result.message
    assert "--host 127.0.0.1`" in result.message


class BreaksOff(httpx.AsyncByteStream):
    """A body whose connection fails with ``error`` after ``data``."""

    def __init__(self, data: bytes, error: Exception) -> None:
        self.data = data
        self.error = error
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.data
        raise self.error

    async def aclose(self) -> None:
        self.closed = True


Ask = Callable[[HttpSession, str], Awaitable[Any]]
REQUESTS: dict[str, Ask] = {
    "head": lambda http, url: http.head(url),
    "fetch": lambda http, url: http.fetch(url),
    "capture": lambda http, url: http.capture(url),
    "download": lambda http, url: http.download(url),
}
BODIES = {name: ask for name, ask in REQUESTS.items() if name != "head"}


def ask_with(
    ask: Ask, tmp_path: Path, answers: list[Exception | httpx.Response]
) -> tuple[Any, list[httpx.Request]]:
    """What ``ask`` gives or raises when the server answers with ``answers``, the last of
    them again and again, and the requests that it got."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        answer = answers[min(len(seen), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        # a response can be read once, and a repeated request gets one of its own
        return httpx.Response(answer.status_code, headers=answer.headers, stream=answer.stream)

    async def go() -> Any:
        transport = httpx.MockTransport(handler)
        async with HttpSession(
            user_agent="test", transport=transport, retries=2, backoff=0, temp_dir=tmp_path
        ) as http:
            try:
                return await ask(http, "https://portal.example.org/report?token=secret")
            except MaruvanError as exc:
                return exc

    return asyncio.run(go()), seen


def check_wants_certificate(error: Any) -> None:
    assert type(error) is AccessDenied and error.exit_code == ExitCode.NEEDS_ACCESS
    assert "requires a TLS client certificate" in str(error)
    assert "--host portal.example.org`" in str(error)
    assert "secret" not in str(error)  # FR-REC-02: messages reach events and logs


@pytest.mark.parametrize("name", REQUESTS)
def test_fr_auth_10_a_wanted_certificate_is_not_asked_about_again(
    tmp_path: Path, name: str
) -> None:
    error, seen = ask_with(REQUESTS[name], tmp_path, [ssl.SSLError(1, CERTIFICATE_REQUIRED)])
    check_wants_certificate(error)
    assert len(seen) == 1


@pytest.mark.parametrize("name", REQUESTS)
def test_fr_job_07_a_tls_failure_of_a_request_is_a_network_error(tmp_path: Path, name: str) -> None:
    alert = ssl.SSLError(1, INTERNAL_ERROR)
    error, seen = ask_with(REQUESTS[name], tmp_path, [alert])
    assert type(error) is ConnectionLost and error.exit_code == ExitCode.ERROR
    assert str(error).startswith("network error for https://portal.example.org/report")
    assert INTERNAL_ERROR in str(error)
    assert len(seen) == 3  # asked again like after every network error

    answer = httpx.Response(200, stream=httpx.ByteStream(b"" if name == "head" else b"report"))
    result, seen = ask_with(REQUESTS[name], tmp_path, [alert, answer])
    assert not isinstance(result, Exception) and len(seen) == 2


def test_fr_job_07_the_cause_of_a_tls_failure_is_kept(tmp_path: Path) -> None:
    ended = ssl.SSLError(1, "[SSL: UNEXPECTED_EOF_WHILE_READING] unexpected eof while reading")
    error, _ = ask_with(REQUESTS["fetch"], tmp_path, [ended])
    assert type(error) is ConnectionLost and connection_broke(error)

    expired = ssl.SSLCertVerificationError(1, "certificate verify failed")
    expired.verify_message = "certificate has expired"
    error, seen = ask_with(REQUESTS["fetch"], tmp_path, [expired])
    assert type(error) is ConnectionLost and untrusted_certificate(error)
    assert len(seen) == 1


def test_ac_11_a_download_goes_on_after_a_tls_failure_in_the_body(tmp_path: Path) -> None:
    broken = BreaksOff(b"first ", ssl.SSLError(1, INTERNAL_ERROR))
    headers = {"Accept-Ranges": "bytes", "ETag": '"v1"'}
    exchange, seen = ask_with(
        REQUESTS["download"],
        tmp_path,
        [
            httpx.Response(200, headers={**headers, "Content-Length": "10"}, stream=broken),
            httpx.Response(
                206,
                headers={**headers, "Content-Range": "bytes 6-9/10"},
                stream=httpx.ByteStream(b"last"),
            ),
        ],
    )
    assert not isinstance(exchange, Exception), exchange
    assert exchange.body_path.read_bytes() == b"first last"
    assert [request.headers.get("range") for request in seen] == [None, "bytes=6-"]
    assert INTERNAL_ERROR in exchange.parts[0]["error"]
    assert broken.closed


@pytest.mark.parametrize("name", BODIES)
def test_fr_auth_10_a_certificate_wanted_in_the_body_is_not_asked_about_again(
    tmp_path: Path, name: str
) -> None:
    broken = BreaksOff(b"first ", ssl.SSLError(1, CERTIFICATE_REQUIRED))
    error, seen = ask_with(BODIES[name], tmp_path, [httpx.Response(200, stream=broken)])
    check_wants_certificate(error)
    assert len(seen) == 1 and broken.closed
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("name", BODIES)
def test_fr_job_07_no_body_ends_with_a_bare_tls_error(tmp_path: Path, name: str) -> None:
    broken = BreaksOff(b"first ", ssl.SSLError(1, INTERNAL_ERROR))
    error, seen = ask_with(BODIES[name], tmp_path, [httpx.Response(200, stream=broken)])
    assert isinstance(error, MaruvanError) and error.exit_code == ExitCode.ERROR
    assert INTERNAL_ERROR in str(error)
    # asked again like after every network error; an attempt of a download that brought new
    # bytes does not count
    assert len(seen) == (4 if name == "download" else 3)
    assert broken.closed and not list(tmp_path.iterdir())
