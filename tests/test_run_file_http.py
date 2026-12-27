from __future__ import annotations

import gzip
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import bagit
import pytest
from jsonschema import Draft202012Validator
from typer.testing import CliRunner
from warcio.archiveiterator import ArchiveIterator

import maruvan_schemas
from http_server import FILE_BODY, REPORT_NAME, serve
from maruvan_cli.app import app
from maruvan_core import __version__
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import Storage
from maruvan_core.warc import ALWAYS_MASKED, MASKED_HEADERS, headers_to_mask
from maruvan_strategies.file_http import safe_filename
from socks_server import serve_socks5


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def write_project(
    directory: Path, url: str, options: str = "", name: str = "report", extra: str = ""
) -> Path:
    path = directory / f"{name}.yaml"
    path.write_text(
        f'maruvan: "1.0"\n'
        f"kind: project  # one data export\n"
        f"name: {name}\n"
        f"title: Annual report\n"
        f"description: A PDF file published on the site.\n"
        f"target:\n  url: {url}\n  type: file\n  scope: file\n"
        f"strategy:\n  id: file.http\n" + (f"  options:\n{options}" if options else "") + extra,
        encoding="utf-8",
    )
    return path


def run(
    path: Path, storage: Path, events: list[dict[str, Any]] | None = None, **kwargs: Any
) -> RunResult:
    emitter = Emitter(events.append if events is not None else None)
    return run_project(
        RunRequest(path=path, storage_root=storage, events=emitter, http_backoff=0.0, **kwargs)
    )


def warc_records(capture: Path) -> list[Any]:
    records = []
    for warc in sorted((capture / "data" / "api").glob("*.warc.gz")):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                headers = record.http_headers.headers if record.http_headers else []
                records.append(
                    (
                        record.rec_type,
                        record.rec_headers.get_header("WARC-Target-URI"),
                        headers,
                        record.content_stream().read(),
                        record.rec_headers,
                    )
                )
    return records


def test_download_creates_valid_package(tmp_path: Path, base_url: str) -> None:
    events: list[dict[str, Any]] = []
    project = write_project(tmp_path, f"{base_url}/redirect")
    result = run(project, tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None and capture.is_dir()
    assert not list(capture.parent.glob("*.partial"))

    bagit.Bag(str(capture)).validate()

    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    assert manifest["status"] == "complete"
    roles = {a["path"]: a["role"] for a in manifest["artifacts"]}
    assert roles[f"data/files/{REPORT_NAME}"] == "file"
    assert (capture / "data" / "files" / REPORT_NAME).read_bytes() == FILE_BODY

    with gzip.open(
        capture / "data" / "normalized" / "entities.jsonl.gz", "rt", encoding="utf-8"
    ) as fh:
        [entity] = [json.loads(line) for line in fh]
    Draft202012Validator(maruvan_schemas.load("entity")).validate(entity)
    assert entity["created_at"] == "2024-05-01T10:00:00Z"
    assert entity["project_id"] == manifest["project"]["id"]

    records = warc_records(capture)
    types = [r[0] for r in records]
    assert types == ["warcinfo", "response", "request", "response", "request"]
    redirect, final = records[1], records[3]
    assert redirect[1].endswith("/redirect")
    assert final[3] == FILE_BODY
    # an anonymous capture records server cookies as they are (FR-REC-02, ADR-0016)
    assert ("Set-Cookie", "session=supersecret") in final[2]
    anonymous = ["authorization", "proxy-authorization", "x-api-key"]
    assert manifest["environment"]["masked_headers"] == anonymous
    assert b"maruvan-masked-headers: authorization, proxy-authorization, x-api-key" in records[0][3]
    assert final[4].get_header("WARC-Date")

    # milestones name the project folder and the capture folder before the work starts
    logs = [e["message"] for e in events if e["event"] == "log"]
    assert any(m.startswith("project report: ") for m in logs), logs
    assert any(m.startswith("capture cap_") and m.endswith(".partial") for m in logs), logs
    assert [e["state"] for e in events if e["event"] == "state"] == ["running"]
    assert events[-1]["event"] == "finished" and events[-1]["exit_code"] == 0
    validator = Draft202012Validator(maruvan_schemas.load("event"))
    for event in events:
        validator.validate(event)


def test_registration_assigns_id_and_keeps_comments(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, f"{base_url}/file.bin")
    storage = tmp_path / "storage"
    first = run(project, storage)
    second = run(project, storage)
    assert first.exit_code == second.exit_code == 0
    stored = Storage(storage).project_dir("default", "report") / "project.yaml"
    text = stored.read_text(encoding="utf-8")
    assert "kind: project  # one data export\nid: prj_" in text
    captures = sorted((stored.parent / "captures").iterdir())
    assert len(captures) == 2
    assert first.manifest and second.manifest
    assert first.manifest["project"]["id"] == second.manifest["project"]["id"]


def test_conflict_when_both_copies_changed(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, f"{base_url}/file.bin")
    storage = tmp_path / "storage"
    assert run(project, storage).exit_code == 0
    stored = Storage(storage).project_dir("default", "report") / "project.yaml"
    stored.write_text(
        stored.read_text(encoding="utf-8").replace("Annual report", "Edited in UI"),
        encoding="utf-8",
    )
    project.write_text(
        project.read_text(encoding="utf-8").replace("Annual report", "Edited in git"),
        encoding="utf-8",
    )
    assert run(project, storage).exit_code == 6
    assert run(project, storage, force=True).exit_code == 0


def test_dry_run_downloads_nothing(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, f"{base_url}/redirect")
    result = run(project, tmp_path / "storage", dry_run=True)
    assert result.exit_code == 0
    assert result.plan is not None
    assert result.plan["estimate"]["bytes"] == len(FILE_BODY)
    assert result.plan["filename"] == REPORT_NAME
    assert not (tmp_path / "storage").exists()


def test_fr_cli_04_dry_run_estimates_time_from_the_rate(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, f"{base_url}/redirect")
    plan = run(project, tmp_path / "storage", dry_run=True).plan
    assert plan is not None
    # three requests (redirect, final URL, file) at the default 2 per second
    assert plan["estimate"]["requests"] == 3
    assert plan["estimate"]["seconds"] == 2
    slow = write_project(
        tmp_path, f"{base_url}/redirect", name="slow", extra="network:\n  per_host_rps: 0.5\n"
    )
    plan = run(slow, tmp_path / "storage", dry_run=True).plan
    assert plan is not None and plan["estimate"]["seconds"] == 6


def test_fr_net_03_warnings_reach_the_plan_and_the_events(tmp_path: Path, base_url: str) -> None:
    extra = "network:\n  tls_verify: false\nexport:\n  - format: wacz\nschedule:\n  every: 7d\n"
    project = write_project(tmp_path, f"{base_url}/file.bin", extra=extra)
    plan = run(project, tmp_path / "storage", dry_run=True).plan
    assert plan is not None
    assert any("TLS certificate checks are off" in w for w in plan["warnings"])
    assert any(w.startswith("export is not applied") for w in plan["warnings"])
    assert not any("schedule" in w for w in plan["warnings"])  # it is (FR-SCH-01)

    events: list[dict[str, Any]] = []
    result = run(project, tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    warnings = [e["message"] for e in events if e["event"] == "warning"]
    assert any("TLS certificate checks are off" in w for w in warnings)
    assert any(w.startswith("export is not applied") for w in warnings)
    [said] = [e["message"] for e in events if e["event"] == "log" and "schedule" in e["message"]]
    assert said.startswith("schedule every 7d; `maruvan worker` and `maruvan serve` run it")
    assert result.manifest is not None
    assert result.manifest["environment"]["tls_verify"] is False


def test_fr_net_04_fr_sto_04_user_agent_and_options_in_warcinfo(
    tmp_path: Path, base_url: str
) -> None:
    project = write_project(tmp_path, f"{base_url}/file.bin", "    max_bytes: 10MB\n")
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0 and result.capture_dir, result.message
    records = warc_records(result.capture_dir)
    agent = f"Maruvan/{__version__} (+https://github.com/maruvan/maruvan)"
    request = next(r for r in records if r[0] == "request")
    assert ("User-Agent", agent) in request[2] or ("user-agent", agent) in request[2]
    info = records[0][3].decode("utf-8")
    assert f"http-header-user-agent: {agent}" in info
    [line] = [x for x in info.splitlines() if x.startswith("maruvan-strategy-options: ")]
    options = json.loads(line.removeprefix("maruvan-strategy-options: "))
    assert options["max_bytes"] == 10_000_000
    assert options["payload_policy"] == "auto"


def test_requests_ask_for_identity_encoding(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, f"{base_url}/file.bin")
    result = run(project, tmp_path / "storage")
    assert result.capture_dir
    requests = [r for r in warc_records(result.capture_dir) if r[0] == "request"]
    assert requests and all(
        ("Accept-Encoding", "identity") in r[2] or ("accept-encoding", "identity") in r[2]
        for r in requests
    )


@pytest.mark.parametrize(("path", "code"), [("/missing", 8), ("/denied", 7)])
def test_http_errors_map_to_exit_codes(tmp_path: Path, base_url: str, path: str, code: int) -> None:
    project = write_project(tmp_path, f"{base_url}{path}")
    result = run(project, tmp_path / "storage")
    assert result.exit_code == code
    captures = Storage(tmp_path / "storage").project_dir("default", "report") / "captures"
    assert not captures.exists() or not any(captures.iterdir())


def test_retry_after_503(tmp_path: Path, base_url: str) -> None:
    events: list[dict[str, Any]] = []
    project = write_project(tmp_path, f"{base_url}/flaky")
    assert run(project, tmp_path / "storage", events).exit_code == 0
    assert any(e["event"] == "wait" for e in events)


def test_fr_net_01_download_through_a_socks5_proxy(tmp_path: Path, base_url: str) -> None:
    with serve_socks5() as (proxy, targets):
        network = f"network:\n  proxy: {proxy}\n"
        project = write_project(tmp_path, f"{base_url}/file.bin", extra=network)
        result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    assert (result.capture_dir / "data" / "files" / REPORT_NAME).read_bytes() == FILE_BODY
    port = int(base_url.rsplit(":", 1)[1])
    assert ("127.0.0.1", port) in targets


def test_max_bytes(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, f"{base_url}/big.bin", "    max_bytes: 1MB\n")
    assert run(project, tmp_path / "storage").exit_code == 2


def test_files_only_policy_writes_metadata(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, f"{base_url}/file.bin", "    payload_policy: files-only\n")
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0 and result.capture_dir
    types = [r[0] for r in warc_records(result.capture_dir)]
    assert types == ["warcinfo", "metadata", "request"]
    assert (result.capture_dir / "data" / "files" / REPORT_NAME).exists()


@pytest.mark.parametrize(
    ("extra", "cookies"),
    [
        ("", ["session=supersecret; Path=/", "lang=ru; Path=/"]),
        ("credentials: [token:site]\n", ["<masked>", "<masked>"]),
    ],
    ids=["anonymous", "credentials"],
)
def test_fr_rec_02_files_only_metadata_keeps_repeated_headers(
    tmp_path: Path, base_url: str, extra: str, cookies: list[str]
) -> None:
    """Every ``Set-Cookie`` of a files-only file is in the metadata record, masked as needed."""
    project = write_project(
        tmp_path, f"{base_url}/cookies.bin", "    payload_policy: files-only\n", extra=extra
    )
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    metadata = next(r for r in warc_records(result.capture_dir) if r[0] == "metadata")
    lines = metadata[3].decode("utf-8").splitlines()
    assert [
        v for k, _, v in (line.partition(": ") for line in lines) if k.endswith("set-cookie")
    ] == (cookies)


def test_warc_only_policy_has_no_files(tmp_path: Path, base_url: str) -> None:
    project = write_project(
        tmp_path, f"{base_url}/plain/data.csv", "    payload_policy: warc-only\n"
    )
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0 and result.capture_dir
    assert not (result.capture_dir / "data" / "files").exists()
    bagit.Bag(str(result.capture_dir)).validate()


def test_checksum_mismatch_exit_5_keeps_capture(tmp_path: Path, base_url: str) -> None:
    project = write_project(
        tmp_path, f"{base_url}/plain/data.csv", "    expected_sha256: '" + "0" * 64 + "'\n"
    )
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 5
    assert result.capture_dir and (result.capture_dir / "data" / "files" / "data.csv").exists()


def test_secret_url_params_are_masked(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, f"{base_url}/plain/data.csv?token=hunter2&x=1")
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0 and result.capture_dir
    for warc in (result.capture_dir / "data" / "api").glob("*.warc.gz"):
        assert b"hunter2" not in gzip.decompress(warc.read_bytes())


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_storage_behind_symlink(tmp_path: Path, base_url: str) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    project = write_project(tmp_path, f"{base_url}/file.bin")
    result = run(project, link / "storage")
    assert result.exit_code == 0, result.message


def test_lock_prevents_parallel_runs(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, f"{base_url}/file.bin")
    storage = tmp_path / "storage"
    assert run(project, storage).exit_code == 0
    project_dir = Storage(storage).project_dir("default", "report")
    with Storage.lock(project_dir):
        assert run(project, storage).exit_code == 6


def test_cli_run_no_register(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, f"{base_url}/file.bin")
    out = tmp_path / "out"
    result = CliRunner().invoke(
        app, ["run", str(project), "--output", str(out), "--no-register", "--json"]
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["capture"].startswith(str(out))
    bagit.Bag(report["capture"]).validate()


def test_cli_no_register_requires_output(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, f"{base_url}/file.bin")
    result = CliRunner().invoke(app, ["run", str(project), "--no-register"])
    assert result.exit_code == 2


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("../../etc/passwd", "passwd"),
        ("CON.txt", "_CON.txt"),
        ('a<b>c:"d"|e?.pdf', "a_b_c__d__e_.pdf"),
        ("  .hidden. ", "hidden"),
        ("", "download"),
    ],
)
def test_safe_filename(raw: str, expected: str) -> None:
    assert safe_filename(raw) == expected


def test_safe_filename_limits_length() -> None:
    name = safe_filename("я" * 300 + ".pdf")
    assert len(name.encode("utf-8")) <= 200 and name.endswith(".pdf")


@pytest.mark.parametrize(
    ("extra", "query"),
    [
        ("network:\n  mask_cookies: always\n", ""),
        ("credentials: [token:site]\n", ""),
        ("", "?token=abc"),  # a link with a secret works as a login
    ],
)
def test_fr_rec_02_cookies_masked_with_credentials(
    tmp_path: Path, base_url: str, extra: str, query: str
) -> None:
    project = write_project(tmp_path, f"{base_url}/file.bin{query}", extra=extra)
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    final = [r for r in warc_records(result.capture_dir) if r[0] == "response"][-1]
    assert ("Set-Cookie", "<masked>") in final[2]
    assert "set-cookie" in result.manifest["environment"]["masked_headers"]
    for warc in (result.capture_dir / "data" / "api").glob("*.warc.gz"):
        assert b"supersecret" not in gzip.decompress(warc.read_bytes())


def test_fr_rec_02_headers_to_mask() -> None:
    anonymous = headers_to_mask(mask_cookies="auto", credentials=False, urls=["http://a/?x=1"])
    assert anonymous == ALWAYS_MASKED and "authorization" in anonymous
    assert headers_to_mask(mask_cookies="always", credentials=False, urls=[]) == MASKED_HEADERS
    assert headers_to_mask(mask_cookies="auto", credentials=True, urls=[]) == MASKED_HEADERS
    secret_url = ["http://a/?API_KEY=1"]
    assert headers_to_mask(mask_cookies="auto", credentials=False, urls=secret_url) == (
        MASKED_HEADERS
    )
