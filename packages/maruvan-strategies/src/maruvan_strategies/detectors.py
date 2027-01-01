"""Built-in detectors (spec section 6.3)."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any, ClassVar
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit, urlunsplit

from maruvan_core.detect import ProbeContext, is_bot_check, make_candidate
from maruvan_core.http import Fetched
from maruvan_core.plugin_api import ResourceCandidate
from maruvan_core.routes import at_route, route_of

from . import cms
from .feed.document import looks_like_feed
from .s3.bucket import looks_like_listing

FILE_EXTENSIONS = frozenset(
    [
        "pdf",
        "zip",
        "rar",
        "7z",
        "gz",
        "tgz",
        "bz2",
        "xz",
        "tar",
        "doc",
        "docx",
        "xls",
        "xlsx",
        "ppt",
        "pptx",
        "odt",
        "ods",
        "odp",
        "rtf",
        "csv",
        "tsv",
        "json",
        "xml",
        "txt",
        "epub",
        "djvu",
        "fb2",
        "iso",
        "dmg",
        "msi",
        "apk",
        "mp3",
        "m4a",
        "wav",
        "flac",
        "ogg",
        "mp4",
        "mkv",
        "avi",
        "mov",
        "webm",
        "jpg",
        "jpeg",
        "png",
        "gif",
        "tif",
        "tiff",
        "webp",
        "parquet",
        "sqlite",
        "geojson",
        "kml",
        "shp",
    ]
)
HTML_TYPES = ("text/html", "application/xhtml+xml")
_YANDEX_HOSTS = re.compile(
    r"^(disk\.(360\.)?yandex\.(ru|com|kz|by|ua|uz|com\.tr|com\.am|com\.ge|az)|yadi\.sk)$"
)
_TELEGRAM_HOSTS = frozenset({"t.me", "telegram.me", "www.t.me", "telegram.dog"})
_TELEGRAM_RESERVED = frozenset(
    {"s", "c", "joinchat", "share", "addstickers", "proxy", "socks", "iv"}
)
_GDRIVE_HOSTS = frozenset({"drive.google.com", "docs.google.com"})


LITTLE_TEXT = 250
"""Characters of text below which a page is taken for the shell of a JavaScript site."""
_ROOT_TAGS = frozenset({"app-root", "my-app", "app-component", "ion-app"})
_ROOT_IDS = frozenset(
    {"root", "app", "app-root", "main-app", "react-root", "q-app", "svelte"}
    | {"__next", "__nuxt", "__layout", "___gatsby"}
)
"""Where the usual frameworks put a page: React, Vue, Angular, Next.js, Nuxt, Gatsby, Quasar."""
_WANTS_JAVASCRIPT = re.compile(r"java\s?script|джава\s?скрипт", re.IGNORECASE)
_BUNDLE = re.compile(
    r"/_next/static/|/_nuxt/|/_app/immutable/|/webpack|"
    r"(^|/)[\w~-]*(main|app|index|bundle|chunk|runtime|vendor|polyfills)"
    r"[\w~-]*([.-][0-9A-Za-z_-]{6,})?(\.chunk|\.bundle|\.min)?\.m?js(\?|$)"
)
"""Addresses that the usual bundlers give to their files."""
_NO_TEXT = frozenset({"script", "style", "template", "noscript", "title", "svg"})


class PageInfo(HTMLParser):
    """Title, meta tags and links of an HTML page, and whether it is only a shell that
    JavaScript fills (FR-DET-13)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.shell: str | None = None
        """The tag that a framework fills, such as ``<div id="root">``."""
        self.wants_javascript = False
        self.bundles = self.anchors = self.text_size = 0
        self._hidden: list[str] = []
        self.title: str | None = None
        self.meta: dict[str, str] = {}
        self.links: list[tuple[str, str]] = []
        self._in_title = False
        self._title_parts: list[str] = []

    @classmethod
    def parse(cls, text: str) -> PageInfo:
        info = cls()
        try:
            info.feed(text[:1_000_000])
            info.close()
        except Exception:  # broken HTML still gives partial information
            pass
        if info._title_parts and info.title is None:
            info.title = " ".join("".join(info._title_parts).split()) or None
        return info

    @property
    def javascript(self) -> str | None:
        """Why the page is empty without JavaScript, or nothing when it is not."""
        if self.text_size >= LITTLE_TEXT:
            return None
        if self.shell is not None:
            return f"almost no text without JavaScript: {self.shell} is to be filled by a script"
        if self.wants_javascript:
            return "almost no text without JavaScript: the page asks to turn it on"
        if self.bundles and not self.anchors:
            return "almost no text without JavaScript: only scripts of a bundler"
        return None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k.lower(): (v or "") for k, v in attrs}
        if tag in _NO_TEXT:
            self._hidden.append(tag)
        if tag in _ROOT_TAGS:
            self.shell = self.shell or f"<{tag}>"
        elif tag in ("div", "main", "section") and values.get("id", "").lower() in _ROOT_IDS:
            self.shell = self.shell or f'<{tag} id="{values["id"]}">'
        elif tag == "script" and _BUNDLE.search(values.get("src", "")):
            self.bundles += 1
        elif tag == "a" and values.get("href"):
            self.anchors += 1
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = values.get("property") or values.get("name")
            if key and "content" in values:
                self.meta.setdefault(key.lower(), values["content"])
        elif tag == "link" and "rel" in values and "href" in values:
            self.links.append((values["rel"].lower(), values["href"]))

    def handle_endtag(self, tag: str) -> None:
        if tag in self._hidden:
            del self._hidden[self._hidden.index(tag) :]
        if tag == "title" and self._in_title:
            self._in_title = False
            self.title = " ".join("".join(self._title_parts).split()) or None

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
        elif not self._hidden:
            self.text_size += len(" ".join(data.split()))
        elif "noscript" in self._hidden and _WANTS_JAVASCRIPT.search(data):
            self.wants_javascript = True


def is_html(response: Fetched) -> bool:
    content_type = response.headers.get("content-type", "").lower()
    return any(t in content_type for t in HTML_TYPES)


def site_root(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "/", "", ""))


def _extension(url: str) -> str:
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


class FileDetector:
    id: ClassVar[str] = "file"
    priority: ClassVar[int] = 90
    generic: ClassVar[bool] = False

    def match_url(self, url: str) -> float:
        host = (urlsplit(url).hostname or "").lower()
        if host in _TELEGRAM_HOSTS or host in _GDRIVE_HOSTS or _YANDEX_HOSTS.match(host):
            return 0.0
        return 0.8 if _extension(url) in FILE_EXTENSIONS else 0.3

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        response = await ctx.try_get(url, max_bytes=64 * 1024)
        if response is None or response.status >= 400:
            return []
        disposition = response.headers.get("content-disposition", "")
        attachment = "attachment" in disposition.lower()
        if is_html(response) and not attachment:
            return []
        if not attachment and looks_like_listing(response.body):
            return []  # the listing of an S3 bucket: the s3 detector offers the bucket
        if looks_like_feed(response.body):
            return []  # the feed detector offers it with its entries and files
        evidence = [f"Content-Type: {response.headers.get('content-type', 'unknown')}"]
        if attachment:
            evidence.append("Content-Disposition: attachment")
        length = response.headers.get("content-length")
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            head = await ctx.head(response.url)  # the GET was compressed in transit
            length = head.headers.get("content-length") if head is not None else None
        estimate: dict[str, Any] = {"bytes": int(length) if length and length.isdigit() else None}
        name = unquote(urlsplit(response.url).path.rsplit("/", 1)[-1]) or None
        return [
            make_candidate(
                "file",
                "file",
                response.url,
                confidence=0.95
                if attachment or _extension(response.url) in FILE_EXTENSIONS
                else 0.8,
                title=name,
                evidence=evidence,
                access={"level": "public"},
                estimate=estimate,
            )
        ]


class WordPressDetector:
    id: ClassVar[str] = "wordpress"
    priority: ClassVar[int] = 50
    generic: ClassVar[bool] = False

    def match_url(self, url: str) -> float:
        host = (urlsplit(url).hostname or "").lower()
        if host in _TELEGRAM_HOSTS or host in _GDRIVE_HOSTS or _YANDEX_HOSTS.match(host):
            return 0.0
        return 0.5

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        page = await ctx.try_get(url)
        if page is None or not is_html(page):
            return []
        evidence: list[str] = []
        api_root: str | None = None
        link_header = page.headers.get("link", "")
        match = re.search(r'<([^>]+)>;\s*rel="https://api\.w\.org/"', link_header)
        if match:
            api_root = match.group(1)
            evidence.append(f'Link: <{api_root}>; rel="https://api.w.org/"')
        info = PageInfo.parse(page.text)
        generator = info.meta.get("generator", "")
        if generator.lower().startswith("wordpress"):
            evidence.append(f"meta generator: {generator}")
        if "/wp-content/" in page.text or "/wp-includes/" in page.text:
            evidence.append("paths /wp-content/ or /wp-includes/ in HTML")
        if not evidence:
            return []
        root = site_root(page.url)
        api_root = api_root or urljoin(root, "wp-json/")
        if api_root.endswith("/wp-json/"):
            root = api_root[: -len("wp-json/")]  # WordPress may live in a subdirectory
        attributes: dict[str, Any] = {}
        access: dict[str, Any] = {"level": "public", "rest_api": "unknown"}
        title = info.meta.get("og:site_name") or info.title
        index = await ctx.try_get(api_root)
        estimate: dict[str, Any] = {}
        if index is not None and index.status == 200:
            try:
                document = index.json()
            except ValueError:
                document = None
            if isinstance(document, dict) and "wp/v2" in (document.get("namespaces") or []):
                access["rest_api"] = "enabled"
                evidence.append("GET /wp-json/ -> namespaces contains wp/v2")
                title = document.get("name") or title
                if generator:
                    attributes["generator"] = generator
                for kind in ("posts", "pages", "media", "comments"):
                    total = await ctx.try_get(
                        urljoin(api_root, f"wp/v2/{kind}?per_page=1&_fields=id")
                    )
                    value = total.headers.get("x-wp-total") if total is not None else None
                    if value and value.isdigit():
                        estimate[kind] = int(value)
            else:
                access["rest_api"] = "disabled"
        confidence = 0.98 if access["rest_api"] == "enabled" else 0.7
        attributes["api_root"] = api_root
        return [
            make_candidate(
                "website.wordpress",
                "site",
                root,
                confidence=confidence,
                title=title,
                platform="wordpress",
                evidence=evidence,
                access=access,
                estimate=estimate,
                attributes=attributes,
            )
        ]


class TelegramDetector:
    id: ClassVar[str] = "telegram"
    priority: ClassVar[int] = 80
    generic: ClassVar[bool] = False

    def match_url(self, url: str) -> float:
        return 1.0 if (urlsplit(url).hostname or "").lower() in _TELEGRAM_HOSTS else 0.0

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        parts = [p for p in urlsplit(url).path.split("/") if p]
        if not parts:
            return []
        if parts[0].startswith("+") or parts[0] == "joinchat":
            return [
                make_candidate(
                    "telegram.channel",
                    "channel",
                    url,
                    confidence=0.9,
                    platform="telegram",
                    evidence=["invite link"],
                    access={"level": "needs_auth"},
                )
            ]
        if parts[0] == "c" and len(parts) >= 2:
            return [
                make_candidate(
                    "telegram.channel",
                    "channel",
                    f"https://t.me/c/{parts[1]}",
                    confidence=0.9,
                    platform="telegram",
                    evidence=["link to a private channel (t.me/c/…)"],
                    access={"level": "needs_auth"},
                    attributes={"internal_id": parts[1]},
                )
            ]
        if parts[0] == "s" and len(parts) >= 2:
            parts = parts[1:]
        name = parts[0]
        if name.lower() in _TELEGRAM_RESERVED:
            return []
        post_id = parts[1] if len(parts) >= 2 and parts[1].isdigit() else None
        channel_url = f"https://t.me/{name}"
        page = await ctx.try_get(channel_url)
        evidence: list[str] = []
        title = None
        kind = "telegram.channel"
        estimate: dict[str, Any] = {}
        attributes: dict[str, Any] = {"username": name}
        if page is not None and page.status == 200:
            info = PageInfo.parse(page.text)
            title = info.meta.get("og:title")
            if title:
                evidence.append(f"og:title: {title}")
            extra = re.search(r'class="tgme_page_extra"[^>]*>([^<]+)<', page.text)
            if extra:
                text = " ".join(extra.group(1).split())
                evidence.append(f"tgme_page_extra: {text}")
                lowered = text.lower()
                if "subscriber" in lowered or "подписчик" in lowered:
                    count = re.sub(r"[^\d]", "", text.split(" sub")[0].split(" под")[0])
                    if count.isdigit():
                        estimate["subscribers"] = int(count)
                elif "member" in lowered or "участник" in lowered:
                    attributes["chat_type"] = "group"
                else:
                    kind = "telegram.account"
            else:
                kind = "telegram.account" if title else kind
        preview = await ctx.try_get(f"https://t.me/s/{name}")
        if preview is not None and preview.status == 200 and "tgme_widget_message" in preview.text:
            attributes["preview"] = True
            ids = [
                int(m)
                for m in re.findall(rf'data-post="{re.escape(name)}/(\d+)"', preview.text, re.I)
            ]
            if ids:
                estimate["last_message_id"] = max(ids)
            evidence.append("web preview t.me/s/ is available")
        else:
            attributes["preview"] = False
        access = {"level": "public" if attributes.get("preview") else "needs_auth"}
        candidates = [
            make_candidate(
                kind,
                "channel" if kind == "telegram.channel" else "account",
                channel_url,
                confidence=0.95 if evidence else 0.6,
                title=title,
                platform="telegram",
                evidence=evidence or ["t.me link"],
                access=access,
                estimate=estimate,
                attributes=attributes,
            )
        ]
        if post_id:
            candidates.insert(
                0,
                make_candidate(
                    "telegram.post",
                    "post",
                    f"https://t.me/{name}/{post_id}",
                    confidence=0.95,
                    title=title,
                    platform="telegram",
                    evidence=["link to a post"],
                    access=access,
                    attributes={"username": name, "message_id": int(post_id)},
                ),
            )
        return candidates


class YandexDiskDetector:
    id: ClassVar[str] = "yandex_disk"
    priority: ClassVar[int] = 80
    generic: ClassVar[bool] = False
    api: ClassVar[str] = "https://cloud-api.yandex.net/v1/disk/public/resources"

    def match_url(self, url: str) -> float:
        parts = urlsplit(url)
        if not _YANDEX_HOSTS.match((parts.hostname or "").lower()):
            return 0.0
        return 1.0 if parts.path.startswith(("/d/", "/i/")) or parts.hostname == "yadi.sk" else 0.3

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        response = await ctx.try_get(f"{self.api}?public_key={quote(url, safe='')}&limit=0")
        if response is None:
            return []
        if response.status != 200:
            return [
                make_candidate(
                    "cloud.yandex_disk",
                    "folder",
                    url,
                    confidence=0.6,
                    platform="yandex_disk",
                    evidence=[f"public API answered HTTP {response.status}"],
                    access={"level": "unavailable"},
                )
            ]
        try:
            document = response.json()
        except ValueError:
            return []
        if not isinstance(document, dict):
            return []
        is_dir = document.get("type") == "dir"
        embedded = document.get("_embedded") or {}
        estimate: dict[str, Any] = {}
        if is_dir and isinstance(embedded.get("total"), int):
            estimate["top_level_items"] = embedded["total"]
        if not is_dir and isinstance(document.get("size"), int):
            estimate["bytes"] = document["size"]
        return [
            make_candidate(
                "cloud.yandex_disk",
                "folder" if is_dir else "file",
                url,
                confidence=0.99,
                title=document.get("name"),
                platform="yandex_disk",
                evidence=[f"public API: type={document.get('type')}"],
                access={"level": "public"},
                estimate=estimate,
                attributes={"public_key": document.get("public_key", url)},
            )
        ]


class GoogleDriveDetector:
    id: ClassVar[str] = "google_drive"
    priority: ClassVar[int] = 80
    generic: ClassVar[bool] = False

    def match_url(self, url: str) -> float:
        return 1.0 if (urlsplit(url).hostname or "").lower() in _GDRIVE_HOSTS else 0.0

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        parts = urlsplit(url)
        path = parts.path
        query = parse_qs(parts.query)
        resource_key = next(iter(query.get("resourcekey", [])), None)
        # the page itself (already fetched for availability) tells whether Google asks to
        # sign in; nothing is entered, cloud.gdrive.public saves public items only
        page = await ctx.try_get(url)
        access: dict[str, Any] = {}
        title = None
        if page is not None:
            final_host = (urlsplit(page.url).hostname or "").lower()
            if final_host == "accounts.google.com":
                access = {"level": "needs_auth"}
            elif page.status == 404:
                access = {"level": "unavailable"}
            elif page.status == 200:
                access = {"level": "public"}
                title = _gdrive_title(PageInfo.parse(page.text)) if is_html(page) else None
        patterns = [
            (r"^/drive/(?:u/\d+/)?folders/([\w-]+)", "folder", "folder"),
            (r"^/file/d/([\w-]+)", "file", "file"),
            (r"^/(document|spreadsheets|presentation|forms)/d/([\w-]+)", "document", None),
        ]
        for pattern, scope, kind in patterns:
            match = re.match(pattern, path)
            if not match:
                continue
            file_id = match.group(match.lastindex or 1)
            doc_kind = kind or match.group(1)
            attributes: dict[str, Any] = {"id": file_id, "kind": doc_kind}
            if resource_key:
                attributes["resource_key"] = resource_key
            return [
                make_candidate(
                    "cloud.gdrive",
                    scope,
                    url,
                    confidence=0.95,
                    title=title,
                    platform="google_drive",
                    evidence=[f"Google Drive link: {doc_kind} {file_id}"],
                    access=access,
                    attributes=attributes,
                )
            ]
        file_id = next(iter(query.get("id", [])), None)
        if path == "/open" and file_id:
            return [
                make_candidate(
                    "cloud.gdrive",
                    "file",
                    url,
                    confidence=0.8,
                    platform="google_drive",
                    evidence=["Google Drive open?id= link"],
                    access=access,
                    attributes={"id": file_id, "kind": "unknown"},
                )
            ]
        return []


def _gdrive_title(info: PageInfo) -> str | None:
    """``Name - Google Drive`` (or Docs, Sheets, Slides) as ``Name``."""
    title = info.meta.get("og:title") or info.title
    if not title:
        return None
    for suffix in ("Google Drive", "Google Docs", "Google Sheets", "Google Slides", "Google Forms"):
        title = re.sub(rf"\s*[-–—]\s*{suffix}\s*$", "", title)
    return title.strip() or None


class WebDetector:
    """Fallback: any HTML page is a page and a part of a website (FR-DET-06)."""

    id: ClassVar[str] = "web"
    priority: ClassVar[int] = 0
    generic: ClassVar[bool] = True

    def match_url(self, url: str) -> float:
        return 0.1

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        page = await ctx.try_get(url)
        if page is None or page.status >= 400 or not is_html(page) or is_bot_check(page.text):
            return []
        if looks_like_feed(page.body):
            return []  # some servers call a feed HTML
        info = PageInfo.parse(page.text)
        root = site_root(page.url)
        evidence, attributes = ["HTML page"], {}
        if (reason := info.javascript) is not None:
            evidence.append(reason)
            attributes["rendering"] = "javascript"
        if (found := cms.recognize(page.url, page.headers.multi_items(), page.text)) is not None:
            evidence.append(f"{found.profile.name}: {'; '.join(found.evidence)}")
            attributes["cms"] = found.profile.id  # FR-DET-14: the crawl has a profile for it
        candidates = [
            make_candidate(
                "website",
                "site",
                root,
                confidence=0.5,
                title=info.meta.get("og:site_name") or info.title,
                evidence=list(evidence),
                access={"level": "public"},
                attributes=dict(attributes),
            )
        ]
        if ctx.route or urlsplit(page.url).path not in ("", "/"):
            candidates.append(
                make_candidate(
                    "web.page",
                    "page",
                    at_route(page.url, ctx.route or route_of(page.url)),
                    confidence=0.6,
                    title=info.meta.get("og:title") or info.title,
                    evidence=list(evidence),
                    access={"level": "public"},
                    attributes=dict(attributes),
                )
            )
        return candidates
