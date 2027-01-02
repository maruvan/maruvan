"""FR-REC-02, FR-AUTH-04: URL secrets stay out of every file of the package, tag files included."""

from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import Iterator
from pathlib import Path

import bagit
import pytest

from http_server import serve
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.warc import mask_url, mask_urls, mask_urls_in_text, mask_written_url

SECRET = "SECRET4242"


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def write_project(tmp_path: Path, url: str, description: str, options: str = "") -> Path:
    path = tmp_path / "report.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: report\ntitle: Annual report\n'
        f"description: {description}\n"
        f"target:\n  url: {url}\n  type: file\n  scope: file\n"
        "strategy:\n  id: file.http\n" + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def run(path: Path, tmp_path: Path, env: dict[str, str] | None = None) -> RunResult:
    request = RunRequest(path=path, storage_root=tmp_path / "storage", http_backoff=0.0)
    if env is not None:
        request.env = env
    return run_project(request)


def assert_nowhere(capture: Path, secret: str) -> int:
    """The secret is in no file of the package: tag files, WARC, entities."""
    checked = 0
    for path in capture.rglob("*"):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        content = gzip.decompress(raw) if path.name.endswith(".gz") else raw  # all members
        assert secret.encode() not in content, path
        checked += 1
    return checked


def test_literal_token_in_the_project_file(tmp_path: Path, base_url: str) -> None:
    url = f"{base_url}/redirect?token={SECRET}"
    options = "    payload_policy: files-only\n"
    result = run(write_project(tmp_path, url, f"Copy of {url}", options), tmp_path)
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None
    assert assert_nowhere(capture, SECRET) >= 10
    bagit.Bag(str(capture)).validate()

    shown = f"{base_url}/redirect?token=<masked>"
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    assert manifest["project"]["input_url"] == shown
    assert manifest["project"]["canonical_url"] == shown
    assert manifest["coverage"]["redirects"] == [shown]
    copy = (capture / "project.yaml").read_text(encoding="utf-8")
    assert f"url: {shown}\n" in copy and f"Copy of {shown}" in copy
    # FR-PRJ-08: the hash describes the copy in the package
    saved = (capture / "project.yaml").read_bytes()
    assert manifest["project"]["file_sha256"] == hashlib.sha256(saved).hexdigest()
    assert f"Source: {shown}" in (capture / "README.txt").read_text(encoding="utf-8")
    # the project in the storage keeps the link: the next run needs the token
    stored = next((tmp_path / "storage").rglob("projects/report/project.yaml"))
    assert SECRET in stored.read_text(encoding="utf-8")


def test_token_from_the_environment(tmp_path: Path, base_url: str) -> None:
    url = f"{base_url}/file.bin?token=${{MARUVAN_TEST_TOKEN}}"
    path = write_project(tmp_path, url, "A file behind a token.")
    result = run(path, tmp_path, env={"MARUVAN_TEST_TOKEN": SECRET})
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None
    assert_nowhere(capture, SECRET)
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    # the resolved URL is masked; the reference to the variable is not a secret and stays
    assert manifest["project"]["canonical_url"] == f"{base_url}/file.bin?token=<masked>"
    assert manifest["project"]["input_url"] == url
    assert "token=${MARUVAN_TEST_TOKEN}" in (capture / "project.yaml").read_text(encoding="utf-8")


def test_mask_url_password_and_placeholders() -> None:
    assert (
        mask_url("http://user:pa55@proxy.example:3128") == "http://user:<masked>@proxy.example:3128"
    )
    assert mask_url("http://user@host/") == "http://user@host/"
    assert mask_url("https://x.org/?token=${TOKEN}&a=1") == "https://x.org/?token=${TOKEN}&a=1"
    assert mask_url("https://x.org/?token=${TOKEN:-abc}") == "https://x.org/?token=<masked>"


def test_what_only_looks_like_an_address_is_masked_too() -> None:
    rule = r"^https?://(?:example\.org)[/?#]"  # from the log of a crawler
    assert mask_written_url(rule) == rule
    with pytest.raises(ValueError):
        mask_url("http://u:pa55@[x/?a=1&token=abc")
    assert mask_written_url("http://u:pa55@[x/?a=1&token=abc") == (
        "http://u:<masked>@[x/?a=1&token=<masked>"
    )
    assert mask_written_url("http://[x/?Token=${T}&key=1#a") == (
        "http://[x/?Token=${T}&key=<masked>#a"
    )
    assert mask_urls_in_text("see http://a\u2100b.org/?key=1") == (
        "see http://a\u2100b.org/?key=<masked>"
    )


def test_mask_urls_in_yaml_and_json() -> None:
    text = (
        "target:\n  url: https://x.org/a?key=1&page=2\n"
        "options:\n  seeds: [https://x.org/b?token=2, https://x.org/c]\n"
        '  proxy: "socks5://u:p@10.0.0.1:1080"\n'
        "description: see https://x.org/d?apikey=3, it is public\n"
    )
    assert mask_urls_in_text(text) == (
        "target:\n  url: https://x.org/a?key=<masked>&page=2\n"
        "options:\n  seeds: [https://x.org/b?token=<masked>, https://x.org/c]\n"
        '  proxy: "socks5://u:<masked>@10.0.0.1:1080"\n'
        "description: see https://x.org/d?apikey=<masked>, it is public\n"
    )
    value = {"a": ["urn:maruvan:dom:https://x.org/?token=4", 5], "b": "plain?token=6"}
    assert mask_urls(value) == {
        "a": ["urn:maruvan:dom:https://x.org/?token=<masked>", 5],
        "b": "plain?token=6",  # not a URL
    }
