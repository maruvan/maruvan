"""Links that only code names (FR-CRW-14): event handlers, ``javascript:`` links and the
``background`` attribute, and the saved pages of an interrupted capture read again when
the rules that find links have changed since it started."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from databases import database
from http_server import Handler, serve
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.warcread import saved_responses
from maruvan_strategies import web_site_http
from maruvan_strategies.htmlparse import ParsedPage, js_urls, parse_html
from maruvan_strategies.web_site_http import LINK_RULES, LINKS, Crawl

FAST = "network:\n  per_host_rps: 1000\n  per_host_connections: 4\n"
# one worker, pages before their files: the order of the crawl is the same in every run;
# the sitemap of the test server lists the pages of another test site
ONE = "    concurrency: 1\n    priority: [page]\n    use_sitemaps: false\n"
HIDDEN = ("pic/one.jpg", "pic/two.jpg", "docs/paper.pdf", "audio/song.mp3")
BACKGROUNDS = ("bg.gif", "cell.gif")


class Stop(BaseException):
    """Ends a run in the middle, as a kill does."""


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def project(tmp_path: Path, url: str, options: str = ONE) -> Path:
    path = tmp_path / "site.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: hidden-site\ntitle: Hidden\n'
        f"description: Links in code.\ntarget:\n  url: {url}\n{FAST}"
        f"strategy:\n  id: web.site.http\n  options:\n{options}",
        encoding="utf-8",
    )
    return path


def run(path: Path, storage: Path, **kwargs: Any) -> RunResult:
    return run_project(RunRequest(path=path, storage_root=storage, http_backoff=0, **kwargs))


def saved(capture: Path) -> set[str]:
    lines = (capture / "data/web/indexes/index.cdxj").read_text(encoding="utf-8").splitlines()
    return {json.loads(line.split(" ", 2)[2])["url"] for line in lines}


def meta(capture: Path, key: str) -> Any:
    with database(capture / ".tmp/frontier.sqlite") as db:
        row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def earlier_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """The link rules before event handlers and ``background`` were read."""
    real = parse_html

    def parse(text: str, url: str, encoding: str = "utf-8") -> ParsedPage:
        page = real(text, url, encoding)
        page.handler_links = []
        page.links = [link for link in page.links if not link[0].endswith(".gif")]
        return page

    monkeypatch.setattr(web_site_http, "parse_html", parse)
    monkeypatch.setattr(web_site_http, "LINK_RULES", LINK_RULES - 1)


def stop_at_the_last_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """The run ends when the response of /hid/c.htm is in the WARC file, before its links
    are looked at: /hid/, a.htm and b.htm are finished."""
    follow = Crawl._follow

    def stopping(self: Crawl, frontier: Any, item: Any, *args: Any) -> None:
        if item.url.endswith("/hid/c.htm"):
            raise Stop
        follow(self, frontier, item, *args)

    monkeypatch.setattr(Crawl, "_follow", stopping)


def interrupted(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch, *, earlier: bool
) -> tuple[Path, Path, Path]:
    """A capture of /hid/ that stopped before its last page: the project file, the storage
    and the folder of the capture."""
    Handler.hits.clear()
    path, storage = project(tmp_path, f"{base_url}/hid/"), tmp_path / "storage"
    with monkeypatch.context() as patch:
        if earlier:
            earlier_rules(patch)
        stop_at_the_last_page(patch)
        with pytest.raises(Stop):
            run(path, storage)
    [partial] = storage.glob("collections/*/projects/*/captures/*.partial")
    return path, storage, partial


def test_fr_crw_14_the_version_is_the_last_one_that_is_described() -> None:
    """Rules that are described without a new number would leave the captures of the rules
    before without their links, and nothing would tell it."""
    body = ast.parse(Path(web_site_http.__file__).read_text(encoding="utf-8")).body
    [described] = [
        text.value.value
        for rules, text in pairwise(body)
        if isinstance(rules, ast.Assign)
        and ast.unparse(rules.targets[0]) == "LINK_RULES"
        and isinstance(text, ast.Expr)
        and isinstance(text.value, ast.Constant)
    ]
    versions = [int(number) for number in re.findall(r"^(\d+): ", str(described), re.MULTILINE)]
    assert versions == list(range(2, LINK_RULES + 1))


def test_fr_crw_14_code_that_names_a_file() -> None:
    def found(code: str) -> list[tuple[str, str]]:
        return [(value, kind) for value, kind in js_urls(code, relative=True)]

    caption = "showimg('../../pictures/BPU-061-.jpg', 'A print: «Ilya Muromets»')"
    assert found(caption) == [("../../pictures/BPU-061-.jpg", "requisite")]
    assert js_urls(caption) == []  # a script file may be used by pages of any folder
    assert found("window.open('doc/x.pdf', 'w', 'width=300,height=60')") == [("doc/x.pdf", "page")]
    assert found("go('/a/b.djvu'); go(\"http://h/x\")") == [
        ("/a/b.djvu", "page"),
        ("http://h/x", "page"),
    ]
    assert found("location = 'next.htm#top'; f('a.asp?x=1&y=2')") == [
        ("next.htm#top", "page"),
        ("a.asp?x=1&y=2", "page"),
    ]
    assert found("play('записи/Песня.mp3')") == [("записи/Песня.mp3", "requisite")]
    # a name that is built, a MIME type, a number, a host, a sentence: not files
    assert found("go(base + n + '.jpg'); open('..jpg')") == []
    assert found("x = 'text/javascript'; y = '1.2'; z = 'www.example.com'") == []
    assert found("alert('Saved as report.pdf')") == []


def test_fr_crw_14_handlers_and_backgrounds_of_a_page() -> None:
    html = (
        "<html><head><base href='http://h/sub/'></head><body background='bg.gif'>"
        "<table background='/t.gif'><tr><td background='../c.png'>"
        "<a href='#' onclick=\"showimg('../pictures/a.jpg', 'Caption one')\">1</a>"
        "<a href=\"javascript:openDoc('docs/b.pdf')\">2</a>"
        "<a href='JavaScript:void(0)' onClick='return play(\"audio/c.mp3\")'>3</a>"
        "<div background='no.gif'></div></td></tr></table></body></html>"
    )
    page = parse_html(html, "http://h/dir/page.htm", "windows-1251")
    assert page.links == [
        ("http://h/sub/bg.gif", "requisite"),
        ("http://h/t.gif", "requisite"),
        ("http://h/c.png", "requisite"),
    ]
    assert page.hints["http://h/t.gif"] == "image"
    assert page.handler_links == [
        ("http://h/pictures/a.jpg", "requisite"),
        ("http://h/sub/docs/b.pdf", "page"),
        ("http://h/sub/audio/c.mp3", "requisite"),
    ]


def test_fr_crw_14_files_named_by_handlers_are_saved(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/hid/"), tmp_path / "storage")
    assert result.exit_code == 0 and result.capture_dir, result.message
    urls = saved(result.capture_dir)
    for name in (*HIDDEN, *BACKGROUNDS):
        assert f"{base_url}/hid/{name}" in urls, name
    assert not any(url.endswith("/.jpg") for url in urls)  # base + n + '.jpg' is not a file

    off = project(tmp_path, f"{base_url}/hid/", ONE + "    js_link_extraction: false\n")
    result = run(off, tmp_path / "off")
    assert result.exit_code == 0 and result.capture_dir, result.message
    urls = saved(result.capture_dir)
    assert not any(f"{base_url}/hid/{name}" in urls for name in HIDDEN)
    assert all(f"{base_url}/hid/{name}" in urls for name in BACKGROUNDS)  # plain HTML


def test_fr_crw_14_resume_reads_the_saved_pages_again(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, storage, partial = interrupted(tmp_path, base_url, monkeypatch, earlier=True)
    assert meta(partial, LINKS) == {"rules": LINK_RULES - 1, "done": True}
    # a capture of a version that did not keep the rules it was read with
    with database(partial / ".tmp/frontier.sqlite") as db:
        db.execute("DELETE FROM meta WHERE key = ?", (LINKS,))
    finished = [f"/hid/{name}" for name in ("", "a.htm", "b.htm")]
    assert [Handler.hits[name] for name in finished] == [1, 1, 1]
    assert not any(Handler.hits[f"/hid/{name}"] for name in (*HIDDEN, *BACKGROUNDS))

    events: list[dict[str, Any]] = []
    result = run(path, storage, events=Emitter(events.append))
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert result.capture_dir.name == partial.name.removesuffix(".partial")
    messages = [str(event.get("message")) for event in events if event["event"] == "log"]
    assert any("reading its saved pages again (1 WARC files)" in text for text in messages)
    # one.jpg, paper.pdf and song.mp3, bg.gif and cell.gif are on the pages saved before
    assert any("5 more URLs queued" in text for text in messages), messages

    urls = saved(result.capture_dir)
    for name in (*HIDDEN, *BACKGROUNDS):
        assert f"{base_url}/hid/{name}" in urls, name
        assert Handler.hits[f"/hid/{name}"] == 1, name
    # the pages that were saved are not asked for again; the one in flight is
    assert [Handler.hits[name] for name in finished] == [1, 1, 1]
    assert Handler.hits["/hid/c.htm"] == 2
    lines = (result.capture_dir / "data/web/pages/pages.jsonl").read_text("utf-8").splitlines()
    listed = [json.loads(line)["url"] for line in lines[1:]]
    assert sorted(listed) == sorted(f"{base_url}/hid/{n}" for n in ("", "a.htm", "b.htm", "c.htm"))


def test_fr_crw_14_resume_under_the_same_rules_reads_nothing_again(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, storage, partial = interrupted(tmp_path, base_url, monkeypatch, earlier=False)
    assert meta(partial, LINKS) == {"rules": LINK_RULES, "done": True}

    def never(self: Crawl, *args: Any) -> None:
        raise AssertionError("the saved pages were read again")

    monkeypatch.setattr(Crawl, "_reread", never)
    result = run(path, storage)
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert f"{base_url}/hid/pic/two.jpg" in saved(result.capture_dir)


def test_fr_crw_14_interrupted_reading_goes_on(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, storage, partial = interrupted(tmp_path, base_url, monkeypatch, earlier=True)

    with monkeypatch.context() as patch:
        patch.setattr(web_site_http, "REPLAY_BATCH", 2)
        look, looked = Crawl._look_again, [0]

        def stop_after_a_while(self: Crawl, *args: Any) -> None:
            looked[0] += 1
            if looked[0] == 4:  # one batch is on the disk, the second is not
                raise Stop
            look(self, *args)

        patch.setattr(Crawl, "_look_again", stop_after_a_while)
        with pytest.raises(Stop):
            run(path, storage)
    state = meta(partial, LINKS)
    assert state["rules"] == LINK_RULES and not state["done"]
    assert state["records"] == 2 and state["offset"] > 0

    result = run(path, storage)
    assert result.exit_code == 0 and result.capture_dir, result.message
    urls = saved(result.capture_dir)
    for name in (*HIDDEN, *BACKGROUNDS):
        assert f"{base_url}/hid/{name}" in urls, name
        assert Handler.hits[f"/hid/{name}"] == 1, name
    assert [Handler.hits[f"/hid/{name}"] for name in ("", "a.htm", "b.htm")] == [1, 1, 1]


def test_saved_responses_leaves_unwanted_bodies(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/hid/"), tmp_path / "storage")
    assert result.capture_dir
    [warc] = sorted((result.capture_dir / "data/web/archive").glob("*.warc.gz"))
    whole = list(saved_responses(warc, tmp_path))
    pages = list(saved_responses(warc, tmp_path, bodies=lambda url, status, mime: "html" in mime))
    assert [(s.offset, s.length, s.captured.url) for s in pages] == [
        (s.offset, s.length, s.captured.url) for s in whole
    ]
    for one, full in zip(pages, whole, strict=True):
        assert one.body == (full.captured.mime == "text/html")
        if one.body:
            assert one.captured.body_path.read_bytes() == full.captured.body_path.read_bytes()
            assert one.captured.sha256 == full.captured.sha256
        else:
            assert not one.captured.body_path.exists() and one.captured.size == 0
            one.captured.body_path.unlink(missing_ok=True)  # as a caller does: no error
    assert any(not s.body for s in pages) and any(s.body for s in pages)
