from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import bagit
from warcio.archiveiterator import ArchiveIterator

from maruvan_core.export import iter_entities
from maruvan_core.recorded import Contents, place_of
from maruvan_core.runner import RunRequest, run_project
from maruvan_strategies.wiki.dokuwiki import (
    IndexParser,
    base_from_html,
    base_from_url,
    media_refs,
    next_first,
    parse_revisions,
)
from wiki_servers import DW_LOGO, FakeDokuWiki, serve_app


def write_project(directory: Path, url: str, options: str = "") -> Path:
    path = directory / "dw.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: dw\ntitle: DokuWiki\n'
        "description: A DokuWiki wiki.\n"
        f"target:\n  url: {url}\n  type: website.dokuwiki\n  scope: site\n"
        "network:\n  per_host_rps: 1000\n"
        "strategy:\n  id: wiki.dokuwiki.api\n" + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def jsonl(path: Path) -> list[dict[str, Any]]:
    opener: Any = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def test_pages_revisions_and_media(tmp_path: Path) -> None:
    with serve_app(FakeDokuWiki()) as (url, _log):
        project = write_project(tmp_path, f"{url}/dokuwiki/doku.php?id=start")
        result = run_project(RunRequest(path=project, storage_root=tmp_path / "s", http_backoff=0))
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None
    bagit.Bag(str(capture)).validate()
    wiki_dir = capture / "data" / "wiki"
    site = json.loads((wiki_dir / "site.json").read_text(encoding="utf-8"))
    assert site["base"] == f"{url}/dokuwiki/" and site["name"] == "start [Test DokuWiki]"
    pages = {p["key"]: p for p in jsonl(wiki_dir / "pages.jsonl")}
    assert set(pages) == {"start", "wiki:welcome", "wiki:syntax", "wiki:sub:deep"}
    assert pages["start"]["revisions"] == 3 and pages["start"]["history"] == "full"
    assert pages["start"]["created_at"] == "2020-09-13T12:26:40Z"
    assert pages["wiki:sub:deep"]["namespace"] == "wiki:sub"
    revisions = [r for r in jsonl(wiki_dir / "revisions.jsonl.gz") if r["page"] == "start"]
    assert [r["revision"] for r in revisions] == ["1600000000", "1650000000", "1672567200"]
    assert revisions[2]["current"] is True and revisions[2]["author"]["name"] == "bob"
    assert pages["start"]["edited_at"] == "2023-01-01T10:00:00Z"
    assert revisions[0]["content"] == "first" and revisions[0]["comment"] == "created"
    assert revisions[1]["minor"] is True and revisions[1]["author"]["name"] == "alice"
    files = {f["key"]: f for f in jsonl(wiki_dir / "files.jsonl")}
    assert files["wiki:logo.png"]["status"] == "saved"
    assert (capture / "data/files/wiki/logo.png").read_bytes() == DW_LOGO
    assert files["wiki:sub:diagram.svg"]["status"] == "saved"
    assert files["unused.pdf"]["status"] == "saved"  # from the media manager only
    assert files["missing.png"]["status"] == "failed:http_404"
    assert result.manifest is not None
    assert result.manifest["coverage"]["skipped"] == [{"reason": "file_failed", "count": 1}]
    # FR-REC-01: the body of a POST is kept in the WARC request record
    bodies = []
    for warc in (capture / "data" / "api").glob("api-*.warc.gz"):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                uri = str(record.rec_headers.get_header("WARC-Target-URI"))
                if record.rec_type == "request" and uri.endswith("/lib/exe/ajax.php"):
                    assert record.http_headers.protocol == "POST"
                    bodies.append(record.content_stream().read())
    assert b"call=medialist&ns=wiki" in bodies


def test_media_that_only_the_warc_files_have(tmp_path: Path) -> None:
    """Their entities come from the list of files, which knows no record (ADR-0047)."""
    with serve_app(FakeDokuWiki()) as (url, _log):
        options = "    payload_policy: warc-only\n"
        project = write_project(tmp_path, f"{url}/dokuwiki/doku.php?id=start", options)
        result = run_project(RunRequest(path=project, storage_root=tmp_path / "s", http_backoff=0))
    assert result.exit_code == 0 and result.capture_dir, result.message
    root = result.capture_dir.resolve()
    files = [e for e in iter_entities(root) if e["kind"] == "file"]
    assert files and all(e["file"] is None for e in files)
    with Contents() as contents:
        read = [contents.file(root, place).read_bytes() for e in files if (place := place_of(e))]
    assert len(read) == len(files) and DW_LOGO in read


def test_one_namespace_current_only(tmp_path: Path) -> None:
    with serve_app(FakeDokuWiki()) as (url, log):
        project = write_project(
            tmp_path,
            f"{url}/dokuwiki/",
            "    namespaces: [wiki:sub]\n    history: false\n    files: false\n",
        )
        result = run_project(RunRequest(path=project, storage_root=tmp_path / "s", http_backoff=0))
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    pages = jsonl(result.capture_dir / "data" / "wiki" / "pages.jsonl")
    assert [p["key"] for p in pages] == ["wiki:sub:deep"]
    assert not any("do=revisions" in p for _, p, _ in log)


def test_parsers() -> None:
    assert base_from_html('<link href="/w/lib/exe/css.php?t=x">', "https://e.org/w/doku.php") == (
        "https://e.org/w/"
    )
    refs = media_refs("{{a.png}} {{:b.jpg|x}} {{ns:c.pdf?linkonly}} {{http://x/y.png}}", "p:q")
    assert refs == {"p:a.png", "b.jpg", "ns:c.pdf"}
    assert base_from_url("https://e.org/wiki/doku.php?id=a") == "https://e.org/wiki/"
    assert base_from_url("https://e.org/wiki/ns:page") == "https://e.org/wiki/"
    parsed = IndexParser.parse(
        '<a class="wikilink1" title="outside">x</a><div id="index__tree">'
        '<a class="idx_dir" href="/doku.php?id=start&amp;idx=a%3Ab">b</a>'
        '<div><a class="wikilink1" href="/a:c" title="a:c">c</a></div></div>'
        '<a class="wikilink1" title="after">y</a>'
    )
    assert parsed.pages == {"a:c": "c"} and parsed.namespaces == {"a:b"}
    revisions = parse_revisions(
        '<form id="page__revisions"><ul><li class="minor"><div class="li">'
        '<a href="/doku.php?id=x&amp;rev=1700000000">x</a><span class="sum">– s</span>'
        "</div></li></ul></form>"
    )
    assert revisions == [
        {"timestamp": 1700000000, "summary": "s", "user": None, "minor": True, "current": False}
    ]
    old_style = parse_revisions(
        '<form id="page__revisions"><ul><li><input name="rev2[]" value="current"/></li>'
        '<li><input type="checkbox" name="rev2[]" value="5"/><a href="?id=x&amp;rev=5">x</a>'
        "</li></ul></form>"
    )
    assert [r["timestamp"] for r in old_style] == [5]
    # the menus of the template "vector" link to the current version by its number
    with_menu = parse_revisions(
        '<form id="page__revisions"><ul><li><input name="rev2[]" value="7"/><a href="/x">x</a>'
        '<span class="sum"> – created</span><span class="user"><bdi>ann</bdi></span> (current)'
        '</li></ul></form><ul><li><a href="/x?do=edit&amp;rev=7">Show pagesource</a></li></ul>'
    )
    assert with_menu == [
        {"timestamp": 7, "summary": "created", "user": "ann", "minor": False, "current": True}
    ]
    assert next_first('<a href="?do=revisions&amp;first=19">', -1) == 19
    assert next_first('<a href="?do=revisions&amp;first=19">', 19) is None


class ClosedSources:
    """FakeDokuWiki that refuses page sources (``export_raw``, ``revisions``) of some pages."""

    def __init__(self, closed: set[str] | None = None) -> None:
        self.wiki = FakeDokuWiki()
        self.closed = closed

    def __call__(self, method: str, path: str, query: dict[str, str], body: bytes) -> Any:
        action = query.get("do")
        if action in ("export_raw", "revisions") and (
            self.closed is None or query.get("id") in self.closed
        ):
            return 403, {"Content-Type": "text/html"}, b"<p>You are not allowed to do this.</p>"
        return self.wiki(method, path, query, body)


def test_every_page_refused_needs_access(tmp_path: Path) -> None:
    """A wiki that closes every page source to anonymous readers: exit 4, not "complete"."""
    with serve_app(ClosedSources()) as (url, _log):
        project = write_project(tmp_path, f"{url}/dokuwiki/doku.php?id=start")
        result = run_project(RunRequest(path=project, storage_root=tmp_path / "s", http_backoff=0))
    assert result.exit_code == 4, result.message
    assert result.message is not None and "login" in result.message
    assert result.manifest is not None
    assert result.manifest["status"] == "partial"
    coverage = result.manifest["coverage"]
    assert coverage["complete"] is False
    assert len(coverage["failed_pages"]) == 4


def test_failed_pages_make_the_capture_partial(tmp_path: Path) -> None:
    """One refused page: the others are saved and the run exits 3 (partial)."""
    with serve_app(ClosedSources({"wiki:syntax"})) as (url, _log):
        project = write_project(tmp_path, f"{url}/dokuwiki/doku.php?id=start")
        result = run_project(RunRequest(path=project, storage_root=tmp_path / "s", http_backoff=0))
    assert result.exit_code == 3, result.message
    assert result.message is not None and "failed pages are not saved: 1" in result.message
    assert result.capture_dir is not None
    pages = jsonl(result.capture_dir / "data" / "wiki" / "pages.jsonl")
    assert "wiki:syntax" not in {p["key"] for p in pages}
    assert {"start", "wiki:welcome", "wiki:sub:deep"} <= {p["key"] for p in pages}
    assert result.manifest is not None
    assert [f["page"] for f in result.manifest["coverage"]["failed_pages"]] == ["wiki:syntax"]
