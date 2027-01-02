"""The videos of a channel, a playlist or a page as their viewers know them (FR-VIEW-50,
ADR-0072).

:class:`Videos` reads the entities of a capture once into a temporary SQLite file
(:mod:`.opened`) and answers from it: the videos by list, day and words, one of them with its
description, its chapters, its files and its comments, and the words of its subtitles.

The list of a source may have videos that the capture does not: they are no entities, and the
coverage of the capture says why they are not there.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from .chain import HELD
from .commented import MAX_PAGE, TREE, CommentedCapture, away_of, count_of, runs_of, time_of
from .document import Node, from_html, with_found
from .file_types import extension_of, file_name, mime_of, type_of
from .files import folded, is_shown, natural, node_data
from .opened import (
    Document,
    check_day,
    date_text,
    kinds_of,
    moment_of,
    object_of,
    short_text,
    web_address,
)
from .query import Query, places
from .richtext import from_text
from .subtitles import EXTENSIONS, MIMES, read_cues
from .subtitles import MAX_BYTES as SUBTITLE_BYTES
from .view import file_mime, is_program, packaged_file

VideoSort = Literal["newest", "oldest", "listed", "views"]
SORTS: dict[VideoSort, str] = {
    "newest": "time DESC, seq",
    "oldest": "time, seq DESC",
    "listed": "seq",
    "views": "views DESC, seq",
}
Role = Literal["video", "subtitles", "captions", "thumbnail", "other"]
ROLES: tuple[Role, ...] = ("video", "subtitles", "captions", "thumbnail", "other")
"""What a file is to its video. ``subtitles`` somebody wrote, ``captions`` are of a machine."""
LISTS = frozenset({"channel", "playlist"})
FACTS = (
    "series", "season", "episode", "artists", "track", "album", "location", "license",
    "age_limit",
)  # fmt: skip
"""What a page says about a video beside its counters and tags."""

MAX_LISTS = 500
SUMMARY = 200
BEFORE_FOUND = 60
TEXT_CHARS = 200_000
"""How much of a description is shown."""
MOST = 2**62
"""The largest number that SQLite takes, and no counter needs."""


@dataclass(frozen=True)
class VideoFilters:
    """What part of the videos is wanted."""

    query: str | None = None
    """Words as ``maruvan search`` takes them."""
    list: str | None = None
    """The id of a channel or a playlist; what is in the lists inside it counts too."""
    since: str | None = None
    """The first day, ``2026-03-01``, on the clock of this computer."""
    until: str | None = None

    def __post_init__(self) -> None:
        for day in (self.since, self.until):
            check_day(day)


def is_videos(capture: Path) -> bool:
    """True for a capture of videos, by the kinds of its entities (FR-VIEW-06)."""
    kinds = kinds_of(capture)
    return bool(kinds.get("video")) and not kinds.get("message")


class Videos(CommentedCapture):
    """The videos of one capture. Safe to use from several threads."""

    # --- reading the capture --------------------------------------------------------------

    def _load(self) -> None:
        super()._load()
        db = self.db
        db.execute(
            "CREATE TABLE videos (seq INTEGER PRIMARY KEY, id TEXT UNIQUE, list TEXT, time REAL, "
            "day TEXT, views INTEGER, comments INTEGER DEFAULT 0)"
        )
        db.execute(f"CREATE TABLE lists ({TREE}, label TEXT, fold TEXT, videos INTEGER DEFAULT 0)")
        db.execute("CREATE TABLE files (id TEXT PRIMARY KEY, video TEXT, rank INTEGER, name TEXT)")
        # what an address in a text names
        db.execute("CREATE TABLE addresses (key TEXT PRIMARY KEY, id TEXT) WITHOUT ROWID")
        db.executemany(
            "INSERT OR IGNORE INTO entities (seq, id, kind, data) VALUES (?, ?, ?, ?)",
            self._rows(),
        )
        db.execute("DELETE FROM comments WHERE kind NOT IN (SELECT id FROM videos)")
        db.execute("DELETE FROM files WHERE video NOT IN (SELECT id FROM videos)")
        for table in ("lists", "comments"):
            self._walk(table)
        db.execute("CREATE INDEX files_video ON files (video, rank, name)")
        db.execute(
            "UPDATE videos SET comments = "
            "(SELECT count(*) FROM comments c WHERE c.kind = videos.id)"
        )
        db.execute(
            "CREATE TABLE inside (list TEXT, video TEXT, PRIMARY KEY (list, video)) WITHOUT ROWID"
        )
        db.execute(
            "INSERT INTO inside WITH RECURSIVE up (list, video) AS ("
            "SELECT v.list, v.id FROM videos v JOIN lists l ON l.id = v.list UNION "
            "SELECT l.parent, up.video FROM up JOIN lists l ON l.id = up.list "
            "WHERE l.parent != '') SELECT list, video FROM up"
        )
        db.execute("UPDATE lists SET videos = (SELECT count(*) FROM inside WHERE list = lists.id)")

    def _rows(self) -> Iterator[tuple[Any, ...]]:
        for seq, entity in enumerate(self._entities()):
            kind, entity_id = str(entity.get("kind")), str(entity.get("id"))
            if kind == "video":
                self._add_video(seq, entity)
            elif kind in LISTS:
                name = _title(entity) or str(entity.get("native_id"))
                self._insert(
                    "lists",
                    (entity_id, "list", entity.get("parent_id")),
                    (0.0, natural(name), seq),
                    *(name, folded(name), 0),
                )
            elif kind == "media":
                self.db.execute(
                    "INSERT OR IGNORE INTO files VALUES (?, ?, ?, ?)",
                    (
                        entity_id,
                        str(entity.get("parent_id")),
                        ROLES.index(_role(entity)),
                        file_name(entity),
                    ),
                )
            elif kind == "comment":
                self._add_comment(seq, entity)
            yield (
                seq,
                entity_id,
                kind,
                json.dumps(entity, ensure_ascii=False, separators=(",", ":")),
            )

    def _add_video(self, seq: int, entity: Document) -> None:
        moment = moment_of(entity.get("created_at"))
        self.db.execute(
            "INSERT OR IGNORE INTO videos (seq, id, list, time, day, views) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                seq,
                str(entity.get("id")),
                str(entity.get("parent_id") or ""),
                time_of(entity),
                moment.strftime("%Y-%m-%d") if moment else None,
                min(count_of(entity, "views") or 0, MOST),
            ),
        )
        key = address_key(entity.get("url"))
        if key is not None:
            self.db.execute(
                "INSERT OR IGNORE INTO addresses VALUES (?, ?)", (key, str(entity.get("id")))
            )

    # --- what the pages ask for -----------------------------------------------------------

    def about(self, chosen: str | None = None) -> Document | None:
        """How much there is, and the channel or the playlist: ``chosen``, or the one that has
        all others in it. ``None``: the capture has no such list."""
        with self._reading():
            videos, first, last = self.db.execute(
                "SELECT count(*), min(day), max(day) FROM videos"
            ).fetchone()
            comments, lists = (
                self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                for table in ("comments", "lists")
            )
            source = self._source_list(chosen)
            if source is None and chosen is not None:
                return None
            only = self.db.execute("SELECT id FROM videos").fetchone() if videos == 1 else None
            return {
                "videos": videos,
                "lists": lists,
                "comments": comments,
                "first_day": first,
                "last_day": last,
                "captured_at": date_text(self.manifest.get("started_at")),
                "only": str(only[0]) if only else None,
                "sorts": self._sorts(),
                "sort": self._usual_sort(source),
                "source": self._describe(source) if source is not None else None,
            }

    def lists(
        self, *, query: str | None = None, chosen: str | None = None, limit: int = 200
    ) -> Document:
        """The channels and playlists that have videos, without the one that has all of them in
        it. All when there are no more than ``limit``, as they are inside each other; else, or with
        ``query``, those with most videos. ``chosen`` is one of them that is wanted in any case."""
        words = folded(query or "").split()
        limit = max(1, min(limit, MAX_LISTS))
        with self._reading():
            whole = self._source_list(None)
            where = " AND ".join(["videos > 0", "id IS NOT ?", *["instr(fold, ?)"] * len(words)])
            values = (whole, *words)
            total = self.db.execute(f"SELECT count(*) FROM lists WHERE {where}", values).fetchone()
            order = "pos" if total[0] <= limit and not words else "videos DESC, pos"
            columns = f"SELECT id, label, depth - {int(whole is not None)}, videos FROM lists WHERE"
            rows = self.db.execute(
                f"{columns} {where} ORDER BY {order} LIMIT ?", (*values, limit)
            ).fetchall()
            one = self.db.execute(f"{columns} id = ? AND id IS NOT ?", (chosen, whole)).fetchone()
            return {
                "total": total[0],
                "lists": [_choice(*row) for row in rows],
                "chosen": _choice(*one) if one else None,
            }

    def page(
        self,
        *,
        filters: VideoFilters | None = None,
        sort: VideoSort | None = None,
        offset: int = 0,
        limit: int = 30,
    ) -> Document:
        """``limit`` videos from the place ``offset`` on. Without ``sort`` a playlist is in its
        own order, and everything else has the newest first."""
        filters = filters or VideoFilters()
        query = self._find(filters.query)
        with self._reading():
            where, values = self._where(filters)
            total = self.db.execute(f"SELECT count(*) FROM videos WHERE {where}", values).fetchone()
            rows = self.db.execute(
                f"SELECT id FROM videos WHERE {where} ORDER BY {self._order(filters, sort)} "
                "LIMIT ? OFFSET ?",
                (*values, max(1, min(limit, MAX_PAGE)), max(0, offset)),
            ).fetchall()
            return {
                "total": total[0],
                "offset": max(0, offset),
                "videos": [self._line(str(row[0]), query) for row in rows],
            }

    def place(self, entity_id: str) -> Document | None:
        """What shows an entity: a video itself, the video of a comment with the place of the
        comment, the video of a file, a list as a filter. ``None``: the capture has nothing of
        it."""
        with self._reading():
            comment = self._comment_place(entity_id)
            if comment is not None:
                return {"kind": "video", "item": comment[0], "comment": comment[1]}
            for kind, find in (
                ("video", "SELECT id FROM videos WHERE id = ?"),
                ("video", "SELECT video FROM files WHERE id = ?"),
                ("list", "SELECT id FROM lists WHERE id = ?"),
            ):
                row = self.db.execute(find, (entity_id,)).fetchone()
                if row is not None:
                    return {"kind": kind, "item": str(row[0]), "comment": None}
            return None

    def item(
        self,
        entity_id: str,
        *,
        filters: VideoFilters | None = None,
        sort: VideoSort | None = None,
    ) -> Document | None:
        """A video with everything that its page has, and its place in the list that
        ``filters`` leave. ``None``: the capture does not have it."""
        filters = filters or VideoFilters()
        query = self._find(filters.query)
        with self._reading():
            if not self.db.execute("SELECT 1 FROM videos WHERE id = ?", (entity_id,)).fetchone():
                return None
            entity = self._entity(entity_id) or {}
            extra = entity.get("extra") or {}
            nodes = self._nodes(entity)
            if query is not None:
                wanted = query
                nodes = with_found(nodes, lambda text: places(text, wanted))
            return {
                **self._line(entity_id, query),
                "nodes": [node_data(node) for node in nodes],
                "cut": len(str(entity.get("content_html") or "")) > TEXT_CHARS,
                "away": away_of(entity),
                "likes": count_of(entity, "likes"),
                "listed_comments": count_of(entity, "comments"),
                "chapters": _chapters(extra.get("chapters")),
                "tags": _words(extra.get("tags")),
                "categories": _words(extra.get("categories")),
                "facts": _facts(extra),
                "files": self._files(entity_id),
                **self._neighbors(entity_id, filters, sort),
                "entity": {
                    name: value
                    for name, value in entity.items()
                    if name not in ("text", "content_html", HELD)
                },
            }

    def subtitles(self, entity_id: str) -> Document | None:
        """What is said and when, from a file with subtitles. ``None``: the capture has no such
        file, or not one that can be read."""
        with self._reading():
            entity = self._entity(entity_id)
            source = self._source(entity)
        if entity is None or source is None or not _has_words(entity):
            return None
        with source.open("rb") as file:
            cues, cut = read_cues(file.read(SUBTITLE_BYTES + 1))
        return {"cues": [vars(cue) for cue in cues], "cut": cut}

    def file(self, entity_id: str) -> tuple[Path, str, str] | None:
        """The file of a medium: its path, its type and its name."""
        with self._reading():
            entity = self._entity(entity_id)
            source = self._source(entity)
        if entity is None or source is None:
            return None
        return source, file_mime(entity["file"]), file_name(entity)

    # --- parts of the answers -------------------------------------------------------------

    def _source_list(self, chosen: str | None) -> str | None:
        """The list that was asked for, or the one that everything is in."""
        where, values = ("id = ?", [chosen]) if chosen is not None else ("depth = 0", [])
        rows = self.db.execute(f"SELECT id FROM lists WHERE {where} LIMIT 2", values).fetchall()
        return str(rows[0][0]) if len(rows) == 1 else None

    def _describe(self, entity_id: str) -> Document:
        entity = self._entity(entity_id) or {}
        listed = (entity.get("extra") or {}).get("items")
        return {
            "id": entity_id,
            "kind": entity.get("kind"),
            "title": _title(entity),
            "objects": object_of(entity),
            "url": web_address(entity.get("url")),
            "author": (entity.get("author") or {}).get("name"),
            "nodes": [node_data(node) for node in self._nodes(entity)],
            "away": away_of(entity),
            "followers": count_of(entity, "followers"),
            "views": count_of(entity, "views"),
            "listed": listed if isinstance(listed, int) and not isinstance(listed, bool) else None,
            "videos": self.db.execute(
                "SELECT videos FROM lists WHERE id = ?", (entity_id,)
            ).fetchone()[0],
        }

    def _sorts(self) -> list[VideoSort]:
        """An incremental capture has what did not change after everything else, so the order
        of a list is not known."""
        whole = len(self.chain.members) == 1 and self.chain.missing is None
        return [sort for sort in SORTS if sort != "listed" or whole]

    def _usual_sort(self, source: str | None) -> VideoSort:
        kind = (self._entity(source) or {}).get("kind") if source is not None else None
        return "listed" if kind == "playlist" and "listed" in self._sorts() else "newest"

    def _order(self, filters: VideoFilters, sort: VideoSort | None) -> str:
        if sort not in self._sorts():
            sort = self._usual_sort(self._source_list(filters.list))
        return SORTS[sort]

    def _where(self, filters: VideoFilters) -> tuple[str, list[Any]]:
        parts, values = ["1"], []
        conditions: list[tuple[str, Any]] = [
            ("id IN (SELECT video FROM inside WHERE list = ?)", filters.list),
            ("day >= ?", filters.since),
            ("day <= ?", filters.until),
        ]
        if filters.query is not None:
            number = self._queries.get(filters.query, -1)
            conditions.append(("id IN (SELECT item FROM found WHERE query = ?)", number))
        for condition, value in conditions:
            if value is not None:
                parts.append(condition)
                values.append(value)
        return " AND ".join(parts), values

    def _neighbors(self, entity_id: str, filters: VideoFilters, sort: VideoSort | None) -> Document:
        """The place in the list, and the videos before and after it there; nothing for a video
        that the filter leaves out."""
        where, values = self._where(filters)
        ranked = (
            f"WITH ranked AS (SELECT id, row_number() OVER (ORDER BY {self._order(filters, sort)}) "
            f"AS place FROM videos WHERE {where}) SELECT r.id, r.place FROM ranked r, "
            "(SELECT place FROM ranked WHERE id = ?) o WHERE r.place BETWEEN o.place - 1 "
            "AND o.place + 1 ORDER BY r.place"
        )
        rows = self.db.execute(ranked, (*values, entity_id)).fetchall()
        at = next((n for n, row in enumerate(rows) if row[0] == entity_id), None)
        if at is None:
            return {"place": None, "previous": None, "next": None}
        beside = [
            {"id": row[0], "title": _title(self._entity(row[0]) or {})} if row else None
            for row in (rows[at - 1] if at else None, rows[at + 1] if at + 1 < len(rows) else None)
        ]
        return {"place": rows[at][1] - 1, "previous": beside[0], "next": beside[1]}

    def _line(self, entity_id: str, query: Query | None) -> Document:
        """A video as a list shows it."""
        comments, listed = self.db.execute(
            "SELECT comments, list FROM videos WHERE id = ?", (entity_id,)
        ).fetchone()
        entity = self._entity(entity_id) or {}
        above = self.db.execute("SELECT id, label FROM lists WHERE id = ?", (listed,)).fetchone()
        return {
            "id": entity_id,
            "title": _title(entity),
            "title_runs": runs_of(_title(entity) or "", query),
            "objects": object_of(entity),
            "url": web_address(entity.get("url")),
            "created_at": date_text(entity.get("created_at")),
            "author": (entity.get("author") or {}).get("name"),
            "listed_in": {"id": above[0], "title": above[1]} if above else None,
            "duration": _seconds((entity.get("extra") or {}).get("duration")),
            "views": count_of(entity, "views"),
            "comments": comments,
            "summary": _found_part(entity, query) if query is not None else [],
            "picture": self._picture(entity_id),
            "state": self._state(entity_id),
        }

    def _nodes(self, entity: Document) -> list[Node]:
        html = entity.get("content_html")
        if not html:
            return [Node("text", block.runs) for block in from_text(str(entity.get("text") or ""))]
        own = str(entity.get("id"))

        def resolve(address: str) -> str | None:
            key = address_key(address)
            row = self.db.execute("SELECT id FROM addresses WHERE key = ?", (key,)).fetchone()
            return str(row[0]) if row is not None and row[0] != own else None

        return from_html(str(html)[:TEXT_CHARS], resolve, lambda _address, _kind: None)

    def _files(self, video: str) -> list[Document]:
        """The files of a video: itself, the subtitles by their language, the cover."""
        found = []
        for (entity_id,) in self.db.execute(
            "SELECT id FROM files WHERE video = ? ORDER BY rank, name", (video,)
        ).fetchall():
            entity = self._entity(entity_id) or {}
            file, role = entity.get("file") or {}, _role(entity)
            shape = (entity.get("extra") or {}).get("format")
            shape = shape if isinstance(shape, dict) else {}
            saved = self._source(entity) is not None
            plays = [kind for kind in ("video", "audio") if is_shown(entity, kind)]
            found.append(
                {
                    "id": entity_id,
                    "role": role,
                    "name": file_name(entity),
                    "lang": entity.get("lang"),
                    "size": file.get("size"),
                    "mime": mime_of(entity),
                    "state": "saved" if saved else "away" if away_of(entity) else "missing",
                    "away": away_of(entity),
                    "plays": plays[0] if role == "video" and saved and plays else None,
                    "words": saved and _has_words(entity),
                    "program": is_program(file_name(entity)),
                    "width": _pixels(shape.get("width")),
                    "height": _pixels(shape.get("height")),
                }
            )
        return found

    def _state(self, video: str) -> str:
        """Whether the capture has the video itself."""
        row = self.db.execute(
            "SELECT id FROM files WHERE video = ? AND rank = 0 ORDER BY name LIMIT 1", (video,)
        ).fetchone()
        entity = self._entity(row[0]) if row else None
        if entity is None:
            return "missing"
        if self._source(entity) is not None:
            return "saved"
        return "away" if away_of(entity) else "missing"

    def _picture(self, video: str) -> str | None:
        """The cover of a video."""
        for (entity_id,) in self.db.execute(
            "SELECT id FROM files WHERE video = ? AND rank = ? ORDER BY name",
            (video, ROLES.index("thumbnail")),
        ).fetchall():
            entity = self._entity(entity_id) or {}
            if is_shown(entity, "image") and self._source(entity) is not None:
                return str(entity_id)
        return None

    def _source(self, entity: Document | None) -> Path | None:
        if entity is None or entity.get("kind") != "media":
            return None
        root = self._root_of(entity)
        if root is None:
            return None
        return packaged_file(root, str((entity.get("file") or {}).get("path") or ""))


def address_key(address: Any) -> str | None:
    """What the addresses of one video have in common: its site writes them with and without
    ``www.``, and the query has the number of the video."""
    if web_address(address) is None:
        return None
    try:
        parts = urlsplit(address.strip())
        host = parts.hostname or ""
    except ValueError:
        return None
    query = f"?{parts.query}" if parts.query else ""
    return f"{host.removeprefix('www.')}{parts.path.rstrip('/')}{query}"


# --- fields of the entities -----------------------------------------------------------------


def _title(entity: Document) -> str | None:
    title = entity.get("title")
    return str(title) if title else None


def _role(entity: Document) -> Role:
    given = (entity.get("extra") or {}).get("role")
    known = next((role for role in ROLES if role == given), None)
    if known is not None:
        return known
    kind = type_of(entity)  # a capture of another program
    return "video" if kind in ("video", "audio") else "thumbnail" if kind == "image" else "other"


def _has_words(entity: Document) -> bool:
    return _role(entity) in ("subtitles", "captions") and (
        extension_of(file_name(entity)) in EXTENSIONS or mime_of(entity) in MIMES
    )


def _seconds(value: Any) -> float | None:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _pixels(value: Any) -> int | None:
    return value if isinstance(value, int) and 0 < value < 100_000 else None


def _words(value: Any) -> list[str]:
    return [one for one in value if isinstance(one, str)] if isinstance(value, list) else []


def _chapters(value: Any) -> list[Document]:
    found = []
    for one in value if isinstance(value, list) else []:
        start = _seconds(one.get("start")) if isinstance(one, dict) else None
        if start is not None:
            title = one.get("title")
            found.append({"start": start, "title": str(title) if title else None})
    return found


def _facts(extra: Document) -> dict[str, str]:
    found = {}
    for name in FACTS:
        value = extra.get(name)
        words = ", ".join(_words(value)) if isinstance(value, list) else ""
        if type(value) in (str, int, float):
            words = str(value)
        if words:
            found[name] = words
    return found


def _found_part(entity: Document, query: Query) -> list[Document]:
    """The part of a description that a search found."""
    text = " ".join(str(entity.get("text") or "").split())
    found = next(places(text, query), None)
    if found is None:
        return []
    start = text.rfind(" ", 0, max(0, found[0] - BEFORE_FOUND)) + 1
    return runs_of(("…" if start else "") + str(short_text(text[start:], SUMMARY)), query)


def _choice(entity_id: str, name: str, depth: int, videos: int) -> Document:
    return {"id": entity_id, "name": name, "depth": depth, "videos": videos}


__all__ = [
    "FACTS",
    "MAX_LISTS",
    "ROLES",
    "SORTS",
    "Role",
    "VideoFilters",
    "VideoSort",
    "Videos",
    "address_key",
    "is_videos",
]
