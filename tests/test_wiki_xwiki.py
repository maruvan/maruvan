from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import bagit

from maruvan_core.runner import RunRequest, run_project
from maruvan_strategies.wiki.xwiki import iso_time, rest_from_html, space_path
from wiki_servers import XW_LOGO, FakeXWiki, serve_app


def write_project(directory: Path, url: str, options: str = "") -> Path:
    path = directory / "xw.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: xw\ntitle: XWiki\n'
        "description: An XWiki wiki.\n"
        f"target:\n  url: {url}\n  type: website.xwiki\n  scope: site\n"
        "network:\n  per_host_rps: 1000\n"
        "strategy:\n  id: wiki.xwiki.api\n" + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def jsonl(path: Path) -> list[dict[str, Any]]:
    opener: Any = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def test_pages_versions_and_attachments(tmp_path: Path) -> None:
    app = FakeXWiki()
    with serve_app(app) as (url, _log):
        app.base = url
        project = write_project(tmp_path, f"{url}/xwiki/bin/view/Main/")
        result = run_project(RunRequest(path=project, storage_root=tmp_path / "s", http_backoff=0))
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None
    bagit.Bag(str(capture)).validate()
    wiki_dir = capture / "data" / "wiki"
    site = json.loads((wiki_dir / "site.json").read_text(encoding="utf-8"))
    assert site["api"] == f"{url}/xwiki/rest" and site["generator"] == "XWiki 16.10.5"
    pages = {p["key"]: p for p in jsonl(wiki_dir / "pages.jsonl")}
    assert set(pages) == {
        "xwiki:Main.WebHome",
        "xwiki:Help.Guide.WebHome",
        "xwiki:Blog.Post",
        "xwiki:XWiki.XWikiPreferences",
    }
    # a blog post keeps its text in an object: the objects are saved without class data
    post = pages["xwiki:Blog.Post"]
    assert post["objects"] == [
        {
            "class": "Blog.BlogPostClass",
            "number": 0,
            "guid": "g1",
            "headline": "h",
            "properties": {
                "title": "Release notes",
                "content": "We **shipped**.",
                "published": "1",
            },
            "types": {"title": "String", "content": "TextArea", "published": "Boolean"},
        }
    ]
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        entities = {e["native_id"]: e for e in map(json.loads, fh)}
    assert entities["xwiki:Blog.Post"]["text"] == "Release notes\n\nWe **shipped**."
    assert (
        entities["xwiki:Blog.Post"]["content_hash"]
        != entities["xwiki:XWiki.XWikiPreferences"]["content_hash"]
    )
    home = pages["xwiki:Main.WebHome"]
    assert home["revisions"] == 3 and home["history"] == "full" and home["title"] == "Home"
    assert home["created_at"] == "2023-07-22T04:26:40Z" and home["syntax"] == "xwiki/2.1"
    revisions = [r for r in jsonl(wiki_dir / "revisions.jsonl.gz") if r["page"] == home["key"]]
    assert [r["revision"] for r in revisions] == ["1.1", "1.2", "2.1"]
    assert [r["minor"] for r in revisions] == [False, True, False]
    assert revisions[2]["content"] == "= Home =\nv2" and revisions[2]["format"] == "xwiki/2.1"
    [attachment] = jsonl(wiki_dir / "files.jsonl")
    assert attachment["path"] == "data/files/Main/WebHome/logo.png"
    assert (capture / "data/files/Main/WebHome/logo.png").read_bytes() == XW_LOGO


def test_one_space_with_nested_spaces(tmp_path: Path) -> None:
    app = FakeXWiki()
    with serve_app(app) as (url, _log):
        app.base = url
        project = write_project(
            tmp_path,
            f"{url}/xwiki/bin/view/Main/",
            f"    rest_url: {url}/xwiki/rest\n    spaces: [Help]\n    history: false\n",
        )
        result = run_project(RunRequest(path=project, storage_root=tmp_path / "s", http_backoff=0))
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    pages = jsonl(result.capture_dir / "data" / "wiki" / "pages.jsonl")
    assert [p["key"] for p in pages] == ["xwiki:Help.Guide.WebHome"]


def test_helpers() -> None:
    rest, wiki = rest_from_html(
        '<html data-xwiki-wiki="sub" data-xwiki-rest-url="/xwiki/rest/wikis/sub/spaces/A/pages/B">',
        "https://x.org/xwiki/bin/view/A/B",
    )
    assert rest == "https://x.org/xwiki/rest" and wiki == "sub"
    assert space_path("A.B\\.C") == ["A", "B.C"]
    assert iso_time(0) == "1970-01-01T00:00:00Z" and iso_time(None) is None
