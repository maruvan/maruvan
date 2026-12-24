"""Strategy ``cloud.yandex_disk.public``: listing over the public API, ydiskarc, checks (AC-09)."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import bagit
import httpx
import pytest
from jsonschema import Draft202012Validator
from warcio.archiveiterator import ArchiveIterator

import maruvan_schemas
from maruvan_core.detect import detect_sync
from maruvan_core.errors import UsageError
from maruvan_core.events import Emitter
from maruvan_core.http import HttpSession
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import Storage
from maruvan_core.view import export_view
from maruvan_strategies.yandex_disk import api as yd_api
from maruvan_strategies.yandex_disk import storage as yd_storage
from maruvan_strategies.yandex_disk.api import PublicApi, item_url, public_link
from maruvan_strategies.yandex_disk.ydiskarc import tool_link
from tool_fixture import path_without
from yandex_disk_server import PublicResource, YandexConfig, install_ydiskarc, serve_yandex

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake ydiskarc is a script")

LINK = "https://disk.yandex.ru/d/AbCdEf123"
FILE_LINK = "https://disk.yandex.ru/i/OneFile99"
README = b"Shared folder of the project\n"
REPORT = b"%PDF-1.4 report " * 40
PHOTO = b"\xff\xd8\xff\xe0JFIF" + b"\x00" * 300
BIG = bytes(range(256)) * 300
ORDER = b"single file body"

SAVED = {
    "readme.txt": README,
    "big.bin": BIG,
    "Документы/отчёт 2024.pdf": REPORT,
    "Документы/notes.txt": b"notes",
    "photos/2024/a.jpg": PHOTO,
}


def make_tree() -> dict[str, Any]:
    return {
        "readme.txt": README,
        "big.bin": BIG,
        "Документы": {"отчёт 2024.pdf": REPORT, "notes.txt": b"notes"},
        "photos": {"2024": {"a.jpg": PHOTO}},
    }


def md5(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def config() -> YandexConfig:
    return YandexConfig(
        {
            LINK: PublicResource(make_tree()),
            FILE_LINK: PublicResource(ORDER, name="Приказ №1.pdf"),
        }
    )


@pytest.fixture
def tool_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The fake ydiskarc on ``PATH``; returns the file where it logs its arguments."""
    install_ydiskarc(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{path_without('ydiskarc')}")
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tmp_path / "tools"))
    log = tmp_path / "ydiskarc-args.jsonl"
    monkeypatch.setenv("FAKE_YDISKARC_ARGS", str(log))
    return log


@pytest.fixture
def server(config: YandexConfig, tool_log: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    with serve_yandex(config) as api:
        monkeypatch.setattr(PublicApi, "base", api)
        monkeypatch.setenv("FAKE_YDISKARC_API", api)
        yield api


def write_project(directory: Path, url: str, options: str = "", name: str = "disk") -> Path:
    path = directory / f"{name}.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\n'
        f"name: {name}\ntitle: Public folder\ndescription: A public Yandex Disk folder.\n"
        f"target:\n  url: {url}\n"
        "network:\n  per_host_rps: 500\n"
        "strategy:\n  id: cloud.yandex_disk.public\n"
        + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def run(path: Path, storage: Path, **kwargs: Any) -> RunResult:
    return run_project(
        RunRequest(path=path, storage_root=storage, events=Emitter(), http_backoff=0.0, **kwargs)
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


def warc_records(capture: Path) -> list[tuple[str, str, list[tuple[str, str]], bytes]]:
    records = []
    for warc in sorted((capture / "data" / "api").glob("yadisk-api-*.warc.gz")):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                headers = record.http_headers.headers if record.http_headers else []
                records.append(
                    (
                        record.rec_type,
                        record.rec_headers.get_header("WARC-Target-URI") or "",
                        headers,
                        record.content_stream().read(),
                    )
                )
    return records


def tool_calls(log: Path) -> list[list[str]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


# --- links ---------------------------------------------------------------------------------


def test_public_links() -> None:
    assert public_link("https://disk.yandex.ru/d/AbC") == "https://disk.yandex.ru/d/AbC"
    assert public_link("https://disk.yandex.com/i/XyZ/#x") == "https://disk.yandex.com/i/XyZ"
    assert public_link("https://yadi.sk/d/Qw-12") == "https://yadi.sk/d/Qw-12"
    assert public_link("https://disk.360.yandex.ru/d/AbC") == "https://disk.360.yandex.ru/d/AbC"
    with pytest.raises(UsageError, match="inside a public folder"):
        public_link("https://disk.yandex.ru/d/AbC/Документы")
    for bad in (
        "https://example.org/d/AbC",
        "https://360.yandex.ru/d/AbC",
        "https://disk.360.yandex.ru.example.org/d/AbC",
        "https://disk.yandex.ru/client/disk",
        "ftp://yadi.sk/x",
    ):
        with pytest.raises(UsageError):
            public_link(bad)
    assert item_url(LINK, "/") == LINK
    assert item_url(LINK, "/Документы/a b.pdf") == (
        LINK + "/%D0%94%D0%BE%D0%BA%D1%83%D0%BC%D0%B5%D0%BD%D1%82%D1%8B/a%20b.pdf"
    )


@pytest.mark.parametrize(
    ("link", "given"),
    [
        ("https://disk.yandex.ru/d/AbC", "https://disk.yandex.ru/d/AbC"),
        ("https://disk.yandex.com/i/XyZ", "https://disk.yandex.com/i/XyZ"),
        ("https://disk.360.yandex.ru/d/AbC", "https://disk.yandex.ru/d/AbC"),
        ("https://disk.yandex.kz/i/XyZ", "https://disk.yandex.ru/i/XyZ"),
        ("https://yadi.sk/d/Qw-12", "https://disk.yandex.ru/d/Qw-12"),
        ("https://yadi.sk/x", "https://yadi.sk/x"),  # no key to carry over
    ],
)
def test_link_for_ydiskarc(link: str, given: str) -> None:
    assert tool_link(link) == given


# --- capture -------------------------------------------------------------------------------


def test_ac_09_public_folder(
    tmp_path: Path, server: str, config: YandexConfig, tool_log: Path
) -> None:
    result = run(write_project(tmp_path, LINK), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None and result.manifest
    bagit.Bag(str(capture)).validate()
    manifest = result.manifest
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    assert manifest["status"] == "complete"
    assert {"name": "ydiskarc", "version": "1.1.0"} in manifest["software"]
    assert manifest["coverage"]["listed"] == {
        "folders": 4,
        "files": 5,
        "bytes": sum(len(v) for v in SAVED.values()),
    }
    assert manifest["stats"]["files"] == 5 and manifest["stats"]["folders"] == 4
    assert files_of(capture) == SAVED

    # native output of ydiskarc: one _metadata.json per folder, files moved to data/files/
    raw = capture / "data" / "raw" / "ydiskarc"
    native = sorted(p.relative_to(raw).as_posix() for p in raw.rglob("*") if p.is_file())
    assert native == [
        "_metadata.json",
        "photos/2024/_metadata.json",
        "photos/_metadata.json",
        "Документы/_metadata.json",
    ]
    [call] = tool_calls(tool_log)
    assert call[:2] == ["sync", LINK] and "--update" not in call and "--nofiles" not in call
    artifacts = {a["path"]: a["role"] for a in manifest["artifacts"]}
    assert artifacts["data/files/Документы/отчёт 2024.pdf"] == "file"
    assert artifacts["data/raw/ydiskarc/_metadata.json"] == "raw"
    assert artifacts["data/logs/ydiskarc.log"] == "log"

    found = entities(capture)
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in found:
        validator.validate(entity)
    by_title = {e["title"]: e for e in found}
    root, docs, report = by_title["Архив"], by_title["Документы"], by_title["отчёт 2024.pdf"]
    assert root["kind"] == "folder" and root["parent_id"] is None and root["url"] == LINK
    assert docs["parent_id"] == root["id"] and report["parent_id"] == docs["id"]
    assert by_title["a.jpg"]["parent_id"] == by_title["2024"]["id"]
    assert report["created_at"] == "2024-05-01T10:00:00+00:00"
    assert report["file"]["path"] == "data/files/Документы/отчёт 2024.pdf"
    assert report["file"]["checksum_match"] is True
    assert report["file"]["source_checksums"] == {"md5": md5(REPORT), "sha256": sha256(REPORT)}
    assert report["content_hash"] == f"sha256:{sha256(REPORT)}"
    assert report["native_id"].startswith(f"{LINK}#resource_id=")
    assert report["extra"]["ydiskarc_metadata"] == "data/raw/ydiskarc/Документы/_metadata.json"
    assert root["extra"]["items_total"] == 4

    # the API answers and the file bodies are in WARC; no request carries a token
    records = warc_records(capture)
    requests = [r for r in records if r[0] == "request"]
    assert len(requests) == 4  # one listing per folder
    assert all(k.lower() != "authorization" for r in requests for k, _ in r[2])
    resources = {r[1]: r[3] for r in records if r[0] == "resource"}
    assert resources[report["url"]] == REPORT
    assert report["raw_ref"]["locator"] and report["raw_ref"]["artifact"].startswith(
        "data/api/yadisk-api-"
    )

    inventory = [
        json.loads(line)
        for line in (capture / "data" / "raw" / "yadisk" / "inventory.jsonl")
        .read_text()
        .splitlines()
    ]
    assert len(inventory) == 9
    row = next(r for r in inventory if r["path"] == "/Документы/отчёт 2024.pdf")
    assert row["state"] == "saved" and row["checksum_match"] is True
    assert row["computed_sha256"] == row["sha256"] == sha256(REPORT)
    assert all("Authorization" not in line for line in config.requests)


def test_listing_pages_through_large_folders(
    tmp_path: Path, server: str, config: YandexConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(yd_api, "PAGE_SIZE", 2)
    result = run(write_project(tmp_path, LINK), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and files_of(result.capture_dir) == SAVED
    listings = [
        json.loads(line.split(" ", 2)[2])
        for line in config.requests
        if line.startswith("GET /v1/disk/public/resources ") and '"limit": "2"' in line
    ]
    assert {"offset": "2", "limit": "2", "public_key": LINK} in listings  # the second page


def test_files_beyond_the_tool_limit_are_reported(
    tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ydiskarc 1.1 asks one page of 1000 items per folder: shown here with a page of 2
    monkeypatch.setenv("FAKE_YDISKARC_LIMIT", "2")
    monkeypatch.setattr(yd_storage, "TOOL_LIST_LIMIT", 2)
    result = run(write_project(tmp_path, LINK), tmp_path / "storage")
    assert result.exit_code == 3, result.message
    assert result.capture_dir and result.manifest
    assert set(files_of(result.capture_dir)) == {"readme.txt", "big.bin"}
    assert result.manifest["coverage"]["complete"] is False
    assert {"reason": "not_downloaded", "count": 3} in result.manifest["coverage"]["skipped"]
    assert result.message and "first 2 items of a folder" in result.message
    log = (result.capture_dir / "data" / "logs" / "skipped.tsv").read_text(encoding="utf-8")
    assert "/photos/2024/a.jpg" in log and "not_downloaded" in log


def test_a_file_ydiskarc_could_not_save(tmp_path: Path, server: str, config: YandexConfig) -> None:
    config.resources[LINK].broken_downloads.add("/photos/2024/a.jpg")
    result = run(write_project(tmp_path, LINK), tmp_path / "storage")
    assert result.exit_code == 3, result.message  # ydiskarc exits 0 and logs the error
    assert result.capture_dir and result.manifest
    assert "photos/2024/a.jpg" not in files_of(result.capture_dir)
    photo = next(e for e in entities(result.capture_dir) if e["title"] == "a.jpg")
    assert photo["file"] is None and photo["extra"]["state"] == "not_downloaded"
    assert photo["content_hash"] == f"sha256:{sha256(PHOTO)}"  # the API sha256
    assert "ydiskarc did not save 1 of 5 files" in (result.message or "")
    log = (result.capture_dir / "data" / "logs" / "ydiskarc.log").read_text(encoding="utf-8")
    assert "a.jpg" in log and "404" in log


def test_checksum_mismatch(tmp_path: Path, server: str, config: YandexConfig) -> None:
    config.resources[LINK].checksums["/big.bin"] = {"md5": "0" * 32}
    result = run(write_project(tmp_path, LINK), tmp_path / "storage")
    assert result.exit_code == 5
    assert result.manifest and result.manifest["coverage"]["checksum_mismatches"] == 1
    assert result.capture_dir
    big = next(e for e in entities(result.capture_dir) if e["title"] == "big.bin")
    assert big["file"]["checksum_match"] is False

    result = run(
        write_project(tmp_path, LINK, "    verify_checksums: false\n", name="unchecked"),
        tmp_path / "storage",
    )
    assert result.exit_code == 0, result.message


def test_public_file(tmp_path: Path, server: str, tool_log: Path) -> None:
    result = run(write_project(tmp_path, FILE_LINK), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert result.manifest["coverage"]["start"] == "file"
    assert files_of(result.capture_dir) == {"Приказ №1.pdf": ORDER}
    [call] = tool_calls(tool_log)
    assert call[:2] == ["full", FILE_LINK]
    assert call[call.index("-f") + 1] == "Приказ №1.pdf" and "-m" in call
    assert (result.capture_dir / "data" / "raw" / "ydiskarc" / "_metadata.json").is_file()
    [entity] = entities(result.capture_dir)
    assert entity["kind"] == "file" and entity["parent_id"] is None
    assert entity["title"] == "Приказ №1.pdf" and entity["file"]["checksum_match"] is True


@pytest.mark.parametrize(
    "link",
    [
        "https://disk.360.yandex.ru/d/AbCdEf123",
        "https://yadi.sk/d/AbCdEf123",
        "https://disk.360.yandex.ru/i/OneFile99",
    ],
)
def test_link_of_another_host(tmp_path: Path, server: str, tool_log: Path, link: str) -> None:
    # ydiskarc refuses these hosts: it gets the link of disk.yandex.ru, the capture keeps its own
    result = run(write_project(tmp_path, link), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    folder = "/d/" in link
    assert files_of(result.capture_dir) == (SAVED if folder else {"Приказ №1.pdf": ORDER})
    [call] = tool_calls(tool_log)
    assert call[:2] == (["sync", LINK] if folder else ["full", FILE_LINK])
    root = next(e for e in entities(result.capture_dir) if e["parent_id"] is None)
    assert root["url"] == link


def test_metadata_only(tmp_path: Path, server: str, tool_log: Path) -> None:
    project = write_project(tmp_path, LINK, "    metadata_only: true\n")
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert files_of(result.capture_dir) == {}
    [call] = tool_calls(tool_log)
    assert "--nofiles" in call
    found = entities(result.capture_dir)
    assert len(found) == 9 and all(e["file"] is None for e in found)
    assert {e["extra"].get("state") for e in found if e["kind"] == "file"} == {"metadata_only"}

    tool_log.unlink()
    single = write_project(tmp_path, FILE_LINK, "    metadata_only: true\n", name="one")
    result = run(single, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert tool_calls(tool_log) == []  # the API answer is all there is to save


@pytest.mark.parametrize("policy", ["files-only", "warc-only"])
def test_payload_policy(tmp_path: Path, server: str, policy: str) -> None:
    project = write_project(tmp_path, LINK, f"    payload_policy: {policy}\n")
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture
    records = warc_records(capture)
    resources = {uri: body for kind, uri, _, body in records if kind == "resource"}
    metadata = [body for kind, _, _, body in records if kind == "metadata"]
    report = next(e for e in entities(capture) if e["title"] == "отчёт 2024.pdf")
    if policy == "files-only":
        assert files_of(capture) == SAVED and resources == {}
        assert any(b"payload-stored-at: data/files/" in m for m in metadata)
        assert report["file"]["path"] == "data/files/Документы/отчёт 2024.pdf"
    else:
        assert files_of(capture) == {}
        assert resources[report["url"]] == REPORT and report["file"] is None
        raw = capture / "data" / "raw" / "ydiskarc"
        assert not [p for p in raw.rglob("*") if p.is_file() and p.name != "_metadata.json"]
    assert any(f"payload-sha256: {sha256(REPORT)}".encode() in m for m in metadata)


def test_missing_resource(tmp_path: Path, server: str, tool_log: Path) -> None:
    project = write_project(tmp_path, "https://disk.yandex.ru/d/Missing000")
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 8
    assert result.message and "DiskNotFoundError" in result.message
    assert tool_calls(tool_log) == []


def test_missing_tool_is_never_installed(
    tmp_path: Path, config: YandexConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", path_without("ydiskarc"))
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tmp_path / "tools"))
    result = run(write_project(tmp_path, LINK), tmp_path / "storage")
    assert result.exit_code == 4
    assert result.message and "ydiskarc is not installed" in result.message
    assert "uv tool install ydiskarc" in result.message
    assert "maruvan tools status" in result.message
    assert not (tmp_path / "tools").exists()


def test_interrupted_capture_resumes(
    tmp_path: Path,
    server: str,
    config: YandexConfig,
    tool_log: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = tmp_path / "storage"
    project = write_project(tmp_path, LINK)
    # ydiskarc saves two files, cuts the third and dies; Maruvan is stopped after it
    monkeypatch.setenv("FAKE_YDISKARC_STOP_AFTER", "2")

    def power_cut(self: Any, listing: Any, result: Any) -> Any:
        raise RuntimeError("power cut")

    monkeypatch.setattr(yd_storage.YandexDiskCapture, "_check", power_cut)
    with pytest.raises(RuntimeError, match="power cut"):
        run(project, storage)
    monkeypatch.undo()
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{path_without('ydiskarc')}")
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tmp_path / "tools"))
    monkeypatch.setenv("FAKE_YDISKARC_ARGS", str(tool_log))
    monkeypatch.setenv("FAKE_YDISKARC_API", server)
    monkeypatch.setattr(PublicApi, "base", server)
    captures = Storage(storage).project_dir("default", "disk") / "captures"
    assert len(list(captures.glob("*.partial"))) == 1

    config.requests.clear()
    result = run(project, storage)
    assert result.exit_code == 0, result.message
    assert result.capture_dir and files_of(result.capture_dir) == SAVED
    first, second = tool_calls(tool_log)
    assert "--update" not in first and "--update" in second
    downloads = [line for line in config.requests if line.startswith("GET /dl ")]
    assert len(downloads) == len(SAVED) - 2  # saved files are not fetched again
    listings = [line for line in config.requests if line.startswith("GET /v1/") and "limit" in line]
    assert all("1000" in line for line in listings)  # only ydiskarc lists; Maruvan kept its own
    bagit.Bag(str(result.capture_dir)).validate()


def test_dry_run(tmp_path: Path, server: str, tool_log: Path) -> None:
    result = run(write_project(tmp_path, LINK), tmp_path / "storage", dry_run=True)
    assert result.exit_code == 0
    assert result.plan is not None
    assert result.plan["kind"] == "folder" and result.plan["title"] == "Архив"
    assert result.plan["top_level"] == {
        "items": 4,
        "files": 2,
        "folders": 2,
        "bytes": len(README) + len(BIG),
    }
    assert tool_calls(tool_log) == [] and not (tmp_path / "storage").exists()


def test_capture_renders_in_the_html_view(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path, LINK), tmp_path / "storage")
    assert result.capture_dir
    out = tmp_path / "view"
    view = export_view(result.capture_dir, out)
    assert view.files == 5
    pages = "".join(p.read_text(encoding="utf-8") for p in out.glob("*.html"))
    assert "отчёт 2024.pdf" in pages and "Документы" in pages
    assert (out / "data" / "files" / "Документы" / "отчёт 2024.pdf").read_bytes() == REPORT


# --- detection ---------------------------------------------------------------------------


def test_detect_recommends_the_strategy() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "cloud-api.yandex.net":
            assert "authorization" not in request.headers
            body = {"type": "dir", "name": "Отчёты", "_embedded": {"total": 7, "items": []}}
            return httpx.Response(200, json=body)
        return httpx.Response(200, html="<html><title>Яндекс Диск</title></html>")

    session = HttpSession(user_agent="test", transport=httpx.MockTransport(handler), retries=0)
    result = detect_sync(LINK, http=session)
    first = result["candidates"][0]
    assert first["resource_type"] == "cloud.yandex_disk"
    [assessment] = first["strategies"]
    assert assessment["strategy_id"] == "cloud.yandex_disk.public" and assessment["recommended"]
    assert assessment["requires"] == ["tool:ydiskarc"]
    assert assessment["estimate"] == {"top_level_items": 7}


def test_assessment_of_an_unavailable_link() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "cloud-api.yandex.net":
            return httpx.Response(404, json={"error": "DiskNotFoundError"})
        return httpx.Response(404, html="<html></html>")

    session = HttpSession(user_agent="test", transport=httpx.MockTransport(handler), retries=0)
    first = detect_sync(LINK, http=session)["candidates"][0]
    assert first["access"] == {"level": "unavailable"}
    assert first["strategies"][0]["warnings"]
