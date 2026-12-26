"""What an XWiki says of the pages and attachments that a capture does not have and those before
had (FR-VER-04, ADR-0049).

The list of pages proves nothing: XWiki leaves out what a guest may not view after it cut the
window, so a run of closed pages looks like the end. The wiki is asked about each known page that
is not in it. One answer is not enough:

- a closed page answers 401, whether it exists or not;
- 404 means that there is no such page, or that XWiki could not load it: an error of the database
  looks the same. ``…/history`` asks the database in another way. It has the versions of a page
  that is there, and is an empty list for one that is not.

Both answers together prove a deletion, when the history of a page of this capture still has
versions. The attachments come with their page, all of them, so what is not among them is gone.

The address of a page is made from its ``native_id``, a reference such as
``xwiki:Help.Guide.WebHome``. A wrong address would look like a deletion, so nothing is asked when
a name has characters that servers and proxies read in different ways.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from maruvan_core.checked import GONE, PRESENT

NO_PAGE = "no_page"
PAGE_GONE = "page_gone"
"""The reason of an attachment: its page is gone."""
NOT_ATTACHED = "not_attached"
SAVED = "saved"
ELSEWHERE = "saved_elsewhere"
"""The attachment is saved, under the id that this version of XWiki gives it."""
WITNESSES = 3
"""How many saved pages are tried as the witness: one may have been deleted a moment ago."""
UNSURE = frozenset("/\\%+;")
NESTED_SPACES = (7, 2)
"""The first version where ``A.B`` is a space in a space; before, it is a name with a dot."""
_VERSION = re.compile(r"XWiki (\d+)\.(\d+)")


@dataclass(frozen=True)
class PageName:
    spaces: tuple[str, ...]
    name: str

    @property
    def space(self) -> str:
        """The space as the list of pages writes it."""
        return ".".join(_escaped(one, ".:") for one in self.spaces)

    def reference(self, wiki: str) -> str:
        return f"{wiki}:{self.space}.{_escaped(self.name, '.')}"

    def path(self, wiki: str) -> str:
        """The address of the page under the root of the REST API."""
        above = "".join(f"/spaces/{quote(one, safe='')}" for one in self.spaces)
        return f"wikis/{quote(wiki, safe='')}{above}/pages/{quote(self.name, safe='')}"


def _escaped(name: str, separators: str) -> str:
    return "".join(f"\\{char}" if char in f"\\{separators}" else char for char in name)


def _unescaped(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", text)


def page_name(native_id: str, wiki: str) -> PageName | None:
    """The page of this wiki that ``native_id`` names; ``None`` when its address is not sure."""
    if not native_id.startswith(f"{wiki}:"):
        return None
    parts = re.findall(r"(?:[^.\\]|\\.)+", native_id[len(wiki) + 1 :])
    *spaces, name = [_unescaped(part) for part in parts] or [""]
    found = PageName(tuple(spaces), name)
    if not spaces or found.reference(wiki) != native_id:
        return None
    if any(one in (".", "..") or UNSURE & set(one) for one in (*spaces, name)):
        return None
    return found


def knows_nested_spaces(generator: str) -> bool:
    version = _VERSION.search(generator)
    return version is not None and (int(version[1]), int(version[2])) >= NESTED_SPACES


def file_of(native_id: str, pages: Collection[str]) -> tuple[str, str] | None:
    """The page and the name of an attachment, ``PAGE@NAME``. Both may have an ``@``, so the page
    has to be one of ``pages``; ``None`` when none is, or more than one."""
    found = [
        (native_id[:at], native_id[at + 1 :])
        for at, char in enumerate(native_id)
        if char == "@" and native_id[:at] in pages
    ]
    return found[0] if len(found) == 1 else None


def is_among(name: str, names: Collection[str]) -> bool:
    """Whether an attachment is one of ``names``: XWiki escapes the ``@`` of a name in an id only
    since about 11.5, so an update of the wiki gives the same file another id."""
    return name in names or _unescaped(name) in names


def page_line(native_id: str) -> dict[str, Any]:
    return {"kind": "page", "native_id": native_id, "state": GONE, "reason": NO_PAGE}


def file_line(native_id: str, page: str, reason: str) -> dict[str, Any]:
    return {
        "kind": "file",
        "native_id": native_id,
        "state": PRESENT if reason == ELSEWHERE else GONE,
        "reason": reason,
        "parent": {"kind": "page", "native_id": page},
    }


__all__ = [
    "ELSEWHERE",
    "NOT_ATTACHED",
    "NO_PAGE",
    "PAGE_GONE",
    "SAVED",
    "WITNESSES",
    "PageName",
    "file_line",
    "file_of",
    "is_among",
    "knows_nested_spaces",
    "page_line",
    "page_name",
]
