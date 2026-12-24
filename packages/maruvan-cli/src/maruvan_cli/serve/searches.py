"""The search over the whole storage (FR-SRCH-02, FR-SRCH-04, FR-SRCH-05, ADR-0045).

A thread keeps the index up to date while the interface is open (FR-SRCH-06), so a search never
waits for a capture to be read: it answers from the index as it is and says how many captures
are still missing. The event ``search.updated`` tells when they are in. Then the thread reads the
saved documents, whose text takes much longer (ADR-0046); a new capture comes before the rest of
them.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace
from typing import Any

from maruvan_core.catalog import Catalog, find_listed, sync_project
from maruvan_core.doctext import TextReader
from maruvan_core.errors import MaruvanError
from maruvan_core.location import StorageWatch
from maruvan_core.opened import date_text, web_address
from maruvan_core.query import Query, excerpt
from maruvan_core.search import (
    TITLE_CHARS,
    Filters,
    SearchIndexChanged,
    find,
    read_documents,
    update,
)
from maruvan_core.storage import Storage

from .events import Hub
from .failures import ApiError, NotFound
from .models import SearchPage, SearchQuery

log = logging.getLogger(__name__)

AGAIN = 5.0
"""Seconds before the next try when another process was writing the index."""
LATER = 60.0
"""Seconds before the next try to read documents that could not be read now."""
TELL_EVERY = 1.0
"""Seconds between two events about documents: a small one is read in a moment."""


class Searches:
    def __init__(self, storage: Storage, catalog: Catalog, watch: StorageWatch, hub: Hub) -> None:
        self.storage = storage
        self.catalog = catalog
        self.watch = watch
        self.hub = hub
        self._wake = threading.Event()
        self._stopped = threading.Event()
        self._reader: TextReader | None = None
        self._told = 0.0
        self._unread = 0
        self._thread = threading.Thread(target=self._work, name="maruvan-search", daemon=True)

    # --- the index ------------------------------------------------------------------------

    def start(self) -> None:
        self.hub.on_change = self.look
        self.look()
        self._thread.start()

    def look(self) -> None:
        """Bring the index up to date: a capture was added, or something is missing in it."""
        self._wake.set()

    def close(self) -> None:
        self._stopped.set()
        self._wake.set()
        reader = self._reader
        if reader is not None:
            reader.stop()
        if self._thread.is_alive():
            self._thread.join(timeout=10)

    def _work(self) -> None:
        pause: float | None = None
        while True:
            self._wake.wait(pause)
            self._wake.clear()
            if self._stopped.is_set():
                return
            pause = None
            try:
                if self.watch.problem() is not None:
                    continue
                if self._update():
                    pause = AGAIN
                elif self._read():
                    pause = LATER
            except Exception as exc:  # a search says what is wrong with the index
                known = isinstance(exc, MaruvanError | OSError)
                log.log(logging.WARNING if known else logging.ERROR, "the search index: %s", exc)

    def _update(self) -> bool:
        """Whether to try again soon."""
        stats = update(self.storage, progress=self._progress, stop=self._stopped.is_set)
        for error in stats.errors:
            log.warning("not indexed: %s: %s", error["capture"], error["error"])
        self._unread = stats.unread
        if stats.added or stats.removed:
            self._tell(ready=True)
        return stats.busy

    def _read(self) -> bool:
        """Read the documents that the index knows by name only. Whether some are left."""
        if not self._unread:
            return False
        with TextReader() as self._reader:
            if self._stopped.is_set():  # close() came before there was a reader to stop
                return False
            self._unread = read_documents(
                self.storage,
                progress=self._reading,
                stop=lambda: self._wake.is_set() or self.watch.problem() is not None,
                reader=self._reader,
            )
        self._tell(ready=True)
        return self._unread > 0

    def _progress(self, event: dict[str, Any]) -> None:
        self._tell(pending=event["total"] - event["done"])

    def _reading(self, event: dict[str, Any]) -> None:
        self._unread = event["total"] - event["done"]
        if time.monotonic() - self._told > TELL_EVERY:
            self._told = time.monotonic()
            self._tell()

    def _tell(self, *, pending: int = 0, ready: bool = False) -> None:
        self.hub.emit(
            "search.updated",
            {"pending": pending, "unread_documents": self._unread, "ready": ready},
        )

    # --- the answers of the API -----------------------------------------------------------

    def page(self, query: SearchQuery) -> SearchPage:
        filters = Filters(**query.model_dump(include=set(Filters.__dataclass_fields__)))
        if query.project:
            row = find_listed(self.catalog, query.project)
            if row is None:
                raise NotFound(f"no project {query.project!r}")
            filters = replace(filters, collection=row["collection"], project=row["name"])
        try:
            found = find(
                self.storage,
                query.q,
                filters,
                sort=query.sort,
                limit=query.limit,
                cursor=query.cursor,
                facets=query.cursor is None,
                sync=False,
            )
        except SearchIndexChanged as exc:
            raise ApiError(409, "search_changed", str(exc)) from None
        if found.stats.pending:
            self.look()
        projects: dict[str, dict[str, Any] | None] = {}

        def project_of(name: str) -> dict[str, Any] | None:
            """The project ``collection/name`` as the catalog has it."""
            if name not in projects:
                projects[name] = self._project(*name.split("/", 1))
            return projects[name]

        facets = found.matches.facets
        if facets is not None:
            for value in facets["project"]["values"]:
                listed = project_of(value["value"])
                value["title"] = listed["title"] if listed else value["value"]
                value["value"] = listed["project_id"] if listed else ""
        return SearchPage.model_validate(
            {
                "total": found.matches.total,
                "results": [
                    _result(row, project_of(f"{row['collection']}/{row['project']}"), found.query)
                    for row in found.matches.rows
                ],
                "facets": facets,
                "next_cursor": found.next_cursor,
                "pending": found.stats.pending,
                "unread_documents": found.stats.unread,
            }
        )

    def _project(self, collection: str, name: str) -> dict[str, Any] | None:
        row = find_listed(self.catalog, collection=collection, name=name)
        if row is None:  # made by another program since the catalog was read
            sync_project(
                self.catalog, self.storage.root, self.storage.project_dir(collection, name)
            )
            row = find_listed(self.catalog, collection=collection, name=name)
        return row


def _result(row: dict[str, Any], project: dict[str, Any] | None, query: Query) -> dict[str, Any]:
    return {
        **row,
        "project_id": project["project_id"] if project else None,
        "project_title": project["title"] if project else row["project"],
        "url": web_address(row["url"]),
        "created_at": date_text(row["created_at"]),
        "title_runs": _runs(row["title"], query, TITLE_CHARS),
        "runs": _runs(row["text"], query),
        "author": " ".join((row["author"] or "").split())[:TITLE_CHARS] or None,
    }


def _runs(text: str | None, query: Query, *limit: int) -> list[dict[str, Any]]:
    """The words around the match, never as HTML."""
    return [
        {"text": part, "marks": ["found"] if found else [], "href": None, "item": None}
        for part, found in excerpt(text, query, *limit)
    ]
