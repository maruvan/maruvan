"""The projects that ``maruvan import`` makes for outputs of wparc and ydiskarc (ADR-0061)."""

from __future__ import annotations

import datetime as dt
import io
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from maruvan_core.drafts import portable_path, shorten, slugify
from maruvan_core.errors import UsageError
from maruvan_core.warc import mask_url

from ..yandex_disk.ydiskarc import METADATA_FILE
from .sources import ToolOutput, json_object
from .wparc import site_of, site_title
from .ydiskarc import link_of


def output_project(output: ToolOutput, taken: set[str]) -> str:
    """The text of the project file that imports an output. ``taken`` has the names of the other
    projects of this import, and gets that of this one."""
    folder = output.folder.expanduser().resolve()
    if output.kind == "wparc":
        site = site_of(folder, None)
        url = site.origin + "/"
        title, name = site_title(folder) or site.host, slugify(site.host)
        what = "WordPress site"
    else:
        document = json_object(folder / METADATA_FILE) or {}
        try:
            url = link_of(document, None)
        except UsageError:
            url = ""
        title = str(document.get("name") or folder.name)
        name = slugify(title) or slugify(folder.name) or "yandex-disk"
        what = "Yandex Disk file" if document.get("type") == "file" else "Yandex Disk folder"
    name = _free(name, folder, taken)
    doc = CommentedMap()
    doc["maruvan"] = "1.1"
    doc["kind"] = "project"
    doc["name"] = name
    doc["title"] = shorten(" ".join(title.split()))
    doc["description"] = f"{what} imported from the {output.kind} output {folder.name}."
    target = CommentedMap(path=portable_path(folder))
    if url and mask_url(url) == url:
        target["url"] = url
    target["type"] = f"export.{output.kind}"
    doc["target"] = target
    doc["strategy"] = CommentedMap(id=f"import.{output.kind}")
    stamp = dt.datetime.now(dt.UTC).date().isoformat()
    doc.yaml_set_start_comment(f"Created by `maruvan import` on {stamp}.")
    yaml = YAML(typ="rt")
    yaml.width = 4096
    buffer = io.StringIO()
    yaml.dump(doc, buffer)
    return buffer.getvalue()


def _free(name: str, folder: Path, taken: set[str]) -> str:
    """A name that no other project of this import has: two outputs may be of one site."""
    found, number = name, 1
    while found in taken:
        number += 1
        found = f"{name}-{number}"
    taken.add(found)
    return found


__all__ = ["output_project"]
