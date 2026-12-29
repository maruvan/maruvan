"""Sites whose certificate fails the check: expired, self-signed, of an unknown CA.

Detection names the problem and how to go on (FR-DET-08). With ``--no-tls-verify`` it goes
on without the check, only for the sites that fail it; the drafted project turns the check
off, and the run saves the site with ``tls_verify: false`` in the manifest (FR-NET-03).
A connection that breaks off in the handshake says nothing about the certificate: detection
asks again, then says so and never offers to go on without the check (FR-DET-08).
Every server here is local: certificates come from ``trustme``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import ssl
from collections.abc import Iterator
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
from maruvan_core.http import HttpSession, certificate_problem, connection_broke
from maruvan_core.runner import RunRequest, run_project
from tls_server import Drop, https_server, https_site

runner = CliRunner()
ALWAYS = 1_000_000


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
            "--policy",
            "recommended",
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
            policy="recommended",
            http_backoff=0.0,
            http_retries=0,
        )
    )
    assert result.exit_code == 0, result.message
    assert result.manifest is not None
    assert result.manifest["strategy"]["id"] == "web.site.http"
    assert result.manifest["environment"]["tls_verify"] is False


@pytest.mark.parametrize("how", ["eof", "reset"])
def test_fr_det_08_a_dropped_handshake_is_not_a_certificate_problem(
    ca: trustme.CA, how: Drop
) -> None:
    unverified = HttpSession(user_agent="test", transport=httpx.MockTransport(never))
    with https_server(ca.issue_cert("127.0.0.1"), drops=ALWAYS, how=how) as site:
        result = detect_sync(f"{site.url}/", tls_verify=False, unverified_http=unverified)
        assert site.connections == 2  # the session of detection asked once more
    check_schema(result)
    assert result["availability"] == "unreachable" and result["connection_lost"] is True
    assert "tls_problem" not in result and "tls_verify" not in result
    assert result["candidates"] == []


@pytest.mark.parametrize("how", ["eof", "reset"])
def test_fr_det_08_a_handshake_dropped_once_is_asked_again(
    ca: trustme.CA, ca_file: str, how: Drop
) -> None:
    with https_server(ca.issue_cert("127.0.0.1"), drops=1, how=how) as site:
        result = detect_sync(f"{site.url}/", network={"ca_bundle": ca_file})
    check_schema(result)
    assert result["availability"] == "available" and "connection_lost" not in result
    assert result["candidates"][0]["title"] == "Old ministry"


def test_fr_det_08_a_certificate_that_fails_after_a_drop_is_named(ca: trustme.CA) -> None:
    """The reset came first, but the answer to the second request is what counts."""
    with https_server(ca.issue_cert("127.0.0.1"), drops=1, how="reset") as site:
        result = detect_sync(f"{site.url}/")
    assert result["availability"] == "tls_error" and result["tls_problem"]
    assert "connection_lost" not in result


def tls_failure(message: str, cause: BaseException) -> dict[str, object]:
    """Detection of a site whose connection fails with ``message`` because of ``cause``."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(message, request=request) from cause

    session = HttpSession(
        user_agent="test", transport=httpx.MockTransport(handler), retries=1, backoff=0
    )
    return detect_sync("https://ssl.example/certificate", http=session)


def test_fr_det_08_other_failures_of_the_connection() -> None:
    old = ssl.SSLError(1, "[SSL: TLSV1_ALERT_PROTOCOL_VERSION] tlsv1 alert protocol version")
    result = tls_failure(str(old), old)
    check_schema(result)
    assert result["availability"] == "tls_error"  # only old versions of TLS: again the same
    assert "tls_problem" not in result and "connection_lost" not in result

    # the address has "ssl" and "certificate" in it, which says nothing about TLS
    result = tls_failure("no such name", OSError("nodename nor servname provided"))
    assert result["availability"] == "unreachable" and "connection_lost" not in result

    # a handshake that waits for the other side has this in the chain of its time-out
    silent = TimeoutError()
    silent.__context__ = ssl.SSLWantReadError(2, "The operation did not complete (read)")
    result = tls_failure("", silent)
    assert result["availability"] == "unreachable" and "connection_lost" not in result


@pytest.mark.parametrize(
    ("cause", "broke"),
    [
        (ConnectionResetError(54, "Connection reset by peer"), True),
        (BrokenPipeError(32, "Broken pipe"), True),
        (ssl.SSLEOFError(8, "EOF occurred in violation of protocol"), True),
        (ssl.SSLError(1, "[SSL: UNEXPECTED_EOF_WHILE_READING] unexpected eof"), True),
        (ExceptionGroup("all failed", [ConnectionResetError(54, "reset")]), True),
        (ConnectionRefusedError(61, "Connection refused"), False),
        (ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER] wrong version number"), False),
        (expired_error(), False),
    ],
)
def test_fr_det_08_what_counts_as_a_broken_connection(cause: Exception, broke: bool) -> None:
    error = httpx.ConnectError("")
    error.__cause__ = cause
    assert connection_broke(error) is broke


def test_fr_det_08_cli_says_try_again_when_the_connection_broke(
    ca: trustme.CA, tmp_path: Path
) -> None:
    out = tmp_path / "project.yaml"
    with https_server(ca.issue_cert("127.0.0.1"), drops=ALWAYS, how="reset") as site:
        shown = runner.invoke(app, ["detect", f"{site.url}/"])
        refused = runner.invoke(app, ["project", "new", f"{site.url}/", "-o", str(out)])
    assert shown.exit_code == 0, shown.output
    assert "[unreachable]" in shown.stdout and "the connection broke off" in shown.stdout
    assert refused.exit_code == ExitCode.USAGE and not out.exists()
    assert "the connection to the site broke off" in refused.output
    for output in (shown.output, refused.output):
        assert "try again" in output
        assert "tls-verify" not in output and "certificate" not in output
