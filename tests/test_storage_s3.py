"""Strategy ``storage.s3.public``: addressing, listing, objects, WARC, resume, detection."""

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
from maruvan_strategies.s3 import storage as s3_storage
from maruvan_strategies.s3.bucket import (
    NotAListing,
    candidates,
    iso_time,
    known_style,
    looks_like_listing,
    md5_etag,
    parse_error,
    parse_listing,
)
from s3_server import S3Config, S3Object, object_path, serve_s3

CSV = b"year,value\n2024,42\n"
PDF = b"%PDF-1.4 report " * 40
BIG = bytes(range(256)) * 300
CLIP = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 500


def make_bucket() -> dict[str, S3Object]:
    return {
        "readme.txt": S3Object(b"Open data bucket\n"),
        "data/": S3Object(b""),
        "data/2024/report.csv": S3Object(CSV),
        "data/2024/отчёт 2024.pdf": S3Object(PDF),
        "data/2023/old.csv": S3Object(b"old"),
        "archive/cold.zip": S3Object(b"zip", storage_class="GLACIER"),
        "big/multipart.bin": S3Object(BIG, etag="0123456789abcdef0123456789abcdef-2"),
        "media/clip.mp4": S3Object(CLIP),
    }


@pytest.fixture
def config() -> S3Config:
    return S3Config({"public": make_bucket(), "closed": make_bucket()}, closed={"closed"})


@pytest.fixture
def server(config: S3Config) -> Iterator[str]:
    with serve_s3(config) as url:
        yield url


def write_project(
    directory: Path, url: str, options: str = "", network: str = "", name: str = "bucket"
) -> Path:
    path = directory / f"{name}.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\n'
        f"name: {name}\ntitle: Open bucket\ndescription: A public S3 bucket.\n"
        f"target:\n  url: {url}\n"
        f"network:\n  per_host_rps: 500\n{network}"
        "strategy:\n  id: storage.s3.public\n" + (f"  options:\n{options}" if options else ""),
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
    path = capture / "data" / "normalized" / "entities.jsonl.gz"
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def files_of(capture: Path) -> dict[str, bytes]:
    root = capture / "data" / "files"
    if not root.exists():
        return {}
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def warc_records(capture: Path) -> list[tuple[str, str, bytes]]:
    records = []
    for warc in sorted((capture / "data" / "api").glob("s3-*.warc.gz")):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                uri = record.rec_headers.get_header("WARC-Target-URI") or ""
                records.append((record.rec_type, uri, record.content_stream().read()))
    return records


SAVED = {
    "readme.txt": b"Open data bucket\n",
    "data/2024/report.csv": CSV,
    "data/2024/отчёт 2024.pdf": PDF,
    "data/2023/old.csv": b"old",
    "big/multipart.bin": BIG,
    "media/clip.mp4": CLIP,
}


# --- addressing and XML ---------------------------------------------------------------


def test_known_hosts() -> None:
    assert known_style("open-data.s3.amazonaws.com") == "virtual"
    assert known_style("open-data.s3.eu-west-1.amazonaws.com") == "virtual"
    assert known_style("open.data.s3-us-west-2.amazonaws.com") == "virtual"
    assert known_style("s3.amazonaws.com") == "path"
    assert known_style("s3.eu-central-1.amazonaws.com") == "path"
    assert known_style("storage.yandexcloud.net") == "path"
    assert known_style("bucket.storage.yandexcloud.net") == "virtual"
    assert known_style("bucket.s3-website-us-east-1.amazonaws.com") is None
    assert known_style("minio.example.org") is None


def test_candidates() -> None:
    assert candidates("https://b.s3.amazonaws.com/data/2024/") == [
        ("https://b.s3.amazonaws.com", "data/2024/", "virtual")
    ]
    assert candidates("https://storage.yandexcloud.net/b/data/") == [
        ("https://storage.yandexcloud.net/b", "data/", "path")
    ]
    assert candidates("https://minio.example.org/b/x%20y/") == [
        ("https://minio.example.org/b", "x y/", "path"),
        ("https://minio.example.org", "b/x y/", "virtual"),
    ]
    assert candidates("https://b.s3.amazonaws.com/?prefix=logs/") == [
        ("https://b.s3.amazonaws.com", "logs/", "virtual")
    ]


def test_parse_listing_v2_and_v1() -> None:
    v2 = (
        b'<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        b"<Name>b</Name><Prefix>d/</Prefix><KeyCount>1</KeyCount><IsTruncated>true</IsTruncated>"
        b"<NextContinuationToken>abc</NextContinuationToken>"
        b"<Contents><Key>d/a &amp; b.txt</Key><LastModified>2024-05-01T10:00:00.000Z</LastModified>"
        b"<ETag>&quot;0cc175b9c0f1b6a831c399e269772661&quot;</ETag><Size>1</Size>"
        b"<StorageClass>STANDARD</StorageClass></Contents></ListBucketResult>"
    )
    page = parse_listing(v2)
    assert (page.name, page.prefix, page.version, page.truncated, page.next_token) == (
        "b",
        "d/",
        2,
        True,
        "abc",
    )
    [obj] = page.objects
    assert obj.key == "d/a & b.txt" and obj.size == 1
    assert obj.etag == "0cc175b9c0f1b6a831c399e269772661"
    assert obj.last_modified == "2024-05-01T10:00:00Z"
    v1 = b"<ListBucketResult><Name>b</Name><IsTruncated>false</IsTruncated></ListBucketResult>"
    assert parse_listing(v1).version == 1
    assert looks_like_listing(v2) and looks_like_listing(v1)
    assert not looks_like_listing(b"<?xml version='1.0'?><rss/>")
    with pytest.raises(NotAListing):
        parse_listing(b"<html><body>hello</body></html>")
    with pytest.raises(NotAListing):
        parse_listing(b"not xml at all")
    error = parse_error(b"<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>")
    assert error is not None and error.code == "AccessDenied"


def test_checksum_helpers() -> None:
    assert md5_etag("0CC175B9C0F1B6A831C399E269772661") == "0cc175b9c0f1b6a831c399e269772661"
    assert md5_etag("0123456789abcdef0123456789abcdef-2") is None
    assert md5_etag(None) is None
    assert iso_time("2024-05-01T10:00:00Z") == "2024-05-01T10:00:00Z"
    assert iso_time("yesterday") is None


# --- capture --------------------------------------------------------------------------


def test_bucket_path_style_with_pages(tmp_path: Path, server: str, config: S3Config) -> None:
    events: list[dict[str, Any]] = []
    project = write_project(tmp_path, f"{server}/public/", "    page_size: 2\n")
    result = run(project, tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None and result.manifest
    bagit.Bag(str(capture)).validate()
    manifest = result.manifest
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    assert manifest["status"] == "complete"
    coverage = manifest["coverage"]
    assert (coverage["bucket"], coverage["style"], coverage["listing_version"]) == (
        "public",
        "path",
        2,
    )
    assert coverage["listing_pages"] == 4 and coverage["keys_listed"] == 8
    assert {"reason": "folder_marker", "count": 1} in coverage["skipped"]
    assert {"reason": "archived_storage_class", "count": 1} in coverage["skipped"]
    assert files_of(capture) == SAVED

    found = entities(capture)
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in found:
        validator.validate(entity)
    folders = {e["extra"]["prefix"]: e for e in found if e["kind"] == "folder"}
    assert set(folders) == {"", "data/", "data/2024/", "data/2023/", "big/", "media/"}
    assert folders[""]["title"] == "public" and folders[""]["parent_id"] is None
    files = {e["extra"]["key"]: e for e in found if e["kind"] == "file"}
    report = files["data/2024/отчёт 2024.pdf"]
    assert report["parent_id"] == folders["data/2024/"]["id"]
    assert folders["data/2024/"]["parent_id"] == folders["data/"]["id"]
    assert report["url"] == f"{server}{object_path('public', 'data/2024/отчёт 2024.pdf')}"
    assert report["file"]["checksum_match"] is True
    assert report["file"]["source_checksums"] == {
        "md5": hashlib.md5(PDF, usedforsecurity=False).hexdigest()
    }
    assert report["created_at"] == "2024-05-01T10:00:00Z"
    multipart = files["big/multipart.bin"]
    assert multipart["file"]["checksum_match"] is None
    assert multipart["extra"]["etag"].endswith("-2")

    records = warc_records(capture)
    responses = {uri: body for kind, uri, body in records if kind == "response"}
    assert responses[report["url"]] == PDF
    listings = [uri for uri in responses if "list-type=2" in uri]
    assert len(listings) == 5  # one key to find the bucket, then four pages of two
    assert any("continuation-token=" in uri for uri in listings)
    skipped = (capture / "data" / "logs" / "skipped.tsv").read_text(encoding="utf-8")
    assert "archive/cold.zip\t" in skipped and "skipped:archived_storage_class" in skipped
    # archived objects are never requested
    assert not any("cold.zip" in path for path in config.requests)
    assert events[-1]["event"] == "finished" and events[-1]["exit_code"] == 0


def test_prefix_link(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path, f"{server}/public/data/2024/"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert files_of(result.capture_dir) == {"report.csv": CSV, "отчёт 2024.pdf": PDF}
    assert result.manifest["coverage"]["prefix"] == "data/2024/"
    root = next(e for e in entities(result.capture_dir) if e["kind"] == "folder")
    assert root["title"] == "2024"


def test_virtual_hosted_bucket(tmp_path: Path, server: str) -> None:
    port = server.rsplit(":", 1)[1]
    network = "  host_overrides:\n    public.s3.example.test: 127.0.0.1\n"
    url = f"http://public.s3.example.test:{port}/data/"
    result = run(write_project(tmp_path, url, "", network), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert result.manifest["coverage"]["style"] == "virtual"
    assert set(files_of(result.capture_dir)) == {
        "2024/report.csv",
        "2024/отчёт 2024.pdf",
        "2023/old.csv",
    }


def test_v1_only_server(tmp_path: Path, config: S3Config) -> None:
    config.v1_only = True
    with serve_s3(config) as server:
        project = write_project(tmp_path, f"{server}/public/", "    page_size: 3\n")
        result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert result.manifest["coverage"]["listing_version"] == 1
    assert files_of(result.capture_dir) == SAVED
    assert any("marker=" in path for path in config.requests)


def test_closed_listing(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path, f"{server}/closed/"), tmp_path / "storage")
    assert result.exit_code == 4
    assert result.message and "file.http" in result.message


def test_missing_bucket(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path, f"{server}/nothing/"), tmp_path / "storage")
    assert result.exit_code == 8
    captures = Storage(tmp_path / "storage").project_dir("default", "bucket") / "captures"
    assert not captures.exists() or not any(captures.iterdir())


def test_refused_connection_is_unavailable(tmp_path: Path, refused_port: int) -> None:
    """FR-JOB-07: a server that refuses the connection is exit code 8."""
    storage = tmp_path / "storage"
    result = run(write_project(tmp_path, f"http://127.0.0.1:{refused_port}/public/"), storage)
    assert result.exit_code == 8
    assert result.message and "connection refused" in result.message
    captures = Storage(storage).project_dir("default", "bucket") / "captures"
    assert not captures.exists() or not any(captures.iterdir())


def test_private_objects_make_the_capture_partial(tmp_path: Path, config: S3Config) -> None:
    """A public listing of private objects: the listing is kept, the run is partial."""
    config.private = {"public"}
    with serve_s3(config) as server:
        result = run(write_project(tmp_path, f"{server}/public/"), tmp_path / "storage")
    assert result.exit_code == 3, result.message
    assert result.message and "no object was saved" in result.message
    assert result.capture_dir and result.manifest
    assert result.manifest["status"] == "partial"
    coverage = result.manifest["coverage"]
    assert coverage["complete"] is False
    assert {"reason": "failed:http_403_AccessDenied", "count": 6} in coverage["skipped"]
    assert files_of(result.capture_dir) == {}
    assert {e["kind"] for e in entities(result.capture_dir)} == {"folder"}


def test_checksum_mismatch(tmp_path: Path, config: S3Config) -> None:
    config.buckets["public"]["readme.txt"].etag = "ffffffffffffffffffffffffffffffff"
    with serve_s3(config) as server:
        result = run(write_project(tmp_path, f"{server}/public/"), tmp_path / "storage")
    assert result.exit_code == 5
    assert result.capture_dir and result.manifest
    assert result.manifest["coverage"]["checksum_mismatches"] == 1
    readme = next(e for e in entities(result.capture_dir) if e["title"] == "readme.txt")
    assert readme["file"]["checksum_match"] is False
    assert files_of(result.capture_dir)["readme.txt"] == b"Open data bucket\n"


def test_slow_down_is_retried(tmp_path: Path, config: S3Config) -> None:
    config.slow_down_once = True
    events: list[dict[str, Any]] = []
    with serve_s3(config) as server:
        result = run(write_project(tmp_path, f"{server}/public/"), tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    assert any(e["event"] == "wait" for e in events)


def test_filters(tmp_path: Path, server: str) -> None:
    options = (
        "    exclude: [media/*]\n"
        '    include: ["data/*", "big/*", "*.txt"]\n'
        "    skip_types: [.pdf]\n"
        "    max_file_bytes: 50KB\n"
    )
    result = run(write_project(tmp_path, f"{server}/public/", options), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert set(files_of(result.capture_dir)) == {
        "readme.txt",
        "data/2024/report.csv",
        "data/2023/old.csv",
    }
    reasons = {item["reason"] for item in result.manifest["coverage"]["skipped"]}
    assert {"exclude", "skip_type:.pdf", "max_file_bytes"} <= reasons


def test_max_files_is_partial(tmp_path: Path, server: str) -> None:
    project = write_project(tmp_path, f"{server}/public/", "    max_files: 2\n    page_size: 2\n")
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 3
    assert result.manifest and result.capture_dir
    assert result.manifest["coverage"]["stopped_by"] == "max_files"
    assert len(files_of(result.capture_dir)) == 2


def test_files_only_policy(tmp_path: Path, server: str) -> None:
    project = write_project(
        tmp_path, f"{server}/public/data/2023/", "    payload_policy: files-only\n"
    )
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert files_of(result.capture_dir) == {"old.csv": b"old"}
    records = warc_records(result.capture_dir)
    assert not any(kind == "response" and uri.endswith("old.csv") for kind, uri, _ in records)
    [metadata] = [body for kind, _, body in records if kind == "metadata"]
    assert b"payload-stored-at: data/files/old.csv" in metadata


def test_interrupted_capture_resumes(
    tmp_path: Path, server: str, config: S3Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = tmp_path / "storage"
    project = write_project(tmp_path, f"{server}/public/", "    page_size: 2\n")
    original = s3_storage.S3Crawl._save
    calls = {"n": 0}

    async def failing_save(self: Any, item: Any, url: str, captured: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("power cut")
        await original(self, item, url, captured)

    monkeypatch.setattr(s3_storage.S3Crawl, "_save", failing_save)
    with pytest.raises(RuntimeError, match="power cut"):
        run(project, storage)
    monkeypatch.undo()
    captures = Storage(storage).project_dir("default", "bucket") / "captures"
    assert len(list(captures.glob("*.partial"))) == 1

    config.requests.clear()
    result = run(project, storage)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert files_of(result.capture_dir) == SAVED
    assert not list(captures.glob("*.partial"))
    # the two objects saved before the stop are not fetched again
    fetched = [p for p in config.requests if "list-type" not in p]
    assert len(fetched) == len(SAVED) - 2
    # the listing goes on from where it stopped instead of starting over
    assert not any("list-type" in p and "max-keys=1&" in p for p in config.requests)
    bagit.Bag(str(result.capture_dir)).validate()


def test_dry_run(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path, f"{server}/public/"), tmp_path / "storage", dry_run=True)
    assert result.exit_code == 0
    assert result.plan is not None
    assert result.plan["bucket"] == "public"
    # the folder marker and the Glacier object are listed but never downloaded
    assert result.plan["estimate"]["files"] == len(SAVED)
    assert result.plan["estimate"]["bytes"] == sum(len(body) for body in SAVED.values())
    assert result.plan["listing"] == {"pages_read": 1, "keys_listed": 8, "complete": True}
    assert {item["reason"] for item in result.plan["skipped"]} == {
        "folder_marker",
        "archived_storage_class",
    }
    assert not (tmp_path / "storage").exists()


def test_fr_cli_04_dry_run_estimate_applies_filters(tmp_path: Path, server: str) -> None:
    options = (
        "    exclude: [media/*]\n"
        '    include: ["data/*", "big/*", "*.txt"]\n'
        "    skip_types: [.pdf]\n"
        "    max_file_bytes: 50KB\n"
    )
    project = write_project(tmp_path, f"{server}/public/", options)
    plan = run(project, tmp_path / "storage", dry_run=True).plan
    assert plan is not None
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.manifest
    # the plan counts exactly what the run saves
    assert plan["estimate"]["files"] == result.manifest["stats"]["files"] == 3
    assert plan["estimate"]["bytes"] == result.manifest["stats"]["bytes"]
    assert {item["reason"] for item in plan["skipped"]} == {
        item["reason"] for item in result.manifest["coverage"]["skipped"]
    }


def test_fr_cli_04_dry_run_estimate_of_a_large_bucket(tmp_path: Path) -> None:
    # the agent skill eval s3-bucket-large: terabytes of scans, a few small tables wanted
    bucket = {f"data/{n:02}.csv": S3Object(b"a,b\n1,2\n") for n in range(50)}
    bucket |= {f"scans/{n:04}.tif": S3Object(b"II*\x00", size=1_600_000_000) for n in range(5000)}
    with serve_s3(S3Config({"scans": bucket})) as url:
        filtered = write_project(
            tmp_path, f"{url}/scans/", '    include: ["*.csv"]\n    max_total_bytes: 20GB\n'
        )
        plan = run(filtered, tmp_path / "storage", dry_run=True).plan
        capped = write_project(tmp_path, f"{url}/scans/", "    max_total_bytes: 20GB\n", name="all")
        capped_plan = run(capped, tmp_path / "storage", dry_run=True).plan
    assert plan is not None and capped_plan is not None
    estimate = plan["estimate"]
    assert estimate["files"] is None and estimate["bytes"] is None
    assert estimate["files_at_least"] == 50
    assert estimate["bytes_at_least"] == 400
    assert plan["listing"] == {"pages_read": 3, "keys_listed": 3000, "complete": False}
    assert plan["skipped"] == [{"reason": "include", "count": 2950}]
    assert any("covers only the 3 listing pages read" in w for w in plan["warnings"])
    assert not any("max_total_bytes" in w for w in plan["warnings"])
    # without the filter the lower bound passes the cap, and the plan says the run stops there
    assert capped_plan["estimate"]["bytes_at_least"] == 2950 * 1_600_000_000 + 400
    assert any("stops after max_total_bytes" in w for w in capped_plan["warnings"])


# --- detection ------------------------------------------------------------------------


def test_detect_bucket(server: str) -> None:
    result = detect_sync(f"{server}/public/data/2024/")  # no such key: an S3 error answer
    first = result["candidates"][0]
    assert first["resource_type"] == "storage.s3" and first["scope"] == "folder"
    assert first["attributes"]["bucket"] == "public"
    assert first["attributes"]["prefix"] == "data/2024/"
    recommended = [s["strategy_id"] for s in first["strategies"] if s["recommended"]]
    assert recommended == ["storage.s3.public"]


def test_detect_bucket_root_is_not_a_file(server: str) -> None:
    """The root answers with the listing XML: one candidate, the bucket, not a file."""
    result = detect_sync(f"{server}/public/")
    assert [c["resource_type"] for c in result["candidates"]] == ["storage.s3"]


def test_detect_folder_marker(server: str) -> None:
    """``data/`` is an empty object made by a console: the prefix is still a bucket folder."""
    result = detect_sync(f"{server}/public/data/")
    [bucket] = [c for c in result["candidates"] if c["resource_type"] == "storage.s3"]
    assert bucket["attributes"]["prefix"] == "data/"


def test_detect_object_is_not_a_bucket(server: str) -> None:
    result = detect_sync(f"{server}/public/readme.txt")
    assert all(c["resource_type"] != "storage.s3" for c in result["candidates"])


def test_detect_closed_bucket(server: str) -> None:
    result = detect_sync(f"{server}/closed/")
    assert all(c["resource_type"] != "storage.s3" for c in result["candidates"])
