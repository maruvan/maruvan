"""Strategy ``cloud.gdrive.public``: links, pages, web and API modes, access, resume, detection."""

from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import bagit
import httpx
import pytest
from jsonschema import Draft202012Validator
from warcio.archiveiterator import ArchiveIterator

import maruvan_schemas
from gdrive_server import API_KEY, DriveConfig, Node, drive_endpoints, folder, serve_drive
from maruvan_core.credentials import CredentialStore
from maruvan_core.detect import detect_sync
from maruvan_core.events import Emitter
from maruvan_core.export import export_capture
from maruvan_core.http import HttpSession
from maruvan_core.normalize import normalize_capture
from maruvan_core.registry import discover_normalizers
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import Storage
from maruvan_strategies.gdrive import links
from maruvan_strategies.gdrive import storage as gd_storage
from maruvan_strategies.gdrive.entities import disposition_name, join_errors, split_errors
from maruvan_strategies.gdrive.links import DriveLink, Endpoints, kind_of_mime
from maruvan_strategies.gdrive.pages import (
    parse_api_error,
    parse_download_page,
    parse_folder_view,
)
from maruvan_strategies.gdrive.storage import CloudGdrivePublicOptions

ROOT = "1RootFolder000"
README = b"Public folder of the project\n"
REPORT = b"%PDF-1.4 large report " * 60
REPORT2 = b"%PDF-1.4 report 2024 " * 30
PHOTO = b"\xff\xd8\xff\xe0JFIF" + b"\x00" * 300
LINKED = b"a file reached by a shortcut\n"


def make_config() -> DriveConfig:
    target = Node("1TargetFile000", "linked.txt", body=LINKED, mime="text/plain")
    tree = folder(
        ROOT,
        "Архив проекта",
        Node("1ReadmeFile000", "readme.txt", body=README, mime="text/plain"),
        Node("1ReportFile000", "report.pdf", body=REPORT, mime="application/pdf", large=True),
        Node("1DocAAAAAAAAAA", "Протокол встречи", "document"),
        Node("1SheetAAAAAAAA", "Бюджет", "spreadsheet"),
        Node("1DrawAAAAAAAAA", "Схема", "drawing"),
        Node("1FormAAAAAAAAA", "Анкета", "form"),
        folder(
            "1SubFolder0000",
            "Отчёты",
            folder(
                "1Sub2024000000",
                "2024",
                Node("1PhotoFile0000", "photo.jpg", body=PHOTO, mime="image/jpeg"),
            ),
            Node("1Report2File00", "отчёт 2024.pdf", body=REPORT2, mime="application/pdf"),
            Node("1SlidesAAAAAAA", "Slides", "presentation"),
        ),
        Node("1PrivateFile00", "private.txt", body=b"secret", public=False),
        Node("1LockedFile000", "locked.bin", body=b"locked", no_download=True),
        Node("1Shortcut00000", "Ярлык", "shortcut", target=target.id),
    )
    return DriveConfig(tree, extra=[target])


SAVED_FILES = {
    "readme.txt": README,
    "report.pdf": REPORT,
    "Отчёты/2024/photo.jpg": PHOTO,
    "Отчёты/отчёт 2024.pdf": REPORT2,
    "linked.txt": LINKED,
}
EXPORTS = {
    "Протокол встречи.docx",
    "Протокол встречи.pdf",
    "Бюджет.xlsx",
    "Бюджет.pdf",
    "Схема.svg",
    "Схема.png",
    "Отчёты/Slides.pptx",
    "Отчёты/Slides.pdf",
}


@pytest.fixture
def config() -> DriveConfig:
    return make_config()


@pytest.fixture
def server(config: DriveConfig, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    with serve_drive(config) as url:
        monkeypatch.setattr(links, "ENDPOINTS", drive_endpoints(url))
        monkeypatch.setattr(gd_storage, "RATE_LIMIT_WAIT", 0.0)
        yield url


@pytest.fixture
def with_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    monkeypatch.setenv("MARUVAN_CRED_GOOGLE", API_KEY)
    monkeypatch.setenv("MARUVAN_CREDENTIALS_DIR", str(tmp_path / "credentials"))
    CredentialStore().bind_secret("api_key", "google", ["127.0.0.1"])
    return "  - api_key:google\n"


def write_project(
    directory: Path,
    url: str = f"https://drive.google.com/drive/folders/{ROOT}",
    options: str = "",
    *,
    name: str = "drive",
    credentials: str = "",
) -> Path:
    path = directory / f"{name}.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\n'
        f"name: {name}\ntitle: Drive folder\ndescription: A public Google Drive folder.\n"
        f"target:\n  url: {url}\n"
        + (f"credentials:\n{credentials}" if credentials else "")
        + "network:\n  per_host_rps: 500\n"
        "strategy:\n  id: cloud.gdrive.public\n" + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def run(
    path: Path, storage: Path, events: list[dict[str, Any]] | None = None, **kwargs: Any
) -> RunResult:
    emitter = Emitter(events.append if events is not None else None)
    return run_project(
        RunRequest(
            path=path,
            storage_root=storage,
            events=emitter,
            http_backoff=0.0,
            credentials_root=path.parent / "credentials",
            **kwargs,
        )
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
    for warc in sorted((capture / "data" / "api").glob("gdrive-*.warc.gz")):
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


def check_entities(found: list[dict[str, Any]]) -> None:
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in found:
        validator.validate(entity)
    ids = [e["id"] for e in found]
    assert len(ids) == len(set(ids))
    keys = [(e["kind"], e["native_id"]) for e in found]
    assert len(keys) == len(set(keys))


# --- links and pages ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://drive.google.com/drive/folders/1AbC_dEf-123?resourcekey=0-XyZ",
            DriveLink("1AbC_dEf-123", "folder", "0-XyZ"),
        ),
        ("https://drive.google.com/drive/u/1/folders/1AbC", DriveLink("1AbC", "folder")),
        ("https://drive.google.com/file/d/1FiLe/view?usp=sharing", DriveLink("1FiLe", "file")),
        ("https://drive.google.com/a/example.org/file/d/1FiLe/view", DriveLink("1FiLe", "file")),
        ("https://drive.google.com/uc?export=download&id=1FiLe", DriveLink("1FiLe", "file")),
        (
            "https://drive.usercontent.google.com/download?id=1FiLe&export=download",
            DriveLink("1FiLe", "file"),
        ),
        ("https://drive.google.com/open?id=1AnY", DriveLink("1AnY", "unknown")),
        ("https://docs.google.com/document/d/1DoC/edit", DriveLink("1DoC", "document")),
        ("https://docs.google.com/spreadsheets/u/0/d/1ShT/", DriveLink("1ShT", "spreadsheet")),
        ("https://docs.google.com/presentation/d/1SlD/pub", DriveLink("1SlD", "presentation")),
        ("https://docs.google.com/drawings/d/1DrW/edit", DriveLink("1DrW", "drawing")),
        ("https://docs.google.com/forms/d/1FrM/viewform", DriveLink("1FrM", "form")),
        ("https://docs.google.com/document/d/e/2PACX-1vR/pub", None),
        ("https://example.org/drive/folders/1AbC", None),
        ("https://drive.google.com/drive/my-drive", None),
    ],
)
def test_drive_links(url: str, expected: DriveLink | None) -> None:
    assert DriveLink.from_url(url) == expected


def test_endpoints_and_kinds() -> None:
    google = Endpoints()
    assert google.folder_view("1F", "0-k") == (
        "https://drive.google.com/embeddedfolderview?id=1F&resourcekey=0-k"
    )
    assert google.download("1F", None) == (
        "https://drive.usercontent.google.com/download?id=1F&export=download"
    )
    assert google.export("document", "1D", "docx", None) == (
        "https://docs.google.com/document/d/1D/export?format=docx"
    )
    assert google.export("presentation", "1P", "pptx", "0-k") == (
        "https://docs.google.com/presentation/d/1P/export/pptx?resourcekey=0-k"
    )
    assert google.export("drawing", "1W", "svg", None).endswith("/drawings/d/1W/export/svg")
    assert google.is_sign_in("https://accounts.google.com/v3/signin/identifier?x=1")
    assert not google.is_sign_in("https://drive.google.com/file/d/1F/view")
    assert DriveLink("1D", "document").web_url() == "https://docs.google.com/document/d/1D/edit"
    assert kind_of_mime("application/vnd.google-apps.folder") == "folder"
    assert kind_of_mime("application/vnd.google-apps.spreadsheet") == "spreadsheet"
    assert kind_of_mime("application/vnd.google-apps.site") == "google_other"
    assert kind_of_mime("application/vnd.google-apps.shortcut") == "shortcut"
    assert kind_of_mime("application/pdf") == "file"


def test_folder_view_page() -> None:
    page = parse_folder_view(
        "<html><head><title>gdown</title></head><body><div class='flip-entries'>"
        '<div class="flip-entry" id="entry-1Fold"><div class="flip-entry-info">'
        '<a href="https://drive.google.com/drive/folders/1Fold"><div class="flip-entry-title">'
        'deep_folder</div></a></div><div class="flip-entry-last-modified"><div>6/25/22</div>'
        '</div></div><div class="flip-entry" id="entry-1DoC"><div class="flip-entry-info">'
        '<a href="https://docs.google.com/document/d/1DoC/edit?usp=drive_web&amp;resourcekey=0-r">'
        '<div class="flip-entry-title">gdown.docx</div></a></div></div>'
        "</div></body></html>"
    )
    assert page is not None and page.title == "gdown"
    first, second = page.entries
    assert (first.id, first.kind, first.name, first.modified) == (
        "1Fold",
        "folder",
        "deep_folder",
        "6/25/22",
    )
    assert (second.kind, second.resource_key, second.modified) == ("document", "0-r", None)
    assert parse_folder_view("<html><title>Error 404 (Not Found)!!1</title></html>") is None


def test_download_pages() -> None:
    page = parse_download_page(
        '<html><title>Google Drive - Virus scan warning</title><form id="download-form" '
        'action="https://drive.usercontent.google.com/download" method="get">'
        '<input type="submit" value="Download anyway">'
        '<input type="hidden" name="id" value="1Big"><input type="hidden" name="export" '
        'value="download"><input type="hidden" name="confirm" value="t">'
        '<input type="hidden" name="uuid" value="u-1"></form></html>',
        "https://drive.usercontent.google.com/download?id=1Big&export=download",
    )
    assert page.confirm_url == (
        "https://drive.usercontent.google.com/download?id=1Big&export=download&confirm=t&uuid=u-1"
    )
    quota = parse_download_page(
        '<p class="uc-error-subcaption">Too many users have viewed or downloaded this file '
        "recently.</p>",
        "https://drive.usercontent.google.com/download",
    )
    assert quota.confirm_url is None and quota.quota_exceeded
    error = parse_api_error(
        b'{"error": {"code": 403, "message": "The download quota for this file has been '
        b'exceeded.", "errors": [{"reason": "downloadQuotaExceeded"}]}}'
    )
    assert (error.code, error.reason) == (403, "downloadQuotaExceeded")
    detail = parse_api_error(
        b'{"error": {"code": 400, "details": [{"reason": "API_KEY_INVALID"}]}}'
    )
    assert detail.reason == "API_KEY_INVALID" and parse_api_error(b"<html>").reason is None


def test_content_disposition_names() -> None:
    value = (
        "attachment; filename=\"gd2md-htmlsidebar.png\"; filename*=UTF-8''gd2md-html%20sidebar.png"
    )
    assert disposition_name(value) == "gd2md-html sidebar.png"
    assert disposition_name("attachment; filename*=UTF-8''%D0%9E%D1%82%D1%87%D1%91%D1%82.docx") == (
        "Отчёт.docx"
    )
    assert disposition_name('attachment; filename="plain.bin"') == "plain.bin"
    assert disposition_name("inline") is None


def test_options() -> None:
    opts = CloudGdrivePublicOptions.model_validate({"odf": True})
    assert opts.formats_for("document") == ["docx", "pdf", "odt"]
    assert opts.formats_for("drawing") == ["svg", "png"]
    opts = CloudGdrivePublicOptions.model_validate({"export_formats": {"spreadsheet": ["csv"]}})
    assert opts.formats_for("spreadsheet") == ["csv"]
    assert opts.formats_for("form") == []
    with pytest.raises(ValueError, match="cannot be exported to docx"):
        CloudGdrivePublicOptions.model_validate({"export_formats": {"spreadsheet": ["docx"]}})
    with pytest.raises(ValueError, match="reference api_key:NAME") as error:
        CloudGdrivePublicOptions.model_validate({"api_key": "AIzaSy-secret"})
    assert "AIzaSy-secret" not in str(error.value)


# --- web mode -------------------------------------------------------------------------


def test_folder_without_a_key(tmp_path: Path, server: str, config: DriveConfig) -> None:
    events: list[dict[str, Any]] = []
    result = run(write_project(tmp_path), tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None and result.manifest
    bagit.Bag(str(capture)).validate()
    manifest = result.manifest
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    coverage = manifest["coverage"]
    assert (coverage["mode"], coverage["listing"], coverage["start"]) == ("web", "web", "folder")
    assert coverage["complete"] is False and "web page" in coverage["note"]
    skipped = {entry["reason"]: entry["count"] for entry in coverage["skipped"]}
    assert skipped == {
        "not_exportable:form": 1,
        "failed:needs_sign_in": 1,
        "failed:http_403": 1,
    }
    saved = files_of(capture)
    assert {k: v for k, v in saved.items() if k in SAVED_FILES} == SAVED_FILES
    assert set(saved) == set(SAVED_FILES) | EXPORTS
    assert saved["Протокол встречи.docx"].startswith("document Протокол встречи as docx".encode())
    assert manifest["stats"]["folders"] == 3 and manifest["stats"]["google_documents"] == 4

    found = entities(capture)
    check_entities(found)
    by_title = {e["title"]: e for e in found}
    root = by_title["Архив проекта"]
    assert root["kind"] == "folder" and root["parent_id"] is None
    assert root["url"] == f"https://drive.google.com/drive/folders/{ROOT}"
    assert root["extra"]["listing"] == "web" and root["extra"]["entries"] == 10
    reports = by_title["Отчёты"]
    report2 = by_title["отчёт 2024.pdf"]
    assert report2["parent_id"] == reports["id"] and reports["parent_id"] == root["id"]
    assert report2["file"]["path"] == "data/files/Отчёты/отчёт 2024.pdf"
    assert report2["file"]["checksum_match"] is None  # the web gives no checksums
    assert report2["extra"]["listed_modified"] == "5/1/24"
    doc = by_title["Протокол встречи"]
    assert doc["url"] == "https://docs.google.com/document/d/1DocAAAAAAAAAA/edit"
    assert doc["file"]["path"] == "data/files/Протокол встречи.docx"
    assert [x["format"] for x in doc["extra"]["exports"]] == ["docx", "pdf"]
    [attachment] = doc["attachments"]
    pdf = next(e for e in found if e["id"] == attachment["entity_id"])
    assert attachment["role"] == "export:pdf" and pdf["parent_id"] == doc["id"]
    assert pdf["native_id"] == "1DocAAAAAAAAAA#export=pdf"
    assert pdf["file"]["mime"] == "application/pdf"
    private = by_title["private.txt"]
    assert private["file"] is None and private["extra"]["not_saved"] == "failed:needs_sign_in"
    assert by_title["Анкета"]["extra"]["not_saved"] == "skipped:not_exportable:form"
    assert "downloads may be disabled" in by_title["locked.bin"]["extra"]["not_saved"]

    records = warc_records(capture)
    responses = {r[1]: r[3] for r in records if r[0] == "response"}
    assert any("embeddedfolderview" in url for url in responses)
    # the virus-scan notice is kept next to the file that came after it
    notice = [body for url, body in responses.items() if b"Virus scan warning" in body]
    assert len(notice) == 1
    assert REPORT in responses.values()
    log = (capture / "data" / "logs" / "skipped.tsv").read_text(encoding="utf-8")
    assert "needs_sign_in" in log and "not_exportable:form" in log
    inventory = [
        json.loads(line)
        for line in (capture / "data" / "raw" / "gdrive" / "inventory.jsonl")
        .read_text(encoding="utf-8")
        .split("\n")
        if line
    ]
    assert {line["drive_id"] for line in inventory} >= {ROOT, "1DocAAAAAAAAAA", "1PrivateFile00"}
    assert not any("accounts/ServiceLogin" in r for r in config.requests)  # never signs in
    assert events[-1]["event"] == "finished" and events[-1]["exit_code"] == 0


def test_static_view_shows_the_files(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path), tmp_path / "storage")
    assert result.capture_dir
    view = tmp_path / "view"
    export_capture(result.capture_dir, "html", view)
    pages = "".join(p.read_text(encoding="utf-8") for p in view.rglob("*.html"))
    assert "Протокол встречи.pdf" in pages and "photo.jpg" in pages
    assert "not downloaded" in pages  # private.txt is listed without a copy
    assert (view / "data" / "files" / "Отчёты" / "2024" / "photo.jpg").read_bytes() == PHOTO


def test_single_file_and_document(tmp_path: Path, server: str) -> None:
    project = write_project(tmp_path, "https://drive.google.com/file/d/1Report2File00/view")
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert result.manifest["coverage"]["start"] == "file"
    assert files_of(result.capture_dir) == {"отчёт 2024.pdf": REPORT2}
    [entity] = entities(result.capture_dir)
    assert entity["title"] == "отчёт 2024.pdf" and entity["parent_id"] is None

    url = "https://docs.google.com/presentation/d/1SlidesAAAAAAA/edit?usp=sharing"
    result = run(write_project(tmp_path, url, name="slides"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert set(files_of(result.capture_dir)) == {"Slides.pptx", "Slides.pdf"}

    # open?id= tells the kind by its redirect
    result = run(
        write_project(tmp_path, "https://drive.google.com/open?id=1Sub2024000000", name="open"),
        tmp_path / "storage",
    )
    assert result.exit_code == 0, result.message
    assert result.capture_dir and files_of(result.capture_dir) == {"photo.jpg": PHOTO}


def test_private_and_missing_start(tmp_path: Path, server: str) -> None:
    result = run(
        write_project(tmp_path, "https://drive.google.com/file/d/1PrivateFile00/view"),
        tmp_path / "storage",
    )
    assert result.exit_code == 4
    assert result.message and "not shared with anyone who has the link" in result.message
    result = run(
        write_project(tmp_path, "https://drive.google.com/drive/folders/1Missing0000", name="m"),
        tmp_path / "storage",
    )
    assert result.exit_code == 8
    captures = Storage(tmp_path / "storage").project_dir("default", "m") / "captures"
    assert not captures.exists() or not any(captures.iterdir())
    result = run(
        write_project(
            tmp_path, "https://docs.google.com/forms/d/1FormAAAAAAAAA/viewform", name="f"
        ),
        tmp_path / "storage",
    )
    assert result.exit_code == 2 and result.message and "web.page.browser" in result.message


def test_quota_is_retried_then_partial(
    tmp_path: Path, config: DriveConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    config.nodes["1ReadmeFile000"].quota = 1  # passes on the second try
    config.nodes["1PhotoFile0000"].quota = 5  # stays over the quota
    with serve_drive(config) as url:
        monkeypatch.setattr(links, "ENDPOINTS", drive_endpoints(url))
        result = run(write_project(tmp_path), tmp_path / "storage")
    assert result.exit_code == 3, result.message
    assert result.capture_dir and result.manifest
    saved = files_of(result.capture_dir)
    assert saved["readme.txt"] == README and "Отчёты/2024/photo.jpg" not in saved
    assert result.message and "quota" in result.message
    skipped = {e["reason"] for e in result.manifest["coverage"]["skipped"]}
    assert "failed:quota_exceeded" in skipped


def test_filters_and_limits(tmp_path: Path, server: str) -> None:
    options = (
        "    max_depth: 1\n    exclude: ['*.pdf']\n    skip_types: [.txt]\n"
        "    export_formats:\n      document: [odt]\n      spreadsheet: []\n"
        "      drawing: [png]\n      presentation: [pdf]\n"
    )
    result = run(write_project(tmp_path, options=options), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    # exclude matches paths of items: a document is "Отчёты/Slides", its exports follow it
    assert set(files_of(result.capture_dir)) == {
        "Протокол встречи.odt",
        "Схема.png",
        "Отчёты/Slides.pdf",
    }
    reasons = {e["reason"] for e in result.manifest["coverage"]["skipped"]}
    assert {"exclude", "skip_type:.txt", "max_depth", "no_export_formats"} <= reasons

    result = run(
        write_project(tmp_path, options="    max_files: 2\n", name="limited"),
        tmp_path / "storage",
    )
    assert result.exit_code == 3
    assert result.manifest and result.manifest["coverage"]["stopped_by"] == "max_files"

    result = run(
        write_project(tmp_path, options="    metadata_only: true\n", name="meta"),
        tmp_path / "storage",
    )
    assert result.capture_dir and files_of(result.capture_dir) == {}
    assert len(entities(result.capture_dir)) == 15  # every item is described


def test_interrupted_capture_resumes(
    tmp_path: Path, server: str, config: DriveConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = tmp_path / "storage"
    project = write_project(tmp_path)
    original = gd_storage.DriveCrawl._store
    calls = {"n": 0}

    def failing_store(self: Any, *args: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 4:
            raise RuntimeError("power cut")
        return original(self, *args)

    monkeypatch.setattr(gd_storage.DriveCrawl, "_store", failing_store)
    with pytest.raises(RuntimeError, match="power cut"):
        run(project, storage)
    monkeypatch.undo()
    monkeypatch.setattr(links, "ENDPOINTS", drive_endpoints(server))
    captures = Storage(storage).project_dir("default", "drive") / "captures"
    assert len(list(captures.glob("*.partial"))) == 1

    config.requests.clear()
    result = run(project, storage)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert set(files_of(result.capture_dir)) == set(SAVED_FILES) | EXPORTS
    assert not any("/download?id=1ReadmeFile000" in line for line in config.requests)
    assert not any(f"embeddedfolderview?id={ROOT}" in line for line in config.requests)
    bagit.Bag(str(result.capture_dir)).validate()
    check_entities(entities(result.capture_dir))


def test_dry_run(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path), tmp_path / "storage", dry_run=True)
    assert result.exit_code == 0 and result.plan is not None
    assert result.plan["mode"] == "web"
    assert result.plan["top_level"] == {
        "files": 9,
        "folders": 1,
        "google_documents": 3,
        "bytes": None,
    }
    assert not (tmp_path / "storage").exists()


# --- API mode -------------------------------------------------------------------------


def test_the_option_names_one_of_two_api_keys(tmp_path: Path, server: str, with_key: str) -> None:
    """``api_key: api_key:NAME`` of a listed credential is a reference, not a secret (FR-PRJ-04)."""
    project = write_project(
        tmp_path,
        options="    api_key: api_key:google\n",
        credentials=with_key + "  - api_key:other\n",
    )
    result = run(project, tmp_path / "storage")
    assert result.manifest is not None, result.message
    assert result.manifest["coverage"]["mode"] == "api_key"


def test_folder_with_an_api_key(
    tmp_path: Path, server: str, config: DriveConfig, with_key: str
) -> None:
    config.rate_limit_once = True
    config.nodes["1DocAAAAAAAAAA"].export_too_large = True
    events: list[dict[str, Any]] = []
    result = run(write_project(tmp_path, credentials=with_key), tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None and result.manifest
    bagit.Bag(str(capture)).validate()
    coverage = result.manifest["coverage"]
    assert (coverage["mode"], coverage["listing"]) == ("api_key", "api")
    assert "note" not in coverage
    skipped = {entry["reason"] for entry in coverage["skipped"]}
    assert skipped == {"not_exportable:form", "failed:download_disabled"}  # private: unlisted
    # the API names a shortcut by its own name; the web list shows the target's name
    assert set(files_of(capture)) == (set(SAVED_FILES) - {"linked.txt"}) | EXPORTS | {"Ярлык"}
    assert any(e["event"] == "wait" for e in events)  # userRateLimitExceeded waited

    found = entities(capture)
    check_entities(found)
    by_title = {e["title"]: e for e in found}
    readme = by_title["readme.txt"]
    assert readme["file"]["checksum_match"] is True
    assert readme["file"]["source_checksums"] == {
        "md5": hashlib.md5(README, usedforsecurity=False).hexdigest(),
        "sha256": hashlib.sha256(README).hexdigest(),
    }
    assert readme["created_at"] == "2024-04-01T09:00:00.000Z"
    assert readme["edited_at"] == "2024-05-01T10:00:00.000Z"
    assert readme["author"]["name"] == "Archive Team"
    assert by_title["Ярлык"]["extra"]["shortcut_id"] == "1Shortcut00000"
    assert by_title["Ярлык"]["file"]["path"] == "data/files/Ярлык"
    locked = by_title["locked.bin"]["extra"]
    assert "cannotDownloadFile" in locked["not_saved"] and locked["can_download"] is False
    root = by_title["Архив проекта"]
    assert root["extra"]["listing"] == "api" and root["extra"]["pages"] == 5
    # over 10 MB files.export refuses: the web export of Docs takes over
    assert any("/document/d/1DocAAAAAAAAAA/export?format=docx" in r for r in config.requests)

    # the key never lands in the package: WARC, entities, logs, manifest
    for path in capture.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            if path.name.endswith(".gz"):
                data = gzip.decompress(data)
            assert API_KEY.encode() not in data, path
    uris = [r[1] for r in warc_records(capture) if "/drive/v3/" in r[1]]
    assert uris and all("key=%3Cmasked%3E" in u or "key=<masked>" in u for u in uris)
    assert all(API_KEY not in json.dumps(e) for e in events)


def test_checksum_mismatch(tmp_path: Path, server: str, config: DriveConfig, with_key: str) -> None:
    config.nodes["1ReadmeFile000"].checksum = "0" * 32
    result = run(write_project(tmp_path, credentials=with_key), tmp_path / "storage")
    assert result.exit_code == 5
    assert result.manifest and result.manifest["coverage"]["checksum_mismatches"] == 1


def test_api_key_problems(tmp_path: Path, server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MARUVAN_CREDENTIALS_DIR", str(tmp_path / "credentials"))
    # FR-AUTH-11: the key goes to the API, not to the site of target.url
    monkeypatch.setenv("MARUVAN_CRED_GOOGLE", API_KEY)
    result = run(write_project(tmp_path, credentials="  - api_key:google\n"), tmp_path / "s")
    assert result.exit_code == 4 and result.message
    assert "auth add api_key --label google --host 127.0.0.1" in result.message
    CredentialStore().bind_secret("api_key", "google", ["127.0.0.1"])

    monkeypatch.delenv("MARUVAN_CRED_GOOGLE", raising=False)
    result = run(write_project(tmp_path, credentials="  - api_key:google\n"), tmp_path / "s")
    assert result.exit_code == 4
    assert result.message and "MARUVAN_CRED_GOOGLE" in result.message

    monkeypatch.setenv("MARUVAN_CRED_GOOGLE", "AIzaWrongKey")
    result = run(write_project(tmp_path, credentials="  - api_key:google\n"), tmp_path / "s")
    assert result.exit_code == 2 and result.message and "refuses the API key" in result.message
    assert "AIzaWrongKey" not in result.message

    result = run(
        write_project(tmp_path, options="    mode: api_key\n", name="nokey"), tmp_path / "s"
    )
    assert result.exit_code == 2 and result.message and "needs a key" in result.message

    # mode web ignores a listed key
    monkeypatch.setenv("MARUVAN_CRED_GOOGLE", API_KEY)
    result = run(
        write_project(
            tmp_path, options="    mode: web\n", credentials="  - api_key:google\n", name="web"
        ),
        tmp_path / "s",
    )
    assert result.manifest and result.manifest["coverage"]["mode"] == "web"


def test_resource_keys(
    tmp_path: Path, config: DriveConfig, monkeypatch: pytest.MonkeyPatch, with_key: str
) -> None:
    config.root.resource_key = "0-rootKey"
    config.nodes["1Sub2024000000"].resource_key = "0-subKey"
    config.nodes["1PhotoFile0000"].resource_key = "0-photoKey"
    url = f"https://drive.google.com/drive/folders/{ROOT}?resourcekey=0-rootKey"
    with serve_drive(config) as server:
        monkeypatch.setattr(links, "ENDPOINTS", drive_endpoints(server))
        web = run(write_project(tmp_path, url, name="web"), tmp_path / "storage")
        api = run(write_project(tmp_path, url, credentials=with_key, name="api"), tmp_path / "s2")
    for result in (web, api):
        assert result.exit_code == 0, result.message
        assert result.capture_dir
        assert files_of(result.capture_dir)["Отчёты/2024/photo.jpg"] == PHOTO
    assert any(
        h.get("X-Goog-Drive-Resource-Keys") == "1PhotoFile0000/0-photoKey" for h in config.headers
    )


# --- detection ------------------------------------------------------------------------


def run_detect(url: str, handler: Any) -> dict[str, Any]:
    session = HttpSession(user_agent="test", transport=httpx.MockTransport(handler), retries=0)
    return detect_sync(url, http=session)


def test_detect_access() -> None:
    def public(request: httpx.Request) -> httpx.Response:
        page = "<html><head><title>Отчёты - Google Drive</title></head></html>"
        return httpx.Response(200, text=page, headers={"content-type": "text/html"})

    url = "https://drive.google.com/drive/folders/1AbC_dEf-123"
    [candidate] = run_detect(url, public)["candidates"]
    assert candidate["resource_type"] == "cloud.gdrive" and candidate["scope"] == "folder"
    assert candidate["access"] == {"level": "public"} and candidate["title"] == "Отчёты"
    [assessment] = candidate["strategies"]
    assert assessment["strategy_id"] == "cloud.gdrive.public" and assessment["recommended"]
    assert not assessment["warnings"]

    def private(request: httpx.Request) -> httpx.Response:
        if request.url.host == "accounts.google.com":
            return httpx.Response(200, text="<title>Sign in</title>")
        return httpx.Response(302, headers={"location": "https://accounts.google.com/v3/signin"})

    [candidate] = run_detect(url, private)["candidates"]
    assert candidate["access"] == {"level": "needs_auth"}
    assert "sign in" in candidate["strategies"][0]["warnings"][0]

    form = "https://docs.google.com/forms/d/1FrM/viewform"
    [candidate] = run_detect(form, public)["candidates"]
    assert "Forms cannot be exported" in candidate["strategies"][0]["warnings"][0]


# --- entities from the raw layer ------------------------------------------------------
# conftest.py rebuilds the entities of every capture above; these have what the others lack


@pytest.mark.parametrize("policy", ["files-only", "warc-only"])
@pytest.mark.parametrize("mode", ["web", "api_key"])
def test_fr_ent_07_bodies_in_one_place_only(
    tmp_path: Path, server: str, config: DriveConfig, with_key: str, mode: str, policy: str
) -> None:
    shared = config.nodes["1ReadmeFile000"]
    config.nodes["1SubFolder0000"].children.append(shared)  # the first listing is its parent
    result = run(
        write_project(
            tmp_path,
            options=f"    payload_policy: {policy}\n    max_file_bytes: 1500\n",
            credentials=with_key if mode == "api_key" else "",
        ),
        tmp_path / "storage",
    )
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert result.manifest["coverage"]["mode"] == mode
    assert bool(files_of(result.capture_dir)) == (policy == "files-only")
    found = {e["title"]: e for e in entities(result.capture_dir)}
    assert found["readme.txt"]["parent_id"] == found["Архив проекта"]["id"]
    assert found["readme.txt"]["content_hash"] == f"sha256:{hashlib.sha256(README).hexdigest()}"
    check = normalize_capture(result.capture_dir, discover_normalizers())
    assert (check.status, check.entities) == ("same", len(found))


def test_fr_ent_07_a_document_with_a_failed_format(tmp_path: Path, server: str) -> None:
    document = "https://docs.google.com/document/d/1DocAAAAAAAAAA/edit"
    limit = len(Node("", "Протокол встречи", "document").export("pdf"))  # .docx is longer
    options = (
        f"    max_file_bytes: {limit}\n    export_formats:\n      document: [docx, pdf, odt, rtf]\n"
    )
    result = run(write_project(tmp_path, document, options), tmp_path / "storage")
    assert result.capture_dir, result.message
    main, *others = entities(result.capture_dir)
    assert main["extra"]["export_errors"] == {"docx": "max_file_bytes"}
    assert [e["format"] for e in main["extra"]["exports"]] == ["pdf", "odt", "rtf"]
    assert [e["extra"]["format"] for e in others] == ["odt", "rtf"]


def test_fr_ent_07_errors_of_formats_are_read_back() -> None:
    errors = {"docx": "http_403: a; b (c)", "pdf": "not_a_file: x=1; y=2"}
    assert split_errors(join_errors(errors)) == errors
    assert split_errors(None) == split_errors("exclude") == {}


def test_fr_ent_07_a_drive_capture_that_lost_a_record(tmp_path: Path, server: str) -> None:
    result = run(write_project(tmp_path), tmp_path / "storage")
    assert result.capture_dir
    inventory = result.capture_dir / "data" / gd_storage.INVENTORY
    text = inventory.read_text(encoding="utf-8")
    inventory.chmod(0o644)
    inventory.write_text(text.replace("1ReadmeFile000", "1OtherFile0000"), encoding="utf-8")
    check = normalize_capture(result.capture_dir, discover_normalizers())
    assert check.status == "failed" and "no listing has 1OtherFile0000" in str(check.message)
