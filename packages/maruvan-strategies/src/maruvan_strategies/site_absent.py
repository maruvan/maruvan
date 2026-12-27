"""What a site says of the pages and documents that a crawl does not have and those before had
(FR-VER-04, ADR-0049).

That a crawl does not find a page does not prove that it was deleted: a menu lost its link, a
limit ended the crawl, or robots.txt and the options of the project leave it out now. So the
crawl asks the site about each address of the earlier captures that no link led to, in its
queue, after everything else. Only an answer of this run counts, and only 404 and 410:

- 401, 403 and 5xx, a redirect and silence say nothing about the page;
- a site that is broken or takes the crawl for a robot may answer 404 to everything, so the
  page of the same host that opened last has to open once more;
- a run that was interrupted, or the capture that this one continues, got its answers at
  another time: those addresses are asked again.

The tables are in the queue of the crawl, so a million addresses take no memory (NFR-PERF-06).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from maruvan_core.checked import GONE, PRESENT
from maruvan_core.previous import Previous
from maruvan_core.warc import MASK

from .filetypes import HTML_TYPES
from .site_unchanged import NOT_MODIFIED, OPENED, lines

EARLIER = "earlier_capture"
"""``via`` of an address that no page of the site links to: an earlier capture had it."""
KINDS = ("page", "file")
NOT_THERE = (404, 410)
BATCH = 1000

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS known (id INTEGER PRIMARY KEY, kind TEXT, url TEXT,"
    " UNIQUE (kind, url))",
    "CREATE TABLE IF NOT EXISTS checked (kind TEXT, url TEXT, state TEXT, reason TEXT)",
)
# the last answer about every address, and what became of it in the queue
_ANSWERS = (
    "FROM known k LEFT JOIN results r"
    " ON r.id = (SELECT max(id) FROM results WHERE url = k.url)"
    " LEFT JOIN urls u ON u.url = k.url"
)


def learn(path: Path, previous: Previous) -> None:
    """Note in the queue at ``path`` which pages and documents the captures before had.

    It has a connection of its own, because it runs in a thread: the history may have to
    read the earlier captures first. ``HistoryUnavailable`` when it cannot be read."""
    with closing(sqlite3.connect(path, isolation_level=None, timeout=60)) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM known")
        db.executemany(
            "INSERT OR IGNORE INTO known (kind, url) VALUES (?, ?)",
            (row for row in previous.known() if row[0] in KINDS),
        )
        db.execute("CREATE INDEX IF NOT EXISTS results_url ON results (url)")
        db.execute("COMMIT")


def last_answer(db: sqlite3.Connection) -> int:
    """The number of the last answer in the queue; those after it are of this run."""
    return int(db.execute("SELECT coalesce(max(id), 0) FROM results").fetchone()[0])


def unanswered(db: sqlite3.Connection, before: int) -> Iterator[tuple[str, bool]]:
    """The addresses to ask about, in the order they were first seen: those that the crawl did
    not come to, and those that did not exist for a run before this one (``True``).

    They are read in parts, so the caller may queue those it has got. An address with a
    masked secret is not one that can be asked."""
    statuses = ", ".join(str(status) for status in NOT_THERE)
    last = 0
    while rows := db.execute(
        f"SELECT k.id, k.url, u.id IS NOT NULL {_ANSWERS} WHERE k.id > ?"
        " AND ((r.id IS NULL AND u.id IS NULL)"
        f" OR (r.id <= ? AND r.status IN ({statuses})))"
        " AND instr(k.url, ?) = 0 ORDER BY k.id LIMIT ?",
        (last, before, MASK, BATCH),
    ).fetchall():
        for number, url, queued in rows:
            yield str(url), bool(queued)
            last = int(number)


def opens_elsewhere(db: sqlite3.Connection, url: str) -> bool:
    """Whether the page opened with the other scheme, or with or without ``www.``: a site that
    moved to HTTPS would else be asked about every page twice in each capture."""
    parts = urlsplit(url)
    if parts.port is not None:
        return False
    host = parts.netloc
    other = host[4:] if host.startswith("www.") else f"www.{host}"
    schemes = (parts.scheme, "https" if parts.scheme == "http" else "http")
    twins = [
        urlunsplit(parts._replace(scheme=scheme, netloc=name))
        for scheme in schemes
        for name in (host, other)
    ]
    found = db.execute(
        f"SELECT 1 FROM results WHERE url IN (?, ?, ?) AND {OPENED} LIMIT 1",
        twins[1:],
    )
    return found.fetchone() is not None


def doubted_hosts(db: sqlite3.Connection, before: int) -> list[str]:
    """The hosts that said in this run that a known address does not exist."""
    statuses = ", ".join(str(status) for status in NOT_THERE)
    rows = db.execute(
        f"SELECT DISTINCT url_host(k.url) {_ANSWERS}"
        f" WHERE r.id > ? AND r.status IN ({statuses}) ORDER BY 1",
        (before,),
    )
    return [str(row[0]) for row in rows]


def settle(db: sqlite3.Connection, before: int, trusted: Mapping[str, bool]) -> bool:
    """Write down what the answers say of the known addresses that the capture does not have.

    ``trusted`` are the hosts whose 404 counts. Returns whether every known address is saved
    or has an answer that says something."""
    db.execute("DELETE FROM checked")
    whole, last = True, 0
    while rows := db.execute(
        "SELECT k.id, k.kind, k.url, url_host(k.url), r.id, r.kind,"
        # what did not change opened, although its content was not sent
        f" CASE WHEN r.status = {NOT_MODIFIED} AND r.record_type = 'revisit' THEN 200"
        " ELSE r.status END, r.mime,"
        " r.truncated, u.state,"
        " EXISTS (SELECT 1 FROM documents d WHERE d.url = k.url)"
        f" {_ANSWERS} WHERE k.id > ? ORDER BY k.id LIMIT ?",
        (last, BATCH),
    ).fetchall():
        found = []
        for number, kind, url, host, answer, asked_as, status, mime, cut, state, saved in rows:
            last = int(number)
            html = status == 200 and mime in HTML_TYPES
            if saved if kind == "file" else html and asked_as == "page" and state == "done":
                continue
            if opens_elsewhere(db, url):
                found.append((kind, url, PRESENT, "saved_elsewhere"))
            elif status in NOT_THERE and answer > before and trusted.get(host):
                found.append((kind, url, GONE, f"status:{status}"))
            elif kind == "page" and html and asked_as == "requisite":
                found.append((kind, url, PRESENT, "requisite"))  # saved as a frame of a page
            elif kind == "file" and status == 200 and cut:
                why = "stream_limit" if cut == "time" else "max_file_bytes"
                found.append((kind, url, PRESENT, why))
            else:
                whole = False
        db.executemany("INSERT INTO checked (kind, url, state, reason) VALUES (?, ?, ?, ?)", found)
    return whole


def saved_lines(path: Path) -> Iterator[dict[str, Any]]:
    """The lines of a finished crawl for ``checked.jsonl.gz``, one by one: what the site says of
    the known addresses that the capture does not have, and what did not change."""
    with closing(sqlite3.connect(path)) as db:
        for kind, url, state, reason in db.execute("SELECT * FROM checked ORDER BY rowid"):
            yield {"kind": kind, "native_id": url, "state": state, "reason": reason}
        yield from lines(db)


__all__ = [
    "EARLIER",
    "NOT_THERE",
    "SCHEMA",
    "doubted_hosts",
    "last_answer",
    "learn",
    "opens_elsewhere",
    "saved_lines",
    "settle",
    "unanswered",
]
