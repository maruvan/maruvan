"""Incremental captures of websites (FR-VER-02, FR-VER-08, AC-25, ADR-0049): the crawl asks the
site whether a page changed, a chain says and shows the same as full captures made at the same
moments, and what an earlier capture has is neither sent nor saved again."""

from __future__ import annotations

import hashlib
import io
import json
import random
import re
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import pytest
from typer.testing import CliRunner
from warcio.archiveiterator import ArchiveIterator
from warcio.recordbuilder import RecordBuilder

from browser_fixture import browser_available, open_browser
from chain_fixture import captures, plain, same, source_id, whole
from maruvan_cli.app import app
from maruvan_core import wacz
from maruvan_core.chain import whole_entities
from maruvan_core.compare import compare_captures
from maruvan_core.errors import MaruvanError
from maruvan_core.export import export_warnings, has_entities, iter_entities, write_wacz
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.storage import Storage
from maruvan_core.timeline import object_history, project_state
from maruvan_core.trash import CaptureNeeded, trash_capture
from maruvan_core.viewer import Viewer
from maruvan_core.wacz import VirtualWacz
from maruvan_core.webchain import earlier_line, earlier_of
from maruvan_strategies import site_absent, site_unchanged
from maruvan_strategies.site_unchanged import EarlierSite
from maruvan_strategies.web_site_http import Crawl
from pages_fixture import HTML, Answer, Website, only
from test_link_rules import earlier_rules
from test_view import saved_page

KINDS = ("etag", "weak", "date", "both", "")


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Website]:
    made = Website(tmp_path)
    made.mode = "incremental"
    # every record has a second of its own: captures that follow one another at once would have
    # records of one address at one time, and a player takes any of them
    start, seconds = datetime.now(UTC), count()
    monkeypatch.setattr(
        RecordBuilder,
        "curr_warc_date",
        lambda _: (start + timedelta(seconds=next(seconds))).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    )
    with made.serve(monkeypatch):
        yield made


# --- what a player finds -----------------------------------------------------------------


def player(wacz: bytes) -> dict[str, tuple[str, bytes]]:
    """What a player shows of a WACZ: the type and the content of every address that opens, and
    of the parts of a page. It looks into the index as wabac.js does: an address at a time is the
    first record since then, or else the last one. A part of a page has the time of the record of
    the page, and a revisit that of the date it names, which is more exact than the index."""
    with zipfile.ZipFile(io.BytesIO(wacz)) as archive:
        files = {}
        for name in archive.namelist():
            with archive.open(name) as file:
                if archive.getinfo(name).CRC == 0:  # made while it is read, without checksums
                    file._expected_crc = None  # type: ignore[attr-defined]
                files[name] = file.read()
    index = [line.split(" ", 2) for line in files["indexes/index.cdxj"].decode().splitlines()]
    assert index == sorted(index, key=lambda line: line[:2])
    entries: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for _, when, text in index:
        entry = json.loads(text)
        entries.setdefault(entry["url"], []).append((when, entry))
    pages = {
        page["url"]: "".join(c for c in page["ts"] if c.isdigit())
        for page in map(json.loads, files["pages/pages.jsonl"].decode().splitlines()[1:])
    }

    def record(when: str, entry: dict[str, Any]) -> Any:
        stream = io.BytesIO(files[f"archive/{entry['filename']}"])
        stream.seek(int(entry["offset"]))
        found = next(iter(ArchiveIterator(stream)))
        headers = found.rec_headers
        assert headers.get_header("WARC-Target-URI") == entry["url"]
        date = "".join(c for c in headers.get_header("WARC-Date") if c.isdigit())
        assert date[:14] == when, "the player refuses a record of another time"
        return found

    def content(url: str, when: str, *, repeated: bool = False) -> tuple[str, bytes, str] | None:
        rows = [
            row for row in entries.get(url, ()) if not repeated or row[1]["mime"] != "warc/revisit"
        ]
        assert len({row[0] for row in rows}) == len(rows), url
        after = [row for row in rows if row[0] >= when]
        chosen = after[0] if after else rows[-1] if rows else None
        if chosen is None or chosen[1]["status"] != "200":
            return None
        found = record(*chosen)
        mime = found.http_headers.get_header("Content-Type")
        if found.rec_type == "response":
            return mime, found.raw_stream.read(), chosen[0]
        again = found.rec_headers
        date = "".join(c for c in again.get_header("WARC-Refers-To-Date") if c.isdigit())
        original = content(again.get_header("WARC-Refers-To-Target-URI"), date, repeated=True)
        assert original is not None, f"{url} refers to a record that is not there"
        return mime, original[1], chosen[0]

    shown = {}
    for url in entries:
        answer = content(url, pages.get(url, "99999999999999"))
        if answer is not None:
            shown[url] = answer
    for page in pages:
        for part in re.findall(r'(?:href|src)="(/parts/[^"]+)"', shown[page][1].decode()):
            answer = content(urljoin(page, part), shown[page][2])
            if answer is not None:
                shown[f"{page} {part}"] = answer
    return {name: answer[:2] for name, answer in shown.items()}


def exported(capture: Path) -> bytes:
    out = io.BytesIO()
    write_wacz(capture, out)
    return out.getvalue()


def replayed(capture: Path, workdir: Path) -> bytes:
    workdir.mkdir(parents=True)
    wacz = VirtualWacz(capture / "data" / "web", workdir)
    return b"".join(wacz.read(0, wacz.size))


def texts(capture: Path) -> dict[tuple[str, str], Any]:
    """What the entities of a capture say, besides what :func:`whole` has."""
    return {
        (one["kind"], one["native_id"]): [
            one.get(name) for name in ("title", "text", "lang", "created_at", "content_hash")
        ]
        + [{name: value for name, value in one["extra"].items() if name != "state"}]
        for one in whole_entities(capture)
    }


def by_name(document: dict[str, Any]) -> Any:
    """:func:`plain` with the objects by their names. The commands list them in the order in which
    the history met them, and that is the order of the answers to parallel requests: it may be
    another one in every storage."""
    found = plain(document)
    found["items"].sort(key=lambda one: (one["kind"], one["native_id"]))
    return found


# --- AC-25 -------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(6))
def test_ac_25_a_chain_is_the_same_as_full_captures(
    site: Website, tmp_path: Path, seed: int
) -> None:
    chance = random.Random(seed)
    how = {}

    def knows(path: str) -> str:
        return how.setdefault(path, chance.choice(KINDS))

    site.knows = knows
    odd: dict[str, Answer] = {}
    site.odd = odd.get
    names = [f"/page{n}" for n in range(6)] + [f"/files/{n}.txt" for n in range(3)]
    parts = ["/parts/a.css", "/parts/b.png"]
    site.put("/page0", "/page1", "/page2", "/files/0.txt")
    site.pages |= dict.fromkeys(parts, "the same bytes")  # one of them repeats the other
    look = '<link rel="stylesheet" href="/parts/a.css"><img src="/parts/b.png">'
    site.within = dict.fromkeys(["/", "/page0", "/page3"], look)

    def change() -> None:
        for path in list(site.pages):
            if path != "/" and chance.random() < 0.25:
                site.pages[path] = f"another text {chance.randrange(3)}"
        gone = [path for path in site.pages if path != "/" and chance.random() < 0.12]
        site.drop(*gone)
        for path in names:
            if chance.random() < 0.15:
                site.put(path)
        odd.clear()
        for path in names[1:]:
            if chance.random() < 0.1:
                moved = {"Location": chance.choice(names)}
                odd[path] = chance.choice([(302, moved, ""), (500, HTML, "a mistake")])
        if chance.random() < 0.3:
            site.unlink(chance.choice(names))
        site.pages.setdefault(parts[0], "body {}")

    chain, full = site.storage, site.storage.parent / "full"
    have: dict[str, tuple[str, datetime]] = {}
    for turn in range(4):
        results, shown = {}, {}
        for storage, mode in ((full, "full"), (chain, "incremental")):
            site.storage, site.mode = storage, mode  # type: ignore[assignment]
            site.sent.clear()
            results[storage] = site.run()
            assert results[storage].exit_code == 0, results[storage].message
            taken = tmp_path / f"{mode}{turn}"
            shown[storage] = (
                *(whole(site.capture_dir), texts(site.capture_dir), site.events()),
                player(replayed(site.capture_dir, taken)),
                player(exported(site.capture_dir)),
            )
        assert shown[full] == shown[chain]
        assert results[chain].changes == results[full].changes
        assert site.manifest["mode"] == ("incremental" if turn else "full")
        # the site sent only what it cannot tell to be the version that the chain has; the crawl
        # may ask for a page once more, to see whether the site still answers
        answers = dict(reversed(site.sent))
        for path, status in answers.items():
            if status in (200, 304):
                now, seen = site.versions[path], have.get(path)
                same = seen is not None and now[0] == seen[0]
                same = same and (how[path] != "date" or now == seen)
                assert status == (304 if how[path] and same else 200), path
                have[path] = now
        change()

    states: list[Any] = []
    projects = [(Storage(one), one / site.project_dir.relative_to(chain)) for one in (full, chain)]
    [ours, theirs] = [captures(folder) for _, folder in projects]
    for n, pair in enumerate(zip(ours, theirs, strict=True)):
        states = [
            project_state(*project, at=str(folder), state=state, limit=1000)
            for project, folder in zip(projects, pair, strict=True)
            for state in (None, "gone")
        ]
        listed_by_name = [by_name(state) for state in states]
        assert listed_by_name[:2] == listed_by_name[2:] and not states[2]["errors"]
        for before_ in range(n):
            differences = [
                compare_captures(*project, [str(made[before_]), str(made[n])], limit=1000)
                for project, made in zip(projects, (ours, theirs), strict=True)
            ]
            assert by_name(differences[0]) == by_name(differences[1])
    listed = {(one["kind"], one["native_id"]) for one in states[0]["items"]}
    for kind, native_id in listed:
        lives = [object_history(*project, native_id, kind=kind) for project in projects]
        assert plain(lives[0]) == plain(lives[1])


# --- what is asked and what is saved -------------------------------------------------------


def entities(source: Website) -> set[str]:
    """The pages and documents that the last capture has itself."""
    if not has_entities(source.capture_dir):
        return set()
    found = iter_entities(source.capture_dir)
    return {source.names[one["kind"], one["native_id"]] for one in found}


def index(capture: Path) -> dict[str, dict[str, Any]]:
    """The lines of the index of a capture by the path of the address."""
    lines = (capture / "data/web/indexes/index.cdxj").read_text(encoding="utf-8").splitlines()
    found = [json.loads(line.split(" ", 2)[2]) for line in lines]
    return {urlsplit(one["url"]).path: one for one in found}


def record(capture: Path, path: str) -> Any:
    """The WARC record of an address, with its content read."""
    entry = index(capture)[path]
    with (capture / "data/web/archive" / entry["filename"]).open("rb") as file:
        file.seek(int(entry["offset"]))
        found = next(iter(ArchiveIterator(file)))
        found.body = found.raw_stream.read()
    return found


def said(source: Website) -> list[str]:
    """Collects what the runs that follow say."""
    found: list[str] = []
    source.sink = lambda event: found.append(str(event.get("message")))
    return found


def again(source: Website) -> list[tuple[str, int]]:
    """The next capture; what the site answered, without the addresses that it does not have."""
    source.sent.clear()
    result = source.run()
    assert result.exit_code == 0, result.message
    return sorted(one for one in source.sent if one[1] != 404)


@pytest.fixture
def small(site: Website) -> Website:
    """A saved site: two pages, a document, a style and two pictures that are the same."""
    site.knows = lambda path: "both"
    site.pages |= {"/parts/a.css": "h1 {}", "/parts/b.png": "picture", "/parts/c.png": "picture"}
    look = '<link rel="stylesheet" href="/parts/a.css">'
    site.within = {
        "/": f'{look}<img src="/parts/b.png">',
        "/page1": f'{look}<img src="/parts/c.png">',
    }
    site.put("/page1", "/files/a.txt")
    assert site.run().exit_code == 0
    return site


SMALL = ["/", "/files/a.txt", "/page1", "/parts/a.css", "/parts/b.png", "/parts/c.png"]


def test_fr_ver_02_what_did_not_change_is_not_sent(small: Website) -> None:
    first = small.capture_dir
    assert again(small) == [(path, 304) for path in SMALL]
    second = small.capture_dir
    assert small.manifest["mode"] == "incremental"
    assert small.manifest["parent_capture_id"] == source_id(first)
    assert not entities(small)
    assert same(small) == dict.fromkeys(["/", "/page1", "/files/a.txt"], source_id(first))
    assert small.manifest["stats"]["bytes"] < 200  # what a 404 says
    for path in SMALL:
        entry, original = index(second)[path], index(first)[path]
        assert (entry["mime"], entry["status"]) == ("warc/revisit", "304")
        assert entry["earlier"]["capture_id"] == source_id(first)
        told = entry["earlier"]["records"]
        assert {**told[0], "timestamp": None} == {**original, "timestamp": None}
        # a picture that repeated another one there: its own record, and that with the content
        assert len(told) == (2 if original["mime"] == "warc/revisit" else 1)
        [holder] = [one for one in SMALL if one in told[-1]["url"][8:] and one != "/"] or ["/"]
        content = record(first, holder)
        assert content.rec_type == "response"
        now = record(second, path)
        said = now.rec_headers
        assert now.rec_type == "revisit" and not now.body
        assert now.http_headers.get_statuscode() == "304"
        assert said.get_header("WARC-Profile").endswith("/server-not-modified")
        for name, there in (
            ("WARC-Refers-To", "WARC-Record-ID"),
            ("WARC-Refers-To-Target-URI", "WARC-Target-URI"),
            ("WARC-Refers-To-Date", "WARC-Date"),
            ("WARC-Payload-Digest", "WARC-Payload-Digest"),
        ):
            assert said.get_header(name) == content.rec_headers.get_header(there), name
    # the third one names the capture that has it, not the one between
    assert again(small) == [(path, 304) for path in SMALL]
    assert set(same(small).values()) == {source_id(first)}
    assert {one["earlier"]["capture_id"] for one in index(small.capture_dir).values()
            if "earlier" in one} == {source_id(first)}  # fmt: skip


def test_fr_ver_02_a_site_that_knows_no_versions_sends_but_nothing_is_saved_twice(
    small: Website,
) -> None:
    first = small.capture_dir
    small.knows = lambda path: ""
    small.pages["/page1"] = "Another text."
    assert again(small) == [(path, 200) for path in SMALL]
    assert entities(small) == {"/page1"}
    assert same(small) == dict.fromkeys(["/", "/files/a.txt"], source_id(first))
    now = record(small.capture_dir, "/files/a.txt")
    assert now.rec_type == "revisit" and not now.body
    assert now.http_headers.get_statuscode() == "200"
    assert now.rec_headers.get_header("WARC-Profile").endswith("/identical-payload-digest")
    assert record(small.capture_dir, "/page1").rec_type == "response"


@pytest.mark.parametrize(
    ("knows", "headers", "status"),
    [
        ("date", {}, 304),
        ("date", {"Vary": "Accept-Encoding"}, 304),
        ("date", {"Vary": "Accept-Encoding, Cookie"}, 200),  # the date says nothing of it
        ("date", {"Vary": "*"}, 200),
        ("weak", {"Vary": "Cookie"}, 304),
        ("etag", {"Vary": "Cookie"}, 304),
    ],
)
def test_what_a_version_says(
    site: Website, knows: str, headers: dict[str, str], status: int
) -> None:
    site.put("/page1")
    site.knows = lambda path: knows
    site.odd = lambda path: (200, {**HTML, **headers}, "<h1>One</h1>") if path == "/page1" else None
    site.run()
    assert ("/page1", status) in again(site)
    assert same(site)["/page1"]


def test_a_page_that_changed_in_the_second_of_its_date(site: Website) -> None:
    """It was saved in the second in which it changed: it may have changed once more."""
    site.put("/page1")
    site.knows = lambda path: "date"

    def now(path: str) -> None:
        if path == "/page1" and path not in site.versions:
            site.versions[path] = site.answer(path)[2], datetime.now(UTC).replace(microsecond=0)

    site.before = now
    site.run()
    assert ("/page1", 200) in again(site)


def test_another_type_or_name_of_the_same_bytes_is_another_version(small: Website) -> None:
    small.knows = lambda path: ""
    types = {"/files/a.txt": "text/csv", "/parts/a.css": "text/css; charset=utf-8"}
    small.odd = lambda path: (
        (200, {"Content-Type": types[path]}, small.pages[path]) if path in types else None
    )
    again(small)
    assert entities(small) == {"/files/a.txt"}
    mimes = {path: index(small.capture_dir)[path]["mime"] for path in types}
    assert mimes == {"/files/a.txt": "text/csv", "/parts/a.css": "text/css"}
    small.odd = lambda path: (
        (200, {"Content-Type": "text/csv", "Content-Disposition": 'attachment; filename="b.csv"'},
         small.pages[path]) if path == "/files/a.txt" else None
    )  # fmt: skip
    again(small)
    assert entities(small) == {"/files/a.txt"}


def test_a_304_that_nobody_asked_for(site: Website) -> None:
    """The capture does not have the page, and it does not say that the site has it no more."""
    site.put("/page1", "/page2")
    site.odd = only(["/page2"], (304, {}, ""))
    site.run()
    assert entities(site) == {"/", "/page1"}
    site.odd = only(["/page1"], (304, {}, ""))
    again(site)
    assert "/page1" not in same(site) and "/page2" in entities(site)
    assert not site.lost()


def test_what_cannot_be_read_from_the_chain_is_saved_again(small: Website) -> None:
    first = small.capture_dir
    entry = index(first)["/page1"]
    [file] = (first / "data/web/archive").iterdir()
    file.chmod(0o644)
    data = bytearray(file.read_bytes())
    middle = int(entry["offset"]) + int(entry["length"]) // 2
    data[middle : middle + 20] = bytes(20)
    file.write_bytes(data)
    answers = again(small)
    assert ("/page1", 200) in answers
    assert "/page1" in entities(small) and set(same(small)) == {"/", "/files/a.txt"}


def test_a_lower_limit_of_a_file_holds_for_what_did_not_change(small: Website) -> None:
    small.pages["/files/a.txt"] = "many words " * 500
    small.run()
    small.options["max_file_bytes"] = 2000
    assert ("/files/a.txt", 200) in again(small)
    assert "/files/a.txt" not in same(small) and "/page1" in same(small)


def test_pages_read_in_another_encoding_are_saved_again(small: Website) -> None:
    small.options["remote_encoding"] = "windows-1251"
    again(small)
    assert entities(small) == {"/", "/page1"} and set(same(small)) == {"/files/a.txt"}


def test_an_address_with_a_secret_is_saved_whole(small: Website) -> None:
    path = "/files/b.txt?token=abc"
    small.pages[path] = "a secret document"
    small.linked.add(path)
    small.names["file", f"{small.origin}/files/b.txt?token=REDACTED"] = "secret"
    names = {one["native_id"] for one in iter_entities(small.capture_dir)}
    for _ in range(2):
        assert (path, 200) in again(small)
        [name] = {one["native_id"] for one in iter_entities(small.capture_dir)} - names
        assert "abc" not in name and "token=" in name


def test_a_dry_run_asks_with_the_chain(small: Website) -> None:
    result = run_project(
        RunRequest(path=small.file, storage_root=small.storage, mode="incremental", dry_run=True)
    )
    assert result.exit_code == 0 and result.plan is not None
    assert result.plan["mode"] == "incremental"
    assert result.plan["parent_capture_id"] == source_id(small.capture_dir)


# --- interrupted captures ------------------------------------------------------------------


class Stop(BaseException):
    """Ends a run between two steps, as a kill does."""


@pytest.mark.parametrize(
    ("owner", "name", "number"),
    [
        (site_unchanged, "load", 1),
        (Crawl, "_ask_whole", 5),
        (EarlierSite, "restore", 1),
        (EarlierSite, "restore", 4),
        (Crawl, "_record_unchanged", 3),
        (Crawl, "_index", 5),
        (Crawl, "_follow", 2),
        (site_unchanged, "add", 1),
        (Crawl, "_record", 6),
        (site_absent, "saved_lines", 1),
    ],
)
def test_an_interrupted_capture_goes_on(
    small: Website,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    owner: Any,
    name: str,
    number: int,
) -> None:
    small.pages["/page1"] = "Another text."
    small.put("/page2")
    original, calls = getattr(owner, name), count(1)

    def step(*args: Any, **kwargs: Any) -> Any:
        if next(calls) == number:
            raise Stop
        return original(*args, **kwargs)

    first = small.capture_dir
    small.options["concurrency"] = 1
    with monkeypatch.context() as patch:
        patch.setattr(owner, name, step)
        with pytest.raises(Stop):
            small.run()
    small.mode = None  # it goes on as it was begun
    assert small.run().exit_code == 0
    assert small.manifest["mode"] == "incremental"
    assert len(captures(small.project_dir)) == 2
    assert entities(small) == {"/", "/page1", "/page2"}
    assert same(small) == {"/files/a.txt": source_id(first)}
    chain = whole(small.capture_dir), player(exported(small.capture_dir))
    small.storage, small.mode = tmp_path / "full", "full"
    small.run()
    assert chain == (whole(small.capture_dir), player(exported(small.capture_dir)))


def test_new_link_rules_find_links_in_what_did_not_change(
    small: Website, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-CRW-14: the saved pages are read again, and an earlier capture has their contents."""
    small.within["/page1"] += "<a href='#' onclick=\"show('/parts/hidden.png')\">more</a>"
    small.pages["/parts/hidden.png"] = "hidden"
    small.run()
    assert "/parts/hidden.png" in index(small.capture_dir)
    small.put("/page2")
    small.options |= {"concurrency": 1, "priority": ["page"]}
    follow = Crawl._follow

    def stopping(self: Crawl, frontier: Any, item: Any, *args: Any) -> None:
        if item.url.endswith("/page2"):
            raise Stop
        follow(self, frontier, item, *args)

    with monkeypatch.context() as patch:
        earlier_rules(patch)
        patch.setattr(Crawl, "_follow", stopping)
        with pytest.raises(Stop):
            small.run()
    small.sent.clear()
    assert small.run().exit_code == 0
    assert ("/page1", 304) not in small.sent and ("/page1", 200) not in small.sent
    assert index(small.capture_dir)["/parts/hidden.png"]["status"] == "304"


def test_a_partial_capture_of_only_what_changed_is_not_continued(small: Website) -> None:
    """Its copies would lack what the captures before have. The next incremental one needs no
    copies: it goes on from the partial one."""
    small.options |= {"continue_partial": True, "max_pages": 1, "concurrency": 1}
    small.pages["/"] = "Another text."
    assert small.run().exit_code == 3 and entities(small) == {"/"}
    partial = small.capture_dir
    small.options["max_pages"] = 100
    answers = again(small)
    assert ("/", 304) in answers and set(same(small)) == {"/", "/page1", "/files/a.txt"}
    assert same(small)["/"] == source_id(partial)
    trash_capture(Storage(small.storage), small.capture_dir)
    small.mode, told = "full", said(small)
    small.run()
    assert small.manifest["parent_capture_id"] is None
    assert entities(small) == {"/", "/page1", "/files/a.txt"}
    assert [one for one in told if "has only what changed since the one before" in one]


# --- the chain ---------------------------------------------------------------------------


def test_ac_25_the_parts_of_pages_need_their_capture_too(small: Website, tmp_path: Path) -> None:
    """No line of ``checked.jsonl.gz`` names a picture, only the index does."""
    first = small.capture_dir
    small.pages |= {path: "Another text." for path in ("/", "/page1", "/files/a.txt")}
    again(small)
    second = small.capture_dir
    assert not same(small)
    again(small)
    third = small.capture_dir
    second.rename(tmp_path / second.name)
    with pytest.raises(CaptureNeeded) as refused:
        trash_capture(Storage(small.storage), first)
    assert refused.value.dependents == [third]


def test_fr_ver_08_a_wacz_has_what_the_capture_needs_and_no_more(small: Website) -> None:
    first = small.capture_dir
    small.pages["/page1"] = "Another text."
    small.drop("/files/a.txt")
    small.run()
    assert export_warnings(small.capture_dir, "wacz") == []
    with zipfile.ZipFile(io.BytesIO(exported(small.capture_dir))) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        [added] = names - {
            path.relative_to(small.capture_dir / "data/web").as_posix()
            for path in (small.capture_dir / "data/web").rglob("*")
        }
        copied = [
            (one.rec_type, one.rec_headers.get_header("WARC-Target-URI"))
            for one in ArchiveIterator(io.BytesIO(archive.read(added)))
        ]
        package = archive.read("datapackage.json")
        for one in json.loads(package)["resources"]:
            data = archive.read(one["path"])
            assert one["hash"] == f"sha256:{hashlib.sha256(data).hexdigest()}"
            assert one["bytes"] == len(data)
        signed = json.loads(archive.read("datapackage-digest.json"))
        assert signed["hash"] == f"sha256:{hashlib.sha256(package).hexdigest()}"
        assert "earlier" not in archive.read("indexes/index.cdxj").decode()
    assert added == f"archive/{next((first / 'data/web/archive').iterdir()).name}"
    assert copied[0] == ("warcinfo", None)
    at = [(kind, str(url).removeprefix(small.origin)) for kind, url in copied[1:]]
    assert sorted(at) == [
        *(("response", path) for path in ("/", "/parts/a.css", "/parts/b.png")),
        ("revisit", "/parts/c.png"),
    ]


def test_fr_ver_08_a_missing_capture_is_told(small: Website, tmp_path: Path) -> None:
    first = small.capture_dir
    small.pages["/page1"] = "Another text."
    small.run()
    first.rename(tmp_path / first.name)
    [told] = export_warnings(small.capture_dir, "wacz")
    assert source_id(tmp_path / first.name) in told
    out = exported(small.capture_dir)
    with zipfile.ZipFile(io.BytesIO(out)) as archive:
        lines = archive.read("indexes/index.cdxj").decode().splitlines()
    entries = [json.loads(line.split(" ", 2)[2]) for line in lines]
    found = {urlsplit(one["url"]).path: one for one in entries}
    assert found["/page1"]["status"] == "200" and "/" not in found  # a player says so


def test_fr_ver_08_the_view_command_names_a_missing_capture(
    small: Website, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    small.run()

    def stop(seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("maruvan_cli.app.time.sleep", stop)
    command = ["view", str(small.capture_dir), "--no-open", "--storage", str(small.storage)]
    assert "warning" not in CliRunner().invoke(app, command).stderr
    [first, _] = captures(small.project_dir)
    first.rename(tmp_path / first.name)
    missing = source_id(tmp_path / first.name)
    assert missing in CliRunner().invoke(app, command).stderr
    document = json.loads(CliRunner().invoke(app, [*command, "--json"]).stdout)
    assert [one for one in document["warnings"] if missing in one]


def test_a_damaged_index_is_told(small: Website) -> None:
    small.run()
    path = small.capture_dir / "data/web/indexes/index.cdxj"
    path.chmod(0o644)
    with path.open("a", encoding="utf-8") as file:
        file.write("not a line of an index\n")
    with pytest.raises(MaruvanError, match=r"index of .* is damaged"):
        exported(small.capture_dir)


def test_nfr_sec_01_an_index_leads_only_to_warc_files() -> None:
    """A package may come from anybody."""
    capture = "cap_01MAVKHWPJVWHCGTQJ210A9SAZ"
    good = {
        "timestamp": "20261227111812", "url": "http://a.example/", "offset": "10", "length": "20",
        "filename": "a.warc.gz",
    }  # fmt: skip
    assert earlier_of({"earlier": earlier_line(capture, [good])}) == (capture, [good])
    bad: list[dict[str, Any]] = [
        {"filename": "../../../../other/a.warc.gz"},
        {"filename": "/etc/passwd"},
        {"filename": "..\\a.warc.gz"},
        {"filename": None},
        {"offset": "-1"},
        {"offset": 10},
        {"length": "9" * 30},
        {"timestamp": "2026-12-27"},
        {"url": "http://[::1"},
        {"url": None},
    ]
    for change in bad:
        assert earlier_of({"earlier": earlier_line(capture, [{**good, **change}])}) is None, change
    for told in (None, [], {}, earlier_line("../a", [good]), earlier_line(capture, [])):
        assert earlier_of({"earlier": told}) is None
    assert earlier_of({"earlier": earlier_line(capture, [good] * 3)}) is None


# --- in a browser --------------------------------------------------------------------------

BLUE, RED = "rgb(0, 0, 255)", "rgb(255, 0, 0)"


def drawing(side: int) -> str:
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="{side}" height="{side}"/>'


@pytest.mark.skipif(not browser_available(), reason="no browser")
@pytest.mark.parametrize("large", [False, True])
def test_fr_ver_08_a_chain_is_replayed(
    site: Website, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, large: bool
) -> None:
    """In a real player: a page that did not change with a style that did, a picture that did
    not, and one that only repeated another picture of the earlier capture, which is another
    one now."""
    from playwright.sync_api import sync_playwright

    site.knows = lambda path: "both"
    site.pages |= {
        "/parts/a.css": f"h1 {{color: {BLUE}}}",
        "/parts/a.svg": drawing(11),
        "/parts/b.svg": drawing(11),
        "/parts/c.svg": drawing(33),
    }
    site.within["/page1"] = '<link rel="stylesheet" href="/parts/a.css">' + "".join(
        f'<img src="/parts/{name}.svg">' for name in "abc"
    )
    site.put("/page1", "/page2")
    site.options["concurrency"] = 1
    assert site.run().exit_code == 0
    first = site.capture_dir
    site.pages |= {
        "/parts/a.css": f"h1 {{color: {RED}}}",
        "/parts/a.svg": drawing(22),
        "/page2": "Another text.",
    }
    again(site)
    assert index(site.capture_dir)["/parts/b.svg"]["earlier"]["records"][1]
    if large:
        monkeypatch.setattr(wacz, "PLAIN_INDEX", 1)
        monkeypatch.setattr(wacz, "INDEX_BLOCK", 1)

    def look(capture: Path) -> tuple[Any, ...]:
        with Viewer(capture, language="en") as viewer:
            page = browser.new_page()
            page.goto(viewer.url)
            saved_page(page, "Page/").evaluate("document.links[0].click()")
            one = saved_page(page, "Page/page one")
            one.wait_for_function("[...document.images].every(image => image.complete)")
            color = one.evaluate("getComputedStyle(document.querySelector('h1')).color")
            sides = one.evaluate("[...document.images].map(image => image.naturalWidth)")
            one.evaluate("document.links[0].click()")
            saved_page(page, "Page/").evaluate("document.links[1].click()")
            text = saved_page(page, "Page/page two").inner_text("p")
            page.close()
        return color, sides, text

    with sync_playwright() as playwright:
        browser = open_browser(playwright)
        try:
            assert look(first) == (BLUE, [11, 11, 33], "The text of/page two")
            assert look(site.capture_dir) == (RED, [22, 11, 33], "Another text.")
            first.rename(tmp_path / first.name)
            with Viewer(site.capture_dir, language="en") as viewer:
                page = browser.new_page()
                page.goto(viewer.url)
                saved_page(page, "Archived Page Not Found")
        finally:
            browser.close()
