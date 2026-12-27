"""Incremental captures of a WordPress site (FR-VER-02, FR-VER-08, AC-25, ADR-0049)."""

from __future__ import annotations

import json
import random
import re
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest

import wordpress_fixture as wp
from blog_fixture import Blog
from chain_fixture import captures, plain, same, source_id, warnings
from maruvan_core.chain import HELD, whole_entities
from maruvan_core.compare import compare_captures
from maruvan_core.credentials import CredentialStore
from maruvan_core.export import export_capture, has_entities, iter_entities
from maruvan_core.files import Files
from maruvan_core.posts import Posts
from maruvan_core.storage import Storage
from maruvan_core.timeline import object_history, project_state
from maruvan_strategies.wordpress.api import WordpressCapture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake wparc is a script")

ALL = (
    *("users/1", "users/2", "categories/5", "categories/6", "tags/5"),
    *("media/21", "media/22", "media/23", "pages/11", "pages/12"),
    *("posts/1", "posts/2", "posts/3", "comments/31", "comments/32"),
)
MEDIA = {name for name in ALL if name.startswith("media/")}


@pytest.fixture
def blog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Blog]:
    source = Blog(tmp_path)
    with source.serve(monkeypatch):
        source.mode = "incremental"
        source.options["download_media"] = True
        source.put(*ALL)
        for name in sorted(MEDIA):
            source.upload(name, name.encode())
        source.change("posts/1", content=text("Lamp", "media/21"), featured_media=22)
        source.change("comments/32", parent=31, author=2)
        source.change("categories/6", parent=5)
        source.change("pages/12", parent=11)
        yield source


def text(words: str, *media: str) -> dict[str, Any]:
    """The text of a post that shows these pictures."""
    images = "".join(f'<img src="{address(name)}" alt="">' for name in media)
    return {"rendered": f"<p>{words}</p>{images}", "protected": False}


def address(name: str) -> str:
    return f"{wp.UPLOADS}/{name.split('/')[1]}.png"


def saved(blog: Blog) -> set[str]:
    """The records that the last capture has itself."""
    found = iter_entities(blog.capture_dir) if has_entities(blog.capture_dir) else ()
    return {blog.names[entity["kind"], entity["native_id"]] for entity in found}


def shown(capture: Path) -> dict[tuple[str, str], Any]:
    """Everything that a capture shows of the site, with the bytes of the media. What an entity
    names is given by its number."""
    entities = list(whole_entities(capture))
    keys = {entity["id"]: f"{entity['kind']} {entity['native_id']}" for entity in entities}
    assert len(keys) == len(entities)
    left = ("id", "project_id", "raw_ref", "first_seen_capture_id", "last_seen_capture_id", HELD)
    found = {}
    for entity in entities:
        about = {name: value for name, value in entity.items() if name not in left}
        for link in ("parent_id", "thread_id", "reply_to_id"):
            about[link] = keys.get(entity[link])  # what is above a record may be gone
        if author := entity["author"]:
            about["author"] = {**author, "entity_id": keys.get(author["entity_id"])}
        about["attachments"] = [
            {**one, "entity_id": keys[one["entity_id"]]} for one in entity["attachments"]
        ]
        if entity["kind"] == "media":  # the record of the file is another one after any plugin
            about.pop("extra"), about.pop("content_hash")
            folder = Path((entity.get(HELD) or {"folder": capture})["folder"])
            if entity["file"]:
                about["content"] = (folder / entity["file"]["path"]).read_bytes()
        found[entity["kind"], entity["native_id"]] = about
    return found


# --- AC-25 --------------------------------------------------------------------------------


def _another_day(blog: Blog, chance: random.Random, turn: int) -> None:
    """What people do with a site between two captures."""

    def some(word: str, share: float) -> list[str]:
        names = sorted(name for name in blog.records if name.startswith(f"{word}/"))
        return [name for name in names if chance.random() < share]

    def one(word: str) -> int:
        names = some(word, 1)
        return int(chance.choice(names).split("/")[1]) if names else 0

    for word in ("posts", "pages", "comments", "media", "categories", "users"):
        blog.drop(*some(word, 0.12))
    new = [f"{chance.choice(['posts', 'comments', 'pages'])}/{chance.randint(1, 40)}"]
    new += [f"media/{chance.randint(21, 26)}", f"users/{chance.randint(1, 3)}"]
    fresh = [name for name in new if name not in blog.records]
    blog.put(*blog.records, *fresh)
    for name in [one for one in fresh if one.startswith("media/")] + some("media", 0.15):
        blog.upload(name, f"{name} {turn}".encode())
    for name in some("media", 0.3):  # a plugin writes into the record
        blog.change(name, yoast_head=f"<!-- SEO {chance.randint(1, 3)} -->")
    for name in some("media", 0.1):
        blog.change(name, alt_text=f"A lamp {turn}")
    for name in some("media", 0.1):
        blog.change(name, post=one("posts"), author=one("users"))
    for name in some("posts", 0.2) + some("pages", 0.2):
        shows = [f"media/{chance.randint(21, 26)}" for _ in range(chance.randint(0, 2))]
        blog.change(name, content=text(f"{name} {turn}", *shows))
    for name in some("posts", 0.15):
        blog.change(name, featured_media=one("media"), author=one("users"))
    for name in some("pages", 0.2):
        blog.change(name, parent=one("pages"))
    for name in some("comments", 0.2):
        blog.change(name, post=one("posts"), parent=one("comments"))
    for name in some("users", 0.2) + some("categories", 0.15) + some("comments", 0.1):
        blog.records[name] = f"{name} {turn}"
        if name.startswith("comments/"):
            blog.change(name, content=text(f"{name} {turn}"))


@pytest.mark.parametrize("seed", range(6))
def test_ac_25_a_chain_is_the_same_as_full_captures(blog: Blog, seed: int) -> None:
    chance = random.Random(seed)
    chain, full = blog.storage, blog.storage.parent / "full"
    have: dict[str, Any] = {}
    for turn in range(5):
        results = {}
        for storage, mode in ((full, "full"), (chain, "incremental")):
            blog.storage, blog.mode = storage, mode
            blog.downloads()
            results[storage] = blog.run()
            assert results[storage].exit_code == 0, results[storage].message
            if storage == full:
                everything, events = shown(blog.capture_dir), blog.events()
        assert blog.manifest["mode"] == ("incremental" if turn else "full")
        whole = shown(blog.capture_dir)
        assert whole.keys() == everything.keys()
        for key, entity in everything.items():
            assert whole[key] == entity, key
        assert blog.events() == events
        assert results[chain].changes == results[full].changes
        # a file is downloaded when it was uploaded, and a record is saved when it changed
        now = {blog.names[key]: entity for key, entity in everything.items()}
        fresh = {name for name in now if have.get(name) != now[name]}
        assert set(blog.downloads()) <= {name for name in fresh if name.startswith("media/")}
        assert saved(blog) | set(same(blog)) == set(now) and not saved(blog) & set(same(blog))
        records = {name for name in fresh if not name.startswith("media/")}
        assert {name for name in saved(blog) if not name.startswith("media/")} <= records
        for name in records - saved(blog):  # the category above it was deleted
            before = {**have[name], "parent_id": None, "reply_to_id": None}
            assert before == {**now[name], "parent_id": None, "reply_to_id": None}
        have |= now
        _another_day(blog, chance, turn)

    projects = [
        (Storage(root), root / blog.project_dir.relative_to(chain)) for root in (full, chain)
    ]
    ours, theirs = (captures(folder) for _, folder in projects)
    for n, pair in enumerate(zip(ours, theirs, strict=True)):
        states = [
            project_state(*project, at=str(folder), state=state, limit=1000)
            for project, folder in zip(projects, pair, strict=True)
            for state in (None, "gone")
        ]
        assert plain(states[:2]) == plain(states[2:]) and not states[2]["errors"]
        for before in range(n):
            differences = [
                compare_captures(*project, [str(made[before]), str(made[n])], limit=1000)
                for project, made in zip(projects, (ours, theirs), strict=True)
            ]
            assert plain(differences[0]) == plain(differences[1])
    for kind, native_id in blog.names:
        if (kind, native_id) in everything or blog.names[kind, native_id] in have:
            lives = [object_history(*project, native_id, kind=kind) for project in projects]
            assert plain(lives[0]) == plain(lives[1])


# --- what is saved ------------------------------------------------------------------------


def test_fr_ver_02_nothing_changed(blog: Blog) -> None:
    assert blog.run().exit_code == 0
    first, everything = blog.capture_id, shown(blog.capture_dir)
    assert sorted(blog.downloads()) == sorted(MEDIA)
    result = blog.run()
    assert result.exit_code == 0 and blog.manifest["status"] == "complete"
    assert same(blog) == dict.fromkeys(ALL, first) and saved(blog) == set()
    assert blog.downloads() == [] and not list(blog.capture_dir.glob("data/files/**/*.png"))
    assert shown(blog.capture_dir) == everything and blog.events() == {}
    assert blog.manifest["mode"] == "incremental"
    assert blog.manifest["parent_capture_id"] == first
    media = blog.manifest["coverage"]["media"]
    assert (media["unchanged"], media["saved"], media["missing"]) == (3, 0, 0)
    # the lists of the site are saved whole: they tell what is not there any more
    raw = blog.capture_dir / f"data/raw/wparc/{wp.HOST}/data/wp_v2_posts.jsonl"
    assert len(raw.read_text(encoding="utf-8").splitlines()) == 3


def test_fr_ver_02_what_is_new_and_what_is_changed(blog: Blog) -> None:
    blog.run()
    first = blog.capture_id
    blog.downloads()
    blog.put(*ALL, "posts/4", "media/24", posts_2="Another title")
    blog.upload("media/22", b"another picture")
    blog.upload("media/24", b"a new picture")
    blog.drop("posts/3")
    blog.run()
    assert saved(blog) == {"posts/2", "posts/4", "media/22", "media/24"}
    assert sorted(blog.downloads()) == ["media/22", "media/24"]
    assert set(same(blog)) == set(ALL) - {"posts/2", "posts/3", "media/22"}
    assert set(same(blog).values()) == {first}
    assert blog.events() == {
        "new": {"posts/4", "media/24"},
        "changed": {"posts/2", "media/22"},
        "gone": {"posts/3"},
    }
    second = blog.capture_id
    blog.run()
    assert saved(blog) == set()
    assert {name for name, holder in same(blog).items() if holder == second} == {
        *("posts/2", "posts/4", "media/22", "media/24")
    }


def test_fr_ver_02_a_plugin_that_writes_into_the_records_of_files(blog: Blog) -> None:
    """Yoast SEO puts its version into the record of every file: none is downloaded for it."""
    for name in MEDIA:
        blog.change(name, yoast_head="<!-- Yoast SEO 23.0 -->")
    blog.run()
    blog.downloads()
    for name in MEDIA:
        blog.change(name, yoast_head="<!-- Yoast SEO 23.1 -->", modified="2024-05-02T00:00:00")
    blog.run()
    assert blog.downloads() == [] and saved(blog) == set() and blog.events() == {}


@pytest.mark.parametrize(
    "fields",
    [
        {"modified_gmt": "2025-01-01T00:00:00"},
        {"media_details": {"filesize": 5}},
        {"title": {"rendered": "Another"}},
        {"caption": {"rendered": "<p>Another</p>"}},
        {"mime_type": "image/x-png"},
    ],
    ids=lambda fields: next(iter(fields)),
)
def test_fr_ver_02_what_tells_another_file(blog: Blog, fields: dict[str, Any]) -> None:
    blog.run()
    blog.downloads()
    blog.change("media/21", **fields)
    blog.run()
    assert blog.downloads() == ["media/21"]
    assert {name for name in saved(blog) if name in MEDIA} == {"media/21"}


def test_fr_ver_02_an_author_with_another_name(blog: Blog) -> None:
    """The name is in every post of the author, so the posts are saved again, but not the files:
    their lines say who the author is."""
    blog.run()
    blog.downloads()
    blog.put(*ALL, users_1="Ann Lamp")
    blog.run()
    assert saved(blog) >= {"users/1", "posts/1", "pages/11"}
    assert not saved(blog) & MEDIA and blog.downloads() == []
    entities = shown(blog.capture_dir)
    for name in ("posts/1", "media/21"):
        author = entities[blog.of(name)]["author"]
        assert author == {**author, "name": "Ann Lamp", "entity_id": "account 1"}, name


def test_fr_ver_02_an_author_that_is_gone(blog: Blog) -> None:
    blog.run()
    blog.downloads()
    blog.drop("users/1")
    blog.run()
    assert blog.downloads() == [] and not saved(blog) & MEDIA
    author = shown(blog.capture_dir)[blog.of("media/21")]["author"]
    assert author["native_id"] == "1" and author["entity_id"] is None


def test_fr_ver_02_records_that_name_what_did_not_change(blog: Blog) -> None:
    """A new post with an old picture, a new comment to an old post, and an old comment to a
    post that is another version now."""
    blog.run()
    blog.put(*ALL, "posts/4", "comments/33", posts_1="Lamp 2")
    blog.change("posts/4", content=text("New", "media/21"), featured_media=23)
    blog.change("comments/33", post=2, parent=31)
    blog.run()
    assert saved(blog) == {"posts/1", "posts/4", "comments/33"}
    entities = shown(blog.capture_dir)
    post = entities[blog.of("posts/4")]
    assert [one["entity_id"] for one in post["attachments"]] == ["media 23"]
    assert 'src="data/files/wp-content/uploads/2024/05/21.png"' in post["content_html"]
    new, old = entities[blog.of("comments/33")], entities[blog.of("comments/31")]
    assert (new["parent_id"], new["reply_to_id"]) == ("post 2", "comment 31")
    assert old["parent_id"] == "post 1"


def test_fr_ver_02_a_file_that_the_site_does_not_have(blog: Blog) -> None:
    """It is asked for in every capture, as it may be back."""
    file = blog._served.pop(f"/wp-content/uploads/2024/05/{21}.png")
    assert blog.run().exit_code == 3
    first = blog.capture_id
    blog.downloads()
    assert blog.run().exit_code == 3
    assert set(blog.downloads()) == {"media/21"}
    assert same(blog)["media/21"] == first and saved(blog) == set()
    blog._served["/wp-content/uploads/2024/05/21.png"] = file
    assert blog.run().exit_code == 0
    assert set(blog.downloads()) == {"media/21"} and "media/21" in saved(blog)
    assert shown(blog.capture_dir)[blog.of("media/21")]["content"] == b"media/21"


def test_fr_ver_02_other_options(blog: Blog) -> None:
    """A capture has the files that the project wants, as a full one would."""
    blog.run()
    first = blog.capture_id
    blog.downloads()
    blog.run(download_media=False)
    assert saved(blog) & MEDIA == MEDIA and blog.downloads() == []
    assert not any(shown(blog.capture_dir)[blog.of(name)]["file"] for name in MEDIA)
    second = blog.capture_id
    blog.run(download_media=False)
    assert saved(blog) == set() and {same(blog)[name] for name in MEDIA} == {second}
    blog.run(media_types=["video/*"])
    assert not saved(blog) & MEDIA and blog.downloads() == []
    blog.run()
    assert sorted(blog.downloads()) == sorted(MEDIA) == sorted(saved(blog) & MEDIA)
    assert same(blog)["users/1"] == first


def test_fr_ver_02_another_login_is_a_full_capture(
    blog: Blog, monkeypatch: pytest.MonkeyPatch
) -> None:
    blog.run()
    monkeypatch.setenv("MARUVAN_CRED_BLOG", "anna:abcd efgh")
    CredentialStore().bind_secret("app_password", "blog", [wp.HOST])
    blog.credentials = ["app_password:blog"]
    told = warnings(blog)
    blog.run()
    assert blog.manifest["mode"] == "full" and saved(blog) == set(ALL)
    assert [one for one in told if "another login" in one]


# --- a capture that was interrupted, and captures that are not right ------------------------


@pytest.mark.parametrize("when", ["_files", "_output"])
def test_an_interrupted_incremental_capture_goes_on(
    blog: Blog, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    blog.run()
    first = blog.capture_id
    blog.put(*ALL, posts_2="Another title")
    blog.upload("media/22", b"another picture")
    original = getattr(WordpressCapture, when)

    def interrupted(self: WordpressCapture, *args: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(WordpressCapture, when, interrupted)
    with pytest.raises(KeyboardInterrupt):
        blog.run()
    monkeypatch.setattr(WordpressCapture, when, original)
    blog.mode = None  # it goes on as it was begun
    assert blog.run().exit_code == 0
    assert blog.manifest["mode"] == "incremental"
    assert saved(blog) == {"posts/2", "media/22"}
    assert same(blog) == dict.fromkeys(set(ALL) - saved(blog), first)
    assert shown(blog.capture_dir)[blog.of("media/22")]["content"] == b"another picture"


def test_a_damaged_earlier_capture_is_named_and_not_needed(blog: Blog) -> None:
    blog.run()
    entities = blog.capture_dir / "data/normalized/entities.jsonl.gz"
    entities.chmod(0o644)
    content = entities.read_bytes()
    entities.write_bytes(content[: len(content) // 2])
    told = warnings(blog)
    blog.run()
    assert [one for one in told if "cannot be read" in one]
    assert saved(blog) and saved(blog) | set(same(blog)) == set(ALL)


def test_a_file_that_is_gone_from_its_capture_is_saved_again(blog: Blog) -> None:
    blog.run()
    [file] = blog.capture_dir.glob("data/files/**/22.png")
    file.unlink()
    blog.downloads()
    blog.run()
    assert blog.downloads() == ["media/22"] and saved(blog) == {"media/22"}


def test_fr_ver_02_the_line_says_what_the_record_is(blog: Blog) -> None:
    """Without the earlier capture the lines are all that is known of what did not change."""
    blog.run()
    before, first = shown(blog.capture_dir), blog.capture_dir
    blog.run()
    shutil.move(first, blog.storage.parent / "away")
    entities = {(one["kind"], one["native_id"]): one for one in whole_entities(blog.capture_dir)}
    assert set(entities) == set(before)
    for key, entity in entities.items():
        for name in ("title", "url", "created_at", "edited_at"):
            assert entity[name] == before[key].get(name), (key, name)


# --- viewers and exports --------------------------------------------------------------------


@pytest.fixture
def chain(blog: Blog) -> tuple[Path, Path]:
    """A full capture, and one that has only another version of the post 1."""
    blog.run()
    first = blog.capture_dir
    blog.put(*ALL, "comments/33", posts_1="Lamp 2")
    blog.run()
    assert saved(blog) == {"posts/1", "comments/33"}
    return first, blog.capture_dir


def test_fr_ver_08_the_posts_of_a_chain_open(blog: Blog, chain: tuple[Path, Path]) -> None:
    first, second = chain
    posts = Posts(second, Storage(blog.storage))
    try:
        listed = {post["title"]: post["id"] for post in posts.page(limit=10)["posts"]}
        assert set(listed) >= {"Lamp 2", "Record posts/2", "Record posts/3"}
        lamp, old = posts.item(listed["Lamp 2"]), posts.item(listed["Record posts/2"])
        assert lamp is not None and old is not None
        assert old["away"] is None and "Record posts/2" in json.dumps(old["nodes"])
        assert HELD not in old["entity"]
        # the picture in the text and the one that stands for the post are in the first capture
        pictures = {
            entity["id"]: entity for entity in iter_entities(first) if entity["kind"] == "media"
        }
        shown_here = json.dumps(lamp)
        inside = [one for one in pictures if one in shown_here]
        assert {pictures[one]["native_id"] for one in inside} == {"21", "22"}
        for one in inside:
            found = posts.file(one)
            assert found is not None and found[0].is_relative_to(first.resolve())
        comments = posts.comments(listed["Lamp 2"])
        assert comments["total"] == 3 and not any(one["away"] for one in comments["comments"])
    finally:
        posts.close()


def test_fr_ver_08_the_posts_of_a_chain_without_the_first_capture(
    blog: Blog, chain: tuple[Path, Path], tmp_path: Path
) -> None:
    first, second = chain
    away = json.loads((first / "maruvan.json").read_text(encoding="utf-8"))["capture_id"]
    shutil.move(first, tmp_path / "away")
    posts = Posts(second, Storage(blog.storage))
    try:
        listed = {post["title"]: post["id"] for post in posts.page(limit=10)["posts"]}
        old, lamp = posts.item(listed["Record posts/2"]), posts.item(listed["Lamp 2"])
        assert old is not None and lamp is not None
        assert (old["away"], lamp["away"]) == (away, None)
        found = posts.comments(listed["Lamp 2"])["comments"]
        assert sorted(str(one["away"]) for one in found) == sorted([away, away, "None"])
    finally:
        posts.close()


def test_fr_ver_08_the_media_library_of_a_chain_opens(blog: Blog, chain: tuple[Path, Path]) -> None:
    files = Files(chain[1], Storage(blog.storage))
    try:
        assert files.about()["files"] == 3 and files.about()["unchanged"] == 3
        for entity in whole_entities(chain[1]):
            if entity["kind"] == "media":
                found = files.file(entity["id"])
                assert found is not None
                assert found[0].read_bytes() == f"media/{entity['native_id']}".encode()
    finally:
        files.close()


def test_fr_ver_08_the_html_view_leads_to_the_files_of_the_chain(
    chain: tuple[Path, Path], tmp_path: Path
) -> None:
    first, second = chain
    folder = tmp_path / "view"
    export_capture(second, "html", folder)
    pages = {path: path.read_text(encoding="utf-8") for path in folder.glob("*.html")}
    path, page = next((path, page) for path, page in pages.items() if "<p>Lamp</p>" in page)
    links = {unquote(one) for one in re.findall(r'src="([^"]*/21\.png)"', page)}
    assert links == {f"{source_id(first)}/data/files/wp-content/uploads/2024/05/21.png"}
    [link] = links
    assert (path.parent / link).read_bytes() == b"media/21"
    assert source_id(first) in page  # it is named beside what did not change
