"""The projects that ``maruvan import`` makes for an export of Telegram Desktop (ADR-0060)."""

from __future__ import annotations

import datetime as dt
import io
from collections.abc import Sequence
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from maruvan_core.drafts import portable_path, shorten, slugify

from .export import KINDS, Chat, chats_of
from .importer import choose
from .sources import export_at

WHAT = {"channel": "Telegram channel", "supergroup": "Telegram group", "group": "Telegram group"}


def chat_projects(path: Path, wanted: Sequence[str] = (), *, every: bool = False) -> list[str]:
    """The texts of the project files that import the chats of the export at ``path``, one for
    each: the only one, those that are ``wanted``, or ``every`` one."""
    path = path.expanduser().resolve()
    with export_at(path) as export:
        chats = chats_of(export.file)
    if every:
        chosen = chats
    else:
        found = [choose(chats, one) for one in wanted] or [choose(chats, None)]
        chosen = [chat for chat in chats if chat in found]
    taken: set[str] = set()
    return [_project(path, chat, _name(chat, taken), alone=len(chats) == 1) for chat in chosen]


def _name(chat: Chat, taken: set[str]) -> str:
    """A name for the project: two chats of an account may have one title."""
    number = str(chat.number) if chat.number is not None else "chat"
    name = slugify(chat.title) or f"telegram-{number}"
    if name in taken:
        name = f"{name}-{number}"
    taken.add(name)
    return name


def _project(path: Path, chat: Chat, name: str, *, alone: bool) -> str:
    doc = CommentedMap()
    doc["maruvan"] = "1.1"
    doc["kind"] = "project"
    doc["name"] = name
    doc["title"] = shorten(" ".join(chat.title.split()))
    what = WHAT.get(KINDS.get(chat.type, ""), "Telegram chat")
    doc["description"] = f"{what} imported from the Telegram Desktop export {path.name}."
    doc["target"] = CommentedMap(path=portable_path(path), type="export.telegram_desktop")
    strategy = CommentedMap(id="import.telegram_desktop")
    if not alone:
        chosen = chat.number if chat.number is not None else chat.title
        strategy["options"] = CommentedMap(chat=chosen)
    doc["strategy"] = strategy
    stamp = dt.datetime.now(dt.UTC).date().isoformat()
    doc.yaml_set_start_comment(f"Created by `maruvan import` on {stamp}.")
    yaml = YAML(typ="rt")
    yaml.width = 4096
    buffer = io.StringIO()
    yaml.dump(doc, buffer)
    return buffer.getvalue()


__all__ = ["chat_projects"]
