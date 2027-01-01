"""Folders as wparc and ydiskarc write them, for the tests of ``import.wparc`` and
``import.ydiskarc`` (FR-IMP-04, ADR-0061).

The records of WordPress are those of ``wordpress_fixture``. The answers of Yandex Disk have the
form of the real API: ``_embedded`` with the items of one folder, temporary links with a signature.
Everything is made up.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
from pathlib import Path
from typing import Any

import wordpress_fixture as wp
from maruvan_strategies.wordpress.entities import PRIVATE_FIELDS

LINK = "https://disk.yandex.ru/d/AbCdEf123"
SHORT_LINK = "https://yadi.sk/d/AbCdEf123"
CREATED, MODIFIED = "2024-05-01T10:00:00+00:00", "2024-06-02T12:30:00+00:00"
SIGNED = "https://downloader.disk.yandex.ru/disk/0123abcd?uid=0&tknv=v2"
REPORT = b"%PDF-1.4 report " * 40
TREE: dict[str, Any] = {
    "readme.txt": b"Shared folder of the project\n",
    "Документы": {"отчёт 2024.pdf": REPORT, "notes.txt": b"notes"},
    "photos": {"2024": {"a.jpg": b"\xff\xd8\xff\xe0JFIF" + b"\x00" * 300}},
}


def jsonl(rows: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)


def write(path: Path, content: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    return path


def wparc_output(
    folder: Path, *, files: bool = True, index: bool = True, login: bool = False
) -> Path:
    """What ``wparc dump`` and, with ``files``, ``wparc getfiles`` leave in ``folder``; with
    ``login`` the records have the fields that only an editor sees. The medium 23 of the list is
    never there: the site did not have it."""
    data = folder / "data"
    if index:
        write(data / "wp-json.json", json.dumps(wp.index(), ensure_ascii=False))
    for route, rows in wp.LISTS.items():
        if not login:
            rows = [{k: v for k, v in row.items() if k not in PRIVATE_FIELDS} for row in rows]
        write(data / f"{route.strip('/').replace('/', '_')}.jsonl", jsonl(rows))
    for route, document in wp.DICTS.items():
        write(data / f"{route.strip('/').replace('/', '_')}.json", json.dumps(document))
    if files:
        for path, (body, _) in wp.FILES.items():
            write(folder / "files" / path.lstrip("/"), body)
        write(folder / ".wparc_checkpoint.json", '{"downloaded_files": []}')
    return folder


def without_lost_media(folder: Path) -> Path:
    """The output of a site whose media are all there."""
    path = folder / "data/wp_v2_media.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    path.write_text(jsonl([row for row in rows if row["id"] in (20, 21)]), encoding="utf-8")
    return folder


def _item(path: str, node: Any) -> dict[str, Any]:
    name = path.rsplit("/", 1)[-1]
    item: dict[str, Any] = {
        "name": name,
        "path": path,
        "created": CREATED,
        "modified": MODIFIED,
        "resource_id": "1130000001:" + hashlib.sha256(path.encode()).hexdigest(),
        "revision": 1714557600000000,
        "public_key": "abcdefghijklmnop+qrstuvwxyz==",
    }
    if isinstance(node, dict):
        return {**item, "type": "dir"}
    return {
        **item,
        "type": "file",
        "size": len(node),
        "md5": hashlib.md5(node, usedforsecurity=False).hexdigest(),
        "sha256": hashlib.sha256(node).hexdigest(),
        "mime_type": mimetypes.guess_type(name)[0] or "application/octet-stream",
        "media_type": "document",
        "antivirus_status": "clean",
        "file": SIGNED,
        "preview": SIGNED,
    }


def folder_answer(
    path: str, node: dict[str, Any], *, name: str = "Архив", more: int = 0, limit: int = 1000
) -> dict[str, Any]:
    """The answer of the API about a folder that has ``more`` items than the answer lists."""
    items = [_item(f"{path.rstrip('/')}/{child}", node[child]) for child in list(node)[:limit]]
    document = _item(path, node)
    if path == "/":
        document.update(name=name, public_url=SHORT_LINK)
    document["_embedded"] = {
        "items": items,
        "limit": limit,
        "offset": 0,
        "total": len(node) + more,
        "path": path,
    }
    return document


def ydiskarc_output(
    folder: Path, tree: dict[str, Any] | None = None, *, files: bool = True, more: int = 0
) -> Path:
    """What ``ydiskarc sync`` leaves in ``folder``; without ``files`` what ``--nofiles`` does."""

    def store(path: str, node: dict[str, Any]) -> None:
        here = folder.joinpath(*(name.strip() for name in path.split("/") if name.strip()))
        answer = folder_answer(path, node, more=more if path == "/" else 0)
        write(here / "_metadata.json", json.dumps(answer, ensure_ascii=False))
        for name, child in node.items():
            if isinstance(child, dict):
                store(f"{path.rstrip('/')}/{name}", child)
            elif files:
                write(here / name.strip(), child)

    store("/", TREE if tree is None else tree)
    return folder


def ydiskarc_file(folder: Path, body: bytes, *, name: str, saved_as: str = "dump.zip") -> Path:
    """What ``ydiskarc full -m`` leaves of a link to one file."""
    answer = {**_item(f"/{name}", body), "path": "/", "public_url": "https://yadi.sk/i/OneFile99"}
    write(folder / "_metadata.json", json.dumps(answer, ensure_ascii=False))
    write(folder / saved_as, body)
    return folder


__all__ = [
    "LINK",
    "REPORT",
    "SHORT_LINK",
    "TREE",
    "folder_answer",
    "jsonl",
    "without_lost_media",
    "wparc_output",
    "write",
    "ydiskarc_file",
    "ydiskarc_output",
]
