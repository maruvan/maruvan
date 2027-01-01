"""Strategies ``import.wparc`` and ``import.ydiskarc``: what the tools saved without Maruvan
(FR-IMP-04, ADR-0061)."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import subprocess
import sys
import unicodedata
import zipfile
from pathlib import Path
from typing import Any

import bagit
import pytest

import wordpress_fixture as wp
from maruvan_core.errors import StorageUnavailable
from maruvan_core.events import Emitter
from maruvan_core.export import personal_data_reasons
from maruvan_core.package import PackageWriter
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_strategies.tool_output import copies
from maruvan_strategies.yandex_disk.api import PublicApi
from tool_fixture import path_without
from tool_output_fixture import (
    LINK,
    REPORT,
    SHORT_LINK,
    TREE,
    folder_answer,
    jsonl,
    without_lost_media,
    wparc_output,
    write,
    ydiskarc_file,
    ydiskarc_output,
)
from yandex_disk_server import PublicResource, YandexConfig, install_ydiskarc, serve_yandex

WPARC = f"data/raw/wparc/{wp.HOST}/data"
UPLOADS = "files/wp-content/uploads/2024/05"


def run(
    tmp_path: Path, path: str | Path, tool: str = "wparc", url: str = "", **kwargs: Any
) -> RunResult:
    project = tmp_path / "output.yaml"
    project.write_text(
        'maruvan: "1.1"\nkind: project\nname: output\ntitle: An output\n'
        f"description: What a tool saved.\ntarget:\n  path: {json.dumps(str(path))}\n"
        + (f"  url: {url}\n" if url else "")
        + f"strategy:\n  id: import.{tool}\n",
        encoding="utf-8",
    )
    kwargs.setdefault("events", Emitter())
    return run_project(RunRequest(path=project, storage_root=tmp_path / "storage", **kwargs))


def capture_of(result: RunResult, code: int = 0) -> Path:
    assert result.exit_code == code, result.message
    assert result.capture_dir is not None
    return result.capture_dir


def entities(capture: Path) -> list[dict[str, Any]]:
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        found = [json.loads(line) for line in fh]
    counted = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))["stats"]
    for kind in {one["kind"] for one in found} | set(counted["entities"]):
        assert sum(one["kind"] == kind for one in found) == counted["entities"].get(kind), kind
    return found


def coverage(result: RunResult) -> dict[str, Any]:
    assert result.manifest is not None
    found: dict[str, Any] = result.manifest["coverage"]
    return found


def reasons(result: RunResult) -> dict[str, int]:
    return {one["reason"]: one["count"] for one in coverage(result)["skipped"]}


def by_path(capture: Path) -> dict[str, dict[str, Any]]:
    return {one["extra"]["path"]: one for one in entities(capture)}


def warnings() -> tuple[Emitter, list[str]]:
    told: list[str] = []

    def listen(event: dict[str, Any]) -> None:
        if event.get("level") == "warning":
            told.append(str(event.get("message")))

    return Emitter(listen), told


def same_shape(found: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """Entities without what says which capture they are of."""
    own = ("id", "project_id", "raw_ref", "first_seen_capture_id", "last_seen_capture_id")
    names = {one["id"]: one["native_id"] for one in found}

    def plain(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: plain(one) for key, one in value.items()}
        if isinstance(value, list):
            return [plain(one) for one in value]
        return names.get(value, value) if isinstance(value, str) else value

    return {
        (one["kind"], one["native_id"]): plain({k: v for k, v in one.items() if k not in own})
        for one in found
    }


# --- wparc -----------------------------------------------------------------------------------


def test_fr_imp_04_a_site_that_wparc_saved(tmp_path: Path) -> None:
    output = without_lost_media(wparc_output(tmp_path / wp.HOST))
    write(output / "index.sqlite3", b"SQLite format 3\x00")
    write(output / "dump.warc.gz", b"\x1f\x8b")
    result = run(tmp_path, wp.HOST)
    capture = capture_of(result)
    for source in (output / "data").iterdir():
        assert (capture / WPARC / source.name).read_bytes() == source.read_bytes()
    assert (capture / "data" / UPLOADS / "photo.png").read_bytes() == wp.PNG
    names = {path.name for path in capture.rglob("*")}
    assert not names & {"index.sqlite3", "dump.warc.gz", ".wparc_checkpoint.json"}
    found = {(one["kind"], one["native_id"]): one for one in entities(capture)}
    first = found["post", "10"]
    assert first["title"] == "Первая «запись»"
    assert first["author"]["name"] == "Анна Редактор"
    assert first["raw_ref"]["artifact"] == f"{WPARC}/wp_v2_posts.jsonl"
    photo = found["media", "20"]
    assert photo["file"]["path"] == f"data/{UPLOADS}/photo.png"
    assert photo["id"] in json.dumps(first)
    assert personal_data_reasons(capture) == []
    assert coverage(result)["site"] == wp.PUBLIC
    assert coverage(result)["media"] == {"listed": 2, "saved": 2, "not_listed": 0}
    assert set(coverage(result)["files_written"]) == {"from", "to"}


@pytest.mark.skipif(sys.platform == "win32", reason="the fake wparc is a script")
def test_fr_imp_04_entities_are_those_of_the_strategy_from_the_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same site from the network and from a folder: the history sees no change."""
    wp.install_wparc(tmp_path / "tools")
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tmp_path / "tools"))
    monkeypatch.setenv("MARUVAN_CREDENTIALS_DIR", str(tmp_path / "credentials"))
    monkeypatch.setenv("FAKE_WPARC_CALLS", str(tmp_path / "calls.jsonl"))
    monkeypatch.setattr(wp.Handler, "users_need_login", False)
    with wp.serve() as origin:
        monkeypatch.setenv("FAKE_WPARC_HOSTS", json.dumps({wp.HOST: origin}))
        project = tmp_path / "blog.yaml"
        project.write_text(
            'maruvan: "1.0"\nkind: project\nname: blog\ntitle: Blog\ndescription: A blog.\n'
            f"target:\n  url: {wp.PUBLIC}/\n  type: website.wordpress\n  scope: site\n"
            "strategy:\n  id: cms.wordpress.api\n",
            encoding="utf-8",
        )
        online = run_project(
            RunRequest(path=project, storage_root=tmp_path / "online", events=Emitter())
        )
    assert online.capture_dir is not None, online.message
    wparc_output(tmp_path / wp.HOST, login=True)  # the fake site shows all of it
    local = capture_of(run(tmp_path, wp.HOST), 3)  # the medium 23 is lost in both
    assert same_shape(entities(local)) == same_shape(entities(online.capture_dir))


def test_fr_exp_08_what_only_a_login_shows_is_told(tmp_path: Path) -> None:
    output = without_lost_media(wparc_output(tmp_path / wp.HOST, login=True))
    draft = {"id": 15, "title": {"rendered": "Черновик"}, "status": "draft", "type": "post"}
    posts = output / "data/wp_v2_posts.jsonl"
    posts.write_bytes(posts.read_bytes() + jsonl([draft]).encode())
    events, told = warnings()
    result = run(tmp_path, wp.HOST, events=events)
    capture = capture_of(result)
    assert coverage(result)["private_records"] == 3  # the draft, an author and a comment
    assert any("3 records have what only a login shows" in line for line in told)
    assert personal_data_reasons(capture) == ["credentials"]
    found = json.dumps(entities(capture), ensure_ascii=False)
    assert "Черновик" in found
    assert "ivan@example.test" not in found  # stays in the raw layer


def test_fr_imp_04_a_dump_without_files_is_complete(tmp_path: Path) -> None:
    wparc_output(tmp_path / wp.HOST, files=False)
    events, told = warnings()
    result = run(tmp_path, wp.HOST, events=events)
    found = entities(capture_of(result))
    assert all(one["file"] is None for one in found if one["kind"] == "media")
    assert reasons(result) == {"files_not_downloaded": 3, "unsafe_url": 1}
    assert any("`wparc getfiles` did not run" in line for line in told)


def test_fr_imp_04_a_medium_that_is_not_there_makes_the_capture_partial(tmp_path: Path) -> None:
    wparc_output(tmp_path / wp.HOST)
    result = run(tmp_path, wp.HOST)
    capture = capture_of(result, 3)
    assert reasons(result) == {"missing": 1, "unsafe_url": 1}
    log = (capture / "data/logs/skipped.tsv").read_text(encoding="utf-8")
    assert log.splitlines()[1].split("\t") == [
        f"{UPLOADS}/lost.png",
        f"{wp.UPLOADS}/lost.png",
        "missing",
    ]


def test_fr_imp_04_an_error_page_is_no_picture(tmp_path: Path) -> None:
    """wparc of 2022 saved the answer "not found" under the name of the file."""
    output = wparc_output(tmp_path / wp.HOST)
    page = b"\n<!DOCTYPE html><html><body>Not found</body></html>"
    write(output / UPLOADS / "lost.png", page)
    result = run(tmp_path, wp.HOST)
    capture = capture_of(result, 3)
    assert reasons(result) == {"error_page": 1, "unsafe_url": 1}
    assert not (capture / "data" / UPLOADS / "lost.png").exists()


def test_fr_imp_04_a_stopped_dump_is_partial(tmp_path: Path) -> None:
    output = without_lost_media(wparc_output(tmp_path / wp.HOST))
    (output / "data/wp_v2_comments.jsonl").unlink()
    posts = output / "data/wp_v2_posts.jsonl"
    posts.write_bytes(posts.read_bytes() + b'{"id": 13, "title": {"rende')
    result = run(tmp_path, wp.HOST)
    capture = capture_of(result, 3)
    assert reasons(result) == {"route_not_saved": 1, "damaged": 1}
    assert result.message is not None
    assert "wparc did not save /wp/v2/comments" in result.message
    assert "1 damaged lines in wp_v2_posts.jsonl" in result.message
    assert sum(one["kind"] == "post" for one in entities(capture)) == 3


def test_fr_imp_04_files_without_a_record_are_kept(tmp_path: Path) -> None:
    output = without_lost_media(wparc_output(tmp_path / wp.HOST))
    write(output / UPLOADS / "older.png", wp.PNG)
    write(output / UPLOADS / ".DS_Store", b"Mac")
    result = run(tmp_path, wp.HOST)
    capture = capture_of(result)
    assert (capture / "data" / UPLOADS / "older.png").read_bytes() == wp.PNG
    assert not (capture / "data" / UPLOADS / ".DS_Store").exists()
    assert coverage(result)["media"]["not_listed"] == 1


def test_nfr_sec_wparc_nothing_outside_the_folder_is_taken(tmp_path: Path) -> None:
    output = wparc_output(tmp_path / "out" / wp.HOST)
    secret = write(tmp_path / "escaped.txt", b"secret")
    try:
        (output / UPLOADS / "lost.png").symlink_to(secret)
        (output / "files/more").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("this system makes no links for this user")
    capture = capture_of(run(tmp_path, output), 3)
    for path in (capture / "data").rglob("*"):
        assert not path.is_file() or b"secret" not in path.read_bytes(), path


@pytest.mark.parametrize(
    ("name", "url", "index", "site"),
    [
        ("blog.example.test", "", False, "https://blog.example.test"),
        ("copy of the blog", "http://blog.example.test/", False, "http://blog.example.test"),
        ("copy of the blog", "", False, "https://blog.example.test"),  # from a link in a record
        ("copy of the blog", "https://other.example.test/", True, "https://blog.example.test"),
    ],
)
def test_fr_imp_04_the_site_of_a_folder(
    tmp_path: Path, name: str, url: str, index: bool, site: str
) -> None:
    without_lost_media(wparc_output(tmp_path / name, index=index))
    result = run(tmp_path, name, url=url)
    capture = capture_of(result)
    assert coverage(result)["site"] == site
    assert (capture / WPARC / "wp_v2_posts.jsonl").is_file()
    assert entities(capture)


def test_fr_imp_04_a_folder_that_does_not_name_its_site(tmp_path: Path) -> None:
    write(tmp_path / "old dump/data/wp_v2_tags.jsonl", jsonl([{"id": 1, "name": "x"}]))
    result = run(tmp_path, "old dump")
    assert result.exit_code == 2
    assert "does not say which site it is of" in str(result.message)


# --- ydiskarc --------------------------------------------------------------------------------


def test_fr_imp_04_a_folder_that_ydiskarc_saved(tmp_path: Path) -> None:
    output = ydiskarc_output(tmp_path / "disk")
    write(output / ".ydiskarc", b"[main]\napi_key = very-secret\n")
    result = run(tmp_path, "disk", "ydiskarc")
    capture = capture_of(result)
    metadata = "Документы/_metadata.json"
    saved = capture / "data/raw/ydiskarc" / metadata
    assert saved.read_bytes() == (output / metadata).read_bytes()
    assert (capture / "data/files/Документы/отчёт 2024.pdf").read_bytes() == REPORT
    for path in capture.rglob("*"):
        assert not path.is_file() or b"very-secret" not in path.read_bytes(), path
    found = by_path(capture)
    assert set(found) == {
        "/",
        "/readme.txt",
        "/Документы",
        "/Документы/отчёт 2024.pdf",
        "/Документы/notes.txt",
        "/photos",
        "/photos/2024",
        "/photos/2024/a.jpg",
    }
    report = found["/Документы/отчёт 2024.pdf"]
    assert report["native_id"].startswith(f"{SHORT_LINK}#resource_id=1130000001:")
    assert report["parent_id"] == found["/Документы"]["id"]
    assert report["file"]["checksum_match"] is True
    assert report["file"]["sha256"] == hashlib.sha256(REPORT).hexdigest()
    assert report["raw_ref"]["artifact"] == "data/raw/yadisk/inventory.jsonl"
    line = int(report["raw_ref"]["locator"].removeprefix("line:"))
    rows = (capture / report["raw_ref"]["artifact"]).read_text(encoding="utf-8").splitlines()
    assert json.loads(rows[line - 1])["path"] == "/Документы/отчёт 2024.pdf"
    assert "downloader.disk.yandex.ru" not in json.dumps(list(found.values()))
    assert coverage(result)["listed"] == {"folders": 4, "files": 4}


@pytest.mark.skipif(sys.platform == "win32", reason="the fake ydiskarc is a script")
def test_fr_imp_04_entities_are_those_of_the_cloud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = install_ydiskarc(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{path_without('ydiskarc')}")
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tmp_path / "tools"))
    resource = PublicResource(TREE)
    with serve_yandex(YandexConfig({LINK: resource})) as api:
        monkeypatch.setattr(PublicApi, "base", api)
        monkeypatch.setenv("FAKE_YDISKARC_API", api)
        subprocess.run([script, "sync", LINK, "-o", tmp_path / "disk"], check=True)
        project = tmp_path / "cloud.yaml"
        project.write_text(
            'maruvan: "1.0"\nkind: project\nname: cloud\ntitle: Folder\ndescription: A folder.\n'
            f"target:\n  url: {LINK}\nnetwork:\n  per_host_rps: 500\n"
            "strategy:\n  id: cloud.yandex_disk.public\n",
            encoding="utf-8",
        )
        online = run_project(
            RunRequest(path=project, storage_root=tmp_path / "online", events=Emitter())
        )
        local = run(tmp_path, "disk", "ydiskarc")
        assert same_shape(entities(capture_of(local))) == same_shape(entities(capture_of(online)))
        # the same project goes on with captures from the network
        project = tmp_path / "output.yaml"
        text = project.read_text(encoding="utf-8").replace(
            "import.ydiskarc", "cloud.yandex_disk.public"
        )
        text = text.replace('  path: "disk"\n', f"  url: {LINK}\nnetwork:\n  per_host_rps: 500\n")
        project.write_text(text, encoding="utf-8")
        resource.root = {**TREE, "readme.txt": b"changed", "new.txt": b"new"}
        later = run_project(
            RunRequest(path=project, storage_root=tmp_path / "storage", events=Emitter())
        )
    capture_of(later)
    assert later.changes is not None
    told = {name: count for name, count in later.changes.items() if count}
    assert told == {"new": 1, "changed": 1}


def test_fr_imp_04_the_link_of_the_project_counts_first(tmp_path: Path) -> None:
    ydiskarc_output(tmp_path / "disk")
    capture = capture_of(run(tmp_path, "disk", "ydiskarc", url=LINK))
    assert all(one["native_id"].startswith(LINK) for one in entities(capture))


def test_fr_imp_04_a_file_that_is_not_the_listed_one(tmp_path: Path) -> None:
    output = ydiskarc_output(tmp_path / "disk")
    write(output / "Документы/отчёт 2024.pdf", REPORT[:100])  # ydiskarc was stopped here
    events, told = warnings()
    result = run(tmp_path, "disk", "ydiskarc", events=events)
    capture = capture_of(result, 5)
    assert coverage(result)["checksum_mismatches"] == 1
    assert str(result.message).startswith("1 files do not match the checksums of the API")
    assert by_path(capture)["/Документы/отчёт 2024.pdf"]["file"]["checksum_match"] is False
    assert any(line.startswith("/Документы/отчёт 2024.pdf: ") for line in told)


def test_fr_imp_04_what_ydiskarc_did_not_save_makes_the_capture_partial(tmp_path: Path) -> None:
    output = ydiskarc_output(tmp_path / "disk", more=5)
    (output / "readme.txt").unlink()
    (output / "photos/2024/_metadata.json").write_bytes(b'{"type": "di')
    result = run(tmp_path, "disk", "ydiskarc")
    capture = capture_of(result, 3)
    assert reasons(result) == {"not_downloaded": 1, "no_metadata": 1, "not_listed": 5}
    found = by_path(capture)
    assert found["/readme.txt"]["file"] is None
    assert found["/readme.txt"]["extra"]["state"] == "not_downloaded"
    # the file is there, although the list of its folder cannot be read
    photo = found["/photos/2024/a.jpg"]
    assert photo["file"]["checksum_match"] is None
    assert photo["parent_id"] == found["/photos/2024"]["id"]


def test_fr_imp_04_only_lists_are_complete(tmp_path: Path) -> None:
    ydiskarc_output(tmp_path / "disk", files=False)
    events, told = warnings()
    result = run(tmp_path, "disk", "ydiskarc", events=events)
    found = by_path(capture_of(result))
    assert found["/readme.txt"]["extra"]["state"] == "metadata_only"
    assert coverage(result)["metadata_only"] is True
    assert any("--nofiles" in line for line in told)


def test_fr_imp_04_a_file_that_is_in_no_list(tmp_path: Path) -> None:
    output = ydiskarc_output(tmp_path / "disk")
    write(output / "old/2019/plan.txt", b"plan")
    capture = capture_of(run(tmp_path, "disk", "ydiskarc"))
    found = by_path(capture)
    assert found["/old/2019/plan.txt"]["file"]["path"] == "data/files/old/2019/plan.txt"
    assert found["/old/2019/plan.txt"]["parent_id"] == found["/old/2019"]["id"]
    assert found["/old"]["parent_id"] == found["/"]["id"]


@pytest.mark.parametrize("saved_as", ["dump.zip", "Приказ №1.pdf", "order.pdf"])
def test_fr_imp_04_one_file(tmp_path: Path, saved_as: str) -> None:
    body = b"%PDF-1.4 order"
    ydiskarc_file(tmp_path / "order", body, name="Приказ №1.pdf", saved_as=saved_as)
    result = run(tmp_path, "order", "ydiskarc")
    capture = capture_of(result)
    [one] = entities(capture)
    assert one["title"] == "Приказ №1.pdf"
    assert (capture / one["file"]["path"]).read_bytes() == body
    assert one["file"]["checksum_match"] is True


def test_fr_imp_04_files_beside_the_one_of_the_link_are_told(tmp_path: Path) -> None:
    """Two runs of `ydiskarc full` into one folder: the list is of the last one."""
    ydiskarc_file(tmp_path / "order", b"%PDF", name="Приказ.pdf", saved_as="Приказ.pdf")
    write(tmp_path / "order/letter.pdf", b"%PDF")
    events, told = warnings()
    capture = capture_of(run(tmp_path, "order", "ydiskarc", events=events))
    assert len(entities(capture)) == 1
    assert any("the folder has 1 more: they are not imported" in line for line in told)


def test_fr_sto_12_two_names_that_are_one_on_this_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No file takes the place of another one, whatever the disk of the package says."""
    tree = {"Readme.txt": b"one", "README.txt": b"two", "ёж.txt": b"three"}
    tree[unicodedata.normalize("NFD", "ёж.txt")] = b"four"
    output = ydiskarc_output(tmp_path / "disk", tree)
    there = sum(path.name != "_metadata.json" for path in output.iterdir())  # 2 on a Mac
    result = run(tmp_path, "disk", "ydiskarc")
    assert result.capture_dir is not None, result.message
    saved = [one["file"] for one in entities(result.capture_dir) if one["file"]]
    assert len({one["path"] for one in saved}) == len(saved) == there
    for one in saved:
        body = (result.capture_dir / one["path"]).read_bytes()
        assert hashlib.sha256(body).hexdigest() == one["sha256"]


def test_fr_imp_04_a_folder_as_one_zip(tmp_path: Path) -> None:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("Архив/readme.txt", "x")
    answer = folder_answer("/", TREE, limit=2)
    write(tmp_path / "disk/_metadata.json", json.dumps(answer, ensure_ascii=False))
    write(tmp_path / "disk/dump.zip", packed.getvalue())
    events, told = warnings()
    result = run(tmp_path, "disk", "ydiskarc", events=events)
    capture = capture_of(result)
    assert set(by_path(capture)) == {"/", "/dump.zip"}
    assert (capture / "data/files/dump.zip").read_bytes() == packed.getvalue()
    assert any("one ZIP file" in line for line in told)


def test_fr_sto_12_names_of_another_disk(tmp_path: Path) -> None:
    """A disk of a Mac may give the names back in another form of Unicode; ydiskarc leaves out
    spaces at the ends of names."""
    tree = {"Йод ": {"ёж.txt": b"hedgehog"}, "CON.txt": b"reserved"}
    made = ydiskarc_output(tmp_path / "made", tree)
    output = tmp_path / "disk"
    for path in made.rglob("*"):
        if path.is_file():
            name = unicodedata.normalize("NFD", path.relative_to(made).as_posix())
            write(output / name, path.read_bytes())
    capture = capture_of(run(tmp_path, "disk", "ydiskarc"))
    found = by_path(capture)
    assert found["/Йод /ёж.txt"]["file"]["path"] == "data/files/Йод/ёж.txt"
    assert found["/CON.txt"]["file"]["path"] == "data/files/_CON.txt"


def test_nfr_sec_ydiskarc_nothing_outside_the_folder_is_taken(tmp_path: Path) -> None:
    secret = write(tmp_path / "secret.txt", b"secret")
    output = ydiskarc_output(tmp_path / "out/disk", {"a.txt": b"a"})
    answer = json.loads((output / "_metadata.json").read_text(encoding="utf-8"))
    for path in ("/../../secret.txt", str(secret)):
        answer["_embedded"]["items"].append(
            {"name": "secret.txt", "path": path, "type": "file", "size": 6}
        )
    answer["_embedded"]["items"].append({"name": "up", "path": "/..", "type": "dir"})
    answer["_embedded"]["total"] = 4
    write(output / "_metadata.json", json.dumps(answer))
    write(output.parent / "_metadata.json", json.dumps(folder_answer("/", {"b.txt": b"b"})))
    capture = capture_of(run(tmp_path, output, "ydiskarc"), 3)
    for path in (capture / "data").rglob("*"):
        assert not path.is_file() or path.read_bytes() != b"secret", path
    assert "/b.txt" not in by_path(capture)


# --- both ------------------------------------------------------------------------------------


def test_fr_imp_04_a_folder_with_one_output_in_it(tmp_path: Path) -> None:
    without_lost_media(wparc_output(tmp_path / "work" / wp.HOST))
    assert coverage(run(tmp_path, "work"))["site"] == wp.PUBLIC
    wparc_output(tmp_path / "work/other.example.test")
    result = run(tmp_path, "work")
    assert result.exit_code == 2
    assert "has 2 outputs of wparc (blog.example.test, other.example.test)" in str(result.message)


@pytest.mark.parametrize("tool", ["wparc", "ydiskarc"])
def test_fr_imp_04_what_is_no_output_is_refused(tmp_path: Path, tool: str) -> None:
    write(tmp_path / "things/_metadata.json", b'{"type": "dataset"}')
    write(tmp_path / "things/data/posts.jsonl", b"{}\n")
    result = run(tmp_path, "things", tool)
    assert result.exit_code == 2
    assert f"is no output of {tool}" in str(result.message)


@pytest.mark.parametrize("tool", ["wparc", "ydiskarc"])
def test_fr_job_06_an_import_goes_on_with_the_files_that_are_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    if tool == "wparc":
        without_lost_media(wparc_output(tmp_path / "output"))
    else:
        ydiskarc_output(tmp_path / "output")
    save = PackageWriter.save_file
    asked: list[str] = []

    def once(self: PackageWriter, name: str, content: Any) -> Path:
        asked.append(name)
        if len(asked) == 5:
            raise StorageUnavailable("the disk is gone")
        return save(self, name, content)

    monkeypatch.setattr(PackageWriter, "save_file", once)
    assert run(tmp_path, "output", tool).exit_code == 8
    capture = capture_of(run(tmp_path, "output", tool))
    assert asked[4] == asked[5]
    assert len(asked) == len(set(asked)) + 1, "a file was copied twice"
    assert entities(capture)
    bagit.Bag(str(capture)).validate()


@pytest.mark.parametrize("tool", ["wparc", "ydiskarc"])
def test_fr_job_09_a_full_disk_is_told_before_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    (wparc_output if tool == "wparc" else ydiskarc_output)(tmp_path / "output")
    monkeypatch.setattr(copies, "SPACE_MARGIN", 1 << 62)
    result = run(tmp_path, "output", tool)
    assert result.exit_code == 2
    assert "FR-JOB-09" in str(result.message)


def test_fr_str_07_a_dry_run_counts_the_files(tmp_path: Path) -> None:
    wparc_output(tmp_path / "site")
    plan = run(tmp_path, "site", dry_run=True).plan
    assert plan is not None
    assert plan["site"] == wp.PUBLIC
    assert (plan["estimate"]["files"], plan["estimate"]["requests"]) == (2, 0)
    ydiskarc_output(tmp_path / "disk", more=3)
    plan = run(tmp_path, "disk", "ydiskarc", dry_run=True).plan
    assert plan is not None
    assert plan["resource"] == {"name": "Архив", "url": SHORT_LINK}
    assert plan["estimate"]["files"] == 4
    assert any("3 more" in line for line in plan["warnings"])


@pytest.mark.parametrize("tool", ["wparc", "ydiskarc"])
def test_fr_ver_02_an_older_output_says_of_nothing_that_it_is_gone(
    tmp_path: Path, tool: str
) -> None:
    if tool == "wparc":
        output = without_lost_media(wparc_output(tmp_path / "output"))
        run(tmp_path, "output")
        rows = [one for one in wp.POSTS if one["id"] != 11]
        write(output / "data/wp_v2_posts.jsonl", jsonl(rows))
    else:
        ydiskarc_output(tmp_path / "output")
        run(tmp_path, "output", tool)
        (tmp_path / "output/readme.txt").unlink()
        tree = {name: node for name, node in TREE.items() if name != "readme.txt"}
        ydiskarc_output(tmp_path / "output", tree)
    result = run(tmp_path, "output", tool)
    capture_of(result)
    assert coverage(result)["checked"] == []
    assert result.changes is not None
    assert not any(result.changes.values()), result.changes
