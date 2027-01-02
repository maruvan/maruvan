"""The videos of a capture in the API of ``maruvan serve`` (FR-VIEW-06, FR-VIEW-50, ADR-0072)."""

from __future__ import annotations

import statistics
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from channel_fixture import CAPTURE
from clips_fixture import CLIP, Clips
from folder_fixture import Folder
from maruvan_cli.serve import Interface
from maruvan_cli.serve.routes import ROUTES
from test_serve import ask
from test_serve_feed import get

VIDEOS = f"/captures/{CAPTURE}/videos"
CLIPS = Clips(40)
LAMP, LOST = CLIPS.id("video", "lamp"), CLIPS.id("video", "lost")
STORMS = CLIPS.id("playlist", "PL2")
WORDS = CLIPS.id("media", "lamp/subtitles/en")


@pytest.fixture(scope="module")
def interface(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Interface]:
    root = tmp_path_factory.mktemp("videos") / "storage"
    CLIPS.write(root)
    with Interface(root, verify_every=0) as running:
        yield running


def test_fr_view_06_a_channel_opens_as_videos(interface: Interface) -> None:
    status, view = ask(interface, "POST", f"/captures/{CAPTURE}/view", {"language": "en"})
    assert status == 200
    assert (view["mode"], view["url"], view["can_videos"]) == ("videos", None, True)
    assert not view["can_feed"] and not view["can_files"] and not view["can_posts"]
    # a list, a comment and a file open there too
    for item in (STORMS, CLIPS.id("comment", "lamp/comment/c1"), WORDS):
        _, view = ask(interface, "POST", f"/captures/{CAPTURE}/view", {"item": item})
        assert view["mode"] == "videos"
    _, plain = ask(interface, "POST", f"/captures/{CAPTURE}/view", {"mode": "static"})
    assert plain["mode"] == "static" and plain["url"] and plain["can_videos"]


def test_fr_view_06_a_folder_has_no_videos(tmp_path: Path) -> None:
    Folder().write(tmp_path / "storage")
    with Interface(tmp_path / "storage", verify_every=0) as interface:
        assert ask(interface, "GET", VIDEOS)[0] == 400
        status, document = ask(interface, "POST", f"/captures/{CAPTURE}/view", {"mode": "videos"})
        assert (status, document["error"]["code"]) == (400, "usage")


def test_fr_view_50_the_list_and_its_filters(interface: Interface) -> None:
    _, about = ask(interface, "GET", VIDEOS)
    assert (about["videos"], about["source"]["followers"]) == (45, 1200)
    _, lists = ask(interface, "GET", f"{VIDEOS}/lists")
    assert [one["name"] for one in lists["lists"]] == ["Lamps", "Storms"]
    _, page = ask(interface, "GET", f"{VIDEOS}/list?list={STORMS}&sort=oldest&q=%20")
    assert [one["title"] for one in page["videos"]] == ["The storm", "The lost reel"]
    _, page = ask(interface, "GET", f"{VIDEOS}/list?sort=views&limit=1")
    (lamp,) = page["videos"]
    assert lamp["id"] == LAMP and lamp["picture"].startswith(interface.files.base_url)
    assert get(lamp["picture"])[1].startswith(b"\x89PNG")


def test_fr_view_50_a_video_with_its_files_and_subtitles(interface: Interface) -> None:
    _, item = ask(interface, "GET", f"{VIDEOS}/item?item={LAMP}")
    film = item["files"][0]
    response, data = get(film["url"])
    assert response.headers["Content-Type"] == "video/webm" and data == CLIP
    response, part = get(film["url"], Range="bytes=10-19")  # the player goes to a place
    assert response.status == 206 and part == CLIP[10:20]
    _, words = ask(interface, "GET", f"{VIDEOS}/subtitles?item={WORDS}")
    assert words["cues"][1] == {"start": 4.0, "end": 6.0, "text": "Two lines\nof the keeper"}
    assert not words["cut"]
    _, comments = ask(interface, "GET", f"{VIDEOS}/comments?item={LAMP}&limit=1")
    assert (comments["total"], comments["comments"][0]["pinned"]) == (4, True)
    _, lost = ask(interface, "GET", f"{VIDEOS}/item?item={LOST}")
    assert lost["files"][0]["url"] is None and lost["state"] == "missing"


def test_what_the_capture_does_not_have_is_said(interface: Interface) -> None:
    for path, status, code in (
        (f"{VIDEOS}?list=ent_nothing", 404, "not_found"),
        (f"{VIDEOS}/item?item=ent_nothing", 404, "not_found"),
        (f"{VIDEOS}/item?item={STORMS}", 404, "not_found"),
        (f"{VIDEOS}/place?item=ent_nothing", 404, "not_found"),
        (f"{VIDEOS}/subtitles?item={LAMP}", 404, "not_found"),
        (f"{VIDEOS}/subtitles", 422, "invalid_request"),
        (f"{VIDEOS}/list?sort=smell", 422, "invalid_request"),
        (f"{VIDEOS}/list?since=yesterday", 422, "invalid_request"),
        ("/captures/cap_nothing/videos", 404, "not_found"),
    ):
        answer = ask(interface, "GET", path)
        assert (answer[0], answer[1]["error"]["code"]) == (status, code), path
    for entity_id in (LAMP, CLIPS.id("media", "lost/video"), "ent_nothing"):
        address = f"{interface.files.base_url}{CAPTURE}/video/{entity_id}/x"
        assert get(address)[0].status == 404


def test_nfr_perf_01_a_big_channel_is_answered_fast(tmp_path: Path) -> None:
    """The paths of videos in ``ROUTES``, which ``test_serve.py`` leaves out."""
    made = Clips(5000)
    made.write(tmp_path / "storage")
    queries = {
        "/videos": ["", f"list={STORMS}"],
        "/videos/lists": ["", "q=lam"],
        "/videos/list": ["offset=2500", "sort=views&since=2026-06-01", "q=record&offset=4000"],
        "/videos/place": [f"item={made.id('comment', 'talk/comment/t30')}"],
        "/videos/item": [f"item={made.id('video', 'plain4000')}", f"item={LAMP}&sort=views"],
        "/videos/subtitles": [f"item={WORDS}"],
        "/videos/comments": [f"item={made.id('video', 'talk')}&offset=20"],
    }
    named = {route.path.partition("{capture_id}")[2] for route in ROUTES if "/videos" in route.path}
    assert named == set(queries)
    paths = [
        f"/captures/{CAPTURE}{path}?{query}" for path, each in queries.items() for query in each
    ]
    times: dict[str, list[float]] = {}
    with Interface(tmp_path / "storage", verify_every=0) as interface:
        for path in paths:  # the first one reads the whole capture
            assert ask(interface, "GET", path)[0] == 200, path
        for _ in range(10):
            for path in paths:
                began = time.monotonic()
                assert ask(interface, "GET", path)[0] == 200, path
                times.setdefault(path, []).append(time.monotonic() - began)
    everything = [seconds for each in times.values() for seconds in each]
    slowest = {path: round(max(each), 3) for path, each in times.items()}
    assert statistics.quantiles(everything, n=20)[-1] <= 0.2, slowest  # p95
