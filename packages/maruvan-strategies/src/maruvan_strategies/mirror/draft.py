"""The projects that ``maruvan import`` makes for mirrors of websites (ADR-0065)."""

from __future__ import annotations

import datetime as dt
import io
from urllib.parse import urlsplit

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from maruvan_core.drafts import portable_path, shorten, slugify
from maruvan_core.encoding import decode, html_encoding
from maruvan_core.warc import mask_url

from ..htmlparse import parse_html
from ..tool_output.draft import free_name
from .entities import MAX_PAGE_BYTES
from .sources import Mirror
from .survey import Item, Survey


def mirror_project(mirror: Mirror, taken: set[str]) -> str:
    """The text of the project file that imports a mirror. ``taken`` has the names of the other
    projects of this import, and gets that of this one."""
    folder = mirror.folder.expanduser().resolve()
    survey = Survey.of(Mirror(mirror.kind, folder, mirror.host), None)
    start = survey.start
    host = (urlsplit(start).hostname or "") if start else ""
    title = _title(survey, start) or host or folder.name
    tool = "HTTrack" if mirror.kind == "httrack" else "website"
    doc = CommentedMap()
    doc["maruvan"] = "1.1"
    doc["kind"] = "project"
    doc["name"] = free_name(slugify(host) or slugify(folder.name) or "mirror", taken)
    doc["title"] = shorten(" ".join(title.split()))
    doc["description"] = f"Website imported from the {tool} mirror {folder.name}."
    target = CommentedMap(path=portable_path(folder))
    if start and mask_url(start) == start:
        target["url"] = start
    target["type"] = "export.mirror"
    doc["target"] = target
    doc["strategy"] = CommentedMap(id="import.mirror")
    stamp = dt.datetime.now(dt.UTC).date().isoformat()
    doc.yaml_set_start_comment(f"Created by `maruvan import` on {stamp}.")
    yaml = YAML(typ="rt")
    yaml.width = 4096
    buffer = io.StringIO()
    yaml.dump(doc, buffer)
    return buffer.getvalue()


def _title(survey: Survey, start: str | None) -> str | None:
    """The title of the page that the mirror begins with."""
    first = _first_page(survey, start) if start else None
    if first is None or start is None:
        return None
    with first.path.open("rb") as file:
        data = file.read(MAX_PAGE_BYTES)
    encoding = html_encoding(data, None)
    return parse_html(decode(data, encoding), start, encoding).title


def _first_page(survey: Survey, start: str | None) -> Item | None:
    wanted = str(start).partition("#")[0].rstrip("/")
    top = []
    for item in survey.items:
        known = survey.cached.get(item.source)
        if known is not None and known.status == 200 and known.url.rstrip("/") == wanted:
            return item
        if item.path.stem.lower() == "index" and item.source.count("/") <= 1:
            top.append((item, survey.row(item)))
    found = [item for item, row in top if str(row.get("url")).rstrip("/") == wanted]
    found += [item for item, row in top if row["role"] == "file"]
    return found[0] if found else None


__all__ = ["mirror_project"]
