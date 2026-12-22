"""Entities rebuilt from the raw files of finished captures (FR-ENT-03, FR-ENT-07, ADR-0036).

``capture_contract.py`` checks every capture of the other tests: its normalizer gives the
entities of the package again. Here is what happens when they differ.
"""

from __future__ import annotations

import csv
import gzip
import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest
from click.testing import Result
from typer.testing import CliRunner

import search_fixture
from capture_contract import ENTITIES, give_random_ids
from maruvan_cli.app import app
from maruvan_core import normalize, registry
from maruvan_core.export import iter_entities
from maruvan_core.ids import entity_id
from maruvan_core.normalize import CaptureReader, normalize_capture
from maruvan_core.plugin_api import PLUGIN_API_VERSION
from maruvan_core.rebuilt import RECORD, rebuilt_folder
from maruvan_core.registry import discover_normalizers, discover_strategies
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.search import find_entity, search
from maruvan_core.storage import Storage

PAGES = {
    "/": "<title>Home</title><p>Welcome to the archive.</p>"
    '<a href="/about">about</a><a href="/note?token=1">one</a><a href="/note?token=2">two</a>'
    '<a href="/map">map</a>',
    "/map": "<title>Map</title><p>Roads of the island.</p>",
    "/about": "<title>About</title><p>The lighthouse was built in 1897.</p>",
    "/note?token=1": "<title>First note</title><p>Storm warning.</p>",
    "/note?token=2": "<title>Second note</title><p>Calm sea.</p>",
}
LATER = {
    "file.http",
    "web.page.browser",
    "storage.ftp",
    "storage.s3.public",
    "cloud.nextcloud.public",
    "cloud.yandex_disk.public",
    "cloud.gdrive.public",
    "import.google.takeout",
    "import.mail",
}
"""Strategies without a normalizer yet: remove one from here together with writing it."""


class Site(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = PAGES.get(self.path)
        data = (body or "not found").encode()
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def capture(tmp_path: Path, base_url: str) -> Path:
    """A crawl of five pages, two of them at addresses that WARC masks alike."""
    project = tmp_path / "site.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: site\ntitle: Site\ndescription: Test.\n'
        f"target:\n  url: {base_url}/\nnetwork:\n  per_host_rps: 1000\n"
        "strategy:\n  id: web.site.http\n",
        encoding="utf-8",
    )
    result = run_project(RunRequest(path=project, storage_root=tmp_path / "storage"))
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    return result.capture_dir


@pytest.fixture
def storage(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture
def old(capture: Path) -> Path:
    """The capture as an older Maruvan would have left it: random ids, no text of the page
    ``/about``, no entity of ``/map`` and one of a page that is not there."""

    def change(entities: list[dict[str, Any]]) -> list[dict[str, Any]]:
        about = next(e for e in entities if e["title"] == "About")
        about["text"] = None
        ghost = {**about, "id": entity_id("cap", "page", "ghost"), "native_id": "ghost"}
        return [e for e in entities if e["title"] != "Map"] + [{**ghost, "title": "Ghost"}]

    give_random_ids(capture / ENTITIES)
    rewrite(capture, change)
    return capture


def rewrite(capture: Path, change: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]) -> None:
    path = capture / ENTITIES
    entities = change(list(iter_entities(capture, original=True)))
    path.chmod(0o644)
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.writelines(json.dumps(e, ensure_ascii=False) + "\n" for e in entities)


def cli(storage: Path, *args: str) -> Result:
    return CliRunner().invoke(app, [*args, "--storage", str(storage)])


def document(storage: Path, *args: str, code: int = 0) -> Any:
    result = cli(storage, *args, "--json")
    assert result.exit_code == code, result.output
    return json.loads(result.stdout)


def by_title(capture: Path, *, original: bool = False) -> dict[str, dict[str, Any]]:
    return {str(e["title"]): e for e in iter_entities(capture, original=original)}


def files(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def folder_of(capture: Path) -> Path:
    folder = rebuilt_folder(capture)
    assert folder is not None
    return folder


def found(storage: Path, query: str) -> list[str]:
    return [str(item["title"]) for item in search(Storage(storage), query)["results"]]


# --- identity -----------------------------------------------------------------------------


def test_fr_ent_03_ids_come_from_the_identity_of_an_entity() -> None:
    capture_id = "cap_01JDW8Z3K4Q9M2V7N5T6R1Y0XB"
    first = entity_id(capture_id, "post", "10")
    assert first == entity_id(capture_id, "post", "10") == "ent_" + first[4:]
    assert first != entity_id(capture_id, "page", "10")
    assert first != entity_id(capture_id, "post", "10", 1)
    assert re.fullmatch(r"ent_[0-9A-HJKMNP-TV-Z]{26}", first)


def test_fr_ent_07_the_strategies_with_a_normalizer() -> None:
    strategies = {entry.strategy.id for entry in discover_strategies()}
    assert strategies - set(discover_normalizers()) == LATER


# --- rebuilding ---------------------------------------------------------------------------


def test_fr_ent_03_a_fresh_capture_has_nothing_to_rebuild(capture: Path, storage: Path) -> None:
    answer = document(storage, "normalize", "site")
    (item,) = answer["captures"]
    assert (item["status"], item["entities"], item["normalizer"]) == ("same", 5, "web.site")
    assert (item["added"], item["removed"], item["changed"]) == (0, 0, 0)
    assert not folder_of(capture).exists()
    assert "5 entities, no changes" in cli(storage, "normalize", "site").output


def test_fr_ent_07_rebuilding_leaves_the_package_as_it_is(old: Path, storage: Path) -> None:
    package = files(old)
    ids = {title: e["id"] for title, e in by_title(old).items()}

    (item,) = document(storage, "normalize", old.name.split("-", 1)[1], "--dry-run")["captures"]
    assert item["status"] == "rebuilt"
    assert not (storage / "normalized").exists()  # nothing written

    (item,) = document(storage, "normalize", old.name.split("-", 1)[1])["captures"]
    assert item["status"] == "rebuilt"
    assert (item["entities"], item["added"], item["removed"], item["changed"]) == (5, 1, 1, 1)
    assert files(old) == package

    rebuilt = by_title(old)
    assert set(rebuilt) == {"Home", "About", "Map", "First note", "Second note"}
    assert "lighthouse" in rebuilt["About"]["text"]
    assert by_title(old, original=True)["About"]["text"] is None
    # the entities that were there keep their ids; the two notes have one masked address
    for title in ("Home", "About", "First note", "Second note"):
        assert rebuilt[title]["id"] == ids[title]
    assert rebuilt["First note"]["native_id"] == rebuilt["Second note"]["native_id"]

    record = json.loads((folder_of(old) / RECORD).read_text(encoding="utf-8"))
    assert record["normalizer"] == {"id": "web.site", "version": "1.0"}
    assert (record["strategy"], record["entities"]) == ("web.site.http", 5)
    # FR-ENT-03: the same result again
    written = files(folder_of(old))
    (item,) = document(storage, "normalize", "--all")["captures"]
    assert item["status"] == "current" and files(folder_of(old)) == written
    assert [p.name for p in (storage / "normalized").iterdir()] == [folder_of(old).name]


def test_rebuilt_entities_reach_search_exports_and_annotations(
    old: Path, storage: Path, tmp_path: Path
) -> None:
    about = by_title(old)["About"]["id"]
    assert found(storage, "lighthouse") == []
    added = document(storage, "annotations", "add", about, "Check the year.")["annotation"]

    document(storage, "normalize", "site")
    assert found(storage, "lighthouse") == ["About"]
    assert "lighthouse" in find_entity(Storage(storage), about)[1]["text"]
    listed = document(storage, "annotations", "list", about)["annotations"]
    assert [item["id"] for item in listed] == [added["id"]]
    (shown,) = document(storage, "captures", "list", "site")
    assert shown["normalized"]["entities"] == 5

    for name in ("jsonl", "csv", "html"):
        result = cli(storage, "export", "site", "--format", name, "--output", str(tmp_path / name))
        assert result.exit_code == 0, result.output
    lines = (tmp_path / "jsonl").read_text(encoding="utf-8").splitlines()
    assert any("lighthouse" in line for line in lines) and len(lines) == 5
    with (tmp_path / "csv").open(encoding="utf-8", newline="") as fh:
        assert any("lighthouse" in row["text"] for row in csv.DictReader(fh))
    pages = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "html").glob("*.html"))
    assert "lighthouse" in pages


def test_the_index_takes_the_new_text_of_an_unchanged_source(storage: Path) -> None:
    # two captures of one page: the source, and so `content_hash`, is the same in both
    page = search_fixture.entity("about", "The lighthouse.", content_hash="sha256:1")
    captures = [
        search_fixture.capture(storage, "site", [page], started=f"2026-01-0{day}T00:00:00Z")
        for day in (1, 2)
    ]
    assert len(found(storage, "lighthouse")) == 1  # one version, held by both

    class Rewriter:
        id = "rewriter"
        version = "1.0"
        handles = frozenset({"telegram.channel.preview"})

        def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
            for entity in iter_entities(capture.data.parent, original=True):
                yield {**entity, "text": "The beacon."}

    for path in captures:
        result = normalize_capture(path, {"telegram.channel.preview": Rewriter})
        assert (result.status, result.changed) == ("rebuilt", 1)
    assert found(storage, "lighthouse") == [] and len(found(storage, "beacon")) == 1


def test_rebuilt_entities_go_when_the_package_has_them(old: Path, storage: Path) -> None:
    document(storage, "normalize", "site")
    assert found(storage, "lighthouse") == ["About"]
    rebuilt = list(iter_entities(old))
    rewrite(old, lambda _: [{**e, "text": e["text"].upper()} for e in rebuilt])

    class Upper:
        id = "upper"
        version = "1.0"
        handles = frozenset({"web.site.http"})

        def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
            for entity in rebuilt:
                yield {**entity, "text": entity["text"].upper()}

    result = normalize_capture(old, {"web.site.http": Upper})
    assert result.status == "same" and not folder_of(old).exists()
    assert found(storage, "calm") == ["Second note"]  # the index follows the package again


def test_rebuilt_entities_go_with_the_capture(old: Path, storage: Path) -> None:
    capture_id = folder_of(old).name
    document(storage, "normalize", "site")
    trashed = document(storage, "captures", "delete", capture_id)["trashed"]
    assert folder_of(old).is_dir()  # it can come back
    document(storage, "trash", "restore", trashed[0]["id"])
    assert "lighthouse" in by_title(old)["About"]["text"]

    document(storage, "project", "delete", "site")
    document(storage, "trash", "empty", "--yes")
    assert not folder_of(old).exists()


# --- what cannot be rebuilt -----------------------------------------------------------------


def test_a_damaged_capture_keeps_its_entities(old: Path, storage: Path) -> None:
    document(storage, "normalize", "site")
    before = files(folder_of(old))
    warc = next((old / "data/web/archive").glob("*.warc.gz"))
    warc.chmod(0o644)
    warc.write_bytes(b"")
    (item,) = document(storage, "normalize", "site", code=1)["captures"]
    assert item["status"] == "failed" and "no saved record of http" in item["message"]
    (old / "data/web/pages/pages.jsonl").unlink()
    (item,) = document(storage, "normalize", "site", code=1)["captures"]
    assert item["status"] == "failed" and "cannot read data/web/pages" in item["message"]
    assert files(folder_of(old)) == before


def test_a_strategy_without_a_normalizer(old: Path, storage: Path) -> None:
    other = search_fixture.capture(storage, "files", [search_fixture.entity("1", "text")])
    manifest = json.loads((other / "maruvan.json").read_text(encoding="utf-8"))
    manifest["strategy"]["id"] = "storage.ftp"
    (other / "maruvan.json").write_text(json.dumps(manifest), encoding="utf-8")

    (item,) = document(storage, "normalize", "files", code=2)["captures"]
    assert item["status"] == "unsupported" and "storage.ftp" in item["message"]
    document(storage, "normalize", "files", "site")
    result = cli(storage, "normalize", "--all")
    assert result.exit_code == 0 and "1 captures left" in result.output


def test_targets_that_are_refused(capture: Path, storage: Path, tmp_path: Path) -> None:
    assert document(storage, "normalize", code=2)["exit_code"] == 2
    assert document(storage, "normalize", "site", "--all", code=2)["exit_code"] == 2
    bag = tmp_path / "bag"
    capture.rename(bag)
    refused = document(storage, "normalize", str(bag), code=2)
    assert "not a finished capture of a storage" in refused["message"]


def test_a_faulty_normalizer_changes_nothing(old: Path, storage: Path) -> None:
    class Faulty:
        id = "faulty"
        version = "1.0"
        handles = frozenset({"web.site.http"})
        entity: ClassVar[Any] = None

        def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
            yield self.entity
            capture.path("../maruvan.json")

    for entity, message in (
        (None, "without id"),
        ({"id": "ent_1", "kind": "page"}, "without native_id"),
        (by_title(old)["Home"], "leaves the package"),
    ):
        Faulty.entity = entity
        result = normalize_capture(old, {"web.site.http": Faulty})
        assert result.status == "failed" and message in (result.message or "")
    assert list((storage / "normalized").iterdir()) == []


def test_files_of_a_killed_process_are_removed(old: Path, storage: Path) -> None:
    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait()
    left = storage / "normalized" / f".tmp-{ended.pid}-abc"
    running = storage / "normalized" / f".tmp-{os.getppid()}-abc"
    for folder in (left, running):
        folder.mkdir(parents=True)
    document(storage, "normalize", "site")
    assert running.is_dir() and left.is_dir() == (os.name == "nt")


# --- plugins ------------------------------------------------------------------------------


def test_fr_plg_02_normalizers_are_plugins(
    old: Path, storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed = {p["name"]: p for p in document_of("plugins", "list")["plugins"]}
    assert listed["wiki"]["group"] == "maruvan.normalizers"
    assert "wiki.mediawiki.api" in listed["wiki"]["handles"]

    class Newer:
        id = "newer"
        version = "1.0"
        plugin_api = "0.99"
        handles = frozenset({"web.site.http"})

        def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
            yield from ()

    class EntryPoint:
        name = "newer"
        dist = None

        def load(self) -> object:
            return Newer

    def entry_points(group: str) -> list[Any]:
        return [EntryPoint()] if group == "maruvan.normalizers" else []

    monkeypatch.setattr(registry, "entry_points", entry_points)
    (disabled,) = document_of("plugins", "list")["disabled"]
    assert disabled["name"] == "newer" and PLUGIN_API_VERSION in disabled["reason"]
    assert document(storage, "normalize", "site", code=2)["captures"][0]["status"] == "unsupported"


def document_of(*args: str) -> Any:
    result = CliRunner().invoke(app, [*args, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_the_reader_refuses_what_is_not_json_lines(tmp_path: Path) -> None:
    (tmp_path / "rows.jsonl").write_text('{"a": 1}\n\n[2]\n', encoding="utf-8")
    reader = CaptureReader(
        data=tmp_path,
        capture_id="cap",
        project_id="prj",
        url="",
        ids=normalize.EntityIds("cap"),
        tmp=tmp_path,
    )
    rows = reader.rows("rows.jsonl")
    assert next(rows) == (1, {"a": 1})
    with pytest.raises(normalize.MaruvanError, match="line 3: not an object"):
        next(rows)
    assert list(reader.rows("none.jsonl", optional=True)) == []
    with pytest.raises(normalize.MaruvanError, match=r"cannot read data/none\.jsonl"):
        list(reader.rows("none.jsonl"))
