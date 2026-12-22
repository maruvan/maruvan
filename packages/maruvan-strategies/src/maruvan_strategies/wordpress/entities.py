"""Entities of a WordPress capture, built from the native output of wparc (FR-ENT-01…06).

They come from ``data/raw/wparc/<domain>/data/*.jsonl`` and nothing else, during the capture
and later in ``maruvan normalize`` (FR-ENT-07): no request goes to the site, and doing it
again gives the same entities (FR-ENT-03). Each entity points to its JSONL line
(``raw_ref``, FR-ENT-02).

- ``wp_v2_posts`` → ``post``, ``wp_v2_pages`` → ``page``, ``wp_v2_media`` → ``media``
  (with the saved file), ``wp_v2_comments`` → ``comment``, ``wp_v2_users`` → ``account``,
  ``wp_v2_categories`` and ``wp_v2_tags`` → ``taxonomy``. Other routes stay in ``raw/``.
- ``content.rendered`` is sanitized and media links point to the saved copies
  (:mod:`.content`). Fields of the platform go to ``extra`` (FR-ENT-06), except the API
  links and the fields WordPress gives only to editors, such as e-mail addresses and IP
  addresses of commenters: the capture keeps what the site shows to everyone.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from maruvan_core.errors import MaruvanError
from maruvan_core.normalize import CaptureReader
from maruvan_core.package import sha256_file
from maruvan_core.plugin_api import PLUGIN_API_VERSION

from .content import MediaIndex, media_path, plain, render
from .wparc import Site

KINDS = ("account", "taxonomy", "media", "page", "post", "comment")
FILES = {
    "account": ("wp_v2_users.jsonl",),
    "taxonomy": ("wp_v2_categories.jsonl", "wp_v2_tags.jsonl"),
    "media": ("wp_v2_media.jsonl",),
    "page": ("wp_v2_pages.jsonl",),
    "post": ("wp_v2_posts.jsonl",),
    "comment": ("wp_v2_comments.jsonl",),
}
PRIVATE_FIELDS = frozenset(
    {"author_email", "author_ip", "author_user_agent", "email", "username", "first_name"}
    | {"last_name", "nickname", "locale", "registered_date", "roles", "capabilities"}
    | {"extra_capabilities", "password"}
)
"""Fields of the ``edit`` context (editors only): never copied into entities."""
API_FIELDS = frozenset({"_links", "_embedded"})
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?$")


def utc(value: Any) -> str | None:
    """``date_gmt`` of WordPress (UTC without a zone) as RFC 3339."""
    if not isinstance(value, str) or not _DATE.match(value) or value.startswith("0000"):
        return None
    return value + "Z"


def rendered(value: Any) -> str:
    """``{"rendered": "…"}`` of the REST API, or a plain string."""
    if isinstance(value, dict):
        value = value.get("rendered")
    return value if isinstance(value, str) else ""


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


@dataclass(frozen=True)
class SavedFile:
    path: str
    """Relative to ``data/``: ``files/wp-content/uploads/…``."""
    size: int
    sha256: str


class WordPressNormalizer:
    """``cms.wordpress.api``: the REST API records in the native output of wparc."""

    id: ClassVar[str] = "wordpress"
    version: ClassVar[str] = "1.0"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    handles: ClassVar[frozenset[str]] = frozenset({"cms.wordpress.api"})

    def normalize(self, capture: CaptureReader) -> Iterator[dict[str, Any]]:
        records = WordPressEntities(capture, Site.from_url(capture.url))
        if not records.data_dir.is_dir():
            raise MaruvanError(f"{records.artifact_dir} is not in the package")
        yield from records.entities()


@dataclass
class WordPressEntities:
    """Entities of one capture from the JSONL files wparc wrote."""

    capture: CaptureReader
    site: Site
    counts: dict[str, int] = field(default_factory=dict)
    skipped_lines: int = 0
    media: MediaIndex = field(default_factory=MediaIndex)
    _users: dict[int, str] = field(default_factory=dict)
    _ids: dict[str, set[int]] = field(default_factory=dict)
    _files: dict[int, SavedFile] = field(default_factory=dict)

    @property
    def artifact_dir(self) -> str:
        return f"data/raw/wparc/{self.site.host}/data"

    @property
    def data_dir(self) -> Path:
        return self.capture.data / "raw" / "wparc" / self.site.host / "data"

    @property
    def root(self) -> str:
        """The site root, to resolve relative links."""
        return self.site.origin + "/"

    # -- first pass: what other records refer to --------------------------------------------

    def prepare(self) -> None:
        """Users, ids of posts and pages, and the media saved in the package."""
        for _, _, item in self._rows("account"):
            self._users.setdefault(_int(item.get("id")), str(item.get("name") or ""))
        for kind in ("post", "page", "media"):
            self._ids[kind] = {_int(item.get("id")) for _, _, item in self._rows(kind)}
        for _, _, item in self._rows("media"):
            self._media_file(item)

    def _media_file(self, item: dict[str, Any]) -> None:
        url = item.get("source_url")
        rel = media_path(url) if isinstance(url, str) else None
        if rel is None or not isinstance(url, str):
            return
        local = self.capture.data / rel
        if not local.is_file() or local.is_symlink():
            return
        media_id = _int(item.get("id"))
        if media_id not in self._files:
            self._files[media_id] = SavedFile(rel, local.stat().st_size, sha256_file(local))
        self.media.add(url, rel)
        guid = rendered(item.get("guid"))
        if guid:
            self.media.add(guid, rel)
        details = item.get("media_details")
        sizes = details.get("sizes") if isinstance(details, dict) else None
        if isinstance(sizes, dict):
            for size in sizes.values():
                if isinstance(size, dict) and isinstance(size.get("source_url"), str):
                    self.media.add(size["source_url"], rel)
        original = details.get("original_image") if isinstance(details, dict) else None
        if isinstance(original, str) and "/" not in original:
            self.media.add(url.rsplit("/", 1)[0] + "/" + original, rel)

    # -- entities ---------------------------------------------------------------------------

    def entities(self) -> Iterator[dict[str, Any]]:
        """All entities, a generator: a site with many records is never held in memory."""
        self.prepare()
        builders = {
            "account": self._account,
            "taxonomy": self._taxonomy,
            "media": self._media,
            "page": self._post,
            "post": self._post,
            "comment": self._comment,
        }
        for kind in KINDS:
            seen: set[str] = set()
            for artifact, line_no, item in self._rows(kind):
                entity = builders[kind](kind, item)
                if entity is None or entity["native_id"] in seen:
                    continue
                seen.add(entity["native_id"])
                entity["raw_ref"] = {
                    "capture_id": self.capture.capture_id,
                    "artifact": artifact,
                    "locator": f"line:{line_no}",
                }
                entity.update(
                    project_id=self.capture.project_id,
                    platform="wordpress",
                    first_seen_capture_id=self.capture.capture_id,
                    last_seen_capture_id=self.capture.capture_id,
                    deleted_detected_at=None,
                    content_hash="sha256:"
                    + hashlib.sha256(
                        json.dumps(item, sort_keys=True, ensure_ascii=False).encode()
                    ).hexdigest(),
                )
                self.counts[kind] = self.counts.get(kind, 0) + 1
                yield entity

    def _rows(self, kind: str) -> Iterator[tuple[str, int, dict[str, Any]]]:
        for name in FILES[kind]:
            path = self.data_dir / name
            if not path.is_file():
                continue
            artifact = f"{self.artifact_dir}/{name}"
            with path.open(encoding="utf-8", errors="replace") as fh:
                for line_no, line in enumerate(fh, 1):
                    if not line.strip():
                        continue
                    try:
                        item = json.loads(line)
                    except ValueError:
                        self.skipped_lines += 1
                        continue
                    if isinstance(item, dict) and _int(item.get("id")) > 0:
                        yield artifact, line_no, item

    def _id(self, kind: str, native_id: str) -> str:
        return self.capture.ids.of(kind, native_id)

    def _post_ref(self, post_id: int) -> str | None:
        """The entity of a post, a page or a media file by its WordPress id."""
        for kind in ("post", "page", "media"):
            if post_id in self._ids.get(kind, set()):
                return self._id(kind, str(post_id))
        return None

    def _author(self, user_id: int, name: str | None = None) -> dict[str, Any] | None:
        if user_id <= 0:
            return {"native_id": None, "name": name, "entity_id": None} if name else None
        known = user_id in self._users
        return {
            "native_id": str(user_id),
            "name": name or self._users.get(user_id) or None,
            "entity_id": self._id("account", str(user_id)) if known else None,
        }

    def _extra(self, item: dict[str, Any], mapped: frozenset[str]) -> dict[str, Any]:
        skip = mapped | API_FIELDS | PRIVATE_FIELDS
        return {key: value for key, value in item.items() if key not in skip}

    def _base(self, kind: str, native_id: str, item: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": self._id(kind, native_id),
            "kind": kind,
            "native_id": native_id,
            "url": item.get("link") if isinstance(item.get("link"), str) else None,
            "parent_id": None,
            "thread_id": None,
            "reply_to_id": None,
            "author": None,
            "created_at": None,
            "edited_at": None,
            "title": None,
            "text": None,
            "content_html": None,
            "lang": None,
            "attachments": [],
            "metrics": {},
            "file": None,
        }

    def _post(self, kind: str, item: dict[str, Any]) -> dict[str, Any]:
        native = str(_int(item["id"]))
        entity = self._base(kind, native, item)
        content = item.get("content")
        protected = isinstance(content, dict) and bool(content.get("protected"))
        if not protected:
            body = render(rendered(content), base=entity["url"] or self.root, media=self.media)
            entity["content_html"] = body.html or None
            entity["text"] = body.text or None
        created = utc(item.get("date_gmt"))
        edited = utc(item.get("modified_gmt"))
        parent = _int(item.get("parent"))
        featured = _int(item.get("featured_media"))
        entity.update(
            title=plain(rendered(item.get("title"))) or None,
            author=self._author(_int(item.get("author"))),
            created_at=created,
            edited_at=edited if edited != created else None,
            parent_id=self._post_ref(parent) if parent else None,
            attachments=(
                [{"entity_id": self._id("media", str(featured)), "role": "featured_media"}]
                if featured in self._ids.get("media", set())
                else []
            ),
            extra=self._extra(
                item,
                frozenset(
                    {"id", "link", "title", "content", "date", "date_gmt", "modified"}
                    | {"modified_gmt"}
                ),
            ),
        )
        if protected:
            entity["extra"]["protected"] = True
        return entity

    def _media(self, kind: str, item: dict[str, Any]) -> dict[str, Any]:
        native = str(_int(item["id"]))
        entity = self._base(kind, native, item)
        url = item.get("source_url")
        if isinstance(url, str):
            entity["url"] = url
        saved = self._files.get(_int(item["id"]))
        mime = item.get("mime_type") if isinstance(item.get("mime_type"), str) else None
        if saved is not None:
            entity["file"] = {
                "path": f"data/{saved.path}",
                "size": saved.size,
                "mime": mime or mimetypes.guess_type(saved.path)[0],
                "sha256": saved.sha256,
            }
        caption = plain(rendered(item.get("caption")))
        alt = str(item.get("alt_text") or "")
        parent = _int(item.get("post"))
        created = utc(item.get("date_gmt"))
        edited = utc(item.get("modified_gmt"))
        entity.update(
            title=plain(rendered(item.get("title"))) or None,
            text="\n".join(part for part in (alt.strip(), caption) if part) or None,
            author=self._author(_int(item.get("author"))),
            created_at=created,
            edited_at=edited if edited != created else None,
            parent_id=self._post_ref(parent) if parent else None,
            extra=self._extra(
                item,
                frozenset(
                    {"id", "title", "date", "date_gmt", "modified", "modified_gmt", "source_url"}
                    | {"description"}
                ),
            ),
        )
        entity["extra"]["page_url"] = item.get("link")
        return entity

    def _comment(self, kind: str, item: dict[str, Any]) -> dict[str, Any]:
        native = str(_int(item["id"]))
        entity = self._base(kind, native, item)
        body = render(
            rendered(item.get("content")), base=entity["url"] or self.root, media=self.media
        )
        post = _int(item.get("post"))
        parent = _int(item.get("parent"))
        name = item.get("author_name") if isinstance(item.get("author_name"), str) else None
        entity.update(
            content_html=body.html or None,
            text=body.text or None,
            author=self._author(_int(item.get("author")), name or None),
            created_at=utc(item.get("date_gmt")),
            parent_id=self._post_ref(post) if post else None,
            reply_to_id=self._id("comment", str(parent)) if parent else None,
            extra=self._extra(
                item, frozenset({"id", "link", "content", "date", "date_gmt", "author_name"})
            ),
        )
        return entity

    def _account(self, kind: str, item: dict[str, Any]) -> dict[str, Any]:
        native = str(_int(item["id"]))
        entity = self._base(kind, native, item)
        description = item.get("description")
        entity.update(
            title=str(item.get("name") or item.get("slug") or native),
            text=plain(description) if isinstance(description, str) and description else None,
            extra=self._extra(item, frozenset({"id", "link", "name", "description"})),
        )
        return entity

    def _taxonomy(self, kind: str, item: dict[str, Any]) -> dict[str, Any]:
        taxonomy = str(item.get("taxonomy") or "term")
        native = f"{taxonomy}:{_int(item['id'])}"
        entity = self._base(kind, native, item)
        parent = _int(item.get("parent"))
        description = item.get("description")
        count = item.get("count")
        entity.update(
            title=plain(str(item.get("name") or "")) or None,
            text=plain(description) if isinstance(description, str) and description else None,
            parent_id=self._id(kind, f"{taxonomy}:{parent}") if parent else None,
            metrics={"count": count} if isinstance(count, int) else {},
            extra=self._extra(item, frozenset({"id", "link", "name", "description", "count"})),
        )
        return entity


__all__ = [
    "FILES",
    "KINDS",
    "PRIVATE_FIELDS",
    "SavedFile",
    "WordPressEntities",
    "WordPressNormalizer",
    "utc",
]
