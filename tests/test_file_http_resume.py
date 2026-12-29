"""AC-11: a file whose download breaks off is continued with HTTP Range.

The local server of ``http_server.py`` serves a few MB with ``Accept-Ranges``, ``ETag``
and ``Last-Modified`` and drops the connection where a test asks; the 2 GB of AC-11 are
the same code path with more bytes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import bagit
import pytest
from jsonschema import Draft202012Validator
from warcio.archiveiterator import ArchiveIterator

import maruvan_schemas
from http_server import (
    RANGE_BODY,
    RANGE_BODY_V2,
    RANGE_ETAGS,
    RANGE_MODIFIED,
    Handler,
    RangeRule,
    serve,
)
from maruvan_core.errors import MaruvanError
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import HttpSession
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import Storage

SHA256 = hashlib.sha256(RANGE_BODY).hexdigest()
SHA256_V2 = hashlib.sha256(RANGE_BODY_V2).hexdigest()
MB = 1_000_000


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def serve_file(name: str, **rule: Any) -> RangeRule:
    Handler.range_rules[name] = RangeRule(**rule)
    return Handler.range_rules[name]


def write_project(directory: Path, url: str, options: str = "") -> Path:
    path = directory / "big.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: big-file\ntitle: Big file\n'
        f"description: A large file.\ntarget:\n  url: {url}\n  type: file\n  scope: file\n"
        "strategy:\n  id: file.http\n" + (f"  options:\n{options}" if options else ""),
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


def captures(storage: Path) -> Path:
    return Storage(storage).project_dir("default", "big-file") / "captures"


def records(capture: Path) -> list[tuple[str, str, bytes, Any]]:
    """Type, target, content and WARC headers of every record, in file order."""
    found = []
    for warc in sorted((capture / "data" / "api").glob("*.warc.gz")):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                found.append(
                    (
                        record.rec_type,
                        record.rec_headers.get_header("WARC-Target-URI"),
                        record.content_stream().read(),
                        record.rec_headers,
                    )
                )
    return found


def fields(content: bytes) -> list[tuple[str, str]]:
    lines = content.decode("utf-8").splitlines()
    return [(key, value) for key, _, value in (line.partition(": ") for line in lines)]


def metadata(capture: Path) -> list[list[tuple[str, str]]]:
    return [fields(r[2]) for r in records(capture) if r[0] == "metadata"]


def summary(capture: Path) -> dict[str, list[str]]:
    """The metadata record of the joined file: the one with ``payload-parts``."""
    [found] = [m for m in metadata(capture) if any(k == "payload-parts" for k, _ in m)]
    result: dict[str, list[str]] = {}
    for key, value in found:
        result.setdefault(key, []).append(value)
    return result


def saved(capture: Path) -> bytes:
    return (capture / "data" / "files" / "data.bin").read_bytes()


@pytest.mark.parametrize(
    ("validators", "if_range"),
    [
        ({}, RANGE_ETAGS[0]),
        ({"etag": False}, RANGE_MODIFIED[0]),
        ({"weak_etag": True}, RANGE_MODIFIED[0]),  # a weak ETag cannot go into If-Range
    ],
    ids=["etag", "last-modified", "weak-etag"],
)
def test_ac_11_resume_within_run(
    tmp_path: Path, base_url: str, validators: dict[str, Any], if_range: str
) -> None:
    """Each response drops after 1 MB: the run joins the file from 206 parts, sha256 matches."""
    name = "within-" + ("-".join(sorted(validators)) or "default")
    rule = serve_file(name, drop_after=MB, **validators)
    project = write_project(
        tmp_path, f"{base_url}/range/{name}/data.bin", f"    expected_sha256: '{SHA256}'\n"
    )
    events: list[dict[str, Any]] = []
    result = run(project, tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert saved(result.capture_dir) == RANGE_BODY

    assert [s["status"] for s in rule.seen] == ["200", "206", "206", "206"]
    assert [s["range"] for s in rule.seen] == [
        None,
        f"bytes={MB}-",
        "bytes=2000000-",
        "bytes=3000000-",
    ]
    assert all(s["if_range"] == if_range for s in rule.seen[1:])

    # no response record pretends the file came in one 200: a request and a metadata
    # record for each part, and one record for the file (AC-11)
    types = [r[0] for r in records(result.capture_dir)]
    assert "response" not in types
    assert types.count("request") == 4
    parts = [
        dict(m) for m in metadata(result.capture_dir) if any(k == "transfer-offset" for k, _ in m)
    ]
    assert [p["transfer-offset"] for p in parts] == ["0", str(MB), "2000000", "3000000"]
    assert [p["response-status"] for p in parts] == ["200 OK"] + ["206 Partial Content"] * 3
    assert all("transfer-error" in p for p in parts[:3]) and "transfer-error" not in parts[3]
    info = summary(result.capture_dir)
    assert info["payload-sha256"] == [SHA256]
    assert info["payload-length"] == [str(len(RANGE_BODY))]
    assert info["payload-stored-at"] == ["data/files/data.bin"]
    assert info["payload-parts"] == ["4"]
    assert info["payload-part"][0].startswith(f"bytes 0-{MB - 1}; HTTP 200; record <urn:uuid:")
    assert info["payload-part"][-1].startswith(f"bytes 3000000-{len(RANGE_BODY) - 1}; HTTP 206")

    assert result.manifest["coverage"]["parts"] == 4
    assert result.manifest["coverage"]["payload_policy"] == "files-only"
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(result.manifest)
    bagit.Bag(str(result.capture_dir)).validate()
    assert sum(e["event"] == "wait" for e in events) == 3


@pytest.mark.parametrize(
    "rule",
    [
        {"ranges": False},
        {"etag": False, "last_modified": False},
        {"weak_etag": True, "last_modified": False},
    ],
    ids=["no-accept-ranges", "no-validators", "weak-etag-only"],
)
def test_ac_11_server_that_cannot_continue_starts_again(
    tmp_path: Path, base_url: str, rule: dict[str, Any]
) -> None:
    """Without Range support or a validator the file is fetched again from byte 0."""
    name = "again-" + "-".join(sorted(rule))
    served = serve_file(name, drop_after=MB, drops=1, **rule)
    project = write_project(tmp_path, f"{base_url}/range/{name}/data.bin")
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert [s["range"] for s in served.seen] == [None, None]
    assert saved(result.capture_dir) == RANGE_BODY
    # the complete second response is a genuine response record; the broken first one
    # is kept as a request and a metadata record
    found = records(result.capture_dir)
    [response] = [r for r in found if r[0] == "response"]
    assert response[2].endswith(RANGE_BODY[-1000:])
    [broken] = [
        dict(m) for m in metadata(result.capture_dir) if any(k == "transfer-error" for k, _ in m)
    ]
    assert broken["transfer-length"] == str(MB)
    assert "parts" not in result.manifest["coverage"]


@pytest.mark.parametrize(
    "honor_if_range", [True, False], ids=["200-to-if-range", "206-of-new-etag"]
)
def test_ac_11_changed_file_starts_again(
    tmp_path: Path, base_url: str, honor_if_range: bool
) -> None:
    """A file that changed between the parts is fetched again: never a mix of versions."""
    name = f"changed-{honor_if_range}"
    rule = serve_file(name, drop_after=MB, drops=1, changed_after=1, honor_if_range=honor_if_range)
    project = write_project(tmp_path, f"{base_url}/range/{name}/data.bin")
    events: list[dict[str, Any]] = []
    result = run(project, tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert saved(result.capture_dir) == RANGE_BODY_V2
    assert rule.seen[1]["range"] == f"bytes={MB}-" and rule.seen[1]["if_range"] == RANGE_ETAGS[0]
    if honor_if_range:
        assert [s["status"] for s in rule.seen] == ["200", "200"]
    else:  # the 206 has another ETag: it is not a part of the file
        assert [s["status"] for s in rule.seen] == ["200", "206", "200"]
        assert rule.seen[2]["range"] is None
    warnings = [e["message"] for e in events if e["event"] == "warning"]
    assert any("starting again from byte 0" in w for w in warnings), warnings
    assert hashlib.sha256(saved(result.capture_dir)).hexdigest() == SHA256_V2


def test_ac_11_retries_run_out_then_next_run_continues(tmp_path: Path, base_url: str) -> None:
    """The connection breaks at the same byte every time: the run stops with the part kept,
    and the same command continues it with Range (FR-JOB-06)."""
    rule = serve_file("stuck", drop_at=1_500_000)
    project = write_project(
        tmp_path, f"{base_url}/range/stuck/data.bin", f"    expected_sha256: '{SHA256}'\n"
    )
    storage = tmp_path / "storage"
    events: list[dict[str, Any]] = []
    first = run(project, storage, events, http_retries=2)
    assert first.exit_code == int(ExitCode.ERROR)
    assert "run the same command again to continue" in (first.message or "")
    assert "broke off at byte 1500000" in (first.message or "")
    [partial] = captures(storage).glob("*.partial")
    assert (partial / ".tmp" / "file.http" / "body.part").stat().st_size == 1_500_000
    logs = [e["message"] for e in events if e["event"] == "log"]
    assert any(m.startswith("partial capture kept:") for m in logs), logs
    # one full request and three that brought no bytes: retries count only those
    assert [s["status"] for s in rule.seen] == ["200", "206", "206", "206"]

    rule.drop_at = None
    rule.seen.clear()
    second = run(project, storage)
    assert second.exit_code == 0, second.message
    assert second.capture_dir and second.capture_dir.name == partial.name.removesuffix(".partial")
    assert rule.seen == [{"range": "bytes=1500000-", "if_range": RANGE_ETAGS[0], "status": "206"}]
    assert saved(second.capture_dir) == RANGE_BODY
    assert not (second.capture_dir / ".tmp").exists()
    # the first run's WARC file is kept as it was, the second run writes a new one
    assert len(list((second.capture_dir / "data" / "api").glob("*.warc.gz"))) == 2
    info = summary(second.capture_dir)
    assert info["payload-sha256"] == [SHA256]
    assert [p.split(";")[0] for p in info["payload-part"]] == [
        "bytes 0-1499999",
        f"bytes 1500000-{len(RANGE_BODY) - 1}",
    ]
    bagit.Bag(str(second.capture_dir)).validate()


def test_ac_11_unreachable_server_keeps_the_part(tmp_path: Path) -> None:
    """A run that cannot reach the server to continue keeps the part for the next run."""
    rule = serve_file("away", drop_at=1_000_000)
    storage = tmp_path / "storage"
    with serve_at(0) as port:
        project = write_project(tmp_path, f"http://127.0.0.1:{port}/range/away/data.bin")
        assert run(project, storage, http_retries=0).exit_code == int(ExitCode.ERROR)
    [partial] = captures(storage).glob("*.partial")

    result = run(project, storage, http_retries=0)  # nothing listens at the port now
    assert result.exit_code == int(ExitCode.ERROR), result.message
    assert "run the same command again to continue" in (result.message or "")
    assert (partial / ".tmp" / "file.http" / "body.part").stat().st_size == 1_000_000

    rule.drop_at = None
    rule.seen.clear()
    with serve_at(port):
        final = run(project, storage)
    assert final.exit_code == 0, final.message
    assert final.capture_dir and saved(final.capture_dir) == RANGE_BODY
    assert [s["range"] for s in rule.seen] == ["bytes=1000000-"]


@contextmanager
def serve_at(port: int) -> Iterator[int]:
    """The test server at a port of its own, which it leaves at the end: ``0`` takes a free one."""
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals (SIGKILL)")
def test_ac_11_kill_9_then_resume(tmp_path: Path, base_url: str) -> None:
    """`kill -9` in the middle of the body: the next run sends Range from the part size."""
    rule = serve_file("killed", delay=0.05)
    project = write_project(
        tmp_path, f"{base_url}/range/killed/data.bin", f"    expected_sha256: '{SHA256}'\n"
    )
    storage = tmp_path / "storage"
    process = subprocess.Popen(
        [sys.executable, "-m", "maruvan_cli", "run", str(project), "--storage", str(storage)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        parts = list(captures(storage).glob("*.partial/.tmp/file.http/body.part"))
        if parts and parts[0].stat().st_size > 300_000:
            break
        time.sleep(0.02)
    else:
        process.kill()
        pytest.fail("the download did not start in time")
    os.kill(process.pid, signal.SIGKILL)
    process.wait(timeout=20)
    [partial] = captures(storage).glob("*.partial")
    kept = (partial / ".tmp" / "file.http" / "body.part").stat().st_size
    assert 0 < kept < len(RANGE_BODY)

    rule.delay = 0.0
    rule.seen.clear()
    result = run(project, storage)
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert rule.seen == [{"range": f"bytes={kept}-", "if_range": RANGE_ETAGS[0], "status": "206"}]
    assert saved(result.capture_dir) == RANGE_BODY
    # the response the killed run was receiving is recorded by the next run
    parts = [
        dict(m) for m in metadata(result.capture_dir) if any(k == "transfer-offset" for k, _ in m)
    ]
    assert parts[0]["transfer-length"] == str(kept)
    assert parts[0]["transfer-error"].startswith("interrupted")
    assert result.manifest["coverage"]["parts"] == 2
    bagit.Bag(str(result.capture_dir)).validate()


def test_download_without_part_joins_and_cleans_up(tmp_path: Path, base_url: str) -> None:
    """``HttpSession.download`` continues a body in one call even without a part file;
    when it cannot, the temporary file is removed and a plain network error is raised."""

    async def fetch(name: str) -> Any:
        async with HttpSession(
            user_agent="test", backoff=0.0, retries=1, temp_dir=tmp_path
        ) as http:
            return await http.download(f"{base_url}/range/{name}/data.bin")

    serve_file("plain", drop_after=2 * MB)
    exchange = asyncio.run(fetch("plain"))
    assert exchange.sha256 == SHA256 and exchange.size == len(RANGE_BODY)
    assert [(p["offset"], p["status"]) for p in exchange.parts] == [(0, 200), (2 * MB, 206)]
    assert exchange.parts[0]["metadata"] is None  # no recorder: nothing recorded
    exchange.body_path.unlink()

    serve_file("dead", drop_at=MB)
    with pytest.raises(MaruvanError) as caught:
        asyncio.run(fetch("dead"))
    assert type(caught.value) is MaruvanError  # no part to keep: not ConnectionLost
    assert not list(tmp_path.glob("maruvan-*.body"))
    assert not json.dumps(Handler.range_rules["dead"].seen).count("416")


def test_ac_11_warc_only_falls_back_to_files(tmp_path: Path, base_url: str) -> None:
    """WARC cannot hold a joined file as one response: it goes to files/ with a warning."""
    serve_file("warc-only", drop_after=2 * MB)
    project = write_project(
        tmp_path, f"{base_url}/range/warc-only/data.bin", "    payload_policy: warc-only\n"
    )
    events: list[dict[str, Any]] = []
    result = run(project, tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert saved(result.capture_dir) == RANGE_BODY
    warnings = [e["message"] for e in events if e["event"] == "warning"]
    assert any("despite payload_policy: warc-only" in w for w in warnings), warnings
    assert result.manifest["coverage"]["payload_policy"] == "files-only"
    assert summary(result.capture_dir)["payload-sha256"] == [SHA256]
