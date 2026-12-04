"""Sites whose certificate fails the check: expired, self-signed, of an unknown CA.

Detection names the problem and how to go on (FR-DET-08). With ``--no-tls-verify`` it goes
on without the check, only for the sites that fail it; the drafted project turns the check
off, and the run saves the site with ``tls_verify: false`` in the manifest (FR-NET-03).
Every server here is local: certificates come from ``trustme``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import trustme
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

import maruvan_schemas
from http_server import serve
from maruvan_cli.app import app
from maruvan_core.detect import detect_sync
from maruvan_core.errors import Unreachable
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import HttpSession, certificate_problem
from maruvan_core.runner import RunRequest, run_project

runner = CliRunner()
PAGES = {
    "/": b"<html><head><title>Old ministry</title></head>"
    b"<body><a href='/about.html'>About</a></body></html>",
    "/about.html": b"<html><head><title>About</title></head><body>About us</body></html>",
}


class SiteHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = PAGES.get(self.path.split("?")[0])
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def https_site(cert: trustme.LeafCert) -> Iterator[str]:
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    cert.configure_cert(context)
    server = ThreadingHTTPServer(("127.0.0.1", 0), SiteHandler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"https://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def ca() -> trustme.CA:
    return trustme.CA()


@pytest.fixture(scope="module")
def ca_file(ca: trustme.CA, tmp_path_factory: pytest.TempPathFactory) -> str:
    path = tmp_path_factory.mktemp("ca") / "ca.pem"
    ca.cert_pem.write_to_path(str(path))
    return str(path)


@pytest.fixture(scope="module")
def expired_site(ca: trustme.CA) -> Iterator[str]:
    """A site whose certificate expired yesterday; its CA is in ``ca_file``."""
    now = dt.datetime.now(dt.UTC)
    cert = ca.issue_cert(
        "127.0.0.1", not_before=now - dt.timedelta(days=365), not_after=now - dt.timedelta(days=1)
    )
    with https_site(cert) as url:
        yield url


@pytest.fixture(scope="module")
def valid_site(ca: trustme.CA) -> Iterator[str]:
    """A site with a valid certificate; its CA is in ``ca_file``."""
    with https_site(ca.issue_cert("127.0.0.1")) as url:
        yield url


@pytest.fixture(scope="module")
def untrusted_site(ca: trustme.CA) -> Iterator[str]:
    """A site with a certificate of a CA that the system does not trust."""
    with https_site(ca.issue_cert("127.0.0.1")) as url:
        yield url


def check_schema(result: dict[str, object]) -> None:
    Draft202012Validator(maruvan_schemas.load("detection")).validate(result)


def never(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"the check was skipped for {request.url}")


def expired_error() -> ssl.SSLCertVerificationError:
    error = ssl.SSLCertVerificationError(
        1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: certificate has expired"
    )
    error.verify_code = 10
    error.verify_message = "certificate has expired"
    return error


def test_fr_det_08_detection_names_the_certificate_problem(expired_site: str, ca_file: str) -> None:
    session = HttpSession(user_agent="test", verify=ca_file, retries=0)
    result = detect_sync(f"{expired_site}/", http=session)
    check_schema(result)
    assert result["availability"] == "tls_error"
    assert result["tls_problem"] == "certificate has expired"
    assert "tls_verify" not in result
    assert result["candidates"] == []


def test_fr_net_03_detection_goes_on_without_the_check_when_asked(
    expired_site: str, ca_file: str
) -> None:
    session = HttpSession(user_agent="test", verify=ca_file, retries=0)
    result = detect_sync(f"{expired_site}/", http=session, tls_verify=False)
    check_schema(result)
    assert result["availability"] == "available"
    assert result["tls_problem"] == "certificate has expired"
    assert result["tls_verify"] is False
    assert [(c["resource_type"], c["title"]) for c in result["candidates"]] == [
        ("website", "Old ministry")
    ]


def test_fr_net_03_a_valid_certificate_is_still_checked(valid_site: str, ca_file: str) -> None:
    session = HttpSession(user_agent="test", verify=ca_file, retries=0)
    unverified = HttpSession(user_agent="test", transport=httpx.MockTransport(never))
    result = detect_sync(
        f"{valid_site}/", http=session, tls_verify=False, unverified_http=unverified
    )
    assert result["availability"] == "available"
    assert "tls_verify" not in result and "tls_problem" not in result
    assert result["candidates"]


def test_fr_net_03_certificate_errors_are_not_retried() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        raise httpx.ConnectError("certificate verify failed", request=request) from (
            expired_error()
        )

    session = HttpSession(
        user_agent="test", transport=httpx.MockTransport(handler), retries=3, backoff=0
    )

    async def fetch() -> None:
        try:
            await session.fetch("https://expired.example/")
        finally:
            await session.aclose()

    with pytest.raises(Unreachable) as caught:
        asyncio.run(fetch())
    assert len(calls) == 1
    message = str(caught.value)
    assert "certificate has expired" in message
    assert "network.tls_verify: false" in message and "network.ca_bundle" in message
    assert certificate_problem(caught.value) == "certificate has expired"


def test_fr_det_08_cli_detect_suggests_the_flag(untrusted_site: str) -> None:
    result = runner.invoke(app, ["detect", f"{untrusted_site}/"])
    assert result.exit_code == 0, result.output
    assert "[tls_error]" in result.stdout
    assert "--no-tls-verify" in result.stdout

    result = runner.invoke(app, ["detect", f"{untrusted_site}/", "--no-tls-verify", "--json"])
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["tls_verify"] is False and document["tls_problem"]
    assert document["candidates"][0]["resource_type"] == "website"
    human = runner.invoke(app, ["detect", f"{untrusted_site}/", "--no-tls-verify"])
    assert "the certificate failed the check" in human.stdout


def test_fr_net_03_project_new_and_run_without_the_check(
    tmp_path: Path, untrusted_site: str
) -> None:
    out = tmp_path / "project.yaml"
    refused = runner.invoke(app, ["project", "new", f"{untrusted_site}/", "-o", str(out)])
    assert refused.exit_code == ExitCode.USAGE
    assert "--no-tls-verify" in refused.output
    assert not out.exists()

    made = runner.invoke(
        app,
        [
            "project",
            "new",
            f"{untrusted_site}/",
            "--no-tls-verify",
            "--name",
            "old",
            "-o",
            str(out),
        ],
    )
    assert made.exit_code == 0, made.output
    assert "TLS certificate checks are off" in made.stderr
    text = out.read_text(encoding="utf-8")
    assert "network:\n  tls_verify: false\n" in text
    assert "failed the check" in text

    result = run_project(
        RunRequest(
            path=out,
            storage_root=tmp_path / "storage",
            events=Emitter(None),
            http_backoff=0.0,
            http_retries=0,
        )
    )
    assert result.exit_code == 0, result.message
    assert result.manifest is not None
    assert result.manifest["environment"]["tls_verify"] is False
    assert result.manifest["stats"]["pages"] >= 1


def test_fr_net_03_a_list_turns_the_check_off_only_where_it_fails(
    tmp_path: Path, untrusted_site: str
) -> None:
    with serve() as plain:
        links = tmp_path / "links.txt"
        links.write_text(f"{untrusted_site}/\n{plain}/file.bin\n", encoding="utf-8")
        result = runner.invoke(
            app,
            [
                "project",
                "new",
                "--from-file",
                str(links),
                "--policy",
                "recommended",
                "--no-tls-verify",
                "-o",
                str(tmp_path / "projects"),
                "--json",
            ],
        )
    assert result.exit_code == 0, result.output
    created = {item["input"]: Path(item["path"]) for item in json.loads(result.stdout)["created"]}
    assert "tls_verify: false" in created[f"{untrusted_site}/"].read_text(encoding="utf-8")
    assert "network" not in created[f"{plain}/file.bin"].read_text(encoding="utf-8")


def test_fr_str_03_run_detects_with_the_check_off_in_the_project(
    tmp_path: Path, untrusted_site: str
) -> None:
    """A project without a strategy is detected with its own ``network.tls_verify``."""
    path = tmp_path / "auto.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: auto\ntitle: Auto\ndescription: Old site\n'
        f"target:\n  url: {untrusted_site}/\n"
        "network:\n  tls_verify: false\n  per_host_rps: 1000\n",
        encoding="utf-8",
    )
    result = run_project(
        RunRequest(
            path=path,
            storage_root=tmp_path / "storage",
            events=Emitter(None),
            http_backoff=0.0,
            http_retries=0,
        )
    )
    assert result.exit_code == 0, result.message
    assert result.manifest is not None
    assert result.manifest["strategy"]["id"] == "web.site.http"
    assert result.manifest["environment"]["tls_verify"] is False
