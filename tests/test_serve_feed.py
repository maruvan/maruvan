"""Channels in the API of ``maruvan serve`` (FR-VIEW-06, FR-VIEW-20 to FR-VIEW-26) and the server
that gives their media (NFR-SEC-02, ADR-0041)."""

from __future__ import annotations

import http.client
import statistics
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from channel_fixture import CAPTURE, Channel
from http_server import serve
from maruvan_cli.serve import Interface
from maruvan_cli.serve import feeds as feeds_module
from maruvan_cli.serve.routes import ROUTES
from maruvan_core.feed import Feed
from maruvan_core.storage import Storage
from test_serve import ask, save, send

FEED = f"/captures/{CAPTURE}/feed"


@pytest.fixture
def interface(tmp_path: Path) -> Iterator[Interface]:
    Channel(120).write(tmp_path / "storage")
    with Interface(tmp_path / "storage", verify_every=0) as running:
        yield running


def get(url: str, **headers: str) -> tuple[http.client.HTTPResponse, bytes]:
    parts = urlsplit(url)
    connection = http.client.HTTPConnection(str(parts.hostname), parts.port or 80, timeout=30)
    try:
        connection.request("GET", f"{parts.path}?{parts.query}", headers=headers)
        response = connection.getresponse()
        return response, response.read()
    finally:
        connection.close()


def test_fr_view_06_a_channel_opens_as_a_feed(interface: Interface) -> None:
    status, view = ask(interface, "POST", f"/captures/{CAPTURE}/view", {"language": "en"})
    assert status == 200
    assert (view["mode"], view["url"], view["can_feed"], view["can_replay"]) == (
        "feed",
        None,
        True,
        False,
    )
    _, plain = ask(interface, "POST", f"/captures/{CAPTURE}/view", {"mode": "static"})
    assert plain["mode"] == "static" and plain["url"] and plain["can_feed"]
    with serve() as url:
        file = save(interface, f"{url}/file.bin")["capture_id"]
    assert ask(interface, "POST", f"/captures/{file}/view", {})[1]["can_feed"] is False
    for method, path, body in (
        ("POST", f"/captures/{file}/view", {"mode": "feed"}),
        ("GET", f"/captures/{file}/feed", None),
    ):
        status, document = ask(interface, method, path, body)
        assert (status, document["error"]["code"]) == (400, "usage")


def test_fr_view_20_to_26_what_the_api_gives(interface: Interface) -> None:
    _, about = ask(interface, "GET", FEED)
    assert (about["title"], about["messages"], about["comments"]) == ("Lighthouse", 118, 3)
    assert about["avatar"].startswith(interface.feeds.files.base_url)
    _, page = ask(interface, "GET", f"{FEED}/items?newest=true&limit=5&offset=2")
    assert (page["total"], page["offset"]) == (118, 2)
    assert [item["id"] for item in page["items"]] == [f"ent_{n}" for n in range(118, 113, -1)]
    _, place = ask(interface, "GET", f"{FEED}/place?item=ent_c103")
    assert place == {"item": "ent_c103", "thread": "ent_30", "offset": 2}
    _, thread = ask(interface, "GET", f"{FEED}/items?thread=ent_30&q=keeper")
    assert [item["id"] for item in thread["items"]] == ["ent_c103"]
    _, days = ask(interface, "GET", f"{FEED}/days?kind=photo")
    assert sum(day["items"] for day in days["days"]) == 2
    _, gallery = ask(interface, "GET", f"{FEED}/media?kind=photo&limit=1&offset=3")
    assert (gallery["total"], gallery["media"][0]["item"]) == (4, "ent_12")
    for path, status, code in (
        (f"{FEED}/place?item=nothing", 404, "not_found"),
        (f"{FEED}/place?day=2025-01-05&kind=sticker", 404, "not_found"),
        (f"{FEED}/items?kind=smell", 422, "invalid_request"),
        (f"{FEED}/items?since=yesterday", 422, "invalid_request"),
        (f"{FEED}/items?limit=1000", 422, "invalid_request"),
        ("/captures/cap_nothing/feed", 404, "not_found"),
    ):
        answer = ask(interface, "GET", path)
        assert (answer[0], answer[1]["error"]["code"]) == (status, code), path


def media(interface: Interface) -> dict[str, dict[str, Any]]:
    _, page = ask(interface, "GET", f"{FEED}/items?limit=30")
    return {one["name"]: one for item in page["items"] for one in item["media"] if one["url"]}


def test_nfr_sec_02_media_have_an_origin_of_their_own(interface: Interface) -> None:
    found = media(interface)
    files = interface.feeds.files
    assert files.origin != interface.server.origin
    response, body = get(found["photo.png"]["url"])
    assert (response.status, response.headers["Content-Type"]) == (200, "image/png")
    assert body.startswith(b"\x89PNG")
    policy = response.headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy and "sandbox" in policy
    assert response.headers["Content-Disposition"].startswith("inline;")
    # a page among the files is downloaded, never opened (FR-VIEW-33)
    response, body = get(found["plan.html"]["url"])
    assert response.headers["Content-Type"] == "application/octet-stream"
    assert response.headers["Content-Disposition"] == "attachment; filename*=UTF-8''plan.html"
    assert body == b"<script>alert(1)</script>"
    # a player asks for a part of a file
    response, body = get(found["voice.wav"]["url"], Range="bytes=0-3")
    assert (response.status, body) == (206, b"RIFF")

    # the pages may show pictures and sound of this origin and of no other one
    page = send(interface, "GET", "/")[0].headers["Content-Security-Policy"]
    assert f"img-src 'self' data: {files.origin};" in page
    assert f"media-src {files.origin}" in page
    assert page.startswith("default-src 'self';") and "unsafe" not in page

    # only who knows the secret gets a file, and only through the right name of the server
    path = urlsplit(found["photo.png"]["url"]).path
    secret = path.split("/")[1]
    assert get(f"{files.origin}{path.replace(secret, 'x' * len(secret))}")[0].status == 404
    assert get(found["photo.png"]["url"], Host="evil.example")[0].status in (400, 403, 421)
    for wrong in ("file/ent_12/x", "file/../maruvan.json", "image", "image?url=file:///etc/hosts"):
        assert get(f"{files.base_url}{CAPTURE}/{wrong}")[0].status == 404
    assert get(f"{files.base_url}cap_nothing/file/ent_media_12_photo/x")[0].status == 404


def test_feeds_are_opened_once_and_the_oldest_is_closed(
    interface: Interface, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    real = Feed.__init__

    def counted(feed: Feed, capture: Path, storage: Storage) -> None:
        opened.append(capture.name)
        real(feed, capture, storage)

    monkeypatch.setattr(Feed, "__init__", counted)
    threads = [
        threading.Thread(target=ask, args=(interface, "GET", f"{FEED}/{path}"))
        for path in ("items", "days", "items?newest=true", "media?kind=photo")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(opened) == 1
    # the entities were made again (maruvan normalize): the feed is read again too
    _, about = ask(interface, "GET", FEED)
    channel = Channel(130)
    channel.write(interface.root)
    assert ask(interface, "GET", FEED)[1]["messages"] == about["messages"] + 10
    assert len(opened) == 2
    monkeypatch.setattr(feeds_module, "KEPT", 0)
    folder = interface.feeds._open[CAPTURE].workdir
    channel.write(interface.root)
    status, answer = ask(interface, "GET", FEED)  # nothing may stay open: no endless attempts
    assert (status, answer["error"]["code"]) == (503, "busy")
    assert not folder.exists()


def test_a_damaged_capture_is_an_error_in_words(interface: Interface) -> None:
    Channel().write(interface.root, broken=["{"])
    status, document = ask(interface, "GET", FEED)
    assert status >= 400 and "cannot read the entities" in document["error"]["message"]


def test_nfr_perf_01_a_long_feed_is_answered_fast(tmp_path: Path) -> None:
    """The feed paths of ``ROUTES``, which ``test_serve.py`` leaves out: a site has no feed."""
    Channel(5000).write(tmp_path / "storage")
    queries = {
        "/feed": [""],
        "/feed/items": [
            "newest=true&limit=40&offset=2500",
            "kind=photo&limit=40",
            "q=watch&limit=40&offset=1000",
            "thread=ent_30",
        ],
        "/feed/place": ["item=ent_2500&newest=true", "item=ent_c103"],
        "/feed/days": ["", "q=watch"],
        "/feed/media": ["kind=photo"],
    }
    named = {route.path.partition("{capture_id}")[2] for route in ROUTES if "/feed" in route.path}
    assert named == set(queries)
    paths = [
        f"/captures/{CAPTURE}{path}?{query}" for path, each in queries.items() for query in each
    ]
    times: dict[str, list[float]] = {}
    with Interface(tmp_path / "storage", verify_every=0) as interface:
        # opening the feed and the first search read the whole capture once
        for path in paths:
            assert ask(interface, "GET", path)[0] == 200, path
        for _ in range(10):
            for path in paths:
                began = time.monotonic()
                status, document = ask(interface, "GET", path)
                times.setdefault(path, []).append(time.monotonic() - began)
                assert status == 200, (path, document)
    everything = [seconds for each in times.values() for seconds in each]
    slowest = {path: round(max(each), 3) for path, each in times.items()}
    assert statistics.quantiles(everything, n=20)[-1] <= 0.2, slowest  # p95
