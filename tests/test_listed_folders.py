"""What the strategies that list folders say they checked (FR-VER-04, FR-VER-05, ADR-0049): what
was deleted is found, and nothing else looks deleted."""

from __future__ import annotations

import copy
import random
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from databases import database
from folders_fixture import S3, SOURCES, Drive, Ftp, Nextcloud, Source, Tree, Yandex, paths_of
from ftp_server import Link
from gdrive_server import Node
from maruvan_strategies import listed
from maruvan_strategies.gdrive import storage as gd_storage
from maruvan_strategies.gdrive.storage import DriveCrawl
from maruvan_strategies.listed import area
from maruvan_strategies.yandex_disk import api as yd_api
from maruvan_strategies.yandex_disk.storage import YandexDiskCapture

BIG = b"x" * 5000


def make_tree() -> Tree:
    return {
        "readme.txt": b"read me",
        "docs": {"a.txt": b"one", "b.pdf": b"two", "old": {"c.txt": b"three"}},
        "big": {"film.mp4": BIG},
    }


EVERYTHING = set(paths_of(make_tree()))


def start(name: str, directory: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Source]:
    source = SOURCES[name](directory)
    with source.serve(monkeypatch):
        source.set(make_tree())
        yield source


@pytest.fixture(params=SOURCES)
def source(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:
    yield from start(request.param, tmp_path, monkeypatch)


def one(name: str) -> Any:
    @pytest.fixture(name=name)
    def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
        yield from start(name, tmp_path, monkeypatch)

    return fixture


ftp, s3, nextcloud, yandex, gdrive = (one(name) for name in SOURCES)


# --- all of them -------------------------------------------------------------------------


def test_fr_ver_05_what_was_deleted_is_found(source: Source) -> None:
    result = source.run()
    assert result.exit_code == 0, result.message
    assert source.there() == EVERYTHING and source.lines == {} and source.unread == set()

    tree = make_tree()
    del tree["docs"]["old"], tree["docs"]["b.pdf"]
    tree["readme.txt"] = b"read me again"
    tree["docs"]["new.txt"] = b"four"
    source.set(tree)
    result = source.run()
    assert result.exit_code == 0, result.message
    assert source.events() == {
        "new": {"docs/new.txt"},
        "changed": {"readme.txt"},
        "gone": {"docs/b.pdf", "docs/old/", "docs/old/c.txt"},
    }
    assert result.changes == {"new": 1, "changed": 1, "gone": 3, "returned": 0, "missing": 0}

    source.set(make_tree())
    source.run()
    assert source.events()["returned"] == {"docs/b.pdf", "docs/old/", "docs/old/c.txt"}


def test_fr_ver_05_a_file_that_is_not_given_is_there(source: Source) -> None:
    source.run()
    source.denied = {"readme.txt", "docs/a.txt"}
    source.set(make_tree())
    source.run()
    assert "gone" not in source.events() and source.there() == EVERYTHING
    if source.strategy not in ("cloud.gdrive.public", "cloud.yandex_disk.public"):
        assert set(source.lines) == source.denied  # the clouds have an entity of every item


SKIPPED: list[tuple[dict[str, Any], set[str], set[str]]] = [
    ({"max_file_bytes": 1000}, {"big/film.mp4"}, set()),
    ({"skip_types": ["video"]}, {"big/film.mp4"}, set()),
    ({"include": ["*.txt"]}, {"big/film.mp4", "docs/b.pdf"}, set()),
    ({"exclude": ["docs/*.txt"]}, {"docs/a.txt", "docs/old/c.txt"}, set()),
    ({"exclude": ["docs"]}, {"docs/"}, {"docs/"}),
    ({"max_depth": 0}, {"docs/", "big/"}, {"docs/", "big/"}),
    ({"max_depth": 1}, {"docs/old/"}, {"docs/old/"}),
]


@pytest.mark.parametrize(("options", "skipped", "unread"), SKIPPED)
@pytest.mark.parametrize("name", ["ftp", "s3", "nextcloud", "gdrive"])
def test_fr_ver_04_what_the_project_leaves_out_is_there(
    name: str,
    options: dict[str, Any],
    skipped: set[str],
    unread: set[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if name == "s3" and unread:
        pytest.skip("a bucket has one list of all its keys")
    for source in start(name, tmp_path, monkeypatch):
        source.run()
        result = source.run(**options)
        assert result.exit_code == 0, result.message
        assert source.events() == {} and source.there() == EVERYTHING
        assert source.unread == unread
        if name != "gdrive":
            # a folder of a bucket has no entity when nothing in it was saved
            folders = {"big/"} if "big/film.mp4" in skipped else set()
            folders |= {"docs/old/"} if "docs/old/c.txt" in skipped else set()
            assert set(source.lines) == skipped | (folders if name == "s3" else set())

        # what the lists still name is looked for, also when it was never saved again
        tree = make_tree()
        gone = {path for path in skipped if not path.endswith("/")}
        for path in gone:
            folder: Any = tree
            for part in path.split("/")[:-1]:
                folder = folder[part]
            del folder[path.split("/")[-1]]
        source.set(tree)
        source.run(**options)
        if name == "s3":
            gone |= folders
        if name == "gdrive":
            gone &= {"docs/a.txt", "docs/b.pdf"}  # an empty list of the web proves nothing
        assert source.events() == ({"gone": gone} if gone else {})


def test_fr_ver_05_what_was_never_saved_can_be_deleted_too(source: Source) -> None:
    source.denied = {"docs/a.txt"}
    source.set(make_tree())
    source.run()
    assert "docs/a.txt" in source.there()
    tree = make_tree()
    del tree["docs"]["a.txt"]
    source.set(tree)
    source.run()
    assert source.events() == {"gone": {"docs/a.txt"}}


def test_fr_ver_04_a_list_that_a_limit_stopped_proves_nothing(source: Source) -> None:
    if source.strategy == "cloud.yandex_disk.public":
        pytest.skip("it has no limits")
    source.run()
    source.options = {"page_size": 2} if source.strategy == "storage.s3.public" else {}
    tree = make_tree()
    del tree["readme.txt"]
    source.set({"first.txt": b"1", **tree})
    result = source.run(max_files=1)
    assert result.exit_code == 3 and source.areas == []
    assert set(source.events()) <= {"new"} and source.there() >= EVERYTHING
    assert source.lines  # what is still in the queue


def test_fr_ver_04_a_limit_that_stopped_only_the_downloads(source: Source) -> None:
    """Every list was read, so what is not in them is gone."""
    if source.strategy == "cloud.yandex_disk.public":
        pytest.skip("it has no limits")
    source.set({name: name.encode() for name in ("a.txt", "b.txt", "c.txt")})
    source.run()
    source.set({name: name.encode() for name in ("a.txt", "b.txt")})
    result = source.run(max_files=1)
    assert result.exit_code == 3
    assert source.events() == {"gone": {"c.txt"}} and source.there() == {"", "a.txt", "b.txt"}
    assert source.lines == {"b.txt": "present"}


def interrupt(monkeypatch: pytest.MonkeyPatch, source: Source) -> None:
    """The power goes off at the second file."""
    owner: Any
    name = "_save"
    if isinstance(source, Ftp):
        from maruvan_strategies.ftp.storage import FtpCrawl as owner

        name = "_local_path"
    elif isinstance(source, S3):
        from maruvan_strategies.s3.storage import S3Crawl as owner
    elif isinstance(source, Nextcloud):
        from maruvan_strategies.nextcloud.storage import ShareCrawl as owner
    elif isinstance(source, Yandex):
        owner, name = YandexDiskCapture, "_check_file"
    else:
        owner, name = DriveCrawl, "_store"
    original: Callable[..., Any] = getattr(owner, name)
    calls = []

    def stopped(self: Any, *args: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("power cut")
        return original(self, *args)

    with monkeypatch.context() as patch:
        patch.setattr(owner, name, stopped)
        with pytest.raises(RuntimeError, match="power cut"):
            source.run()


@pytest.mark.parametrize("older", [False, True])
def test_fr_ver_04_a_resumed_capture(
    source: Source, older: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capture that Maruvan 0.4 began does not know which lists were not whole."""
    source.run()
    tree = make_tree()
    del tree["docs"]["b.pdf"]
    source.set(tree)
    interrupt(monkeypatch, source)
    [partial] = (source.project_dir / "captures").glob("*.partial")
    if older and isinstance(source, Yandex):
        state = partial / ".tmp/yadisk-listing.json"
        state.write_text(state.read_text(encoding="utf-8").replace('"partial": []', '"x": []'))
    elif older:
        [state] = (partial / ".tmp").glob("*.sqlite")
        with database(state) as db:
            assert db.execute("DELETE FROM meta WHERE key = ?", (listed.NOTES_UNREAD,)).rowcount
        db.close()
    result = source.run()
    assert result.exit_code == 0, result.message
    assert not partial.exists() and (source.areas == []) is older
    assert source.events() == ({} if older else {"gone": {"docs/b.pdf"}})


@pytest.mark.parametrize("seed", range(3))
def test_fr_ver_05_no_false_deletion_in_a_random_history(
    source: Source, seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever the project leaves out, the source refuses or a limit stops: what is there is
    never gone, and a capture of everything finds what is not."""
    chance = random.Random(seed)
    names = [f"{n}.{kind}" for n in range(3) for kind in ("txt", "mp4")]
    choices: list[dict[str, Any]] = [
        *({}, {"max_file_bytes": 100}, {"exclude": ["f1"]}, {"include": ["*.txt"]}),
        *({"max_depth": 1}, {"max_files": 2}, {"skip_types": ["video"], "max_depth": 2}),
    ]
    if isinstance(source, S3):
        choices = [one for one in choices if "max_depth" not in one]
    if isinstance(source, Yandex):
        choices = [{}, {"metadata_only": True}]
    if isinstance(source, Drive):
        source.use_key(monkeypatch)

    def grown(depth: int = 0) -> Tree:
        tree: Tree = {
            name: name.encode() * chance.choice([1, 40]) for name in chance.sample(names, 2)
        }
        if depth < 3 and chance.random() < 0.7:
            tree[f"f{chance.randrange(2)}"] = grown(depth + 1)
        return tree

    def change(tree: Tree) -> None:
        for name in list(tree):
            if isinstance(tree[name], dict):
                change(tree[name])
            if chance.random() < 0.25:
                del tree[name]
        if chance.random() < 0.4:
            tree[chance.choice(names)] = b"changed" * chance.choice([1, 40])
        if chance.random() < 0.3:
            tree.setdefault(f"f{chance.randrange(2)}", {"0.txt": b"new"})

    tree = {"always.txt": b"here", **grown()}
    for turn in range(6):
        files = [path for path, content in paths_of(tree).items() if content is not None]
        last = turn == 5
        source.denied = set() if last else set(chance.sample(files, chance.randrange(2)))
        source.set(tree)
        source.run(**({} if last else chance.choice(choices)))
        found = source.events()
        lost = found.get("gone", set()) | found.get("missing", set())
        # what came back after an earlier capture may stay gone until one looks at its folder
        assert not lost & source.there_now(), turn
        if not last:
            tree = copy.deepcopy(tree)
            change(tree)
            tree["always.txt"] = b"here"
    assert source.there() == source.there_now()


def test_too_many_branches_say_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(listed, "MOST_BRANCHES", 2)
    assert area("r/", ["r/b/", "r/a/", "r/b/"]) == [
        {"kinds": ["file", "folder"], "by": "listing", "of": "r/", "except": ["r/a/", "r/b/"]}
    ]
    assert area("r/", ["r/a/", "r/b/", "r/c/"]) == [] and area("r/", ["r/"]) == []


# --- FTP ---------------------------------------------------------------------------------


@pytest.mark.parametrize("mlsd", [True, False])
def test_ftp_a_folder_that_cannot_be_read(ftp: Ftp, mlsd: bool) -> None:
    ftp.config.mlsd = mlsd
    ftp.run()
    ftp.config.closed, ftp.config.silent = {"/pub/docs"}, {"/pub/big"}
    result = ftp.run()
    assert result.exit_code == 3 and ftp.events() == {} and ftp.unread == {"docs/", "big/"}
    assert ftp.lines == {"docs/": "present"}
    ftp.config.closed, ftp.config.silent = set(), set()
    ftp.set({"readme.txt": b"read me", "docs": {"a.txt": b"one"}})
    ftp.run()
    assert ftp.events() == {
        "gone": {"docs/b.pdf", "docs/old/", "docs/old/c.txt", "big/", "big/film.mp4"}
    }


@pytest.mark.parametrize(
    "line", ["?????????? ? ? ? ? ? a.txt", "-rw-r--r-- 1 ftp ftp 3 May  1 10:00 /pub/docs/a.txt"]
)
def test_ftp_a_line_that_is_not_understood(ftp: Ftp, line: str) -> None:
    """Such a line may be the file that is missing."""
    ftp.config.mlsd = False
    ftp.run()
    tree = make_tree()
    del tree["docs"]["a.txt"], tree["readme.txt"]
    ftp.set(tree)
    ftp.config.odd = {"/pub/docs": line}
    ftp.run()
    assert ftp.unread == {"docs/"} and ftp.events() == {"gone": {"readme.txt"}}


def test_ftp_a_folder_that_became_a_link(ftp: Ftp) -> None:
    """A link is not followed, so what is behind it was not looked at."""
    ftp.run()
    tree = make_tree()
    ftp.config.tree["else"] = tree["docs"]
    tree["docs"] = Link("/else")
    ftp.names["file", ftp.native_id("docs")] = "docs"
    ftp.tree, ftp.config.tree["pub"] = tree, tree
    ftp.run()
    assert ftp.events() == {"new": {"docs"}} and ftp.unread == {"docs/"}
    assert ftp.there() == EVERYTHING | {"docs"}


def test_ftp_an_emptied_folder(ftp: Ftp) -> None:
    """MLSD names the folder itself, so its list is one also when nothing is in it."""
    ftp.run()
    tree = make_tree()
    tree["big"].clear()
    ftp.set(tree)
    ftp.run()
    assert ftp.events() == {"gone": {"big/film.mp4"}} and ftp.unread == set()


def test_a_link_to_a_file_lists_nothing(ftp: Ftp) -> None:
    ftp.url += "readme.txt"
    result = ftp.run()
    assert result.exit_code == 0 and ftp.areas == [] and ftp.lines == {}


# --- S3 ----------------------------------------------------------------------------------


def test_s3_a_folder_goes_with_its_last_key(s3: S3) -> None:
    """The first table of ADR-0049: the folder of a file over the limit has no entity."""
    s3.run()
    s3.set({"readme.txt": b"read me", "big": {"film.mp4": BIG}})
    s3.run(max_file_bytes=1000)
    assert s3.lines == {"big/film.mp4": "present", "big/": "present"}
    assert s3.events() == {
        "gone": {"docs/", "docs/a.txt", "docs/b.pdf", "docs/old/", "docs/old/c.txt"}
    }


def test_s3_cold_storage_and_markers(s3: S3) -> None:
    s3.run()
    bucket = s3.config.buckets["public"]
    bucket["big/film.mp4"].storage_class = "GLACIER"
    bucket["docs/old/"] = type(bucket["readme.txt"])(b"")
    del bucket["docs/old/c.txt"]  # its folder has a key of its own
    s3.run()
    assert s3.lines == {path: "present" for path in ("big/film.mp4", "big/", "docs/old/")}
    assert s3.events() == {"gone": {"docs/old/c.txt"}}


def test_s3_a_list_without_an_end(s3: S3) -> None:
    s3.options = {"page_size": 2}
    s3.run()
    assert len(s3.areas) == 1
    s3.config.stuck = True
    s3.run()
    assert s3.areas == [] and s3.events() == {} and s3.there() == EVERYTHING


def test_s3_only_what_is_below_the_prefix(s3: S3) -> None:
    s3.run()
    s3.set({"docs": {"a.txt": b"one"}})
    everything, s3.url = s3.url, f"{s3.url}docs/"
    s3.run()
    s3.url = everything
    assert s3.events() == {"gone": {"docs/b.pdf", "docs/old/", "docs/old/c.txt"}}
    assert {"readme.txt", "big/", "big/film.mp4"} <= s3.there()  # nobody looked for them


# --- Nextcloud ---------------------------------------------------------------------------


def test_nextcloud_lists_that_are_not_whole(nextcloud: Nextcloud) -> None:
    nextcloud.run()
    tree = make_tree()
    del tree["docs"]["a.txt"], tree["readme.txt"]
    nextcloud.set(tree)
    nextcloud.share.odd, nextcloud.share.silent = {"/docs/b.pdf"}, {"/big"}
    nextcloud.run()
    assert nextcloud.unread == {"docs/", "big/"}
    assert nextcloud.events() == {"gone": {"readme.txt"}}


# --- Yandex Disk -------------------------------------------------------------------------


@pytest.mark.parametrize("change", ["fewer", "swapped"])
def test_yandex_a_folder_that_changes_while_it_is_listed(
    yandex: Yandex, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The pages of a list are counted from its start: when an item of the first page goes, the
    first one of the second page is on none of them."""
    monkeypatch.setattr(yd_api, "PAGE_SIZE", 2)
    names = ("a.txt", "b.txt", "c.txt", "d.txt")
    yandex.set({"list": {name: name.encode() for name in names}, "x.txt": b"x"})
    yandex.run()
    assert yandex.unread == set()

    original = yd_api.PublicApi.resource

    async def resource(self: Any, link: str, path: str | None = None, **page: Any) -> Any:
        answer = await original(self, link, path, **page)
        if path == "/list" and not page.get("offset"):
            yandex.tree["list"].pop("a.txt", None)
            if change == "swapped":  # as many as before
                yandex.tree["list"]["e.txt"] = b"e"
                yandex.resource.revision += 1
        return answer

    monkeypatch.setattr(yd_api.PublicApi, "resource", resource)
    yandex.run()
    assert yandex.unread == {"list/"} and "gone" not in yandex.events()
    monkeypatch.undo()


def test_yandex_a_list_that_is_shorter_than_its_count(yandex: Yandex) -> None:
    yandex.run()
    tree = make_tree()
    del tree["docs"]["a.txt"], tree["readme.txt"]
    yandex.set(tree)
    yandex.resource.hidden = {"/docs": 1}
    yandex.run()
    assert yandex.unread == {"docs/"} and yandex.events() == {"gone": {"readme.txt"}}


def test_yandex_a_folder_that_is_not_listed(yandex: Yandex) -> None:
    yandex.run()
    yandex.resource.broken_lists = {"/docs"}
    result = yandex.run()
    assert result.exit_code == 3 and yandex.unread == {"docs/"} and yandex.events() == {}


# --- Google Drive ------------------------------------------------------------------------


@pytest.fixture
def with_key(gdrive: Drive, monkeypatch: pytest.MonkeyPatch) -> Drive:
    gdrive.use_key(monkeypatch)
    return gdrive


def test_gdrive_a_long_web_list_may_be_cut(gdrive: Drive, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gd_storage, "WEB_LISTING_WHOLE", 3)
    gdrive.run()
    tree = make_tree()
    del tree["readme.txt"], tree["docs"]["old"]
    tree["docs"].update({"d.txt": b"4", "e.txt": b"5"})
    gdrive.set(tree)
    gdrive.run()
    assert gdrive.unread == {"docs/"}
    assert gdrive.events() == {"new": {"docs/d.txt", "docs/e.txt"}, "gone": {"readme.txt"}}


def test_gdrive_a_list_of_the_api_is_whole(
    with_key: Drive, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gd_storage, "WEB_LISTING_WHOLE", 1)
    with_key.run()
    tree = make_tree()
    del tree["docs"]["old"]
    with_key.set(tree)
    with_key.run()
    assert with_key.events() == {"gone": {"docs/old/", "docs/old/c.txt"}}


def test_gdrive_a_search_that_was_not_finished(with_key: Drive) -> None:
    with_key.run()
    tree = make_tree()
    del tree["docs"]["a.txt"], tree["readme.txt"]
    with_key.set(tree)
    with_key.config.root.children[0].cut = True
    with_key.run()
    assert with_key.unread == {"docs/"} and with_key.events() == {"gone": {"readme.txt"}}


def test_gdrive_an_empty_list_proves_nothing(gdrive: Drive) -> None:
    gdrive.run()
    tree = make_tree()
    tree["big"].clear()
    gdrive.set(tree)
    gdrive.run()
    assert gdrive.unread == {"big/"} and gdrive.events() == {}


def test_gdrive_the_formats_of_a_document_are_no_files_of_the_folder(gdrive: Drive) -> None:
    document = Node("1" + "d" * 32, "Plan", "document")
    gdrive.set({"docs": {"plan": document, "a.txt": b"one"}})
    gdrive.run(export_formats={"document": ["docx", "pdf", "txt"]})
    exports = {f"{document.id}#export={fmt}" for fmt in ("pdf", "txt")}
    assert exports <= gdrive.there()
    gdrive.run(export_formats={"document": ["docx"]})
    assert gdrive.events() == {}
    gdrive.set({"docs": {"a.txt": b"one"}})
    gdrive.run()
    assert gdrive.events() == {"gone": {document.id, *exports}}


@pytest.mark.parametrize("first", [True, False])
def test_gdrive_both_sides_of_a_shortcut(with_key: Drive, first: bool) -> None:
    """The project decides which of the two is saved, so the other one is not gone."""
    inside = Node("1" + "e" * 32, "inside.txt", body=b"in")
    target = Node("1" + "f" * 32, "Elsewhere", "folder", children=[inside])
    shortcuts = {
        f"link{n}": Node("1" + str(n) * 32, f"link{n}", "shortcut", target=target.id)
        for n in (1, 2)  # the second one leads to an item that is known already
    }
    with_key.config.extra = [target]
    with_key.set({"a.txt": b"one", **shortcuts})
    with_key.run(follow_shortcuts=first)
    before = with_key.there()
    with_key.run(follow_shortcuts=not first)
    assert set(with_key.events()) <= {"new"} and before <= with_key.there()
    with_key.set({"a.txt": b"one"})
    with_key.run()
    assert with_key.there() == {"", "a.txt"}


def test_gdrive_a_shortcut_to_a_folder_that_is_listed_too(with_key: Drive) -> None:
    """The folder has a list of its own, and the shortcut does not cast doubt on it."""
    link = Node("1" + "3" * 32, "link", "shortcut", target=with_key.native_id("docs/"))
    with_key.set({**make_tree(), "link": link})
    with_key.run(follow_shortcuts=False)
    tree = {**make_tree(), "link": link}
    del tree["docs"]["a.txt"]
    with_key.set(tree)
    with_key.run(follow_shortcuts=False)
    assert with_key.unread == set() and with_key.events() == {"gone": {"docs/a.txt"}}
