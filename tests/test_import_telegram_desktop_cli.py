"""`maruvan import` of exports of Telegram Desktop (FR-IMP-03, ADR-0060)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML
from typer.testing import CliRunner

from maruvan_cli.app import app
from telegram_desktop_fixture import (
    ACCOUNT_FILES,
    CHANNEL,
    account,
    channel_export,
    chat,
    message,
    pack,
    write_export,
)
from warc_fixture import write_warc


def cli(storage: Path, *args: str | Path) -> tuple[int, Any]:
    call = [*map(str, args), "--json", "--storage", str(storage)]
    result = CliRunner().invoke(app, call)
    return result.exit_code, json.loads(result.stdout)


def project_file(storage: Path, name: str) -> dict[str, Any]:
    path = storage / "collections/default/projects" / name / "project.yaml"
    found: dict[str, Any] = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    return found


def projects(storage: Path) -> set[str]:
    return {path.parent.name for path in storage.glob("collections/*/projects/*/project.yaml")}


def test_fr_imp_03_one_command_imports_a_chat(tmp_path: Path) -> None:
    export, storage = channel_export(tmp_path / "ChatExport_2026"), tmp_path / "storage"
    code, document = cli(storage, "import", export)
    assert code == 0, document
    [item] = document["packages"]
    assert (item["state"], item["status"]) == ("imported", "complete")
    assert item["project"]["name"] == "otkrytye-dannye"
    [warning] = item["warnings"]  # an agent reads only the JSON
    assert warning.startswith("files that the export does not have: 1 (larger than its limit: 1)")
    project = project_file(storage, "otkrytye-dannye")
    assert project["title"] == "Открытые данные"
    assert project["description"] == (
        "Telegram channel imported from the Telegram Desktop export ChatExport_2026."
    )
    assert project["target"] == {"path": str(export.resolve()), "type": "export.telegram_desktop"}
    assert project["strategy"] == {"id": "import.telegram_desktop"}
    code, document = cli(storage, "verify", "otkrytye-dannye")
    assert code == 0, document
    code, document = cli(storage, "search", "портал")
    assert code == 0 and "Новый набор" in json.dumps(document, ensure_ascii=False)
    code, document = cli(storage, "import", export / "result.json")
    assert code == 6
    assert "`maruvan run otkrytye-dannye`" in document["packages"][0]["message"]


def test_fr_imp_09_one_command_imports_a_zip(tmp_path: Path) -> None:
    export, storage = channel_export(tmp_path / "ChatExport_2026"), tmp_path / "storage"
    archive = pack(export, tmp_path / "data_channel.zip", "ChatExport_2026/")
    code, document = cli(storage, "import", archive)
    assert code == 0, document
    project = project_file(storage, "otkrytye-dannye")
    assert project["target"]["path"] == str(archive.resolve())
    assert project["description"].endswith("Telegram Desktop export data_channel.zip.")
    code, document = cli(storage, "verify", "otkrytye-dannye")
    assert code == 0, document
    data = pack(write_export(tmp_path / "Data", account(), ACCOUNT_FILES), tmp_path / "data.zip")
    code, document = cli(storage, "import", data)
    assert code == 2 and [one["id"] for one in document["packages"][0]["chats"]] == [100, 5, 42]
    code, document = cli(storage, "import", data, "--chat", "42")
    assert code == 0, document


def test_fr_imp_03_an_account_needs_a_choice(tmp_path: Path) -> None:
    export = write_export(tmp_path / "DataExport", account(), ACCOUNT_FILES)
    storage = tmp_path / "storage"
    code, document = cli(storage, "import", export)
    assert code == 2
    [item] = document["packages"]
    assert [(one["id"], one["title"], one["type"]) for one in item["chats"]] == [
        (100, 'Анна {"id": 1', "personal_chat"),
        (5, "Saved Messages", "saved_messages"),
        (42, "Закрытый канал", "public_channel"),
    ]
    assert "--chat" in item["message"]
    assert not projects(storage)
    code, document = cli(storage, "import", export, "--chat", "42", "--chat", "Saved Messages")
    assert code == 0, document
    assert projects(storage) == {"zakrytyy-kanal", "saved-messages"}
    assert project_file(storage, "zakrytyy-kanal")["strategy"]["options"] == {"chat": 42}
    code, document = cli(storage, "import", export, "--chat", "nobody")
    assert code == 2 and len(projects(storage)) == 2


def test_fr_imp_03_every_chat_gets_a_project(tmp_path: Path) -> None:
    """Also two with one title, one without a title, and one that cannot be read whole."""
    document = account()
    document["left_chats"]["list"] += [
        chat([message(1, "x")], name="Закрытый канал", id=43),
        chat([message(1, file="files/lost.bin")], name=None, type="personal_chat", id=44),
    ]
    export = write_export(tmp_path / "DataExport", document, ACCOUNT_FILES)
    storage = tmp_path / "storage"
    code, answer = cli(storage, "import", export, "--all-chats")
    assert code == 3, answer
    assert [item["exit_code"] for item in answer["packages"]] == [0, 0, 0, 0, 3]
    assert projects(storage) == {
        "anna-id-1",
        "saved-messages",
        "zakrytyy-kanal",
        "zakrytyy-kanal-43",
        "telegram-chat",
    }


def test_fr_imp_03_the_choice_is_for_telegram_only(tmp_path: Path) -> None:
    write_warc(tmp_path / "site.warc.gz")
    storage = tmp_path / "storage"
    code, document = cli(storage, "import", tmp_path / "site.warc.gz", "--all-chats")
    assert code == 2 and "no export of Telegram Desktop" in document["packages"][0]["message"]
    export = channel_export(tmp_path / "ChatExport")
    code, document = cli(storage, "import", export, "--all-chats", "--chat", "1")
    assert code == 2 and "not both" in document["message"]
    assert not projects(storage)
    code, document = cli(storage, "import", export, "--chat", str(CHANNEL))
    assert code == 0, document


def test_fr_imp_03_a_text_for_people(tmp_path: Path) -> None:
    export = write_export(tmp_path / "DataExport", account(), ACCOUNT_FILES)
    storage = str(tmp_path / "storage")
    result = CliRunner().invoke(app, ["import", str(export), "--storage", storage])
    assert result.exit_code == 2
    assert "  42  Закрытый канал (public_channel)" in result.stderr
    result = CliRunner().invoke(app, ["import", str(export), "--chat", "42", "--storage", storage])
    assert result.exit_code == 0, result.output
    assert "imported into default/zakrytyy-kanal (new project)" in result.stdout


def test_fr_imp_03_an_html_export_is_refused_with_advice(tmp_path: Path) -> None:
    (tmp_path / "ChatExport").mkdir()
    (tmp_path / "ChatExport/messages.html").write_text("<html>", encoding="utf-8")
    code, document = cli(tmp_path / "storage", "import", tmp_path / "ChatExport")
    assert code == 2 and "Machine-readable JSON" in document["packages"][0]["message"]


def test_fr_imp_03_the_path_does_not_name_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "ivan"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    export = channel_export(home / "Downloads/ChatExport")
    code, document = cli(tmp_path / "storage", "import", export)
    assert code == 0, document
    project = project_file(tmp_path / "storage", "otkrytye-dannye")
    assert project["target"]["path"] == "~/Downloads/ChatExport"
