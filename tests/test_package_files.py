"""The files of a package, its job log and the records of its WARC files in the core
(FR-VIEW-60, FR-VIEW-61, ADR-0044)."""

from __future__ import annotations

import gzip
import hashlib
import json
import shutil
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from maruvan_core import package_files, records
from maruvan_core.errors import MaruvanError, UsageError
from maruvan_core.opened import CaptureClosed
from maruvan_core.package_files import PackageFiles
from maruvan_core.records import Records
from maruvan_core.storage import Storage
from package_fixture import ENTITIES, FILM, LOG, NOTES, PAGE, SITE, WARC, Package
from windows import make_link


@pytest.fixture(scope="module")
def made() -> Package:
    return Package(150)


@pytest.fixture(scope="module")
def saved(tmp_path_factory: pytest.TempPathFactory, made: Package) -> Path:
    return made.write(tmp_path_factory.mktemp("package") / "storage")


@pytest.fixture
def opened(tmp_path: Path) -> Iterator[Callable[[Path], PackageFiles]]:
    kept: list[PackageFiles] = []

    def make(capture: Path) -> PackageFiles:
        kept.append(PackageFiles(capture, Storage(tmp_path / "storage")))
        return kept[-1]

    yield make
    for one in kept:
        one.close()


@pytest.fixture
def package(saved: Path, opened: Callable[[Path], PackageFiles]) -> PackageFiles:
    return opened(saved)


@pytest.fixture
def warc(package: PackageFiles) -> Records:
    found = package.records(WARC)
    assert found is not None
    return found


@pytest.fixture
def copy(saved: Path, tmp_path: Path) -> Path:
    """A package that the test may change."""
    return Path(shutil.copytree(saved, tmp_path / "copy"))


def names(page: dict[str, Any] | None) -> list[str]:
    assert page is not None
    return [entry["name"] for entry in page["entries"]]


def item(package: PackageFiles, path: str) -> dict[str, Any]:
    found = package.item(path)
    assert found is not None
    return found


# --- the files ------------------------------------------------------------------------------


def test_fr_view_60_every_file_with_its_purpose_and_size(
    package: PackageFiles, saved: Path
) -> None:
    about = package.about()
    on_disk = [path for path in saved.rglob("*") if path.is_file()]
    assert about["files"] == about["saved"] == len(on_disk)
    assert about["bytes"] == sum(path.stat().st_size for path in on_disk)
    assert [(one["id"], one["role"]) for one in about["main"]] == [
        ("maruvan.json", "manifest"), ("project.yaml", "project"), (LOG, "job_log"),
    ]  # fmt: skip
    top = package.page(folder="")
    assert names(top) == [
        "data", "bagit.txt", "manifest-sha256.txt", "maruvan.json", "project.yaml",
        "tagmanifest-sha256.txt",
    ]  # fmt: skip
    assert names(package.page(folder="data")) == ["files", "logs", "normalized", "raw", "web"]
    found = {path: item(package, path) for path in (WARC, LOG, NOTES, FILM, ENTITIES)}
    assert {path: one["role"] for path, one in found.items()} == {
        WARC: "warc", LOG: "job_log", NOTES: "raw", FILM: "file", ENTITIES: "normalized",
    }  # fmt: skip
    assert found[ENTITIES]["format"] == "urn:maruvan:schema:entity:1.0"
    assert all(one["size"] == (saved / path).stat().st_size for path, one in found.items())
    assert names(package.page(query="maruvan")) == ["maruvan.json", "maruvan.jsonl"]


def test_fr_view_60_a_file_is_compared_with_the_manifest(
    copy: Path, opened: Callable[[Path], PackageFiles], monkeypatch: pytest.MonkeyPatch
) -> None:
    (copy / FILM).write_bytes(b"\x00\x02film" * 10)  # other bytes, the same size
    (copy / NOTES).write_bytes(b"short")
    (copy / WARC).unlink()
    (copy / "data/raw/late.txt").write_text("came later")
    (copy / "data/raw/._late.txt").write_bytes(b"\x00\x05\x16\x07 macOS writes it on ExFAT")
    package = opened(copy)
    good = item(package, "maruvan.json")
    expected = hashlib.sha256((copy / "maruvan.json").read_bytes()).hexdigest()
    assert (good["sha256"], good["match"], good["state"]) == (expected, True, "saved")
    changed = item(package, FILM)
    assert (changed["match"], changed["differs"]) == (False, True)
    shorter = item(package, NOTES)
    assert (shorter["match"], shorter["listed_size"], shorter["size"]) == (False, 34, 5)
    # the size alone is known for the list too
    page = package.page(folder="data/raw")
    assert page is not None
    assert [(one["name"], one["state"], one["differs"]) for one in page["entries"]] == [
        ("late.txt", "extra", False), ("notes.md", "saved", True),
    ]  # fmt: skip
    lost = item(package, WARC)
    assert (lost["state"], lost["match"], lost["preview"]) == ("lost", None, "none")
    assert package.records(WARC) is None
    late = item(package, "data/raw/late.txt")
    assert (late["state"], late["sha256"], late["match"]) == ("extra", None, None)
    monkeypatch.setattr(package_files, "CHECK_BYTES", 10)
    assert item(package, FILM)["match"] is None  # maruvan verify is for large files


def test_fr_view_60_what_shows_a_file(package: PackageFiles) -> None:
    for path, preview in (
        ("maruvan.json", "text"), ("project.yaml", "text"), (LOG, "log"), (WARC, "records"),
        (ENTITIES, "text"), (NOTES, "markdown"), (FILM, "none"),
    ):  # fmt: skip
        assert item(package, path)["preview"] == preview, path
    content = package.content(ENTITIES)  # a compressed text is read as the text
    assert content is not None
    assert json.loads(content["text"])["title"] == "Маяк"
    found = package.file("bagit.txt")
    assert found is not None and found[0].name == "bagit.txt"


def test_a_damaged_compressed_text_shows_its_beginning(
    copy: Path, opened: Callable[[Path], PackageFiles]
) -> None:
    source = copy / ENTITIES
    source.write_bytes(source.read_bytes()[:-20])
    package = opened(copy)
    content = package.content(ENTITIES)
    assert content is not None and content["cut"] is True
    source.write_bytes(b"\x1f\x8bnothing that anybody can read")
    assert item(package, ENTITIES)["preview"] == "none"


def test_a_package_opens_without_its_entities_and_manifests(
    copy: Path, opened: Callable[[Path], PackageFiles]
) -> None:
    for name in (ENTITIES, "manifest-sha256.txt", "tagmanifest-sha256.txt", LOG):
        (copy / name).unlink()
    package = opened(copy)
    notes = item(package, NOTES)  # maruvan.json has the checksums too
    assert (notes["state"], notes["match"]) == ("saved", True)
    assert item(package, ENTITIES)["state"] == "lost"
    assert package.log() is None
    assert [one["id"] for one in package.about()["main"]] == ["maruvan.json", "project.yaml"]


def test_nfr_sec_02_a_manifest_names_no_file_outside_the_package(
    copy: Path, opened: Callable[[Path], PackageFiles]
) -> None:
    (copy.parent / "secret.txt").write_text("secret")
    make_link(copy / "data/raw/link.txt", copy.parent / "secret.txt")
    manifest = json.loads((copy / "maruvan.json").read_text())
    for path in ("../secret.txt", "data/../../secret.txt", "/etc/passwd", "secret.txt"):
        manifest["artifacts"].append({"path": path, "role": "file", "bytes": 6})
        with (copy / "manifest-sha256.txt").open("a") as fh:
            fh.write(f"{'0' * 64}  {path}\n")
    (copy / "maruvan.json").write_text(json.dumps(manifest))
    package = opened(copy)
    for path in ("../secret.txt", "data/../../secret.txt", "/etc/passwd", "data/raw/link.txt"):
        assert package.file(path) is None, path
        assert package.records(path) is None, path
    assert package.file("secret.txt") is None


# --- the job log ----------------------------------------------------------------------------


def test_fr_view_60_the_job_log_in_parts(package: PackageFiles) -> None:
    log = package.log()
    assert log is not None
    assert log["counts"] == {"all": 305, "messages": 5, "problems": 2}
    assert (log["total"], len(log["events"])) == (305, 100)
    messages = package.log(part="messages")
    assert messages is not None
    assert [one["message"] for one in messages["events"]] == [
        "crawling the lighthouse", None, "the lamp is out", "the door is closed", "{cut",
    ]  # fmt: skip
    assert messages["events"][1]["data"] == {"state": "running"}
    problems = package.log(part="problems", offset=1)
    assert problems is not None
    assert [one["data"] for one in problems["events"]] == [{"data": {"status": 403}}]
    last = package.log(offset=300, limit=2)
    assert last is not None
    assert [one["seq"] for one in last["events"]] == [301, 302]


# --- the records ----------------------------------------------------------------------------


def test_fr_view_61_the_list_of_records(warc: Records, made: Package) -> None:
    page = warc.page(limit=3)
    assert (page["total"], page["damaged"]) == (made.count, False)
    assert page["types"] == {
        "response": 158, "warcinfo": 1, "resource": 1, "request": 1, "revisit": 1, "metadata": 1,
    }  # fmt: skip
    info, answer, request = page["records"]
    assert (info["type"], info["url"], info["record"]) == ("warcinfo", None, made.ids["info"])
    assert (answer["status"], answer["mime"], answer["method"]) == (200, "text/html", None)
    assert answer["size"] == len(PAGE.encode("cp1251"))
    assert (request["method"], request["status"], request["size"]) == ("GET", None, 0)
    assert [one["url"] for one in warc.page(offset=162)["records"]] == [f"{SITE}/plain/149"]


def test_fr_view_61_records_are_found_by_address_and_type(warc: Records) -> None:
    def found(**query: Any) -> list[str]:
        return [one["url"].removeprefix(SITE) for one in warc.page(**query)["records"]]

    assert found(query="PLAIN 14", limit=3) == ["/plain/14", "/plain/114", "/plain/140"]
    assert found(query="маяк") == ["/api?q=%D0%BC%D0%B0%D1%8F%D0%BA"]
    assert found(kind="request") == ["/"]
    assert found(query="index", kind="request") == []


def test_fr_view_61_one_record_with_its_headers(warc: Records, made: Package) -> None:
    record = warc.item(made.ids["page"])
    assert record is not None
    assert record["http_line"] == "HTTP/1.1 200 OK"
    assert [(one["name"], one["value"]) for one in record["http_headers"]][1:] == [
        ("Set-Cookie", "a=1"), ("Set-Cookie", "b=2"),
    ]  # fmt: skip
    assert {"name": "WARC-Type", "value": "response"} in record["headers"]
    assert [one["type"] for one in record["related"]] == ["request"]
    assert (record["place"], record["previous"]["type"], record["next"]["type"]) == (
        1, "warcinfo", "request",
    )  # fmt: skip
    request = warc.item(made.ids["request"])
    assert request is not None
    assert request["http_line"] == "GET / HTTP/1.1"
    assert [one["record"] for one in request["related"]] == [made.ids["page"]]
    # as raw_ref of entities name a record
    for locator in (f"<{made.ids['page']}>", f"offset:{record['offset']}"):
        same = warc.item(locator)
        assert same is not None and same["record"] == made.ids["page"], locator
    for nothing in ("urn:uuid:nothing", "offset:1", "offset:x", "offset:", "", "<>"):
        assert warc.item(nothing) is None, nothing
        assert warc.content(nothing) is None and warc.payload(nothing) is None


def test_the_next_record_is_that_of_the_list(warc: Records, made: Package) -> None:
    record = warc.item(made.ids["page"], kind="response")
    assert record is not None
    assert (record["place"], record["previous"]) == (0, None)
    assert record["next"]["record"] == made.ids["json"]


def test_fr_view_61_the_content_of_a_record(warc: Records, made: Package) -> None:
    def text(name: str) -> str:
        found = warc.content(made.ids[name])
        assert found is not None
        return str(found["text"])

    assert text("page") == PAGE  # the source of a page, as data, in its own encoding
    assert text("json") == '{\n  "b": [\n    "о"\n  ]\n}'
    assert text("packed") == "Сжатый текст\n"
    previews = {name: (warc.item(made.ids[name]) or {})["preview"] for name in made.ids}
    assert {name: kind for name, kind in previews.items() if not name.isdigit()} == {
        "info": "text", "page": "text", "request": "none", "json": "text", "packed": "text",
        "swells": "text", "program": "none",
        "picture": "image", "pdf": "pdf", "gone": "text", "revisit": "none", "film": "text",
        "hostile": "text",
    }  # fmt: skip


def test_fr_view_61_a_content_as_a_file(warc: Records, made: Package) -> None:
    path, mime, name = warc.payload(made.ids["packed"]) or (None, "", "")
    assert path is not None and path.read_text(encoding="utf-8") == "Сжатый текст\n"
    assert (mime, name) == ("text/plain", "words.txt")
    names = {
        one: (warc.payload(made.ids[one]) or (None, "", ""))[2]
        for one in ("page", "picture", "pdf", "program", "hostile")
    }
    assert names == {
        "page": "record.html", "picture": "_lamp.png", "pdf": "plan.pdf", "program": "setup.exe",
        "hostile": "alert(1).txt",
    }  # fmt: skip
    assert (warc.item(made.ids["program"]) or {})["program"] is True
    hostile = warc.item(made.ids["hostile"])
    assert hostile is not None and hostile["program"] is False
    assert (hostile["url"], hostile["address"]) == ("javascript:alert(1)", None)
    # a few of them are kept
    assert len(list(warc.workdir.glob("payload-*"))) == records.KEPT_PAYLOADS
    assert not path.exists()


def test_a_content_that_grows_too_much_is_not_unpacked(
    warc: Records, made: Package, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(records, "MAX_UNPACKED", 5000)
    with pytest.raises(MaruvanError, match="too large"):
        warc.payload(made.ids["swells"])
    monkeypatch.setattr(records, "MAX_UNPACKED", 5)  # what is not compressed has no limit
    assert warc.payload(made.ids["pdf"]) is not None


def test_fr_view_61_a_record_without_its_content_says_where_it_is(
    warc: Records, made: Package
) -> None:
    film = warc.item(made.ids["film"])
    assert film is not None
    assert (film["stored_at"], film["status"]) == (FILM, 200)
    again = warc.item(made.ids["revisit"])
    assert again is not None
    assert again["same_as"]["url"] == f"{SITE}/"
    assert again["same_as"]["record"]["record"] == made.ids["page"]


@pytest.mark.parametrize("damage", ["cut", "rubbish", "end", "text", "empty"])
def test_a_damaged_warc_file_shows_what_can_be_read(
    copy: Path, opened: Callable[[Path], PackageFiles], damage: str, made: Package
) -> None:
    data = (copy / WARC).read_bytes()
    broken = {
        "cut": data[: len(data) // 2],
        "rubbish": data[:4000] + b"\x00" * 300 + data[4300:],
        "end": data[:-9],
        "text": b"not a WARC file\n" * 9,
        "empty": b"",
    }[damage]
    (copy / WARC).write_bytes(broken)
    found = opened(copy).records(WARC)
    assert found is not None
    page = found.page(limit=100)
    assert page["damaged"] is (damage != "empty")
    if damage in ("text", "empty"):
        assert page["total"] == 0
    else:
        assert 0 < page["total"] < made.count + 1
        assert found.item(made.ids["page"]) is not None


def test_every_cut_of_a_warc_file_is_noticed(tmp_path: Path) -> None:
    packed = Package(1).stream.getvalue()
    for name, data in (("a.warc", gzip.decompress(packed)), ("b.warc.gz", packed)):
        source = tmp_path / name
        for cut in (0, 1, 5, 9, 150, 200, 300, 420, 600):
            source.write_bytes(data[: len(data) - cut])
            found = Records(source, tmp_path / f"{name}-{cut}", lambda: False)
            # the last bytes of a file that is not compressed are an empty line
            assert found.damaged is (cut > (1 if name == "a.warc" else 0)), (name, cut)
            assert found.page()["total"] > 10
            found.close()


def test_only_a_few_warc_files_are_open(copy: Path, opened: Callable[[Path], PackageFiles]) -> None:
    for n in range(package_files.KEPT):
        shutil.copy(copy / WARC, copy / f"data/web/archive/{n}.warc.gz")
    package = opened(copy)
    first = package.records(WARC)
    assert first is not None and package.records(WARC) is first
    for n in range(package_files.KEPT):
        assert package.records(f"data/web/archive/{n}.warc.gz") is not None
    with pytest.raises(CaptureClosed):  # the server asks again then
        first.page()
    again = package.records(WARC)
    assert again is not None and again.page()["total"] == again.page()["total"]
    with pytest.raises(UsageError):
        package.records(NOTES)


def test_a_closed_package_leaves_nothing(saved: Path, tmp_path: Path) -> None:
    package = PackageFiles(saved, Storage(tmp_path))
    found = package.records(WARC)
    assert found is not None and package.log() is not None
    package.close()
    assert not package.workdir.exists()
    for ask in (package.about, package.log, found.page, lambda: package.records(LOG)):
        with pytest.raises((CaptureClosed, UsageError)):
            ask()


def test_nfr_perf_01_a_big_warc_file(tmp_path: Path) -> None:
    made = Package(20_000)
    package = PackageFiles(made.write(tmp_path / "storage"), Storage(tmp_path / "storage"))
    try:
        began = time.monotonic()
        found = package.records(WARC)
        assert time.monotonic() - began < 10
        assert found is not None
        began = time.monotonic()
        assert found.page(offset=15_000)["total"] == made.count
        assert found.page(query="plain 1999")["total"] == 12
        assert found.item(f"<{made.ids[str(made.count)]}>") is not None
        assert time.monotonic() - began < 1
    finally:
        package.close()
