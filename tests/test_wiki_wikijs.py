from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import bagit
from jsonschema import Draft202012Validator
from warcio.archiveiterator import ArchiveIterator

import maruvan_schemas
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, run_project
from maruvan_strategies.wiki.wikijs import rendered_from_html, site_config, source_from_html
from wiki_servers import WJ_LOGO, FakeWikiJs, serve_app


def write_project(directory: Path, url: str, options: str = "") -> Path:
    path = directory / "wj.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: wj\ntitle: Wiki.js\n'
        "description: A Wiki.js wiki.\n"
        f"target:\n  url: {url}\n  type: website.wikijs\n  scope: site\n"
        "network:\n  per_host_rps: 1000\n"
        "strategy:\n  id: wiki.wikijs.graphql\n" + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def jsonl(path: Path) -> list[dict[str, Any]]:
    opener: Any = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def test_default_guest_gets_rendered_pages(tmp_path: Path) -> None:
    """Default Guests group: no read:source, no read:history."""
    events: list[dict[str, Any]] = []
    with serve_app(FakeWikiJs()) as (url, log):
        project = write_project(tmp_path, f"{url}/en/home")
        result = run_project(
            RunRequest(
                path=project,
                storage_root=tmp_path / "s",
                events=Emitter(events.append),
                http_backoff=0,
            )
        )
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None
    bagit.Bag(str(capture)).validate()
    wiki_dir = capture / "data" / "wiki"
    site = json.loads((wiki_dir / "site.json").read_text(encoding="utf-8"))
    assert site["name"] == "Docs Wiki" and site["api"] == f"{url}/graphql"
    assert site["rights"] == {"source": False, "history": False, "comments": True}
    pages = {p["key"]: p for p in jsonl(wiki_dir / "pages.jsonl")}
    home = pages["1"]
    assert home["source"] == "rendered" and home["history"] == "latest"
    assert home["url"] == f"{url}/en/home" and home["tags"] == ["start"]
    assert home["comments"][0]["author"]["name"] == "Cid"
    [rev] = [r for r in jsonl(wiki_dir / "revisions.jsonl.gz") if r["page"] == "1"]
    assert rev["format"] == "html-rendered" and "<h1>Home</h1>" in rev["content"]
    assert rev["author"]["name"] == "Bob"
    warnings = [e["message"] for e in events if e["event"] == "warning"]
    assert sum("read:source" in w for w in warnings) == 1  # said once, not per page
    assert sum("read:history" in w for w in warnings) == 1
    assert sum("/s/en/" in p for _, p, _ in log) == 1  # not asked again after a 403
    files = {f["name"]: f for f in jsonl(wiki_dir / "files.jsonl")}
    assert files["logo.png"]["status"] == "saved"
    assert (capture / "data/files/logo.png").read_bytes() == WJ_LOGO
    assert files["manual.pdf"]["path"] == "data/files/docs/manual.pdf"
    assert files["notes.md"]["status"] == "skipped:no_url"  # served as a page by Wiki.js
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        entities = [json.loads(line) for line in fh]
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in entities:
        validator.validate(entity)
    page = next(e for e in entities if e["native_id"] == "1")
    assert page["text"] == "Home Welcome & hello"


def test_guest_with_source_and_history(tmp_path: Path) -> None:
    with serve_app(FakeWikiJs(source=True, history=True)) as (url, _log):
        project = write_project(tmp_path, f"{url}/en/home")
        result = run_project(RunRequest(path=project, storage_root=tmp_path / "s", http_backoff=0))
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None
    wiki_dir = capture / "data" / "wiki"
    home = next(p for p in jsonl(wiki_dir / "pages.jsonl") if p["key"] == "1")
    assert home["source"] == "source" and home["history"] == "full" and home["revisions"] == 3
    revisions = [r for r in jsonl(wiki_dir / "revisions.jsonl.gz") if r["page"] == "1"]
    assert [r["revision"] for r in revisions] == ["10", "11", "current"]
    assert revisions[0]["content"] == "# Home v1" and revisions[0]["author"]["name"] == "Ann"
    assert revisions[2]["content"] == "# Home\n\nWelcome & hello"
    assert revisions[2]["format"] == "markdown"
    # FR-REC-01: GraphQL queries are POST requests with their body in the WARC
    bodies = []
    for warc in (capture / "data" / "api").glob("api-*.warc.gz"):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                if record.rec_type == "request" and str(
                    record.rec_headers.get_header("WARC-Target-URI")
                ).endswith("/graphql"):
                    bodies.append(record.content_stream().read())
    assert any(b"history(id: $id" in body for body in bodies)


def test_parsers() -> None:
    assert site_config('<script>var siteConfig = {"title":"T","lang":"de"};</script>') == {
        "title": "T",
        "lang": "de",
    }
    assert source_from_html("<code v-pre>a &lt;b&gt; &amp; c</code>") == "a <b> & c"
    content, attrs = rendered_from_html(
        '<page title="X" author-name="A &amp; B"><template slot="contents"><p>hi</p></template>'
    )
    assert content == "<p>hi</p>" and attrs["author-name"] == "A & B"
