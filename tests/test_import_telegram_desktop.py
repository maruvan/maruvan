"""Strategy ``import.telegram_desktop``: chats of Telegram Desktop (FR-IMP-03, ADR-0060)."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

import bagit
import pytest

from maruvan_core.errors import StorageUnavailable
from maruvan_core.events import Emitter
from maruvan_core.export import personal_data_reasons
from maruvan_core.feed import Feed
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import Storage
from maruvan_strategies.telegram_desktop import importer, sources
from maruvan_strategies.telegram_desktop.export import Messages, chats_of
from maruvan_strategies.telegram_desktop.messages import files_of, text_of
from telegram_desktop_fixture import (
    ACCOUNT_FILES,
    CHANNEL,
    CHANNEL_FILES,
    CHANNEL_MESSAGES,
    JPEG,
    NOT_INCLUDED,
    TOO_LARGE,
    UNAVAILABLE,
    account,
    channel_export,
    chat,
    dump,
    message,
    old_chat,
    pack,
    person,
    service,
    write_export,
)

PREFIX = f"c/{CHANNEL}"
RAW = "data/raw/telegram_desktop"


def write_project(folder: Path, path: str | Path, options: str = "", url: str = "") -> Path:
    project = folder / "chat.yaml"
    project.write_text(
        'maruvan: "1.1"\nkind: project\nname: chat\ntitle: A chat\n'
        f"description: An export of Telegram.\ntarget:\n  path: {json.dumps(str(path))}\n"
        + (f"  url: {url}\n" if url else "")
        + "strategy:\n  id: import.telegram_desktop\n"
        + (f"  options: {{{options}}}\n" if options else ""),
        encoding="utf-8",
    )
    return project


def run(
    tmp_path: Path, path: str | Path, options: str = "", url: str = "", **kwargs: Any
) -> RunResult:
    project = write_project(tmp_path, path, options, url)
    kwargs.setdefault("events", Emitter())
    return run_project(RunRequest(path=project, storage_root=tmp_path / "storage", **kwargs))


def capture_of(result: RunResult, code: int = 0) -> Path:
    assert result.exit_code == code, result.message
    assert result.capture_dir is not None
    return result.capture_dir


def entities(capture: Path, kind: str) -> dict[str, dict[str, Any]]:
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        found = [json.loads(line) for line in fh]
    counted = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))["stats"]
    for name, count in counted["entities"].items():
        assert sum(one["kind"] == name for one in found) == count, name
    return {one["native_id"]: one for one in found if one["kind"] == kind}


def messages(capture: Path, prefix: str = PREFIX) -> dict[int, dict[str, Any]]:
    found = entities(capture, "message")
    return {int(name.removeprefix(f"{prefix}/")): one for name, one in found.items()}


def coverage(result: RunResult) -> dict[str, Any]:
    assert result.manifest is not None
    found: dict[str, Any] = result.manifest["coverage"]
    return found


def rows(capture: Path, name: str = "files.jsonl") -> list[dict[str, Any]]:
    text = (capture / RAW / name).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def checked(capture: Path) -> dict[str, str]:
    path = capture / "data/normalized/checked.jsonl.gz"
    if not path.exists():
        return {}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return {line["native_id"]: line["reason"] for line in map(json.loads, fh)}


def warnings() -> tuple[Emitter, list[str]]:
    told: list[str] = []

    def listen(event: dict[str, Any]) -> None:
        if event.get("level") == "warning":
            told.append(str(event.get("message")))

    return Emitter(listen), told


@contextmanager
def computer_in(zone: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    if not hasattr(time, "tzset"):
        pytest.skip("Windows: the time zone of the computer cannot be changed for a test")
    with monkeypatch.context() as patch:
        patch.setenv("TZ", zone)
        time.tzset()
        yield
    time.tzset()


# --- one chat ------------------------------------------------------------------------------


def test_fr_imp_03_the_export_stays_as_it_is(tmp_path: Path) -> None:
    export = channel_export(tmp_path / "ChatExport")
    result = run(tmp_path, "ChatExport")
    capture = capture_of(result)
    original = (export / "result.json").read_bytes()
    assert (capture / RAW / "result.json").read_bytes() == original
    about = json.loads((capture / RAW / "import.json").read_text(encoding="utf-8"))
    assert about["source"] == {
        "name": "result.json",
        "bytes": len(original),
        "sha256": hashlib.sha256(original).hexdigest(),
        "chats": 1,
        "offset": 0,
    }
    saved = {row["source"]: row["path"] for row in rows(capture) if row["state"] == "saved"}
    assert set(saved) == set(CHANNEL_FILES)
    for source, path in saved.items():
        assert (capture / path).read_bytes() == CHANNEL_FILES[source]
    # a name that Windows does not take
    assert saved["files/Отчёт: итоги?.pdf"] == "data/files/files/Отчёт_ итоги_.pdf"
    bagit.Bag(str(capture)).validate()
    # raw_ref leads to the message in the file
    one = messages(capture)[3]["raw_ref"]
    assert one["artifact"] == f"{RAW}/result.json"
    place = int(one["locator"].removeprefix("offset:"))
    found, _ = json.JSONDecoder().raw_decode(original[place:].decode())
    assert found == CHANNEL_MESSAGES[2]


def test_fr_imp_03_messages_have_the_shape_of_mtproto(tmp_path: Path) -> None:
    channel_export(tmp_path / "ChatExport")
    result = run(tmp_path, "ChatExport")
    capture = capture_of(result)
    [channel] = entities(capture, "channel").values()
    assert channel["native_id"] == PREFIX and channel["title"] == "Открытые данные"
    assert channel["extra"]["chat_kind"] == "channel"
    found = messages(capture)
    assert sorted(found) == list(range(1, 10))
    assert found[1]["extra"]["service"] == "channel_create"
    second = found[2]
    assert second["url"] == f"https://t.me/{PREFIX}/2"
    assert second["created_at"] == "2026-03-01T12:02:00Z"
    assert second["edited_at"] == "2026-03-01T15:00:00Z" and second["extra"]["edited"] is True
    assert second["text"] == "Новый набор 🎉 данных: портал\nи https://example.org/"
    assert "<b>данных</b>" in second["content_html"]
    assert 'href="https://data.example.org/a?b=1&amp;c=2"' in second["content_html"]
    assert second["metrics"]["reactions"] == {"👍": 12, "custom:own.tgs": 2}
    assert second["author"]["entity_id"] == channel["id"]
    assert found[3]["author"]["name"] == "Иван"
    assert found[4]["reply_to_id"] == second["id"]
    assert found[6]["extra"]["forwarded_from"] == {
        "name": "Коллега",
        "url": None,
        "from_id": 777,
        "from_type": "user",
    }
    assert found[7]["extra"]["poll"] == {
        "question": "Какой формат?",
        "options": [{"text": "JSON", "voters": 20}, {"text": "CSV", "voters": 10}],
        "total_voters": 30,
        "closed": False,
    }
    assert found[8]["extra"]["media"]["lat"] == 55.75
    assert found[9]["extra"]["service"] == "pin_message"
    media = entities(capture, "media")
    assert {name: one["extra"]["type"] for name, one in media.items()} == {
        f"{PREFIX}/3/1": "photo",
        f"{PREFIX}/4/1": "document",
        f"{PREFIX}/6/1": "voice",
    }
    assert media[f"{PREFIX}/4/1"]["extra"]["name"] == "Отчёт: итоги?.pdf"
    assert found[3]["attachments"] == [{"entity_id": media[f"{PREFIX}/3/1"]["id"], "role": "photo"}]


def test_fr_imp_03_what_the_export_leaves_out_is_told_and_is_no_error(tmp_path: Path) -> None:
    write_export(
        tmp_path / "ChatExport",
        chat(
            [
                message(1, file=TOO_LARGE, file_name="a.mp4", media_type="video_file"),
                message(2, photo=NOT_INCLUDED),
                message(3, file=f"b.zip {UNAVAILABLE}"),
            ]
        ),
    )
    events, told = warnings()
    result = run(tmp_path, "ChatExport", events=events)
    capture = capture_of(result)
    assert coverage(result)["complete"] is True
    assert coverage(result)["media"] == {"saved": 0, "left_out": 3}
    assert {one["reason"] for one in coverage(result)["skipped"]} == {
        "file_size",
        "file_type",
        "unavailable",
    }
    assert any("export the chat again" in one for one in told), told
    assert checked(capture) == {
        f"{PREFIX}/1/1": "file_size",
        f"{PREFIX}/2/1": "file_type",
        f"{PREFIX}/3/1": "unavailable",
    }
    assert messages(capture)[1]["extra"]["media"] == {
        "type": "video",
        "state": "skipped",
        "reason": "file_size",
        "name": "a.mp4",
    }


def test_fr_imp_03_a_file_that_is_not_there_makes_the_capture_partial(tmp_path: Path) -> None:
    export = channel_export(tmp_path / "ChatExport")
    (export / "voice_messages/audio_1.ogg").unlink()
    result = run(tmp_path, "ChatExport")
    capture = capture_of(result, 3)
    assert "does not have: 1" in str(result.message)
    assert {"reason": "missing", "count": 1} in coverage(result)["skipped"]
    assert messages(capture)[6]["extra"]["media"]["reason"] == "missing"


def test_nfr_sec_nothing_outside_the_folder_is_taken(tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    sources = ["../secret.txt", str(tmp_path / "secret.txt"), "files/link.txt", "files/\x00"]
    export = write_export(
        tmp_path / "ChatExport",
        chat([message(n, file=source) for n, source in enumerate(sources, 1)]),
        {"files/a.txt": b"a"},
    )
    with suppress(OSError):  # Windows without the right to make links: it is only missing
        (export / "files/link.txt").symlink_to(tmp_path / "secret.txt")
    capture = capture_of(run(tmp_path, "ChatExport"), 3)
    assert {row["state"] for row in rows(capture)} == {"missing"}
    assert not (capture / "data/files").exists()


def test_fr_sto_12_two_names_that_become_one(tmp_path: Path) -> None:
    files = {"files/a?.txt": b"1", "files/a*.txt": b"2"}
    if os.name == "nt":
        pytest.skip("Windows has no such names")
    write_export(
        tmp_path / "ChatExport",
        chat([message(n, file=source) for n, source in enumerate(files, 1)]),
        files,
    )
    capture = capture_of(run(tmp_path, "ChatExport"))
    saved = {row["source"]: (capture / row["path"]).read_bytes() for row in rows(capture)}
    assert saved == files


def test_fr_imp_03_the_name_of_the_channel_comes_from_the_project(tmp_path: Path) -> None:
    """An export does not have it; with it the messages are those of the other strategies."""
    channel_export(tmp_path / "ChatExport")
    capture = capture_of(run(tmp_path, "ChatExport", url="https://t.me/s/opendata"))
    [channel] = entities(capture, "channel").values()
    assert channel["native_id"] == "opendata" and channel["url"] == "https://t.me/opendata"
    found = messages(capture, "opendata")
    assert found[2]["url"] == "https://t.me/opendata/2"


def test_fr_imp_03_people_of_a_group(tmp_path: Path) -> None:
    write_export(
        tmp_path / "ChatExport",
        chat(
            [
                person(-999_999_990, "Анна", "Раньше", from_id="user100"),
                person(1, "Анна", "Раз"),
                person(2, "Борис", "Два", reply_to_message_id=1),
                person(2, "Борис", "Два"),
                {**person(3, "", ""), "from": None},
                message(4, "От группы"),
                message(5, "Ответ", reply_to_message_id=1, reply_to_peer_id="channel9"),
                {"id": 6, "type": "unsupported"},
            ],
            type="private_supergroup",
        ),
    )
    result = run(tmp_path, "ChatExport")
    capture = capture_of(result)
    assert coverage(result)["messages"] == {"saved": 7, "repeated": 1}
    people = entities(capture, "account")
    assert {name: one["title"] for name, one in people.items()} == {
        "user/100": "Анна",
        "user/200": "Борис",
        "user/300": None,
    }
    found = messages(capture)
    assert found[-999_999_990]["url"] is None
    assert found[2]["author"]["entity_id"] == people["user/200"]["id"]
    assert found[2]["reply_to_id"] == found[1]["id"]
    assert found[4]["author"]["native_id"] == PREFIX
    assert found[5]["reply_to_id"] is None
    assert found[5]["extra"]["reply_to"] == {"id": 1, "chat": "channel/9"}
    assert found[6]["extra"]["media"] == {"type": "unsupported"}
    assert found[6]["created_at"] is None


def test_fr_imp_03_an_empty_chat_is_a_capture_too(tmp_path: Path) -> None:
    write_export(tmp_path / "ChatExport", chat([]))
    result = run(tmp_path, "ChatExport")
    assert coverage(result)["messages"]["saved"] == 0
    assert len(entities(capture_of(result), "channel")) == 1


def test_fr_imp_03_a_phone_stays_in_the_raw_layer(tmp_path: Path) -> None:
    write_export(
        tmp_path / "ChatExport",
        chat(
            [
                message(
                    1,
                    contact_information={"first_name": "Анна", "phone_number": "+7 900 0000001"},
                    contact_vcard="contacts/contact_1.vcard",
                )
            ]
        ),
        {"contacts/contact_1.vcard": b"BEGIN:VCARD\nTEL:+79000000001\nEND:VCARD\n"},
    )
    capture = capture_of(run(tmp_path, "ChatExport"))
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        text = fh.read()
    assert "900" not in text
    assert messages(capture)[1]["extra"]["media"] == {"type": "contact"}
    assert [row["role"] for row in rows(capture)] == ["vcard"]


# --- text and files of one message ----------------------------------------------------------


def test_fr_ent_04_formatting_counts_as_the_telegram_api() -> None:
    parts = [
        "🎉 ",
        {"type": "bold", "text": "жирный"},
        {"type": "pre", "text": "x = 1", "language": "python"},
        {"type": "strikethrough", "text": "нет"},
        {"type": "spoiler", "text": "тайна"},
        {"type": "text_link", "text": "без адреса"},
        {"type": "mention", "text": "@opendata"},
        7,
    ]
    text, marks = text_of({"text": parts})
    assert text == "🎉 жирныйx = 1неттайнабез адреса@opendata"
    assert [(one.type, one.offset, one.length) for one in marks] == [
        ("bold", 3, 6),
        ("pre", 9, 5),
        ("strike", 14, 3),
        ("mention", 32, 9),
    ]
    assert marks[1].language == "python"


def test_fr_imp_03_a_rich_message_gives_its_text_and_files() -> None:
    def plain(text: str) -> dict[str, Any]:
        return {"type": "plain", "text": text}

    rich = {
        "blocks": [
            {"type": "heading", "level": 1, "text": {"type": "bold", "text": plain("Отчёт")}},
            {
                "type": "paragraph",
                "text": {
                    "type": "concat",
                    "text": [
                        plain("Смотри "),
                        {"type": "url", "href": "https://example.org/", "text": plain("сюда")},
                    ],
                },
            },
            {
                "type": "photo",
                "photo": "photos/1.jpg",
                "photo_file_size": 5,
                "caption": {"text": plain("Подпись"), "credit": {"type": "empty"}},
            },
            {"type": "video", "file_skip_reason": "file_size", "file_name": "v.mp4"},
            {"type": "list", "items": [{"content": "text", "text": plain("раз")}]},
            {"type": "quote", "content": "text", "text": plain("цитата")},
            {"type": "math", "formula": "a^2"},
        ]
    }
    text, marks = text_of({"rich_message": rich})
    assert text == "Отчёт\nСмотри сюда\nПодпись\nраз\nцитата\na^2"
    assert [(one.type, one.offset, one.length, one.url) for one in marks] == [
        ("bold", 0, 5, None),
        ("text_url", 13, 4, "https://example.org/"),
    ]
    files = list(files_of({"rich_message": rich}))
    assert [(one.type, one.source, one.reason) for one in files] == [
        ("photo", "photos/1.jpg", None),
        ("video", None, "file_size"),
    ]


def test_fr_imp_03_several_files_of_a_rich_message(tmp_path: Path) -> None:
    blocks = [
        {"type": "photo", "photo": "photos/1.jpg"},
        {"type": "photo", "photo_skip_reason": "file_type"},
        {"type": "audio", "file_skip_reason": "file_size"},
    ]
    write_export(
        tmp_path / "ChatExport",
        chat([message(1, rich_message={"blocks": blocks})]),
        {"photos/1.jpg": JPEG},
    )
    capture = capture_of(run(tmp_path, "ChatExport"))
    one = messages(capture)[1]
    assert set(entities(capture, "media")) == {f"{PREFIX}/1/1"}
    assert [item["type"] for item in one["extra"]["unavailable_media"]] == ["photo", "audio"]
    assert checked(capture) == {f"{PREFIX}/1/2": "file_type", f"{PREFIX}/1/3": "file_size"}


def test_fr_imp_03_a_list_of_tasks_is_text() -> None:
    todo = {"title": "Дела", "answers": [{"text": "раз", "id": 1}, {"text": ["два"], "id": 2}]}
    assert text_of({"text": "", "todo_list": todo})[0] == "Дела\n• раз\n• два"


# --- exports of older versions ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "prefix"), [("1.3", "export/staraya-gruppa"), ("2.6", "c/555"), ("3.1", "c/555")]
)
def test_fr_imp_03_older_exports(tmp_path: Path, version: str, prefix: str) -> None:
    write_export(tmp_path / "ChatExport", old_chat(version))
    capture = capture_of(run(tmp_path, "ChatExport", 'timezone: "+05:30"'))
    found = messages(capture, prefix)
    assert found[1]["created_at"] == "2019-03-30T06:30:00Z"
    assert found[1]["edited_at"] is None and "edited" not in found[1]["extra"]
    assert found[2]["edited_at"] == "2019-04-01T07:30:00Z"
    assert found[1]["author"]["name"] == "Вера"
    assert found[1]["author"]["native_id"] == (None if version == "1.3" else "user/777")
    assert 'href="https://example.org"' in found[1]["content_html"]


def test_fr_imp_03_old_times_are_of_the_computer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clocks went forward in Berlin on 31 March 2019, between the two messages."""
    write_export(tmp_path / "ChatExport", old_chat("3.1"))
    events, told = warnings()
    with computer_in("Europe/Berlin", monkeypatch):
        capture = capture_of(run(tmp_path, "ChatExport", events=events))
    found = messages(capture, "c/555")
    assert found[1]["created_at"] == "2019-03-30T11:00:00Z"
    assert found[2]["created_at"] == "2019-04-01T10:00:00Z"
    assert any("timezone" in one for one in told)
    about = json.loads((capture / RAW / "import.json").read_text(encoding="utf-8"))
    assert [one["minutes"] for one in about["utc_offsets"]] == [60, 120]


def test_fr_imp_03_a_wrong_time_zone_is_refused(tmp_path: Path) -> None:
    write_export(tmp_path / "ChatExport", old_chat("3.1"))
    for zone in ("Mars/Base", "+30:00", "../etc/passwd"):
        result = run(tmp_path, "ChatExport", f'timezone: "{zone}"')
        assert result.exit_code != 0 and result.capture_dir is None


# --- an account ---------------------------------------------------------------------------------


def test_fr_imp_03_only_the_chosen_chat_goes_into_the_package(tmp_path: Path) -> None:
    write_export(tmp_path / "DataExport", account(), ACCOUNT_FILES)
    result = run(tmp_path, "DataExport", "chat: 100")
    capture = capture_of(result)
    piece = json.loads((capture / RAW / "result.json").read_text(encoding="utf-8"))
    assert piece == account()["chats"]["list"][0]  # and the file is JSON of its own
    texts = [one["text"] for one in messages(capture, "user/100").values()]
    assert texts == ['Привет, "messages": [ и {"type": "message"}', "Фото"]
    for path in capture.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            content = gzip.decompress(content) if path.suffix == ".gz" else content
            for private in ("900 000", "192.0.2.15", "Заметка", "Закрытый канал"):
                assert private.encode() not in content, path
    assert personal_data_reasons(capture) == ["import"]


@pytest.mark.parametrize("wanted", ["Закрытый канал", "42", '"42"'])
def test_fr_imp_03_a_chat_by_name_or_number(tmp_path: Path, wanted: str) -> None:
    write_export(tmp_path / "DataExport", account(), ACCOUNT_FILES)
    capture = capture_of(run(tmp_path, "DataExport", f"chat: {wanted}"))
    assert messages(capture, "c/42")[1]["text"] == "Последнее"
    assert personal_data_reasons(capture) == []  # a public channel


def test_fr_imp_03_without_a_choice_the_chats_are_listed(tmp_path: Path) -> None:
    write_export(tmp_path / "DataExport", account(), ACCOUNT_FILES)
    for options in ("", "chat: 43"):
        result = run(tmp_path, "DataExport", options)
        assert result.exit_code == 2
        for line in ("42  Закрытый канал (public_channel)", "5  Saved Messages (saved_messages)"):
            assert line in str(result.message)
    twice = account()
    twice["left_chats"]["list"].append(chat([], name="Закрытый канал", id=43))
    write_export(tmp_path / "DataExport", twice)
    result = run(tmp_path, "DataExport", "chat: Закрытый канал")
    assert result.exit_code == 2 and "give the number" in str(result.message)


# --- damage ---------------------------------------------------------------------------------------


def test_fr_imp_03_a_damaged_message_does_not_hide_the_others(tmp_path: Path) -> None:
    export = channel_export(tmp_path / "ChatExport")
    data = (export / "result.json").read_bytes()
    (export / "result.json").write_bytes(
        data.replace(b'"text": "\xd0\xa4\xd0\xbe', b'"text": {\xff', 1)
    )
    result = run(tmp_path, "ChatExport")
    capture = capture_of(result, 3)
    assert sorted(messages(capture)) == [1, 2, 4, 5, 6, 7, 8, 9]
    assert {"reason": "damaged", "count": 1} in coverage(result)["skipped"]
    about = json.loads((capture / RAW / "import.json").read_text(encoding="utf-8"))
    [place] = about["damage"]
    assert json.loads(data[place:].split(b",", 1)[0] + b"}") == {"id": 3}


@pytest.mark.parametrize("part", [0.3, 0.6, 0.999])
def test_fr_imp_03_an_export_that_ends_early(tmp_path: Path, part: float) -> None:
    export = channel_export(tmp_path / "ChatExport")
    data = (export / "result.json").read_bytes()
    cut = data[: int(len(data) * part)]
    (export / "result.json").write_bytes(cut)
    result = run(tmp_path, "ChatExport")
    capture = capture_of(result, 3)
    assert "ends early" in str(result.message)
    found = sorted(messages(capture))
    whole = [one for one in CHANNEL_MESSAGES if json.dumps(one["date_unixtime"]).encode() in cut]
    assert found == list(range(1, len(found) + 1)) and len(whole) - 1 <= len(found) <= len(whole)
    assert (capture / RAW / "result.json").read_bytes() == cut


def test_fr_imp_03_bytes_that_are_no_text_are_replaced(tmp_path: Path) -> None:
    export = write_export(tmp_path / "ChatExport", chat([message(1, "плохо?")]))
    data = (export / "result.json").read_bytes()
    (export / "result.json").write_bytes(data.replace("плохо?".encode(), b"\xff\\ud83d ok"))
    capture = capture_of(run(tmp_path, "ChatExport"))
    assert messages(capture)[1]["text"] == "\ufffd\ufffd ok"


def test_the_reader_finds_every_message_across_its_parts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A message, a letter and the end of the chat may lie on the border of two parts."""
    document = account()
    document["chats"]["list"][0]["messages"] = [message(n, "🎉й" * (n % 7)) for n in range(1, 40)]
    path = tmp_path / "result.json"
    path.write_bytes(dump(document))
    data = path.read_bytes()
    for size in range(150, 420, 7):
        monkeypatch.setattr("maruvan_strategies.telegram_desktop.export.CHUNK", size)
        monkeypatch.setattr("maruvan_strategies.telegram_desktop.export.BLOCK", size)
        with path.open("rb") as stream:
            for one, source in zip(
                chats_of(path),
                [*document["chats"]["list"], *document["left_chats"]["list"]],
                strict=True,
            ):
                read = Messages(stream, one)
                assert [found for _, found in read] == source["messages"]
                assert not read.damage and read.end is not None
                assert json.loads(data[one.start : read.end]) == source


def test_fr_imp_03_what_is_no_export_is_refused(tmp_path: Path) -> None:
    (tmp_path / "html").mkdir()
    (tmp_path / "html/messages.html").write_text("<html>", encoding="utf-8")
    (tmp_path / "other").mkdir()
    (tmp_path / "other/result.json").write_text('{"messages": [{"id": 1}]}', encoding="utf-8")
    (tmp_path / "empty").mkdir()
    for name, code, text in (
        ("html", 2, "Machine-readable JSON"),
        ("other", 5, "has no chats"),
        ("empty", 2, "has no result.json"),
    ):
        result = run(tmp_path, name)
        assert (result.exit_code, result.capture_dir) == (code, None), result.message
        assert text in str(result.message)


# --- a ZIP file (FR-IMP-09) -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("prefix", "encoding"),
    [
        ("", None),
        ("ChatExport_2026-12-30/", None),
        ("Архив/ChatExport/", "cp866"),
        ("Архив/", "utf-8"),
    ],
)
def test_fr_imp_09_a_zip_gives_what_the_folder_gives(
    tmp_path: Path, prefix: str, encoding: str | None
) -> None:
    export = channel_export(tmp_path / "ChatExport")
    folder = capture_of(run(tmp_path, "ChatExport"))
    pack(export, tmp_path / "chat.zip", prefix, encoding)
    (tmp_path / "other").mkdir()
    shutil.move(tmp_path / "chat.zip", tmp_path / "other")
    result = run(tmp_path / "other", "chat.zip")
    packed = capture_of(result)
    for name in ("result.json", "files.jsonl"):
        assert (packed / RAW / name).read_bytes() == (folder / RAW / name).read_bytes()
    for name in CHANNEL_FILES:
        safe = {"files/Отчёт: итоги?.pdf": "files/Отчёт_ итоги_.pdf"}.get(name, name)
        found = packed / "data/files" / safe
        assert found.read_bytes() == CHANNEL_FILES[name], name
    for kind in ("channel", "message", "media"):
        one, other = entities(folder, kind), entities(packed, kind)
        assert one.keys() == other.keys()
        for key, entity in one.items():
            for field in ("text", "file", "created_at", "extra"):
                assert entity.get(field) == other[key].get(field), (key, field)
    about = json.loads((packed / RAW / "import.json").read_text(encoding="utf-8"))
    original = json.loads((folder / RAW / "import.json").read_text(encoding="utf-8"))
    data = (tmp_path / "other/chat.zip").read_bytes()
    assert about.pop("archive") == {
        "name": "chat.zip",
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    assert about == original
    bagit.Bag(str(packed)).validate()


def test_fr_imp_09_a_chat_of_an_account_in_a_zip(tmp_path: Path) -> None:
    export = write_export(tmp_path / "DataExport", account(), ACCOUNT_FILES)
    pack(export, tmp_path / "data.zip", "DataExport/")
    capture = capture_of(run(tmp_path, "data.zip", "chat: 100"))
    assert [row["state"] for row in rows(capture)] == ["saved"]
    plan = run(tmp_path, "data.zip", "chat: 100", dry_run=True).plan
    assert plan is not None
    assert (plan["estimate"]["messages"], plan["estimate"]["files"]) == (2, 1)


def test_fr_imp_09_a_damaged_file_of_a_zip_is_told(tmp_path: Path) -> None:
    export = channel_export(tmp_path / "ChatExport")
    path = pack(export, tmp_path / "chat.zip")
    with zipfile.ZipFile(path) as archive:
        info = archive.getinfo("voice_messages/audio_1.ogg")
        at = info.header_offset + 30 + len(info.filename)
    data = bytearray(path.read_bytes())
    data[at + 2 : at + 8] = b"\xff" * 6
    path.write_bytes(data)
    events, said = warnings()
    result = run(tmp_path, "chat.zip", events=events)
    capture = capture_of(result, 3)
    assert coverage(result)["complete"] is False
    assert any("voice_messages/audio_1.ogg is damaged" in line for line in said), said
    assert len(entities(capture, "message")) == len(CHANNEL_MESSAGES)
    assert not (capture / "data/files/voice_messages/audio_1.ogg").exists()


def test_fr_imp_09_what_cannot_be_read_says_what_to_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    export = channel_export(tmp_path / "ChatExport")

    def write(name: str, files: dict[str, bytes]) -> None:
        with zipfile.ZipFile(tmp_path / name, "w") as archive:
            for path, content in files.items():
                archive.writestr(path, content)

    document = (export / "result.json").read_bytes()
    write("nothing.zip", {"notes.txt": b"x"})
    write("html.zip", {"ChatExport/messages.html": b"<html>"})
    write("two.zip", {"one/result.json": document, "two/result.json": document})
    write("deep.zip", {"a/b/c/result.json": document})
    write("outside.zip", {"../result.json": document})
    write("other.zip", {"result.json": b'{"messages": [{"id": 1}]}'})
    data = bytearray(pack(export, tmp_path / "password.zip").read_bytes())
    for mark, flags in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        at = -1
        while (at := data.find(mark, at + 1)) >= 0:
            data[at + flags] |= 1
    (tmp_path / "password.zip").write_bytes(data)
    for name, code, text in (
        ("nothing.zip", 2, "has no result.json"),
        ("html.zip", 2, "Machine-readable JSON"),
        ("two.zip", 2, "has 2 exports"),
        ("deep.zip", 2, "too deep"),
        ("outside.zip", 2, "has no result.json"),
        ("other.zip", 5, "has no chats"),
        ("password.zip", 2, "unpack it"),
    ):
        result = run(tmp_path, name)
        assert (name, result.exit_code, result.capture_dir) == (name, code, None), result.message
        assert text in str(result.message), name
    usage = shutil.disk_usage(tmp_path)._replace(free=sources.SPACE_MARGIN + 100)
    monkeypatch.setattr(sources.shutil, "disk_usage", lambda _: usage)
    pack(export, tmp_path / "chat.zip")
    result = run(tmp_path, "chat.zip")
    assert result.exit_code == 2 and "FR-JOB-09" in str(result.message)


# --- running -------------------------------------------------------------------------------------


def test_fr_job_06_an_import_goes_on_with_the_files_that_are_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    channel_export(tmp_path / "ChatExport")
    real = importer.DesktopImport._copy
    asked: list[str] = []

    def once(self: Any, ref: Any, copied: Any) -> Any:
        asked.append(ref.source)
        if len(asked) == 3:
            raise StorageUnavailable("the disk is gone")
        return real(self, ref, copied)

    monkeypatch.setattr(importer.DesktopImport, "_copy", once)
    assert run(tmp_path, "ChatExport").exit_code == 8
    capture = capture_of(run(tmp_path, "ChatExport"))
    assert len(asked) == len(CHANNEL_FILES) + 1 and asked[2] == asked[3]
    assert len(entities(capture, "media")) == 3
    bagit.Bag(str(capture)).validate()


def test_fr_job_09_a_full_disk_is_told_before_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    channel_export(tmp_path / "ChatExport")
    usage = shutil.disk_usage(tmp_path)._replace(free=importer.SPACE_MARGIN + 100)
    monkeypatch.setattr(importer.shutil, "disk_usage", lambda _: usage)
    result = run(tmp_path, "ChatExport")
    assert result.exit_code == 2 and "FR-JOB-09" in str(result.message)


def test_fr_str_07_a_dry_run_counts_the_messages(tmp_path: Path) -> None:
    export = channel_export(tmp_path / "ChatExport")
    result = run(tmp_path, "ChatExport", dry_run=True)
    assert result.plan is not None
    size = (export / "result.json").stat().st_size + sum(map(len, CHANNEL_FILES.values()))
    found = result.plan["estimate"]
    assert (found["messages"], found["files"], found["bytes"]) == (9, 5, size)
    assert result.plan["chat"]["id"] == CHANNEL


def test_fr_ver_02_a_newer_export_has_new_messages_and_nothing_is_gone(tmp_path: Path) -> None:
    """An export may have only a period, and does not say so."""
    channel_export(tmp_path / "ChatExport")
    capture_of(run(tmp_path, "ChatExport"))
    again = run(tmp_path, "ChatExport")
    assert again.changes is not None and not any(again.changes.values()), again.changes
    later = [*CHANNEL_MESSAGES[3:], message(10, "Новое"), service(11, "phone_call")]
    write_export(tmp_path / "ChatExport", chat(later))
    newer = run(tmp_path, "ChatExport")
    capture_of(newer)
    assert newer.changes is not None
    assert newer.changes["new"] == 2
    assert not newer.changes.get("deleted") and not newer.changes.get("gone"), newer.changes


def test_fr_view_20_the_viewer_shows_the_chat(tmp_path: Path) -> None:
    channel_export(tmp_path / "ChatExport")
    capture = capture_of(run(tmp_path, "ChatExport"))
    feed = Feed(capture, Storage(tmp_path / "storage"))
    try:
        page = feed.page(limit=20)
    finally:
        feed.close()
    assert len(page["items"]) == 9
    [lost] = [media for one in page["items"] for media in one["media"] if media["reason"]]
    assert (lost["kind"], lost["reason"], lost["name"]) == ("video", "file_size", "lecture.mp4")
