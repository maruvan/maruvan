"""Links, endpoints, item kinds and export formats of Google Drive.

A link names a folder, a file or a Google document by its Drive id:

- ``drive.google.com/drive/[u/N/]folders/<id>``, ``…/embeddedfolderview?id=<id>``;
- ``drive.google.com/file/d/<id>/view``, ``…/uc?id=<id>``,
  ``drive.usercontent.google.com/download?id=<id>``;
- ``docs.google.com/{document,spreadsheets,presentation,drawings,forms}/d/<id>/…``;
- ``drive.google.com/open?id=<id>``: any kind, Drive tells which by a redirect.

A link may carry ``resourcekey=<key>``: files shared before the 2021 security update need it
next to the id (``X-Goog-Drive-Resource-Keys`` in the API). Documents published to the web
(``/d/e/<id>``) have no Drive id and are not handled here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, quote, urlencode, urlsplit

Kind = Literal[
    "folder", "file", "document", "spreadsheet", "presentation", "drawing", "form", "unknown"
]
DocKind = Literal["document", "spreadsheet", "presentation", "drawing"]
DOC_KINDS: tuple[DocKind, ...] = ("document", "spreadsheet", "presentation", "drawing")

DRIVE_HOSTS = frozenset({"drive.google.com", "docs.google.com", "drive.usercontent.google.com"})
SIGN_IN_HOSTS = frozenset({"accounts.google.com"})


@dataclass(frozen=True)
class Endpoints:
    """Base URLs of the web endpoints and of Drive API v3; tests point them to a fake server."""

    drive: str = "https://drive.google.com"
    docs: str = "https://docs.google.com"
    usercontent: str = "https://drive.usercontent.google.com"
    api: str = "https://www.googleapis.com/drive/v3"
    accounts: str = "https://accounts.google.com"

    def folder_view(self, item_id: str, resource_key: str | None = None) -> str:
        """The HTML list of a public folder, the listing that needs no API key."""
        return f"{self.drive}/embeddedfolderview?{_query(id=item_id, resourcekey=resource_key)}"

    def open(self, item_id: str, resource_key: str | None = None) -> str:
        return f"{self.drive}/open?{_query(id=item_id, resourcekey=resource_key)}"

    def download(self, item_id: str, resource_key: str | None = None) -> str:
        return f"{self.usercontent}/download?" + _query(
            id=item_id, export="download", resourcekey=resource_key
        )

    def export(self, kind: DocKind, item_id: str, fmt: str, resource_key: str | None) -> str:
        """Export of a Google document by the web endpoint of Docs, Sheets, Slides, Drawings."""
        path = DOC_PATHS[kind]
        if kind in ("document", "spreadsheet"):
            query = _query(format=fmt, resourcekey=resource_key)
            return f"{self.docs}/{path}/d/{quote(item_id)}/export?{query}"
        query = _query(resourcekey=resource_key)
        return f"{self.docs}/{path}/d/{quote(item_id)}/export/{fmt}" + (
            f"?{query}" if query else ""
        )

    def is_sign_in(self, url: str) -> bool:
        """The answer is Google's sign-in page: the item is not shared with everyone."""
        host = (urlsplit(url).hostname or "").lower()
        return host in SIGN_IN_HOSTS or url.startswith(self.accounts + "/")


CANONICAL = Endpoints()
"""Google's own hosts: entity URLs always point there."""
ENDPOINTS = CANONICAL
"""Where requests go; tests replace it with a fake Drive."""


def endpoints() -> Endpoints:
    return ENDPOINTS


DOC_PATHS: dict[str, str] = {
    "document": "document",
    "spreadsheet": "spreadsheets",
    "presentation": "presentation",
    "drawing": "drawings",
    "form": "forms",
}
_PATH_KINDS = {path: kind for kind, path in DOC_PATHS.items()}
_ID = r"(?P<id>[A-Za-z0-9_-]{2,})"
_PATTERNS: tuple[tuple[re.Pattern[str], Kind | None], ...] = (
    (re.compile(rf"^(?:/a/[^/]+)?/drive/(?:u/\d+/)?(?:mobile/)?folders/{_ID}"), "folder"),
    (re.compile(rf"^(?:/a/[^/]+)?/file/(?:u/\d+/)?d/{_ID}"), "file"),
    (
        re.compile(
            rf"^(?:/a/[^/]+)?/(?P<type>document|spreadsheets|presentation|drawings|forms)"
            rf"/(?:u/\d+/)?d/{_ID}"
        ),
        None,
    ),
)
_QUERY_PATHS: dict[str, Kind] = {
    "/open": "unknown",
    "/uc": "file",
    "/download": "file",
    "/embeddedfolderview": "folder",
    "/folderview": "folder",
}

GOOGLE_APPS = "application/vnd.google-apps."
FOLDER_MIME = "application/vnd.google-apps.folder"
SHORTCUT_MIME = "application/vnd.google-apps.shortcut"
MIME_KINDS: dict[str, Kind] = {
    FOLDER_MIME: "folder",
    "application/vnd.google-apps.document": "document",
    "application/vnd.google-apps.spreadsheet": "spreadsheet",
    "application/vnd.google-apps.presentation": "presentation",
    "application/vnd.google-apps.drawing": "drawing",
    "application/vnd.google-apps.form": "form",
}


@dataclass(frozen=True)
class DriveLink:
    id: str
    kind: Kind
    resource_key: str | None = None

    @classmethod
    def from_url(cls, url: str, *, any_host: bool = False) -> DriveLink | None:
        """The item a Drive link names; ``any_host`` accepts the paths on another host."""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or (host not in DRIVE_HOSTS and not any_host):
            return None
        query = parse_qs(parts.query)
        resource_key = next(iter(query.get("resourcekey", [])), None) or None
        for pattern, kind in _PATTERNS:
            match = pattern.match(parts.path)
            if match is None:
                continue
            if match["id"] == "e":  # /d/e/<id>: published to the web, not a Drive id
                return None
            found: Kind = kind or _PATH_KINDS[match["type"]]  # type: ignore[assignment]
            return cls(match["id"], found, resource_key)
        kind = _QUERY_PATHS.get(parts.path.rstrip("/"))
        item_id = next(iter(query.get("id", [])), None)
        if kind is not None and item_id and re.fullmatch(r"[A-Za-z0-9_-]{2,}", item_id):
            return cls(item_id, kind, resource_key)
        return None

    def web_url(self) -> str:
        """The page of the item on Google's own hosts (entity ``url``)."""
        return web_url(self.id, self.kind, self.resource_key)


def web_url(item_id: str, kind: str, resource_key: str | None = None) -> str:
    base = CANONICAL
    suffix = f"?{_query(resourcekey=resource_key)}" if resource_key else ""
    if kind == "folder":
        return f"{base.drive}/drive/folders/{item_id}{suffix}"
    if kind == "form":
        return f"{base.docs}/forms/d/{item_id}/viewform{suffix}"
    if kind in DOC_PATHS:
        return f"{base.docs}/{DOC_PATHS[kind]}/d/{item_id}/edit{suffix}"
    return f"{base.drive}/file/d/{item_id}/view{suffix}"


def kind_of_mime(mime: str | None) -> str:
    """``folder``, a document kind, ``form``, ``shortcut``, ``google_other`` or ``file``."""
    if not mime:
        return "file"
    if mime in MIME_KINDS:
        return MIME_KINDS[mime]
    if mime == SHORTCUT_MIME:
        return "shortcut"
    if mime.startswith(GOOGLE_APPS):
        return "google_other"  # sites, maps, scripts, Jamboard: Drive offers no file
    return "file"


EXPORT_MIME: dict[str, str] = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "odt": "application/vnd.oasis.opendocument.text",
    "rtf": "application/rtf",
    "txt": "text/plain",
    "epub": "application/epub+zip",
    "md": "text/markdown",
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ods": "application/vnd.oasis.opendocument.spreadsheet",
    "csv": "text/csv",
    "tsv": "text/tab-separated-values",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "odp": "application/vnd.oasis.opendocument.presentation",
    "svg": "image/svg+xml",
    "png": "image/png",
    "jpeg": "image/jpeg",
}
FORMATS: dict[str, tuple[str, ...]] = {
    "document": ("docx", "odt", "pdf", "rtf", "txt", "epub", "md"),
    "spreadsheet": ("xlsx", "ods", "pdf", "csv", "tsv"),
    "presentation": ("pptx", "odp", "pdf", "txt"),
    "drawing": ("svg", "png", "jpeg", "pdf"),
}
"""Formats each kind of Google document exports to, by both the web and the API."""
DEFAULT_FORMATS: dict[str, list[str]] = {
    "document": ["docx", "pdf"],
    "spreadsheet": ["xlsx", "pdf"],
    "presentation": ["pptx", "pdf"],
    "drawing": ["svg", "png"],
}
"""Catalog 1.8: an editable format that opens everywhere and a fixed one for reading."""
ODF_FORMATS: dict[str, str] = {"document": "odt", "spreadsheet": "ods", "presentation": "odp"}


def _query(**params: str | None) -> str:
    return urlencode({k: v for k, v in params.items() if v})


__all__ = [
    "CANONICAL",
    "DEFAULT_FORMATS",
    "DOC_KINDS",
    "EXPORT_MIME",
    "FOLDER_MIME",
    "FORMATS",
    "ODF_FORMATS",
    "SHORTCUT_MIME",
    "DocKind",
    "DriveLink",
    "Endpoints",
    "Kind",
    "endpoints",
    "kind_of_mime",
    "web_url",
]
