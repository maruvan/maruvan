from __future__ import annotations

import gzip
import hashlib
import json
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import bagit
import pytest
from jsonschema import Draft202012Validator
from warcio.archiveiterator import ArchiveIterator

import maruvan_schemas
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_strategies.wiki.mediawiki import (
    MediaWikiCapture,
    api_from_html,
    base36_sha1,
    next_request,
    revision_row,
)
from wiki_servers import LOGO, FakeMediaWiki, serve_app

NS = "{http://www.mediawiki.org/xml/export-0.11/}"
SECRET = "SECRET4242"


@pytest.fixture
def wiki() -> Iterator[tuple[str, FakeMediaWiki, list[tuple[str, str, bytes]]]]:
    app = FakeMediaWiki()
    with serve_app(app) as (url, log):
        app.base = url
        yield url, app, log


def write_project(
    directory: Path, url: str, options: str = "", name: str = "wiki", extra: str = ""
) -> Path:
    path = directory / f"{name}.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\n'
        f"name: {name}\ntitle: Test wiki\ndescription: A MediaWiki wiki.\n"
        f"target:\n  url: {url}\n  type: website.mediawiki\n  scope: site\n"
        "network:\n  per_host_rps: 1000\n"
        + extra
        + "strategy:\n  id: wiki.mediawiki.api\n"
        + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def run(path: Path, storage: Path, events: list[dict[str, Any]] | None = None) -> RunResult:
    emitter = Emitter(events.append if events is not None else None)
    return run_project(
        RunRequest(path=path, storage_root=storage, events=emitter, http_backoff=0.0)
    )


def jsonl(path: Path) -> list[dict[str, Any]]:
    opener: Any = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def warc_requests(capture: Path) -> list[tuple[str, str]]:
    found = []
    for warc in sorted((capture / "data" / "api").glob("api-*.warc.gz")):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                if record.rec_type == "request":
                    found.append(
                        (
                            record.http_headers.protocol,
                            str(record.rec_headers.get_header("WARC-Target-URI")),
                        )
                    )
    return found


def test_full_history_package(tmp_path: Path, wiki: tuple[str, FakeMediaWiki, Any]) -> None:
    """FR-STR-08: pages with history, files, log and an importable XML dump."""
    url, _app, _log = wiki
    events: list[dict[str, Any]] = []
    project = write_project(tmp_path, f"{url}/", "    logs: true\n    max_file_bytes: 1MB\n")
    result = run(project, tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None
    bagit.Bag(str(capture)).validate()
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    assert manifest["status"] == "complete"
    assert manifest["environment"]["robots_policy"] == "n/a"
    assert manifest["stats"]["pages"] == 4 and manifest["stats"]["revisions"] == 6
    roles = {a["path"]: a["role"] for a in manifest["artifacts"]}
    assert roles["data/files/Logo.png"] == "file"
    assert roles["data/wiki/dump.xml.gz"] == "raw"

    wiki_dir = capture / "data" / "wiki"
    site = json.loads((wiki_dir / "site.json").read_text(encoding="utf-8"))
    assert site["name"] == "Test Wiki" and site["api"] == f"{url}/w/api.php"
    pages = {p["title"]: p for p in jsonl(wiki_dir / "pages.jsonl")}
    assert set(pages) == {"Main Page", "Second", "Talk:Main Page", "File:Logo.png"}
    main = pages["Main Page"]
    assert main["revisions"] == 3 and main["history"] == "full"
    assert main["created_at"] == "2020-01-01T00:00:00Z"
    assert main["edited_at"] == "2021-03-01T00:00:00Z"
    assert main["url"] == f"{url}/wiki/Main_Page"

    revisions = jsonl(wiki_dir / "revisions.jsonl.gz")
    assert [r["revision"] for r in revisions if r["page"] == "1"] == ["10", "11", "12"]
    anon = next(r for r in revisions if r["revision"] == "11")
    assert anon["author"] == {"name": "192.0.2.1", "id": None, "anonymous": True}
    assert anon["minor"] is True
    talk = next(r for r in revisions if r["revision"] == "30")
    assert talk["author"] is None and talk["comment"] is None
    assert set(talk["hidden"]) == {"userhidden", "commenthidden"}

    files = {f["name"]: f for f in jsonl(wiki_dir / "files.jsonl")}
    assert files["Logo.png"]["status"] == "saved"
    assert files["Logo.png"]["checksum_match"] is True
    assert (capture / "data" / "files" / "Logo.png").read_bytes() == LOGO
    assert files["Huge.bin"]["status"] == "skipped:too_large"
    assert jsonl(wiki_dir / "logs.jsonl.gz")[0]["type"] == "upload"

    with gzip.open(wiki_dir / "dump.xml.gz", "rb") as fh:
        root = ET.parse(fh).getroot()
    assert root.tag == f"{NS}mediawiki" and root.get("version") == "0.11"
    assert root.findtext(f"{NS}siteinfo/{NS}sitename") == "Test Wiki"
    xml_pages = {p.findtext(f"{NS}title"): p for p in root.iter(f"{NS}page")}
    assert len(xml_pages) == 4
    xml_revs = xml_pages["Main Page"].findall(f"{NS}revision")
    assert [r.findtext(f"{NS}id") for r in xml_revs] == ["10", "11", "12"]
    assert xml_revs[0].findtext(f"{NS}text") == "Hello & <wiki>"
    assert xml_revs[0].findtext(f"{NS}sha1") == base36_sha1(
        hashlib.sha1(b"Hello & <wiki>").hexdigest()
    )
    assert xml_revs[1].findtext(f"{NS}contributor/{NS}ip") == "192.0.2.1"
    assert xml_revs[1].find(f"{NS}minor") is not None
    assert xml_revs[2].findtext(f"{NS}contributor/{NS}username") == "Editor"
    talk_rev = xml_pages["Talk:Main Page"].find(f"{NS}revision")
    assert talk_rev is not None
    assert talk_rev.find(f"{NS}contributor").get("deleted") == "deleted"  # type: ignore[union-attr]

    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        entities = [json.loads(line) for line in fh]
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in entities:
        validator.validate(entity)
    assert sorted(e["kind"] for e in entities) == ["file", "page", "page", "page", "page"]
    page = next(e for e in entities if e["title"] == "Main Page")
    assert page["text"] == "Привет, вики [[File:Logo.png]]" and page["lang"] == "ru"
    assert page["raw_ref"]["artifact"] == "data/wiki/pages.jsonl"

    requests = warc_requests(capture)
    assert any("/w/api.php?" in uri and "meta=siteinfo" in uri for _, uri in requests)
    assert any(uri.endswith("/images/Logo.png") for _, uri in requests)
    waits = [e for e in events if e["event"] == "wait"]
    assert waits and "maxlag" in waits[0]["message"]


def test_legacy_wiki_current_revisions(tmp_path: Path) -> None:
    """MediaWiki 1.19: formatversion 1 answers and query-continue."""
    app = FakeMediaWiki(legacy=True, page_size=1)
    with serve_app(app) as (url, log):
        app.base = url
        project = write_project(
            tmp_path, f"{url}/wiki/Main_Page", "    history: false\n    files: false\n"
        )
        result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    wiki_dir = result.capture_dir / "data" / "wiki"
    pages = jsonl(wiki_dir / "pages.jsonl")
    assert len(pages) == 4 and all(p["history"] == "latest" for p in pages)
    revisions = {r["revision"]: r for r in jsonl(wiki_dir / "revisions.jsonl.gz")}
    assert set(revisions) == {"12", "20", "30", "40"}
    assert revisions["12"]["content"] == "Привет, вики [[File:Logo.png]]"
    assert revisions["30"]["author"] is None
    assert not (result.capture_dir / "data" / "files").exists()
    # the batch of current revisions asks for several pages at once
    batches = [p for _, p, _ in log if "pageids=" in p]
    assert len(batches) == 1


def test_newest_revisions_only(tmp_path: Path, wiki: tuple[str, FakeMediaWiki, Any]) -> None:
    url, _app, _log = wiki
    project = write_project(tmp_path, url, "    max_revisions: 2\n    files: false\n")
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    wiki_dir = result.capture_dir / "data" / "wiki"
    main = next(p for p in jsonl(wiki_dir / "pages.jsonl") if p["key"] == "1")
    assert main["history"] == "truncated" and main["created_at"] is None
    revs = [r["revision"] for r in jsonl(wiki_dir / "revisions.jsonl.gz") if r["page"] == "1"]
    assert revs == ["11", "12"]


def test_page_limit_gives_partial_capture(
    tmp_path: Path, wiki: tuple[str, FakeMediaWiki, Any]
) -> None:
    """The listing stops at max_pages: a huge wiki is not listed in full for a few pages."""
    url, _app, log = wiki
    project = write_project(tmp_path, url, "    max_pages: 2\n    logs: true\n")
    events: list[dict[str, Any]] = []
    result = run(project, tmp_path / "storage", events)
    assert result.exit_code == int(ExitCode.PARTIAL)
    assert result.manifest is not None
    coverage = result.manifest["coverage"]
    assert coverage["stopped_by"] == "max_pages" and coverage["listing_truncated"] is True
    assert coverage["pages_left"] == 0 and result.manifest["stats"]["pages"] == 2
    assert "the wiki has more" in (result.message or "")
    assert sum(1 for _, p, _ in log if "list=allpages" in p) == 2  # the second shows more
    # the files of the whole wiki are not listed for a part of its pages
    assert not any("list=allimages" in p for _, p, _ in log)
    assert any("list of all files" in e.get("message", "") for e in events)


COOKIES = [("Set-Cookie", f"sid={SECRET}; Path=/; HttpOnly"), ("Set-Cookie", "lang=ru; Path=/")]


@pytest.mark.parametrize(
    ("headers", "extra", "expected"),
    [
        (
            [("Location", "{url}/images/Logo.png?token=" + SECRET)],
            "",
            [("response-header-location", "{url}/images/Logo.png?token=<masked>")],
        ),
        (
            COOKIES,
            "credentials: [cookies:wiki]\n",
            [("response-header-set-cookie", "<masked>")] * 2,
        ),
        (
            [("Set-Cookie", "sid=1; Path=/"), ("Set-Cookie", "lang=ru; Path=/")],
            "",
            [
                ("response-header-set-cookie", "sid=1; Path=/"),
                ("response-header-set-cookie", "lang=ru; Path=/"),
            ],
        ),
    ],
    ids=["location", "set-cookie-credentials", "set-cookie-anonymous"],
)
def test_fr_rec_02_files_only_metadata_masks_headers(
    tmp_path: Path,
    wiki: tuple[str, FakeMediaWiki, Any],
    headers: list[tuple[str, str]],
    extra: str,
    expected: list[tuple[str, str]],
) -> None:
    """FR-REC-02, FR-AUTH-04: the metadata record of a files-only file keeps secrets out.

    A repeated header, such as ``Set-Cookie``, keeps every value.
    """
    url, app, _log = wiki
    app.file_headers = [(k, v.format(url=url)) for k, v in headers]
    project = write_project(tmp_path, f"{url}/", "    payload_policy: files-only\n", extra=extra)
    result = run(project, tmp_path / "storage")
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None
    assert (capture / "data" / "files" / "Logo.png").read_bytes() == LOGO

    fields: list[tuple[str, str]] = []
    for warc in sorted((capture / "data" / "api").glob("api-*.warc.gz")):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                target = record.rec_headers.get_header("WARC-Target-URI")
                if record.rec_type == "metadata" and target == f"{url}/images/Logo.png":
                    text = record.content_stream().read().decode("utf-8")
                    fields = [
                        (k, v)
                        for k, v in (line.split(": ", 1) for line in text.splitlines() if line)
                    ]
    assert ("payload-stored-at", "data/files/Logo.png") in fields
    name = expected[0][0]
    assert [f for f in fields if f[0] == name] == [(k, v.format(url=url)) for k, v in expected]

    for path in capture.rglob("*"):
        if path.is_file():
            raw = path.read_bytes()
            content = gzip.decompress(raw) if path.name.endswith(".gz") else raw
            assert SECRET.encode() not in content, path


def test_private_wiki_needs_access(tmp_path: Path) -> None:
    app = FakeMediaWiki(private=True)
    with serve_app(app) as (url, _log):
        app.base = url
        project = write_project(tmp_path, f"{url}/w/api.php")
        result = run(project, tmp_path / "storage")
    assert result.exit_code == int(ExitCode.NEEDS_ACCESS)
    assert "private" in (result.message or "")


def test_interrupted_capture_resumes(
    tmp_path: Path, wiki: tuple[str, FakeMediaWiki, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-JOB-06: an interrupted capture continues with the pages not saved yet."""
    url, _app, log = wiki
    project = write_project(tmp_path, url, "    files: false\n")
    original = MediaWikiCapture.capture_pages
    calls = {"n": 0}

    async def interrupted(self: MediaWikiCapture, items: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 3:
            raise KeyboardInterrupt
        return await original(self, items)

    monkeypatch.setattr(MediaWikiCapture, "capture_pages", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run(project, tmp_path / "storage")
    monkeypatch.setattr(MediaWikiCapture, "capture_pages", original)
    asked_before = sum(1 for _, p, _ in log if "pageids=" in p)
    events: list[dict[str, Any]] = []
    result = run(project, tmp_path / "storage", events)
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    pages = jsonl(result.capture_dir / "data" / "wiki" / "pages.jsonl")
    assert sorted(p["key"] for p in pages) == ["1", "2", "3", "4"]
    revisions = jsonl(result.capture_dir / "data" / "wiki" / "revisions.jsonl.gz")
    assert len(revisions) == 6
    asked_after = sum(1 for _, p, _ in log if "pageids=" in p) - asked_before
    assert asked_after == 2  # only the two pages left
    assert any("resuming wiki capture" in e.get("message", "") for e in events)


def test_dry_run_estimates_from_siteinfo(
    tmp_path: Path, wiki: tuple[str, FakeMediaWiki, Any]
) -> None:
    url, _app, _log = wiki
    project = write_project(tmp_path, url)
    result = run_project(RunRequest(path=project, storage_root=tmp_path / "s", dry_run=True))
    assert result.exit_code == 0, result.message
    assert result.plan is not None
    assert result.plan["estimate"]["pages"] == 4
    assert result.plan["estimate"]["files"] == 2
    assert result.plan["site"]["name"] == "Test Wiki"


def test_api_from_html_and_helpers() -> None:
    html = (
        '<link rel="EditURI" type="application/rsd+xml" '
        'href="//wiki.example.org/w/api.php?action=rsd&amp;x=1"/>'
    )
    assert api_from_html(html, "https://wiki.example.org/wiki/Main") == (
        "https://wiki.example.org/w/api.php"
    )
    assert api_from_html('RLCONF={"wgScriptPath":"/mw"}', "http://x.org/a") == (
        "http://x.org/mw/api.php"
    )
    assert api_from_html("<html></html>", "http://x.org/") is None
    assert base36_sha1("0" * 40) == "0" * 31
    assert base36_sha1(None) == ""
    legacy = revision_row("1", {"revid": 5, "minor": "", "anon": "", "user": "1.2.3.4", "*": "x"})
    assert legacy["minor"] is True and legacy["author"]["anonymous"] is True
    assert legacy["content"] == "x"
    base = {"action": "query", "list": "allpages"}
    assert next_request(base, {"continue": {"apcontinue": "B"}}, base) == {
        **base,
        "apcontinue": "B",
    }
    assert next_request(base, {}, base) is None
    same = {**base, "apcontinue": "B"}
    assert next_request(same, {"continue": {"apcontinue": "B"}}, base) is None
