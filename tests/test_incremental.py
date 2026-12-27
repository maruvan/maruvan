"""Incremental captures of the strategies that list folders (FR-VER-02, FR-VER-08, AC-25,
ADR-0049): a chain of them says and shows the same as full captures made at the same moments,
and does not ask for the same content twice."""

from __future__ import annotations

import copy
import json
import random
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import ANY

import pytest
from typer.testing import CliRunner

from folders_fixture import SOURCES, Drive, Source, Tree, paths_of
from gdrive_server import Node
from maruvan_cli.app import app
from maruvan_core.catalog import Catalog, list_jobs
from maruvan_core.chain import HELD, chain_of, whole_entities
from maruvan_core.checked import CHECKED, read_checked
from maruvan_core.compare import compare_captures
from maruvan_core.errors import ConflictError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.export import export_capture, export_warnings, has_entities, iter_entities
from maruvan_core.files import Files
from maruvan_core.integrity import check_now
from maruvan_core.recorded import Contents, place_of
from maruvan_core.registry import discover_strategies
from maruvan_core.search import entity_twin, reindex, search
from maruvan_core.storage import Storage
from maruvan_core.timeline import object_history, project_state
from maruvan_core.trash import CaptureNeeded, trash_capture, trash_captures
from maruvan_core.verify import verify_capture
from maruvan_core.view import LiveView


def make_tree() -> Tree:
    return {
        "readme.txt": b"read me",
        "docs": {"a.txt": b"one", "b.pdf": b"two", "old": {"c.txt": b"three"}},
        "big": {"film.mp4": b"x" * 5000},
    }


FILES = {path for path, content in paths_of(make_tree()).items() if content is not None}


@pytest.fixture(params=SOURCES)
def source(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:
    yield from start(request.param, tmp_path, monkeypatch)


def start(name: str, directory: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A source whose captures are incremental where they can be."""
    made = SOURCES[name](directory)
    with made.serve(monkeypatch):
        if isinstance(made, Drive):
            made.use_key(monkeypatch)
        made.mode = "incremental"
        made.set(make_tree())
        yield made


def named(name: str) -> Any:
    @pytest.fixture(name=name)
    def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
        yield from start(name, tmp_path, monkeypatch)

    return fixture


ftp, s3, nextcloud, yandex, gdrive = (named(name) for name in SOURCES)


def saved(source: Source) -> set[str]:
    """The files that the last capture downloaded."""
    return {
        source.names[entity["kind"], entity["native_id"]]
        for entity in iter_entities(source.capture_dir)
        if entity["kind"] == "file" and entity.get("file")
    }


def same(source: Source) -> dict[str, str]:
    """What the last capture found to be the same, and the captures that have it."""
    path = source.capture_dir / "data" / CHECKED
    return {
        source.names[line.kind, line.native_id]: line.capture
        for line in (read_checked(path) if path.exists() else ())
        if line.capture is not None
    }


def whole(capture: Path) -> dict[tuple[str, str], Any]:
    """What a capture shows, with the bytes of every file."""
    entities = list(whole_entities(capture))
    names = {entity["id"]: entity["native_id"] for entity in entities}
    assert len(names) == len(entities)
    found = {}
    with Contents() as contents:
        for entity in entities:
            held = entity.get(HELD) or {"folder": capture}
            content, place = None, place_of(entity)
            if place is not None and held["folder"] is not None:
                root = Path(held["folder"]).resolve()
                with contents.open(root, place) as stream:
                    content = stream.read()
            fields = ("title", "url", "created_at", "edited_at", "content_hash")
            about = [entity.get(name) for name in fields] if entity["kind"] == "file" else []
            parent = names[entity["parent_id"]] if entity.get("parent_id") else None
            found[entity["kind"], entity["native_id"]] = (*about, parent, content)
    return found


def plain(document: Any) -> Any:
    """A document of the commands without what is different in every storage: ids and times."""
    if isinstance(document, dict):
        left = {"capture_id", "entity_id", "path", "project", "at", "from", "to", "next_cursor"}
        return {
            name: plain(value)
            for name, value in document.items()
            if name not in left and not name.endswith("_at")
        }
    return [plain(one) for one in document] if isinstance(document, list) else document


def later_tree() -> Tree:
    """Of the files of :func:`make_tree` one is new, one is changed and one is gone."""
    tree = make_tree()
    tree["new.txt"], tree["readme.txt"] = b"new", b"read it"
    del tree["docs"]["a.txt"]
    return tree


KEPT = {"docs/b.pdf", "docs/old/c.txt", "big/film.mp4"}


def two(source: Source) -> tuple[Path, Path]:
    """A full capture, and an incremental one after a change of the source."""
    assert source.run().exit_code == 0
    first = source.capture_dir
    source.set(later_tree())
    assert source.run().exit_code == 0
    assert source.manifest["mode"] == "incremental"
    return first, source.capture_dir


def warnings(source: Source) -> list[str]:
    """Collects the warnings of the runs that follow."""
    found: list[str] = []

    def keep(event: dict[str, Any]) -> None:
        if event["event"] == "warning":
            found.append(str(event.get("message")))

    source.sink = keep
    return found


def captures(project_dir: Path) -> list[Path]:
    return sorted(path for path in (project_dir / "captures").iterdir() if path.is_dir())


# --- AC-25 -------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(4))
def test_ac_25_a_chain_is_the_same_as_full_captures(source: Source, seed: int) -> None:
    chance = random.Random(seed)
    names = [f"{n}.{kind}" for n in range(3) for kind in ("txt", "mp4")]

    def change(tree: Tree) -> None:
        for name in list(tree):
            if isinstance(tree[name], dict):
                change(tree[name])
            elif chance.random() < 0.3:
                tree[name] = bytes(reversed(tree[name])) + b"!"  # as long as its next version
            if chance.random() < 0.2:
                del tree[name]
        if chance.random() < 0.5:
            tree[chance.choice(names)] = b"changed" * chance.choice([1, 40])
        if chance.random() < 0.3:
            tree.setdefault(f"f{chance.randrange(2)}", {"0.txt": b"new"})

    chain, full = source.storage, source.storage.parent / "full"
    tree = {"always.txt": b"here", **make_tree()}
    have: dict[str, tuple[Any, Any]] = {}
    for turn in range(4):
        source.set(tree)
        results = {}
        for storage, mode in ((full, "full"), (chain, "incremental")):
            source.storage, source.mode = storage, mode  # type: ignore[assignment]
            results[storage] = source.run()
            assert results[storage].exit_code == 0, results[storage].message
            if storage == full:
                shown, events = whole(source.capture_dir), source.events()
        assert source.manifest["mode"] == ("incremental" if turn else "full")
        assert whole(source.capture_dir) == shown and source.events() == events
        assert results[chain].changes == results[full].changes

        # only what is new was asked for, and each line names the capture that has the content
        now = {
            path: (content, source.dates[path])
            for path, content in paths_of(tree).items()
            if content is not None
        }
        by_content = source.strategy in ("storage.s3.public", "cloud.yandex_disk.public")
        by_content |= source.strategy == "cloud.gdrive.public"
        key = 1 if by_content else 2
        fresh = {path for path in now if have.get(path, (None, None))[:key] != now[path][:key]}
        assert saved(source) == fresh and set(same(source)) == set(now) - fresh
        have |= now
        tree = copy.deepcopy(tree)
        change(tree)
        tree["always.txt"] = b"here"

    # the state at the time of every capture, what differs and the life of every object
    states: list[Any] = []
    projects = [
        (Storage(one), one / source.project_dir.relative_to(chain)) for one in (full, chain)
    ]
    [ours, theirs] = [captures(folder) for _, folder in projects]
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
    for kind, native_id in source.names:
        lives = [
            object_history(*project, native_id, kind=kind)
            for project in projects
            if (kind, native_id) in {(one["kind"], one["native_id"]) for one in states[0]["items"]}
        ]
        assert not lives or plain(lives[0]) == plain(lives[1])


# --- what a chain shows (FR-VER-08) ------------------------------------------------------


def tree_of(files: Files, folder: str = "") -> dict[str, dict[str, Any]]:
    """Every file and folder of the file manager by its path."""
    found: dict[str, dict[str, Any]] = {}
    page = files.page(folder=folder, limit=100)
    assert page is not None
    for entry in page["entries"]:
        path = "/".join([*(one["name"] for one in entry["path"]), entry["name"]])
        found[path] = entry
        if entry["type"] == "folder":
            found |= {f"{path}/{name}": one for name, one in tree_of(files, entry["id"]).items()}
    return found


def shown(files: Files) -> dict[str, tuple[Any, ...]]:
    names = ("type", "mime", "size", "date", "folders", "files", "state", "picture")
    return {path: tuple(entry[one] for one in names) for path, entry in tree_of(files).items()}


def test_fr_ver_08_the_files_of_a_chain_open(source: Source) -> None:
    first, second = two(source)
    source.mode, source.storage = "full", source.storage.parent / "full"
    assert source.run().exit_code == 0
    [chain, full] = [Files(path, Storage(path.parents[5])) for path in (second, source.capture_dir)]
    try:
        assert shown(chain) == shown(full)
        about = chain.about()
        assert about["unchanged"] == len(KEPT) and about["away"] == []
        assert {**about, "start": 0, "unchanged": 0} == {**full.about(), "start": 0}
        holder = source_id(first)
        for path, entry in tree_of(chain).items():
            kept = any(path.endswith(one) for one in KEPT)
            assert entry["held_by"] == (holder if kept else None)
            if entry["type"] == "folder":
                continue
            item = chain.item(entry["id"])
            assert item is not None and HELD not in item["entity"]
            opened = chain.file(entry["id"])
            assert opened is not None
    finally:
        chain.close()
        full.close()


def source_id(capture: Path) -> str:
    return str(json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))["capture_id"])


def test_fr_ver_08_a_chain_opens_without_its_parent(s3: Source, tmp_path: Path) -> None:
    """The capture that has the content is named, and everything else opens."""
    first, second = two(s3)
    holder = source_id(first)
    before = whole(second)
    first.rename(tmp_path / first.name)  # as when only the last capture was imported
    assert chain_of(second).missing == holder
    files = Files(second, Storage(s3.storage))
    try:
        about = files.about()
        assert about["away"] == [{"capture_id": holder, "files": len(KEPT)}]
        states = {
            path: (entry["state"], entry["held_by"])
            for path, entry in tree_of(files).items()
            if entry["type"] != "folder"
        }
        top = next(iter(states)).partition("/")[0]
        assert states == {
            f"{top}/{path}": ("away", holder) if path in KEPT else ("saved", None)
            for path in {*KEPT, "new.txt", "readme.txt"}
        }
        sizes = {path: entry["size"] for path, entry in tree_of(files).items()}
        assert sizes[f"{top}/big/film.mp4"] == 5000  # the list said it
        away = next(one for one in tree_of(files).values() if one["state"] == "away")
        assert files.file(away["id"]) is None
    finally:
        files.close()
    after = whole(second)
    assert after.keys() == before.keys()
    lost = {source_name(s3, key) for key in after if after[key] != before[key]}
    assert lost == KEPT
    assert verify_capture(second).valid  # the package itself is whole

    view = LiveView(second, tmp_path)
    try:
        page = view.page("files-1.html")
        assert page is not None and holder in page
    finally:
        view.close()
    warned = export_warnings(second, "bagit")
    assert any(holder in one and "not here" in one for one in warned)

    # the next one cannot go on from it
    told = warnings(s3)
    assert s3.run().exit_code == 0
    assert s3.manifest["mode"] == "full" and s3.manifest["parent_capture_id"] is None
    assert [one for one in told if holder in one]
    assert saved(s3) == {*KEPT, "new.txt", "readme.txt"}


def source_name(source: Source, key: tuple[str, str]) -> str:
    return source.names[key]


def test_fr_ver_08_the_html_view_takes_the_files_from_the_chain(
    nextcloud: Source, tmp_path: Path
) -> None:
    first, second = two(nextcloud)
    folder = tmp_path / "view"
    export_capture(second, "html", folder)
    copied = {path.read_bytes() for path in folder.rglob("*") if path.is_file()}
    kept = {content for path, content in paths_of(later_tree()).items() if content is not None}
    assert kept <= copied
    assert (folder / source_id(first)).is_dir()
    index = (folder / "index.html").read_text(encoding="utf-8")
    assert "incremental" in index
    assert not [one for one in export_warnings(second, "html") if "incremental" in one]
    [warning] = [one for one in export_warnings(second, "bagit") if "incremental" in one]
    assert source_id(first) in warning and not export_warnings(first, "bagit")


# --- the trash (FR-VER-08) ----------------------------------------------------------------


def test_ac_25_a_capture_that_others_need_is_not_deleted(ftp: Source) -> None:
    first, second = two(ftp)
    ftp.set(make_tree())
    ftp.run()
    third, storage = ftp.capture_dir, Storage(ftp.storage)
    with pytest.raises(CaptureNeeded) as refused:
        trash_capture(storage, first)
    assert refused.value.dependents == [third, second]
    assert isinstance(refused.value, ConflictError)
    assert source_id(second) in str(refused.value) and source_id(third) in str(refused.value)
    with pytest.raises(CaptureNeeded):
        trash_captures(storage, [first, third])  # one of them is not named
    assert all(path.is_dir() for path in (first, second, third))

    ids = {path: source_id(path) for path in (first, second, third)}
    assert [item.capture_id for item in trash_captures(storage, [third])] == [ids[third]]
    gone = trash_captures(storage, [first], with_dependents=True)
    assert [item.capture_id for item in gone] == [ids[second], ids[first]]
    assert not list(first.parent.iterdir())


def test_ac_25_captures_delete_says_what_depends(ftp: Source) -> None:
    first, second = two(ftp)

    def delete(*args: str) -> Any:
        return CliRunner().invoke(
            app, ["captures", "delete", *args, "--storage", str(ftp.storage), "--json"]
        )

    result = delete(source_id(first))
    assert result.exit_code == ExitCode.CONFLICT
    assert source_id(second) in result.output and first.is_dir()
    result = delete(source_id(first), source_id(second))  # both are named, in any order
    assert result.exit_code == 0, result.output
    assert not first.exists() and not second.exists()


def test_captures_delete_takes_the_dependents(ftp: Source) -> None:
    first, second = two(ftp)
    args = ["captures", "delete", str(first), "--with-dependents", "--storage", str(ftp.storage)]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert not first.exists() and not second.exists()


# --- runs that do not go smoothly ---------------------------------------------------------


@pytest.fixture(params=["ftp", "s3", "nextcloud", "gdrive"])
def resumable(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:
    yield from start(request.param, tmp_path, monkeypatch)


def stop_after(source: Source, count: int) -> None:
    """The next run ends as by Ctrl+C after so many files."""
    left = [count]

    def stop(event: dict[str, Any]) -> None:
        if event["event"] == "progress" and event.get("done"):
            left[0] -= 1
            if left[0] <= 0:
                raise KeyboardInterrupt

    source.sink = stop
    with pytest.raises(KeyboardInterrupt):
        source.run()
    source.sink = None


def test_an_interrupted_incremental_capture_goes_on(resumable: Source) -> None:
    source = resumable
    source.run()
    first = source_id(source.capture_dir)
    tree = later_tree()
    tree |= {f"more{number}.txt": b"more" * number for number in range(1, 6)}
    source.set(tree)
    stop_after(source, 2)
    [partial] = [one for one in captures(source.project_dir) if one.name.endswith(".partial")]
    with pytest.raises(CaptureNeeded) as refused:  # it goes on from the first
        trash_capture(Storage(source.storage), captures(source.project_dir)[0])
    assert refused.value.dependents == [partial]
    source.mode = None  # it goes on as it was begun
    assert source.run().exit_code == 0
    assert source.capture_dir.name == partial.name.removesuffix(".partial")
    assert source.manifest["mode"] == "incremental"
    assert source.manifest["parent_capture_id"] == first
    assert same(source) == dict.fromkeys(KEPT, first)
    files = {path for path, content in paths_of(tree).items() if content is not None}
    assert saved(source) == files - KEPT


def test_an_interrupted_capture_without_its_parent_starts_again(s3: Source, tmp_path: Path) -> None:
    s3.run()
    first = s3.capture_dir
    s3.set(later_tree())
    stop_after(s3, 1)
    first.rename(tmp_path / first.name)
    told = warnings(s3)
    assert s3.run().exit_code == 0
    assert s3.manifest["mode"] == "full" and not same(s3)
    assert [one for one in told if ".abandoned" in one and source_id(tmp_path / first.name) in one]


def test_a_full_run_does_not_go_on_with_an_incremental_capture(s3: Source) -> None:
    s3.run()
    s3.set(later_tree())
    stop_after(s3, 1)
    s3.mode = "full"
    assert s3.run().exit_code == 0
    assert s3.manifest["mode"] == "full" and not same(s3)
    assert saved(s3) == {*KEPT, "new.txt", "readme.txt"}


def test_a_damaged_capture_is_not_gone_on_from(ftp: Source) -> None:
    first, _ = two(ftp)
    storage = Storage(ftp.storage)
    [content] = [path for path in first.rglob("film.mp4*") if path.is_file()]
    content.chmod(0o644)
    content.write_bytes(b"y" * 5000)
    check_now(storage.root, [first])
    told = warnings(ftp)
    assert ftp.run().exit_code == 0
    assert ftp.manifest["mode"] == "full" and not same(ftp)
    assert [one for one in told if source_id(first) in one and "damaged" in one]


def test_a_file_that_is_gone_from_its_capture_is_saved_again(ftp: Source) -> None:
    ftp.run()
    [content] = [path for path in ftp.capture_dir.rglob("film.mp4*") if path.is_file()]
    content.parent.chmod(0o755)
    content.unlink()
    assert ftp.run().exit_code == 0
    assert saved(ftp) == {"big/film.mp4"} and ftp.manifest["mode"] == "incremental"


def test_what_did_not_change_is_not_asked_for(source: Source) -> None:
    """Not even a file that the source does not give any more. A changed one is an error."""
    source.run()
    first = source_id(source.capture_dir)
    source.denied = {"big/film.mp4", "readme.txt"}
    source.set(later_tree())
    source.run()
    assert same(source) == dict.fromkeys(KEPT, first)
    assert saved(source) == {"new.txt"} and "readme.txt" not in same(source)
    # the version of before the change is no reason to skip it when it can be read again
    source.denied = set()
    source.show()
    source.run()
    assert saved(source) == {"readme.txt"} and set(same(source)) == {*KEPT, "new.txt"}
    assert source.manifest["stats"]["unchanged"] == {"file": len(KEPT) + 1}


def test_ftp_servers_with_only_list(ftp: Any) -> None:
    ftp.config.mlsd = False
    first, _ = two(ftp)
    assert same(ftp) == dict.fromkeys(KEPT, source_id(first))
    assert saved(ftp) == {"new.txt", "readme.txt"}


def test_a_strategy_without_the_capability_saves_everything(
    ftp: Source, monkeypatch: pytest.MonkeyPatch
) -> None:
    ftp.run()
    cls = next(one.strategy for one in discover_strategies() if one.strategy.id == ftp.strategy)
    monkeypatch.setattr(cls, "capabilities", cls.capabilities - {"incremental"})
    told = warnings(ftp)
    assert ftp.run().exit_code == 0
    assert ftp.manifest["mode"] == "full" and saved(ftp) == FILES
    assert [one for one in told if "saves everything in every capture" in one]


# --- Google Drive -------------------------------------------------------------------------


def document(modified: str) -> Node:
    return Node("1doc" + "d" * 29, "Report", "document", modified=modified)


def test_google_documents_are_exported_again_when_they_change(gdrive: Any) -> None:
    kept, changed = document("2024-05-01T10:00:00.000Z"), document("2024-06-01T10:00:00.000Z")

    def turn(node: Node, **options: Any) -> dict[str, str]:
        gdrive.set({"a.txt": b"one", "Report": node})
        gdrive.run(**options)
        path = gdrive.capture_dir / "data" / CHECKED
        return {
            line.native_id: line.capture
            for line in (read_checked(path) if path.exists() else ())
            if line.capture is not None and line.native_id.startswith("1doc")
        }

    def exported() -> int:
        return sum(
            entity["kind"] == "file" and entity["native_id"].startswith("1doc")
            for entity in iter_entities(gdrive.capture_dir)
        )

    assert not turn(kept) and exported() == 2  # DOCX and PDF
    first = gdrive.capture_id
    lines = turn(kept)
    assert exported() == 0 and set(lines.values()) == {first} and len(lines) == 2
    assert {key[1] for key in whole(gdrive.capture_dir) if key[1].startswith("1doc")} == set(lines)
    assert not turn(changed) and exported() == 2
    # other formats are other content of the same document
    assert not turn(changed, export_formats={"document": ["odt"]}) and exported() == 1


def test_the_web_pages_of_drive_prove_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They give no dates and no checksums, so every file is downloaded and compared."""
    source: Any = Drive(tmp_path)
    with source.serve(monkeypatch):
        source.mode = "incremental"
        source.set(make_tree())
        source.run()
        source.run()
        assert saved(source) == FILES and not same(source)
        assert source.events() == {}


# --- captures of one file -----------------------------------------------------------------


@pytest.mark.parametrize("name", ["nextcloud", "yandex", "gdrive"])
def test_a_link_to_one_file(name: str, request: pytest.FixtureRequest) -> None:
    source: Any = request.getfixturevalue(name)
    if name == "nextcloud":
        source.share.root = b"alone"
        source.share.name = "alone.txt"
    elif name == "yandex":
        source.resource.root = b"alone"
    else:
        source.config.root = Node("1one" + "e" * 29, "alone.txt", body=b"alone")
        source.config.index()
        source.url = f"https://drive.google.com/file/d/{source.config.root.id}/view"

    def count() -> tuple[int, int]:
        path = source.capture_dir / "data" / CHECKED
        lines = [one for one in read_checked(path) if one.capture] if path.exists() else []
        found = iter_entities(source.capture_dir) if has_entities(source.capture_dir) else ()
        return sum(one["kind"] == "file" for one in found), len(lines)

    source.run()
    assert count() == (1, 0)
    first = whole(source.capture_dir)
    changes = source.run().changes
    assert changes is not None and not any(changes.values())
    assert count() == (0, 1)
    second = whole(source.capture_dir)
    assert [one[-1] for one in second.values()] == [b"alone"] == [one[-1] for one in first.values()]
    with closing(Files(source.capture_dir, Storage(source.storage))) as files:
        assert (files.about()["files"], files.about()["unchanged"]) == (1, 1)


# --- everything around it -----------------------------------------------------------------


def test_search_finds_what_a_capture_shows(s3: Source, tmp_path: Path) -> None:
    first, second = two(s3)
    storage = Storage(s3.storage)
    assert not reindex(storage)["search"]["errors"]
    [found] = search(storage, "film")["results"]
    assert found["capture_id"] == source_id(first)  # which has it
    held = next(e["id"] for e in whole_entities(second) if e.get("title") == "film.mp4")
    assert entity_twin(storage, second, held) == (held, ANY)
    assert entity_twin(storage, first, held) == (held, ANY)
    with closing(Files(second, storage)) as files:
        page = files.page(query="film")
        assert page is not None and [one["id"] for one in page["entries"]] == [held]


def test_fr_ver_08_an_import_says_what_it_needs(s3: Source, tmp_path: Path) -> None:
    first, second = two(s3)
    bags = tmp_path / "bags"
    bags.mkdir()
    for capture in (first, second):
        export_capture(capture, "bagit", bags / f"{capture.name}.zip")

    def bring(storage: str, *names: Path) -> list[Any]:
        paths = [str(bags / f"{name.name}.zip") for name in names]
        args = ["import", *paths, "--storage", str(tmp_path / storage), "--json"]
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0, result.output
        return [item["warnings"] for item in json.loads(result.stdout)["packages"]]

    assert bring("both", second, first) == [[], []]
    [[warning]] = bring("one", second)
    assert source_id(first) in warning and "not here" in warning
    assert bring("one", first) == [[]]  # and now it is whole
    here = next((tmp_path / "one").glob(f"collections/*/projects/*/captures/{second.name}"))
    assert whole(here) == whole(second)


def test_a_broken_chain_still_says_what_it_needs(ftp: Source, tmp_path: Path) -> None:
    """The capture between two others is not here, and the last one has lines about the first."""
    first, second = two(ftp)
    ftp.run()
    third = ftp.capture_dir
    second.rename(tmp_path / second.name)
    with pytest.raises(CaptureNeeded) as refused:
        trash_capture(Storage(ftp.storage), first)
    assert refused.value.dependents == [third]
    lost = {source_name(ftp, key) for key, one in whole(third).items() if key[0] == "file"
            and one[-1] is None}  # fmt: skip
    assert lost == {"new.txt", "readme.txt"}


def test_an_open_viewer_notices_the_captures_it_needs(ftp: Source, tmp_path: Path) -> None:
    first, second = two(ftp)
    with closing(Files(second, Storage(ftp.storage))) as files:
        assert files.is_current()
        first.rename(tmp_path / first.name)
        assert not files.is_current()
    with closing(Files(second, Storage(ftp.storage))) as files:
        assert files.is_current() and files.about()["away"]
        (tmp_path / first.name).rename(first)
        assert not files.is_current()


def test_fr_ver_02_the_commands_know_the_mode(ftp: Source) -> None:
    ftp.mode = "full"
    ftp.run()
    first = ftp.capture_id
    ftp.set(later_tree())

    def cli(*args: str) -> Any:
        result = CliRunner().invoke(app, [*args, "--storage", str(ftp.storage)])
        assert result.exit_code == 0, result.output
        return result

    plan = json.loads(cli("run", str(ftp.file), "--incremental", "--dry-run", "--json").stdout)
    assert plan["plan"]["mode"] == "incremental" and plan["plan"]["parent_capture_id"] == first
    result = cli("run", str(ftp.file), "--incremental")
    assert "3 unchanged" in result.stderr
    capture = result.stdout.split("saved: ")[1].strip()
    shown = json.loads(cli("captures", "show", capture, "--json").stdout)
    assert (shown["mode"], shown["parent_capture_id"]) == ("incremental", first)
    assert shown["stats"]["unchanged"] == {"file": 3}
    listed = json.loads(cli("captures", "list", "folders", "--json").stdout)
    assert {one["capture_id"]: one["mode"] for one in listed} == {
        first: "full",
        shown["capture_id"]: "incremental",
    }
    again = json.loads(cli("run", str(ftp.file), "--full", "--json").stdout)
    assert again["manifest"]["mode"] == "full"


def test_a_queued_capture_keeps_its_mode(ftp: Source) -> None:
    ftp.run()
    first = ftp.capture_id
    args = ["--storage", str(ftp.storage)]
    result = CliRunner().invoke(app, ["run", str(ftp.file), "--incremental", "--queue", *args])
    assert result.exit_code == 0, result.output
    with Catalog.open(ftp.storage) as catalog:
        [job] = list_jobs(catalog, states=("queued",))
        assert job["options"]["mode"] == "incremental"
    result = CliRunner().invoke(app, ["worker", "--exit-when-idle", *args])
    assert result.exit_code == 0, result.output
    last = captures(ftp.project_dir)[-1]
    manifest = json.loads((last / "maruvan.json").read_text(encoding="utf-8"))
    assert (manifest["mode"], manifest["parent_capture_id"]) == ("incremental", first)
