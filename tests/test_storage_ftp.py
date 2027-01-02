"""Strategy ``storage.ftp``: listings, files, WARC, resume, filters, detection."""

from __future__ import annotations

import ftplib
import gzip
import json
import re
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import bagit
import pytest
from jsonschema import Draft202012Validator
from warcio.archiveiterator import ArchiveIterator

import maruvan_schemas
from bandwidth_fixture import Counted
from ftp_server import FtpConfig, Link, Tree, serve_ftp
from maruvan_core.detect import detect_sync, normalize_url
from maruvan_core.errors import ConnectionLost, Unreachable
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import Storage
from maruvan_strategies.ftp import storage as ftp_storage
from maruvan_strategies.ftp.client import FtpTarget
from maruvan_strategies.ftp.listing import mlsd_time, parse_list, parse_mlsd

README = b"Public FTP of the test server\n"
REPORT = b"%PDF-1.4 report body " * 50
BIG = bytes(range(256)) * 400  # 102 400 bytes
CLIP = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1000


def make_tree() -> Tree:
    docs: Tree = {"report 2024.pdf": REPORT, "notes.txt": b"notes"}
    return {
        "pub": {
            "readme.txt": README,
            "big.bin": BIG,
            "docs": docs,
            "media": {"clip.mp4": CLIP},
            "deep": {"a": {"b": {"c.txt": b"deep"}}},
            "latest": Link("/pub/docs"),
        },
        "private": {"secret.txt": b"not under /pub"},
    }


@pytest.fixture(autouse=True)
def fast_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ftp_storage, "RECONNECT_DELAY", 0.01)


@pytest.fixture
def config() -> FtpConfig:
    return FtpConfig(make_tree())


@pytest.fixture
def server(config: FtpConfig) -> Iterator[str]:
    with serve_ftp(config) as url:
        yield url


def write_project(
    directory: Path, url: str, options: str = "", network: str = "", name: str = "mirror"
) -> Path:
    path = directory / f"{name}.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\n'
        f"name: {name}\ntitle: FTP mirror\ndescription: A public FTP folder.\n"
        f"target:\n  url: {url}\n"
        f"network:\n  per_host_rps: 500\n{network}"
        "strategy:\n  id: storage.ftp\n" + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def run(
    path: Path, storage: Path, events: list[dict[str, Any]] | None = None, **kwargs: Any
) -> RunResult:
    emitter = Emitter(events.append if events is not None else None)
    return run_project(RunRequest(path=path, storage_root=storage, events=emitter, **kwargs))


def entities(capture: Path) -> list[dict[str, Any]]:
    path = capture / "data" / "normalized" / "entities.jsonl.gz"
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def warc_records(capture: Path) -> list[tuple[str, str, str, bytes]]:
    records = []
    for warc in sorted((capture / "data" / "api").glob("ftp-*.warc.gz")):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                records.append(
                    (
                        record.rec_type,
                        record.rec_headers.get_header("WARC-Target-URI") or "",
                        record.rec_headers.get_header("Content-Type") or "",
                        record.content_stream().read(),
                    )
                )
    return records


def files_of(capture: Path) -> dict[str, bytes]:
    root = capture / "data" / "files"
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


# --- listings -------------------------------------------------------------------------


def test_parse_mlsd() -> None:
    text = (
        "type=cdir;modify=20240501100000; .\r\n"
        "type=file;size=12;modify=20240501100000.123;UNIX.mode=0644; my file.txt\r\n"
        "type=dir;modify=20240101000000;unique=801g4; docs\r\n"
        "type=OS.unix=slink:/pub/docs;modify=20240501100000; latest\r\n"
        "garbage line\r\n"
    )
    entries, unparsed = parse_mlsd(text)
    assert [(e.name, e.kind) for e in entries] == [
        ("my file.txt", "file"),
        ("docs", "dir"),
        ("latest", "link"),
    ]
    assert entries[0].size == 12 and entries[0].modified == "2024-05-01T10:00:00Z"
    assert entries[0].mode == "0644"
    assert entries[1].unique == "801g4"
    assert entries[2].target == "/pub/docs"
    assert unparsed == ["garbage line"]


def test_parse_list_unix() -> None:
    text = (
        "total 24\r\n"
        "drwxr-xr-x   2 ftp      ftp          4096 May  1  2024 docs\r\n"
        "-rw-r--r--   1 ftp      1000          123 Dec 31 23:59 name with  spaces.txt\r\n"
        "-rw-r--r--+  1 owner                  77 2024-05-01 10:00 iso.txt\r\n"
        "lrwxrwxrwx   1 ftp      ftp            10 May  1 10:00 latest -> docs\r\n"
        "drwxr-xr-x   2 ftp      ftp          4096 May  1  2024 .\r\n"
        "crw-rw-rw-   1 root     root       1,   3 May  1  2024 null\r\n"
        "garbage\r\n"
    )
    entries, unparsed = parse_list(text)
    by_name = {e.name: e for e in entries}
    assert by_name["docs"].kind == "dir"
    assert by_name["name with  spaces.txt"].size == 123
    assert by_name["name with  spaces.txt"].listed_date == "Dec 31 23:59"
    assert by_name["iso.txt"].size == 77
    assert by_name["latest"].kind == "link" and by_name["latest"].target == "docs"
    assert by_name["docs"].modified is None  # LIST dates are local and inexact
    assert "." not in by_name
    assert by_name["null"].kind == "other"  # a device: skipped as not_a_file
    assert unparsed == ["garbage"]


def test_parse_list_dos() -> None:
    text = (
        "05-01-24  10:00AM       <DIR>          Old Files\r\n"
        "05-01-24  03:15PM                 1234 report.doc\r\n"
    )
    entries, unparsed = parse_list(text)
    assert [(e.name, e.kind, e.size) for e in entries] == [
        ("Old Files", "dir", None),
        ("report.doc", "file", 1234),
    ]
    assert not unparsed


def test_mlsd_time() -> None:
    assert mlsd_time("20240501100000") == "2024-05-01T10:00:00Z"
    assert mlsd_time("20240501100000.5") == "2024-05-01T10:00:00Z"
    assert mlsd_time("May 1") is None
    assert mlsd_time(None) is None


def test_normalize_ftp_url() -> None:
    assert normalize_url("FTP://Example.ORG:21/pub/?x=1") == "ftp://example.org/pub/"
    assert normalize_url("ftp://example.org:2121") == "ftp://example.org:2121/"
    with pytest.raises(ValueError, match="credentials"):
        normalize_url("ftp://user:password@example.org/")
    with pytest.raises(ValueError, match="scheme"):
        normalize_url("sftp://example.org/")


# --- capture --------------------------------------------------------------------------


def test_mirror_folder_with_mlsd(tmp_path: Path, server: str, config: FtpConfig) -> None:
    events: list[dict[str, Any]] = []
    result = run(write_project(tmp_path, f"{server}/pub/"), tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None
    bagit.Bag(str(capture)).validate()

    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    assert manifest["status"] == "complete"
    assert manifest["coverage"]["listing_format"] == "mlsd"
    assert manifest["stats"]["files"] == 6 and manifest["stats"]["folders"] == 6
    assert manifest["stats"]["requests"] > 10
    assert {"reason": "symlink", "count": 1} in manifest["coverage"]["skipped"]

    assert files_of(capture) == {
        "readme.txt": README,
        "big.bin": BIG,
        "docs/report 2024.pdf": REPORT,
        "docs/notes.txt": b"notes",
        "media/clip.mp4": CLIP,
        "deep/a/b/c.txt": b"deep",
    }

    found = entities(capture)
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in found:
        validator.validate(entity)
    by_url = {e["url"]: e for e in found}
    root = by_url[f"{server}/pub/"]
    assert root["kind"] == "folder" and root["parent_id"] is None
    docs = by_url[f"{server}/pub/docs/"]
    report = by_url[f"{server}/pub/docs/report%202024.pdf"]
    assert docs["parent_id"] == root["id"] and report["parent_id"] == docs["id"]
    assert report["created_at"] == "2024-05-01T10:00:00Z"
    assert report["file"]["path"] == "data/files/docs/report 2024.pdf"
    assert report["file"]["mime"] == "application/pdf"
    assert report["extra"]["mode"] == "0644"

    records = warc_records(capture)
    assert records[0][0] == "warcinfo"
    resources = {
        uri: (ctype, payload) for kind, uri, ctype, payload in records if kind == "resource"
    }
    assert resources[f"{server}/pub/docs/report%202024.pdf"] == ("application/pdf", REPORT)
    listing = resources[f"{server}/pub/"]
    assert listing[0] == "text/plain" and b"readme.txt" in listing[1]
    metadata = [payload for kind, _, _, payload in records if kind == "metadata"]
    assert any(b"ftp-control: > RETR /pub/readme.txt" in m for m in metadata)
    assert any(b"ftp-control: < 226 Transfer complete" in m for m in metadata)
    assert not any(b"PASS" in m for m in metadata)
    # nothing outside the start folder
    assert not any("secret" in command for command in config.commands)
    # the symlink is not followed, it is logged
    skipped = (capture / "data" / "logs" / "skipped.tsv").read_text(encoding="utf-8")
    assert f"/pub/latest\t{server}/pub/latest\tskipped:symlink" in skipped

    assert events[-1]["event"] == "finished" and events[-1]["exit_code"] == 0
    assert any(e["event"] == "progress" and e["phase"] == "download" for e in events)


def test_fr_net_07_a_download_keeps_the_limit(
    tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    counted = Counted(monkeypatch, tmp_path)
    result = run(write_project(tmp_path, f"{server}/pub/"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    assert BIG in files_of(result.capture_dir).values()
    assert counted.bytes >= 0.7 * len(BIG)


def test_list_only_server(tmp_path: Path, config: FtpConfig) -> None:
    config.mlsd = False
    with serve_ftp(config) as server:
        result = run(write_project(tmp_path, f"{server}/pub/"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert result.manifest["coverage"]["listing_format"] == "list"
    assert len(files_of(result.capture_dir)) == 6
    report = next(e for e in entities(result.capture_dir) if e["title"] == "report 2024.pdf")
    assert report["created_at"] is None  # LIST gives no exact time
    assert report["extra"]["listed_date"] == "May 1 10:00"


def test_dos_listing(tmp_path: Path, config: FtpConfig) -> None:
    config.mlsd = False
    config.list_format = "dos"
    with serve_ftp(config) as server:
        result = run(write_project(tmp_path, f"{server}/pub/"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert files_of(result.capture_dir)["docs/report 2024.pdf"] == REPORT


def test_cp1251_names(tmp_path: Path) -> None:
    config = FtpConfig({"архив": {"Отчёт.txt": b"cp1251"}}, encoding="cp1251")
    with serve_ftp(config) as server:
        project = write_project(tmp_path, f"{server}/%E0%F0%F5%E8%E2/", "    encoding: cp1251\n")
        result = run(project, tmp_path / "storage")
        assert result.exit_code == 0, result.message
        assert result.capture_dir
        assert files_of(result.capture_dir) == {"Отчёт.txt": b"cp1251"}
        [_, report] = entities(result.capture_dir)
        assert report["title"] == "Отчёт.txt"
        # the URL keeps the server's bytes
        assert report["url"] == f"{server}/%E0%F0%F5%E8%E2/%CE%F2%F7%B8%F2.txt"

        # with the wrong encoding names are mangled, but the file is still fetched exactly
        project = write_project(tmp_path, f"{server}/%E0%F0%F5%E8%E2/", name="wrong")
        result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert list(files_of(result.capture_dir).values()) == [b"cp1251"]


def test_single_file(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path, f"{server}/pub/docs/report%202024.pdf"), tmp_path / "s")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert files_of(result.capture_dir) == {"report 2024.pdf": REPORT}
    assert result.manifest["coverage"]["start"] == "file"
    [entity] = entities(result.capture_dir)
    assert entity["kind"] == "file" and entity["parent_id"] is None


def test_filters(tmp_path: Path, server: str) -> None:
    options = (
        "    max_depth: 1\n    exclude: [media]\n    skip_types: [.txt]\n    max_file_bytes: 50KB\n"
    )
    result = run(write_project(tmp_path, f"{server}/pub/", options), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert files_of(result.capture_dir) == {"docs/report 2024.pdf": REPORT}
    reasons = {item["reason"] for item in result.manifest["coverage"]["skipped"]}
    assert {"exclude", "skip_type:.txt", "max_file_bytes", "max_depth", "symlink"} <= reasons


def test_include(tmp_path: Path, server: str) -> None:
    options = '    include: ["docs/*.pdf", "*.bin"]\n'
    result = run(write_project(tmp_path, f"{server}/pub/", options), tmp_path / "storage")
    assert result.capture_dir
    assert set(files_of(result.capture_dir)) == {"docs/report 2024.pdf", "big.bin"}


def test_max_files_is_partial(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path, f"{server}/pub/", "    max_files: 2\n"), tmp_path / "s")
    assert result.exit_code == 3
    assert result.capture_dir and result.manifest
    assert result.manifest["status"] == "partial"
    assert result.manifest["coverage"]["stopped_by"] == "max_files"
    assert len(files_of(result.capture_dir)) == 2


@pytest.mark.parametrize(
    ("policy", "in_files", "in_warc"),
    [("files-only", True, False), ("warc-only", False, True), ("both", True, True)],
)
def test_payload_policy(
    tmp_path: Path, server: str, policy: str, in_files: bool, in_warc: bool
) -> None:
    project = write_project(tmp_path, f"{server}/pub/readme.txt", f"    payload_policy: {policy}\n")
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert ("readme.txt" in files_of(result.capture_dir)) is in_files
    records = warc_records(result.capture_dir)
    file_records = [r for r in records if r[0] == "resource" and r[1].endswith("readme.txt")]
    assert bool(file_records) is in_warc
    if not in_warc:
        [metadata] = [r[3] for r in records if r[0] == "metadata"]
        assert b"payload-stored-at: data/files/readme.txt" in metadata
    [entity] = entities(result.capture_dir)
    assert (entity["file"] is not None) is in_files


def test_dropped_connection_continues_with_rest(tmp_path: Path, config: FtpConfig) -> None:
    config.drop_once["/pub/big.bin"] = 40_000
    events: list[dict[str, Any]] = []
    with serve_ftp(config) as server:
        result = run(write_project(tmp_path, f"{server}/pub/"), tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert files_of(result.capture_dir)["big.bin"] == BIG
    assert "REST 40000" in config.commands
    assert any(e["event"] == "wait" for e in events)
    resources = [r for r in warc_records(result.capture_dir) if r[1].endswith("/big.bin")]
    assert resources[0][3] == BIG


def test_server_without_rest_starts_over(tmp_path: Path, config: FtpConfig) -> None:
    config.rest = False
    config.drop_once["/pub/big.bin"] = 40_000
    with serve_ftp(config) as server:
        result = run(write_project(tmp_path, f"{server}/pub/"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert files_of(result.capture_dir)["big.bin"] == BIG


def test_interrupted_capture_resumes(
    tmp_path: Path, config: FtpConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server goes away mid-file: the partial capture is kept, the next run ends it."""
    config.drop_once["/pub/big.bin"] = 30_000
    storage = tmp_path / "storage"
    original = ftp_storage.FtpSession.reconnect

    async def reconnect_to_dead_server(self: ftp_storage.FtpSession, attempt: int) -> None:
        config.offline = True
        await original(self, attempt)

    with serve_ftp(config) as server:
        project = write_project(tmp_path, f"{server}/pub/", "    retries: 1\n")
        monkeypatch.setattr(ftp_storage.FtpSession, "reconnect", reconnect_to_dead_server)
        stopped = run(project, storage)
        assert (stopped.exit_code, stopped.error_class) == (1, "network"), stopped.message
        monkeypatch.undo()
        captures = Storage(storage).project_dir("default", "mirror") / "captures"
        [partial] = list(captures.glob("*.partial"))
        [part] = list((partial / ".tmp" / "ftp").glob("*.part"))
        assert part.stat().st_size == 30_000

        config.offline = False
        config.commands.clear()
        result = run(project, storage)
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert not list(captures.glob("*.partial"))
    assert files_of(result.capture_dir)["big.bin"] == BIG
    assert "REST 30000" in config.commands
    # /pub was listed before the stop and is not listed again: docs, media, deep, a, b
    assert config.commands.count("MLSD") == 5
    assert len([e for e in entities(result.capture_dir) if e["kind"] == "file"]) == 6
    assert len(list((result.capture_dir / "data" / "api").glob("ftp-*.warc.gz"))) == 2
    bagit.Bag(str(result.capture_dir)).validate()


def test_symlinked_folder_loop_is_skipped(tmp_path: Path, config: FtpConfig) -> None:
    config.links_as_dirs = True
    config.tree["pub"]["docs"]["up"] = Link("/pub")
    with serve_ftp(config) as server:
        result = run(write_project(tmp_path, f"{server}/pub/"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.manifest
    assert {"reason": "loop", "count": 2} in result.manifest["coverage"]["skipped"]


def test_host_overrides(tmp_path: Path, server: str) -> None:
    port = server.rsplit(":", 1)[1]
    network = "  host_overrides:\n    ftp.example.test: 127.0.0.1\n"
    project = write_project(tmp_path, f"ftp://ftp.example.test:{port}/pub/readme.txt", "", network)
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert files_of(result.capture_dir) == {"readme.txt": README}


def test_proxy_is_refused(tmp_path: Path, server: str) -> None:
    network = "  proxy: http://127.0.0.1:9\n"
    result = run(write_project(tmp_path, f"{server}/pub/", "", network), tmp_path / "storage")
    assert result.exit_code == 2


def test_missing_path(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path, f"{server}/nothing/here"), tmp_path / "storage")
    assert result.exit_code == 8
    captures = Storage(tmp_path / "storage").project_dir("default", "mirror") / "captures"
    assert not captures.exists() or not any(captures.iterdir())


def test_anonymous_refused(tmp_path: Path, config: FtpConfig) -> None:
    config.anonymous = False
    with serve_ftp(config) as server:
        result = run(write_project(tmp_path, f"{server}/pub/"), tmp_path / "storage")
    assert result.exit_code == 4
    assert result.message and "anonymous" in result.message


def test_refused_connection_is_unavailable(tmp_path: Path, refused_port: int) -> None:
    """FR-JOB-07: a server that refuses the connection is exit code 8, not a crash."""
    project = write_project(tmp_path, f"ftp://127.0.0.1:{refused_port}/pub/")
    storage = tmp_path / "storage"
    result = run(project, storage)
    assert result.exit_code == 8
    # Windows: "the target machine actively refused it"
    assert result.message and re.search("(?i)connection ?refused", result.message)
    captures = Storage(storage).project_dir("default", "mirror") / "captures"
    assert not captures.exists() or not any(captures.iterdir())
    assert run(project, storage, dry_run=True).exit_code == 8


def test_server_gone_on_resume_keeps_the_partial_capture(
    tmp_path: Path, config: FtpConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-JOB-06: a resumed capture is not thrown away because the server is down."""
    config.drop_once["/pub/big.bin"] = 30_000
    storage = tmp_path / "storage"
    original = ftp_storage.FtpSession.reconnect

    async def reconnect_to_dead_server(self: ftp_storage.FtpSession, attempt: int) -> None:
        config.offline = True
        await original(self, attempt)

    with serve_ftp(config) as server:
        project = write_project(tmp_path, f"{server}/pub/", "    retries: 1\n")
        monkeypatch.setattr(ftp_storage.FtpSession, "reconnect", reconnect_to_dead_server)
        assert run(project, storage).error_class == "network"
    # the server is gone: its port refuses connections now
    result = run(project, storage)
    assert (result.exit_code, result.error_class) == (8, "unreachable"), result.message
    assert result.message and "cannot connect" in result.message
    captures = Storage(storage).project_dir("default", "mirror") / "captures"
    assert len(list(captures.glob("*.partial"))) == 1


MUTE = "  timeouts:\n    read: 1s\n"
FAULTS = [("CONNECT", "mute"), ("CONNECT", "close"), ("CWD", "mute"), ("CWD", "close")]


def partial_captures(storage: Path) -> list[Path]:
    captures = Storage(storage).project_dir("default", "mirror") / "captures"
    return list(captures.glob("*.partial"))


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("fault", FAULTS)
def test_a_server_that_does_not_answer_at_the_start(
    tmp_path: Path, config: FtpConfig, fault: tuple[str, Any], dry_run: bool
) -> None:
    """FR-JOB-07: a temporary network error with its exit code, and nothing kept of nothing."""
    config.fault = fault
    with serve_ftp(config) as server:
        project = write_project(tmp_path, f"{server}/pub/", network=MUTE)
        result = run(project, tmp_path / "storage", dry_run=dry_run)
    assert (result.exit_code, result.error_class) == (1, "network"), result.message
    cause = "timeout" if fault[1] == "mute" else "connection closed by the server"
    assert result.message == f"network error for {server}/: {cause}"
    assert not list((tmp_path / "storage").rglob("captures/*"))


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (TimeoutError("timed out"), 1),
        (EOFError(), 1),
        (ConnectionResetError(54, "Connection reset by peer"), 1),
        (ftplib.error_temp("421 Too many connections"), 1),
        (ConnectionRefusedError(61, "Connection refused"), 8),
        (socket.gaierror(8, "nodename nor servname provided"), 8),
    ],
)
def test_connect_failure_classes(exc: Exception, code: int) -> None:
    """The same line between them as in ``transport_failure`` for HTTP."""
    target = FtpTarget.from_url("ftp://ftp.example.test/pub/", "utf-8")
    error = ftp_storage.connect_failure(target, exc)
    assert type(error) is (ConnectionLost if code == 1 else Unreachable)
    assert error.exit_code == code and error.nothing_saved
    assert not ftp_storage.connect_failure(target, exc, nothing_saved=False).nothing_saved


def stop_in_the_middle(
    project: Path, storage: Path, config: FtpConfig, monkeypatch: pytest.MonkeyPatch
) -> RunResult:
    """A run whose server goes away in the middle of ``/pub/big.bin`` and stays away."""
    config.drop_once["/pub/big.bin"] = 30_000
    original = ftp_storage.FtpSession.reconnect

    async def reconnect_to_dead_server(self: ftp_storage.FtpSession, attempt: int) -> None:
        config.offline = True
        await original(self, attempt)

    with monkeypatch.context() as patch:
        patch.setattr(ftp_storage.FtpSession, "reconnect", reconnect_to_dead_server)
        result = run(project, storage)
    config.offline = False
    config.commands.clear()
    return result


@pytest.mark.parametrize("fault", FAULTS[:2])
def test_a_resumed_capture_outlives_a_server_that_does_not_answer(
    tmp_path: Path, config: FtpConfig, monkeypatch: pytest.MonkeyPatch, fault: tuple[str, Any]
) -> None:
    """FR-JOB-06, FR-JOB-07: the run after it goes on with what the first one saved."""
    storage = tmp_path / "storage"
    with serve_ftp(config) as server:
        project = write_project(tmp_path, f"{server}/pub/", "    retries: 1\n", MUTE)
        stop_in_the_middle(project, storage, config, monkeypatch)
        [kept] = partial_captures(storage)

        config.fault = fault
        events: list[dict[str, Any]] = []
        result = run(project, storage, events)
        assert (result.exit_code, result.error_class) == (1, "network"), result.message
        assert partial_captures(storage) == [kept]
        assert any("partial capture kept" in event.get("message", "") for event in events)

        config.fault = None
        result = run(project, storage)
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.capture_dir.name == kept.name.removesuffix(".partial")
    assert files_of(result.capture_dir)["big.bin"] == BIG
    assert "REST 30000" in config.commands
    bagit.Bag(str(result.capture_dir)).validate()


@pytest.mark.parametrize("fault", FAULTS)
def test_a_capture_stopped_before_its_first_answer_is_kept(
    tmp_path: Path, config: FtpConfig, monkeypatch: pytest.MonkeyPatch, fault: tuple[str, Any]
) -> None:
    """Ctrl+C before the start folder is known leaves a capture too: a server that is away
    says nothing about it."""

    async def interrupted(self: ftp_storage.FtpSession, path: str) -> str:
        raise KeyboardInterrupt

    storage = tmp_path / "storage"
    with serve_ftp(config) as server:
        project = write_project(tmp_path, f"{server}/pub/", network=MUTE)
        with monkeypatch.context() as patch:
            patch.setattr(ftp_storage.FtpSession, "probe", interrupted)
            with pytest.raises(KeyboardInterrupt):
                run(project, storage)
        [kept] = partial_captures(storage)
        config.fault = fault
        result = run(project, storage)
        assert (result.exit_code, result.error_class) == (1, "network"), result.message
        assert partial_captures(storage) == [kept]
        config.fault = None
        result = run(project, storage)
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.capture_dir.name == kept.name.removesuffix(".partial")


def test_failed_files_make_the_capture_partial(tmp_path: Path, config: FtpConfig) -> None:
    config.denied = {"/pub/readme.txt"}
    with serve_ftp(config) as server:
        result = run(write_project(tmp_path, f"{server}/pub/"), tmp_path / "storage")
    assert result.exit_code == 3, result.message
    assert result.manifest and result.manifest["status"] == "partial"
    coverage = result.manifest["coverage"]
    assert coverage["complete"] is False
    assert {"reason": "failed:ftp_550", "count": 1} in coverage["skipped"]
    assert result.message and "skipped.tsv" in result.message
    assert result.capture_dir and "readme.txt" not in files_of(result.capture_dir)


def test_every_file_failed_keeps_the_listing(tmp_path: Path, config: FtpConfig) -> None:
    """The listing worked but no file came: partial (exit 3), the listing is kept."""
    config.denied = {"/pub/docs/report 2024.pdf", "/pub/docs/notes.txt"}
    with serve_ftp(config) as server:
        result = run(write_project(tmp_path, f"{server}/pub/docs/"), tmp_path / "storage")
    assert result.exit_code == 3, result.message
    assert result.message and "no file was saved" in result.message
    assert result.capture_dir and result.manifest
    assert result.manifest["status"] == "partial"
    assert [e["kind"] for e in entities(result.capture_dir)] == ["folder"]


def test_failed_start_file_is_unavailable(tmp_path: Path, config: FtpConfig) -> None:
    """Nothing at all was saved: no capture, exit code 8."""
    config.denied = {"/pub/readme.txt"}
    storage = tmp_path / "storage"
    with serve_ftp(config) as server:
        result = run(write_project(tmp_path, f"{server}/pub/readme.txt"), storage)
    assert result.exit_code == 8, result.message
    assert result.message and "nothing was saved" in result.message
    captures = Storage(storage).project_dir("default", "mirror") / "captures"
    assert not captures.exists() or not any(captures.iterdir())


def test_dry_run(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path, f"{server}/pub/"), tmp_path / "storage", dry_run=True)
    assert result.exit_code == 0
    assert result.plan is not None
    assert result.plan["kind"] == "folder"
    assert result.plan["top_level"] == {"files": 2, "folders": 3, "bytes": len(README) + len(BIG)}
    assert not (tmp_path / "storage").exists()


# --- detection ------------------------------------------------------------------------


def test_detect_folder_and_file(server: str) -> None:
    folder = detect_sync(f"{server}/pub/")
    assert folder["availability"] == "available"
    [candidate] = folder["candidates"]
    assert candidate["resource_type"] == "ftp.folder" and candidate["scope"] == "folder"
    [assessment] = candidate["strategies"]
    assert assessment["strategy_id"] == "storage.ftp" and assessment["recommended"]

    file = detect_sync(f"{server}/pub/big.bin")
    [candidate] = file["candidates"]
    assert candidate["resource_type"] == "ftp.file"
    assert candidate["estimate"] == {"bytes": len(BIG)}


def test_detect_login_required(config: FtpConfig) -> None:
    config.anonymous = False
    with serve_ftp(config) as server:
        result = detect_sync(f"{server}/pub/")
    [candidate] = result["candidates"]
    assert candidate["access"] == {"level": "needs_auth"}
    assert candidate["strategies"][0]["warnings"]


def test_detect_unreachable() -> None:
    with serve_ftp(FtpConfig({}, offline=True)) as server:
        result = detect_sync(f"{server}/")
    assert result["availability"] == "unreachable"
    assert result["candidates"] == []
