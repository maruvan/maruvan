"""A channel of a capture as a feed of messages (FR-VIEW-20..26, ADR-0041).

:class:`Feed` reads the entities of a capture once into a temporary SQLite file and answers
from it: a page of messages at any place, the place of a message or of a day, the days that
have messages, the media. So a channel with a million messages opens at any point without
being read again, and nothing of it is held in memory.

The answers are data, never HTML (:mod:`.richtext`). An item of a feed is a message; the
messages of an album, which some sources give one by one, are one item. The comments of a
message are a feed of their own, its thread.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import tempfile
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

from .errors import UsageError
from .export import MANIFEST
from .rebuilt import entities_path
from .richtext import Block, from_html, from_text, with_found
from .search import Query, matching_entities, parse_query, places, readable_entities
from .storage import Storage
from .view import file_mime, is_program, packaged_file
from .wacz import saved_image

Document = dict[str, Any]

KINDS = {
    "photo": "photo",
    "video": "video",
    "round": "video",
    "round_video": "video",
    "animation": "video",
    "audio": "audio",
    "voice": "audio",
    "sticker": "sticker",
    "document": "document",
}
"""What a medium is for a filter, by the type the source gives it."""
FILTERS = ("photo", "video", "audio", "document", "sticker", "link", "poll")
"""What a message can be asked for: a kind of medium, a link in its text, a poll."""
BITS = {name: 1 << n for n, name in enumerate(FILTERS)}
MAIN = ""
"""The thread of the feed itself; a thread of comments has the id of its message."""
MAX_PAGE = 100
QUOTE_CHARS = 200
KEPT_QUERIES = 20
"""Searches whose results stay in the temporary file."""
TELEGRAM = frozenset({"t.me", "telegram.me", "telegram.dog"})
_LINK = re.compile(r"href=[\"']?https?://", re.IGNORECASE)
_CLOCK = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


class FeedClosed(Exception):
    """The feed was closed while a request was on its way to it."""


@dataclass(frozen=True)
class Filters:
    """What part of a feed is wanted (FR-VIEW-25)."""

    query: str | None = None
    """Words as ``maruvan search`` takes them."""
    kind: str | None = None
    """One of :data:`FILTERS`."""
    since: str | None = None
    """The first day, ``2026-03-01``, on the clock of this computer."""
    until: str | None = None

    def __post_init__(self) -> None:
        if self.kind is not None and self.kind not in BITS:
            raise UsageError(f"unknown kind {self.kind!r}: use {', '.join(FILTERS)}")
        for day in (self.since, self.until):
            if day is not None and not _DAY.fullmatch(day):
                raise UsageError(f"{day!r} is not a day such as 2026-03-01")


def is_feed(capture: Path) -> bool:
    """True for a capture of a channel or a chat, by the kinds of its entities (FR-VIEW-06)."""
    manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
    kinds = manifest.get("stats", {}).get("entities", {})
    return bool(kinds.get("channel") and kinds.get("message"))


class Feed:
    """The messages of one capture. Safe to use from several threads."""

    def __init__(self, capture: Path, storage: Storage) -> None:
        self.capture = capture
        self.storage = storage
        self.root = capture.resolve()
        self.manifest: Document = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
        self.stamp = feed_stamp(capture)
        """Of the entities it was made from: ``maruvan normalize`` may replace them."""
        self._lock = threading.Lock()
        self._closed = False
        self._tmp = tempfile.TemporaryDirectory(prefix="maruvan-feed-")
        self.workdir = Path(self._tmp.name)
        self.db = sqlite3.connect(
            self.workdir / "feed.sqlite", check_same_thread=False, isolation_level=None
        )
        self._about: Document | None = None
        self._queries: dict[str, int] = {}
        self._images: dict[str, tuple[Path, str] | None] = {}
        try:
            self._load()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self.db.close()
            self._tmp.cleanup()

    @contextmanager
    def _reading(self) -> Iterator[None]:
        """Requests come from several threads and share one connection."""
        with self._lock:
            if self._closed:
                raise FeedClosed
            yield

    # --- reading the capture --------------------------------------------------------------

    def _load(self) -> None:
        db = self.db
        for pragma in ("journal_mode = OFF", "synchronous = OFF"):
            db.execute(f"PRAGMA {pragma}")
        db.execute(
            "CREATE TABLE entities (seq INTEGER PRIMARY KEY, id TEXT, kind TEXT, data TEXT, "
            "url TEXT, thread TEXT, album TEXT, sort REAL, number INTEGER, day TEXT, kinds INTEGER)"
        )
        db.execute("CREATE TABLE attached (message TEXT, n INTEGER, media TEXT, kind TEXT)")
        db.execute("BEGIN")
        db.executemany(
            "INSERT INTO entities (id, kind, data, url, thread, album, sort, number, day, kinds) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            self._rows(),
        )
        db.execute("CREATE INDEX entities_id ON entities (id)")
        db.execute("CREATE INDEX entities_url ON entities (url) WHERE url IS NOT NULL")
        db.execute("CREATE INDEX entities_order ON entities (thread, sort, number, seq)")
        # the messages of an album after the first one, and the item they belong to
        db.execute("CREATE TABLE parts (message TEXT PRIMARY KEY, item TEXT) WITHOUT ROWID")
        db.execute(
            "CREATE TABLE items (id TEXT PRIMARY KEY, thread TEXT, pos INTEGER, day TEXT, "
            "kinds INTEGER) WITHOUT ROWID"
        )
        albums: dict[tuple[str, str], tuple[str, int]] = {}
        db.executemany("INSERT OR IGNORE INTO items VALUES (?, ?, ?, ?, ?)", self._items(albums))
        db.executemany(
            "UPDATE items SET kinds = ? WHERE id = ?",
            ((kinds, item) for item, kinds in albums.values()),
        )
        db.execute("CREATE INDEX parts_item ON parts (item)")
        # a comment names the message of an album it was written to
        db.execute(
            "UPDATE items SET thread = (SELECT item FROM parts WHERE message = thread) "
            "WHERE thread IN (SELECT message FROM parts)"
        )
        db.execute("CREATE INDEX items_pos ON items (thread, pos)")
        db.execute("CREATE INDEX items_day ON items (thread, day)")
        db.execute(
            "CREATE TABLE gallery (pos INTEGER PRIMARY KEY, media TEXT, item TEXT, kind TEXT)"
        )
        db.execute(
            "INSERT INTO gallery (media, item, kind) "
            "SELECT a.media, i.id, a.kind FROM attached a JOIN entities e ON e.id = a.message "
            "JOIN items i ON i.id = coalesce("
            "(SELECT item FROM parts WHERE message = a.message), a.message) "
            "WHERE i.thread = ? ORDER BY i.pos, e.number, e.seq, a.n",
            (MAIN,),
        )
        db.execute("CREATE INDEX gallery_kind ON gallery (kind, pos)")
        db.execute("DROP TABLE attached")
        db.execute(
            "CREATE TABLE found (query INTEGER, item TEXT, PRIMARY KEY (query, item)) WITHOUT ROWID"
        )
        db.execute("COMMIT")
        db.execute("PRAGMA optimize")

    def _rows(self) -> Iterator[tuple[Any, ...]]:
        for entity in readable_entities(self.capture):
            kind = str(entity.get("kind"))
            data = json.dumps(entity, ensure_ascii=False, separators=(",", ":"))
            if kind not in ("message", "comment"):
                yield (entity.get("id"), kind, data, *([None] * 7))
                continue
            extra = entity.get("extra") or {}
            thread = MAIN if kind == "message" else entity.get("thread_id")
            album = extra.get("grouped_id")
            moment = _moment(entity.get("created_at"))
            kinds = 0
            for n, one in enumerate(entity.get("attachments") or []):
                name = KINDS.get(str(one.get("role")), "document")
                kinds |= BITS[name]
                self.db.execute(
                    "INSERT INTO attached VALUES (?, ?, ?, ?)",
                    (entity.get("id"), n, one.get("entity_id"), name),
                )
            for one in _unsaved(extra):
                kinds |= BITS.get(KINDS.get(str(one.get("type")), ""), 0)
            if extra.get("link_preview") or _LINK.search(str(entity.get("content_html") or "")):
                kinds |= BITS["link"]
            if extra.get("poll"):
                kinds |= BITS["poll"]
            yield (
                entity.get("id"),
                kind,
                data,
                message_key(entity.get("url")),
                thread,
                None if album is None else str(album),
                moment.timestamp() if moment else None,
                _number(entity.get("native_id")),
                moment.strftime("%Y-%m-%d") if moment else None,
                kinds,
            )

    def _items(self, albums: dict[tuple[str, str], tuple[str, int]]) -> Iterator[tuple[Any, ...]]:
        rows = self.db.execute(
            "SELECT id, thread, album, day, kinds FROM entities WHERE thread IS NOT NULL "
            "ORDER BY thread, sort, number, seq"
        )
        current, pos = None, 0
        for entity_id, thread, album, day, kinds in rows:
            if thread != current:
                current, pos = thread, 0
            if album is not None:
                known = albums.get((thread, album))
                if known is not None:
                    albums[thread, album] = (known[0], known[1] | kinds)
                    self.db.execute(
                        "INSERT OR IGNORE INTO parts VALUES (?, ?)", (entity_id, known[0])
                    )
                    continue
                albums[thread, album] = (entity_id, kinds)
            yield entity_id, thread, pos, day, kinds
            pos += 1

    # --- what the pages ask for -----------------------------------------------------------

    def about(self) -> Document:
        """The channel (FR-VIEW-20) and what there is to filter by."""
        with self._reading():
            if self._about is None:
                self._about = self._describe()
            return self._about

    def page(
        self,
        *,
        offset: int = 0,
        limit: int = 40,
        filters: Filters | None = None,
        thread: str = MAIN,
        newest: bool = False,
    ) -> Document:
        """``limit`` items from the place ``offset`` on, and how many there are."""
        filters = filters or Filters()
        query = self._find(filters.query)
        with self._reading():
            where, values = self._where(filters, thread)
            total = self.db.execute(f"SELECT count(*) FROM items WHERE {where}", values).fetchone()
            rows = self.db.execute(
                f"SELECT id FROM items WHERE {where} "
                f"ORDER BY pos {'DESC' if newest else 'ASC'} LIMIT ? OFFSET ?",
                (*values, max(1, min(limit, MAX_PAGE)), max(0, offset)),
            ).fetchall()
            return {
                "total": total[0],
                "offset": max(0, offset),
                "items": [self._item(str(row[0]), query) for row in rows],
            }

    def place(
        self,
        *,
        item: str | None = None,
        day: str | None = None,
        filters: Filters | None = None,
        thread: str = MAIN,
        newest: bool = False,
    ) -> Document | None:
        """Where a message is, in the list that ``filters`` leave, or where a day begins.

        A message is named by its own id, or by that of a medium in it. A comment is found in
        its thread, whatever ``thread`` says. ``None``: the capture has no such message. An
        ``offset`` of ``None``: it has, but the filters leave it out.
        """
        filters = filters or Filters()
        self._find(filters.query)
        with self._reading():
            order, reverse = ("DESC", "ASC") if newest else ("ASC", "DESC")
            from_day, earlier = ("day <= ?", "pos > ?") if newest else ("day >= ?", "pos < ?")
            if item is not None:
                found = self._locate(item)
                if found is None:
                    return None
                item, thread, position = found
                where, values = self._where(filters, thread)
                listed = self.db.execute(
                    f"SELECT 1 FROM items WHERE {where} AND id = ?", (*values, item)
                ).fetchone()
                if listed is None:
                    return {"item": item, "thread": thread or None, "offset": None}
            else:
                if day is None or not _DAY.fullmatch(day):
                    raise UsageError("name an item or a day such as 2026-03-01")
                where, values = self._where(filters, thread)
                row = (
                    self.db.execute(
                        f"SELECT id, pos FROM items WHERE {where} AND {from_day} "
                        f"ORDER BY pos {order} LIMIT 1",
                        (*values, day),
                    ).fetchone()
                    or self.db.execute(  # past the end: the last one is the nearest
                        f"SELECT id, pos FROM items WHERE {where} ORDER BY pos {reverse} LIMIT 1",
                        values,
                    ).fetchone()
                )
                if row is None:
                    return None
                item, position = str(row[0]), int(row[1])
            offset = self.db.execute(
                f"SELECT count(*) FROM items WHERE {where} AND {earlier}",
                (*values, position),
            ).fetchone()[0]
            return {"item": item, "thread": thread or None, "offset": offset}

    def days(self, filters: Filters | None = None, thread: str = MAIN) -> list[Document]:
        """The days that have messages, for a calendar (FR-VIEW-21)."""
        filters = filters or Filters()
        self._find(filters.query)
        with self._reading():
            where, values = self._where(filters, thread)
            rows = self.db.execute(
                f"SELECT day, count(*) FROM items WHERE {where} AND day IS NOT NULL "
                "GROUP BY day ORDER BY day",
                values,
            )
            return [{"day": day, "items": count} for day, count in rows]

    def media(self, kind: str, *, offset: int = 0, limit: int = 60) -> Document:
        """The saved media of one kind, those of the newest messages first (FR-VIEW-26)."""
        with self._reading():
            total = self.db.execute(
                "SELECT count(*) FROM gallery WHERE kind = ?", (kind,)
            ).fetchone()[0]
            rows = self.db.execute(
                "SELECT media, item FROM gallery WHERE kind = ? ORDER BY pos DESC LIMIT ? OFFSET ?",
                (kind, max(1, min(limit, MAX_PAGE)), max(0, offset)),
            ).fetchall()
            media = []
            for entity_id, item in rows:
                message = self._entity(item) or {}
                media.append(
                    {
                        "item": item,
                        "created_at": message.get("created_at"),
                        "media": self._saved(entity_id, kind),
                    }
                )
            return {"total": total, "offset": max(0, offset), "media": media}

    def file(self, entity_id: str) -> tuple[Path, str, str] | None:
        """The file of a medium: its path, its type and its name."""
        with self._reading():
            entity = self._entity(entity_id)
        if entity is None or entity.get("kind") not in ("media", "file"):
            return None
        file = entity.get("file") or {}
        source = packaged_file(self.root, str(file.get("path") or ""))
        return None if source is None else (source, file_mime(file), _name(entity))

    def image(self, url: str) -> tuple[Path, str] | None:
        """A picture that the capture has only among the records of its web copy, such as the
        avatar in the web preview of Telegram."""
        with self._reading():
            return self._image(url)

    # --- parts of the answers -------------------------------------------------------------

    def _describe(self) -> Document:
        row = self.db.execute(
            "SELECT data FROM entities WHERE kind = 'channel' ORDER BY seq LIMIT 1"
        ).fetchone()
        channel = json.loads(row[0]) if row else {}
        extra = channel.get("extra") or {}
        total, first, last = self.db.execute(
            "SELECT count(*), min(day), max(day) FROM items WHERE thread = ?", (MAIN,)
        ).fetchone()
        comments = self.db.execute(
            "SELECT count(*) FROM items WHERE thread != ?", (MAIN,)
        ).fetchone()[0]
        counts = {
            name: self.db.execute(
                "SELECT count(*) FROM items WHERE thread = ? AND kinds & ?", (MAIN, bit)
            ).fetchone()[0]
            for name, bit in BITS.items()
        }
        media = dict(self.db.execute("SELECT kind, count(*) FROM gallery GROUP BY kind"))
        subscribers = extra.get("subscribers")
        return {
            "id": channel.get("id"),
            "title": channel.get("title") or channel.get("native_id"),
            "username": extra.get("username"),
            "url": _web(channel.get("url")),
            "verified": bool(extra.get("verified")),
            "description": _blocks(from_text(str(channel.get("text") or ""))),
            "subscribers": subscribers if isinstance(subscribers, int) else None,
            "captured_at": self.manifest.get("started_at"),
            "avatar": self._avatar(channel),
            "messages": total,
            "comments": comments,
            "first_day": first,
            "last_day": last,
            "counts": {name: count for name, count in counts.items() if count},
            "media": {name: media[name] for name in FILTERS if media.get(name)},
        }

    def _where(self, filters: Filters, thread: str) -> tuple[str, list[Any]]:
        parts, values = ["thread = ?"], [thread]
        conditions: list[tuple[str, Any]] = []
        if filters.kind is not None:
            conditions.append(("kinds & ?", BITS[filters.kind]))
        if filters.since is not None:
            conditions.append(("day >= ?", filters.since))
        if filters.until is not None:
            conditions.append(("day <= ?", filters.until))
        if filters.query is not None:
            number = self._queries.get(filters.query, -1)
            conditions.append(("id IN (SELECT item FROM found WHERE query = ?)", number))
        for condition, value in conditions:
            parts.append(condition)
            values.append(value)
        return " AND ".join(parts), values

    def _find(self, text: str | None) -> Query | None:
        """Keep what the search index finds in this capture. The index is brought up to date
        first, so the first search in a capture may take a while: nobody waits for the lock."""
        if text is None:
            return None
        query = parse_query(text)
        with self._reading():
            if text in self._queries:
                return query
        found = matching_entities(self.storage, self.capture, query)
        with self._reading():
            if text in self._queries:
                return query
            if len(self._queries) >= KEPT_QUERIES:
                oldest = next(iter(self._queries))
                self.db.execute("DELETE FROM found WHERE query = ?", (self._queries.pop(oldest),))
            number = max(self._queries.values(), default=0) + 1
            self.db.execute("BEGIN")
            self.db.executemany(
                "INSERT OR IGNORE INTO found "
                "SELECT ?1, coalesce((SELECT item FROM parts WHERE message = ?2), ?2)",
                ((number, entity_id) for entity_id in found),
            )
            self.db.execute("COMMIT")
            self._queries[text] = number
        return query

    def _entity(self, entity_id: Any) -> Document | None:
        row = self.db.execute("SELECT data FROM entities WHERE id = ?", (entity_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def _locate(self, entity_id: str) -> tuple[str, str, int] | None:
        """The item of a message or of a medium, its thread and its place there."""
        for _ in range(3):  # a medium, its message, the album of the message
            row = self.db.execute(
                "SELECT id, thread, pos FROM items WHERE id = ?", (entity_id,)
            ).fetchone()
            if row is not None:
                return str(row[0]), str(row[1]), int(row[2])
            part = self.db.execute(
                "SELECT item FROM parts WHERE message = ?", (entity_id,)
            ).fetchone()
            if part is not None:
                entity_id = str(part[0])
                continue
            entity = self._entity(entity_id)
            if entity is None or entity.get("kind") != "media" or not entity.get("parent_id"):
                return None
            entity_id = str(entity["parent_id"])
        return None

    def _messages(self, item: str) -> list[Document]:
        """The messages of an item, in the order they were sent."""
        rows = self.db.execute(
            "SELECT data FROM entities WHERE id = ?1 "
            "OR id IN (SELECT message FROM parts WHERE item = ?1) ORDER BY sort, number, seq",
            (item,),
        )
        return [json.loads(row[0]) for row in rows]

    def _item(self, item: str, query: Query | None) -> Document:
        messages = self._messages(item)
        first = messages[0]
        extras = [message.get("extra") or {} for message in messages]
        extra = extras[0]
        texts = [message for message in messages if message.get("text")]
        text = [block for message in texts for block in _text(message)]
        if query is not None:
            wanted = query
            text = with_found(text, lambda one: places(one, wanted))
        metrics = first.get("metrics") or {}
        service = extra.get("service")
        edited = [str(one["edited_at"]) for one in messages if one.get("edited_at")]
        author = first.get("author") or {}
        return {
            "id": item,
            "kind": first["kind"],
            "messages": [message["id"] for message in messages],
            "url": _web(first.get("url")),
            "created_at": first.get("created_at"),
            "edited": bool(edited or any(one.get("edited") for one in extras)),
            "edited_at": max(edited) if edited else None,
            "author": author.get("name"),
            "text": _blocks(text, self._target),
            "media": [one for message in messages for one in self._media(message)],
            "reply": self._reply(first),
            "forwarded": self._forwarded(extra),
            "link": self._preview(next((e["link_preview"] for e in extras if _has(e)), None)),
            "poll": _poll(next((e["poll"] for e in extras if e.get("poll")), None)),
            "service": None if not service else service if isinstance(service, str) else "",
            "pinned": any(one.get("pinned") for one in extras),
            "views": _count(metrics.get("views")),
            "forwards": _count(metrics.get("forwards")),
            "reactions": _reactions(metrics.get("reactions")),
            "comments": self.db.execute(
                "SELECT count(*) FROM items WHERE thread = ?", (item,)
            ).fetchone()[0],
        }

    def _target(self, url: str | None) -> str | None:
        """The message of this capture that a link opens (FR-VIEW-23)."""
        key = message_key(url)
        if key is None:
            return None
        row = self.db.execute("SELECT id FROM entities WHERE url = ? LIMIT 1", (key,)).fetchone()
        return str(row[0]) if row else None

    def _media(self, message: Document) -> Iterator[Document]:
        for one in message.get("attachments") or []:
            yield self._saved(str(one.get("entity_id")), str(one.get("role")))
        for one in _unsaved(message.get("extra") or {}):
            kind = str(one.get("type") or "other")
            place = [float(one[key]) for key in ("lat", "long") if one.get(key) is not None]
            title = one.get("title") or one.get("name")
            yield {
                "id": None,
                "kind": KINDS.get(kind, "other"),
                "type": kind,
                "state": "missing",
                "reason": one.get("reason"),
                "name": _joined(title, one.get("address"), one.get("extra")),
                "program": False,
                "place": place if len(place) == 2 else None,
                "mime": None,
                "size": None,
                "duration": _seconds(one.get("duration")),
            }

    def _saved(self, entity_id: str, role: str) -> Document:
        entity = self._entity(entity_id) or {}
        file = entity.get("file") or {}
        extra = entity.get("extra") or {}
        kind = str(extra.get("type") or role)
        there = packaged_file(self.root, str(file.get("path") or "")) is not None
        return {
            "id": entity_id if there else None,
            "kind": KINDS.get(kind, "document"),
            "type": kind,
            "state": "lost" if not there else "cut" if extra.get("truncated") else "saved",
            "reason": None,
            "name": _name(entity),
            "program": is_program(_name(entity)),
            "place": None,
            "mime": file_mime(file) or None,
            "size": file.get("size"),
            "duration": _seconds(extra.get("duration")),
        }

    def _reply(self, message: Document) -> Document | None:
        about = (message.get("extra") or {}).get("reply_to") or {}
        target = message.get("reply_to_id")
        entity = self._entity(target) if target else None
        if entity is None:
            if message["kind"] == "comment" and not about.get("top_id"):
                return None  # to the message above the thread, which is there to see
            if not about:
                return None
            text, author = about.get("text"), about.get("author")
            return {
                "item": None,
                "url": _web(about.get("url")),
                "author": author,
                "text": _short(text),
                "kind": None,
            }
        roles = [str(one.get("role")) for one in entity.get("attachments") or []]
        return {
            "item": entity["id"],
            "url": _web(entity.get("url")),
            "author": (entity.get("author") or {}).get("name"),
            "text": _short(entity.get("text")),
            "kind": KINDS.get(roles[0], "document") if roles else None,
        }

    def _forwarded(self, extra: Document) -> Document | None:
        source = extra.get("forwarded_from")
        if not source:
            return None
        url = source.get("url")
        return {"name": source.get("name"), "url": _web(url), "item": self._target(url)}

    def _preview(self, link: Document | None) -> Document | None:
        if not link:
            return None
        image = link.get("image")
        return {
            "url": _web(link.get("url")),
            "site": link.get("site_name"),
            "title": link.get("title"),
            "description": _short(link.get("description"), 400),
            "image": image if image and self._image(str(image)) else None,
            "item": self._target(link.get("url")),
        }

    def _avatar(self, channel: Document) -> Document | None:
        """The entity of the picture, or its address in the web copy."""
        for one in channel.get("attachments") or []:
            entity = self._entity(one.get("entity_id"))
            file = (entity or {}).get("file") or {}
            if entity and packaged_file(self.root, str(file.get("path") or "")) is not None:
                return {"id": entity["id"], "url": None}
        photo = (channel.get("extra") or {}).get("photo")
        if not photo:
            return None
        url = urljoin(str(channel.get("url") or ""), str(photo))
        return {"id": None, "url": url} if self._image(url) else None

    def _image(self, url: str) -> tuple[Path, str] | None:
        key = hashlib.sha256(url.encode("utf-8", errors="replace")).hexdigest()
        if key not in self._images:
            self._images[key] = saved_image(self.capture / "data" / "web", url, self.workdir)
        return self._images[key]


def feed_stamp(capture: Path) -> tuple[str, int]:
    """What tells one version of the entities of a capture from another."""
    source = entities_path(capture)
    return str(source), source.stat().st_mtime_ns


def message_key(url: Any) -> str | None:
    """What the addresses of one message have in common. Telegram has several forms: ``t.me``
    and ``telegram.me``, with ``/s/`` for the web preview, ``?single`` for a part of an
    album, the number of a topic between the name of a chat and that of a message."""
    if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        return None
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").removeprefix("www.")
    except ValueError:
        return None
    if host not in TELEGRAM:
        return parts._replace(fragment="").geturl()
    path = [part for part in parts.path.split("/") if part]
    if path[:1] == ["s"]:
        del path[0]
    chat = path[:2] if path[:1] == ["c"] else path[:1]
    numbers = path[len(chat) :]
    if not chat or not numbers or not all(number.isdecimal() for number in numbers):
        return None
    key = f"{'/'.join(chat).lower()}/{int(numbers[-1])}"
    comment = parse_qs(parts.query).get("comment", [""])[0]
    return f"{key}?comment={int(comment)}" if comment.isdecimal() else key


# --- fields of the entities -----------------------------------------------------------------


def _unsaved(extra: Document) -> list[Document]:
    """The media of a message that the capture does not have, or that have no file."""
    found = [one for one in extra.get("unavailable_media") or [] if isinstance(one, dict)]
    state = extra.get("media")
    return [*found, state] if isinstance(state, dict) else found


def _text(message: Document) -> list[Block]:
    html = message.get("content_html")
    return from_html(str(html)) if html else from_text(str(message["text"]))


def _blocks(blocks: Iterable[Block], target: Any = None) -> list[Document]:
    return [
        {
            "kind": block.kind,
            "runs": [
                {
                    "text": run.text,
                    "marks": list(run.marks),
                    "href": run.href,
                    "item": target(run.href) if target is not None and run.href else None,
                }
                for run in block.runs
            ],
        }
        for block in blocks
    ]


def _has(extra: Document) -> bool:
    link = extra.get("link_preview")
    return isinstance(link, dict) and any(link.values())


def _poll(poll: Document | None) -> Document | None:
    if not isinstance(poll, dict):
        return None
    options = [one for one in poll.get("options") or [] if isinstance(one, dict)]
    votes = [_count(one.get("voters")) for one in options]
    total = _count(poll.get("total_voters")) or sum(vote or 0 for vote in votes)
    shares: list[int | None] = []
    for one, vote in zip(options, votes, strict=True):
        percent = str(one.get("percent") or "").removesuffix("%")
        if percent.isdecimal():
            shares.append(int(percent))
        else:
            shares.append(round(100 * vote / total) if total and vote is not None else None)
    return {
        "question": str(poll.get("question") or ""),
        "options": [
            {"text": str(one.get("text") or ""), "votes": vote, "share": share}
            for one, vote, share in zip(options, votes, shares, strict=True)
        ],
        "votes": total or None,
    }


def _reactions(reactions: Any) -> list[Document]:
    """The most used first. Emoji that a channel made itself have only a number; they are
    counted together, under an empty name."""
    if not isinstance(reactions, dict):
        return []
    counts: dict[str, int] = {}
    for name, count in reactions.items():
        shown = "" if ":" in name else name
        counts[shown] = counts.get(shown, 0) + (_count(count) or 0)
    ordered = sorted(counts.items(), key=lambda one: -one[1])
    return [{"name": name, "count": count} for name, count in ordered if count]


def _name(entity: Document) -> str:
    """A name for the file of a medium, one that is safe to give to a browser."""
    extra = entity.get("extra") or {}
    path = str((entity.get("file") or {}).get("path") or "")
    name = str(extra.get("name") or entity.get("title") or PurePosixPath(path).name)
    return re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]+', "_", name).strip(" .")[:200] or "file"


def _moment(value: Any) -> datetime | None:
    """A time of an entity on the clock of this computer."""
    try:
        return datetime.fromisoformat(str(value)).astimezone() if value else None
    except (ValueError, OverflowError, OSError):
        return None


def _number(native_id: Any) -> int | None:
    tail = str(native_id or "").rpartition("/")[2]
    return int(tail) if tail.isdecimal() and len(tail) < 19 else None


def _seconds(value: Any) -> float | None:
    """``5.0`` or ``1:02:03``."""
    if isinstance(value, int | float):
        return float(value)
    found = _CLOCK.fullmatch(str(value or "").strip())
    if found is None:
        return None
    hours, minutes, seconds = (int(part or 0) for part in found.groups())
    return float(hours * 3600 + minutes * 60 + seconds)


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _joined(*parts: Any) -> str | None:
    return ", ".join(str(part) for part in parts if part) or None


def _short(text: Any, limit: int = QUOTE_CHARS) -> str | None:
    shown = " ".join(str(text or "").split())
    return shown if len(shown) <= limit else shown[:limit].rstrip() + "…"


def _web(url: Any) -> str | None:
    text = str(url or "")
    return text if text.lower().startswith(("http://", "https://")) else None


__all__ = [
    "FILTERS",
    "MAIN",
    "Feed",
    "FeedClosed",
    "Filters",
    "feed_stamp",
    "is_feed",
    "message_key",
]
