"""Public share links of Nextcloud and ownCloud and their WebDAV endpoints.

A share link is ``https://host[/prefix][/index.php]/s/<token>``, optionally with
``?path=/folder`` (``?dir=`` in older versions). Its files are reached over WebDAV without an
account:

- ``/public.php/dav/files/<token>/`` — Nextcloud 29 and later; the token is in the path;
- ``/public.php/webdav/`` — older Nextcloud and ownCloud 10; the token is the user name of
  Basic authentication with an empty password.

Folders are listed with ``PROPFIND`` (``Depth: 1``); files are fetched with ``GET``.
"""

from __future__ import annotations

import base64
import datetime as dt
import email.utils
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import parse_qs, quote, unquote, urlsplit

EndpointKind = Literal["dav", "webdav"]

MAX_MULTISTATUS_BYTES = 50_000_000
"""A folder of 100 000 entries is about 50 MB of XML; more is not a listing."""
PROPFIND_BODY = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
    b"<d:prop><d:resourcetype/><d:getcontentlength/><d:getlastmodified/><d:getetag/>"
    b"<d:getcontenttype/><oc:size/><oc:fileid/><oc:checksums/><oc:permissions/></d:prop>"
    b"</d:propfind>"
)
_SHARE = re.compile(
    r"^(?P<root>.*?)(?:/index\.php)?/s/(?P<token>[A-Za-z0-9]{6,64})(?:/download)?/?$"
)
_DAV = "{DAV:}"
_OC = "{http://owncloud.org/ns}"


@dataclass(frozen=True)
class Share:
    origin: str
    """``scheme://host[:port]``."""
    root: str
    """Path of the installation: ``""`` or a prefix such as ``/nextcloud``."""
    token: str
    path: str = "/"
    """The folder or file inside the share the link points to."""

    @classmethod
    def from_url(cls, url: str) -> Share | None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return None
        match = _SHARE.match(parts.path)
        if match is None:
            return None
        query = parse_qs(parts.query)
        inner = (query.get("path") or query.get("dir") or ["/"])[0] or "/"
        inner = "/" + inner.strip("/") if inner.strip("/") else "/"
        return cls(f"{parts.scheme}://{parts.netloc}", match["root"], match["token"], inner)

    @property
    def page_url(self) -> str:
        return f"{self.origin}{self.root}/s/{self.token}"

    @property
    def status_url(self) -> str:
        return f"{self.origin}{self.root}/status.php"

    def endpoints(self) -> list[Endpoint]:
        """WebDAV endpoints to try, the current one first."""
        basic = base64.b64encode(f"{self.token}:".encode()).decode("ascii")
        return [
            Endpoint("dav", f"{self.origin}{self.root}/public.php/dav/files/{self.token}", None),
            Endpoint("webdav", f"{self.origin}{self.root}/public.php/webdav", f"Basic {basic}"),
        ]


@dataclass(frozen=True)
class Endpoint:
    kind: EndpointKind
    base: str
    """URL of the share's root collection, without a trailing slash."""
    authorization: str | None
    """``Authorization`` of the legacy endpoint; WARC masks it (FR-REC-02)."""

    def url(self, path: str, *, folder: bool = False) -> str:
        """URL of a path inside the share (``/`` is the root)."""
        quoted = quote(path.rstrip("/"), safe="/~")
        return f"{self.base}{quoted}/" if folder else f"{self.base}{quoted}"

    def headers(self, **extra: str) -> dict[str, str]:
        headers = dict(extra)
        if self.authorization:
            headers["Authorization"] = self.authorization
        return headers

    def path_of(self, href: str) -> str | None:
        """The path inside the share of a ``href`` from a PROPFIND answer."""
        base_path = unquote(urlsplit(self.base).path).rstrip("/")
        path = unquote(urlsplit(href).path)
        if path.rstrip("/") == base_path:
            return "/"
        if not path.startswith(base_path + "/"):
            return None
        return "/" + path[len(base_path) + 1 :].strip("/")


@dataclass
class DavEntry:
    path: str
    kind: Literal["folder", "file"]
    size: int | None = None
    modified: str | None = None
    etag: str | None = None
    content_type: str | None = None
    file_id: str | None = None
    permissions: str | None = None
    checksums: dict[str, str] = field(default_factory=dict)
    """Checksums the server keeps (``oc:checksums``): ``sha1``, ``md5``, ``adler32``."""


class NotMultistatus(ValueError):
    """The answer is not a WebDAV ``multistatus``."""


def parse_multistatus(
    body: bytes, endpoint: Endpoint, unread: list[str] | None = None
) -> list[DavEntry]:
    """The entries of the answer. ``unread`` gets the addresses of those that are not
    understood: outside the share, or without the properties that were asked for."""
    if len(body) > MAX_MULTISTATUS_BYTES:
        raise NotMultistatus("the answer is too large for a folder listing")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise NotMultistatus(f"not XML: {exc}") from None
    if root.tag != f"{_DAV}multistatus":
        raise NotMultistatus(f"XML root is {root.tag}, not DAV:multistatus")
    entries = []
    for response in root.findall(f"{_DAV}response"):
        href = response.findtext(f"{_DAV}href") or ""
        path = endpoint.path_of(href)
        prop = _ok_prop(response)
        if path is None or prop is None:
            if unread is not None:
                unread.append(href)
            continue
        is_folder = prop.find(f"{_DAV}resourcetype/{_DAV}collection") is not None
        length = _int(prop.findtext(f"{_DAV}getcontentlength"))
        entries.append(
            DavEntry(
                path=path,
                kind="folder" if is_folder else "file",
                size=_int(prop.findtext(f"{_OC}size")) if is_folder else length,
                modified=http_time(prop.findtext(f"{_DAV}getlastmodified")),
                etag=(prop.findtext(f"{_DAV}getetag") or "").strip().strip('"') or None,
                content_type=(prop.findtext(f"{_DAV}getcontenttype") or "").strip() or None,
                file_id=(prop.findtext(f"{_OC}fileid") or "").strip() or None,
                permissions=(prop.findtext(f"{_OC}permissions") or "").strip() or None,
                checksums=parse_checksums(
                    " ".join(c.text or "" for c in prop.iter(f"{_OC}checksum"))
                ),
            )
        )
    return entries


def _ok_prop(response: ET.Element) -> ET.Element | None:
    for propstat in response.findall(f"{_DAV}propstat"):
        status = propstat.findtext(f"{_DAV}status") or ""
        if " 200 " in f"{status} ":
            return propstat.find(f"{_DAV}prop")
    return None


def _int(text: str | None) -> int | None:
    text = (text or "").strip()
    return int(text) if text.isdigit() else None


def parse_checksums(text: str) -> dict[str, str]:
    """``SHA1:… MD5:… ADLER32:…`` as ``{"sha1": …, "md5": …, "adler32": …}``."""
    result = {}
    for item in text.split():
        algorithm, sep, value = item.partition(":")
        if sep and value:
            result[algorithm.lower()] = value.lower()
    return result


def http_time(value: str | None) -> str | None:
    """``Wed, 01 May 2024 10:00:00 GMT`` as ``2024-05-01T10:00:00Z``."""
    if not value:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def dav_error(body: bytes) -> str | None:
    """The message of a Sabre ``d:error`` answer, such as ``Share not found``."""
    if not body or len(body) > 100_000:
        return None
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return None
    if root.tag != f"{_DAV}error":
        return None
    parts = [(child.text or "").strip() for child in root if (child.text or "").strip()]
    return "; ".join(parts) or None


__all__ = [
    "PROPFIND_BODY",
    "DavEntry",
    "Endpoint",
    "EndpointKind",
    "NotMultistatus",
    "Share",
    "dav_error",
    "http_time",
    "parse_checksums",
    "parse_multistatus",
]
