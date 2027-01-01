"""An answer that breaks off in its body is asked for again, and then ends a run with an exit
code and what was saved, never with an error of httpx (FR-JOB-07)."""

from __future__ import annotations

import asyncio
import gzip
import json
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any

import bagit
import httpx
import pytest
from warcio.archiveiterator import ArchiveIterator

from breaking_server import Front, How, serve_front
from maruvan_core.errors import ConnectionLost, MaruvanError, Unreachable
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import HttpSession, error_class
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.warc import WarcRecorder
from maruvan_strategies.listed import MAX_LOST
from nextcloud_server import NextcloudConfig, ShareConfig, serve_nextcloud
from s3_server import S3Config, S3Object, serve_s3
from wiki_servers import (
    FakeConfluence,
    FakeMediaWiki,
    FakeWikiJs,
    FakeXWiki,
    Reply,
    html_reply,
    serve_app,
)

BODY = b"0123456789" * 20_000


class First:
    """Breaks off the first ``times`` answers whose path has ``part``."""

    def __init__(self, part: str, times: int = 10**9, how: How = "close") -> None:
        self.part, self.left, self.how = part, times, how

    def __call__(self, method: str, path: str) -> How:
        if self.part not in path or not self.left:
            return None
        self.left -= 1
        return self.how


# --- the session --------------------------------------------------------------------------


def answer(method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
    if path == "/moved":
        return 302, {"Location": "/file", "Content-Type": "text/plain"}, b"it is over there"
    return 200, {"Content-Type": "text/plain"}, body or BODY


@pytest.fixture
def front() -> Iterator[Front]:
    with serve_app(answer) as (url, _), serve_front(url) as front:
        yield front


def ask[T](work: Callable[[HttpSession], Coroutine[Any, Any, T]], temp: Path, **settings: Any) -> T:
    async def main() -> T:
        settings.setdefault("retries", 2)
        async with HttpSession(
            user_agent="test", backoff=0.0, temp_dir=temp, **settings
        ) as session:
            return await work(session)

    return asyncio.run(main())


@pytest.mark.parametrize("method", ["GET", "POST", "PROPFIND"])
def test_capture_asks_again_for_a_body_that_broke_off(
    tmp_path: Path, front: Front, method: str
) -> None:
    front.breaks = First("/file", 2)
    sent = b"question " * 100 if method != "GET" else None
    captured = ask(
        lambda http: http.capture(front.url + "/file", method=method, content=sent), tmp_path
    )
    assert captured.body_path.read_bytes() == (sent or BODY)
    assert captured.size == len(sent or BODY) and captured.truncated is None
    assert (captured.method, captured.request_body) == (method, sent)
    assert front.requests == [(method, "/file")] * 3
    assert list(tmp_path.iterdir()) == [captured.body_path]  # nothing of the broken answers


@pytest.mark.parametrize("retries", [0, 2])
@pytest.mark.parametrize("name", ["capture", "fetch"])
def test_a_body_that_always_breaks_off(
    tmp_path: Path, front: Front, name: str, retries: int
) -> None:
    front.breaks = First("/file")
    events: list[dict[str, Any]] = []
    with pytest.raises(ConnectionLost) as caught:
        ask(
            lambda http: getattr(http, name)(front.url + "/file?token=secret"),
            tmp_path,
            retries=retries,
            events=Emitter(events.append),
        )
    error = caught.value
    assert error.exit_code == ExitCode.ERROR and error.error_class == "network"
    assert error.nothing_saved
    assert isinstance(error.__cause__, httpx.RemoteProtocolError)
    assert error_class(error) == "network"
    assert str(error).startswith(f"network error for {front.url}/file?token=")
    waits = [event["message"] for event in events if event["event"] == "wait"]
    assert len(front.requests) == retries + 1 and len(waits) == retries
    assert "secret" not in str(error) + "".join(waits)  # FR-REC-02
    assert not list(tmp_path.iterdir())


def test_a_body_that_stops_coming_is_a_timeout(tmp_path: Path, front: Front) -> None:
    front.breaks = First("/file", how="stall")
    with pytest.raises(ConnectionLost) as caught:
        ask(lambda http: http.capture(front.url + "/file"), tmp_path, retries=0, timeout=0.2)
    assert error_class(caught.value) == "timeout"
    assert not list(tmp_path.iterdir())


def test_retries_of_the_call_win(tmp_path: Path, front: Front) -> None:
    """``web.site.http`` asks once and puts the page back in its queue (FR-CRW-09)."""
    front.breaks = First("/file")
    with pytest.raises(ConnectionLost):
        ask(lambda http: http.capture(front.url + "/file", retries=0), tmp_path, retries=5)
    assert len(front.requests) == 1


def test_an_answer_before_is_something_to_continue(tmp_path: Path, front: Front) -> None:
    front.breaks = First("/other", how="gone")

    async def work(http: HttpSession) -> Unreachable:
        await http.capture(front.url + "/file")
        with pytest.raises(Unreachable) as caught:
            await http.capture(front.url + "/other")
        return caught.value

    assert not ask(work, tmp_path).nothing_saved


def test_fetch_needs_only_the_beginning(tmp_path: Path, front: Front) -> None:
    front.breaks = First("")  # the body of the redirect is not read either
    fetched = ask(lambda http: http.fetch(front.url + "/moved", max_bytes=1000), tmp_path)
    assert fetched.body == BODY[:1000] and fetched.redirects == [front.url + "/moved"]
    assert front.requests == [("GET", "/moved"), ("GET", "/file")]


def test_fetch_asks_again(tmp_path: Path, front: Front) -> None:
    front.breaks = First("/file", 1)
    fetched = ask(lambda http: http.fetch(front.url + "/moved"), tmp_path)
    assert fetched.body == BODY
    assert front.requests == [("GET", "/moved"), ("GET", "/file"), ("GET", "/file")]


def test_a_redirect_whose_body_breaks_off(tmp_path: Path, front: Front) -> None:
    front.breaks = First("/moved", 1)
    recorder = WarcRecorder(tmp_path / "warc", "test", {})
    exchange = ask(lambda http: http.download(front.url + "/moved"), tmp_path, recorder=recorder)
    recorder.close()
    assert exchange.body_path.read_bytes() == BODY and not exchange.parts
    assert front.requests == [("GET", "/moved"), ("GET", "/moved"), ("GET", "/file")]
    [warc] = recorder.files
    with warc.open("rb") as fh:
        bodies = [
            r.content_stream().read() for r in ArchiveIterator(fh) if r.rec_type == "response"
        ]
    assert bodies == [b"it is over there"]

    exchange.body_path.unlink()
    front.breaks = First("/moved")
    with pytest.raises(ConnectionLost):
        ask(lambda http: http.download(front.url + "/moved"), tmp_path)
    assert not list(tmp_path.glob("maruvan-*"))


def packed(body: bytes, encoding: str) -> Callable[..., Reply]:
    """A site that sends ``body`` as it is and says that it is in ``encoding``."""

    def site(method: str, path: str, query: dict[str, str], sent: bytes) -> Reply:
        headers = {"Content-Type": "text/plain", "Content-Encoding": encoding}
        if path == "/moved":
            return 302, {**headers, "Location": "/plain"}, body
        if path == "/plain":
            return 200, {"Content-Type": "text/plain"}, BODY
        return 200, headers, body

    return site


@pytest.mark.parametrize("encoding", ["gzip", "deflate"])
def test_fetch_of_a_body_that_is_not_in_its_encoding(tmp_path: Path, encoding: str) -> None:
    """The same question gets the same answer, so it is asked once; not a matter of the network."""
    with serve_app(packed(b"not packed at all", encoding)) as (url, _), serve_front(url) as front:
        with pytest.raises(MaruvanError) as caught:
            ask(lambda http: http.fetch(front.url + "/file?token=secret"), tmp_path)
        error = caught.value
        assert type(error) is MaruvanError and error.exit_code == ExitCode.ERROR
        assert isinstance(error.__cause__, httpx.DecodingError)
        assert str(error).startswith(f"cannot read the answer of {front.url}/file?token=")
        assert encoding in str(error) and "secret" not in str(error)  # FR-REC-02
        assert len(front.requests) == 1
        # what is saved is saved as it came (FR-REC-01)
        captured = ask(lambda http: http.capture(front.url + "/file"), tmp_path)
        assert captured.body_path.read_bytes() == b"not packed at all"


@pytest.mark.parametrize("body", [b"not packed at all", gzip.compress(b"it is over there")])
def test_the_body_of_a_redirect_is_saved_as_it_came(tmp_path: Path, body: bytes) -> None:
    """Its record has the header Content-Encoding, so its body is not unpacked (FR-REC-01)."""
    recorder = WarcRecorder(tmp_path / "warc", "test", {})
    with serve_app(packed(body, "gzip")) as (url, _):
        exchange = ask(lambda http: http.download(url + "/moved"), tmp_path, recorder=recorder)
    recorder.close()
    assert exchange.body_path.read_bytes() == BODY
    [warc] = recorder.files
    with warc.open("rb") as fh:
        [saved] = [r.raw_stream.read() for r in ArchiveIterator(fh) if r.rec_type == "response"]
    assert saved == body


# --- whole runs ---------------------------------------------------------------------------


def write_project(directory: Path, strategy: str, url: str, kind: str, options: str = "") -> Path:
    path = directory / "broken.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\n'
        "name: broken\ntitle: Broken\ndescription: A server that breaks off its answers.\n"
        f"target:\n  url: {url}\n  type: {kind}\n"
        "network:\n  per_host_rps: 1000\n"
        f"strategy:\n  id: {strategy}\n" + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def run(
    project: Path, events: list[dict[str, Any]] | None = None, dry_run: bool = False
) -> RunResult:
    return run_project(
        RunRequest(
            path=project,
            dry_run=dry_run,
            storage_root=project.parent / "storage",
            events=Emitter(events.append if events is not None else None),
            http_backoff=0.0,
            http_retries=1,
        )
    )


def captures(project: Path) -> list[Path]:
    found = (project.parent / "storage").rglob("captures/*")
    return sorted(path for path in found if path.is_dir())


def partial(project: Path) -> Path:
    [capture] = captures(project)
    assert capture.name.endswith(".partial")
    return capture


def lines(path: Path) -> list[dict[str, Any]]:
    opener: Any = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def files_of(capture: Path) -> dict[str, bytes]:
    root = capture / "data" / "files"
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    ("strategy", "path", "kind", "code"),
    [
        ("file.http", "/report.pdf", "file", ExitCode.ERROR),
        ("feed.rss", "/feed.xml", "feed", ExitCode.ERROR),
        ("storage.s3.public", "/bucket/", "storage.s3", ExitCode.ERROR),
        ("cloud.nextcloud.public", "/s/Token1234567", "cloud.nextcloud", ExitCode.ERROR),
        ("wiki.mediawiki.api", "/", "website.mediawiki", ExitCode.ERROR),
        ("wiki.dokuwiki.api", "/doku.php", "website.dokuwiki", ExitCode.ERROR),
        ("wiki.confluence.api", "/", "website.confluence", ExitCode.ERROR),
        ("wiki.wikijs.graphql", "/", "website.wikijs", ExitCode.ERROR),
        ("wiki.xwiki.api", "/", "website.xwiki", ExitCode.ERROR),
        ("telegram.channel.preview", "/somechannel", "telegram.channel", ExitCode.ERROR),
        ("web.site.http", "/", "website", ExitCode.UNAVAILABLE),
    ],
)
def test_a_server_that_breaks_off_every_answer(
    tmp_path: Path, front: Front, strategy: str, path: str, kind: str, code: ExitCode
) -> None:
    """The run says what happened, and nothing is kept of nothing."""
    front.breaks = First("")
    result = run(write_project(tmp_path, strategy, front.url + path, kind))
    assert result.exit_code == code, result.message
    assert "RemoteProtocolError: peer closed connection" in (result.message or "")
    assert not captures(tmp_path / "broken.yaml")


def test_a_dry_run_of_an_answer_that_cannot_be_read(tmp_path: Path) -> None:
    with serve_app(packed(b"not packed at all", "gzip")) as (url, _):
        address = url + "/somechannel"
        project = write_project(tmp_path, "telegram.channel.preview", address, "telegram.channel")
        result = run(project, dry_run=True)
    assert (result.exit_code, result.error_class) == (ExitCode.ERROR, "error"), result.message
    assert "cannot read the answer of" in (result.message or "")


@pytest.mark.parametrize(
    ("strategy", "kind", "app", "api"),
    [
        ("wiki.mediawiki.api", "website.mediawiki", FakeMediaWiki, "api.php"),
        ("wiki.confluence.api", "website.confluence", FakeConfluence, "/rest/api/"),
        ("wiki.wikijs.graphql", "website.wikijs", FakeWikiJs, "/graphql"),
        ("wiki.xwiki.api", "website.xwiki", FakeXWiki, "/rest"),
    ],
)
def test_a_broken_answer_is_no_wrong_address_of_an_api(
    tmp_path: Path, strategy: str, kind: str, app: Callable[[], Any], api: str
) -> None:
    """The wiki is there: the run does not ask for the address of the API (exit code 2)."""
    wiki = app()
    with serve_app(wiki) as (url, _), serve_front(url) as front:
        wiki.base = front.url
        front.breaks = First(api)
        result = run(write_project(tmp_path, strategy, front.url + "/", kind))
    assert (result.exit_code, result.error_class) == (ExitCode.ERROR, "network"), result.message


def test_a_wiki_keeps_its_pages(tmp_path: Path) -> None:
    """The list of files breaks off when all pages are saved: the next run goes on there."""
    wiki = FakeMediaWiki()
    wiki.lag_once = False
    with serve_app(wiki) as (url, _), serve_front(url) as front:
        wiki.base = front.url
        front.breaks = First("list=allimages")
        project = write_project(tmp_path, "wiki.mediawiki.api", front.url, "website.mediawiki")
        events: list[dict[str, Any]] = []
        result = run(project, events)
        assert (result.exit_code, result.error_class) == (ExitCode.ERROR, "network")
        kept = partial(project)
        assert any("partial capture kept" in event.get("message", "") for event in events)

        front.breaks = First("list=allimages", 1)
        front.requests.clear()
        result = run(project)
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.capture_dir.name == kept.name.removesuffix(".partial")
    assert captures(project) == [result.capture_dir]
    assert not front.asked("pageids=")  # no page again
    data = result.capture_dir / "data" / "wiki"
    assert len(lines(data / "pages.jsonl")) == 4
    assert "saved" in {row["status"] for row in lines(data / "files.jsonl")}
    bagit.Bag(str(result.capture_dir)).validate()


def test_a_wiki_goes_on_after_one_broken_file(tmp_path: Path) -> None:
    wiki = FakeMediaWiki()
    wiki.lag_once = False
    with serve_app(wiki) as (url, _), serve_front(url) as front:
        wiki.base = front.url
        front.breaks = First("/images/Logo.png")
        result = run(write_project(tmp_path, "wiki.mediawiki.api", front.url, "website.mediawiki"))
    assert result.capture_dir and result.manifest, result.message
    [row] = [
        row
        for row in lines(result.capture_dir / "data" / "wiki" / "files.jsonl")
        if row["name"] == "Logo.png"
    ]
    assert row["status"].startswith("failed:network error for ")
    assert len(lines(result.capture_dir / "data" / "wiki" / "pages.jsonl")) == 4


BUCKET = {f"{n:02}.txt": S3Object(f"object {n} ".encode() * 50) for n in range(12)}


@pytest.fixture
def bucket(tmp_path: Path) -> Iterator[tuple[Front, Path]]:
    with serve_s3(S3Config({"open": BUCKET})) as url, serve_front(url) as front:
        address = front.url + "/open/"
        yield front, write_project(tmp_path, "storage.s3.public", address, "storage.s3", PAGED)


PAGED = "    page_size: 5\n"


def test_a_bucket_goes_on_after_one_broken_object(bucket: tuple[Front, Path]) -> None:
    front, project = bucket
    front.breaks = First("/03.txt")
    events: list[dict[str, Any]] = []
    result = run(project, events)
    assert result.exit_code == ExitCode.PARTIAL, result.message
    assert result.capture_dir and result.manifest
    assert files_of(result.capture_dir).keys() == BUCKET.keys() - {"03.txt"}
    assert result.manifest["coverage"]["skipped"] == [{"reason": "failed:network", "count": 1}]
    log = (result.capture_dir / "data" / "logs" / "skipped.tsv").read_text(encoding="utf-8")
    assert "03.txt" in log and "failed:network" in log
    assert front.asked("/03.txt") == ["/open/03.txt"] * 2  # with its retry
    warnings = [event["message"] for event in events if event["event"] == "warning"]
    assert any("peer closed" in text and "not saved" in text for text in warnings), warnings


def test_a_bucket_ends_when_every_object_breaks_off(bucket: tuple[Front, Path]) -> None:
    """After some in a row it is the server: the run ends, and the next one asks for them all."""
    front, project = bucket
    front.breaks = lambda method, path: "close" if path >= "/open/04" and "txt" in path else None
    result = run(project)
    assert (result.exit_code, result.error_class) == (ExitCode.ERROR, "network"), result.message
    kept = partial(project)
    assert len(front.asked(".txt")) == 4 + 2 * MAX_LOST

    front.breaks = First("", 0)
    front.requests.clear()
    result = run(project)
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.capture_dir.name == kept.name.removesuffix(".partial")
    assert files_of(result.capture_dir) == {name: one.body for name, one in BUCKET.items()}
    assert front.asked(".txt") == [f"/open/{n:02}.txt" for n in range(4, 12)]
    bagit.Bag(str(result.capture_dir)).validate()


def test_a_listing_that_breaks_off_is_continued(bucket: tuple[Front, Path]) -> None:
    front, project = bucket
    front.breaks = First("continuation-token")
    result = run(project)
    assert (result.exit_code, result.error_class) == (ExitCode.ERROR, "network"), result.message
    partial(project)
    front.breaks = First("continuation-token", 1)
    front.requests.clear()
    result = run(project)
    assert result.exit_code == 0, result.message
    assert result.capture_dir and len(files_of(result.capture_dir)) == 12
    assert len(front.asked(".txt")) == 7  # the five of the first page are saved


def test_a_server_that_goes_away_leaves_what_was_saved(tmp_path: Path) -> None:
    """The connection breaks off and the next one is refused: exit code 8, and neither that run
    nor one that finds the server still away throws the capture away."""
    with serve_s3(S3Config({"open": BUCKET})) as url:
        with serve_front(url) as front:
            port = int(front.url.rsplit(":", 1)[1])
            address = front.url + "/open/"
            project = write_project(tmp_path, "storage.s3.public", address, "storage.s3", PAGED)
            front.breaks = First("/03.txt", how="gone")
            for _ in range(2):
                result = run(project)
                assert (result.exit_code, result.error_class) == (
                    ExitCode.UNAVAILABLE,
                    "unreachable",
                )
                partial(project)
        with serve_front(url, port) as front:
            result = run(project)
        assert result.exit_code == 0, result.message
        assert result.capture_dir and len(files_of(result.capture_dir)) == 12
        assert len(front.asked(".txt")) == 9
        bagit.Bag(str(result.capture_dir)).validate()


TOKEN = "AbCdEf123456"
TREE: dict[str, Any] = {
    "a.txt": b"first " * 50,
    "b.txt": b"second " * 50,
    "docs": {"c.txt": b"third " * 50},
    "photos": {"d.jpg": b"fourth " * 50},
}


@pytest.fixture
def share(tmp_path: Path) -> Iterator[tuple[Front, Path]]:
    config = NextcloudConfig({TOKEN: ShareConfig(TREE)})
    with serve_nextcloud(config) as url, serve_front(url) as front:
        address = f"{front.url}/s/{TOKEN}"
        yield front, write_project(tmp_path, "cloud.nextcloud.public", address, "cloud.nextcloud")


def test_a_share_goes_on_after_a_broken_file_and_folder(share: tuple[Front, Path]) -> None:
    front, project = share

    def breaks(method: str, path: str) -> How:
        broken = path.endswith("/b.txt") or (method == "PROPFIND" and "/docs" in path)
        return "close" if broken else None

    front.breaks = breaks
    result = run(project)
    assert result.exit_code == ExitCode.PARTIAL, result.message
    assert result.capture_dir and result.manifest
    assert files_of(result.capture_dir).keys() == {"a.txt", "photos/d.jpg"}
    assert result.manifest["coverage"]["skipped"] == [
        {"reason": "failed:listing", "count": 1},
        {"reason": "failed:network", "count": 1},
    ]
    # what the folder has is not known, so nothing of it counts as gone (FR-VER-05)
    [area] = result.manifest["coverage"]["checked"]
    assert len(area["except"]) == 1


def test_a_share_without_its_first_list_is_continued(share: tuple[Front, Path]) -> None:
    front, project = share
    asked = iter([None])  # the question for the endpoint, then the list of the share
    front.breaks = lambda method, path: next(asked, "close")
    result = run(project)
    assert (result.exit_code, result.error_class) == (ExitCode.ERROR, "network"), result.message
    partial(project)
    front.breaks = First("", 0)
    result = run(project)
    assert result.exit_code == 0, result.message
    assert result.capture_dir and len(files_of(result.capture_dir)) == 4


def test_a_crawl_goes_on_after_a_broken_page(tmp_path: Path) -> None:
    """``web.site.http`` tries such a page again itself, and names the reason (FR-CRW-09)."""

    def site(method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        pages = {"/": "one two broken", "/one": "", "/two": "", "/broken": ""}
        if path not in pages:
            return 404, {}, b""
        links = "".join(f'<a href="/{name}">{name}</a>' for name in pages[path].split())
        return html_reply(f"<title>{path}</title><p>Page {path} of the site</p>{links}")

    with serve_app(site) as (url, _), serve_front(url) as front:
        once, always = First("/one", 1), First("/broken")
        front.breaks = lambda method, path: once(method, path) or always(method, path)
        events: list[dict[str, Any]] = []
        options = "    max_retries: 1\n    use_sitemaps: false\n"
        project = write_project(tmp_path, "web.site.http", front.url + "/", "website", options)
        result = run(project, events)
    assert result.capture_dir and result.manifest, result.message
    data = result.capture_dir / "data" / "web"
    saved = {line["url"] for line in lines(data / "pages" / "pages.jsonl") if "url" in line}
    assert saved == {front.url + path for path in ("/", "/one", "/two")}
    assert front.asked("/one") == ["/one"] * 2 and front.asked("/broken") == ["/broken"] * 2
    warnings = [event["message"] for event in events if event["event"] == "warning"]
    assert any(
        "/broken: network error for" in text and "peer closed connection" in text
        for text in warnings
    ), warnings
