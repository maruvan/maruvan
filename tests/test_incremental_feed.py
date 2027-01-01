"""Incremental captures of a feed, and what its captures say together (FR-VER-02, FR-VER-04,
AC-25, ADR-0049, ADR-0058)."""

from __future__ import annotations

import random
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from chain_fixture import captures, plain
from feed_fixture import MP3, PNG, FeedSite, Item, entities, files_of, folder, rows, run
from maruvan_core.chain import HELD, whole_entities
from maruvan_core.compare import compare_captures
from maruvan_core.posts import Posts
from maruvan_core.runner import RunResult
from maruvan_core.storage import Storage
from maruvan_core.timeline import object_history, project_state

CHANGES = {"request": {"mode": "incremental"}}


@pytest.fixture
def site() -> Iterator[FeedSite]:
    made = FeedSite(
        [
            Item("2", "Two", "<p>Two</p>", [("/2.mp3", "audio/mpeg", None)], ("Radio",), day=2),
            Item(
                *("1", "One", "<p>One</p>"),
                [("/1.mp3", "audio/mpeg", len(MP3))],
                ("Radio",),
                "/pic.png",
            ),
        ]
    )
    made.put("/1.mp3", MP3, "audio/mpeg", ETag='"1"')
    made.put("/2.mp3", MP3 * 2, "audio/mpeg", ETag='"2"')
    made.put("/pic.png", PNG, "image/png", ETag='"p"')
    with made.serve():
        yield made


def capture(directory: Path, site: FeedSite, **options: Any) -> RunResult:
    site.asked()
    result = run(directory, f"{site.url}/feed.xml", **{**CHANGES, **options})
    assert result.exit_code == 0, result.message
    return result


def same(result: RunResult) -> set[str]:
    path = folder(result) / "data/normalized/checked.jsonl.gz"
    lines = rows(path) if path.exists() else []
    return {line["native_id"].rpartition("/")[2] for line in lines if line["state"] == "same"}


def shown(made: Path) -> dict[tuple[str, str], Any]:
    """Everything that a capture shows, with the bytes of the files."""
    found = {}
    keys = {one["id"]: f"{one['kind']} {one['native_id']}" for one in whole_entities(made)}
    left = ("id", "project_id", "raw_ref", "first_seen_capture_id", "last_seen_capture_id", HELD)
    for entity in whole_entities(made):
        about = {name: value for name, value in entity.items() if name not in left}
        about["parent_id"] = keys.get(entity["parent_id"])
        about["attachments"] = [(keys[a["entity_id"]], a["role"]) for a in entity["attachments"]]
        if entity["file"]:
            held = Path((entity.get(HELD) or {"folder": made})["folder"])
            about["content"] = (held / entity["file"]["path"]).read_bytes()
        found[entity["kind"], entity["native_id"]] = about
    return found


def test_only_what_is_new_is_downloaded(tmp_path: Path, site: FeedSite) -> None:
    first = capture(tmp_path, site)
    assert first.manifest and first.manifest["mode"] == "full"
    site.pages[0].insert(0, Item("3", "Three", files=[("/3.mp3", "audio/mpeg", None)], day=3))
    site.put("/3.mp3", MP3 * 3, "audio/mpeg")
    site.pages[0][2] = replace(site.pages[0][2], html="<p>One, and a word</p>")
    second = capture(tmp_path, site)
    assert second.manifest and second.manifest["mode"] == "incremental"
    assert set(entities(second, "post")) == {"3", "1"}  # a new one and a changed one
    assert files_of(second) == {"3.mp3": MP3 * 3}
    assert same(second) == {"2", "1.mp3", "2.mp3", "pic.png"}
    # the size that the feed gives is enough; without one the server is asked, and answers 304
    assert set(site.asked()) == {"/feed.xml", "/3.mp3", "/2.mp3", "/pic.png"}
    # the feed itself is there as a whole
    assert (folder(second) / "data/raw/feed/page-0001.xml").read_bytes() == site.feed(1)
    counted = {state: n for state, n in (second.changes or {}).items() if n}
    assert counted.get("new") == 2 and counted.get("changed") == 1, counted


def test_an_entry_that_left_the_feed_is_not_deleted(tmp_path: Path, site: FeedSite) -> None:
    for request in ({"mode": "full"}, {"mode": "incremental"}):
        first = capture(tmp_path / request["mode"], site)
        gone = site.pages[0].pop()
        second = capture(tmp_path / request["mode"], site, request=request)
        site.pages[0].append(gone)
        assert second.changes is not None
        assert not second.changes.get("gone"), second.changes
        storage = Storage(tmp_path / request["mode"] / "storage")
        project = storage.project_dir("default", "radio")
        state = project_state(storage, project, state="gone", limit=100)
        assert not state["items"], state
        assert folder(first).exists()


def test_a_file_of_another_size_is_downloaded_again(tmp_path: Path, site: FeedSite) -> None:
    capture(tmp_path, site)
    site.pages[0][1] = replace(site.pages[0][1], files=[("/1.mp3", "audio/mpeg", 99)])
    site.put("/1.mp3", MP3 * 4, "audio/mpeg", ETag='"1b"')
    second = capture(tmp_path, site)
    # a name of its own: the texts name files by their path
    assert files_of(second) == {"1-1.mp3": MP3 * 4}
    third = capture(tmp_path, site)
    assert not files_of(third) and "1.mp3" in same(third)
    held = {key: one for key, one in shown(folder(third)).items() if key[0] == "media"}
    assert held["media", f"{site.url}/1.mp3"]["content"] == MP3 * 4


def test_the_viewer_shows_an_episode_of_an_earlier_capture(tmp_path: Path, site: FeedSite) -> None:
    capture(tmp_path, site)
    site.pages[0][1] = replace(site.pages[0][1], title="One again")
    second = capture(tmp_path, site)
    posts = Posts(folder(second), Storage(tmp_path / "storage"))
    try:
        assert [one["title"] for one in posts.page(limit=10)["posts"]] == ["Two", "One again"]
        item = posts.item(entities(second, "post")["1"]["id"])
        assert item is not None
        assert [node["kind"] for node in item["nodes"]] == ["text", "audio"]
        assert item["picture"] is not None
    finally:
        posts.close()


@pytest.mark.parametrize("policy", ["warc-only", "files-only"])
def test_where_the_bodies_are(tmp_path: Path, site: FeedSite, policy: str) -> None:
    """A body that is only in WARC cannot be read by its path: the file is asked for again."""
    capture(tmp_path, site, payload_policy=policy)
    second = capture(tmp_path, site, payload_policy=policy)
    assert (same(second) >= {"1.mp3", "2.mp3"}) is (policy == "files-only")


# --- AC-25 -----------------------------------------------------------------------------------


def another_day(site: FeedSite, chance: random.Random, turn: int) -> None:
    page = site.pages[0]
    for number, item in enumerate(page):
        if chance.random() < 0.2:
            page[number] = replace(item, html=f"<p>{item.guid} {turn}</p>")
        if chance.random() < 0.2:
            page[number] = replace(page[number], categories=(f"C{chance.randint(1, 3)}",))
        if chance.random() < 0.2 and item.files:
            page[number] = replace(page[number], files=item.files[1:])
        if chance.random() < 0.2:
            page[number] = replace(page[number], cover=chance.choice([None, "/pic.png"]))
    for path in [*site.answers]:
        if chance.random() < 0.2:
            body = f"{path} {turn}".encode() * (9 + turn)
            kind = "image/png" if path.endswith("png") else "audio/mpeg"
            site.put(path, body, kind, ETag=f'"{path}{turn}"')
            for number, item in enumerate(page):  # a size that is not true proves too much
                sizes = [(at, mime, size and len(body)) for at, mime, size in item.files]
                if any(at == path for at, _, _ in item.files):
                    page[number] = replace(item, files=sizes)
    for _ in range(chance.randint(0, 2)):
        guid = str(turn * 10 + chance.randint(0, 9))
        if all(item.guid != guid for item in page):
            path = f"/{guid}.mp3"
            site.put(path, MP3 + guid.encode(), "audio/mpeg", ETag=f'"{guid}"')
            page.insert(0, Item(guid, f"T{guid}", "<p>x</p>", [(path, "audio/mpeg", None)], day=5))
    del page[6:]


@pytest.mark.parametrize("seed", range(6))
def test_ac_25_a_chain_is_the_same_as_full_captures(
    tmp_path: Path, site: FeedSite, seed: int
) -> None:
    chance = random.Random(seed)
    have: dict[Any, Any] = {}
    known: set[tuple[str, str]] = set()
    for turn in range(5):
        full = capture(tmp_path / "full", site, request={"mode": "full"})
        chain = capture(tmp_path / "chain", site)
        assert chain.manifest and chain.manifest["mode"] == ("incremental" if turn else "full")
        everything, whole = shown(folder(full)), shown(folder(chain))
        assert whole.keys() == everything.keys()
        for key, entity in everything.items():
            for one in (entity, whole[key]):
                if one["file"]:
                    one["file"] = {**one["file"], "path": ""}  # the names may differ
                    one["extra"] = {**one["extra"], "last_modified": None}
            assert whole[key] == entity, key
        assert chain.changes == full.changes
        known |= everything.keys()
        fresh = {key for key in everything if have.get(key) != everything[key]}
        own = {
            (one["kind"], native_id)
            for native_id, one in entities(chain).items()
            if one["kind"] in ("post", "media")
        }
        assert own <= fresh
        have |= everything
        another_day(site, chance, turn + 1)
    projects = [
        (storage := Storage(tmp_path / name / "storage"), storage.project_dir("default", "radio"))
        for name in ("full", "chain")
    ]
    ours, theirs = (captures(made) for _, made in projects)
    for n, pair in enumerate(zip(ours, theirs, strict=True)):
        states = [
            plain(project_state(*project, at=str(made), limit=1000))
            for project, made in zip(projects, pair, strict=True)
        ]
        assert states[0] == states[1] and not states[0]["errors"]
        for before in range(n):
            differences = [
                plain(compare_captures(*project, [str(made[before]), str(made[n])], limit=1000))
                for project, made in zip(projects, (ours, theirs), strict=True)
            ]
            assert differences[0] == differences[1]
    for kind, native_id in known:
        lives = [plain(object_history(*project, native_id, kind=kind)) for project in projects]
        assert lives[0] == lives[1]
