from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import bagit
from jsonschema import Draft202012Validator

import maruvan_schemas
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.warc import mask_headers
from maruvan_strategies.wiki.confluence import (
    base_candidates,
    confluence_meta,
    next_url,
    space_from_url,
)
from wiki_servers import SPEC_PDF, FakeConfluence, serve_app


def write_project(directory: Path, url: str, options: str = "") -> Path:
    path = directory / "docs.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: docs\ntitle: Docs space\n'
        "description: Public Confluence space.\n"
        f"target:\n  url: {url}\n  type: website.confluence\n  scope: site\n"
        "network:\n  per_host_rps: 1000\n"
        "strategy:\n  id: wiki.confluence.api\n" + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def jsonl(path: Path) -> list[dict[str, Any]]:
    opener: Any = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def test_space_with_versions_comments_and_attachments(tmp_path: Path) -> None:
    app = FakeConfluence()
    with serve_app(app) as (url, _log):
        app.base = url
        project = write_project(tmp_path, f"{url}/confluence/display/DOC/Home")
        result = run_project(RunRequest(path=project, storage_root=tmp_path / "s", http_backoff=0))
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None
    bagit.Bag(str(capture)).validate()
    wiki_dir = capture / "data" / "wiki"
    site = json.loads((wiki_dir / "site.json").read_text(encoding="utf-8"))
    assert site["base"] == f"{url}/confluence" and site["generator"] == "Confluence 7.19.0"
    assert [s["key"] for s in site["spaces"]] == ["DOC"]  # the space of the start URL
    pages = {p["key"]: p for p in jsonl(wiki_dir / "pages.jsonl")}
    assert set(pages) == {"101", "102", "201"}
    home = pages["101"]
    assert home["revisions"] == 3 and home["history"] == "full"
    assert home["url"] == f"{url}/confluence/pages/viewpage.action?pageId=101"
    assert home["labels"] == ["howto"]
    assert home["comments"][0]["author"]["name"] == "Bob"
    assert pages["102"]["parent"] == "101"
    assert pages["201"]["type"] == "blogpost"
    revisions = [r for r in jsonl(wiki_dir / "revisions.jsonl.gz") if r["page"] == "101"]
    assert [r["revision"] for r in revisions] == ["1", "2", "3"]
    assert revisions[1]["minor"] is True and revisions[1]["content"] == "<p>v2 &amp; more</p>"
    assert revisions[0]["author"] == {"name": "Alice", "id": "k1", "anonymous": False}
    [attachment] = jsonl(wiki_dir / "files.jsonl")
    assert attachment["status"] == "saved" and attachment["path"] == "data/files/DOC/101/spec.pdf"
    assert (capture / "data" / "files" / "DOC" / "101" / "spec.pdf").read_bytes() == SPEC_PDF
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        entities = [json.loads(line) for line in fh]
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in entities:
        validator.validate(entity)
    page = next(e for e in entities if e["native_id"] == "101")
    assert page["text"] == "Home now" and page["platform"] == "confluence"
    file_entity = next(e for e in entities if e["kind"] == "file")
    assert file_entity["parent_id"] == page["id"]


def test_all_spaces_current_versions_only(tmp_path: Path) -> None:
    app = FakeConfluence()
    with serve_app(app) as (url, log):
        app.base = url
        project = write_project(
            tmp_path,
            f"{url}/confluence/",
            "    history: false\n    files: false\n    comments: false\n"
            f"    base_url: {url}/confluence\n",
        )
        result = run_project(RunRequest(path=project, storage_root=tmp_path / "s", http_backoff=0))
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    pages = jsonl(result.capture_dir / "data" / "wiki" / "pages.jsonl")
    assert sorted(p["key"] for p in pages) == ["101", "102", "201", "301"]
    assert all(p["history"] == "latest" for p in pages)
    assert not any("status=historical" in p for _, p, _ in log)


def test_helpers() -> None:
    meta = confluence_meta(
        '<meta name="ajs-base-url" content="https://c.example.org/wiki">'
        '<meta name="ajs-version-number" content="8.5.4">'
    )
    assert meta == {"ajs-base-url": "https://c.example.org/wiki", "ajs-version-number": "8.5.4"}
    assert space_from_url("https://x.atlassian.net/wiki/spaces/ENG/pages/1/Home") == "ENG"
    assert space_from_url("https://c.example.org/display/DOC/Home") == "DOC"
    assert base_candidates("https://x.atlassian.net/wiki/spaces/ENG")[0] == (
        "https://x.atlassian.net/wiki"
    )
    assert base_candidates("https://c.example.org/confluence/display/X")[0] == (
        "https://c.example.org/confluence"
    )


def test_cloud_rest_v2(tmp_path: Path) -> None:
    """Confluence Cloud: REST v2 with cursors whose next links carry /wiki."""
    app = FakeConfluence()
    with serve_app(app) as (url, log):
        app.base = url
        project = write_project(
            tmp_path, f"{url}/wiki/spaces/DOC/overview", "    api_version: v2\n"
        )
        result = run_project(RunRequest(path=project, storage_root=tmp_path / "s", http_backoff=0))
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None
    wiki_dir = capture / "data" / "wiki"
    site = json.loads((wiki_dir / "site.json").read_text(encoding="utf-8"))
    assert site["api_version"] == "v2" and site["base"] == f"{url}/wiki"
    pages = {p["key"]: p for p in jsonl(wiki_dir / "pages.jsonl")}
    assert set(pages) == {"101", "102", "201"}
    home = pages["101"]
    assert home["revisions"] == 3 and home["labels"] == ["howto"]
    assert home["url"] == f"{url}/wiki/spaces/DOC/pages/101"
    assert home["comments"][0]["author"] == {"name": None, "id": "acc-2", "anonymous": False}
    assert pages["102"]["parent"] == "101"
    revisions = [r for r in jsonl(wiki_dir / "revisions.jsonl.gz") if r["page"] == "101"]
    assert [r["revision"] for r in revisions] == ["1", "2", "3"]
    assert revisions[0]["author"]["id"] == "acc-1"
    assert (capture / "data/files/DOC/101/spec.pdf").read_bytes() == SPEC_PDF
    # FR-REC-02: the token of a signed media redirect is masked in files.jsonl and WARC
    [attachment] = jsonl(wiki_dir / "files.jsonl")
    assert "token=<masked>" in attachment["url"]
    assert b"SECRETJWT" not in (wiki_dir / "files.jsonl").read_bytes()
    for warc in (capture / "data" / "api").glob("*.warc.gz"):
        assert b"SECRETJWT" not in gzip.decompress(warc.read_bytes())
    assert not any("/rest/api/" in p for _, p, _ in log)
    assert not any("/wiki/wiki/" in p for _, p, _ in log)


def test_location_header_params_masked() -> None:
    masked = mask_headers([("Location", "https://m.example/f?token=abc&client=1"), ("X", "y")])
    assert masked == [("Location", "https://m.example/f?token=<masked>&client=1"), ("X", "y")]


def test_next_url() -> None:
    assert next_url("https://c.org/confluence", "/rest/api/space?start=25") == (
        "https://c.org/confluence/rest/api/space?start=25"
    )
    assert next_url("https://x.atlassian.net/wiki", "/wiki/api/v2/spaces?cursor=a") == (
        "https://x.atlassian.net/wiki/api/v2/spaces?cursor=a"
    )
    assert (
        next_url("https://c.org", "/rest/api/space?start=1")
        == "https://c.org/rest/api/space?start=1"
    )
