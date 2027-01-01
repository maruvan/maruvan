"""Strategy ``import.mirror``: websites that HTTrack and wget saved (FR-IMP-07, ADR-0065)."""

from __future__ import annotations

import gzip
import json
import os
import shutil
from pathlib import Path
from typing import Any

import bagit
import pytest

from maruvan_core.errors import StorageUnavailable
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.view import export_view
from maruvan_strategies.mirror.addresses import address_of
from maruvan_strategies.mirror.httrack import mirrored_from, read_cache
from maruvan_strategies.mirror.survey import mime_of
from maruvan_strategies.tool_output import copies
from mirror_fixture import (
    ENTRIES,
    FILES,
    HOST,
    PDF,
    SECRET,
    SITE,
    WGET,
    cache_zip,
    httrack_mirror,
    saved_page,
    write_files,
)

RAW = "data/raw/mirror"
PAGES = {
    f"{SITE}/": "Главная",
    f"{SITE}/news/?p=2": "Новости",
    f"{SITE}/old.php": "Старое",
}


def run(tmp_path: Path, path: str | Path, url: str = "", **kwargs: Any) -> RunResult:
    project = tmp_path / "mirror.yaml"
    project.write_text(
        'maruvan: "1.1"\nkind: project\nname: mirror\ntitle: A mirror\n'
        f"description: A website of files.\ntarget:\n  path: {json.dumps(str(path))}\n"
        + (f"  url: {url}\n" if url else "")
        + "strategy:\n  id: import.mirror\n",
        encoding="utf-8",
    )
    kwargs.setdefault("events", Emitter())
    return run_project(RunRequest(path=project, storage_root=tmp_path / "storage", **kwargs))


def capture_of(result: RunResult, code: int = 0) -> Path:
    assert result.exit_code == code, result.message
    assert result.capture_dir is not None
    return result.capture_dir


def rows(capture: Path) -> dict[str, dict[str, Any]]:
    lines = (capture / RAW / "files.jsonl").read_text(encoding="utf-8").splitlines()
    return {row["source"]: row for row in map(json.loads, lines)}


def about(capture: Path) -> dict[str, Any]:
    found: dict[str, Any] = json.loads((capture / RAW / "mirror.json").read_text(encoding="utf-8"))
    return found


def entities(capture: Path, kind: str) -> dict[str, dict[str, Any]]:
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        found = [json.loads(line) for line in fh]
    counted = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))["stats"]
    for name in ("page", "file"):
        assert sum(one["kind"] == name for one in found) == counted["entities"].get(name, 0), name
    return {one["native_id"]: one for one in found if one["kind"] == kind}


def titles(capture: Path) -> dict[str, str]:
    return {url: one["title"] for url, one in entities(capture, "page").items()}


def told() -> tuple[Emitter, list[str]]:
    found: list[str] = []

    def note(event: dict[str, Any]) -> None:
        if event.get("type") == "warning" or event.get("level") == "warning":
            found.append(str(event.get("message")))

    return Emitter(note), found


# --- HTTrack --------------------------------------------------------------------------------------


def test_fr_imp_07_a_mirror_of_httrack(tmp_path: Path) -> None:
    mirror = httrack_mirror(tmp_path / "herons")
    capture = capture_of(run(tmp_path, "herons"))
    assert titles(capture) == PAGES
    page = entities(capture, "page")[f"{SITE}/old.php"]
    assert page["text"] == "Кириллица"  # the charset is known from the answer of the server
    assert page["lang"] == "ru"
    assert page["file"]["path"] == f"data/files/{HOST}/old.html"
    assert page["extra"] == {
        "mime": "text/html",
        "path": f"{HOST}/old.html",
        "address_from": "cache",
        "status": 200,
        "modified": "2022-02-12T13:42:11Z",
        "recorded_at": "2022-02-12T13:42:11Z",
    }
    [document] = entities(capture, "file").values()
    assert (document["url"], document["title"]) == (f"{SITE}/docs/report.pdf", "report.pdf")
    assert document["created_at"] == "2022-02-12T13:42:11Z"
    assert (capture / document["file"]["path"]).read_bytes() == PDF
    for name, content in FILES.items():
        if name not in ("cookies.txt", "hts-log.txt"):
            assert (capture / "data/files" / name).read_bytes() == content, name
    original = (mirror / "hts-cache/new.zip").read_bytes()
    assert (capture / RAW / "new.zip").read_bytes() == original
    bagit.Bag(str(capture)).validate()


def test_nfr_sec_cookies_and_command_lines_stay_outside(tmp_path: Path) -> None:
    httrack_mirror(tmp_path / "herons")
    write_files(tmp_path / "wget", WGET)
    for name in ("herons", "wget"):
        capture = capture_of(run(tmp_path, name))
        for path in capture.rglob("*"):
            if path.is_file():
                assert SECRET.encode() not in path.read_bytes(), path
        assert "cookies.txt" in about(capture)["left_out"]


def test_fr_imp_07_what_httrack_says_of_the_mirror(tmp_path: Path) -> None:
    httrack_mirror(tmp_path / "herons")
    (tmp_path / "herons/hts-in_progress.lock").touch()
    (tmp_path / "herons" / HOST / "img/logo.png").unlink()
    events, said = told()
    result = run(tmp_path, "herons", events=events)
    capture = capture_of(result)
    found = about(capture)
    assert (found["tool"], found["version"]) == ("httrack", "3.49-4")
    assert found["launched"] == "Sat, 12 Feb 2022 13:42:11"
    assert found["urls"] == [f"{SITE}/"]
    assert found["cache"] == {
        "file": "new.zip",
        "addresses": len(ENTRIES),
        "failed": 2,
        "missing": [f"{SITE}/img/logo.png"],
    }
    assert [line.split(":")[0] for line in said] == [
        "HTTrack did not finish this mirror",
        "addresses that HTTrack could not save",
        "files that HTTrack saved and the folder does not have",
    ]
    assert result.manifest is not None
    assert result.manifest["coverage"]["addresses"] == {"cache": 5}


def test_fr_imp_07_pages_of_httrack_and_errors_are_no_entities(tmp_path: Path) -> None:
    httrack_mirror(tmp_path / "herons")
    capture = capture_of(run(tmp_path, "herons"))
    found = rows(capture)
    own = ("index.html", "backblue.gif", "fade.gif", f"{HOST}/moved.html")
    assert {name for name, row in found.items() if row["role"] == "tool"} == set(own)
    assert found[f"{HOST}/gone.html"]["status"] == 404
    assert f"{SITE}/gone.html" not in titles(capture)


@pytest.mark.parametrize("before", ["", "C:/My Web Sites/herons/", "/home/ann/web/herons/"])
def test_fr_imp_07_the_cache_may_name_folders_of_another_computer(
    tmp_path: Path, before: str
) -> None:
    httrack_mirror(tmp_path / "herons", before=before)
    capture = capture_of(run(tmp_path, "herons"))
    assert titles(capture) == PAGES
    assert {row.get("address_from") for row in rows(capture).values()} == {"cache", None}


def test_fr_imp_07_a_cache_that_cannot_be_read(tmp_path: Path) -> None:
    """Then ``new.txt`` says the addresses, then the comments in the pages, then the names."""
    mirror = httrack_mirror(tmp_path / "herons")
    whole = (mirror / "hts-cache/new.zip").read_bytes()
    (mirror / "hts-cache/new.zip").write_bytes(whole[:-60])
    events, said = told()
    capture = capture_of(run(tmp_path, "herons", events=events))
    assert any("come from new.txt" in line for line in said), said
    assert about(capture)["cache"]["file"] == "new.txt"
    assert titles(capture) == PAGES
    shutil.rmtree(mirror / "hts-cache")
    events, said = told()
    capture = capture_of(run(tmp_path, "herons", events=events))
    assert any("no list of addresses" in line for line in said), said
    found = {row["source"]: row.get("address_from") for row in rows(capture).values()}
    assert found[f"{HOST}/news/index2d3f.html"] == "page"
    assert found[f"{HOST}/docs/report.pdf"] == "path"
    # nobody says that the site had https, unless the project does
    wanted = {url.replace("https:", "http:"): title for url, title in PAGES.items()}
    assert titles(capture) == wanted | {f"http://{HOST}/gone.html": "404 Not Found"}
    capture = capture_of(run(tmp_path, "herons", url=f"{SITE}/"))
    assert PAGES.items() <= titles(capture).items()


def test_fr_imp_07_an_address_with_a_login_is_told_and_masked(tmp_path: Path) -> None:
    mirror = write_files(tmp_path / "herons", {f"{HOST}/index.html": b"<title>Home</title>"})
    data = cache_zip([("/", 200, "text/html", "index.html")], addr=f"ann:{SECRET}@{HOST}")
    write_files(mirror, {"hts-cache/new.zip": data})
    events, said = told()
    capture = capture_of(run(tmp_path, "herons", events=events))
    assert any("addresses with a login" in line for line in said), said
    [page] = entities(capture, "page").values()
    assert SECRET not in page["url"] and HOST in page["url"]
    assert SECRET not in (capture / RAW / "files.jsonl").read_text(encoding="utf-8")


def test_the_comment_of_httrack() -> None:
    for address in ("example.org/a?b=1", "https://example.org/a"):
        assert mirrored_from(saved_page(address, "", "")) == (address, "2022-02-12T13:42:11Z")
    bare = b"<!-- Mirrored from example.org/ by HTTrack Website Copier/3.x [XR&CO] -->"
    assert mirrored_from(bare) == ("example.org/", None)
    assert mirrored_from(b"<!-- Mirrored from the original -->") is None


def test_a_cache_without_sense_is_no_error(tmp_path: Path) -> None:
    write_files(tmp_path, {"hts-cache/new.txt": b"\xff\xfe\t\t\n1\t2\t3\tx\n", "hts-log.txt": b""})
    assert read_cache(tmp_path) == ([], None)
    write_files(tmp_path, {"hts-cache/new.zip": cache_zip([])})
    assert read_cache(tmp_path) == ([], "new.zip")


# --- wget -----------------------------------------------------------------------------------------


def test_fr_imp_07_a_mirror_of_wget(tmp_path: Path) -> None:
    write_files(tmp_path / "web", WGET)
    capture = capture_of(run(tmp_path, "web", url=f"{SITE}/"))
    assert titles(capture) == {
        f"{SITE}/": "Herons",
        f"{SITE}/news/": "News",
        f"{SITE}/news/?p=2": "News, page 2",
        f"{SITE}/view.php": "View",
    }
    assert set(entities(capture, "file")) == {f"{SITE}/docs/r.pdf"}
    found = rows(capture)
    original = found[f"{HOST}/index.html.orig"]
    assert (original["role"], original["url"]) == ("original", f"{SITE}/")
    assert found["cdn.example.net:8080/a.js"]["url"] == "http://cdn.example.net:8080/a.js"
    assert found[f"{HOST}/news/index.html?p=2.html"]["path"] == (
        f"data/files/{HOST}/news/index.html_p=2.html"
    )
    bagit.Bag(str(capture)).validate()


@pytest.mark.parametrize(
    ("path", "address"),
    [
        ("index.html", "/"),
        ("a/index.html?p=2", "/a/?p=2"),
        ("a/index.html@p=2", "/a/?p=2"),
        ("page?id=2&x=%2Fb.html", "/page?id=2&x=%2Fb"),
        ("about", "/about"),
        ("about.html", "/about.html"),
        ("view.aspx.html", "/view.aspx"),
        ("ann@example.org", "/ann@example.org"),
        ("Отчёт 1%2F2.pdf", "/%D0%9E%D1%82%D1%87%D1%91%D1%82%201%2F2.pdf"),
    ],
)
def test_the_address_of_a_name(path: str, address: str) -> None:
    assert address_of(HOST, path.split("/")) == f"http://{HOST}{address}"


def test_the_host_of_a_folder() -> None:
    assert address_of("example.org+8080", ["a"], "https") == "https://example.org:8080/a"
    assert address_of("пример.рф", ["index.html"]) == "http://xn--e1afmkfd.xn--p1ai/"


def test_the_type_of_a_file() -> None:
    assert mime_of("application/octet-stream", "pdf", PDF) == "application/pdf"
    assert mime_of(None, "", PDF) == "application/pdf"
    assert mime_of(None, "", b"\n <Title>x") == "text/html"
    assert mime_of(None, "html", b"plain words") == "text/html"
    assert mime_of(None, "pdf", b"<!DOCTYPE html><p>no such file") == "text/html"
    assert mime_of(None, "css", b"<!-- p {} -->") == "text/css"
    assert mime_of(None, "", b"words") is None


def test_fr_imp_07_a_folder_that_does_not_name_its_host(tmp_path: Path) -> None:
    """``wget -nH``, or a copy of the folder of one site."""
    site = {name.removeprefix(f"{HOST}/"): one for name, one in WGET.items() if HOST in name}
    write_files(tmp_path / HOST, site)
    assert titles(capture_of(run(tmp_path, HOST)))[f"http://{HOST}/news/"] == "News"
    write_files(tmp_path / "copy", site | {"notes.txt": b"Who made the copy."})
    capture = capture_of(run(tmp_path, "copy", url=f"{SITE}/"))
    assert titles(capture)[f"{SITE}/news/"] == "News"
    capture = capture_of(run(tmp_path, "copy"))
    page = entities(capture, "page")["news/index.html"]
    assert (page["url"], page["extra"]["address_from"]) == (None, None)
    assert entities(capture, "file")["notes.txt"]["title"] == "notes.txt"


# --- any mirror -----------------------------------------------------------------------------------


def test_fr_sto_12_two_names_that_become_one(tmp_path: Path) -> None:
    files = {
        f"{HOST}/a?b.html": b"<title>1",
        f"{HOST}/a_b.html": b"<title>2",
        f"{HOST}/con/aux.html": b"<title>3",
        f"{HOST}/c_/index.html": b"<title>4",
        f"{HOST}/c?": b"<title>5",
    }
    if os.name == "nt":
        pytest.skip("Windows has no such names")
    write_files(tmp_path / "web", files)
    capture = capture_of(run(tmp_path, "web"))
    found = rows(capture)
    places = {row["path"].casefold() for row in found.values()}
    assert len(places) == len(files)
    for name, content in files.items():
        assert (capture / found[name]["path"]).read_bytes() == content, name


def test_nfr_sec_links_are_not_followed(tmp_path: Path) -> None:
    write_files(tmp_path / "web", {f"{HOST}/index.html": b"<title>Home"})
    (tmp_path / "private.txt").write_text(SECRET, encoding="utf-8")
    try:
        (tmp_path / "web" / HOST / "a.txt").symlink_to(tmp_path / "private.txt")
        (tmp_path / "web" / HOST / "up").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("no links here")
    events, said = told()
    capture = capture_of(run(tmp_path, "web", events=events))
    assert set(rows(capture)) == {f"{HOST}/index.html"}
    assert said == ["links of the file system that are not followed: 2"]


def test_fr_imp_07_what_is_no_mirror_is_refused(tmp_path: Path) -> None:
    write_files(tmp_path / "words", {"a.txt": b"x"})
    (tmp_path / "file.zip").write_bytes(b"PK\x03\x04")
    for name in ("one", "two"):
        httrack_mirror(tmp_path / "several" / name)
    for name, text in {
        "words": "no mirror of a website",
        "file.zip": "unpacked",
        "several": "has 2 mirrors of HTTrack (one, two)",
    }.items():
        result = run(tmp_path, name)
        assert (name, result.exit_code, result.capture_dir) == (name, 2, None), result.message
        assert text in str(result.message)
    shutil.rmtree(tmp_path / "several/two")
    assert titles(capture_of(run(tmp_path, "several"))) == PAGES


def test_fr_job_06_an_import_goes_on_with_the_files_that_are_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(tmp_path / "web", WGET)
    real = copies.Copies.add
    asked: list[str] = []

    def once(self: Any, source: Path, local: str, *args: Any) -> Any:
        if local not in self.done:
            asked.append(local)
            if len(asked) == 4:
                raise StorageUnavailable("the disk is gone")
        return real(self, source, local, *args)

    monkeypatch.setattr(copies.Copies, "add", once)
    assert run(tmp_path, "web").exit_code == 8
    capture = capture_of(run(tmp_path, "web"))
    assert len(asked) == len(rows(capture)) + 1 and asked[3] == asked[4]
    bagit.Bag(str(capture)).validate()


def test_fr_job_09_a_full_disk_is_told_before_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(tmp_path / "web", WGET)
    usage = shutil.disk_usage(tmp_path)._replace(free=copies.SPACE_MARGIN + 100)
    monkeypatch.setattr(copies.shutil, "disk_usage", lambda _: usage)
    result = run(tmp_path, "web")
    assert result.exit_code == 2 and "FR-JOB-09" in str(result.message)


def test_fr_str_07_a_dry_run_counts_the_files(tmp_path: Path) -> None:
    httrack_mirror(tmp_path / "herons")
    plan = run(tmp_path, "herons", dry_run=True).plan
    assert plan is not None
    assert plan["site"] == f"{SITE}/"
    size = sum(
        len(one) for name, one in FILES.items() if name not in ("cookies.txt", "hts-log.txt")
    )
    found = plan["estimate"]
    assert (found["files"], found["pages"], found["bytes"]) == (10, 6, size)


def test_fr_ver_02_a_second_import_finds_no_changes(tmp_path: Path) -> None:
    httrack_mirror(tmp_path / "herons")
    capture_of(run(tmp_path, "herons"))
    again = run(tmp_path, "herons")
    capture_of(again)
    assert again.changes is not None and not any(again.changes.values()), again.changes


def test_fr_exp_05_the_view_leads_to_the_saved_files(tmp_path: Path) -> None:
    httrack_mirror(tmp_path / "herons")
    capture = capture_of(run(tmp_path, "herons"))
    export_view(capture, tmp_path / "view")
    [page] = (tmp_path / "view").glob("pages*.html")
    pages = page.read_text(encoding="utf-8")
    assert "Цапли озера" in pages and f"data/files/{HOST}/index.html" in pages
    assert (tmp_path / "view/data/files" / HOST / "index.html").is_file()
