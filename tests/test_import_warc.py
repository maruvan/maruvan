"""Strategy ``import.warc``: web archives of other programs (FR-IMP-02, ADR-0059)."""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import lzma
import random
import shutil
from pathlib import Path
from typing import Any

import bagit
import pytest
from warcio.archiveiterator import ArchiveIterator

from maruvan_core.errors import StorageUnavailable
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.web import surt
from maruvan_strategies.webarchive import importer, records
from maruvan_strategies.webarchive.records import (
    Damage,
    Hashing,
    Unpacked,
    Unxz,
    per_record,
    scan,
)
from maruvan_strategies.webarchive.sources import Wacz, find_sources
from warc_fixture import (
    EARLY,
    LATE,
    SITE,
    Warc,
    site,
    write_plain,
    write_wacz,
    write_warc,
    write_whole,
    write_xz,
)

SITE_PAGES = {f"{SITE}/": "Home", f"{SITE}/a": "Страница А, новая"}


def write_project(folder: Path, path: str | Path, options: str = "") -> Path:
    project = folder / "archive.yaml"
    project.write_text(
        'maruvan: "1.1"\nkind: project\nname: archive\ntitle: Old site\n'
        f"description: An archive of wget.\ntarget:\n  path: {json.dumps(str(path))}\n"
        "strategy:\n  id: import.warc\n" + (f"  options: {{{options}}}\n" if options else ""),
        encoding="utf-8",
    )
    return project


def run(tmp_path: Path, path: str | Path, options: str = "", **kwargs: Any) -> RunResult:
    project = write_project(tmp_path, path, options)
    kwargs.setdefault("events", Emitter())
    return run_project(RunRequest(path=project, storage_root=tmp_path / "storage", **kwargs))


def capture_of(result: RunResult, code: int = 0) -> Path:
    assert result.exit_code == code, result.message
    assert result.capture_dir is not None
    return result.capture_dir


def rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def index(capture: Path) -> list[tuple[str, str, dict[str, Any]]]:
    lines = (capture / "data/web/indexes/index.cdxj").read_text(encoding="utf-8").splitlines()
    found = [line.split(" ", 2) for line in lines]
    return [(key, ts, json.loads(data)) for key, ts, data in found]


def pages(capture: Path) -> list[dict[str, Any]]:
    return rows(capture / "data/web/pages/pages.jsonl")[1:]


def entities(capture: Path, kind: str) -> dict[str, dict[str, Any]]:
    path = capture / "data/normalized/entities.jsonl.gz"
    if not path.exists():  # an archive without pages and documents
        return {}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        found = [json.loads(line) for line in fh]
    return {one["native_id"]: one for one in found if one["kind"] == kind}


def titles(capture: Path) -> dict[str, str]:
    return {url: one["title"] for url, one in entities(capture, "page").items()}


def coverage(result: RunResult) -> dict[str, Any]:
    assert result.manifest is not None
    found: dict[str, Any] = result.manifest["coverage"]
    return found


def record_at(capture: Path, line: dict[str, Any]) -> Any:
    """The record that a line of the index leads to."""
    with (capture / "data/web/archive" / line["filename"]).open("rb") as file:
        file.seek(int(line["offset"]))
        part = io.BytesIO(file.read(int(line["length"])))
    [record] = list(ArchiveIterator(part))
    return record


# --- WARC files ---------------------------------------------------------------------------


def test_fr_imp_02_the_records_stay_as_they_are(tmp_path: Path) -> None:
    data = write_warc(tmp_path / "site.warc.gz").data
    result = run(tmp_path, "site.warc.gz")
    capture = capture_of(result)
    assert (capture / "data/web/archive/site.warc.gz").read_bytes() == data
    bagit.Bag(str(capture)).validate()
    sha256 = hashlib.sha256(data).hexdigest()
    assert rows(capture / "data/raw/warc/files.jsonl") == [
        {
            "source": "site.warc.gz",
            "file": "data/web/archive/site.warc.gz",
            "bytes": len(data),
            "sha256": sha256,
            "records": {"request": 1, "response": 8, "warcinfo": 1},
        }
    ]
    assert result.manifest is not None
    assert result.manifest["status"] == "complete"
    found = coverage(result)
    assert found["source"]["files"] == [
        {"name": "site.warc.gz", "bytes": len(data), "kind": "warc", "sha256": sha256}
    ]
    assert found["recorded"] == {"from": EARLY, "to": LATE}
    assert "checked" not in found  # what is not in the archive is not gone


def test_fr_imp_02_the_index_leads_to_every_answer(tmp_path: Path) -> None:
    write_warc(tmp_path / "site.warc.gz")
    capture = capture_of(run(tmp_path, "site.warc.gz"))
    lines = index(capture)
    assert [(key, ts) for key, ts, _ in lines] == sorted((key, ts) for key, ts, _ in lines)
    assert len(lines) == 8
    for key, _, line in lines:
        assert key == surt(line["url"])
        record = record_at(capture, line)
        assert record.rec_type == "response"
        assert record.rec_headers.get_header("WARC-Target-URI") == line["url"]
        assert record.http_headers.get_statuscode() == line["status"]


def test_fr_imp_02_pages_and_documents_are_entities(tmp_path: Path) -> None:
    write_warc(tmp_path / "site.warc.gz")
    capture = capture_of(run(tmp_path, "site.warc.gz"))
    # both versions of a page are in the list, and the entity is the last one
    assert [(page["url"], page["ts"]) for page in pages(capture)] == [
        (f"{SITE}/", EARLY),
        (f"{SITE}/a", EARLY),
        (f"{SITE}/a", LATE),
    ]
    found = entities(capture, "page")
    assert titles(capture) == SITE_PAGES
    assert found[f"{SITE}/"]["text"] == "The heron of the archive A"  # its body was in pieces
    assert found[f"{SITE}/a"]["extra"] == {
        "status": 200,
        "mime": "text/html",
        "recorded_at": LATE,
    }
    document = entities(capture, "file")[f"{SITE}/report.pdf"]
    assert document["title"] == "report.pdf"
    assert document["extra"]["size"] == len(b"%PDF-1.4 report")
    assert document["extra"]["recorded_at"] == EARLY


@pytest.mark.parametrize("name", ["site.warc", "site.warc.gz", "site.warc.xz"])
def test_fr_imp_02_a_file_without_records_of_its_own_is_packed_again(
    tmp_path: Path, name: str
) -> None:
    """FR-IMP-08 too: a file of ``xz`` has no records that an index could name."""
    write = {".warc": write_plain, ".gz": write_whole, ".xz": write_xz}[Path(name).suffix]
    content = write(tmp_path / name)
    capture = capture_of(run(tmp_path, name))
    packed = capture / "data/web/archive/site.warc.gz"
    assert gzip.decompress(packed.read_bytes()) == content
    [line] = rows(capture / "data/raw/warc/files.jsonl")
    assert line["repacked"] is True
    assert line["sha256"] == hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()
    assert line["content_sha256"] == hashlib.sha256(content).hexdigest()
    assert line["content_bytes"] == len(content)
    assert titles(capture) == SITE_PAGES
    for _, _, item in index(capture):
        record_at(capture, item)


def test_fr_imp_02_what_is_between_records_stays() -> None:
    plain = site(Warc(compressed=False)).data
    content = b"noise\r\n" + plain + b"WARC/1.0\r\nContent-Length: 99\r\n\r\ncut"
    packed = b"".join(per_record(Hashing(io.BytesIO(content))))
    assert gzip.decompress(packed) == content


def test_fr_imp_02_a_damaged_place_does_not_hide_what_is_after_it(tmp_path: Path) -> None:
    warc = site(Warc())
    data = bytearray(warc.data)
    bad = warc.starts[4]  # the first record of /a
    data[bad + 30 : bad + 60] = bytes(30)
    (tmp_path / "site.warc.gz").write_bytes(data)
    result = run(tmp_path, "site.warc.gz")
    capture = capture_of(result, 3)
    assert titles(capture) == SITE_PAGES
    assert coverage(result)["skipped"] == [{"reason": "damaged", "count": 1}]
    log = (capture / "data/logs/damaged.tsv").read_text(encoding="utf-8").splitlines()
    assert log == ["source\tfile\toffset\treason", f"site.warc.gz\t\t{bad}\tdamaged"]
    # the file is kept as it came, with the damage in it
    assert (capture / "data/web/archive/site.warc.gz").read_bytes() == data


def test_fr_imp_02_a_file_that_ends_early(tmp_path: Path) -> None:
    warc = site(Warc())
    (tmp_path / "site.warc.gz").write_bytes(warc.data[:-40])
    result = run(tmp_path, "site.warc.gz")
    capture = capture_of(result, 3)
    assert titles(capture) == {f"{SITE}/": "Home", f"{SITE}/a": "Страница А"}
    assert [item["count"] for item in coverage(result)["skipped"]] == [1]


def test_fr_imp_02_a_whole_gzip_that_ends_early_is_kept_too(tmp_path: Path) -> None:
    write_whole(tmp_path / "site.warc.gz")
    data = (tmp_path / "site.warc.gz").read_bytes()[:-120]
    (tmp_path / "site.warc.gz").write_bytes(data)
    capture = capture_of(run(tmp_path, "site.warc.gz"), 3)
    assert titles(capture)[f"{SITE}/"] == "Home"
    assert (capture / "data/raw/warc/site.warc.gz/site.warc.gz").read_bytes() == data


def test_fr_imp_08_a_damaged_xz_file_is_kept_too(tmp_path: Path) -> None:
    def large(warc: Warc) -> Warc:
        site(warc)
        for number in range(40):  # noise does not get smaller: the damage is far from the start
            body = b"<title>Page %d</title>" % number + random.Random(number).randbytes(4000)
            warc.response(f"/p{number}", body)
        return warc

    whole = write_xz(tmp_path / "site.warc.xz", large)
    data = (tmp_path / "site.warc.xz").read_bytes()
    for bad in (data[:-5000], data[:-5000] + bytes(100) + data[-4900:]):
        (tmp_path / "site.warc.xz").write_bytes(bad)
        result = run(tmp_path, "site.warc.xz")
        # XZ tells of the damage after it: the last record may have wrong bytes, which its digest
        # shows, and something behind it that is no record. Whether it does is chance, because
        # the ids in the file are new in every run
        wrong = "checksums" in str(result.message)
        capture = capture_of(result, 5 if wrong else 3)
        assert (capture / "data/raw/warc/site.warc.xz/site.warc.xz").read_bytes() == bad
        found = gzip.decompress((capture / "data/web/archive/site.warc.gz").read_bytes())
        pairs = enumerate(zip(whole, found, strict=False))
        same = next((at for at, (one, other) in pairs if one != other), len(found))
        assert same > len(whole) // 2 and (wrong or same == len(found))
        assert {f"{SITE}/", f"{SITE}/p9"} <= titles(capture).keys()
        reasons = {item["reason"]: item["count"] for item in coverage(result)["skipped"]}
        assert reasons["damaged"] == 1 or (wrong and reasons["damaged"] == 2)


def test_fr_imp_08_an_xz_file_that_wants_all_the_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_xz(tmp_path / "site.warc.xz")
    monkeypatch.setattr(records, "XZ_MEMORY", 1 << 20)
    result = run(tmp_path, "site.warc.xz")
    assert result.exit_code == 5
    assert result.capture_dir is None


def test_fr_imp_02_a_wrong_block_digest_is_told(tmp_path: Path) -> None:
    content = site(Warc(compressed=False)).data
    (tmp_path / "site.warc").write_bytes(content.replace(b"%PDF-1", b"%PDF-9"))
    result = run(tmp_path, "site.warc")
    capture = capture_of(result, 5)
    assert titles(capture) == SITE_PAGES
    assert f"{SITE}/report.pdf" in entities(capture, "file")  # it stays, and the capture says so
    assert coverage(result)["skipped"] == [{"reason": "digest", "count": 1}]


def test_fr_imp_02_the_answer_to_a_form_has_its_body_in_the_key(tmp_path: Path) -> None:
    def fill(warc: Warc) -> Warc:
        form = [("Content-Type", "application/x-www-form-urlencoded")]
        for word in ("heron", "crane"):
            answer = warc.response("/search", f"<title>{word}</title>")
            warc.request(
                "/search", method="POST", body=f"q={word}".encode(), headers=form, answer=answer
            )
        # Heritrix names the request in the answer, and older programs write one after another
        warc.request("/later", method="POST", body=b"q=swan", headers=form)
        warc.response("/later", "<title>swan</title>")
        frame = warc.response("/frame", "<title>Frame</title>")
        warc.request("/frame", headers=[("Sec-Fetch-Dest", "iframe")], answer=frame)
        return warc

    write_warc(tmp_path / "site.warc.gz", fill)
    capture = capture_of(run(tmp_path, "site.warc.gz"))
    keys = {key for key, _, _ in index(capture)}
    assert {key for key in keys if "heron" in key or "crane" in key or "swan" in key} == {
        "org,example)/search?__wb_method=post&q=crane",
        "org,example)/search?__wb_method=post&q=heron",
        "org,example)/later?__wb_method=post&q=swan",
    }
    assert pages(capture) == []  # neither an answer to a form nor a frame is a page
    assert titles(capture) == {}


def test_fr_imp_02_a_repeated_record_has_the_content_of_the_first(tmp_path: Path) -> None:
    body = "<title>Same</title><p>Nothing new"
    digest = "sha1:" + _sha1(body)
    (tmp_path / "in").mkdir()

    def first(warc: Warc) -> Warc:
        warc.response("/same", body)
        return warc

    def later(warc: Warc) -> Warc:
        warc.revisit("/same", digest, "/same")
        warc.revisit("/lost", "sha1:" + _sha1("lost"), "/lost")
        return warc

    write_warc(tmp_path / "in/1.warc.gz", first)
    write_warc(tmp_path / "in/2.warc.gz", later)
    result = run(tmp_path, "in")
    capture = capture_of(result)
    assert titles(capture) == {f"{SITE}/same": "Same"}
    page = entities(capture, "page")[f"{SITE}/same"]
    assert page["raw_ref"]["artifact"] == "data/web/archive/1.warc.gz"
    assert page["text"] == "Nothing new"
    # the record of the other address is in a file that nobody gave
    assert coverage(result)["without_content"] == 1


def _sha1(text: str) -> str:
    return base64.b32encode(hashlib.sha1(text.encode()).digest()).decode()


def test_fr_cli_15_logins_are_told_and_addresses_are_masked(tmp_path: Path) -> None:
    def fill(warc: Warc) -> Warc:
        answer = warc.response("/in?token=abcdef123456", "<title>Inside</title>")
        warc.request("/in?token=abcdef123456", headers=[("Cookie", "sid=1")], answer=answer)
        return warc

    write_warc(tmp_path / "site.warc.gz", fill)
    events: list[dict[str, Any]] = []
    result = run(tmp_path, "site.warc.gz", events=Emitter(events.append))
    capture = capture_of(result)
    assert coverage(result)["requests_with_logins"] == 1
    assert any("cookies or a login" in str(event.get("message")) for event in events)
    [address] = titles(capture)
    assert "abcdef123456" not in address
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt") as fh:
        assert "abcdef123456" not in fh.read()
    assert "abcdef123456" not in (capture / "maruvan.json").read_text(encoding="utf-8")


def test_fr_imp_02_odd_addresses_do_not_stop_the_import(tmp_path: Path) -> None:
    def fill(warc: Warc) -> Warc:
        warc.response("http://example.org:port/", "<title>Port</title>")
        warc.response("https://пример.рф/страница", "<title>Кириллица</title>")
        warc.response("/", "<title>Home</title>")
        return warc

    write_warc(tmp_path / "site.warc.gz", fill)
    result = run(tmp_path, "site.warc.gz")
    assert set(titles(capture_of(result)).values()) == {"Home", "Кириллица"}
    assert coverage(result)["not_indexed"] == 1


def test_fr_imp_02_records_of_other_kinds(tmp_path: Path) -> None:
    """What Heritrix and Browsertrix write beside the answers of sites."""

    def fill(warc: Warc) -> Warc:
        warc.resource("dns:example.org", b"20190504 example.org. 3600 IN A 192.0.2.1", "text/dns")
        warc.resource(f"urn:text:{SITE}/", b"text of the page", "text/plain")
        warc.resource("ftp://example.org/a.txt", b"a file", "text/plain")
        for n, headers in enumerate(([("Content-Encoding", "gzip")], [("Content-Length", "9")])):
            warc.response(f"/{n}", f"<title>Page {n}</title>", headers=headers)
        warc.response("/secret?token=abcdef123456", "<title>One</title>")
        warc.response("/secret?token=fedcba654321", "<title>Two</title>")
        return warc

    write_warc(tmp_path / "site.warc.gz", fill)
    result = run(tmp_path, "site.warc.gz")
    capture = capture_of(result)
    assert coverage(result)["records"]["resource"] == 3
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        found = [json.loads(line) for line in fh]
    # a body that a program unpacked and left its header, and two secrets under one address
    assert [one["title"] for one in found] == ["Page 0", "Page 1", "One", "Two"]
    assert len({one["id"] for one in found}) == 4


# --- WACZ files ---------------------------------------------------------------------------


def test_fr_imp_02_a_wacz_says_which_pages_it_has(tmp_path: Path) -> None:
    write_wacz(
        tmp_path / "site.wacz",
        extra_pages=[{"url": f"{SITE}/", "ts": EARLY, "title": "", "text": ""}],
        others={"logs/crawl.log": b"{}\n", "datapackage-digest.json": b"{}"},
    )
    result = run(tmp_path, "site.wacz")
    capture = capture_of(result)
    first, second = pages(capture)
    assert (first["url"], first["title"], first["text"]) == (
        f"{SITE}/a",
        "Title of the browser",
        "shown by it",
    )
    assert second["url"] == f"{SITE}/"
    found = entities(capture, "page")
    assert found[f"{SITE}/a"]["text"] == "shown by it"
    assert found[f"{SITE}/a"]["extra"]["recorded_at"] == EARLY  # the record that the list means
    assert found[f"{SITE}/"]["title"] == "Home"  # the list has none
    assert coverage(result)["pages"] == {
        "listed": 3,
        "recorded": 2,
        "without_record": 1,
        "unlisted": 0,
        "without_text": 0,
    }
    package = json.loads((capture / "data/web/datapackage.json").read_text(encoding="utf-8"))
    assert package["title"] == "Herons of the lake"
    assert package["mainPageUrl"] == f"{SITE}/a"
    kept = capture / "data/raw/warc/site.wacz"
    assert {path.relative_to(kept).as_posix() for path in kept.rglob("*") if path.is_file()} == {
        "datapackage.json",
        "datapackage-digest.json",
        "logs/crawl.log",
        "pages/pages.jsonl",
        "pages/extraPages.jsonl",
    }


def test_fr_imp_02_pages_that_the_list_leaves_out(tmp_path: Path) -> None:
    write_wacz(tmp_path / "site.wacz")
    events: list[dict[str, Any]] = []
    result = run(tmp_path, "site.wacz", events=Emitter(events.append))
    assert set(titles(capture_of(result))) == {f"{SITE}/a"}
    assert coverage(result)["pages"]["unlisted"] == 1
    assert any("detect_pages" in str(event.get("message")) for event in events)
    capture = capture_of(run(tmp_path, "site.wacz", "detect_pages: true"))
    assert set(titles(capture)) == {f"{SITE}/", f"{SITE}/a"}
    write_wacz(tmp_path / "bare.wacz", pages=[])  # no list at all
    capture = capture_of(run(tmp_path, "bare.wacz"))
    assert titles(capture) == SITE_PAGES


def test_fr_imp_02_a_listed_page_that_moved(tmp_path: Path) -> None:
    write_wacz(tmp_path / "site.wacz", pages=[{"url": f"{SITE}/old", "ts": EARLY}])
    capture = capture_of(run(tmp_path, "site.wacz"))
    assert [page["url"] for page in pages(capture)] == [f"{SITE}/old"]
    assert titles(capture) == {f"{SITE}/a": "Страница А"}


def test_fr_imp_02_a_page_in_an_unread_compression(tmp_path: Path) -> None:
    def fill(warc: Warc) -> Warc:
        for path in ("/known", "/unknown"):
            warc.response(path, b"\x0b\x02\x80", headers=[("Content-Encoding", "br")])
        warc.response(
            "/unpacked", "<title>Was unpacked</title>", headers=[("Content-Encoding", "br")]
        )
        return warc

    listed = [
        {"url": f"{SITE}/known", "ts": EARLY, "title": "Known", "text": "from the list"},
        {"url": f"{SITE}/unknown", "ts": EARLY},
        {"url": f"{SITE}/unpacked", "ts": EARLY},
    ]
    write_wacz(tmp_path / "site.wacz", {"data.warc.gz": fill(Warc()).data}, pages=listed)
    result = run(tmp_path, "site.wacz")
    found = entities(capture_of(result), "page")
    assert found[f"{SITE}/known"]["text"] == "from the list"
    assert found[f"{SITE}/unpacked"]["title"] == "Was unpacked"
    assert coverage(result)["pages"]["without_text"] == 1


def test_fr_imp_02_a_wacz_with_another_checksum(tmp_path: Path) -> None:
    write_wacz(tmp_path / "site.wacz", checksums={"data.warc.gz": "0" * 64})
    result = run(tmp_path, "site.wacz")
    capture = capture_of(result, 5)
    assert f"{SITE}/a" in titles(capture)
    assert coverage(result)["skipped"] == [{"reason": "checksum", "count": 1}]


def test_nfr_sec_a_wacz_writes_nothing_outside(tmp_path: Path) -> None:
    write_wacz(tmp_path / "site.wacz", others={"../evil.txt": b"x", "/etc/evil.txt": b"x"})
    capture = capture_of(run(tmp_path, "site.wacz"))
    assert not list(tmp_path.glob("**/evil.txt")) or all(
        capture in path.parents for path in tmp_path.glob("**/evil.txt")
    )
    with Wacz(tmp_path / "site.wacz") as wacz:
        assert not any(name.startswith((".", "/")) for name in wacz.others())


def test_fr_sto_12_files_of_a_wacz_with_one_safe_name(tmp_path: Path) -> None:
    write_wacz(
        tmp_path / "site.wacz", others={"logs/a:b": b"1", "logs/a?b": b"2", "logs/A_B": b"3"}
    )
    capture = capture_of(run(tmp_path, "site.wacz"))
    logs = capture / "data/raw/warc/site.wacz/logs"
    assert sorted(path.read_bytes() for path in logs.iterdir()) == [b"1", b"2", b"3"]


# --- folders ------------------------------------------------------------------------------


def test_fr_imp_02_a_folder_is_one_capture(tmp_path: Path) -> None:
    folder = tmp_path / "crawl"
    (folder / "deep").mkdir(parents=True)
    one = write_warc(folder / "site.warc.gz", lambda w: (w.response("/1", "<title>1"), w)[1])
    write_warc(folder / "deep/SITE.warc.gz", lambda w: (w.response("/2", "<title>2"), w)[1])
    write_wacz(folder / "site.wacz")
    (folder / "crawl.log").write_text("not an archive", encoding="utf-8")
    (folder / "link.warc.gz").symlink_to(folder / "site.warc.gz")
    result = run(tmp_path, "crawl")
    capture = capture_of(result)
    names = {path.name for path in (capture / "data/web/archive").iterdir()}
    # the names of two files that differ in the case only are one on some disks
    assert names == {"SITE.warc.gz", "site-1.warc.gz", "data.warc.gz"}
    assert (capture / "data/web/archive/site-1.warc.gz").read_bytes() == one.data
    found = titles(capture)
    assert found[f"{SITE}/1"] == "1"
    assert found[f"{SITE}/2"] == "2"
    assert found[f"{SITE}/a"] == "Title of the browser"
    assert f"{SITE}/" not in found  # the list of the WACZ leaves it out


def test_fr_imp_02_other_forms_make_the_capture_partial(tmp_path: Path) -> None:
    folder = tmp_path / "crawl"
    folder.mkdir()
    write_warc(folder / "site.warc.gz")
    (folder / "old.arc.gz").write_bytes(b"x")
    (folder / "new.warc.zst").write_bytes(b"x")
    result = run(tmp_path, "crawl")
    capture = capture_of(result, 3)
    assert coverage(result)["skipped"] == [{"reason": "format", "count": 2}]
    log = (capture / "data/logs/damaged.tsv").read_text(encoding="utf-8")
    assert "new.warc.zst\t\t\tformat" in log
    assert titles(capture) == SITE_PAGES


def test_fr_imp_02_what_is_no_web_archive_is_refused(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("WARC", encoding="utf-8")
    (tmp_path / "old.arc.gz").write_bytes(b"x")
    (tmp_path / "empty.warc.gz").write_bytes(b"")
    (tmp_path / "broken.wacz").write_bytes(b"PK\x03\x04 broken")
    (tmp_path / "nothing").mkdir()
    for name, code in {
        "notes.txt": 2,
        "old.arc.gz": 2,
        "nothing": 2,
        "missing.warc.gz": 8,
        "empty.warc.gz": 5,
        "broken.wacz": 5,
    }.items():
        result = run(tmp_path, name)
        assert (name, result.exit_code) == (name, code)
        assert result.capture_dir is None, name


def test_fr_imp_02_a_file_is_known_by_its_content(tmp_path: Path) -> None:
    write_warc(tmp_path / "one.gz")
    write_plain(tmp_path / "two.bin")
    write_wacz(tmp_path / "three.zip")
    write_xz(tmp_path / "four.xz")
    (tmp_path / "five.xz").write_bytes(lzma.compress(b"something else"))
    kinds = {
        name: [source.kind for source in find_sources(tmp_path / name)]
        for name in ("one.gz", "two.bin", "three.zip", "four.xz", "five.xz")
    }
    assert kinds == {
        "one.gz": ["warc"],
        "two.bin": ["warc"],
        "three.zip": ["wacz"],
        "four.xz": ["warc"],
        "five.xz": [],
    }
    assert titles(capture_of(run(tmp_path, "one.gz"))) == SITE_PAGES


# --- the run ------------------------------------------------------------------------------


def test_fr_job_06_an_import_goes_on_with_the_next_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "crawl"
    folder.mkdir()
    write_warc(folder / "1.warc.gz", lambda w: (w.response("/1", "<title>1"), w)[1])
    write_warc(folder / "2.warc.gz", lambda w: (w.response("/2", "<title>2"), w)[1])
    real = importer.WarcImport._import_file
    read: list[str] = []

    def once(self: Any, source: Any, *args: Any) -> None:
        read.append(source.name)
        if read == ["1.warc.gz", "2.warc.gz"]:
            raise StorageUnavailable("the disk is gone")
        real(self, source, *args)

    monkeypatch.setattr(importer.WarcImport, "_import_file", once)
    assert run(tmp_path, "crawl").exit_code == 8
    capture = capture_of(run(tmp_path, "crawl"))
    assert read == ["1.warc.gz", "2.warc.gz", "2.warc.gz"]
    assert titles(capture) == {f"{SITE}/1": "1", f"{SITE}/2": "2"}
    assert len(index(capture)) == 2


def test_fr_job_09_a_full_disk_is_told_before_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_warc(tmp_path / "site.warc.gz")
    write_wacz(tmp_path / "site.wacz", others={"logs/zeros": bytes(50_000)})
    usage = shutil.disk_usage(tmp_path)._replace(free=importer.SPACE_MARGIN + 100)
    monkeypatch.setattr(importer.shutil, "disk_usage", lambda _: usage)
    for name in ("site.warc.gz", "site.wacz"):
        result = run(tmp_path, name)
        assert result.exit_code == 2
        assert "FR-JOB-09" in str(result.message)


def test_fr_str_07_a_dry_run_names_the_files(tmp_path: Path) -> None:
    write_wacz(tmp_path / "site.wacz")
    result = run(tmp_path, "site.wacz", dry_run=True)
    assert result.plan is not None
    assert result.plan["estimate"]["pages"] == 2
    assert result.plan["sources"] == [
        {"name": "site.wacz", "bytes": (tmp_path / "site.wacz").stat().st_size}
    ]
    write_warc(tmp_path / "site.warc.gz")
    result = run(tmp_path, "site.warc.gz", dry_run=True)
    assert result.plan is not None
    assert result.plan["estimate"]["pages"] is None


def test_fr_ver_02_a_second_import_finds_no_changes(tmp_path: Path) -> None:
    write_warc(tmp_path / "site.warc.gz")
    capture_of(run(tmp_path, "site.warc.gz"))
    again = run(tmp_path, "site.warc.gz")
    capture_of(again)
    assert again.changes is not None
    assert not any(again.changes.values()), again.changes


@pytest.mark.parametrize("part", [0.2, 0.5, 0.8])
def test_a_scan_tells_damage_of_any_place(tmp_path: Path, part: float) -> None:
    """Whatever record is broken, all others are found, each where it begins."""
    warc = site(Warc())
    path = tmp_path / "site.warc.gz"
    starts = [*warc.starts, len(warc.data)]
    for broken in range(len(warc.starts)):
        data = bytearray(warc.data)
        at = starts[broken] + int((starts[broken + 1] - starts[broken]) * part)
        data[at : at + 8] = bytes(8)
        path.write_bytes(data)
        with path.open("rb") as file:
            found = list(scan(file))
        assert any(isinstance(one, Damage) for one in found), broken
        places = [one.offset for one in found if not isinstance(one, Damage)]
        assert set(warc.starts) - {warc.starts[broken]} <= set(places) <= set(warc.starts), broken
        assert places == sorted(set(places)), broken


def test_an_xz_file_of_several_parts_is_read_to_its_end() -> None:
    parts = [b"one" * 5000, b"", b"three" * 30000]
    packed = b"".join(lzma.compress(part) + bytes(4) for part in parts)
    content = Unxz(io.BytesIO(packed))
    assert io.BufferedReader(content, 1000).read() == b"".join(parts)
    assert not content.problem
    content = Unxz(io.BytesIO(packed + b"more"))
    assert io.BufferedReader(content).read() == b"".join(parts)
    assert content.problem


def test_a_gzip_file_of_several_parts_is_read_to_its_end() -> None:
    parts = [b"one" * 5000, b"", b"three" * 30000]
    packed = b"".join(gzip.compress(part) for part in parts)
    for ending, broken in ((b"", False), (bytes(600), False), (b"more", True)):
        content = Unpacked(io.BytesIO(packed + ending))
        assert io.BufferedReader(content, 1000).read() == b"".join(parts)
        assert content.broken is broken
    content = Unpacked(io.BytesIO(packed[:-10]))
    found = io.BufferedReader(content).read()
    assert b"".join(parts).startswith(found) and len(found) > 15000
    assert content.broken
