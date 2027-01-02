"""The posts and pages of a site as its readers know them (FR-VIEW-40, FR-VIEW-41, ADR-0043).

:class:`Posts` reads the entities of a capture once into a temporary SQLite file
(:mod:`.opened`) and answers from it: the posts by category, tag, author, day and words, the
pages in their order, one of them with its text as nodes of a document (:mod:`.document`), and
its comments. The media library of the site is :class:`maruvan_core.files.Files`.

Parents may be wrong: a capture can be made by somebody else (FR-IMP-06). A page, a category
or a comment whose parent is not there, or is inside it, is shown at the top.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, unquote, urlsplit

from .chain import HELD
from .commented import MAX_PAGE, TOP, TREE, CommentedCapture, away_of, runs_of, time_of
from .document import MediumKind, Node, from_html, with_found
from .export import MANIFEST, has_web
from .files import file_name, folded, is_shown, natural, node_data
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
from .richtext import Run, from_text
from .richtext import from_html as blocks_from_html
from .view import file_mime, packaged_file
from .wacz import saved_page

PostKind = Literal["post", "page"]
TermKind = Literal["category", "tag", "author"]
TERMS: tuple[TermKind, ...] = ("category", "tag", "author")
"""What posts are filed under."""
TAXONOMIES: dict[str, TermKind] = {"category": "category", "post_tag": "tag"}
"""The taxonomies of WordPress that a reader knows."""
FILED: dict[str, str] = {"categories": "category", "tags": "post_tag"}
"""The fields of a post that number its terms."""

MAX_TERMS = 500
SUMMARY = 300
"""Characters of a post in a list."""
BEFORE_FOUND = 80
"""How many of them come before the first word that a search found."""
MAX_THUMBNAIL = 10_000_000
"""Bytes of a picture that a list shows; a bigger one is shown with its post."""
HTML_CHARS = 1_000_000
"""How much of a post is shown."""
_COMMENT = re.compile(r"comment-\d+")
_NUMBERED = ("p", "page_id", "attachment_id")
"""Parts of a query that name a page of WordPress; the others only say where a reader is from."""


@dataclass(frozen=True)
class PostFilters:
    """What part of the posts is wanted (FR-VIEW-40)."""

    query: str | None = None
    """Words as ``maruvan search`` takes them."""
    category: str | None = None
    """The id of a category; what is in the categories inside it counts too."""
    tag: str | None = None
    author: str | None = None
    since: str | None = None
    """The first day, ``2026-03-01``, on the clock of this computer."""
    until: str | None = None

    def __post_init__(self) -> None:
        for day in (self.since, self.until):
            check_day(day)


def is_posts(capture: Path) -> bool:
    """True for a capture of the posts and pages of a site through its CMS (FR-VIEW-06)."""
    kinds = kinds_of(capture)
    if kinds.get("post"):
        return True
    # a site can have only pages, and a web copy or a wiki has pages too
    manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
    strategy = str((manifest.get("strategy") or {}).get("id"))
    return bool(kinds.get("page")) and strategy.startswith("cms.")


class Posts(CommentedCapture):
    """The posts and pages of one capture. Safe to use from several threads."""

    # --- reading the capture --------------------------------------------------------------

    def _load(self) -> None:
        super()._load()
        db = self.db
        # what an address in a text names
        db.execute("CREATE TABLE addresses (key TEXT PRIMARY KEY, id TEXT) WITHOUT ROWID")
        db.execute(f"CREATE TABLE posts ({TREE}, day TEXT, comments INTEGER DEFAULT 0)")
        db.execute(
            f"CREATE TABLE terms ({TREE}, label TEXT, fold TEXT, native TEXT, detail TEXT, "
            "posts INTEGER DEFAULT 0)"
        )
        db.execute("CREATE TABLE refs (post TEXT, native TEXT)")
        db.executemany(
            "INSERT OR IGNORE INTO entities (seq, id, kind, data) VALUES (?, ?, ?, ?)",
            self._rows(),
        )
        # a comment on something else, such as a picture, has no place here
        db.execute("DELETE FROM comments WHERE kind NOT IN (SELECT id FROM posts)")
        for table in ("posts", "terms", "comments"):
            self._walk(table)
        db.execute(
            "UPDATE posts SET comments = (SELECT count(*) FROM comments c WHERE c.kind = posts.id)"
        )
        self._file()

    def _rows(self) -> Iterator[tuple[Any, ...]]:
        for seq, entity in enumerate(self._entities()):
            kind, entity_id = str(entity.get("kind")), str(entity.get("id"))
            if kind in ("post", "page"):
                self._add_post(seq, kind, entity)
            elif kind == "taxonomy":
                self._add_term(seq, entity)
            elif kind == "comment":
                self._add_comment(seq, entity)
            self._add_addresses(entity)
            data = json.dumps(entity, ensure_ascii=False, separators=(",", ":"))
            yield seq, entity_id, kind, data

    def _add_post(self, seq: int, kind: str, entity: Document) -> None:
        entity_id, extra = str(entity.get("id")), entity.get("extra") or {}
        moment = moment_of(entity.get("created_at"))
        day = moment.strftime("%Y-%m-%d") if moment else None
        if kind == "post":
            order = (time_of(entity), "", seq)
        else:  # pages stand where their author put them
            place = extra.get("menu_order")
            order = (
                float(place) if type(place) is int else 0.0,
                natural(str(entity.get("title") or "")),
                seq,
            )
        parent = entity.get("parent_id") if kind == "page" else None
        self._insert("posts", (entity_id, kind, parent), order, day, 0)
        natives = []
        for field, taxonomy in FILED.items():
            numbers = extra.get(field)
            natives += [f"{taxonomy}:{n}" for n in (numbers if isinstance(numbers, list) else [])]
        author = _author(entity)
        if author is not None:
            natives.append(author["id"])
            native, name = author["id"], author["name"]
            detail = (entity.get("author") or {}).get("native_id")
            self._insert(
                "terms",
                (native, "author", None),
                (0.0, natural(name), seq),
                *(name, folded(name), native, detail, 0),
            )
        self.db.executemany("INSERT INTO refs VALUES (?, ?)", ((entity_id, n) for n in natives))

    def _add_term(self, seq: int, entity: Document) -> None:
        native, extra = str(entity.get("native_id")), entity.get("extra") or {}
        kind = TAXONOMIES.get(str(extra.get("taxonomy") or native.partition(":")[0]))
        if kind is None:
            return
        name = str(entity.get("title") or extra.get("slug") or native)
        self._insert(
            "terms",
            (str(entity.get("id")), kind, entity.get("parent_id")),
            (0.0, natural(name), seq),
            *(name, folded(name), native, extra.get("slug"), 0),
        )

    def _add_addresses(self, entity: Document) -> None:
        if entity.get("kind") not in ("post", "page", "media", "comment"):
            return
        extra, file = entity.get("extra") or {}, entity.get("file") or {}
        guid = extra.get("guid")
        found = [entity.get("url"), extra.get("page_url")]
        found.append(guid.get("rendered") if isinstance(guid, dict) else guid)
        keys = {page_key(address) for address in found} | {file.get("path")}
        self.db.executemany(
            "INSERT OR IGNORE INTO addresses VALUES (?, ?)",
            ((str(key), str(entity.get("id"))) for key in keys if key),
        )

    def _file(self) -> None:
        """Put the posts under their terms, and under those that the terms are in."""
        db = self.db
        db.execute("CREATE INDEX refs_post ON refs (post)")
        db.execute("CREATE INDEX terms_native ON terms (native)")
        db.execute(
            "CREATE TABLE filed (term TEXT, post TEXT, PRIMARY KEY (term, post)) WITHOUT ROWID"
        )
        db.execute(
            "INSERT INTO filed WITH RECURSIVE up (term, post) AS ("
            "SELECT t.id, r.post FROM refs r JOIN terms t ON t.native = r.native UNION "
            "SELECT t.parent, up.post FROM up JOIN terms t ON t.id = up.term WHERE t.parent != '') "
            "SELECT term, post FROM up"
        )
        db.execute(
            "UPDATE terms SET posts = (SELECT count(*) FROM filed f JOIN posts p ON p.id = f.post "
            "WHERE f.term = terms.id AND p.kind = 'post')"
        )
        # two tags can have one name
        db.execute(
            "UPDATE terms SET label = label || ' (' || detail || ')', "
            "fold = fold || ' (' || lower(detail) || ')' WHERE detail IS NOT NULL "
            "AND (kind, label) IN "
            "(SELECT kind, label FROM terms GROUP BY kind, label HAVING count(*) > 1)"
        )

    # --- what the pages ask for -----------------------------------------------------------

    def about(self) -> Document:
        """How much there is, and what there is to filter by."""
        with self._reading():
            counts = dict(self.db.execute("SELECT kind, count(*) FROM posts GROUP BY kind"))
            media, comments = (
                self.db.execute(f"SELECT count(*) FROM {what}").fetchone()[0]
                for what in ("entities WHERE kind = 'media'", "comments")
            )
            first, last = self.db.execute(
                "SELECT min(day), max(day) FROM posts WHERE kind = 'post'"
            ).fetchone()
            terms = dict(
                self.db.execute("SELECT kind, count(*) FROM terms WHERE posts > 0 GROUP BY kind")
            )
            return {
                "posts": counts.get("post", 0),
                "pages": counts.get("page", 0),
                "media": media,
                "comments": comments,
                "first_day": first,
                "last_day": last,
                "terms": {kind: terms.get(kind, 0) for kind in TERMS},
            }

    def terms(
        self,
        kind: TermKind,
        *,
        query: str | None = None,
        chosen: str | None = None,
        limit: int = 200,
    ) -> Document:
        """What posts can be filtered by. All of a kind that has no more than ``limit``, in
        their tree; else, or with ``query``, those with most posts. ``chosen`` is one of them that
        is wanted in any case."""
        words = folded(query or "").split()
        limit = max(1, min(limit, MAX_TERMS))
        with self._reading():
            where = " AND ".join(["kind = ?", "posts > 0", *["instr(fold, ?)"] * len(words)])
            total = self.db.execute(
                f"SELECT count(*) FROM terms WHERE {where}", (kind, *words)
            ).fetchone()[0]
            # the whole name comes first: "a" is in too many others
            order = "pos" if total <= limit and not words else "fold = ? DESC, posts DESC, pos"
            rows = self.db.execute(
                f"SELECT id, label, depth, posts FROM terms WHERE {where} ORDER BY {order} LIMIT ?",
                (kind, *words, *([" ".join(words)] if "?" in order else []), limit),
            ).fetchall()
            one = self.db.execute(
                "SELECT id, label, depth, posts FROM terms WHERE kind = ? AND id = ?",
                (kind, chosen),
            ).fetchone()
            return {
                "total": total,
                "terms": [_term(*row) for row in rows],
                "chosen": _term(*one) if one else None,
            }

    def page(
        self,
        kind: PostKind = "post",
        *,
        filters: PostFilters | None = None,
        oldest: bool = False,
        offset: int = 0,
        limit: int = 30,
    ) -> Document:
        """``limit`` posts from the place ``offset`` on, the newest first; pages in the order
        of the site."""
        filters = filters or PostFilters()
        query = self._find(filters.query)
        with self._reading():
            where, values = self._where(kind, filters)
            total = self.db.execute(f"SELECT count(*) FROM posts WHERE {where}", values).fetchone()
            rows = self.db.execute(
                f"SELECT id FROM posts WHERE {where} "
                f"ORDER BY pos {'DESC' if _descending(kind, oldest) else 'ASC'} LIMIT ? OFFSET ?",
                (*values, max(1, min(limit, MAX_PAGE)), max(0, offset)),
            ).fetchall()
            return {
                "total": total[0],
                "offset": max(0, offset),
                "posts": [self._line(str(row[0]), query) for row in rows],
            }

    def place(self, entity_id: str) -> Document | None:
        """What shows an entity: a post or a page itself, the post of a comment with the place
        of the comment, a medium in the library. ``None``: the capture has nothing of it."""
        with self._reading():
            row = self.db.execute("SELECT kind FROM posts WHERE id = ?", (entity_id,)).fetchone()
            if row is not None:
                return {"kind": row[0], "item": entity_id, "comment": None}
            found = self._comment_place(entity_id)
            if found is not None:
                post, place = found
                row = self.db.execute("SELECT kind FROM posts WHERE id = ?", (post,)).fetchone()
                return {"kind": row[0], "item": post, "comment": place}
            entity = self._entity(entity_id)
            if entity is None or entity.get("kind") != "media":
                return None
            return {"kind": "media", "item": entity_id, "comment": None}

    def item(
        self, entity_id: str, *, filters: PostFilters | None = None, oldest: bool = False
    ) -> Document | None:
        """A post or a page with its text (FR-VIEW-41), and its place in the list that
        ``filters`` leave. ``None``: the capture does not have it."""
        filters = filters or PostFilters()
        query = self._find(filters.query)
        with self._reading():
            row = self.db.execute(
                "SELECT kind, parent, pos FROM posts WHERE id = ?", (entity_id,)
            ).fetchone()
            if row is None:
                return None
            kind, parent, position = row
            entity = self._entity(entity_id) or {}
            html = str(entity.get("content_html") or "")
            nodes = self._nodes(entity)
            if query is not None:
                wanted = query
                nodes = with_found(nodes, lambda text: places(text, wanted))
            picture = self._featured(entity)
            if picture is not None and _shows(nodes, picture):
                picture = None  # themes show it above the text, and some authors put it there too
            nodes += self._attached(entity, nodes)
            return {
                **self._line(entity_id, query),
                "picture": picture,
                "edited_at": date_text(entity.get("edited_at")),
                "nodes": [node_data(node) for node in nodes],
                "cut": len(html) > HTML_CHARS,
                "away": away_of(entity),
                "web": self._web_copy(entity),
                "path": self._path(parent),
                "inside": [
                    {"id": row[0], "title": self._title(row[0])}
                    for row in self.db.execute(
                        "SELECT id FROM posts WHERE parent = ? ORDER BY pos LIMIT ?",
                        (entity_id, MAX_PAGE),
                    ).fetchall()
                ],
                **self._neighbors(kind, position, filters, oldest),
                "entity": {
                    name: value
                    for name, value in entity.items()
                    if name not in ("text", "content_html", HELD)
                },
            }

    def file(self, entity_id: str) -> tuple[Path, str, str] | None:
        """The file of a medium: its path, its type and its name."""
        with self._reading():
            entity = self._entity(entity_id)
        source = self._source(entity)
        if entity is None or source is None:
            return None
        return source, file_mime(entity["file"]), file_name(entity)

    # --- parts of the answers -------------------------------------------------------------

    def _where(self, kind: str, filters: PostFilters) -> tuple[str, list[Any]]:
        parts, values = ["kind = ?"], [kind]
        conditions: list[tuple[str, Any]] = [
            ("id IN (SELECT post FROM filed WHERE term = ?)", term)
            for term in (filters.category, filters.tag, filters.author)
        ]
        conditions += [("day >= ?", filters.since), ("day <= ?", filters.until)]
        if filters.query is not None:
            number = self._queries.get(filters.query, -1)
            conditions.append(("id IN (SELECT item FROM found WHERE query = ?)", number))
        for condition, value in conditions:
            if value is not None:
                parts.append(condition)
                values.append(value)
        return " AND ".join(parts), values

    def _neighbors(self, kind: str, position: int, filters: PostFilters, oldest: bool) -> Document:
        """The place in the list, and the posts before and after it there."""
        where, values = self._where(kind, filters)
        down = _descending(kind, oldest)
        above, below = ("pos > ?", "pos < ?") if down else ("pos < ?", "pos > ?")
        found: Document = {
            "place": self.db.execute(
                f"SELECT count(*) FROM posts WHERE {where} AND {above}", (*values, position)
            ).fetchone()[0]
        }
        for name, side, way in (
            ("previous", above, "ASC" if down else "DESC"),
            ("next", below, "DESC" if down else "ASC"),
        ):
            row = self.db.execute(
                f"SELECT id FROM posts WHERE {where} AND {side} ORDER BY pos {way} LIMIT 1",
                (*values, position),
            ).fetchone()
            found[name] = {"id": row[0], "title": self._title(row[0])} if row else None
        return found

    def _line(self, entity_id: str, query: Query | None) -> Document:
        """A post as a list shows it."""
        kind, parent, depth, comments = self.db.execute(
            "SELECT kind, parent, depth, comments FROM posts WHERE id = ?", (entity_id,)
        ).fetchone()
        entity = self._entity(entity_id) or {}
        extra = entity.get("extra") or {}
        title = entity.get("title")
        terms: dict[str, list[Document]] = {name: [] for name in TERMS}
        for term, name, label in self.db.execute(
            "SELECT t.id, t.kind, t.label FROM refs r JOIN terms t ON t.native = r.native "
            "WHERE r.post = ? ORDER BY t.pos",
            (entity_id,),
        ):
            terms[name].append({"id": term, "name": label})
        picture = self._featured(entity)
        if picture is not None:
            size = ((self._entity(picture) or {}).get("file") or {}).get("size")
            picture = picture if not isinstance(size, int) or size <= MAX_THUMBNAIL else None
        return {
            "id": entity_id,
            "kind": kind,
            "title": title,
            "objects": object_of(entity),
            "title_runs": runs_of(str(title or ""), query),
            "url": web_address(entity.get("url")),
            "created_at": date_text(entity.get("created_at")),
            "author": next(iter(terms["author"]), None),
            "categories": terms["category"],
            "tags": terms["tag"],
            "summary": _summary(entity, query),
            "picture": picture,
            "comments": comments,
            "protected": bool(extra.get("protected")),
            "depth": depth,
            "path": self._path(parent) if query is not None else [],
        }

    def _nodes(self, entity: Document) -> list[Node]:
        html = entity.get("content_html")
        if not html:
            return [Node("text", block.runs) for block in from_text(str(entity.get("text") or ""))]
        own = str(entity.get("id"))

        def resolve(address: str) -> str | None:
            found = self._named(address)
            return None if found == own else found

        return from_html(str(html)[:HTML_CHARS], resolve, self._medium)

    def _named(self, address: str) -> str | None:
        """The entity that a link opens: a post of the same site, a comment, a saved file."""
        key = page_key(address)
        if key is None:
            try:
                parts = urlsplit(address)
            except ValueError:
                return None
            if parts.scheme or parts.netloc:
                return None
            key = unquote(parts.path)
        for one in (key, key.partition("#")[0]):
            row = self.db.execute("SELECT id FROM addresses WHERE key = ?", (one,)).fetchone()
            if row is not None:
                return str(row[0])
        return None

    def _medium(self, address: str, kind: MediumKind) -> str | None:
        found = self._named(address)
        return found if found is not None and self._can_show(found, kind) else None

    def _can_show(self, entity_id: str, kind: MediumKind) -> bool:
        entity = self._entity(entity_id)
        return entity is not None and is_shown(entity, kind) and self._source(entity) is not None

    def _source(self, entity: Document | None) -> Path | None:
        if entity is None or entity.get("kind") != "media":
            return None
        root = self._root_of(entity)
        if root is None:
            return None
        return packaged_file(root, str((entity.get("file") or {}).get("path") or ""))

    def _featured(self, entity: Document) -> str | None:
        """The picture that stands for a post."""
        for one in entity.get("attachments") or []:
            medium = str(one.get("entity_id"))
            if one.get("role") == "featured_media" and self._can_show(medium, "image"):
                return medium
        return None

    def _attached(self, entity: Document, nodes: list[Node]) -> list[Node]:
        """The files that go with a post and are not in its text, such as the episode of a
        podcast: a player or a picture, and a link to what a browser cannot show."""
        found = []
        for one in entity.get("attachments") or []:
            medium = str(one.get("entity_id"))
            file = self._entity(medium)
            if one.get("role") == "featured_media" or self._source(file) is None:
                continue
            if file is None or _shows(nodes, medium):
                continue
            kinds: tuple[MediumKind, ...] = ("audio", "video", "image")
            shown = next((kind for kind in kinds if is_shown(file, kind)), None)
            if shown is not None:
                found.append(Node(shown, item=medium))
            else:
                found.append(Node("text", [Run(file_name(file), item=medium)]))
        return found

    def _web_copy(self, entity: Document) -> Document | None:
        """Where the page of a post is saved as it looked (FR-VIEW-42): in this capture, or in
        the earlier one that has the post of an incremental capture. The strategy names its address
        when it is not that of the post."""
        named = (entity.get("extra") or {}).get("web_copy")
        addresses = [one for one in (named, entity.get("url")) if web_address(one) is not None]
        held = entity.get(HELD) or {}
        places = [(str(self.manifest.get("capture_id")), self.root)]
        if held.get("folder") is not None:
            places.append((str(held["capture_id"]), Path(held["folder"])))
        for capture_id, folder in places:
            if not has_web(folder):
                continue
            for address in addresses:
                saved = saved_page(folder / "data" / "web", str(address))
                if saved is not None:
                    return {"capture": capture_id, "url": saved}
        return None

    def _path(self, parent: str) -> list[Document]:
        """The pages that lead to one, from the top."""
        path: list[Document] = []
        while parent != TOP and len(path) < MAX_PAGE:
            path.append({"id": parent, "title": self._title(parent)})
            parent = self.db.execute("SELECT parent FROM posts WHERE id = ?", (parent,)).fetchone()[
                0
            ]
        return path[::-1]

    def _title(self, entity_id: str) -> str | None:
        return (self._entity(entity_id) or {}).get("title")


def page_key(address: Any) -> str | None:
    """What the addresses of one page have in common, whatever the scheme, the ``www.`` and the
    marks of a campaign in the query are. A link to a comment keeps the comment."""
    if not isinstance(address, str):
        return None
    try:
        parts = urlsplit(address.strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host:
        return None
    named = [f"{key}={value}" for key, value in parse_qsl(parts.query) if key in _NUMBERED]
    return (
        host.removeprefix("www.")
        + (f":{port}" if port not in (None, 80, 443) else "")
        + unquote(parts.path).rstrip("/")
        + (f"?{'&'.join(sorted(named))}" if named else "")
        + (f"#{parts.fragment}" if _COMMENT.fullmatch(parts.fragment) else "")
    )


# --- fields of the entities -----------------------------------------------------------------


def _descending(kind: str, oldest: bool) -> bool:
    return kind == "post" and not oldest


def _author(entity: Document) -> Document | None:
    """Who wrote a post. A site that does not name its users to everyone gives only numbers."""
    author = entity.get("author") or {}
    native, name = author.get("native_id"), author.get("name")
    if not native and not name:
        return None
    return {
        "id": str(author.get("entity_id") or f"author:{native or name}"),
        "name": str(name or f"#{native}"),
    }


def _term(term: str, name: str, depth: int, posts: int) -> Document:
    return {"id": term, "name": name, "depth": depth, "posts": posts}


def _summary(entity: Document, query: Query | None) -> list[Document]:
    """The beginning of a post, or the part of it that a search found."""
    text = " ".join(str(entity.get("text") or "").split())
    found = next(places(text, query), None) if query is not None else None
    if found is not None and found[1] > SUMMARY:
        start = text.rfind(" ", 0, max(0, found[0] - BEFORE_FOUND)) + 1
        return runs_of("…" + str(short_text(text[start:], SUMMARY)), query)
    excerpt = (entity.get("extra") or {}).get("excerpt")
    html = excerpt.get("rendered") if isinstance(excerpt, dict) else excerpt
    if found is None and html:
        text = " ".join(block.text for block in blocks_from_html(str(html))) or text
    return runs_of(short_text(text, SUMMARY) or "", query)


def _shows(nodes: list[Node], medium: str) -> bool:
    return any(node.item == medium or _shows(node.children, medium) for node in nodes)


__all__ = [
    "MAX_TERMS",
    "TERMS",
    "PostFilters",
    "PostKind",
    "Posts",
    "TermKind",
    "is_posts",
    "page_key",
]
