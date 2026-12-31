"""The feed of a channel in the core: the messages of a capture in any order and from any place
(FR-VIEW-20 to FR-VIEW-26), and the text of an entity as data (NFR-SEC-02, ADR-0041)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

import telegram_fake as fake
import telegram_fixture as tg
from channel_fixture import LAST, Channel
from http_server import serve
from maruvan_core.errors import MaruvanError, UsageError
from maruvan_core.feed import FILTERS, KINDS, Feed, Filters, is_feed, message_key
from maruvan_core.opened import CaptureClosed
from maruvan_core.richtext import Block, Run, from_html, from_text, with_found
from maruvan_core.storage import Storage
from maruvan_core.view import is_program
from test_telegram_mtproto import credentials, full, sleeps, world  # noqa: F401
from test_telegram_preview import project as preview_project
from test_telegram_preview import run as run_preview


def runs(html: str) -> list[tuple[str, tuple[str, ...], str | None]]:
    return [(run.text, run.marks, run.href) for block in from_html(html) for run in block.runs]


needs_utc = pytest.mark.skipif(
    not hasattr(time, "tzset") and time.localtime().tm_gmtoff != 0,
    reason="Windows: the days are those of another time zone (run it with TZ=UTC)",
)


def text_of(item: dict[str, Any]) -> str:
    return "\n".join("".join(run["text"] for run in block["runs"]) for block in item["text"])


@pytest.fixture(autouse=True)
def _here(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Days are those of the clock of the user; here it is UTC."""
    if not hasattr(time, "tzset"):  # Windows: the clock is that of the computer
        yield
        return
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture(scope="module")
def channel(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Storage]:
    storage = tmp_path_factory.mktemp("feed") / "storage"
    return Channel(300).write(storage), Storage(storage)


@pytest.fixture
def feed(channel: tuple[Path, Storage]) -> Iterator[Feed]:
    opened = Feed(*channel)
    yield opened
    opened.close()


# --- text ---------------------------------------------------------------------------------


def test_fr_view_22_formatted_text_becomes_blocks() -> None:
    blocks = from_html("a <b>b <i>c</i></b><br>d<blockquote>q</blockquote><pre>x\n  y</pre>e")
    assert [(block.kind, block.text) for block in blocks] == [
        ("text", "a b c\nd"),
        ("quote", "q"),
        ("code", "x\n  y"),
        ("text", "e"),
    ]
    assert runs("a <b>b <i>c</i></b>") == [
        ("a ", (), None),
        ("b ", ("bold",), None),
        ("c", ("bold", "italic"), None),
    ]
    assert [block.text for block in from_html("<p>one</p>\n<p>two</p><ul><li>1<li>2</ul>")] == [
        "one",
        "two",
        "• 1\n• 2",
    ]
    assert from_html("") == from_html("<p> </p>") == []


@pytest.mark.parametrize(
    "html",
    [
        "<script>alert(1)</script>ok",
        "<style>p{}</style>ok",
        "<svg><script>alert(1)</script><text>x</text></svg>ok",
        "<img src=x onerror=alert(1)>ok",
        "<a href='javascript:alert(1)'>ok</a>",
        "<a href=' JaVaScRiPt:alert(1)'>ok</a>",
        "<a href='data:text/html,x'>ok</a>",
        "<a href='/relative'>ok</a>",
        "<iframe srcdoc='<script>alert(1)</script>'></iframe>ok",
    ],
)
def test_nfr_sec_02_nothing_that_runs_comes_out_of_html(html: str) -> None:
    assert runs(html) == [("ok", (), None)]


def test_nfr_sec_02_html_of_any_depth_is_read_quickly() -> None:
    started = time.perf_counter()
    blocks = from_html("<b><blockquote><a href='https://a.example'>" * 30_000 + "x")
    assert blocks[-1].text == "x"
    assert time.perf_counter() - started < 5


def test_fr_view_22_addresses_in_plain_text_are_links() -> None:
    [block] = from_text("See https://a.example/x_(1). Or (https://b.example/y), ok")
    assert [run.href for run in block.runs if run.href] == [
        "https://a.example/x_(1)",
        "https://b.example/y",
    ]
    assert block.text == "See https://a.example/x_(1). Or (https://b.example/y), ok"


def test_fr_view_25_found_words_are_marked() -> None:
    blocks = [Block("text", [Run("one two", ("bold",)), Run(" two")])]
    marked = with_found(blocks, lambda text: iter([(text.index("two"), text.index("two") + 3)]))
    assert [(run.text, run.marks) for run in marked[0].runs] == [
        ("one ", ("bold",)),
        ("two", ("bold", "found")),
        (" ", ()),
        ("two", ("found",)),
    ]


# --- the channel --------------------------------------------------------------------------


def test_fr_view_20_the_channel(feed: Feed) -> None:
    about = feed.about()
    assert (about["title"], about["username"], about["verified"]) == ("Lighthouse", "lighthouse", 1)
    assert about["subscribers"] == 12345
    assert about["captured_at"] == "2026-03-01T00:00:00Z"
    assert about["avatar"] == {"id": "ent_avatar", "url": None}
    assert [run["href"] for block in about["description"] for run in block["runs"]][-1] == (
        "https://lighthouse.example/mail"
    )
    assert (about["messages"], about["comments"]) == (298, 3)  # an album of three is one item
    assert (about["first_day"], about["last_day"]) == ("2025-01-01", "2025-03-30")
    assert about["counts"] == {
        "photo": 2,
        "video": 1,
        "audio": 1,
        "document": 2,
        "link": 3,
        "poll": 1,
    }
    assert about["media"] == {"photo": 4, "audio": 1, "document": 2}  # not the avatar


def test_fr_view_21_pages_from_any_place_in_both_orders(feed: Feed) -> None:
    oldest = [feed.page(offset=n, limit=50)["items"] for n in range(0, 300, 50)]
    ids = [item["id"] for page in oldest for item in page]
    assert len(ids) == len(set(ids)) == 298
    assert ids[:2] == ["ent_1", "ent_2"]
    assert "ent_14" not in ids  # a part of the album
    newest = [feed.page(offset=n, limit=50, newest=True)["items"] for n in range(0, 300, 50)]
    assert [item["id"] for page in newest for item in page] == ids[::-1]
    assert feed.page(offset=1000) == {"total": 298, "offset": 1000, "items": []}


@needs_utc
def test_fr_view_21_go_to_a_day(feed: Feed) -> None:
    for newest in (False, True):
        for day in ("2025-01-05", "2025-02-10"):
            place = feed.place(day=day, newest=newest)
            assert place is not None
            [item] = feed.page(offset=place["offset"], limit=1, newest=newest)["items"]
            assert item["id"] == place["item"]
            assert item["created_at"].startswith(day)
            if place["offset"]:
                [before] = feed.page(offset=place["offset"] - 1, limit=1, newest=newest)["items"]
                assert not before["created_at"].startswith(day)
    # a day without messages: the next one in the order of the list, or the last there is
    place = feed.place(day="2030-01-01")
    assert place is not None and place["item"] == "ent_300"
    place = feed.place(day="2030-01-01", newest=True)
    assert place is not None and place["offset"] == 0
    assert feed.place(day="2025-01-05", filters=Filters(kind="sticker")) is None
    with pytest.raises(UsageError):
        feed.place(day="yesterday")


def test_fr_view_21_days_for_the_calendar(feed: Feed) -> None:
    days = feed.days()
    assert sum(day["items"] for day in days) == 298
    assert days[0] == {"day": "2025-01-01", "items": 1}
    assert feed.days(Filters(kind="photo")) == [{"day": "2025-01-05", "items": 2}]
    assert feed.days(thread="ent_30") == [{"day": "2025-01-10", "items": 3}]


def test_fr_view_21_the_place_of_a_message(feed: Feed) -> None:
    for wanted in ("ent_13", "ent_15", "ent_media_14_two"):  # the album, a part, its picture
        place = feed.place(item=wanted)
        assert place == {"item": "ent_13", "thread": None, "offset": 12}
    assert feed.place(item="ent_300", newest=True) == {
        "item": "ent_300",
        "thread": None,
        "offset": 0,
    }
    # a comment is found in its thread
    assert feed.place(item="ent_c102") == {"item": "ent_c102", "thread": "ent_30", "offset": 1}
    assert feed.place(item="ent_12", filters=Filters(kind="poll")) == {
        "item": "ent_12",
        "thread": None,
        "offset": None,
    }
    assert feed.place(item="nothing") is None
    assert feed.place(item="ent_channel") is None


def items(feed: Feed) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in feed.page(limit=100)["items"]}


def test_fr_view_22_what_a_message_shows(feed: Feed) -> None:
    found = items(feed)
    assert found["ent_1"]["service"] == "channel_create"
    assert found["ent_2"]["service"] is None
    assert [block["kind"] for block in found["ent_10"]["text"]] == ["text", "quote", "code"]
    album = found["ent_13"]
    assert album["messages"] == ["ent_13", "ent_14", "ent_15"]
    assert [one["name"] for one in album["media"]] == ["one.png", "two.png", "three.png"]
    assert [one["type"] for one in found["ent_16"]["media"]] == ["voice"]
    assert found["ent_16"]["media"][0]["duration"] == 1
    [film] = found["ent_18"]["media"]
    assert (film["state"], film["reason"], film["id"]) == ("missing", "max_media_bytes", None)
    assert [found[one]["media"][0]["program"] for one in ("ent_17", "ent_19")] == [False, True]
    assert found["ent_12"]["pinned"] and not album["pinned"]
    assert found["ent_21"]["edited"]
    assert found["ent_22"]["poll"]["options"] == [
        {"text": "Red", "votes": 3, "share": 75},
        {"text": "White", "votes": 1, "share": 25},
    ]
    assert found["ent_23"]["reactions"] == [{"name": "👍", "count": 12}, {"name": "", "count": 2}]
    assert (found["ent_23"]["views"], found["ent_23"]["forwards"]) == (1023, 3)
    assert found["ent_24"]["link"]["title"] == "How a lamp works"


def test_fr_view_23_replies_forwards_and_links_inside_the_capture(feed: Feed) -> None:
    found = items(feed)
    reply = found["ent_20"]["reply"]
    assert (reply["item"], reply["kind"]) == ("ent_14", "photo")
    links = [run for block in found["ent_20"]["text"] for run in block["runs"] if run["href"]]
    assert [(link["text"], link["item"]) for link in links] == [("the lamp room", "ent_12")]
    assert "alert" not in json.dumps(found["ent_20"])
    assert found["ent_21"]["forwarded"] == {
        "name": "Harbour",
        "url": "https://t.me/harbour/5",
        "item": None,
    }


def test_fr_view_23_comments_are_a_thread_of_their_message(feed: Feed) -> None:
    assert items(feed)["ent_30"]["comments"] == 3
    thread = feed.page(thread="ent_30")
    assert thread["total"] == 3
    assert [(one["author"], text_of(one)) for one in thread["items"]] == [
        ("Anna", "Good"),
        ("Boris", "Better"),
        ("Clara", "The best keeper"),
    ]
    assert thread["items"][1]["reply"]["item"] == "ent_c101"


@needs_utc
def test_fr_view_25_filters_together(feed: Feed) -> None:
    def ids(**filters: Any) -> list[str]:
        return [item["id"] for item in feed.page(filters=Filters(**filters))["items"]]

    assert ids(kind="photo") == ["ent_12", "ent_13"]
    assert ids(kind="link") == ["ent_10", "ent_20", "ent_24"]
    assert ids(since="2025-01-02", until="2025-01-02") == ["ent_2", "ent_3", "ent_4", "ent_5"]
    assert ids(query="stairs") == ["ent_13", "ent_20"]
    assert ids(query="stairs", kind="photo") == ["ent_13"]
    assert ids(query="keeper") == []  # it is in a comment
    marked = feed.page(filters=Filters(query="stairs"))["items"][0]["text"][0]["runs"]
    assert [run["text"] for run in marked if "found" in run["marks"]] == ["stairs"]
    comments = feed.page(filters=Filters(query="keeper"), thread="ent_30")
    assert [one["id"] for one in comments["items"]] == ["ent_c103"]
    for wrong in ({"kind": "smell"}, {"since": "03/01/2026"}):
        with pytest.raises(UsageError):
            Filters(**wrong)


def test_fr_view_26_the_gallery_has_the_newest_first(feed: Feed) -> None:
    gallery = feed.media("photo")
    assert gallery["total"] == 4
    assert [(one["item"], one["media"]["name"]) for one in gallery["media"]] == [
        ("ent_13", "three.png"),
        ("ent_13", "two.png"),
        ("ent_13", "one.png"),
        ("ent_12", "photo.png"),
    ]
    assert [one["media"]["name"] for one in feed.media("photo", offset=3)["media"]] == ["photo.png"]


def test_fr_view_22_files_are_only_those_of_the_capture(feed: Feed, tmp_path: Path) -> None:
    found = feed.file("ent_media_12_photo")
    assert found is not None
    assert (found[0].read_bytes()[:4], found[1], found[2]) == (b"\x89PNG", "image/png", "photo.png")
    assert feed.file("ent_12") is None  # a message has no file
    assert feed.file("../../maruvan.json") is None


def test_nfr_sec_02_a_foreign_capture_gives_no_other_files(tmp_path: Path) -> None:
    """A package of somebody else may name any path and any address."""
    channel = Channel()
    (tmp_path / "secret.txt").write_text("secret")
    for n, path in enumerate(("../../../../../../../secret.txt", str(tmp_path / "secret.txt"))):
        file = {"path": path, "size": 6, "mime": "image/png", "sha256": "0" * 64}
        channel.entities.append(
            {"id": f"ent_bad{n}", "kind": "media", "parent_id": "ent_2", "file": file}
        )
    bad = [("photo", "ent_bad0"), ("photo", "ent_bad1"), ("photo", "ent_nothing")]
    channel.message(
        900,
        "Bad",
        media=bad,
        url="javascript:alert(1)",
        extra={
            "forwarded_from": {"name": "x", "url": "javascript:alert(1)"},
            "reply_to": {"url": "javascript:alert(1)", "text": "x"},
            "link_preview": {"url": "javascript:alert(1)", "title": "x"},
        },
    )
    channel.message(900, "The same id once more")
    storage = tmp_path / "storage"
    feed = Feed(channel.write(storage), Storage(storage))
    try:
        assert feed.file("ent_bad0") is feed.file("ent_bad1") is None
        place = feed.place(item="ent_900")
        assert place is not None
        [item] = feed.page(offset=place["offset"], limit=1)["items"]
        assert [one["state"] for one in item["media"]] == ["lost"] * 3
        assert "javascript" not in json.dumps(item)
    finally:
        feed.close()


def test_a_date_that_is_none_does_not_reach_the_pages(tmp_path: Path) -> None:
    """FR-IMP-06: the entities of an imported package say anything."""
    channel = Channel()
    channel.message(LAST + 1, "When?", created_at="yesterday", edited_at="2026-99-99")
    storage = tmp_path / "storage"
    feed = Feed(channel.write(storage), Storage(storage))
    try:
        items = feed.page(limit=100)["items"]
        (item,) = [item for item in items if item["id"] == f"ent_{LAST + 1}"]
        assert (item["created_at"], item["edited_at"]) == (None, None)
    finally:
        feed.close()


def test_damaged_entities_are_an_error_in_words(tmp_path: Path) -> None:
    capture = Channel().write(tmp_path / "storage", broken=["{"])
    with pytest.raises(MaruvanError, match="cannot read the entities"):
        Feed(capture, Storage(tmp_path / "storage"))


def test_a_closed_feed_says_so(channel: tuple[Path, Storage]) -> None:
    feed = Feed(*channel)
    folder = feed.workdir
    assert folder.exists()
    feed.close()
    assert not folder.exists()
    with pytest.raises(CaptureClosed):
        feed.page()


def test_a_feed_answers_several_threads(feed: Feed) -> None:
    errors: list[BaseException] = []

    def ask(n: int) -> None:
        try:
            for k in range(20):
                assert feed.page(offset=n * 10 + k, limit=5)["total"] == 298
                feed.page(filters=Filters(query=("log", "watch")[k % 2]))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=ask, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("https://t.me/Lighthouse/12", "lighthouse/12"),
        ("https://telegram.me/s/lighthouse/12?single", "lighthouse/12"),
        ("https://t.me/c/1234/5", "c/1234/5"),
        ("https://t.me/lighthouse/7/12", "lighthouse/12"),  # a topic of a group
        ("https://t.me/lighthouse/12?comment=9", "lighthouse/12?comment=9"),
        ("https://t.me/lighthouse", None),
        ("https://t.me/+secret", None),
        ("javascript:alert(1)", None),
        ("https://[bad", None),
        (None, None),
    ],
)
def test_fr_view_23_one_message_has_several_addresses(url: str | None, key: str | None) -> None:
    assert message_key(url) == key


@pytest.mark.parametrize(
    ("name", "program"),
    [
        ("setup.exe", True),
        ("photo.jpg.EXE", True),
        ("run.sh. ", True),
        ("exe", False),
        ("report.pdf", False),
        ("", False),
    ],
)
def test_fr_view_33_programs_are_known_by_their_names(name: str, program: bool) -> None:
    assert is_program(name) is program


# --- captures of the strategies -----------------------------------------------------------


def _with_addresses(page: Callable[..., str], url: str) -> Callable[..., str]:
    return lambda *args: page(*args).replace("'/tgmedia/", f"'{url}/tgmedia/")


def test_fr_view_20_a_capture_of_the_web_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with serve() as url:
        for name in ("channel_page", "feed_page"):  # Telegram gives full addresses of pictures
            monkeypatch.setattr(tg, name, _with_addresses(getattr(tg, name), url))
        result = run_preview(preview_project(tmp_path, f"{url}/{tg.CHANNEL}"), tmp_path)
    assert result.capture_dir is not None
    assert is_feed(result.capture_dir)
    feed = Feed(result.capture_dir, Storage(tmp_path / "storage"))
    try:
        about = feed.about()
        assert about["title"] and about["username"] == tg.CHANNEL
        # the picture of the channel is only in the web copy
        assert about["avatar"]["id"] is None
        image = feed.image(about["avatar"]["url"])
        assert image is not None and image[1].startswith("image/")
        assert feed.image("https://example.org/other.png") is None
        found = {item["url"].rpartition("/")[2]: item for item in items(feed).values()}
        assert found["3"]["media"][0]["state"] == "saved"
        assert found["20"]["media"][0]["state"] == "missing"
        assert found["9"]["reply"]["item"] == found["3"]["id"]
        assert found["5"]["forwarded"]["name"]
        assert found["33"]["poll"]["options"]
        assert found["15"]["link"]["image"]
        assert found["12"]["edited"]
    finally:
        feed.close()


def test_fr_view_23_a_capture_of_an_account(full: Any, tmp_path: Path) -> None:  # noqa: F811
    result = full[0]
    assert is_feed(result.capture_dir)
    feed = Feed(result.capture_dir, Storage(tmp_path / "storage"))
    try:
        found = {item["url"].rpartition("/")[2]: item for item in items(feed).values()}
        assert len(found["7"]["messages"]) == 2  # the album of 7 and 8
        assert "8" not in found
        assert found["40"]["comments"] == feed.page(thread=found["40"]["id"])["total"] > 0
        assert found["15"]["reply"]["item"] == found["12"]["id"]
        assert found["20"]["media"][0]["reason"] == "max_media_bytes"
        assert fake.CHANNEL in str(feed.about()["url"])
        assert "javascript" not in json.dumps(found["2"])
    finally:
        feed.close()


def test_other_captures_are_no_feeds(tmp_path: Path) -> None:
    (tmp_path / "maruvan.json").write_text('{"stats": {"entities": {"page": 3}}}')
    assert not is_feed(tmp_path)
    assert set(KINDS.values()) <= set(FILTERS)
