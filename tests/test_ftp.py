"""FTP in file.http and in the crawl (FR-NET-15)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from warcio.archiveiterator import ArchiveIterator

from ftp_server import FILES, serve_ftp
from maruvan_core.detect import detect_sync
from maruvan_core.runner import RunRequest, RunResult, run_project


@pytest.fixture(scope="module")
def ftp_url() -> Iterator[str]:
    with serve_ftp() as url:
        yield url


def project(tmp_path: Path, url: str, strategy: str, options: str = "") -> Path:
    path = tmp_path / "ftp.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: ftp-test\ntitle: FTP test\n'
        f"description: FTP.\ntarget:\n  url: {url}\n"
        "network:\n  per_host_rps: 1000\n"
        f"strategy:\n  id: {strategy}\n" + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def run(path: Path, tmp_path: Path) -> RunResult:
    return run_project(RunRequest(path=path, storage_root=tmp_path / "storage", http_backoff=0))


def records(directory: Path) -> list[Any]:
    found = []
    for warc in sorted(directory.glob("*.warc.gz")):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                found.append((record.rec_type, record.rec_headers, record.content_stream().read()))
    return found


def test_fr_net_15_file_http_over_ftp(tmp_path: Path, ftp_url: str) -> None:
    result = run(project(tmp_path, f"{ftp_url}/pub/readme.txt", "file.http"), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert (result.capture_dir / "data/files/readme.txt").read_bytes() == b"hello ftp\n"
    found = records(result.capture_dir / "data/api")
    resource = next(r for r in found if r[0] == "resource")
    assert resource[1].get_header("WARC-Target-URI") == f"{ftp_url}/pub/readme.txt"
    assert resource[1].get_header("WARC-IP-Address") == "127.0.0.1"
    assert resource[2] == b"hello ftp\n"
    metadata = next(r for r in found if r[0] == "metadata")
    assert b"RETR /pub/readme.txt" in metadata[2] and b"PASS <masked>" in metadata[2]
    manifest = json.loads((result.capture_dir / "maruvan.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "complete"


def test_fr_net_15_file_http_refuses_directories_and_passwords(
    tmp_path: Path, ftp_url: str
) -> None:
    assert run(project(tmp_path, f"{ftp_url}/pub/", "file.http"), tmp_path).exit_code == 2
    secret = ftp_url.replace("ftp://", "ftp://user:hunter2@") + "/pub/readme.txt"
    refused = run(project(tmp_path, secret, "file.http"), tmp_path)
    assert refused.exit_code == 2 and refused.message and "hunter2" not in refused.message


def test_fr_net_15_crawl_ftp_tree(tmp_path: Path, ftp_url: str) -> None:
    result = run(project(tmp_path, f"{ftp_url}/pub/", "web.site.http"), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    lines = (result.capture_dir / "data/web/indexes/index.cdxj").read_text(encoding="utf-8")
    seen = {json.loads(line.split(" ", 2)[2])["url"] for line in lines.splitlines()}
    expected = {
        f"{ftp_url}/pub/",
        f"{ftp_url}/pub/readme.txt",
        f"{ftp_url}/pub/data/",
        f"{ftp_url}/pub/data/report.csv",
        f"{ftp_url}/pub/{quote('Отчёт.txt')}",
    }
    assert expected <= seen
    assert f"{ftp_url}/other/x.txt" not in seen  # an FTP directory is mirrored below itself
    contents = {
        r[1].get_header("WARC-Target-URI"): r[2]
        for r in records(result.capture_dir / "data/web/archive")
        if r[0] == "resource"
    }
    assert contents[f"{ftp_url}/pub/data/report.csv"] == FILES["/pub/data/report.csv"]


def test_fr_net_15_list_when_mlsd_is_missing(tmp_path: Path, ftp_url: str) -> None:
    result = run(project(tmp_path, f"{ftp_url}/listonly/", "web.site.http"), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    lines = (result.capture_dir / "data/web/indexes/index.cdxj").read_text(encoding="utf-8")
    seen = {json.loads(line.split(" ", 2)[2])["url"] for line in lines.splitlines()}
    assert {f"{ftp_url}/listonly/old.txt", f"{ftp_url}/listonly/sub/deep.txt"} <= seen


def test_fr_net_15_detection() -> None:
    directory = detect_sync("ftp://ftp.example.org/pub/")
    assert directory["candidates"][0]["resource_type"] == "website"
    assert directory["candidates"][0]["scope"] == "site"
    file = detect_sync("ftp://ftp.example.org:21/pub/a.zip")
    assert file["normalized_url"] == "ftp://ftp.example.org/pub/a.zip"
    assert file["candidates"][0]["resource_type"] == "file"


def test_fr_net_15_list_parsing_and_masked_passwords() -> None:
    from maruvan_core.ftp import _parse_list
    from maruvan_core.warc import mask_url

    lines = [
        "drwxr-xr-x 2 ftp ftp 4096 Jan 01 2020 docs",
        "-rw-r--r-- 1 ftp ftp 10 Jan 01 2020 read me.txt",
        "lrwxrwxrwx 1 ftp ftp 7 Jan 01 2020 latest -> v2",
        "total 12",
    ]
    assert _parse_list(lines) == [("docs", True), ("read me.txt", False), ("latest", False)]
    assert mask_url("ftp://user:hunter2@host/a?token=x") == (
        "ftp://user:<masked>@host/a?token=<masked>"
    )


def test_fr_crw_17_available_memory() -> None:
    from maruvan_core.system import available_memory

    free = available_memory()
    assert free is None or free > 0


def test_fr_net_15_password_placeholder_is_not_refused_as_a_secret(
    tmp_path: Path, ftp_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FTP_PASS", "hunter2")
    url = ftp_url.replace("ftp://", "ftp://user:${FTP_PASS}@") + "/pub/readme.txt"
    result = run(project(tmp_path, url, "file.http"), tmp_path)
    # the project file holds no secret; the FTP client then refuses password logins
    assert result.exit_code == 2 and result.message
    assert "not supported" in result.message and "hunter2" not in result.message
