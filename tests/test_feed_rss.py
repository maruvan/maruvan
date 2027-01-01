"""Strategy ``feed.rss``: pages, entries, attached files, WARC, resume, detection (ADR-0058)."""

from __future__ import annotations

import gzip
import json
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from breaking_server import serve_front
from feed_fixture import (
    MP3,
    PNG,
    FeedSite,
    Item,
    entities,
    files_of,
    folder,
    rows,
    run,
    warc_records,
    write_project,
)
from maruvan_core.detect import detect_sync
from maruvan_core.exitcodes import ExitCode
from maruvan_core.http import HttpSession
from maruvan_core.posts import Posts, is_posts
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.storage import Storage

FIRST = Item(
    "1",
    "First talk",
    "<p>About <b>lamps</b></p><script>x()</script><img src='/pic.png'>",
    [("/ep/1.mp3", "audio/mpeg", len(MP3))],
    ("Radio", "Night"),
    "/pic.png",
    day=3,
)
SECOND = Item(
    "2", "Second talk", "<p>Two</p>", [("/ep/2.mp3", "audio/mpeg", None)], ("Radio",), day=4
)
OLD = Item("0", "Oldest", "<p>Zero</p>", day=1)


@pytest.fixture
def site() -> Iterator[FeedSite]:
    made = FeedSite([SECOND, FIRST], [FIRST, OLD])
    made.cover = "/cover.png"
    made.put("/ep/1.mp3", MP3, "audio/mpeg", ETag='"one"')
    made.put("/ep/2.mp3", MP3 * 2, "audio/mpeg", ETag='"two"')
    made.put("/pic.png", PNG, "image/png")
    made.put("/cover.png", PNG + b"2", "image/png")
    with made.serve():
        yield made


def feed(site: FeedSite) -> str:
    return f"{site.url}/feed.xml"


def checked(result: Any) -> dict[str, dict[str, Any]]:
    path = folder(result) / "data/normalized/checked.jsonl.gz"
    return {line["native_id"]: line for line in rows(path)} if path.exists() else {}


# --- a whole feed ----------------------------------------------------------------------------


def test_fr_str_02_a_podcast(tmp_path: Path, site: FeedSite) -> None:
    result = run(tmp_path, feed(site))
    assert result.exit_code == 0, result.message
    assert result.manifest is not None
    assert result.manifest["status"] == "complete"
    coverage = result.manifest["coverage"]
    assert (coverage["pages"], coverage["entries"]) == (2, 3)
    assert coverage["media"] == {"listed": 4, "saved": 4}

    [channel] = entities(result, "channel").values()
    assert (channel["native_id"], channel["title"]) == (feed(site), "Night radio")
    assert channel["text"] == "Talks at night"
    assert channel["extra"]["format"] == "rss 2.0"
    posts = entities(result, "post")
    assert list(posts) == ["2", "1", "0"]  # as the feed has them, each once
    first = posts["1"]
    assert first["title"] == "First talk" and first["parent_id"] == channel["id"]
    assert first["created_at"] == "2026-12-03T10:00:00Z"
    assert first["author"]["name"] == "Ann Lee"
    assert first["text"] == "About lamps"
    assert "script" not in first["content_html"]
    assert first["extra"]["categories"] == ["Radio", "Night"]
    assert first["raw_ref"]["artifact"] == "data/raw/feed/page-0001.xml"
    assert first["raw_ref"]["locator"] == "entry:2"
    assert posts["0"]["raw_ref"]["artifact"] == "data/raw/feed/page-0002.xml"

    media = entities(result, "media")
    assert set(media) == {site.url + path for path in site.answers}
    episode = media[f"{site.url}/ep/1.mp3"]
    assert episode["file"]["path"] == "data/files/1.mp3"
    assert episode["file"]["mime"] == "audio/mpeg"
    assert episode["extra"] == {
        "declared": {"type": "audio/mpeg", "size": len(MP3)},
        "etag": '"one"',
    }
    picture = media[f"{site.url}/pic.png"]
    assert first["attachments"] == [
        {"entity_id": episode["id"], "role": "enclosure"},
        {"entity_id": picture["id"], "role": "featured_media"},
    ]
    assert set(entities(result, "taxonomy")) == {"category:Radio", "category:Night"}
    assert files_of(result) == {
        "1.mp3": MP3,
        "2.mp3": MP3 * 2,
        "pic.png": PNG,
        "cover.png": PNG + b"2",
    }


def test_everything_is_in_warc(tmp_path: Path, site: FeedSite) -> None:
    result = run(tmp_path, feed(site))
    bodies = {uri: body for kind, uri, _, body in warc_records(result) if kind == "response"}
    assert bodies[feed(site)] == site.feed(1)
    assert bodies[f"{feed(site)}?page=2"] == site.feed(2)
    assert bodies[f"{site.url}/ep/2.mp3"] == MP3 * 2
    data = folder(result) / "data"
    assert (data / "raw/feed/page-0001.xml").read_bytes() == site.feed(1)
    [one, two] = rows(data / "raw/feed/pages.jsonl")
    assert (one["url"], one["file"]) == (feed(site), "raw/feed/page-0001.xml")
    assert two["url"] == f"{feed(site)}?page=2" and "address" not in two
    states = [(line["url"], line["state"]) for line in rows(data / "raw/feed/media.jsonl")]
    assert states[0] == (f"{site.url}/cover.png", "saved") and len(states) == 4


def test_a_page_that_is_packed(tmp_path: Path, site: FeedSite) -> None:
    site.put("/feed.xml", gzip.compress(site.feed(2)), "text/xml", **{"Content-Encoding": "gzip"})
    result = run(tmp_path, feed(site), enclosures=False)
    assert result.exit_code == 0, result.message
    assert set(entities(result, "post")) == {"1", "0"}
    page = folder(result) / "data/raw/feed/page-0001.xml"
    assert page.read_bytes() == site.feed(2)  # it opens without Maruvan


# --- pages -----------------------------------------------------------------------------------


def test_older_pages_can_be_left_out(tmp_path: Path, site: FeedSite) -> None:
    result = run(tmp_path, feed(site), older_pages=False, enclosures=False)
    assert result.exit_code == 0
    assert set(entities(result, "post")) == {"1", "2"}
    assert site.asked() == ["/feed.xml"]


def test_a_feed_that_has_no_end_is_read_to_what_it_has(tmp_path: Path, site: FeedSite) -> None:
    """A server that gives the same page at every address, and one that leads in a circle."""
    page = site.feed(1)
    for number in range(2, 9):
        again = page.replace(b"?page=2", f"?page={number + 1}".encode())
        site.put(f"/feed.xml?page={number}", again, "text/xml")
    result = run(tmp_path, feed(site), enclosures=False)
    assert result.exit_code == 0
    assert site.asked() == ["/feed.xml", "/feed.xml?page=2"]


def test_max_entries(tmp_path: Path, site: FeedSite) -> None:
    result = run(tmp_path, feed(site), max_entries=1)
    assert result.exit_code == ExitCode.PARTIAL
    assert result.manifest and result.manifest["coverage"]["stopped_by"] == "max_entries"
    assert set(entities(result, "post")) == {"2"}
    assert set(files_of(result)) == {"2.mp3", "cover.png"}
    assert "/feed.xml?page=2" not in site.asked()


def test_as_many_entries_as_there_are_is_no_limit(tmp_path: Path, site: FeedSite) -> None:
    result = run(tmp_path, feed(site), max_entries=3, enclosures=False)
    assert result.exit_code == 0, result.message


def test_fr_job_08_max_items_of_a_project(tmp_path: Path, site: FeedSite) -> None:
    project = write_project(tmp_path, feed(site))
    project.write_text(project.read_text("utf-8") + "limits:\n  max_items: 2\n", "utf-8")
    result = run_project(RunRequest(path=project, storage_root=tmp_path / "storage"))
    assert result.exit_code == ExitCode.PARTIAL, result.message
    assert set(entities(result, "post")) == {"1", "2"}


@pytest.mark.parametrize("status", [404, 500, 403])
def test_an_older_page_that_does_not_come(tmp_path: Path, site: FeedSite, status: int) -> None:
    site.status("/feed.xml?page=2", status)
    events: list[dict[str, Any]] = []
    result = run(tmp_path, feed(site), events=events)
    assert result.exit_code == ExitCode.PARTIAL
    assert "an older page of the feed did not come" in (result.message or "")
    assert set(entities(result, "post")) == {"1", "2"}
    [_, lost] = rows(folder(result) / "data/raw/feed/pages.jsonl")
    assert lost == {"url": f"{feed(site)}?page=2", "reason": f"http_{status}"}
    assert any("before this page are not saved" in str(event.get("message")) for event in events)


def test_a_damaged_feed_is_partial(tmp_path: Path, site: FeedSite) -> None:
    site.pages.pop()
    site.put("/feed.xml", site.feed(1).replace(b"First talk", b"First < talk"), "text/xml")
    result = run(tmp_path, feed(site))
    assert result.exit_code == ExitCode.PARTIAL
    assert "the feed is damaged" in (result.message or "")
    assert set(entities(result, "post")) == {"2"}


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (404, ExitCode.UNAVAILABLE),
        (410, ExitCode.UNAVAILABLE),
        (403, ExitCode.BLOCKED),
        (500, ExitCode.ERROR),
    ],
)
def test_a_feed_that_is_not_there(
    tmp_path: Path, site: FeedSite, status: int, code: ExitCode
) -> None:
    site.status("/feed.xml", status)
    result = run(tmp_path, feed(site))
    assert result.exit_code == code, result.message
    assert f"HTTP {status}" in (result.message or "")


def test_a_page_that_is_no_feed(tmp_path: Path, site: FeedSite) -> None:
    site.put("/feed.xml", b"<!doctype html><html></html>", "text/html")
    result = run(tmp_path, feed(site))
    assert result.exit_code == ExitCode.UNAVAILABLE
    assert "no RSS or Atom feed" in (result.message or "")
    assert "it is an HTML page" in (result.message or "")


# --- attached files --------------------------------------------------------------------------


def test_files_that_do_not_come(tmp_path: Path, site: FeedSite) -> None:
    site.pages.pop()
    site.answers.pop("/ep/1.mp3")
    site.put("/ep/2.mp3", b"<html>Sign in</html>", "text/html")
    site.status("/pic.png", 500)
    result = run(tmp_path, feed(site))
    assert result.exit_code == ExitCode.PARTIAL
    assert "2 of 4 files were not saved" in (result.message or "")
    lines = checked(result)
    assert lines[f"{site.url}/ep/1.mp3"]["state"] == "gone"
    assert lines[f"{site.url}/ep/2.mp3"]["reason"] == "failed:html_page"
    assert lines[f"{site.url}/pic.png"]["reason"] == "failed:http_500"
    posts = entities(result, "post")
    assert posts["2"]["attachments"] == []
    assert posts["2"]["extra"]["enclosures"] == [
        {"url": f"{site.url}/ep/2.mp3", "type": "audio/mpeg"}
    ]
    assert "<img" not in posts["1"]["content_html"]  # a link to it is left


def test_a_file_that_is_gone_makes_no_capture_partial(tmp_path: Path, site: FeedSite) -> None:
    site.status("/ep/1.mp3", 410)
    result = run(tmp_path, feed(site))
    assert result.exit_code == 0, result.message


@pytest.mark.parametrize(
    ("options", "left"),
    [
        ({"enclosures": False}, set()),
        ({"skip_types": ["audio"]}, {"pic.png", "cover.png"}),
        ({"accept_types": [".mp3"]}, {"1.mp3", "2.mp3"}),
        ({"max_file_bytes": 15_000}, {"1.mp3", "pic.png", "cover.png"}),
        ({"max_file_bytes": 1_000}, {"pic.png", "cover.png"}),
    ],
)
def test_fr_crw_07_what_is_left_out(
    tmp_path: Path, site: FeedSite, options: dict[str, Any], left: set[str]
) -> None:
    result = run(tmp_path, feed(site), **options)
    assert result.exit_code == 0, result.message
    assert set(files_of(result)) == left
    reasons = {line["reason"] for line in checked(result).values()}
    assert len(reasons) == 1 and not next(iter(reasons)).startswith("failed")


def test_max_total_bytes_goes_on(tmp_path: Path, site: FeedSite) -> None:
    result = run(tmp_path, feed(site), max_total_bytes=1_000)
    assert result.exit_code == ExitCode.PARTIAL
    assert result.manifest and result.manifest["coverage"]["stopped_by"] == "max_total_bytes"
    assert set(files_of(result)) == {"cover.png", "2.mp3"}
    assert checked(result)[f"{site.url}/ep/1.mp3"]["reason"] == "max_total_bytes"


def test_names_of_files(tmp_path: Path, site: FeedSite) -> None:
    """Podcasts often have the same name for every episode, or none."""
    site.pages = [
        [
            Item("1", files=[("/a/audio.mp3", "audio/mpeg", None)]),
            Item("2", files=[("/b/AUDIO.mp3", "audio/mpeg", None)]),
            Item("3", files=[("/c/31337", "audio/mpeg", None)]),
            Item("4", files=[("/count/4", "audio/mpeg", None)]),
            Item("5", files=[("/named", "audio/mpeg", None)]),
        ]
    ]
    site.cover = None
    for path in ("/a/audio.mp3", "/b/AUDIO.mp3", "/c/31337", "/real/four.mp3"):
        site.put(path, MP3 + path.encode(), "audio/mpeg")
    site.status("/count/4", 302, Location="/real/four.mp3")
    site.put("/named", MP3, "audio/mpeg", **{"Content-Disposition": 'attachment; filename="n.mp3"'})
    result = run(tmp_path, feed(site))
    assert result.exit_code == 0, result.message
    assert set(files_of(result)) == {"audio.mp3", "AUDIO-1.mp3", "31337.mp3", "four.mp3", "n.mp3"}
    hops = [(uri, status) for kind, uri, status, _ in warc_records(result) if kind == "response"]
    assert (f"{site.url}/count/4", 302) in hops and (f"{site.url}/real/four.mp3", 200) in hops


@pytest.mark.parametrize("policy", ["both", "files-only", "warc-only"])
def test_fr_rec_04_where_a_body_goes(tmp_path: Path, site: FeedSite, policy: str) -> None:
    result = run(tmp_path, feed(site), payload_policy=policy)
    assert result.exit_code == 0, result.message
    episode = entities(result)[f"{site.url}/ep/1.mp3"]
    assert (episode["file"] is None) is (policy == "warc-only")
    bodies = [uri for kind, uri, _, _ in warc_records(result) if kind == "response"]
    assert (f"{site.url}/ep/1.mp3" in bodies) is (policy != "files-only")
    assert feed(site) in bodies


def test_fr_crw_02_a_public_feed_does_not_reach_the_network_of_the_user(
    tmp_path: Path, site: FeedSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(HttpSession, "_server_ip", lambda *args: "93.184.216.34")
    port = site.url.rpartition(":")[2]
    public, router = f"http://radio.test:{port}", f"http://127.0.0.1:{port}"
    site.url = public
    site.cover = None
    site.pages = [
        [
            Item("1", files=[(f"{router}/ep/1.mp3", "audio/mpeg", None)]),
            Item("2", files=[(f"{public}/away", "audio/mpeg", None)]),
            Item("3", files=[(f"{public}/ep/2.mp3", "audio/mpeg", None)]),
        ]
    ]
    site.status("/away", 302, Location=f"{router}/pic.png")
    overrides = "  host_overrides:\n    radio.test: 127.0.0.1\n"
    result = run(tmp_path, f"{public}/feed.xml", network=overrides)
    assert result.exit_code == 0, result.message
    assert site.asked() == ["/feed.xml", "/away", "/ep/2.mp3"]
    lines = checked(result)
    assert {lines[f"{router}/ep/1.mp3"]["reason"], lines[f"{public}/away"]["reason"]} == {
        "internal_address"
    }
    site.status("/feed.xml", 302, Location=f"{router}/other.xml")
    result = run(tmp_path, f"{public}/feed.xml", network=overrides)
    assert result.exit_code == ExitCode.ERROR
    assert "/other.xml" not in site.asked()


def test_a_secret_of_an_address_stays_out(tmp_path: Path, site: FeedSite) -> None:
    secret = "k7f3c9a1e8d2b4f6"
    site.pages = [[Item("1", files=[(f"/ep/1.mp3?token={secret}", "audio/mpeg", None)])]]
    site.cover = None
    site.put(f"/ep/1.mp3?token={secret}", MP3, "audio/mpeg")
    result = run(tmp_path, feed(site))
    assert result.exit_code == 0, result.message
    assert files_of(result) == {"1.mp3": MP3}
    capture = folder(result)
    for name in ("raw/feed/media.jsonl", "raw/feed/pages.jsonl"):
        assert secret not in (capture / "data" / name).read_text("utf-8")
    assert secret not in json.dumps(entities(result))


# --- failures of the network and resume ------------------------------------------------------


def test_a_dead_host_of_old_episodes(tmp_path: Path, site: FeedSite) -> None:
    """It is asked once; what other hosts have is saved."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        gone = f"http://127.0.0.1:{probe.getsockname()[1]}"
    site.pages = [
        [
            Item("1", files=[(f"{gone}/{n}.mp3", "audio/mpeg", None) for n in range(3)]),
            Item("2", files=[("/ep/1.mp3", "audio/mpeg", None)]),
        ]
    ]
    events: list[dict[str, Any]] = []
    result = run(tmp_path, feed(site), events=events)
    assert result.exit_code == ExitCode.PARTIAL, result.message
    assert set(files_of(result)) == {"1.mp3", "cover.png"}
    assert [line["reason"] for line in checked(result).values()] == ["failed:refused"] * 3
    warned = [event for event in events if event["event"] == "warning" and gone in str(event)]
    assert len(warned) == 1


def test_fr_job_07_an_interrupted_capture_goes_on(tmp_path: Path, site: FeedSite) -> None:
    """The host answered before and does so no more: that is the connection, not the file."""
    upstream = site.url
    with serve_front(upstream) as front:
        site.url = front.url
        front.breaks = lambda method, path: "gone" if path == "/ep/1.mp3" else None
        result = run(tmp_path, feed(site))
        assert result.exit_code in (ExitCode.ERROR, ExitCode.UNAVAILABLE), result.message
        assert front.asked("/ep/2.mp3") and front.asked("/feed.xml")
    with serve_front(upstream, int(site.url.rpartition(":")[2])) as front:
        result = run(tmp_path, feed(site))
        assert result.exit_code == 0, result.message
        assert not front.asked("/feed.xml") and not front.asked("/ep/2.mp3")
    assert set(files_of(result)) == {"1.mp3", "2.mp3", "pic.png", "cover.png"}
    assert set(entities(result, "post")) == {"0", "1", "2"}


def test_fr_job_07_one_file_that_never_comes_whole(tmp_path: Path, site: FeedSite) -> None:
    with serve_front(site.url) as front:
        site.url = front.url
        front.breaks = lambda method, path: "close" if path == "/ep/2.mp3" else None
        result = run(tmp_path, feed(site))
    assert result.exit_code == ExitCode.PARTIAL, result.message
    assert set(files_of(result)) == {"1.mp3", "pic.png", "cover.png"}
    assert checked(result)[f"{site.url}/ep/2.mp3"]["reason"].startswith("failed:")


# --- detection and the dry run ---------------------------------------------------------------


def test_fr_det_01_a_feed_is_known_by_its_content(site: FeedSite) -> None:
    site.pages.pop()
    for page in (site.feed(1), b"\n" + site.feed(1)):
        site.put("/export/data.xml", page, "text/html")
        [found, *_] = detect_sync(f"{site.url}/export/data.xml")["candidates"]
        assert (found["resource_type"], found["title"]) == ("feed.podcast", "Night radio")
        assert found["estimate"] == {"posts": 2, "files": 3}
        assert found["strategies"][0]["strategy_id"] == "feed.rss"


def test_a_site_is_no_feed(site: FeedSite) -> None:
    site.put("/", b"<!doctype html><title>x</title><p>feed</p>", "text/html")
    types = {one["resource_type"] for one in detect_sync(f"{site.url}/")["candidates"]}
    assert not any(one.startswith("feed") for one in types)


def test_fr_cli_04_a_dry_run_counts_the_entries(tmp_path: Path, site: FeedSite) -> None:
    result = run(tmp_path, feed(site), request={"dry_run": True})
    assert result.exit_code == 0, result.message
    assert result.plan is not None
    estimate = result.plan["estimate"]
    assert (estimate["posts"], estimate["files"], estimate["bytes"]) == (3, 4, None)
    assert estimate["bytes_at_least"] == len(MP3)
    assert any("does not give the size of 3 files" in one for one in result.plan["warnings"])
    assert set(site.asked()) == {"/feed.xml", "/feed.xml?page=2"}


# --- the viewer ------------------------------------------------------------------------------


def test_fr_view_40_a_podcast_opens_as_posts(tmp_path: Path, site: FeedSite) -> None:
    result = run(tmp_path, feed(site))
    capture = folder(result)
    assert is_posts(capture)
    posts = Posts(capture, Storage(tmp_path / "storage"))
    try:
        page = posts.page(limit=10)
        assert [one["title"] for one in page["posts"]] == ["Second talk", "First talk", "Oldest"]
        found = entities(result)
        item = posts.item(found["1"]["id"])
        assert item is not None
        episode = found[f"{site.url}/ep/1.mp3"]["id"]
        assert [n["item"] for n in item["nodes"] if n["kind"] == "audio"] == [episode]
    finally:
        posts.close()
