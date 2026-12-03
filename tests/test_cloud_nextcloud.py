"""Strategy ``cloud.nextcloud.public``: share links, WebDAV endpoints, files, resume, detection."""

from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import bagit
import pytest
from jsonschema import Draft202012Validator
from warcio.archiveiterator import ArchiveIterator

import maruvan_schemas
from maruvan_core.detect import detect_sync
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import Storage
from maruvan_strategies.nextcloud import storage as nc_storage
from maruvan_strategies.nextcloud.share import (
    Endpoint,
    NotMultistatus,
    Share,
    dav_error,
    http_time,
    parse_checksums,
    parse_multistatus,
)
from nextcloud_server import NextcloudConfig, ShareConfig, serve_nextcloud

README = b"Shared folder of the project\n"
REPORT = b"%PDF-1.4 report " * 40
PHOTO = b"\xff\xd8\xff\xe0JFIF" + b"\x00" * 300
BIG = bytes(range(256)) * 300
TOKEN = "AbCdEf123456"


def sha1(data: bytes) -> str:
    return hashlib.sha1(data, usedforsecurity=False).hexdigest()


def md5(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def make_tree() -> dict[str, Any]:
    return {
        "readme.txt": README,
        "big.bin": BIG,
        "Документы": {"отчёт 2024.pdf": REPORT, "notes.txt": b"notes"},
        "photos": {"2024": {"a.jpg": PHOTO}},
    }


SAVED = {
    "readme.txt": README,
    "big.bin": BIG,
    "Документы/отчёт 2024.pdf": REPORT,
    "Документы/notes.txt": b"notes",
    "photos/2024/a.jpg": PHOTO,
}


@pytest.fixture
def config() -> NextcloudConfig:
    return NextcloudConfig(
        {
            TOKEN: ShareConfig(
                make_tree(),
                checksums={"/readme.txt": f"SHA1:{sha1(README)} MD5:{md5(README)} ADLER32:1"},
            ),
            "Secret123456": ShareConfig(make_tree(), password=True),
            "NoDownload12": ShareConfig(make_tree(), hide_download=True),
            "OneFile12345": ShareConfig(b"single file body", name="Приказ №1.txt"),
        }
    )


@pytest.fixture
def server(config: NextcloudConfig) -> Iterator[str]:
    with serve_nextcloud(config) as url:
        yield url


def write_project(directory: Path, url: str, options: str = "", name: str = "share") -> Path:
    path = directory / f"{name}.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\n'
        f"name: {name}\ntitle: Shared folder\ndescription: A public Nextcloud share.\n"
        f"target:\n  url: {url}\n"
        "network:\n  per_host_rps: 500\n"
        "strategy:\n  id: cloud.nextcloud.public\n" + (f"  options:\n{options}" if options else ""),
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


def entities(capture: Path) -> list[dict[str, Any]]:
    with gzip.open(
        capture / "data" / "normalized" / "entities.jsonl.gz", "rt", encoding="utf-8"
    ) as fh:
        return [json.loads(line) for line in fh]


def files_of(capture: Path) -> dict[str, bytes]:
    root = capture / "data" / "files"
    if not root.exists():
        return {}
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def warc_records(capture: Path) -> list[Any]:
    records = []
    for warc in sorted((capture / "data" / "api").glob("nextcloud-*.warc.gz")):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                headers = record.http_headers.headers if record.http_headers else []
                records.append(
                    (
                        record.rec_type,
                        record.rec_headers.get_header("WARC-Target-URI") or "",
                        headers,
                        record.http_headers.protocol if record.http_headers else "",
                        record.content_stream().read(),
                    )
                )
    return records


# --- links and WebDAV -----------------------------------------------------------------


def test_share_links() -> None:
    share = Share.from_url("https://cloud.example.org/s/AbCdEf123456")
    assert share == Share("https://cloud.example.org", "", "AbCdEf123456", "/")
    share = Share.from_url("https://example.org/nextcloud/index.php/s/AbCdEf123456/download")
    assert share is not None and (share.root, share.token) == ("/nextcloud", "AbCdEf123456")
    share = Share.from_url("https://c.example.org/s/AbCdEf123456?path=%2FDocs%2F2024%2F")
    assert share is not None and share.path == "/Docs/2024"
    share = Share.from_url("https://c.example.org/index.php/s/AbCdEf123456?dir=/Old")
    assert share is not None and share.path == "/Old"
    assert Share.from_url("https://example.org/blog/post") is None
    assert Share.from_url("https://example.org/s/") is None
    assert share.page_url == "https://c.example.org/s/AbCdEf123456"
    assert share.status_url == "https://c.example.org/status.php"
    dav, webdav = share.endpoints()
    assert dav.base == "https://c.example.org/public.php/dav/files/AbCdEf123456"
    assert dav.headers() == {}
    assert webdav.headers()["Authorization"] == "Basic QWJDZEVmMTIzNDU2Og=="


def test_endpoint_paths() -> None:
    endpoint = Endpoint("dav", "https://c.example.org/x/public.php/dav/files/T0k3n0", None)
    assert endpoint.url("/Документы/a b.txt") == (
        "https://c.example.org/x/public.php/dav/files/T0k3n0/"
        "%D0%94%D0%BE%D0%BA%D1%83%D0%BC%D0%B5%D0%BD%D1%82%D1%8B/a%20b.txt"
    )
    assert endpoint.url("/", folder=True).endswith("/T0k3n0/")
    assert endpoint.path_of("/x/public.php/dav/files/T0k3n0/") == "/"
    assert endpoint.path_of("/x/public.php/dav/files/T0k3n0/a%20b/") == "/a b"
    assert endpoint.path_of("https://c.example.org/x/public.php/dav/files/T0k3n0/f") == "/f"
    assert endpoint.path_of("/elsewhere/f") is None


def test_parse_multistatus() -> None:
    endpoint = Endpoint("webdav", "https://c.example.org/public.php/webdav", "Basic x")
    body = (
        b'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
        b"<d:response><d:href>/public.php/webdav/</d:href><d:propstat><d:prop>"
        b"<d:resourcetype><d:collection/></d:resourcetype><oc:size>42</oc:size>"
        b"</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
        b"<d:response><d:href>/public.php/webdav/a%20b.txt</d:href>"
        b"<d:propstat><d:prop><d:getcontentlength>5</d:getcontentlength>"
        b"<d:getlastmodified>Wed, 01 May 2024 10:00:00 GMT</d:getlastmodified>"
        b'<d:getetag>"abc"</d:getetag><oc:fileid>7</oc:fileid>'
        b"<oc:checksums><oc:checksum>SHA1:AA MD5:BB</oc:checksum></oc:checksums>"
        b"</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
        b"<d:propstat><d:prop><d:getcontenttype/></d:prop>"
        b"<d:status>HTTP/1.1 404 Not Found</d:status></d:propstat></d:response>"
        b"</d:multistatus>"
    )
    root, file = parse_multistatus(body, endpoint)
    assert (root.path, root.kind, root.size) == ("/", "folder", 42)
    assert (file.path, file.kind, file.size, file.etag, file.file_id) == (
        "/a b.txt",
        "file",
        5,
        "abc",
        "7",
    )
    assert file.modified == "2024-05-01T10:00:00Z"
    assert file.checksums == {"sha1": "aa", "md5": "bb"}
    with pytest.raises(NotMultistatus):
        parse_multistatus(b"<html/>", endpoint)
    assert parse_checksums("SHA1:Ab MD5: garbage") == {"sha1": "ab"}
    assert http_time("not a date") is None
    error = b'<d:error xmlns:d="DAV:" xmlns:s="http://sabredav.org/ns"><s:message>Gone</s:message></d:error>'
    assert dav_error(error) == "Gone"


# --- capture --------------------------------------------------------------------------


def test_share_over_dav(tmp_path: Path, server: str, config: NextcloudConfig) -> None:
    events: list[dict[str, Any]] = []
    result = run(write_project(tmp_path, f"{server}/s/{TOKEN}"), tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None and result.manifest
    bagit.Bag(str(capture)).validate()
    manifest = result.manifest
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    assert manifest["status"] == "complete"
    assert manifest["coverage"]["endpoint"] == "dav"
    assert manifest["stats"]["files"] == 5 and manifest["stats"]["folders"] == 4
    assert files_of(capture) == SAVED

    found = entities(capture)
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in found:
        validator.validate(entity)
    by_title = {e["title"]: e for e in found}
    root = by_title[TOKEN]
    docs = by_title["Документы"]
    report = by_title["отчёт 2024.pdf"]
    assert root["kind"] == "folder" and root["parent_id"] is None
    assert docs["parent_id"] == root["id"] and report["parent_id"] == docs["id"]
    assert report["created_at"] == "2024-05-01T10:00:00Z"
    assert report["file"]["path"] == "data/files/Документы/отчёт 2024.pdf"
    readme = by_title["readme.txt"]
    assert readme["file"]["checksum_match"] is True
    assert readme["file"]["source_checksums"] == {"sha1": sha1(README), "md5": md5(README)}
    assert readme["extra"]["server_checksums"]["adler32"] == "1"
    assert report["file"]["checksum_match"] is None

    records = warc_records(capture)
    requests = [r for r in records if r[0] == "request"]
    propfinds = [r for r in requests if r[3].startswith("PROPFIND")]
    assert len(propfinds) == 5  # Depth 0 on the share, then Depth 1 on four folders
    assert all(b"<d:propfind" in r[4] for r in propfinds)
    assert any(("Depth", "1") in r[2] for r in propfinds)
    responses = {r[1]: r[4] for r in records if r[0] == "response"}
    assert responses[report["url"]] == REPORT
    assert sum(1 for line in config.requests if line.startswith("PROPFIND")) == 5
    assert events[-1]["event"] == "finished" and events[-1]["exit_code"] == 0


def test_legacy_webdav_masks_the_token(tmp_path: Path, config: NextcloudConfig) -> None:
    config.legacy = True
    with serve_nextcloud(config) as server:
        result = run(write_project(tmp_path, f"{server}/s/{TOKEN}"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert result.manifest["coverage"]["endpoint"] == "webdav"
    assert files_of(result.capture_dir) == SAVED
    requests = [r for r in warc_records(result.capture_dir) if r[0] == "request"]
    authorizations = [v for r in requests for k, v in r[2] if k.lower() == "authorization"]
    assert authorizations and set(authorizations) == {"<masked>"}


def test_installation_under_a_prefix(tmp_path: Path, config: NextcloudConfig) -> None:
    config.prefix = "/nextcloud"
    with serve_nextcloud(config) as server:
        project = write_project(tmp_path, f"{server}/index.php/s/{TOKEN}")
        result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert files_of(result.capture_dir) == SAVED


def test_link_to_a_folder_inside_the_share(tmp_path: Path, server: str) -> None:
    url = f"{server}/s/{TOKEN}?path=%2F%D0%94%D0%BE%D0%BA%D1%83%D0%BC%D0%B5%D0%BD%D1%82%D1%8B"
    result = run(write_project(tmp_path, url), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert files_of(result.capture_dir) == {"отчёт 2024.pdf": REPORT, "notes.txt": b"notes"}


def test_share_of_one_file(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path, f"{server}/s/OneFile12345"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert result.manifest["coverage"]["start"] == "file"
    assert files_of(result.capture_dir) == {"Приказ №1.txt": b"single file body"}
    [entity] = entities(result.capture_dir)
    assert entity["title"] == "Приказ №1.txt" and entity["parent_id"] is None


def test_password_share_needs_access(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path, f"{server}/s/Secret123456"), tmp_path / "storage")
    assert result.exit_code == 4
    assert result.message and "password" in result.message


def test_missing_share(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path, f"{server}/s/Missing12345"), tmp_path / "storage")
    assert result.exit_code == 8
    captures = Storage(tmp_path / "storage").project_dir("default", "share") / "captures"
    assert not captures.exists() or not any(captures.iterdir())


def test_downloads_disabled_are_not_bypassed(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path, f"{server}/s/NoDownload12"), tmp_path / "storage")
    assert result.capture_dir and result.manifest
    assert files_of(result.capture_dir) == {}
    assert {"reason": "failed:http_403", "count": 5} in result.manifest["coverage"]["skipped"]
    assert result.manifest["coverage"]["complete"] is False
    # the listing is kept, but the run says what is missing (exit code 3)
    assert result.exit_code == 3
    assert result.manifest["status"] == "partial"
    assert result.message and "no file was saved" in result.message
    assert "skipped.tsv" in result.message
    log = (result.capture_dir / "data" / "logs" / "skipped.tsv").read_text(encoding="utf-8")
    assert "downloads may be disabled" in log


def test_refused_connection_is_unavailable(tmp_path: Path, refused_port: int) -> None:
    """FR-JOB-07: a server that refuses the connection is exit code 8."""
    storage = tmp_path / "storage"
    url = f"http://127.0.0.1:{refused_port}/s/{TOKEN}"
    result = run(write_project(tmp_path, url), storage)
    assert result.exit_code == 8
    assert result.message and "connection refused" in result.message
    captures = Storage(storage).project_dir("default", "share") / "captures"
    assert not captures.exists() or not any(captures.iterdir())


def test_single_file_share_without_download_is_unavailable(
    tmp_path: Path, config: NextcloudConfig
) -> None:
    """The shared file itself failed: nothing was saved, so there is no capture."""
    config.shares["OneFile12345"].hide_download = True
    storage = tmp_path / "storage"
    with serve_nextcloud(config) as server:
        result = run(write_project(tmp_path, f"{server}/s/OneFile12345"), storage)
    assert result.exit_code == 8, result.message
    assert result.message and "nothing was saved" in result.message
    captures = Storage(storage).project_dir("default", "share") / "captures"
    assert not captures.exists() or not any(captures.iterdir())


def test_checksum_mismatch(tmp_path: Path, config: NextcloudConfig) -> None:
    config.shares[TOKEN].checksums["/big.bin"] = "SHA1:" + "0" * 40
    with serve_nextcloud(config) as server:
        result = run(write_project(tmp_path, f"{server}/s/{TOKEN}"), tmp_path / "storage")
    assert result.exit_code == 5
    assert result.manifest and result.manifest["coverage"]["checksum_mismatches"] == 1


def test_filters_and_limits(tmp_path: Path, server: str) -> None:
    options = "    max_depth: 1\n    exclude: [big.bin]\n    skip_types: [.txt]\n"
    result = run(write_project(tmp_path, f"{server}/s/{TOKEN}", options), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert files_of(result.capture_dir) == {"Документы/отчёт 2024.pdf": REPORT}
    reasons = {item["reason"] for item in result.manifest["coverage"]["skipped"]}
    assert {"exclude", "skip_type:.txt", "max_depth"} <= reasons

    result = run(
        write_project(tmp_path, f"{server}/s/{TOKEN}", "    max_files: 2\n", name="limited"),
        tmp_path / "storage",
    )
    assert result.exit_code == 3
    assert result.manifest and result.manifest["coverage"]["stopped_by"] == "max_files"


def test_interrupted_capture_resumes(
    tmp_path: Path, server: str, config: NextcloudConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = tmp_path / "storage"
    project = write_project(tmp_path, f"{server}/s/{TOKEN}")
    original = nc_storage.ShareCrawl._save
    calls = {"n": 0}

    def failing_save(self: Any, item: Any, url: str, captured: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("power cut")
        original(self, item, url, captured)

    monkeypatch.setattr(nc_storage.ShareCrawl, "_save", failing_save)
    with pytest.raises(RuntimeError, match="power cut"):
        run(project, storage)
    monkeypatch.undo()
    captures = Storage(storage).project_dir("default", "share") / "captures"
    assert len(list(captures.glob("*.partial"))) == 1

    config.requests.clear()
    result = run(project, storage)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert files_of(result.capture_dir) == SAVED
    gets = [line for line in config.requests if line.startswith("GET /public.php")]
    assert len(gets) == len(SAVED) - 2  # files saved before the stop are not fetched again
    assert not any("depth=0" in line for line in config.requests)  # the endpoint is known
    bagit.Bag(str(result.capture_dir)).validate()


def test_dry_run(tmp_path: Path, server: str) -> None:
    project = write_project(tmp_path, f"{server}/s/{TOKEN}")
    result = run(project, tmp_path / "storage", dry_run=True)
    assert result.exit_code == 0
    assert result.plan is not None
    assert result.plan["top_level"] == {"files": 2, "folders": 2, "bytes": len(README) + len(BIG)}
    assert result.plan["estimate"]["bytes"] == sum(len(v) for v in SAVED.values())
    assert not (tmp_path / "storage").exists()


# --- detection ------------------------------------------------------------------------


def test_detect_share(server: str) -> None:
    result = detect_sync(f"{server}/s/{TOKEN}")
    [candidate] = result["candidates"]  # a confirmed share hides generic page candidates
    assert candidate["resource_type"] == "cloud.nextcloud" and candidate["scope"] == "folder"
    assert candidate["platform"] == "nextcloud"
    [assessment] = candidate["strategies"]
    assert assessment["strategy_id"] == "cloud.nextcloud.public" and assessment["recommended"]

    [one_file] = detect_sync(f"{server}/s/OneFile12345")["candidates"]
    assert one_file["scope"] == "file"


def test_detect_password_share(server: str) -> None:
    [candidate] = detect_sync(f"{server}/s/Secret123456")["candidates"]
    assert candidate["access"] == {"level": "needs_auth"}
    assert candidate["strategies"][0]["warnings"]


def test_telegram_preview_links_are_not_shares() -> None:
    from maruvan_strategies.nextcloud.detectors import NextcloudDetector

    assert NextcloudDetector().match_url("https://t.me/s/telegram") == 0.0
    assert NextcloudDetector().match_url("https://cloud.example.org/s/telegram") == 1.0


def test_detect_missing_share(server: str) -> None:
    result = detect_sync(f"{server}/s/Missing12345")
    assert all(c["resource_type"] != "cloud.nextcloud" for c in result["candidates"])
