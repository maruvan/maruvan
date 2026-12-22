"""Buckets of S3-compatible storage: addressing, listing requests and their XML.

A bucket is addressed either by host (``https://bucket.s3.amazonaws.com/``, virtual-hosted
style) or by path (``https://s3.amazonaws.com/bucket/``, path style, the default of MinIO).
A link may point inside the bucket (``…/data/2024/``): that part is a key prefix, and the
listing is asked from the bucket root with ``prefix``. Anonymous requests carry no
signature: only buckets whose owners allow public listing can be listed.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

from maruvan_core.http import REFUSALS

Style = Literal["virtual", "path"]

MAX_LISTING_BYTES = 20_000_000
"""A page of 1000 keys is about 300 KB; more means it is not a listing."""

_VIRTUAL_HOSTS = (
    re.compile(r"^(?P<bucket>.+)\.s3(?:[.-][a-z0-9-]+)*\.amazonaws\.com(?:\.cn)?$"),
    re.compile(r"^(?P<bucket>.+)\.storage\.yandexcloud\.net$"),
    re.compile(r"^(?P<bucket>.+)\.(?:[a-z0-9-]+\.)?digitaloceanspaces\.com$"),
)
_PATH_HOSTS = (
    re.compile(r"^s3(?:[.-][a-z0-9-]+)*\.amazonaws\.com(?:\.cn)?$"),
    re.compile(r"^storage\.yandexcloud\.net$"),
)
_WEBSITE_HOST = re.compile(r"\.s3-website[.-]")
"""Website endpoints serve index pages, not listings."""


def known_style(host: str) -> Style | None:
    """Addressing style of a known S3 host, or ``None`` for other servers (MinIO, Ceph…)."""
    host = host.lower()
    if _WEBSITE_HOST.search(host):
        return None
    if any(pattern.match(host) for pattern in _PATH_HOSTS):
        return "path"
    if any(pattern.match(host) for pattern in _VIRTUAL_HOSTS):
        return "virtual"
    return None


@dataclass(frozen=True)
class BucketRef:
    """Where to list: the bucket's base URL, its name and the key prefix of the link."""

    base: str
    """``scheme://host`` (virtual-hosted) or ``scheme://host/bucket`` (path style)."""
    name: str
    prefix: str
    style: Style

    def listing_url(self, params: dict[str, str]) -> str:
        return f"{self.base}/?{urlencode(sorted(params.items()), quote_via=quote)}"

    def object_url(self, key: str) -> str:
        return f"{self.base}/{quote(key, safe='/~')}"

    def folder_url(self, prefix: str) -> str:
        """An identifier of a virtual folder: the bucket URL with the prefix as a path."""
        return f"{self.base}/{quote(prefix, safe='/~')}"


Guess = tuple[str, str, Style]
"""``(base, prefix, style)`` of a link."""


def candidates(url: str, style: Style | None = None) -> list[Guess]:
    """Where the bucket of a link may be, the most likely first.

    Known hosts decide the style; for other servers path style (MinIO's default) goes
    first. ``style`` forces one style.
    """
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    path = unquote(parts.path).lstrip("/")
    query = dict(parse_qsl(parts.query))
    first, _, rest = path.partition("/")
    path_guesses: list[Guess] = (
        [(f"{origin}/{quote(first, safe='')}", query.get("prefix", rest), "path")] if first else []
    )
    virtual_guesses: list[Guess] = [(origin, query.get("prefix", path), "virtual")]
    style = style or known_style(parts.hostname or "")
    if style == "virtual":
        return virtual_guesses
    if style == "path":
        return path_guesses
    return path_guesses + virtual_guesses


@dataclass
class ObjectInfo:
    key: str
    size: int | None
    etag: str | None
    last_modified: str | None
    storage_class: str | None


@dataclass
class ListPage:
    """One page of ``ListObjectsV2`` or ``ListObjects`` (V1)."""

    name: str
    prefix: str
    objects: list[ObjectInfo] = field(default_factory=list)
    truncated: bool = False
    next_token: str | None = None
    """``NextContinuationToken`` of V2; V1 servers continue after the last key."""
    version: int = 2


class NotAListing(ValueError):
    """The answer is not ``ListBucketResult``."""


class ListingRefused(NotAListing):
    """HTTP 403, 429 or 451 without the XML error of S3: not the bucket answers (FR-JOB-15)."""

    def __init__(self, url: str, status: int) -> None:
        super().__init__(f"HTTP {status} for {url}")
        self.url = url
        self.status = status


@dataclass(frozen=True)
class S3Error:
    """An ``<Error>`` answer: ``AccessDenied``, ``NoSuchBucket``, ``NoSuchKey``…"""

    code: str
    message: str


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(element: ET.Element, name: str) -> str | None:
    for child in element:
        if _local(child.tag) == name:
            return child.text or ""
    return None


def parse_listing(body: bytes) -> ListPage:
    if len(body) > MAX_LISTING_BYTES:
        raise NotAListing("the answer is too large for a listing")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise NotAListing(f"not XML: {exc}") from None
    if _local(root.tag) != "ListBucketResult":
        raise NotAListing(f"XML root is {_local(root.tag)}, not ListBucketResult")
    page = ListPage(name=_child_text(root, "Name") or "", prefix=_child_text(root, "Prefix") or "")
    page.truncated = (_child_text(root, "IsTruncated") or "").strip().lower() == "true"
    page.next_token = _child_text(root, "NextContinuationToken") or None
    page.version = 2 if _child_text(root, "KeyCount") is not None else 1
    for element in root:
        if _local(element.tag) != "Contents":
            continue
        key = _child_text(element, "Key")
        if key is None:
            continue
        size_text = (_child_text(element, "Size") or "").strip()
        etag = (_child_text(element, "ETag") or "").strip().strip('"') or None
        page.objects.append(
            ObjectInfo(
                key=key,
                size=int(size_text) if size_text.isdigit() else None,
                etag=etag,
                last_modified=iso_time(_child_text(element, "LastModified")),
                storage_class=(_child_text(element, "StorageClass") or "").strip() or None,
            )
        )
    return page


def looks_like_listing(body: bytes) -> bool:
    """A cheap check before parsing: the answer starts as ``ListBucketResult`` XML."""
    head = body[:2048].lstrip()
    if head.startswith(b"<?xml"):
        head = head[head.find(b"?>") + 2 :].lstrip()
    return head.startswith(b"<ListBucketResult")


def parse_error(body: bytes) -> S3Error | None:
    if not body or len(body) > 100_000:
        return None
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return None
    if _local(root.tag) != "Error":
        return None
    return S3Error(_child_text(root, "Code") or "", _child_text(root, "Message") or "")


def iso_time(value: str | None) -> str | None:
    """``2024-05-01T10:00:00.000Z`` of S3 as ``2024-05-01T10:00:00Z``."""
    match = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?Z$", (value or "").strip())
    return f"{match.group(1)}Z" if match else None


def md5_etag(etag: str | None) -> str | None:
    """The MD5 of the object when the ETag is one: not for multipart uploads (``…-N``)."""
    if etag and re.fullmatch(r"[0-9a-fA-F]{32}", etag):
        return etag.lower()
    return None


def bucket_of(guess: Guess, page: ListPage) -> BucketRef | None:
    """The bucket a listing asked by ``guess`` shows; ``None`` when it is another one."""
    base, prefix, style = guess
    segment = base.rsplit("/", 1)[-1]
    if style == "path" and page.name and quote(page.name, safe="") != segment:
        return None
    return BucketRef(base, page.name or segment, prefix, style)


Fetch = Callable[[str], Awaitable[tuple[int, bytes]]]
"""``url -> (status, body)``: detection and the strategy fetch in their own ways."""


async def resolve(
    url: str, fetch: Fetch, *, style: Style | None = None
) -> tuple[BucketRef, ListPage]:
    """Find the bucket behind a link by listing one key; raises :class:`NotAListing`."""
    problems: list[str] = []
    refused: ListingRefused | None = None
    for base, prefix, guess_style in candidates(url, style):
        params = {"list-type": "2", "max-keys": "1"}
        if prefix:
            params["prefix"] = prefix
        listing = BucketRef(base, "", prefix, guess_style).listing_url(params)
        status, body = await fetch(listing)
        error = parse_error(body)
        if error is not None:
            problems.append(f"{error.code or status}: {error.message}".strip(": "))
            continue
        try:
            page = parse_listing(body)
        except NotAListing as exc:
            if status in REFUSALS:
                refused = refused or ListingRefused(listing, status)
            else:
                problems.append(f"HTTP {status}: {exc}")
            continue
        ref = bucket_of((base, prefix, guess_style), page)
        if ref is None:
            segment = base.rsplit("/", 1)[-1]
            problems.append(f"the listing names bucket {page.name!r}, not {segment!r}")
            continue
        return ref, page
    if refused is not None and not problems:
        raise refused
    raise NotAListing("; ".join(problems) or "no bucket in the link")


__all__ = [
    "BucketRef",
    "Fetch",
    "Guess",
    "ListPage",
    "ListingRefused",
    "NotAListing",
    "ObjectInfo",
    "S3Error",
    "Style",
    "bucket_of",
    "candidates",
    "iso_time",
    "known_style",
    "looks_like_listing",
    "md5_etag",
    "parse_error",
    "parse_listing",
    "resolve",
]
