"""Entities of ``feed.rss``, made from the saved pages and the list of files (ADR-0058).

The feed is a ``channel``, its entries are ``post``, a category is a ``taxonomy``, a file that
the feed names is ``media``. So a capture opens in the viewer of posts, and the same words as in
WordPress name the parts: ``extra.categories``, ``extra.excerpt``, the role ``featured_media``.

The strategy makes them after everything was saved, and the normalizer makes them again from
``raw/feed/``.
"""

from __future__ import annotations

import hashlib
import html
import json
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal, Self
from urllib.parse import urlsplit

from maruvan_core.normalize import CaptureReader
from maruvan_core.warc import mask_url

from ..wordpress.content import MediaIndex, render
from .document import Document, Entry, Markup, Medium
from .pages import page_file

PLATFORM = "feed"
CATEGORY = "category"
ENCLOSURE, PICTURE = "enclosure", "featured_media"
Key = tuple[str, str]
State = Literal["queued", "saved", "same", "gone", "failed", "skipped"]


@dataclass(frozen=True)
class Saved:
    """A file that the feed names, as ``media.jsonl`` has it."""

    url: str
    """Without secrets: the ``native_id`` of the medium."""
    state: State
    type: str | None = None
    """The type and the size that the feed gives."""
    size: int | None = None
    title: str | None = None
    created_at: str | None = None
    """The date of the entry that attaches it. A picture has none: a series has one cover, and
    its date would be that of the newest episode."""
    reason: str | None = None
    """Why it is not in the capture."""
    path: str | None = None
    """``files/…``; of one that did not change, in the capture that has it."""
    name: str | None = None
    bytes: int | None = None
    mime: str | None = None
    sha256: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    warc_file: str | None = None
    record: str | None = None
    capture: str | None = None
    """Of one that did not change: the capture that has it."""

    @property
    def there(self) -> bool:
        """This capture shows the file, or an earlier one does."""
        return self.state in ("saved", "same")

    def line(self) -> dict[str, Any]:
        return {name: value for name, value in asdict(self).items() if value is not None}

    @classmethod
    def read(cls, line: Mapping[str, Any]) -> Self:
        known = cls.__dataclass_fields__
        return cls(**{name: value for name, value in line.items() if name in known})

    def but(self, state: State, **values: Any) -> Saved:
        return replace(self, state=state, **values)


def mark_of_medium(entity: Mapping[str, Any]) -> tuple[Any, ...]:
    """What the feed said of a saved file."""
    declared = (entity.get("extra") or {}).get("declared") or {}
    return declared.get("type"), declared.get("size")


class FeedEntities:
    """The entities of one capture. ``leaves`` tells of a post or of a medium whether an earlier
    capture has it as it is (FR-VER-02): it has no entity then."""

    def __init__(
        self,
        capture: CaptureReader,
        media: Mapping[str, Saved],
        leaves: Callable[[dict[str, Any], Key], bool] = lambda entity, parent: False,
    ) -> None:
        self.capture = capture
        self.feed: Key = ("channel", capture.url)
        self.media = media
        self.leaves = leaves
        self.counts: Counter[str] = Counter()
        self.index = MediaIndex()
        for one in media.values():
            if one.there and one.path:
                self.index.add(one.url, one.path)
        self._made: set[Key] = set()

    def page(
        self, number: int, document: Document, entries: list[Entry]
    ) -> Iterator[dict[str, Any]]:
        """The entities of the page with this number, the feed itself among those of the first."""
        if number == 1:
            yield from self._channel(document)
        for entry in entries:
            yield from self._entry(number, entry)

    # --- the parts ------------------------------------------------------------------------

    def _channel(self, document: Document) -> Iterator[dict[str, Any]]:
        attachments = []
        if document.image is not None:
            yield from self._medium(document.image, self.feed)
            attachments = self._attachments((document.image,))
        about = self._body(document.description)
        extra = {"format": document.format, **document.extra}
        if document.image is not None:
            extra["image"] = document.image.key
        yield self._entity(
            *self.feed,
            raw=(page_file(1), None),
            url=mask_url(document.url) if document.url else self.capture.url,
            title=document.title or urlsplit(self.capture.url).hostname,
            author=_author(document.author),
            lang=document.lang,
            attachments=attachments,
            extra=extra,
            content=[document.title, document.url, _source(document.description)],
            **about,
        )

    def _entry(self, number: int, entry: Entry) -> Iterator[dict[str, Any]]:
        raw = page_file(number), f"entry:{entry.number}"
        post: Key = ("post", entry.native_id)
        for name in entry.categories:
            key = (CATEGORY, name)
            if key not in self._made:
                self._made.add(key)
                yield self._entity(
                    *("taxonomy", f"{CATEGORY}:{name}"),
                    raw=raw,
                    title=name,
                    extra={"taxonomy": CATEGORY},
                    content=[name],
                )
        for medium in entry.media:
            yield from self._medium(medium, post)
        extra: dict[str, Any] = {
            **entry.extra,
            **({"guid": entry.guid} if entry.guid and entry.guid != entry.native_id else {}),
            **({"categories": list(entry.categories)} if entry.categories else {}),
        }
        if entry.media:
            extra["enclosures"] = [_declared(medium) for medium in entry.media]
        excerpt = self._body(entry.summary)["content_html"]
        if excerpt:
            extra["excerpt"] = excerpt
        entity = self._entity(
            *post,
            raw=raw,
            url=mask_url(entry.url) if entry.url else None,
            parent_id=self._id(self.feed),
            title=entry.title,
            author=_author(entry.author),
            created_at=entry.created_at,
            edited_at=entry.edited_at,
            lang=entry.lang,
            attachments=self._attachments(entry.media),
            extra=extra,
            content={**asdict(entry), "number": None},
            count=False,
            **self._body(entry.content),
        )
        if not self.leaves(entity, self.feed):
            self.counts["post"] += 1
            yield entity

    def _medium(self, medium: Medium, parent: Key) -> Iterator[dict[str, Any]]:
        """The entity of a file, where it is named first."""
        saved = self.media.get(medium.key)
        if saved is None or saved.state != "saved" or ("media", saved.url) in self._made:
            return
        self._made.add(("media", saved.url))
        declared = {"type": saved.type, "size": saved.size}
        extra = {
            "declared": {name: value for name, value in declared.items() if value is not None},
            "etag": saved.etag,
            "last_modified": saved.last_modified,
        }
        yield self._entity(
            *("media", saved.url),
            raw=(f"api/{saved.warc_file}", saved.record),
            url=saved.url,
            parent_id=self._id(parent),
            title=saved.title or saved.name,
            created_at=saved.created_at,
            file=None
            if saved.path is None
            else {
                "path": f"data/{saved.path}",
                "size": saved.bytes,
                "mime": saved.mime,
                "sha256": saved.sha256,
            },
            extra={name: value for name, value in extra.items() if value},
            content_hash=f"sha256:{saved.sha256}",
        )

    def _attachments(self, media: tuple[Medium, ...]) -> list[dict[str, str]]:
        found = []
        for medium in media:
            saved = self.media.get(medium.key)
            if saved is not None and saved.there:
                role = PICTURE if medium.picture else ENCLOSURE
                found.append({"entity_id": self._id(("media", saved.url)), "role": role})
        return found

    def _body(self, markup: Markup | None) -> dict[str, Any]:
        if markup is None:
            return {"text": None, "content_html": None}
        if not markup.html:
            paragraphs = [part.strip() for part in markup.source.split("\n\n") if part.strip()]
            shown = [html.escape(part, quote=False).replace("\n", "<br>") for part in paragraphs]
            return {"text": markup.source, "content_html": "".join(f"<p>{p}</p>" for p in shown)}
        body = render(markup.source, base=markup.base, media=self.index)
        return {"text": body.text or None, "content_html": body.html or None}

    def _id(self, key: Key) -> str:
        return self.capture.ids.of(*key)

    def _entity(
        self,
        kind: str,
        native_id: str,
        *,
        raw: tuple[str, str | None],
        content: Any = None,
        content_hash: str | None = None,
        count: bool = True,
        **fields: Any,
    ) -> dict[str, Any]:
        if count:
            self.counts[kind] += 1
        artifact, locator = raw
        digest = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
        return {
            "id": self._id((kind, native_id)),
            "project_id": self.capture.project_id,
            "kind": kind,
            "platform": PLATFORM,
            "native_id": native_id,
            "url": None,
            "parent_id": None,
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
            "raw_ref": self.capture.raw_ref(artifact, locator),
            "first_seen_capture_id": self.capture.capture_id,
            "last_seen_capture_id": self.capture.capture_id,
            "deleted_detected_at": None,
            "content_hash": content_hash or f"sha256:{digest}",
            **fields,
        }


def _source(markup: Markup | None) -> dict[str, Any] | None:
    return asdict(markup) if markup is not None else None


def _declared(medium: Medium) -> dict[str, Any]:
    found = {"url": medium.key, "type": medium.type, "size": medium.size, "title": medium.title}
    return {name: value for name, value in found.items() if value is not None}


def _author(person: Any) -> dict[str, Any] | None:
    if person is None or not (person.id or person.name):
        return None
    return {"native_id": person.id, "name": person.name or person.id, "entity_id": None}


__all__ = ["FeedEntities", "Key", "Saved", "State", "mark_of_medium"]
