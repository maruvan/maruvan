"""The videos of a capture as their viewers know them (FR-VIEW-06, FR-VIEW-50, ADR-0072)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from channel_fixture import Channel
from clips_fixture import CLIP, HOST, TALK, Clips
from maruvan_core.errors import UsageError
from maruvan_core.storage import Storage
from maruvan_core.videos import VideoFilters, Videos, address_key, is_videos
from site_fixture import Site
from video_fixture import VideoSite, folder, run

CLIPS = Clips()
LAMP, STORM, LOST, DRAWER, TALKED = (
    CLIPS.id("video", key) for key in ("lamp", "storm", "lost", "drawer", "talk")
)
CHANNEL = CLIPS.id("channel", "UC1")
LAMPS, STORMS, EMPTY = (CLIPS.id("playlist", key) for key in ("PL1", "PL2", "PL3"))
NAMES = {
    LAMP: "lamp", STORM: "storm", LOST: "lost", DRAWER: "drawer", TALKED: "talk",
}  # fmt: skip


@pytest.fixture(scope="module")
def channel(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Storage]:
    storage = tmp_path_factory.mktemp("videos") / "storage"
    return CLIPS.write(storage), Storage(storage)


@pytest.fixture(scope="module")
def videos(channel: tuple[Path, Storage]) -> Iterator[Videos]:
    opened = Videos(*channel)
    yield opened
    opened.close()


@pytest.fixture
def opened(tmp_path: Path) -> Iterator[Callable[..., Videos]]:
    """Opens a capture made by the test."""
    kept: list[Videos] = []

    def make(made: Clips, entities: list[dict[str, Any]] | None = None) -> Videos:
        capture = made.write(tmp_path / "storage", entities=entities)
        kept.append(Videos(capture, Storage(tmp_path / "storage")))
        return kept[-1]

    yield make
    for one in kept:
        one.close()


def found(videos: Videos, sort: Any = None, **filters: Any) -> list[str]:
    page = videos.page(filters=VideoFilters(**filters), sort=sort, limit=100)
    assert page["total"] == len(page["videos"])
    return [NAMES.get(one["id"], one["title"]) for one in page["videos"]]


def details(videos: Videos, entity_id: str, **more: Any) -> dict[str, Any]:
    item = videos.item(entity_id, **more)
    assert item is not None
    return item


def words(runs: list[dict[str, Any]]) -> str:
    return "".join(run["text"] for run in runs)


# --- what a capture is ------------------------------------------------------------------------


def test_fr_view_06_captures_of_videos_are_told_by_what_they_have(
    channel: tuple[Path, Storage], tmp_path: Path
) -> None:
    assert is_videos(channel[0])
    assert not is_videos(Channel().write(tmp_path / "channel"))  # its videos are in messages
    assert not is_videos(Site().write(tmp_path / "site"))


def test_what_the_capture_has(videos: Videos) -> None:
    about = videos.about()
    assert about is not None
    assert (about["videos"], about["lists"], about["comments"]) == (5, 4, 4 + TALK)
    assert (about["first_day"], about["last_day"]) == ("2026-01-01", "2026-01-05")
    assert about["only"] is None and about["sort"] == "newest"
    source = about["source"]
    assert (source["id"], source["kind"], source["title"]) == (CHANNEL, "channel", "Night talks")
    assert (source["followers"], source["listed"], source["videos"]) == (1200, 9, 5)
    assert words(source["nodes"][0]["runs"]) == "Talks at <night>."
    playlist = videos.about(STORMS)
    assert playlist is not None
    # a playlist has an order of its own, and the site says that two are in it
    assert playlist["sort"] == "listed"
    assert (playlist["source"]["title"], playlist["source"]["videos"]) == ("Storms", 2)
    assert videos.about("ent_nothing") is None


def test_lists_that_have_videos(videos: Videos) -> None:
    def shown(**more: Any) -> list[tuple[str, int, int]]:
        return [(one["name"], one["depth"], one["videos"]) for one in videos.lists(**more)["lists"]]

    # not the channel, which has everything, and not the playlist without videos
    assert shown() == [("Lamps", 0, 1), ("Storms", 0, 2)]
    assert shown(query="LAM") == [("Lamps", 0, 1)]
    assert shown(limit=1) == [("Storms", 0, 2)]
    answer = videos.lists(limit=1, chosen=LAMPS)
    assert (answer["total"], answer["chosen"]["name"]) == (2, "Lamps")


# --- the list ---------------------------------------------------------------------------------


def test_the_orders_of_the_list(videos: Videos) -> None:
    assert found(videos) == ["talk", "lost", "storm", "lamp", "drawer"]  # no date comes last
    assert found(videos, "oldest") == ["drawer", "lamp", "storm", "lost", "talk"]
    assert found(videos, "views")[:2] == ["lamp", "storm"]
    assert found(videos, "listed") == ["lamp", "storm", "lost", "drawer", "talk"]
    assert found(videos, list=STORMS) == ["storm", "lost"]
    assert found(videos, "newest", list=STORMS) == ["lost", "storm"]


def test_lists_days_and_words(videos: Videos) -> None:
    assert found(videos, list=CHANNEL) == ["talk", "lost", "storm", "lamp", "drawer"]
    assert found(videos, list=EMPTY) == found(videos, list="ent_nothing") == []
    assert found(videos, since="2026-01-02", until="2026-01-04") == ["lost", "storm"]
    assert found(videos, query="lamp") == ["lamp"]
    assert found(videos, query="schooner", list=LAMPS) == []
    page = videos.page(offset=3, limit=1)
    assert (page["total"], page["offset"], page["videos"][0]["id"]) == (5, 3, LAMP)
    with pytest.raises(UsageError):
        VideoFilters(since="yesterday")


def test_a_line_of_the_list(videos: Videos) -> None:
    lines = {one["id"]: one for one in videos.page()["videos"]}
    lamp = lines[LAMP]
    assert (lamp["duration"], lamp["views"], lamp["comments"]) == (12.0, 1500, 4)
    assert lamp["listed_in"] == {"id": LAMPS, "title": "Lamps"}
    assert lamp["objects"] == [{"kind": "video", "native_id": "lamp"}]
    assert videos.file(lamp["picture"])[1] == "image/png"  # type: ignore[index]
    assert lamp["summary"] == []
    states = {NAMES[one]: line["state"] for one, line in lines.items()}
    assert states == {
        "lamp": "saved", "storm": "saved", "lost": "missing", "drawer": "missing", "talk": "saved",
    }  # fmt: skip
    assert lines[DRAWER]["created_at"] is None and lines[STORM]["picture"] is None


def test_a_search_shows_the_words_that_it_found(videos: Videos) -> None:
    (line,) = videos.page(filters=VideoFilters(query="schooner"))["videos"]
    marked = [run["text"] for run in line["summary"] if run["marks"] == ["found"]]
    assert marked == ["schooner"] and words(line["summary"]).startswith("…")
    nodes = details(videos, STORM, filters=VideoFilters(query="schooner"))["nodes"]
    assert [run["text"] for run in nodes[0]["runs"] if "found" in run["marks"]] == ["schooner"]


# --- one video --------------------------------------------------------------------------------


def test_fr_view_50_a_video_with_everything_that_its_page_had(videos: Videos) -> None:
    lamp = details(videos, LAMP)
    first, second = lamp["nodes"]
    assert words(first["runs"]).startswith("How the lamp was lit.\nSee https://youtube.com/")
    links = {run["text"]: run["item"] for run in first["runs"] if run["href"]}
    # another address of a video that the capture has
    assert links == {
        "https://youtube.com/watch?v=storm": STORM, "https://example.com/tower": None
    }  # fmt: skip
    assert words(second["runs"]) == "<script>alert(1)</script>"  # never HTML
    assert lamp["chapters"] == [{"start": 0.0, "title": "Dusk"}, {"start": 5.0, "title": "Night"}]
    assert lamp["facts"] == {"series": "Lighthouse", "artists": "Anna, Boris"}
    assert (lamp["tags"], lamp["categories"]) == (["lamp", "sea"], ["Education"])
    assert (lamp["likes"], lamp["listed_comments"]) == (30, 400)
    assert "content_html" not in lamp["entity"] and lamp["entity"]["native_id"] == "lamp"
    assert videos.item(CHANNEL) is None and videos.item("ent_nothing") is None


def test_the_files_of_a_video(videos: Videos) -> None:
    files = details(videos, LAMP)["files"]
    told = [(one["role"], one["lang"], one["plays"], one["words"]) for one in files]
    assert told == [
        ("video", None, "video", False),
        ("subtitles", "de", None, False),  # a format that nothing here reads
        ("subtitles", "en", None, True),
        ("subtitles", "fr", None, True),
        ("captions", "ru", None, True),
        ("thumbnail", None, None, False),
    ]
    assert (files[0]["width"], files[0]["height"], files[0]["size"]) == (160, 90, len(CLIP))
    path, mime, name = videos.file(files[0]["id"]) or (None, "", "")
    assert path is not None and path.read_bytes() == CLIP
    assert (mime, name) == ("video/webm", "The lamp — first night.webm")
    (sound,) = details(videos, TALKED)["files"]
    assert sound["plays"] == "audio"
    (lost,) = details(videos, LOST)["files"]
    assert (lost["state"], lost["plays"]) == ("missing", None)
    assert videos.file(lost["id"]) is None and videos.file(LAMP) is None


def test_the_words_of_the_subtitles(videos: Videos) -> None:
    files = {(one["role"], one["lang"]): one["id"] for one in details(videos, LAMP)["files"]}

    def said(role: str, lang: str) -> list[str]:
        answer = videos.subtitles(files[role, lang])
        assert answer is not None and not answer["cut"]
        return [cue["text"] for cue in answer["cues"]]

    assert said("subtitles", "en")[0] == "Anna: The lamp & the sea"
    assert said("subtitles", "fr") == ["La lampe"]
    assert said("captions", "ru") == ["лампа горит", "всю ночь"]
    for other in (files["subtitles", "de"], files["video", None], LAMP, "ent_nothing"):
        assert videos.subtitles(other) is None


def test_a_video_knows_its_place_in_what_was_filtered(videos: Videos) -> None:
    def around(entity_id: str, **filters: Any) -> tuple[Any, ...]:
        item = details(videos, entity_id, filters=VideoFilters(**filters))
        beside = (item["previous"], item["next"])
        return (item["place"], *(NAMES[one["id"]] if one else None for one in beside))

    assert around(STORM) == (2, "lost", "lamp")
    assert around(TALKED) == (0, None, "lost")
    assert around(STORM, list=STORMS) == (0, None, "lost")  # in the order of the playlist
    assert around(LAMP, list=STORMS) == (None, None, None)


def test_comments_stand_after_what_they_answer(videos: Videos) -> None:
    answer = videos.comments(LAMP)
    assert answer["total"] == 4
    told = [
        (one["author"], one["depth"], one["answers"], one["pinned"], one["by_owner"], one["likes"])
        for one in answer["comments"]
    ]
    assert told == [
        ("@night", 0, None, True, False, None),
        ("@al", 0, None, False, False, None),
        ("@bo", 0, None, False, False, None),
        ("@night", 1, "@bo", False, True, 4),
    ]
    page = videos.comments(TALKED, offset=50, limit=50)
    assert (page["total"], len(page["comments"])) == (TALK, TALK - 50)
    assert videos.comments("ent_nothing")["total"] == 0


def test_fr_view_05_every_entity_has_a_place(videos: Videos) -> None:
    files = details(videos, LAMP)["files"]
    answer = CLIPS.id("comment", "lamp/comment/c1.r")
    for entity_id, kind, item, comment in (
        (LAMP, "video", LAMP, None),
        (files[0]["id"], "video", LAMP, None),
        (answer, "video", LAMP, 3),
        (STORMS, "list", STORMS, None),
        (CHANNEL, "list", CHANNEL, None),
    ):
        assert videos.place(entity_id) == {"kind": kind, "item": item, "comment": comment}
    assert videos.place("ent_nothing") is None


# --- other captures ---------------------------------------------------------------------------


def test_one_video_is_all_that_a_page_has(opened: Callable[..., Videos]) -> None:
    made = Clips(channel=False)
    made.video("solo", "Alone", files=[("video", "webm", "video/webm", CLIP, None)])
    videos = opened(made)
    about = videos.about()
    assert about is not None
    assert (about["only"], about["lists"]) == (made.id("video", "solo"), 0)
    assert about["source"] is None and about["sort"] == "newest"


def test_wrong_parents_and_fields_are_no_error(opened: Callable[..., Videos]) -> None:
    """A capture can be made by somebody else (FR-IMP-06)."""
    loops: list[dict[str, Any]] = [
        {"id": "l1", "kind": "playlist", "native_id": "l1", "title": "One", "parent_id": "l2"},
        {"id": "l2", "kind": "playlist", "native_id": "l2", "parent_id": "l1"},
        {
            "id": "v1", "kind": "video", "native_id": "v1", "title": 7, "parent_id": "l2",
            "url": "javascript:alert(1)", "created_at": "soon", "text": None,
            "metrics": {"views": "many", "likes": -1, "comments": True},
            "extra": {
                "duration": "long", "chapters": [{"start": "x"}, 5, {"start": 3}], "tags": "sea",
                "categories": [1, "Sea"], "artists": {"a": 1}, "season": 0, "album": True,
            },
        },
        {"id": "v2", "kind": "video", "native_id": "v2", "parent_id": "nobody",
         "metrics": {"views": 10**30}, "extra": {"duration": float("inf"), "chapters": {}}},
        {"id": "m1", "kind": "media", "native_id": "m1", "parent_id": "v1",
         "file": {"path": "../../../project.yaml", "mime": "text/vtt"},
         "extra": {"role": "subtitles", "format": "best"}},
        {"id": "m2", "kind": "media", "native_id": "m2", "parent_id": "nobody"},
        {"id": "c1", "kind": "comment", "native_id": "c1", "parent_id": "v1", "reply_to_id": "c1"},
    ]  # fmt: skip
    videos = opened(Clips(channel=False), loops)
    about = videos.about()
    assert about is not None and about["videos"] == 2
    item = details(videos, "v1")
    assert (item["title"], item["url"], item["created_at"]) == ("7", None, None)
    assert (item["views"], item["likes"], item["duration"]) == (None, None, None)
    assert item["chapters"] == [{"start": 3.0, "title": None}]
    assert (item["tags"], item["categories"], item["facts"]) == ([], ["Sea"], {"season": "0"})
    (file,) = item["files"]
    assert file["state"] == "missing" and not file["words"]
    assert videos.file("m1") is None and videos.subtitles("m1") is None
    assert details(videos, "v2")["duration"] is None
    assert videos.comments("v1")["total"] == 1
    assert videos.page(filters=VideoFilters(list="l2"))["total"] == 1


@pytest.mark.parametrize(
    ("address", "key"),
    [
        (f"{HOST}/watch?v=a", "youtube.com/watch?v=a"),
        ("http://youtube.com/watch/?v=a", "youtube.com/watch?v=a"),
        ("https://vimeo.com/1/", "vimeo.com/1"),
        ("https://[bad", None),
        ("mailto:a@example.org", None),
        (None, None),
    ],
)
def test_addresses_of_one_video_have_one_key(address: str | None, key: str | None) -> None:
    assert address_key(address) == key


def test_fr_ver_02_an_incremental_capture_shows_what_the_one_before_it_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = VideoSite(tmp_path / "ytdlp", monkeypatch)
    old, new = "a" * 11, "b" * 11
    site.video(old, "Old", day=1)
    site.channel(f"{HOST}/@night", [old])
    changes = {"request": {"mode": "incremental"}}
    first = run(tmp_path, f"{HOST}/@night", **changes)
    site.video(new, "New", day=2)
    site.channel(f"{HOST}/@night", [new, old])
    second = run(tmp_path, f"{HOST}/@night", **changes)
    videos = Videos(folder(second), Storage(tmp_path / "storage"))
    try:
        about = videos.about()
        assert about is not None and about["videos"] == 2
        # what did not change comes after everything else, so the order of the list is not known
        assert about["sorts"] == ["newest", "oldest", "views"]
        lines = {one["title"]: one for one in videos.page(sort="listed")["videos"]}
        assert list(lines) == ["New", "Old"]
        assert lines["New"]["state"] == lines["Old"]["state"] == "saved"
        item = details(videos, lines["Old"]["id"])
        path, *_ = videos.file(item["files"][0]["id"]) or (None,)
        assert path is not None and path.is_relative_to(folder(first))
        assert videos.subtitles(next(one["id"] for one in item["files"] if one["words"]))
    finally:
        videos.close()
    # the capture that has the files is gone
    folder(first).rename(tmp_path / "elsewhere")
    videos = Videos(folder(second), Storage(tmp_path / "storage"))
    try:
        lines = {one["title"]: one for one in videos.page()["videos"]}
        assert lines["New"]["state"] == "saved"
        assert lines.get("Old", {"state": "away"})["state"] == "away"
    finally:
        videos.close()


def test_nfr_perf_08_a_big_channel(tmp_path: Path) -> None:
    made = Clips(20_000)
    storage = tmp_path / "storage"
    capture = made.write(storage)
    began = time.monotonic()
    videos = Videos(capture, Storage(storage))
    try:
        assert time.monotonic() - began < 10
        began = time.monotonic()
        assert videos.page(offset=15_000)["total"] == 20_005
        details(videos, made.id("video", "plain12000"), filters=VideoFilters(since="2030-01-01"))
        videos.page(sort="views", offset=10_000)
        videos.lists()
        assert time.monotonic() - began < 1
    finally:
        videos.close()
