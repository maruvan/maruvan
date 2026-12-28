"""The normalizer of ``import.google.takeout``: the export from its files (FR-ENT-07).

``raw/takeout/files.jsonl`` lists the files in the order of the import with their paths in the
export; the JSON of Google Photos is in ``files/`` and is read again. Captures of Maruvan 0.1
do not have the list: for them it comes from the entities of the package.
"""

from __future__ import annotations

import posixpath
from collections import Counter
from collections.abc import Iterator
from typing import Any, ClassVar

from maruvan_core.normalize import CaptureReader
from maruvan_core.plugin_api import PLUGIN_API_VERSION

from ..file_http import safe_filename, shown_name
from .services import is_sidecar_name, service_of
from .storage import FILES, TakeoutState, iter_entities, read_sidecar, sidecar_titles


class TakeoutNormalizer:
    id: ClassVar[str] = "import.google.takeout"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"import.google.takeout"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        ids = capture.ids
        state = TakeoutState(
            capture.tmp / "takeout.sqlite", lambda native_id: ids.of("folder", native_id)
        )
        try:
            state.db.execute("BEGIN")
            _read(capture, state)
            state.db.execute("COMMIT")
            # a photo and its edited copy share the address of the photo
            seen: Counter[tuple[str, str]] = Counter()
            for entity in iter_entities(capture, state):
                if entity["kind"] != "folder":
                    identity = (entity["kind"], entity["native_id"])
                    entity["id"] = ids.of(*identity, seen[identity])
                    seen[identity] += 1
                yield entity
        finally:
            state.close()


def _read(capture: CaptureReader, state: TakeoutState) -> None:
    """The files into the state, as the import had them."""
    state.add_folder("", "")
    with_metadata = capture.options.get("photos_metadata", True)
    for row in _rows(capture):
        local, path = row["file"].removeprefix("data/"), row["path"]
        folder = posixpath.dirname(path)
        service = service_of(path.split("/")[0]) if folder else "root"
        info = capture.file_info(local)
        state.add_file(
            {
                "key": local,
                "part": row["part"],
                "path": path,
                "service": service,
                "folder": folder,
                "local": local,
                "size": info["size"],
                "sha256": info["sha256"],
                "mime": info["mime"],
                "parent_entity": state.add_folder(folder, service),
                "entity_id": None,
                "state": "done",
                "reason": None,
            }
        )
        if service == "photos" and with_metadata and is_sidecar_name(posixpath.basename(local)):
            state.add_sidecar(path, read_sidecar(capture.sound(local)))


def _rows(capture: CaptureReader) -> Iterator[dict[str, Any]]:
    if capture.path(FILES).is_file():
        yield from (row for _, row in capture.rows(FILES))
        return
    listed = set()
    folders: dict[str, str] = {}
    sidecars: dict[tuple[str, str], str] = {}
    for entity in capture.package_entities():
        if entity["file"] is None:
            continue
        file, extra = entity["file"]["path"], entity["extra"]
        folder, name = posixpath.split(extra["path"])
        listed.add(file)
        folders[posixpath.dirname(file)] = folder
        if "sidecar" in extra:
            for title in sidecar_titles(name):
                sidecars.setdefault((folder, title), extra["sidecar"])
        part = entity["raw_ref"]["locator"].removesuffix(f":{extra['path']}")
        yield {"part": part, "path": extra["path"], "file": file}
    yield from _sidecar_rows(capture, listed, folders, sidecars)


def _sidecar_rows(
    capture: CaptureReader,
    listed: set[str],
    folders: dict[str, str],
    sidecars: dict[tuple[str, str], str],
) -> Iterator[dict[str, Any]]:
    """The JSON files of Google Photos: they have no entities, only the media name them.
    ``folders`` gives the names of the folders in the export, ``sidecars`` the path of the
    JSON by its folder and title. The last file of a title counts, so the one whose name fits
    comes last."""
    found = []
    for local in capture.artifacts("files/"):
        file = f"data/{local}"
        if file in listed:
            continue
        folder, name = posixpath.split(file)
        folder = folders.get(folder, folder.removeprefix("data/files").strip("/"))
        meta = read_sidecar(capture.sound(local)) if is_sidecar_name(name) else None
        path = sidecars.get((folder, meta.title)) if meta is not None else None
        title = posixpath.basename(path) if path is not None else None
        fits = title is not None and name in (safe_filename(title), shown_name(title))
        row = {"part": "", "path": path or posixpath.join(folder, name), "file": file}
        found.append((fits, row))
    yield from (row for _, row in sorted(found, key=lambda item: item[0]))


__all__ = ["TakeoutNormalizer"]
