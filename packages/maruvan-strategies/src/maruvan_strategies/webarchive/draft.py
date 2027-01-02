"""The project that ``maruvan import`` makes for a web archive (ADR-0059)."""

from __future__ import annotations

import datetime as dt
import io
from pathlib import Path
from typing import IO

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from maruvan_core.drafts import portable_path, shorten, slugify
from maruvan_core.warc import mask_url

from ..filetypes import HTML_TYPES
from .records import Damage, Hashing, Unpacked, Unxz, is_gzip, is_xz, per_record, scan
from .sources import DamagedArchive, Source, Wacz, kind_of, sources_at

LOOKED_AT = 8 * 1024 * 1024
"""The first page of a WARC file is looked for in so many bytes at its beginning."""


def archive_project(
    path: Path,
    *,
    called: str | None = None,
    target_path: str | None = None,
    made_by: str = "maruvan import",
) -> str:
    """The text of a project file that imports the web archive at ``path``. Its title and its
    address are those that the archive has; otherwise the name of the file and its first page.

    ``called`` is what the user knows a folder as whose name says nothing, and ``target_path``
    is the path in the file when the archive goes to another place before it is imported."""
    path = path.expanduser().resolve()
    sources = [source for source in sources_at(path) if source.kind != "unread"]
    if not any(_has_records(source) for source in sources):  # no project is left behind
        raise DamagedArchive(f"{path} has no WARC records that can be read")
    title = url = ""
    if len(sources) == 1:
        title, url = _about(sources[0])
    url = url or next((found for one in sources if (found := _first_page(one))), "")
    stem = called or _stem(path)
    doc = CommentedMap()
    doc["maruvan"] = "1.1"
    doc["kind"] = "project"
    # the title of a program, such as "My Web Archive", says less than a name that a person gave
    doc["name"] = slugify(stem) or slugify(title) or "web-archive"
    doc["title"] = shorten(title) or shorten(stem) or "Web archive"
    doc["description"] = f"Web archive imported from {called or path.name}."
    target = CommentedMap()
    target["path"] = target_path or portable_path(path)
    if url and mask_url(url) == url:  # an address with a key in it stays in the archive only
        target["url"] = url
    target["type"] = "export.warc"
    doc["target"] = target
    strategy = CommentedMap()
    strategy["id"] = "import.warc"
    doc["strategy"] = strategy
    stamp = dt.datetime.now(dt.UTC).date().isoformat()
    doc.yaml_set_start_comment(f"Created by `{made_by}` on {stamp}.")
    yaml = YAML(typ="rt")
    yaml.width = 4096
    buffer = io.StringIO()
    yaml.dump(doc, buffer)
    return buffer.getvalue()


def _has_records(source: Source) -> bool:
    if source.kind == "warc":
        return source.path.stat().st_size > 0
    try:
        with Wacz(source.path) as wacz:
            return bool(wacz.warcs())
    except DamagedArchive:
        return False


def _about(source: Source) -> tuple[str, str]:
    """The title and the main page of a WACZ."""
    if source.kind != "wacz":
        return "", ""
    try:
        with Wacz(source.path) as wacz:
            page = next(wacz.pages(), None)
            return wacz.title, wacz.main_page or (page.url if page is not None else "")
    except DamagedArchive:
        return "", ""  # the import says what is wrong with it


def _first_page(source: Source) -> str:
    """The first page among the records of a WARC file."""
    if source.kind != "warc":
        return ""
    with source.path.open("rb") as file:
        content: IO[bytes] = file
        if is_gzip(source.path):
            content = io.BufferedReader(Unpacked(file))
        elif is_xz(source.path):
            content = io.BufferedReader(Unxz(file))
        head = io.BytesIO(content.read(LOOKED_AT))
    for record in scan(io.BytesIO(b"".join(per_record(Hashing(head))))):
        if isinstance(record, Damage):
            break
        if record.type == "response" and record.status == 200 and record.mime in HTML_TYPES:
            return record.url
    return ""


def _stem(path: Path) -> str:
    if path.is_file() and kind_of(path) is not None:
        return stem_of(path.name)
    return " ".join(path.name.split())


def stem_of(name: str) -> str:
    """The name of a web archive without its endings."""
    for ending in (".open", ".gz", ".xz", ".warc", ".wacz"):
        if name.lower().endswith(ending):
            name = name[: -len(ending)]
    return " ".join(name.split())


__all__ = ["archive_project", "stem_of"]
