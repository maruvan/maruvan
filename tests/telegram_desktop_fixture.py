"""Exports of Telegram Desktop for the tests, written as its versions since 2018 write them."""

from __future__ import annotations

import json
import unicodedata
import zipfile
from pathlib import Path
from typing import Any

JPEG = b"\xff\xd8\xff\xe0" + b"photo" * 40 + b"\xff\xd9"
OGG = b"OggS" + b"\x00" * 60
NOT_INCLUDED = "(File not included. Change data exporting settings to download.)"
TOO_LARGE = "(File exceeds maximum size. Change data exporting settings to download.)"
UNAVAILABLE = "(File unavailable, please try again later)"
CHANNEL = 1234567890

Document = dict[str, Any]


def message(number: int, text: Any = "", **fields: Any) -> Document:
    """A message of the channel, as the version of 2026 writes it."""
    return {
        "id": number,
        "type": "message",
        "date": "2026-03-01T15:00:00",
        "date_unixtime": str(1772366400 + number * 60),
        "from": "Открытые данные",
        "from_id": f"channel{CHANNEL}",
        "text": text,
        "text_entities": [{"type": "plain", "text": text}] if isinstance(text, str) else text,
        **fields,
    }


def service(number: int, action: str, **fields: Any) -> Document:
    found = message(number, **fields)
    del found["from"], found["from_id"]
    return found | {
        "type": "service",
        "actor": "Открытые данные",
        "actor_id": f"channel{CHANNEL}",
        "action": action,
    }


def chat(messages: list[Document], **fields: Any) -> Document:
    return {
        "name": "Открытые данные",
        "type": "public_channel",
        "id": CHANNEL,
        **fields,
        "messages": messages,
    }


CHANNEL_MESSAGES = [
    service(1, "create_channel", title="Открытые данные"),
    message(
        2,
        [
            {"type": "plain", "text": "Новый набор 🎉 "},
            {"type": "bold", "text": "данных"},
            {"type": "plain", "text": ": "},
            {"type": "text_link", "text": "портал", "href": "https://data.example.org/a?b=1&c=2"},
            {"type": "plain", "text": "\nи "},
            {"type": "link", "text": "https://example.org/"},
        ],
        edited="2026-03-01T18:00:00",
        edited_unixtime="1772377200",
        reactions=[
            {"type": "emoji", "count": 12, "emoji": "👍"},
            {"type": "custom_emoji", "count": 2, "document_id": "stickers/own.tgs"},
        ],
    ),
    message(
        3,
        "Фото",
        photo="photos/photo_1@01-03-2026_15-03-00.jpg",
        photo_file_size=len(JPEG),
        width=800,
        height=600,
        author="Иван",
    ),
    message(
        4,
        file="files/Отчёт: итоги?.pdf",
        file_name="Отчёт: итоги?.pdf",
        file_size=9,
        mime_type="application/pdf",
        reply_to_message_id=2,
    ),
    message(
        5,
        file=TOO_LARGE,
        file_name="lecture.mp4",
        file_size=90_000_000,
        thumbnail="video_files/lecture.mp4_thumb.jpg",
        media_type="video_file",
        mime_type="video/mp4",
        duration_seconds=3600,
    ),
    message(
        6,
        file="voice_messages/audio_1.ogg",
        media_type="voice_message",
        mime_type="audio/ogg",
        duration_seconds=7,
        forwarded_from="Коллега",
        forwarded_from_id="user777",
    ),
    message(
        7,
        poll={
            "question": "Какой формат?",
            "closed": False,
            "total_voters": 30,
            "answers": [
                {"text": "JSON", "voters": 20, "chosen": False},
                {"text": "CSV", "voters": 10, "chosen": True},
            ],
        },
    ),
    message(
        8,
        place_name="Библиотека",
        address="ул. Примерная, 1",
        location_information={"latitude": 55.75, "longitude": 37.61},
    ),
    service(9, "pin_message", message_id=2),
]
CHANNEL_FILES = {
    "photos/photo_1@01-03-2026_15-03-00.jpg": JPEG,
    "files/Отчёт: итоги?.pdf": b"%PDF-1.4\n",
    "video_files/lecture.mp4_thumb.jpg": JPEG + b"thumb",
    "voice_messages/audio_1.ogg": OGG,
    "stickers/own.tgs": b"\x1f\x8btgs",
}


def dump(document: Document) -> bytes:
    """As Telegram Desktop writes it: with one space of indent and the letters as they are."""
    return json.dumps(document, ensure_ascii=False, indent=1).encode()


def write_export(folder: Path, document: Document, files: dict[str, bytes] | None = None) -> Path:
    """The folder of an export with these files. Returns the folder."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "result.json").write_bytes(dump(document))
    for name, content in (files or {}).items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return folder


class _Named(zipfile.ZipInfo):
    """A file whose name is written as Windows and macOS do: nothing says its encoding."""

    encoding = "cp866"

    def _encodeFilenameFlags(self) -> tuple[bytes, int]:
        name = self.filename
        if self.encoding == "utf-8":
            name = unicodedata.normalize("NFD", name)
        return name.encode(self.encoding), self.flag_bits & ~0x800


def pack(folder: Path, target: Path, prefix: str = "", encoding: str | None = None) -> Path:
    """A ZIP file with the files of an export below ``prefix``. Without an ``encoding`` the names
    are written as the standard says."""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                name = prefix + path.relative_to(folder).as_posix()
                info = _Named(name) if encoding else zipfile.ZipInfo(name)
                if isinstance(info, _Named) and encoding:
                    info.encoding = encoding
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, path.read_bytes())
    return target


def channel_export(folder: Path) -> Path:
    return write_export(folder, chat(CHANNEL_MESSAGES), CHANNEL_FILES)


def person(number: int, name: str, text: str, **fields: Any) -> Document:
    return message(number, text, **{"from": name, "from_id": f"user{number}00", **fields})


def account(**more: Any) -> Document:
    """The export of an account: what nobody may find in a package, and three chats."""
    return {
        "about": "Here is the data you requested.",
        "personal_information": {"user_id": 5, "phone_number": "+7 900 000 00 01"},
        "contacts": {"about": "", "list": [{"first_name": "Анна", "phone_number": "+7 900 1"}]},
        "sessions": {"about": "", "list": [{"last_ip": "192.0.2.15", "device_model": "PC"}]},
        "chats": {
            "about": "This page lists all chats.",
            "list": [
                chat(
                    [
                        person(1, "Анна", 'Привет, "messages": [ и {"type": "message"}'),
                        person(2, "Борис", "Фото", photo="chats/chat_1/photos/a.jpg"),
                    ],
                    name='Анна {"id": 1',
                    type="personal_chat",
                    id=100,
                ),
                {
                    "type": "saved_messages",
                    "id": 5,
                    "messages": [person(7, "Я", "Заметка", file=NOT_INCLUDED)],
                },
            ],
        },
        "left_chats": {
            "about": "Chats you left.",
            "list": [chat([message(1, "Последнее")], name="Закрытый канал", id=42)],
        },
        **more,
    }


ACCOUNT_FILES = {"chats/chat_1/photos/a.jpg": JPEG}


def old_chat(version: str) -> Document:
    """A group of an export of 2018 (``1.3``), 2021 (``2.6``) or the end of 2021 (``3.1``)."""
    group = {"1.3": None, "2.6": (2 << 32) + 555, "3.1": 555}[version]
    senders = {"1.3": None, "2.6": 777, "3.1": "user777"}[version]
    found: list[Document] = []
    for number, date in ((1, "2019-03-30T12:00:00"), (2, "2019-04-01T12:00:00")):
        one: Document = {"id": number, "type": "message", "date": date}
        if version != "3.1":
            one["edited"] = "1970-01-01T01:00:00"
        one["from"] = "Вера"
        if senders is not None:
            one["from_id"] = senders
        one["text"] = ["Смотри ", {"type": "link", "text": "example.org"}]
        found.append(one)
    found[1]["edited"] = "2019-04-01T13:00:00"
    document: Document = {"name": "Старая группа", "type": "private_supergroup"}
    if group is not None:
        document["id"] = group
    return {**document, "messages": found}
