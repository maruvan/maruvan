"""Static HTML view (FR-EXP-05), entities as CSV (FR-EXP-03) and the personal-data warning
(FR-EXP-08) of ``maruvan export``, on captures built by the strategies' test fixtures."""

from __future__ import annotations

import csv
import gzip
import json
import re
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import pytest
from typer.testing import CliRunner

import telegram_fixture as tg
from http_server import serve
from mail_fixture import messages, write_mbox
from maruvan_cli.app import app
from maruvan_core.events import Emitter
from maruvan_core.export import (
    CSV_COLUMNS,
    default_output,
    entity_row,
    personal_data_warnings,
)
from maruvan_core.ids import new_id
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.view import VIEW_MARKER, export_view
from takeout_fixture import PHOTOS, members, write_folder

runner = CliRunner()
ATTRIBUTE = re.compile(r'\b(?:href|src)="([^"]*)"')


def invoke(*args: str) -> tuple[int, str, str]:
    result = runner.invoke(app, list(args))
    return result.exit_code, result.stdout, result.stderr


def read_entities(capture: Path) -> list[dict[str, Any]]:
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def pages(view: Path) -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(view.glob("*.html"))}


def assert_offline_and_linked(view: Path) -> None:
    """No scripts, a CSP on every page, local links that resolve inside the view."""
    for name, text in pages(view).items():
        assert '<meta http-equiv="Content-Security-Policy"' in text, name
        assert "default-src 'none'" in text and "<script" not in text.lower(), name
        for value in ATTRIBUTE.findall(text):
            if value.startswith(("http://", "https://", "mailto:")):
                # links to originals only: nothing is loaded from the network
                assert f'src="{value}"' not in text, (name, value)
                continue
            target = unquote(value.split("#", 1)[0])
            if target:
                assert (view / target).is_file(), (name, value)


@pytest.fixture(scope="module")
def telegram(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    tmp = tmp_path_factory.mktemp("tg")
    with serve() as url:
        project = tmp / "channel.yaml"
        project.write_text(
            'maruvan: "1.0"\nkind: project\nname: archive-test\ntitle: Archive Test\n'
            f"description: Telegram test.\ntarget:\n  url: {url}/{tg.CHANNEL}\n"
            "  type: telegram.channel\nnetwork:\n  per_host_rps: 1000\n"
            "strategy:\n  id: telegram.channel.preview\n  options:\n    page_delay: 0\n",
            encoding="utf-8",
        )
        result = run_project(
            RunRequest(path=project, storage_root=tmp / "storage", http_backoff=0, http_retries=1)
        )
    assert result.capture_dir, result.message
    yield result.capture_dir


@pytest.fixture(scope="module")
def mail(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmp = tmp_path_factory.mktemp("mail")
    write_mbox(tmp / "box.mbox", messages())
    project = tmp / "mail.yaml"
    project.write_text(
        'maruvan: "1.1"\nkind: project\nname: mail\ntitle: My mail\n'
        "description: Old mailboxes.\ntarget:\n  path: box.mbox\n"
        "strategy:\n  id: import.mail\n  options:\n    extract_attachments: true\n",
        encoding="utf-8",
    )
    result = run_project(RunRequest(path=project, storage_root=tmp / "storage", events=Emitter()))
    assert result.exit_code == 0 and result.capture_dir, result.message
    return result.capture_dir


@pytest.fixture(scope="module")
def takeout(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmp = tmp_path_factory.mktemp("takeout")
    write_folder(tmp / "unpacked", members())
    project = tmp / "takeout.yaml"
    project.write_text(
        'maruvan: "1.1"\nkind: project\nname: takeout\ntitle: My Google account\n'
        "description: Export of a Google account.\ntarget:\n  path: unpacked\n"
        "strategy:\n  id: import.google.takeout\n",
        encoding="utf-8",
    )
    result = run_project(RunRequest(path=project, storage_root=tmp / "storage", events=Emitter()))
    assert result.exit_code == 0 and result.capture_dir, result.message
    return result.capture_dir


def make_capture(
    root: Path,
    entities: list[dict[str, Any]] | None,
    *,
    project_extra: str = "",
    strategy: str = "test.strategy",
) -> Path:
    """A finished capture written by hand: manifest, project file and entities."""
    capture_id = new_id("cap")
    capture = root / f"20260101T000000Z-{capture_id}"
    (capture / "data" / "normalized").mkdir(parents=True)
    manifest = {
        "capture_id": capture_id,
        "project": {
            "id": new_id("prj"),
            "name": "hand-made",
            "title": "Hand <made>",
            "collection": "default",
            "input_url": "https://example.org/feed?token=hunter2",
        },
        "strategy": {"id": strategy, "version": "1.0"},
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "status": "complete",
        "coverage": {"complete": True},
        "artifacts": [],
    }
    (capture / "maruvan.json").write_text(json.dumps(manifest), encoding="utf-8")
    (capture / "project.yaml").write_text(
        'maruvan: "1.0"\nkind: project\nname: hand-made\ntitle: Hand made\n'
        "description: See https://example.org/?api_key=hunter2 for details.\n"
        "target:\n  url: https://example.org/feed\n" + project_extra,
        encoding="utf-8",
    )
    if entities is not None:
        with gzip.open(capture / "data/normalized/entities.jsonl.gz", "wt", encoding="utf-8") as fh:
            for entity in entities:
                fh.write(json.dumps(entity, ensure_ascii=False) + "\n")
    return capture


def entity(kind: str, native_id: str, **fields: Any) -> dict[str, Any]:
    return {"id": new_id("ent"), "kind": kind, "native_id": native_id, **fields}


def test_fr_exp_05_html_view_of_a_telegram_channel(telegram: Path, tmp_path: Path) -> None:
    out = tmp_path / "view"
    code, stdout, _ = invoke("export", str(telegram), "--format", "html", "-o", str(out), "--json")
    assert code == 0, stdout
    result = json.loads(stdout)
    assert result["path"] == str(out) and result["format"] == "html"
    assert result["bytes"] > 0 and result["warnings"] == []
    found = pages(out)
    assert set(found) == {"index.html", "messages-1.html", "files-1.html", "other-1.html"}
    index = found["index.html"]
    assert "Archive Test" in index and "subscribers: 1234" in index
    assert "Канал для тестов архивации" in index
    assert 'href="messages-1.html"' in index
    assert "maruvan export --format wacz" in index  # the preview strategy keeps a web copy
    feed = found["messages-1.html"]
    # content_html is shown as sanitized by the strategy (FR-ENT-04)
    assert "Секретный текст канала: <i>курсив</i>" in feed
    assert '<img src="data/media/3/1-photo.jpg"' in feed  # local media (FR-ENT-05)
    assert '<video controls preload="metadata" src="data/media/10/1-video.mp4"' in feed
    assert 'href="https://t.me/archivetest/2"' in feed
    assert (out / "data/media/3/1-photo.jpg").read_bytes() == (
        telegram / "data/media/3/1-photo.jpg"
    ).read_bytes()
    assert_offline_and_linked(out)
    marker = json.loads((out / VIEW_MARKER).read_text(encoding="utf-8"))
    capture_id = json.loads((telegram / "maruvan.json").read_text(encoding="utf-8"))["capture_id"]
    assert marker["capture_id"] == capture_id
    assert marker["entities"] == len(read_entities(telegram)) and marker["files"] == 4


def test_html_view_to_a_relative_folder(
    telegram: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-EXP-05: `-o view` relative to the current folder prints a file URI to open."""
    monkeypatch.chdir(tmp_path)
    code, stdout, _ = invoke("export", str(telegram), "--format", "html", "-o", "channel-view")
    assert code == 0, stdout
    index = (tmp_path / "channel-view" / "index.html").resolve()
    assert index.is_file()
    assert f"open: {index.as_uri()}" in stdout


def test_html_view_as_zip(telegram: Path, tmp_path: Path) -> None:
    out = tmp_path / "channel-view.zip"
    code, stdout, _ = invoke("export", str(telegram), "--format", "html", "-o", str(out))
    assert code == 0, stdout
    with zipfile.ZipFile(out) as archive:
        infos = {i.filename: i for i in archive.infolist()}
        archive.extractall(tmp_path / "unzipped")
    assert {name.split("/", 1)[0] for name in infos} == {"channel-view"}
    assert "channel-view/index.html" in infos and f"channel-view/{VIEW_MARKER}" in infos
    photo = infos["channel-view/data/media/3/1-photo.jpg"]
    assert photo.compress_type == zipfile.ZIP_STORED
    assert_offline_and_linked(tmp_path / "unzipped" / "channel-view")
    assert not list(tmp_path.glob(".maruvan-view-*"))  # the work database is gone


def test_html_view_of_mail_warns_about_personal_data(mail: Path, tmp_path: Path) -> None:
    out = tmp_path / "mail-view"
    code, stdout, stderr = invoke("export", str(mail), "--format", "html", "-o", str(out), "--json")
    assert code == 0, stdout
    [warning] = json.loads(stdout)["warnings"]
    assert "import.mail" in warning and "FR-EXP-08" in warning
    assert f"warning: {warning}" in stderr
    found = pages(out)
    assert f"Warning: {warning}" in found["index.html"]
    feed = found["messages-1.html"]
    assert "Re: Отчёт за май" in feed and "to Анна, bob@example.org" in feed
    pdf = "data/mail/box/000002/Отчёт.pdf"
    assert f'href="{quote(pdf)}" download>Отчёт.pdf</a>' in feed
    assert (out / pdf).is_file() and (out / "data/mail/box/000001.eml").is_file()
    assert "download>000001.eml</a>" in feed  # the source message
    assert "reply to <a href=" in feed and 'in <a href="other-1.html#e-' in feed
    assert_offline_and_linked(out)


def test_html_view_without_files(mail: Path, tmp_path: Path) -> None:
    out = tmp_path / "mail-view"
    code, stdout, _ = invoke(
        "export", str(mail), "--format", "html", "-o", str(out), "--no-files", "--json"
    )
    assert code == 0, stdout
    assert not (out / "data").exists()
    found = pages(out)
    assert "Files and media are not included" in found["index.html"]
    assert " download>" not in found["messages-1.html"]
    assert "Отчёт.pdf" in found["messages-1.html"]
    assert_offline_and_linked(out)


def test_html_view_lists_files_of_an_import(takeout: Path, tmp_path: Path) -> None:
    out = tmp_path / "takeout-view"
    code, stdout, _ = invoke("export", str(takeout), "--format", "html", "-o", str(out), "--json")
    assert code == 0, stdout
    [warning] = json.loads(stdout)["warnings"]
    assert "import.google.takeout" in warning
    table = pages(out)["files-1.html"]
    assert "IMG_0001.JPG" in table and "Отчёт.docx" in table
    photo = next(
        e for e in read_entities(takeout) if e.get("file") and e["title"] == "IMG_0001.JPG"
    )
    assert f'href="{quote(photo["file"]["path"])}" download>' in table
    assert (out / photo["file"]["path"]).is_file()
    assert PHOTOS.rsplit("/", 1)[-1] in photo["file"]["path"]
    assert_offline_and_linked(out)


def test_html_view_pages_escapes_and_masks(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("not part of the capture", encoding="utf-8")
    channel = entity("channel", "feed", title="Feed", url="https://example.org/feed")
    first = entity(
        "message",
        "feed/1",
        parent_id=channel["id"],
        created_at="2026-01-01T10:00:00Z",
        title="<script>alert(1)</script>",
        content_html="<b>bold</b>",
        url="https://example.org/feed/1?access_token=hunter2",
        extra={"link": "https://example.org/x?key=hunter2"},
    )
    stray = entity("media", "feed/9/1", file={"path": "data/../../outside.txt", "size": 1})
    missing = entity("media", "feed/9/2", file={"path": "data/media/missing.jpg", "size": 1})
    later = [
        entity(
            "message",
            f"feed/{n}",
            parent_id=channel["id"],
            created_at=f"2026-01-0{n}T10:00:00Z",
            text=f"message {n} & more",
        )
        for n in range(2, 8)
    ]
    last = later[-1]
    last["reply_to_id"] = first["id"]
    last["attachments"] = [
        {"entity_id": stray["id"], "role": "photo"},
        {"entity_id": missing["id"], "role": "photo"},
        {"entity_id": new_id("ent"), "role": "document"},
    ]
    # the order in the file is not the order of the feed
    capture = make_capture(
        tmp_path / "captures", [*reversed(later), stray, missing, first, channel]
    )
    out = tmp_path / "view"
    result = export_view(capture, out, page_size=3)
    assert result.pages == 1 + 3 + 1 + 1 and result.files == 0
    found = pages(out)
    assert {"messages-1.html", "messages-2.html", "messages-3.html"} <= set(found)
    assert "<b>bold</b>" in found["messages-1.html"]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in found["messages-1.html"]
    assert "message 2 &amp; more" in found["messages-1.html"]
    assert "message 7" in found["messages-3.html"] and "message 4" in found["messages-2.html"]
    assert 'href="messages-2.html">next →</a>' in found["messages-1.html"]
    # a reply on page 3 links to its message on page 1
    assert f'reply to <a href="messages-1.html#e-{first["id"]}">' in found["messages-3.html"]
    # neither a file outside the capture nor a missing one becomes a link
    assert "photo:</span> missing.jpg <span" in found["messages-3.html"]
    assert "photo:</span> outside.txt <span" in found["messages-3.html"]
    assert "document: not in this capture" in found["messages-3.html"]
    assert not (out / "outside.txt").exists() and not list(out.rglob("missing.jpg"))
    for name, text in found.items():
        assert "hunter2" not in text, name  # secrets stay masked (FR-REC-02)
    assert "Hand &lt;made&gt;" in found["index.html"]
    assert_offline_and_linked(out)


def test_html_view_replaces_only_an_earlier_view(tmp_path: Path) -> None:
    capture = make_capture(tmp_path / "captures", [entity("page", "a", title="A", text="a")])
    out = tmp_path / "out"
    out.mkdir()
    (out / "notes.txt").write_text("mine", encoding="utf-8")
    code, stdout, _ = invoke("export", str(capture), "--format", "html", "-o", str(out), "--json")
    assert code == 2 and "not a Maruvan view" in json.loads(stdout)["error"]
    assert (out / "notes.txt").read_text(encoding="utf-8") == "mine"
    inside = capture / "data" / "view"
    code, _, _ = invoke("export", str(capture), "--format", "html", "-o", str(inside))
    assert code == 2 and not inside.exists()  # the package is never changed (FR-STO-05)
    view = tmp_path / "view"
    for _ in range(2):
        code, stdout, _ = invoke("export", str(capture), "--format", "html", "-o", str(view))
        assert code == 0, stdout
    assert (view / "pages-1.html").is_file() and not (tmp_path / "view.tmp").exists()


def test_html_view_of_a_capture_without_entities(tmp_path: Path) -> None:
    capture = make_capture(tmp_path / "captures", None)
    code, stdout, _ = invoke(
        "export", str(capture), "--format", "html", "-o", str(tmp_path / "v"), "--json"
    )
    assert code == 0, stdout
    assert "no normalized entities" in (tmp_path / "v" / "index.html").read_text(encoding="utf-8")
    assert default_output(capture, "html", tmp_path).name == "hand-made-20260101T000000Z-view"
    assert default_output(capture, "csv", tmp_path).suffix == ".csv"


def test_fr_exp_03_entities_as_csv(mail: Path, tmp_path: Path) -> None:
    out = tmp_path / "entities.csv"
    code, stdout, _ = invoke("export", str(mail), "--format", "csv", "-o", str(out), "--json")
    assert code == 0, stdout
    assert json.loads(stdout)["format"] == "csv"
    with out.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        assert tuple(reader.fieldnames or ()) == CSV_COLUMNS
        rows = list(reader)
    found = read_entities(mail)
    assert [row["id"] for row in rows] == [e["id"] for e in found]
    for row, item in zip(rows, found, strict=True):
        for column in ("extra", "attachments", "metrics"):
            value = item.get(column)
            assert row[column] == ("" if value is None else json.dumps(value, ensure_ascii=False))
        assert row["text"] == (item.get("text") or "")
        assert row["raw_ref_artifact"] == item["raw_ref"]["artifact"]
        assert row["file_path"] == ((item.get("file") or {}).get("path") or "")
    message = next(r for r in rows if r["title"] == "Отчёт за май")
    assert message["author_name"] == "Иван Петров"
    assert message["author_native_id"] == "ivan@example.org"
    assert message["file_mime"] == "message/rfc822" and int(message["file_size"]) > 0


def test_csv_cells() -> None:
    row = dict(
        zip(
            CSV_COLUMNS,
            entity_row(
                {
                    "id": "ent_1",
                    "author": None,
                    "file": {"path": "data/a", "size": 3, "checksum_match": False},
                    "metrics": {"views": 5},
                    "extra": {},
                    "deleted_detected_at": None,
                }
            ),
            strict=True,
        )
    )
    assert row["id"] == "ent_1" and row["author_name"] == "" and row["file_size"] == "3"
    assert row["file_checksum_match"] == "false" and row["metrics"] == '{"views": 5}'
    assert row["extra"] == "{}" and row["deleted_detected_at"] == "" and row["title"] == ""


def test_fr_exp_08_warning_for_credentials(tmp_path: Path) -> None:
    listed = make_capture(
        tmp_path / "a", [], project_extra="credentials:\n  - browser_profile:me\n"
    )
    [warning] = personal_data_warnings(listed)
    assert "credentials" in warning
    empty = make_capture(tmp_path / "b", [], project_extra="credentials: []\n")
    assert personal_data_warnings(empty) == []
    code, stdout, stderr = invoke(
        "export", str(listed), "--format", "bagit", "-o", str(tmp_path / "bag.zip"), "--json"
    )
    assert code == 0 and json.loads(stdout)["warnings"] == [warning]
    assert f"warning: {warning}" in stderr
