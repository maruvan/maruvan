"""TLS client certificates as credentials (ADR-0021, FR-AUTH-10)."""

from __future__ import annotations

import gzip
import json
import os
import ssl
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import trustme
from cryptography.hazmat.primitives import serialization
from typer.testing import CliRunner

from maruvan_cli.app import app
from maruvan_core.credentials import CredentialStore
from maruvan_core.errors import ConflictError, UsageError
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
