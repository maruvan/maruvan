"""The documents among the saved responses of a crawled site (FR-SRCH-02, ADR-0047).

A crawl keeps every response only in its WARC files. Those that people read apart from the
site, such as reports, letters, tables and slides, become ``file`` entities, so the search
finds them. The crawl and its normalizer (:mod:`.web_site_normalize`) decide by the functions
here, from what the record says: the address, the type and the headers.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from maruvan_core.encoding import decode, text_encoding
from maruvan_core.file_types import BY_EXTENSION, extension_of
from maruvan_core.http import Captured
from maruvan_core.view import is_program
from maruvan_core.warc import mask_url

from .file_http import given_name, modified_at, shown_name, shown_name_from
from .filetypes import HTML_TYPES

ENDINGS = frozenset({
    "pdf", "doc", "docx", "docm", "dotx", "odt", "ott", "rtf", "epub", "fb2", "djvu", "djv",
    "txt", "text", "md", "markdown", "mdown", "csv", "tsv", "xls", "xlsx", "xlsm", "ods", "ppt",
    "pptx", "pps", "ppsx", "odp",
})  # fmt: skip
"""How the names of documents end."""
_TYPES = {
    "application/pdf": "pdf",
    "application/x-pdf": "pdf",
    "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.oasis.opendocument.text": "odt",
    "application/rtf": "rtf",
    "text/rtf": "rtf",
    "application/epub+zip": "epub",
    "application/x-fictionbook+xml": "fb2",
    "image/vnd.djvu": "djvu",
    "image/x-djvu": "djvu",
    "text/markdown": "md",
    "text/csv": "csv",
    "text/tab-separated-values": "tsv",
    "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.oasis.opendocument.spreadsheet": "ods",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.oasis.opendocument.presentation": "odp",
}
"""Types that say what a response is, with the ending of a name that does not say it."""
_OTHER_TYPES = (
    *HTML_TYPES,
    *("image/", "video/", "audio/", "font/", "multipart/"),
    *("text/css", "text/javascript", "text/ecmascript", "application/javascript"),
    *("application/x-javascript", "application/ecmascript", "application/json", "application/wasm"),
)
"""How the types begin of what is no document, whatever its address says: a site answers with
its own page for a document that it no longer has."""


def may_be_document(mime: str) -> bool:
    """Whether a response of this type can be a document: a first look at the index."""
    return mime in _TYPES or not mime.startswith(_OTHER_TYPES)


def document_name(url: str, mime: str, content_disposition: str | None) -> str | None:
    """The name of the document that a response with a body is; ``None`` for anything else.

    The name comes from the header, else from the address. One that does not say what the
    document is, such as ``download.php``, gets the ending of its type.
    """
    parts = urlsplit(url)
    if not may_be_document(mime) or (parts.path == "/robots.txt" and not parts.query):
        return None
    given = given_name(content_disposition)
    name = shown_name(_with_letters(given)) if given else shown_name_from(url, None)
    ending = extension_of(name)
    if ending in ENDINGS:
        return name
    if mime in _TYPES:
        return f"{name}.{_TYPES[mime]}"
    # a text without an ending, such as README; a program and a log are texts too
    plain = mime == "text/plain" and ending not in BY_EXTENSION and not is_program(name)
    return name if plain else None


def _with_letters(name: str) -> str:
    """A name that a server put into a header as it is, in the encoding of the site. HTTP takes
    its bytes for Latin-1, and nobody would find a document under such a name."""
    try:
        data = name.encode("latin-1")
    except UnicodeEncodeError:
        return name
    return name if name.isascii() else decode(data, text_encoding(data))


def saved_document(captured: Captured) -> str | None:
    """The name of the document that a recorded response is; ``None`` for anything else. A part
    of a document is none."""
    if captured.status != 200 or captured.truncated or captured.method != "GET":
        return None
    # as the WARC file has the address
    url = mask_url(captured.url)
    return document_name(url, captured.mime, captured.header("content-disposition"))


def document_entity(
    captured: Captured,
    name: str,
    *,
    entity_id: str,
    project_id: str,
    capture_id: str,
    first_seen: str | None,
    raw_ref: dict[str, Any],
) -> dict[str, Any]:
    """The entity of a saved document: its content is only in the record of ``raw_ref``."""
    shown = mask_url(captured.url)
    return {
        "id": entity_id,
        "project_id": project_id,
        "kind": "file",
        "platform": None,
        "native_id": shown,
        "url": shown,
        "title": name,
        "created_at": modified_at(captured.header("last-modified")),
        "file": None,
        "extra": {"status": captured.status, "mime_type": captured.mime, "size": captured.size},
        "raw_ref": raw_ref,
        "first_seen_capture_id": first_seen or capture_id,
        "last_seen_capture_id": capture_id,
        "deleted_detected_at": None,
        "content_hash": f"sha256:{captured.sha256}",
    }


__all__ = ["ENDINGS", "document_entity", "document_name", "may_be_document", "saved_document"]
