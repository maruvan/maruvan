"""What the viewer of posts (:mod:`.posts`) and that of videos (:mod:`.videos`) share: the
entities of a capture by their id, trees of them, and the comments as one of these trees.

Parents may be wrong: a capture can be made by somebody else (FR-IMP-06). What has a parent that
is not there, or is inside it, is shown at the top.
"""

from __future__ import annotations

import json
from typing import Any

from .chain import HELD
from .document import Node
from .files import node_data
from .opened import Document, SearchedCapture, date_text, moment_of, object_of, web_address
from .query import Query, places
from .richtext import Block, Run, with_found

TOP = ""
"""The parent of what is inside nothing."""
MAX_PAGE = 100
NO_DATE = -1e18
TREE = (
    "id TEXT PRIMARY KEY, kind TEXT, parent TEXT, sort REAL, name TEXT, seq INTEGER, "
    "pos INTEGER, depth INTEGER"
)
"""The columns of a tree: rows of one ``kind`` are ordered by ``sort``, ``name`` and ``seq``
inside their parent, and ``pos`` is the place in the whole tree."""


class CommentedCapture(SearchedCapture):
    """A viewer of something that people comment on. The ``kind`` of a comment is the id of what
    it is about."""

    def _load(self) -> None:
        super()._load()
        self.db.execute(
            "CREATE TABLE entities (seq INTEGER PRIMARY KEY, id TEXT UNIQUE, kind TEXT, data TEXT)"
        )
        self.db.execute(f"CREATE TABLE comments ({TREE})")

    def _nodes(self, entity: Document) -> list[Node]:
        """The text of an entity as a document."""
        raise NotImplementedError

    # --- trees ----------------------------------------------------------------------------

    def _insert(
        self, table: str, node: tuple[str, str, Any], order: tuple[float, str, int], *more: Any
    ) -> None:
        """A row of a tree: its id, its kind and its parent, and what puts it in order."""
        values = (*node[:2], str(node[2] or TOP), *order, None, None, *more)
        self.db.execute(
            f"INSERT OR IGNORE INTO {table} VALUES ({', '.join('?' * len(values))})", values
        )

    def _add_comment(self, seq: int, entity: Document) -> None:
        pinned = bool((entity.get("extra") or {}).get("pinned"))
        self._insert(
            "comments",
            (str(entity.get("id")), str(entity.get("parent_id")), entity.get("reply_to_id")),
            (10 * NO_DATE if pinned else time_of(entity), "", seq),
        )

    def _walk(self, table: str) -> None:
        """Give every row of a tree its place and its depth."""
        db = self.db
        db.execute(
            f"UPDATE {table} SET parent = '' WHERE parent != '' AND NOT EXISTS (SELECT 1 "
            f"FROM {table} up WHERE up.id = {table}.parent AND up.kind = {table}.kind)"
        )
        db.execute(f"CREATE INDEX {table}_parent ON {table} (parent)")
        db.execute("CREATE TABLE walked (pos INTEGER PRIMARY KEY, id TEXT UNIQUE, depth INTEGER)")
        # the deepest first: what is inside a row comes right after it
        walk = (
            "INSERT INTO walked (id, depth) WITH RECURSIVE tree (id, depth, kind, sort, name, seq) "
            f"AS (SELECT id, 0, kind, sort, name, seq FROM {table} WHERE parent = '' UNION ALL "
            f"SELECT t.id, tree.depth + 1, t.kind, t.sort, t.name, t.seq FROM {table} t "
            "JOIN tree ON t.parent = tree.id ORDER BY 2 DESC, 3, 4, 5, 6) "
            "SELECT id, depth FROM tree"
        )
        db.execute(walk)
        lost = db.execute(f"UPDATE {table} SET parent = '' WHERE id NOT IN (SELECT id FROM walked)")
        if lost.rowcount:  # inside each other: nothing leads to them from the top
            db.execute("DELETE FROM walked")
            db.execute(walk)
        db.execute(
            f"UPDATE {table} SET (pos, depth) = "
            f"(SELECT pos, depth FROM walked WHERE walked.id = {table}.id)"
        )
        db.execute("DROP TABLE walked")
        db.execute(f"CREATE INDEX {table}_pos ON {table} (kind, pos)")

    # --- what the pages ask for -----------------------------------------------------------

    def comments(self, owner: str, *, offset: int = 0, limit: int = 50) -> Document:
        """The comments on something from the place ``offset`` on, each right after the one it
        answers, and what its author put at the top first."""
        with self._reading():
            total = self.db.execute(
                "SELECT count(*) FROM comments WHERE kind = ?", (owner,)
            ).fetchone()[0]
            rows = self.db.execute(
                "SELECT id, depth, parent FROM comments WHERE kind = ? "
                "ORDER BY pos LIMIT ? OFFSET ?",
                (owner, max(1, min(limit, MAX_PAGE)), max(0, offset)),
            ).fetchall()
            comments = []
            for entity_id, depth, parent in rows:
                entity = self._entity(entity_id) or {}
                above = self._entity(parent) if parent else None
                extra = entity.get("extra") or {}
                comments.append(
                    {
                        "id": entity_id,
                        "objects": object_of(entity),
                        "author": (entity.get("author") or {}).get("name"),
                        "by_owner": bool(extra.get("by_uploader")),
                        "pinned": bool(extra.get("pinned")),
                        "likes": count_of(entity, "likes"),
                        "url": web_address(entity.get("url")),
                        "created_at": date_text(entity.get("created_at")),
                        "depth": depth,
                        "answers": (above.get("author") or {}).get("name") if above else None,
                        "nodes": [node_data(node) for node in self._nodes(entity)],
                        "away": away_of(entity),
                    }
                )
            return {"total": total, "offset": max(0, offset), "comments": comments}

    def _comment_place(self, entity_id: str) -> tuple[str, int] | None:
        """What a comment is about, and its place among the comments there."""
        row = self.db.execute(
            "SELECT kind, (SELECT count(*) FROM comments b WHERE b.kind = c.kind "
            "AND b.pos < c.pos) FROM comments c WHERE id = ?",
            (entity_id,),
        ).fetchone()
        return (str(row[0]), int(row[1])) if row else None

    def _entity(self, entity_id: str) -> Document | None:
        row = self.db.execute("SELECT data FROM entities WHERE id = ?", (entity_id,)).fetchone()
        return json.loads(row[0]) if row else None


def time_of(entity: Document) -> float:
    moment = moment_of(entity.get("created_at"))
    return moment.timestamp() if moment else NO_DATE


def count_of(entity: Document, name: str) -> int | None:
    """One of the numbers that the source showed."""
    value = (entity.get("metrics") or {}).get(name)
    return value if type(value) is int and value >= 0 else None


def runs_of(text: str, query: Query | None) -> list[Document]:
    """A line of words, with those that a search found marked."""
    blocks = [Block("text", [Run(text)] if text else [])]
    if query is not None:
        wanted = query
        blocks = with_found(blocks, lambda one: places(one, wanted))
    return [
        {"text": run.text, "marks": list(run.marks), "href": None, "item": None}
        for block in blocks
        for run in block.runs
    ]


def away_of(entity: Document) -> str | None:
    """The capture that has the text of an entity, when that one is not here."""
    held = entity.get(HELD)
    return str(held["capture_id"]) if held is not None and held["folder"] is None else None


__all__ = [
    "MAX_PAGE",
    "NO_DATE",
    "TOP",
    "TREE",
    "CommentedCapture",
    "away_of",
    "count_of",
    "runs_of",
    "time_of",
]
