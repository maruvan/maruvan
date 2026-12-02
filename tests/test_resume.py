from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import bagit
import pytest
from warcio.archiveiterator import ArchiveIterator

from http_server import serve
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.storage import Storage
from maruvan_core.warc import WarcRecorder, repair_warc

pytestmark_signals = pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX signals (SIGKILL, SIGTERM handling)"
)

SLOW = "network:\n  per_host_rps: 12\n  per_host_connections: 1\n"
OPTIONS = "    max_query_variants: 2\n    concurrency: 1\n"


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def write_project(tmp_path: Path, url: str, options: str = OPTIONS) -> Path:
    path = tmp_path / "site.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: resumable\ntitle: Resumable\n'
        f"description: Resume test.\ntarget:\n  url: {url}/site/\n{SLOW}"
        f"strategy:\n  id: web.site.http\n  options:\n{options}",
        encoding="utf-8",
    )
    return path


def captures(storage: Path) -> Path:
    return Storage(storage).project_dir("default", "resumable") / "captures"


def start_and_stop(
    project: Path, storage: Path, sig: int, preexec_fn: Callable[[], object] | None = None
) -> subprocess.CompletedProcess[str] | int:
    """Start `maruvan run` in a subprocess and stop it once it has written some WARC data."""
    process = subprocess.Popen(
        [sys.executable, "-m", "maruvan_cli", "run", str(project), "--storage", str(storage)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        preexec_fn=preexec_fn,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        warcs = list(captures(storage).glob("*.partial/data/web/archive/*.warc.gz"))
        if warcs and warcs[0].stat().st_size > 3000:
            break
        time.sleep(0.05)
    else:
        process.kill()
        pytest.fail("the crawl did not start in time")
    os.kill(process.pid, sig)
    return process.wait(timeout=20)


def crawled_paths(capture: Path) -> set[str]:
    lines = (capture / "data/web/indexes/index.cdxj").read_text(encoding="utf-8").splitlines()
    return {json.loads(line.split(" ", 2)[2])["url"].split("/", 3)[3] for line in lines}


@pytestmark_signals
def test_kill_9_then_resume(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    storage = tmp_path / "storage"
    start_and_stop(project, storage, signal.SIGKILL)
    partials = list(captures(storage).glob("*.partial"))
    assert len(partials) == 1

    result = run_project(RunRequest(path=project, storage_root=storage, http_backoff=0))
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.capture_dir.name == partials[0].name.removesuffix(
        ".partial"
    )
    assert not list(captures(storage).glob("*.partial"))
    bagit.Bag(str(result.capture_dir)).validate()
    paths = crawled_paths(result.capture_dir)
    for page in ["site/", "site/page1", "site/page5", "site/from-sitemap", "site/style.css"]:
        assert page in paths
    warcs = sorted((result.capture_dir / "data/web/archive").glob("*.warc.gz"))
    assert len(warcs) >= 2  # the resumed run writes a new file, the old one is repaired
    for warc in warcs:
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                record.content_stream().read()


@pytestmark_signals
def test_sigterm_keeps_state(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    storage = tmp_path / "storage"
    code = start_and_stop(project, storage, signal.SIGTERM)
    assert code == 130
    [partial] = captures(storage).glob("*.partial")
    assert (partial / "maruvan-resume.json").exists()
    result = run_project(RunRequest(path=project, storage_root=storage, http_backoff=0))
    assert result.exit_code == 0, result.message


@pytestmark_signals
def test_sigterm_stops_a_run_that_ignores_sigint(tmp_path: Path, base_url: str) -> None:
    # background jobs of shell scripts start with SIGINT ignored
    project = write_project(tmp_path, base_url)
    storage = tmp_path / "storage"
    code = start_and_stop(
        project,
        storage,
        signal.SIGTERM,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN),
    )
    assert code == 130
    assert len(list(captures(storage).glob("*.partial"))) == 1


@pytestmark_signals
def test_fresh_starts_over(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    storage = tmp_path / "storage"
    start_and_stop(project, storage, signal.SIGKILL)
    result = run_project(RunRequest(path=project, storage_root=storage, http_backoff=0, fresh=True))
    assert result.exit_code == 0
    assert len(list(captures(storage).glob("*.abandoned"))) == 1


@pytestmark_signals
def test_changed_options_do_not_resume(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    storage = tmp_path / "storage"
    start_and_stop(project, storage, signal.SIGKILL)
    write_project(tmp_path, base_url, OPTIONS + "    max_pages: 50\n")
    result = run_project(RunRequest(path=project, storage_root=storage, http_backoff=0))
    assert result.exit_code == 0
    assert len(list(captures(storage).glob("*.abandoned"))) == 1


def test_repair_warc_cuts_broken_tail(tmp_path: Path) -> None:
    recorder = WarcRecorder(tmp_path, "t", {"software": "test"})
    for name in ("a", "b"):
        recorder.write_exchange(
            method="GET",
            url=f"http://example.org/{name}",
            request_headers=[],
            status=200,
            reason="OK",
            http_version="HTTP/1.1",
            response_headers=[("Content-Type", "text/plain")],
            payload=io.BytesIO(b"x" * 1000),
            payload_length=1000,
        )
    recorder.close()
    [path] = recorder.files
    data = path.read_bytes()
    path.write_bytes(data[: len(data) - 200])  # simulate a kill in the middle of the last record
    removed = repair_warc(path)
    assert removed > 0
    with path.open("rb") as fh:
        uris = [r.rec_headers.get_header("WARC-Target-URI") for r in ArchiveIterator(fh)]
    assert uris[-1] == "http://example.org/b" or uris[-1] == "http://example.org/a"
    assert repair_warc(path) == 0
