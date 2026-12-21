"""Headers the project masks (FR-REC-05): in WARC and in every file of the package."""

from __future__ import annotations

import gzip
from collections.abc import Iterator
from pathlib import Path

import pytest
from warcio.archiveiterator import ArchiveIterator

from http_server import SESSION_HEADER_SECRET, UPLOAD_TOKEN_SECRET, serve
from maruvan_core.events import Emitter
from maruvan_core.project import Problem, parse_project_text, validate_project
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.warc import ALWAYS_MASKED, MASKED_HEADERS, headers_to_mask

SECRETS = (SESSION_HEADER_SECRET.encode(), UPLOAD_TOKEN_SECRET.encode(), b"supersecret")


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def project_text(url: str, network: str, version: str = "1.2", options: str = "") -> str:
    return (
        f'maruvan: "{version}"\n'
        "kind: project\n"
        "name: session-file\n"
        "title: A file behind a session header\n"
        "description: The server answers only with the session header.\n"
        f"target:\n  url: {url}\n  type: file\n  scope: file\n"
        "strategy:\n  id: file.http\n"
        + (f"  options:\n{options}" if options else "")
        + f"network:\n{network}"
    )


SESSION = (
    '  headers:\n    X-Session: "${MARUVAN_TEST_SESSION}"\n'
    "  mask_headers: [X-Session, x-upload-token]\n"
)


def problems(text: str) -> list[Problem]:
    return [p for p in validate_project(parse_project_text(text)) if p.severity == "error"]


def run(tmp_path: Path, text: str) -> RunResult:
    path = tmp_path / "project.yaml"
    path.write_text(text, encoding="utf-8")
    return run_project(
        RunRequest(path=path, storage_root=tmp_path / "storage", events=Emitter(None))
    )


def package_bytes(capture: Path) -> dict[str, bytes]:
    """Every file of the package, decompressed when it is gzip."""
    files = {}
    for path in sorted(p for p in capture.rglob("*") if p.is_file()):
        data = path.read_bytes()
        files[str(path.relative_to(capture))] = (
            gzip.decompress(data) if path.suffix == ".gz" else data
        )
    return files


def test_fr_rec_05_headers_to_mask_adds_the_project_list() -> None:
    added = headers_to_mask(
        mask_cookies="auto", credentials=False, urls=[], extra=["X-Session", "x-upload-token"]
    )
    assert added == ALWAYS_MASKED | {"x-session", "x-upload-token"}
    with_cookies = headers_to_mask(
        mask_cookies="always", credentials=False, urls=[], extra=["X-Session"]
    )
    assert with_cookies == MASKED_HEADERS | {"x-session"}


@pytest.mark.parametrize("options", ["", "    payload_policy: files-only\n"])
def test_fr_rec_05_masked_in_warc_and_the_package(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch, options: str
) -> None:
    monkeypatch.setenv("MARUVAN_TEST_SESSION", SESSION_HEADER_SECRET)
    result = run(tmp_path, project_text(f"{base_url}/session.bin", SESSION, options=options))
    assert result.exit_code == 0, result.message  # the server got the real header
    assert result.capture_dir and result.manifest

    masked = result.manifest["environment"]["masked_headers"]
    assert {"x-session", "x-upload-token"} <= set(masked)
    assert "set-cookie" in masked  # sending a secret header counts as a login (ADR-0016)

    records = []
    for warc in sorted((result.capture_dir / "data" / "api").glob("*.warc.gz")):
        with warc.open("rb") as fh:
            records += [
                (r.rec_type, r.http_headers.headers if r.http_headers else [])
                for r in ArchiveIterator(fh)
            ]
    request = next(headers for kind, headers in records if kind == "request")
    assert ("X-Session", "<masked>") in request
    for warc in (result.capture_dir / "data" / "api").glob("*.warc.gz"):
        text = gzip.decompress(warc.read_bytes())
        assert b"maruvan-request-headers: X-Session: <masked>" in text
        assert b"x-session" in text.split(b"maruvan-masked-headers:")[1].split(b"\r\n")[0]
    if options:  # files-only: the response headers live in a metadata record
        assert any(
            b"response-header-x-upload-token: <masked>" in gzip.decompress(w.read_bytes())
            for w in (result.capture_dir / "data" / "api").glob("*.warc.gz")
        )
    else:
        response = next(headers for kind, headers in records if kind == "response")
        assert ("X-Upload-Token", "<masked>") in response

    for name, data in package_bytes(result.capture_dir).items():
        for secret in SECRETS:
            assert secret not in data, (name, secret)
    copy = (result.capture_dir / "project.yaml").read_text(encoding="utf-8")
    assert "${MARUVAN_TEST_SESSION}" in copy


def test_fr_rec_05_needs_format_1_2(base_url: str) -> None:
    [problem] = problems(project_text(f"{base_url}/session.bin", SESSION, version="1.1"))
    assert problem.path == "network.mask_headers"
    assert problem.message == 'network.mask_headers needs format 1.2: write maruvan: "1.2"'
    assert problems(project_text(f"{base_url}/session.bin", SESSION)) == []


@pytest.mark.parametrize(
    ("value", "refused"),
    [
        ('"${MARUVAN_TEST_SESSION}"', False),
        ('"Bearer ${MARUVAN_TEST_SESSION}"', False),
        ("sessionheadersecret", True),  # the secret itself in the file
        ('"${MARUVAN_TEST_SESSION:-sessionheadersecret}"', True),  # a default is in the file
        ('"$${NOT_A_VARIABLE}"', True),
    ],
)
def test_fr_rec_05_a_masked_header_comes_from_the_environment(
    base_url: str, value: str, refused: bool
) -> None:
    network = f"  headers:\n    X-Session: {value}\n  mask_headers: [x-session]\n"
    found = problems(project_text(f"{base_url}/session.bin", network))
    if not refused:
        assert found == []
        return
    [problem] = found
    assert problem.path == "network.headers.X-Session"
    assert problem.line == 14
    assert "take it from the environment" in problem.message
    assert '"${X_SESSION}"' in problem.message


def test_fr_rec_05_header_names_are_checked(base_url: str) -> None:
    network = "  mask_headers: [X-Session, X-Session]\n"
    assert problems(project_text(f"{base_url}/session.bin", network))  # listed twice
    network = '  mask_headers: ["X Session"]\n'
    assert problems(project_text(f"{base_url}/session.bin", network))  # not a header name


def test_fr_rec_05_unmasked_without_the_list(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without mask_headers, an ordinary header is recorded as it is (FR-NET-10)."""
    monkeypatch.setenv("MARUVAN_TEST_SESSION", SESSION_HEADER_SECRET)
    network = '  headers:\n    X-Session: "${MARUVAN_TEST_SESSION}"\n'
    result = run(tmp_path, project_text(f"{base_url}/session.bin", network, version="1.0"))
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert "x-session" not in result.manifest["environment"]["masked_headers"]
    warc = next((result.capture_dir / "data" / "api").glob("*.warc.gz"))
    assert SESSION_HEADER_SECRET.encode() in gzip.decompress(warc.read_bytes())
