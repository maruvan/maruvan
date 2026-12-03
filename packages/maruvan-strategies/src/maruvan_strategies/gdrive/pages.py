"""Pages and error answers of Google Drive that the strategy reads.

- The folder list of ``embeddedfolderview?id=<id>``: one ``div.flip-entry`` per item
  (``id="entry-<id>"``) with a link to the item, ``div.flip-entry-title`` and
  ``div.flip-entry-last-modified``. Sizes are not shown. The page is not documented by
  Google and can change; the strategy says so in its coverage.
- The download page of ``drive.usercontent.google.com/download``: a large file that Google
  does not scan for viruses comes behind ``form#download-form`` (method GET, the id and a
  confirmation token in hidden fields), the button a person presses to download anyway.
  Errors, such as an exceeded download quota, are in ``p.uc-error-subcaption``.
- A JSON error of Drive API v3: ``{"error": {"code", "message", "errors": [{"reason"}]}}``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from .. import htmltree
from .links import DriveLink, Kind

MAX_PAGE_BYTES = 20_000_000
"""A folder list of tens of thousands of entries; more is not a Drive page."""


@dataclass(frozen=True)
class FolderEntry:
    id: str
    name: str
    kind: Kind
    resource_key: str | None
    modified: str | None
    """The date as the page shows it (``Jan 5``, ``3/4/21``): kept as text."""


@dataclass(frozen=True)
class FolderPage:
    title: str | None
    entries: list[FolderEntry]


def parse_folder_view(text: str) -> FolderPage | None:
    """The entries of an ``embeddedfolderview`` page, or None if it is not one."""
    root = htmltree.parse(text)
    containers = root.find_all(cls="flip-entries")
    if not containers:
        return None
    entries: list[FolderEntry] = []
    seen: set[str] = set()
    for node in root.find_all(cls="flip-entry"):
        anchor = node.find("a")
        href = anchor.get("href") if anchor is not None else None
        link = DriveLink.from_url(href or "", any_host=True)
        element_id = (node.get("id") or "").removeprefix("entry-")
        item_id = link.id if link is not None else element_id
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        title_node = node.find(cls="flip-entry-title")
        modified_node = node.find(cls="flip-entry-last-modified")
        entries.append(
            FolderEntry(
                id=item_id,
                name=(title_node.text() if title_node is not None else "") or item_id,
                kind=link.kind if link is not None else "unknown",
                resource_key=link.resource_key if link is not None else None,
                modified=(modified_node.text() or None) if modified_node is not None else None,
            )
        )
    title = root.find("title")
    return FolderPage((title.text() or None) if title is not None else None, entries)


@dataclass(frozen=True)
class DownloadPage:
    """An HTML page where a file was expected."""

    confirm_url: str | None
    """The ``Download anyway`` form as a URL, for a file Google did not scan for viruses."""
    error: str | None
    title: str | None

    @property
    def quota_exceeded(self) -> bool:
        text = (self.error or "").lower()
        return "quota" in text or "too many users" in text


def parse_download_page(text: str, base_url: str) -> DownloadPage:
    root = htmltree.parse(text)
    confirm_url = None
    form = next((n for n in root.find_all("form") if n.get("id") == "download-form"), None)
    if form is not None and (form.get("method") or "get").lower() == "get":
        action = urljoin(base_url, form.get("action") or base_url)
        parts = urlsplit(action)
        params = dict(parse_qsl(parts.query, keep_blank_values=True))
        for field in form.find_all("input"):
            name = field.get("name")
            if name and (field.get("type") or "").lower() == "hidden":
                params[name] = field.get("value") or ""
        confirm_url = urlunsplit(parts._replace(query=urlencode(params), fragment=""))
    error_node = root.find(cls="uc-error-subcaption") or root.find(cls="uc-error-caption")
    title = root.find("title")
    return DownloadPage(
        confirm_url,
        (error_node.text() or None) if error_node is not None else None,
        (title.text() or None) if title is not None else None,
    )


@dataclass(frozen=True)
class ApiError:
    code: int | None
    reason: str | None
    message: str | None

    def describe(self) -> str:
        parts = [part for part in (self.reason, self.message) if part]
        return ": ".join(parts) if parts else f"HTTP {self.code}"


def parse_api_error(body: bytes) -> ApiError:
    try:
        document = json.loads(body.decode("utf-8", errors="replace")) if body else None
    except ValueError:
        return ApiError(None, None, None)
    error = document.get("error") if isinstance(document, dict) else None
    if not isinstance(error, dict):
        return ApiError(None, None, None)
    reason = None
    errors = error.get("errors")
    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
        reason = errors[0].get("reason")
    if reason is None:
        # newer answers name the reason only in details (ErrorInfo)
        for detail in error.get("details") or []:
            if isinstance(detail, dict) and detail.get("reason"):
                reason = detail["reason"]
                break
    code = error.get("code")
    message = error.get("message")
    return ApiError(
        code if isinstance(code, int) else None,
        str(reason) if reason else None,
        str(message)[:300] if message else None,
    )


__all__ = [
    "MAX_PAGE_BYTES",
    "ApiError",
    "DownloadPage",
    "FolderEntry",
    "FolderPage",
    "parse_api_error",
    "parse_download_page",
    "parse_folder_view",
]
