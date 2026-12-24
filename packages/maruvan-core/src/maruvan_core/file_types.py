"""What a file is for people: a picture, a table, an archive (FR-VIEW-30, FR-SRCH-04)."""

from __future__ import annotations

import posixpath
from typing import Any, Literal

from .view import file_mime, is_program

Document = dict[str, Any]

FileType = Literal[
    "folder",
    "image",
    "video",
    "audio",
    "pdf",
    "document",
    "table",
    "slides",
    "text",
    "archive",
    "program",
    "other",
]
TYPES: tuple[FileType, ...] = (
    "folder", "image", "video", "audio", "pdf", "document", "table", "slides", "text", "archive",
    "program", "other",
)  # fmt: skip
_EXTENSIONS: dict[FileType, str] = {
    "image": "jpg jpeg png gif webp avif bmp svg ico tif tiff heic heif psd djvu",
    "video": "mp4 m4v mov webm mkv avi wmv flv mpg mpeg 3gp ogv",
    "audio": "mp3 m4a aac ogg oga opus wav flac wma aiff mid midi",
    "pdf": "pdf",
    "document": "doc docx odt rtf epub fb2 pages gdoc",
    "table": "csv tsv tab xls xlsx ods numbers parquet gsheet",
    "slides": "ppt pptx pps ppsx odp key gslides",
    "text": "txt text md markdown mdown log json jsonl ndjson geojson xml yaml yml toml ini cfg "
    "conf html htm css tex bib srt vtt nfo diz sql c h cpp hpp java go rs rb php ts tsx jsx "
    "svelte vue lua r ipynb kml gpx",
    "archive": "zip 7z rar tar gz tgz bz2 tbz xz txz zst lz lzh arj cab wacz warc",
}
BY_EXTENSION = {name: kind for kind, names in _EXTENSIONS.items() for name in names.split()}
_BY_MIME: dict[str, FileType] = {
    "application/pdf": "pdf",
    "msword": "document",
    "wordprocessing": "document",
    "opendocument.text": "document",
    "google-apps.document": "document",
    "application/rtf": "document",
    "ms-excel": "table",
    "spreadsheet": "table",
    "powerpoint": "slides",
    "presentation": "slides",
    "zip": "archive",
    "x-tar": "archive",
    "x-7z": "archive",
    "x-rar": "archive",
    "json": "text",
    "xml": "text",
}
"""Parts of the types of files whose name says nothing."""


def name_of(entity: Document) -> str:
    file = entity.get("file") or {}
    return str(
        entity.get("title")
        or posixpath.basename(str(file.get("path") or ""))
        or entity.get("native_id")
        or entity.get("id")
    )


def file_name(entity: Document) -> str:
    """The name with the ending of the saved file: the title of a picture on a site, or of a
    document that was saved in another format, does not have it."""
    name = name_of(entity)
    ending = extension_of(posixpath.basename(str((entity.get("file") or {}).get("path") or "")))
    own = extension_of(name)
    return name if not ending or own == ending or own in BY_EXTENSION else f"{name}.{ending}"


def extension_of(name: str) -> str:
    stem, _, extension = name.rstrip(" .").rpartition(".")
    return extension.lower() if stem and len(extension) <= 10 else ""


def mime_of(entity: Document) -> str | None:
    file = entity.get("file") or {}
    if not file:
        file = {"path": name_of(entity), "mime": (entity.get("extra") or {}).get("mime_type")}
    return file_mime(file) or None


def type_of(entity: Document) -> FileType:
    """What a file is for people, by its name first: servers are often wrong."""
    if entity.get("kind") == "folder":
        return "folder"
    name = file_name(entity)
    if is_program(name):
        return "program"
    found = BY_EXTENSION.get(extension_of(name))
    if found is not None:
        return found
    mime = (mime_of(entity) or "").partition(";")[0].strip().lower()
    top = mime.partition("/")[0]
    seen: dict[str, FileType] = {"image": "image", "video": "video", "audio": "audio"}
    if top in seen:
        return seen[top]
    for part, kind in _BY_MIME.items():
        if part in mime:
            return kind
    return "text" if top == "text" else "other"


__all__ = [
    "BY_EXTENSION",
    "TYPES",
    "FileType",
    "extension_of",
    "file_name",
    "mime_of",
    "name_of",
    "type_of",
]
