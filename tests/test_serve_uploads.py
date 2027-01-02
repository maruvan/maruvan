"""Files that are dropped on the page (FR-UI-14, ADR-0073): what the server takes them for, the
copy of a web archive until its capture has all of it, packages, and what goes wrong."""

from __future__ import annotations

import json
import os
import socket
import time
import zipfile
from collections import namedtuple
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import maruvan_core.diskspace as diskspace
from http_server import serve
from maruvan_cli.serve import Interface
from maruvan_cli.serve import uploads as uploads_module
from maruvan_core.dropped import DROPPED, dropped_name
from maruvan_core.package_import import STAGING as IMPORTING
from maruvan_core.project import load_project
from test_package_import import Computer, rebuilt, write_project
from test_package_import import capture as capture_file
from test_serve import Answer, ask, finished, listening, send, wait_for
from warc_fixture import SITE, write_wacz, write_warc


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture
def storage(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture
def interface(storage: Path) -> Iterator[Interface]:
    with Interface(storage, verify_every=0) as running:
        yield running


def announce(interface: Interface, *files: tuple[str, int]) -> dict[str, Any]:
    body = {"files": [{"name": name, "bytes": size} for name, size in files]}
    status, document = ask(interface, "POST", "/uploads", body)
    assert status == 201, document
    return document


def put(interface: Interface, upload_id: str, data: bytes) -> Answer:
    headers = {
        "Authorization": f"Bearer {interface.server.token}",
        "Origin": interface.server.origin,
        "Content-Type": "application/gzip",
    }
    response, answer = send(interface, "PUT", f"/api/v1/uploads/{upload_id}", data, headers)
    return response.status, json.loads(answer)


def drop(interface: Interface, *files: Path | tuple[str, bytes]) -> list[dict[str, Any]]:
    """Send files as the page does."""
    given = [(f.name, f.read_bytes()) if isinstance(f, Path) else f for f in files]
    named = announce(interface, *((name, len(data)) for name, data in given))["files"]
    sent = []
    for one, (_, data) in zip(named, given, strict=True):
        status, document = put(interface, one["upload_id"], data)
        assert status == 200, document
        sent.append(document)
    return sent


def brought(
    interface: Interface, files: list[dict[str, Any]], *, together: bool = False
) -> list[dict[str, Any]]:
    """Import files that were sent; what became of them."""
    body = {"upload_ids": [one["upload_id"] for one in files], "together": together}
    status, started = ask(interface, "POST", "/imports", body)
    assert status == 202 and started["state"] == "running", started

    def done() -> list[dict[str, Any]] | None:
        document = ask(interface, "GET", f"/imports/{started['import_id']}")[1]
        return document["items"] if document["state"] == "done" else None

    return wait_for(done, "the import")


def saved(interface: Interface, item: dict[str, Any]) -> dict[str, Any]:
    """The finished capture of an imported web archive."""
    assert item["job_id"], item
    return finished(interface, item["job_id"])


def project_dir(storage: Path, name: str) -> Path:
    return storage / "collections/default/projects" / name


def nothing_left(storage: Path) -> bool:
    return not [
        *storage.glob(f"{uploads_module.STAGING}*"),
        *storage.glob(f"{IMPORTING}*"),
        *storage.glob(f"collections/*/projects/*/{DROPPED}"),
    ]


# --- lists of links -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("links.txt", f"# the lake\n{SITE}/a  # herons\n\n{SITE}/b\n{SITE}/a\n"),
        ("links.csv", f"title;url\nHerons;{SITE}/a\nOwls;{SITE}/b\n"),
        (
            "Bookmarks.HTML",
            "<!DOCTYPE NETSCAPE-Bookmark-file-1><DL>"
            f'<DT><A HREF="{SITE}/a" ICON="data:image/png;base64,{"A" * 2_000_000}">Herons</A>'
            f'<DT><A HREF="{SITE}/b">Owls</A><DT><A HREF="javascript:alert(1)">no</A></DL>',
        ),
    ],
)
def test_fr_ui_14_a_list_gives_its_links(
    interface: Interface, storage: Path, name: str, text: str
) -> None:
    (one,) = drop(interface, (name, text.encode()))
    assert (one["kind"], one["state"], one["error"]) == ("links", "used", None)
    assert one["links"] == [f"{SITE}/a", f"{SITE}/b"]
    assert nothing_left(storage)


def test_fr_ui_14_a_list_that_has_no_links_says_why(interface: Interface, storage: Path) -> None:
    empty, wrong, latin = drop(
        interface,
        ("empty.txt", b"# nothing yet\n"),
        ("table.csv", b"address,title\nhttps://example.org/,x\n"),
        ("latin.txt", "https://example.org/é".encode("latin-1")),
    )
    assert [one["error"]["code"] for one in (empty, wrong, latin)] == [
        "no_links",
        "bad_list",
        "bad_list",
    ]
    assert wrong["error"]["message"].startswith("table.csv has no 'url' column")
    assert str(storage) not in json.dumps([empty, wrong, latin])
    assert nothing_left(storage)


# --- before the files are sent --------------------------------------------------------------


def test_fr_ui_14_the_server_says_what_it_takes(interface: Interface) -> None:
    names = {
        "a.warc": "archive", "A.WARC.GZ": "archive", "a.warc.xz": "archive", "a.wacz": "archive",
        "a.zip": "package", "a.txt": "links", "a.htm": "links",
        "a.warc.zst": None, "a.arc.gz": None, "film.mp4": None, "a": None, "a.gz": None,
    }  # fmt: skip
    found = announce(interface, *((name, 10) for name in names))
    assert {one["name"]: one["kind"] for one in found["files"]} == names
    for one in found["files"]:
        code = None if one["kind"] else "unknown_file"
        assert (one["error"] and one["error"]["code"]) == code
    assert found["needed"] == 2 * 5 * 10 and found["fits"] is True
    (empty,) = announce(interface, ("a.warc", 0))["files"]
    assert empty["error"]["code"] == "empty_file"


def test_nfr_sec_05_a_name_is_no_path(interface: Interface, storage: Path) -> None:
    names = ("../../evil.warc", "..\\..\\evil.warc", "/etc/evil.warc", "a\0b.warc", ".warc")
    found = announce(interface, *((name, 4) for name in names))["files"]
    for one in found:
        assert "/" not in one["name"] and "\\" not in one["name"] and "\0" not in one["name"]
        status, _ = put(interface, one["upload_id"], b"WARC")
        assert status in (200, 409)
    assert not list(storage.parent.rglob("evil.warc*")) or all(
        path.parent.parent == storage for path in storage.parent.rglob("evil.warc*")
    )


def test_fr_job_09_files_that_do_not_fit(
    interface: Interface, storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MARUVAN_MIN_FREE_SPACE", "1000")
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(diskspace.shutil, "disk_usage", lambda _: usage(10**6, 0, 1500))
    found = announce(interface, ("a.warc", 400))
    assert (found["needed"], found["free"], found["fits"]) == (800, 500, False)
    assert announce(interface, ("a.warc", 200))["fits"] is True
    status, document = put(interface, announce(interface, ("b.warc", 600))["files"][0][
        "upload_id"
    ], b"x" * 600)  # fmt: skip
    assert (status, document["error"]["code"]) == (507, "no_space")
    assert nothing_left(storage)


# --- who may send, and a file that does not come whole ---------------------------------------


def test_nfr_sec_01_a_file_wants_the_token_the_host_and_the_origin(
    interface: Interface, storage: Path
) -> None:
    (one,) = announce(interface, ("a.warc", 4))["files"]
    path = f"/api/v1/uploads/{one['upload_id']}"
    good = {"Authorization": f"Bearer {interface.server.token}"}
    assert send(interface, "PUT", path, b"WARC")[0].status == 401
    wrong = {**good, "Origin": "https://example.org"}
    assert send(interface, "PUT", path, b"WARC", wrong)[0].status == 403
    assert send(interface, "PUT", path, b"WARC", {**good, "Host": "example.org"})[0].status == 421
    assert nothing_left(storage)
    assert send(interface, "PUT", path, b"WARC", good)[0].status == 200
    # a stranger is told so before the file comes, and no other request may be that long
    for method, place, token, answer in (
        ("PUT", path, "x", b"HTTP/1.1 401"),
        ("POST", "/api/v1/uploads", interface.server.token, b"HTTP/1.1 413"),
    ):
        with socket.create_connection(("127.0.0.1", interface.server.server_port), 10) as page:
            page.sendall(
                f"{method} {place} HTTP/1.1\r\nHost: 127.0.0.1:{interface.server.server_port}\r\n"
                f"Authorization: Bearer {token}\r\nContent-Length: 9000000\r\n\r\n".encode()
            )
            assert b"".join(iter(lambda p=page: p.recv(4096), b"")).startswith(answer)


def test_fr_ui_14_a_file_that_broke_off_is_sent_again(interface: Interface, storage: Path) -> None:
    (one,) = announce(interface, ("a.warc", 3_000_000))["files"]
    with socket.create_connection(("127.0.0.1", interface.server.server_port)) as page:
        page.sendall(
            f"PUT /api/v1/uploads/{one['upload_id']} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{interface.server.server_port}\r\n"
            f"Authorization: Bearer {interface.server.token}\r\n"
            "Content-Length: 3000000\r\n\r\n".encode()
            + b"x" * 1_500_000
        )
        wait_for(lambda: list(storage.glob(f"{uploads_module.STAGING}*/*")), "the first half")
    wait_for(lambda: nothing_left(storage), "the end of the first half")
    status, document = put(interface, one["upload_id"], b"x" * 2_000_000)
    assert (status, document["error"]["code"]) == (422, "file_changed")
    status, document = put(interface, one["upload_id"], b"x" * 3_000_000)
    assert (status, document["state"]) == (200, "ready")
    assert put(interface, one["upload_id"], b"x" * 3_000_000)[0] == 409
    status, document = ask(interface, "DELETE", f"/uploads/{one['upload_id']}")
    assert status == 200 and nothing_left(storage)
    assert ask(interface, "DELETE", f"/uploads/{one['upload_id']}")[0] == 404


# --- web archives ------------------------------------------------------------------------------


def test_fr_ui_14_a_web_archive_becomes_a_project(
    interface: Interface, storage: Path, tmp_path: Path
) -> None:
    write_wacz(tmp_path / "Lake 2019.wacz")
    with listening(interface) as events:
        sent = drop(interface, tmp_path / "Lake 2019.wacz")
        (item,) = brought(interface, sent)
        events.wait("import.updated", state="done")
    assert (item["state"], item["error"], item["new_project"]) == ("done", None, True)
    assert item["names"] == ["Lake 2019.wacz"]
    assert saved(interface, item)["state"] == "completed"

    folder = project_dir(storage, "lake-2019")
    text = (folder / "project.yaml").read_text(encoding="utf-8")
    assert "Created by `maruvan serve`" in text and str(tmp_path) not in text
    project = load_project(folder / "project.yaml").data
    assert project["title"] == "Herons of the lake"
    assert project["target"]["path"] == f"{DROPPED}/Lake 2019.wacz"
    # the capture has all of the file, so the copy takes no place any more
    (capture,) = (folder / "captures").iterdir()
    assert list(capture.glob("data/web/archive/*.warc.gz"))
    assert nothing_left(storage)

    path = f"/projects/{item['project']['project_id']}"
    assert ask(interface, "GET", path)[1]["dropped"] == "Lake 2019.wacz"
    status, started = ask(interface, "POST", f"{path}/run", {})
    assert (status, started["error"]["code"]) == (422, "unavailable")
    assert started["error"]["message"].startswith("Lake 2019.wacz, which was dropped")


def test_fr_ui_14_several_archives_are_several_projects_or_one(
    interface: Interface, storage: Path, tmp_path: Path
) -> None:
    for number in range(3):
        write_warc(tmp_path / f"crawl-0000{number}.warc.gz")
    files = sorted(tmp_path.glob("*.warc.gz"))
    alone = brought(interface, drop(interface, *files[:2]))
    assert [one["names"] for one in alone] == [["crawl-00000.warc.gz"], ["crawl-00001.warc.gz"]]
    (item,) = brought(interface, drop(interface, *files), together=True)
    assert item["names"] == [one.name for one in files]
    for one in (*alone, item):
        assert saved(interface, one)["state"] == "completed"
    assert sorted(one.name for one in project_dir(storage, "").iterdir()) == [
        "crawl",
        "crawl-00000",
        "crawl-00001",
    ]
    project = load_project(project_dir(storage, "crawl") / "project.yaml").data
    assert project["target"]["path"] == DROPPED and project["title"] == "crawl"
    (capture,) = (project_dir(storage, "crawl") / "captures").iterdir()
    assert len(list(capture.glob("data/web/archive/*.warc.gz"))) == 3
    assert nothing_left(storage)
    detail = ask(interface, "GET", f"/projects/{item['project']['project_id']}")[1]
    assert detail["dropped"] == ""


def test_fr_ui_14_a_name_that_is_taken_gets_a_number(
    interface: Interface, storage: Path, tmp_path: Path
) -> None:
    write_warc(tmp_path / "site.warc.gz")
    data = (tmp_path / "site.warc.gz").read_bytes()
    first, second = brought(
        interface, drop(interface, ("site.warc.gz", data), ("site.warc.gz", data))
    )
    for one in (first, second):
        saved(interface, one)
    assert sorted(one.name for one in project_dir(storage, "").iterdir()) == ["site", "site-2"]
    (both,) = brought(
        interface, drop(interface, ("site.warc.gz", data), ("site.warc.gz", data)), together=True
    )
    assert saved(interface, both)["state"] == "completed"
    (capture,) = (project_dir(storage, "site-3") / "captures").iterdir()
    assert len(list(capture.glob("data/web/archive/*.warc.gz"))) == 2


def test_fr_ui_14_what_cannot_be_read_leaves_nothing(interface: Interface, storage: Path) -> None:
    items = brought(
        interface, drop(interface, ("broken.wacz", b"PK"), ("holiday.zip", b"not a ZIP"))
    )
    for one in items:
        assert (one["state"], one["project"]) == ("failed", None), one
        assert one["error"]["code"] == "bad_file", one
        assert one["error"]["message"].startswith(one["names"][0]), one["error"]
        assert str(storage) not in one["error"]["message"]
    assert nothing_left(storage) and not list(storage.rglob("project.yaml"))
    # only the whole file says what is wrong with a WARC: its capture does
    (item,) = brought(interface, drop(interface, ("cut.warc.gz", b"\x1f\x8b")))
    assert item["state"] == "done"
    assert saved(interface, item)["state"] == "failed"


def test_fr_job_06_the_copy_stays_until_a_capture_is_finished(
    interface: Interface, storage: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_warc(tmp_path / "site.warc.gz")
    monkeypatch.setenv("MARUVAN_MIN_FREE_SPACE", str(10**15))  # the capture waits for the disk
    monkeypatch.setattr(uploads_module, "disk_space", lambda _: diskspace.DiskSpace(storage, 1, 1))
    monkeypatch.setattr(diskspace.DiskSpace, "usable", property(lambda _: 10**9))
    (item,) = brought(interface, drop(interface, tmp_path / "site.warc.gz"))
    assert item["job_id"], item
    copy = project_dir(storage, "site") / DROPPED / "site.warc.gz"

    def runs() -> bool:
        status, document = ask(interface, "GET", f"/jobs/{item['job_id']}")
        assert status == 200, document
        return bool(document["job"]["state"] == "running")

    wait_for(runs, "the capture")
    assert copy.read_bytes() == (tmp_path / "site.warc.gz").read_bytes()
    assert ask(interface, "POST", f"/jobs/{item['job_id']}/cancel", {})[0] == 200
    saved(interface, item)
    assert copy.is_file()
    detail = ask(interface, "GET", f"/projects/{item['project']['project_id']}")[1]
    assert detail["dropped"] is None

    monkeypatch.setenv("MARUVAN_MIN_FREE_SPACE", "0")
    path = f"/projects/{item['project']['project_id']}/run"
    status, started = ask(interface, "POST", path, {})
    assert status == 202, started
    assert finished(interface, started["job"]["job_id"])["state"] == "completed"
    assert nothing_left(storage)


def test_fr_ui_14_a_file_of_the_user_is_never_deleted(tmp_path: Path) -> None:
    from maruvan_core.runner import RunRequest, run_project
    from maruvan_strategies.webarchive.draft import archive_project

    write_warc(tmp_path / "site.warc.gz")
    folder = tmp_path / "project"
    (folder / "dropped").mkdir(parents=True)
    write_warc(folder / "dropped/site.warc.gz")
    text = archive_project(tmp_path / "site.warc.gz", target_path="dropped/site.warc.gz")
    (folder / "project.yaml").write_text(text, encoding="utf-8")
    result = run_project(RunRequest(folder / "project.yaml", storage_root=tmp_path / "storage"))
    assert result.exit_code == 0, result.message
    assert (folder / "dropped/site.warc.gz").is_file()
    assert dropped_name("~/.dropped/a") is dropped_name("/x/.dropped/a") is None
    assert dropped_name(".dropped\\a") == "a"


# --- packages ------------------------------------------------------------------------------------


def test_fr_ui_14_packages_go_into_their_project(
    interface: Interface, storage: Path, tmp_path: Path, base_url: str
) -> None:
    from maruvan_core.export import export_capture

    first = Computer(tmp_path / "first", f"{base_url}/file.bin")
    write_project(tmp_path / "first", f"{base_url}/file.bin").write_text(
        first.file.read_text(encoding="utf-8").replace("Annual report", "Report of 2026"),
        encoding="utf-8",
    )
    time.sleep(1.1)  # the folder of a capture has its second
    later = capture_file(first.file, first.storage)
    assert later.capture_dir is not None
    newer = export_capture(later.capture_dir, "bagit", tmp_path / "newer.zip")
    with listening(interface) as events:
        old, new = brought(interface, drop(interface, first.zip, newer))
        events.wait("capture.compared", project_id=first.project_id())
    for one in (old, new):
        assert (one["state"], one["present"], one["error"]) == ("done", False, None)
        assert one["project"]["project_id"] == first.project_id()
        assert one["job_id"] is None and one["done"] == one["total"] > 0
    assert [old["new_project"], new["new_project"]] == [False, True]  # made from the newest
    assert new["project"]["title"] == "Report of 2026"
    assert len(list((storage / "collections/gov/projects/report/captures").iterdir())) == 2
    (again,) = brought(interface, drop(interface, first.zip))
    assert again["present"] is True and again["capture_id"] == first.capture_id
    assert nothing_left(storage)


def test_fr_ui_14_a_damaged_package_and_other_zip_files(
    interface: Interface, storage: Path, tmp_path: Path, base_url: str
) -> None:
    first = Computer(tmp_path / "first", f"{base_url}/file.bin")
    with zipfile.ZipFile(first.zip) as archive:
        names = [one.partition("/")[2] for one in archive.namelist()]
    name = next(one for one in names if one.startswith("data/files/"))
    damaged = rebuilt(first.zip, tmp_path / "damaged.zip", {name: b"other"}, sums=False)
    with zipfile.ZipFile(tmp_path / "chat.zip", "w") as archive:
        chat = {"name": "Lake", "type": "public_channel", "id": 1, "messages": []}
        archive.writestr("ChatExport/result.json", json.dumps(chat, indent=1))
    write_wacz(tmp_path / "site.zip")  # a WACZ that lost its name
    items = brought(
        interface, drop(interface, damaged, tmp_path / "chat.zip", tmp_path / "site.zip")
    )
    by_name = {one["names"][0]: one for one in items}
    assert by_name["damaged.zip"]["error"]["code"] == "bad_file"
    assert by_name["damaged.zip"]["error"]["message"].startswith("damaged.zip is damaged")
    assert by_name["chat.zip"]["error"]["code"] == "unknown_file"
    assert "`maruvan import`" in by_name["chat.zip"]["error"]["message"]
    assert by_name["site.zip"]["kind"] == "archive"
    assert saved(interface, by_name["site.zip"])["state"] == "completed"
    assert nothing_left(storage)


def test_fr_ui_14_an_import_is_stopped(
    interface: Interface, storage: Path, tmp_path: Path, base_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    first = Computer(tmp_path / "first", f"{base_url}/file.bin")
    started: dict[str, Any] = {}
    real = uploads_module.import_package

    def slow(*args: Any, watch: Any, **more: Any) -> Any:
        def told(*what: Any) -> None:
            if "import_id" in started or wait_for(lambda: started, "the answer"):
                ask(interface, "DELETE", f"/imports/{started['import_id']}")
            watch(*what)

        return real(*args, watch=told, **more)

    monkeypatch.setattr(uploads_module, "import_package", slow)
    sent = drop(interface, first.zip)
    body = {"upload_ids": [sent[0]["upload_id"]]}
    started.update(ask(interface, "POST", "/imports", body)[1])

    def done() -> Any:
        document = ask(interface, "GET", f"/imports/{started['import_id']}")[1]
        return document if document["state"] == "done" else None

    (item,) = wait_for(done, "the end")["items"]
    assert (item["state"], item["error"], item["project"]) == ("cancelled", None, None)
    assert nothing_left(storage) and not list(storage.glob("collections/*/projects/*"))
    assert ask(interface, "POST", "/imports", body)[0] == 409  # it is gone: drop it again
    assert ask(interface, "GET", "/imports/imp_none")[0] == 404


# --- what nobody imported ----------------------------------------------------------------


def test_fr_ui_14_files_that_nobody_imports_are_deleted(
    storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage.mkdir()
    with Interface(storage, verify_every=0) as interface:
        drop(interface, ("a.warc", b"WARC"))
        assert len(list(storage.glob(f"{uploads_module.STAGING}*"))) == 1
        monkeypatch.setattr(uploads_module, "WAITS", -1.0)
        announce(interface, ("b.warc", 4))
        assert nothing_left(storage)
        drop(interface, ("c.warc", b"WARC"))
    assert nothing_left(storage)  # the server ended
    young, old = storage / ".upload-young", storage / ".upload-old"
    for folder in (young, old):
        folder.mkdir()
        (folder / "site.warc").write_bytes(b"WARC")
    os.utime(old, (1, 1))
    with Interface(storage, verify_every=0):
        assert young.is_dir() and not old.exists()


def test_fr_ui_14_an_import_that_ends_while_it_is_looked_at(
    interface: Interface, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = uploads_module._File("upl_1", "a.zip", 1, "package")
    item = uploads_module._Item([file], "package", state="running", project_id="prj_1")
    work = uploads_module._Import("imp_1", [item])

    def ends(*_: Any) -> None:
        item.state, work.running = "done", False

    monkeypatch.setattr(uploads_module, "find_listed", ends)
    assert interface.drops._import_document(work).state == "running"
    assert interface.drops._import_document(work).state == "done"


def test_fr_ui_14_the_name_of_several_files() -> None:
    names = {
        ("crawl-00000.warc.gz", "crawl-00001.warc.gz"): "crawl",
        ("lake.2019.warc", "lake.2020.warc"): "lake",
        ("a.warc", "b.warc"): "a",
        ("site 2019.wacz", "site 2019.wacz"): "site 2019",
    }
    for given, name in names.items():
        assert uploads_module._common_name(given) == name
