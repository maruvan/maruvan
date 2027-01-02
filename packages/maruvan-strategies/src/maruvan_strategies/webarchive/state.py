"""What an import knows while it runs, in ``.tmp/warc.sqlite`` (FR-JOB-06).

The index of a large archive does not fit in memory. What belongs to one file is written in one
transaction: an import that was stopped goes on with the next file.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urldefrag, urlsplit

from maruvan_core.web import index_entry, page_entry, surt

from ..filetypes import HTML_TYPES
from .records import Damage, Record
from .sources import ListedPage

INDEXED = ("response", "revisit", "resource")
"""The records that a viewer can show."""
_DATE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")
DOCUMENT = ("", "document")
"""What a browser asked for when the answer is a page of its own."""


class ImportState:
    SCHEMA: ClassVar[tuple[str, ...]] = (
        "CREATE TABLE IF NOT EXISTS sources (name TEXT PRIMARY KEY, folder TEXT UNIQUE,"
        " line TEXT, title TEXT, main_page TEXT, done INTEGER DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS files (id INTEGER PRIMARY KEY, source TEXT, member TEXT,"
        " name TEXT UNIQUE, line TEXT, UNIQUE (source, member))",
        "CREATE TABLE IF NOT EXISTS notes (name TEXT, n INTEGER)",
        "CREATE TABLE IF NOT EXISTS counts (file INTEGER, type TEXT, n INTEGER)",
        "CREATE TABLE IF NOT EXISTS damage (source TEXT, member TEXT, place INTEGER, reason TEXT)",
        "CREATE TABLE IF NOT EXISTS cdx (n INTEGER PRIMARY KEY, file INTEGER, id TEXT,"
        " concurrent TEXT, type TEXT, url TEXT, date TEXT, mime TEXT, status INTEGER,"
        " page INTEGER, key TEXT, ts TEXT, data TEXT)",
        "CREATE INDEX IF NOT EXISTS cdx_url ON cdx (url)",
        "CREATE INDEX IF NOT EXISTS cdx_key ON cdx (key)",
        "CREATE INDEX IF NOT EXISTS cdx_id ON cdx (id)",
        "CREATE INDEX IF NOT EXISTS cdx_concurrent ON cdx (concurrent)",
        "CREATE TABLE IF NOT EXISTS requests (n INTEGER PRIMARY KEY, file INTEGER, id TEXT,"
        " concurrent TEXT, url TEXT, method TEXT, type TEXT, body BLOB, destination TEXT)",
        "CREATE TABLE IF NOT EXISTS listed (n INTEGER PRIMARY KEY, source TEXT, url TEXT,"
        " ts TEXT, title TEXT, text TEXT)",
        "CREATE TABLE IF NOT EXISTS pages (n INTEGER PRIMARY KEY, record INTEGER, date TEXT,"
        " line TEXT)",
        "CREATE INDEX IF NOT EXISTS pages_record ON pages (record)",
        "CREATE TABLE IF NOT EXISTS entities (n INTEGER PRIMARY KEY, kind TEXT, data TEXT)",
    )

    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = NORMAL")
        for statement in self.SCHEMA:
            self.db.execute(statement)
        self.n = self._one(
            "SELECT max(coalesce((SELECT max(n) FROM cdx), 0),"
            " coalesce((SELECT max(n) FROM requests), 0))"
        )

    def close(self) -> None:
        self.db.close()

    def _one(self, query: str, *values: Any) -> Any:
        return self.db.execute(query, values).fetchone()[0]

    @contextmanager
    def batch(self) -> Iterator[None]:
        """All of it or nothing."""
        self.db.execute("BEGIN")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # --- the files --------------------------------------------------------------------------

    def begin(self, source: str, folder: str) -> str:
        """The folder of ``raw/warc/`` for a source, which no other source has."""
        known = self.db.execute("SELECT folder FROM sources WHERE name = ?", (source,)).fetchone()
        if known is not None:
            return str(known[0])
        folder = self._free("sources", "folder", folder)
        self.db.execute("INSERT INTO sources (name, folder) VALUES (?, ?)", (source, folder))
        return folder

    def is_done(self, source: str) -> bool:
        return bool(self._one("SELECT count(*) FROM sources WHERE name = ? AND done", source))

    def finish(self, source: str, line: dict[str, Any], title: str = "", main: str = "") -> None:
        self.db.execute(
            "UPDATE sources SET done = 1, line = ?, title = ?, main_page = ? WHERE name = ?",
            (json.dumps(line, ensure_ascii=False), title, main, source),
        )

    def sources(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT line FROM sources WHERE done ORDER BY rowid")
        return [json.loads(line) for (line,) in rows]

    def only_source(self) -> tuple[str, str]:
        """The title and the main page of the archive when it was one file."""
        rows = self.db.execute("SELECT title, main_page FROM sources WHERE done").fetchall()
        return (rows[0][0], rows[0][1]) if len(rows) == 1 else ("", "")

    def has_file(self, source: str, member: str) -> bool:
        return bool(
            self._one("SELECT count(*) FROM files WHERE source = ? AND member = ?", source, member)
        )

    def free_name(self, name: str) -> str:
        """The name of a WARC file in the package, which no other file has."""
        return self._free("files", "name", name, ".warc.gz")

    def _free(self, table: str, column: str, wanted: str, ending: str = "") -> str:
        stem, name, n = wanted.removesuffix(ending), wanted, 0
        # names that differ in the case only are one file on some disks
        while self._one(f"SELECT count(*) FROM {table} WHERE lower({column}) = ?", name.lower()):
            n += 1
            name = f"{stem}-{n}{ending}"
        return name

    def add_file(self, source: str, member: str, name: str, line: dict[str, Any]) -> int:
        cursor = self.db.execute(
            "INSERT INTO files (source, member, name, line) VALUES (?, ?, ?, ?)",
            (source, member, name, json.dumps(line, ensure_ascii=False)),
        )
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    def files(self) -> Iterator[dict[str, Any]]:
        """The lines of ``files.jsonl``."""
        for file, line in self.db.execute("SELECT id, line FROM files ORDER BY id").fetchall():
            counts = self.db.execute(
                "SELECT type, n FROM counts WHERE file = ? ORDER BY type", (file,)
            )
            yield {**json.loads(line), "records": dict(counts.fetchall())}

    def add_damage(self, source: str, member: str, place: int | None, reason: str) -> None:
        self.db.execute("INSERT INTO damage VALUES (?, ?, ?, ?)", (source, member, place, reason))

    def damage(self) -> list[tuple[str, str, int | None, str]]:
        return self.db.execute("SELECT * FROM damage ORDER BY rowid").fetchall()

    def noted(self, name: str) -> int:
        """``logins``: requests with a cookie or a login. ``no_address``: records that are not in
        the index, because their address or their date is none."""
        return int(self._one("SELECT coalesce(sum(n), 0) FROM notes WHERE name = ?", name))

    def checksum_of(self, source: str) -> str:
        """The SHA-256 of a WARC file as it was given."""
        line = self._one("SELECT line FROM files WHERE source = ?", source)
        return str(json.loads(line)["sha256"])

    def record_counts(self) -> dict[str, int]:
        rows = self.db.execute("SELECT type, sum(n) FROM counts GROUP BY type ORDER BY type")
        return dict(rows.fetchall())

    # --- the records ------------------------------------------------------------------------

    def add_records(self, file: int, name: str, found: Iterator[Record | Damage]) -> list[Damage]:
        """The records of a file into the index. Returns its damaged places."""
        damage: list[Damage] = []
        counts: Counter[str] = Counter()
        notes: Counter[str] = Counter()
        for record in found:
            if isinstance(record, Damage):
                damage.append(record)
                continue
            counts[record.type or "unknown"] += 1
            notes["logins"] += record.private
            self.n += 1
            if record.type == "request":
                if record.method in ("POST", "PUT") or record.destination not in DOCUMENT:
                    self._add_request(file, record)
            elif record.type in INDEXED:
                notes["no_address"] += not self._add_indexed(file, name, record)
        self.db.executemany(
            "INSERT INTO counts VALUES (?, ?, ?)", [(file, *item) for item in counts.items()]
        )
        self.db.executemany("INSERT INTO notes VALUES (?, ?)", notes.items())
        return damage

    def _add_request(self, file: int, record: Record) -> None:
        self.db.execute(
            "INSERT INTO requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                *(self.n, file, record.id, next(iter(record.concurrent), ""), record.url),
                *(record.method, record.request_type, record.body, record.destination),
            ),
        )

    def _add_indexed(self, file: int, name: str, record: Record) -> bool:
        if not record.url or not _DATE.match(record.date):
            return False
        try:
            key, ts, data = index_entry(
                url=record.url,
                warc_date=record.date,
                mime=record.mime,
                status=record.status,
                digest=record.digest,
                length=str(record.length),
                offset=str(record.offset),
                filename=name,
                record_type=record.type,
            )
        except ValueError:  # such as a port that is no number: no viewer can ask for it
            return False
        page = (
            record.type != "resource"
            and record.status == 200
            and record.mime in HTML_TYPES
            and urlsplit(record.url).path != "/robots.txt"
        )
        self.db.execute(
            "INSERT INTO cdx VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                *(self.n, file, record.id, next(iter(record.concurrent), ""), record.type),
                *(record.url, record.date, record.mime, record.status, page, key, ts),
                json.dumps(data, ensure_ascii=False),
            ),
        )
        return True

    def settle_requests(self) -> None:
        """What the requests say of their answers: an answer to a form has its body in the key,
        and what a browser put into another page is no page."""
        rows = self.db.execute("SELECT * FROM requests ORDER BY n")  # many: read one by one
        for n, file, record, concurrent, url, method, kind, body, destination in rows:
            answer = self._answer(n, file, record, concurrent, url)
            if answer is None:
                continue
            found, date, status, mime, text = answer
            data = json.loads(text)
            if method in ("POST", "PUT"):
                key, _, data = index_entry(
                    url=url,
                    warc_date=date,
                    mime=mime,
                    status=status,
                    digest=data["digest"],
                    length=data["length"],
                    offset=data["offset"],
                    filename=data["filename"],
                    record_type="revisit" if data["mime"] == "warc/revisit" else "response",
                    method=method,
                    request_type=kind,
                    request_body=body,
                )
                self.db.execute(
                    "UPDATE cdx SET key = ?, data = ?, page = 0 WHERE n = ?",
                    (key, json.dumps(data, ensure_ascii=False), found),
                )
            if destination not in DOCUMENT:
                self.db.execute("UPDATE cdx SET page = 0 WHERE n = ?", (found,))

    def _answer(self, n: int, file: int, record: str, concurrent: str, url: str) -> Any:
        """The answer to a request: one of the two names the other, or it is its neighbour."""
        columns = (
            "SELECT n, date, status, mime, data FROM cdx WHERE type != 'resource' AND file = ?"
        )
        for column, value in (("id", concurrent), ("concurrent", record)):
            if value:
                row = self.db.execute(f"{columns} AND {column} = ?", (file, value)).fetchone()
                if row is not None:
                    return row
        return self.db.execute(
            f"{columns} AND n IN (?, ?) AND url = ? AND concurrent = ''", (file, n + 1, n - 1, url)
        ).fetchone()

    # --- the pages --------------------------------------------------------------------------

    def add_listed(self, source: str, pages: Iterator[ListedPage]) -> None:
        self.db.executemany(
            "INSERT INTO listed (source, url, ts, title, text) VALUES (?, ?, ?, ?, ?)",
            ((source, page.url, page.ts, page.title, page.text) for page in pages),
        )

    def settle_pages(self, detect: bool) -> tuple[int, int, int]:
        """Fill the list of pages. Returns how many the lists of WACZ files name, how many of
        those have no record, and how many addresses look like pages and are in no list."""
        self.db.execute("DELETE FROM pages")
        listed = missing = 0
        rows = self.db.execute("SELECT url, ts, title, text FROM listed ORDER BY n")
        for url, ts, title, text in rows:
            listed += 1
            found = self._recorded(url, ts)
            if found is None:
                missing += 1
                continue
            n, date, status = found
            line = page_entry(url=url, warc_date=date, title=title, status=status)
            self._add_page(n, date, {**line, **({"text": text} if text else {})})
        found_pages = "page AND n NOT IN (SELECT record FROM pages)"
        # the list of a WACZ says which of its answers are pages
        with_list = "file IN (SELECT id FROM files WHERE source IN (SELECT source FROM listed))"
        unlisted = self._one(
            f"SELECT count(DISTINCT url) FROM cdx WHERE {found_pages} AND {with_list} AND url"
            " NOT IN (SELECT url FROM cdx WHERE n IN (SELECT record FROM pages))"
        )
        where = found_pages if detect else f"{found_pages} AND NOT {with_list}"
        self.db.execute("DROP TABLE IF EXISTS temp.more")
        self.db.execute(f"CREATE TEMP TABLE more AS SELECT n FROM cdx WHERE {where}")
        rows = self.db.execute(
            "SELECT cdx.n, url, date, status FROM more JOIN cdx ON cdx.n = more.n ORDER BY cdx.n"
        )
        for n, url, date, status in rows:
            self._add_page(n, date, page_entry(url=url, warc_date=date, title=None, status=status))
        return listed, missing, unlisted

    def _add_page(self, record: int, date: str, line: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT INTO pages (record, date, line) VALUES (?, ?, ?)",
            (record, date, json.dumps(line, ensure_ascii=False)),
        )

    def _recorded(self, url: str, ts: str) -> tuple[int, str, int] | None:
        """The record of a page that is nearest to the time in the list."""
        document = urldefrag(url)[0]
        try:
            key = surt(document)
        except ValueError:
            return None
        for column, value in (("url", document), ("key", key)):
            row = self.db.execute(
                f"SELECT n, date, status FROM cdx WHERE {column} = ? AND type != 'resource' "
                "ORDER BY abs(julianday(date) - julianday(?)), n DESC LIMIT 1",
                (value, ts),
            ).fetchone()
            if row is not None:
                return row[0], row[1], row[2]
        return None

    def page_lines(self) -> Iterator[dict[str, Any]]:
        for (line,) in self.db.execute("SELECT line FROM pages ORDER BY n"):
            yield json.loads(line)

    def first_page(self) -> str:
        row = self.db.execute("SELECT line FROM pages ORDER BY n LIMIT 1").fetchone()
        return str(json.loads(row[0])["url"]) if row is not None else ""

    # --- the index and the entities ---------------------------------------------------------

    def index(self) -> Iterator[tuple[str, str, dict[str, Any]]]:
        """The lines of the index in its order."""
        for key, ts, data in self.db.execute("SELECT key, ts, data FROM cdx ORDER BY key, ts, n"):
            yield key, ts, json.loads(data)

    def recorded(self) -> tuple[str, str] | None:
        """When the first and the last record were made."""
        row = self.db.execute("SELECT min(date), max(date) FROM cdx").fetchone()
        return (row[0], row[1]) if row[0] else None

    def set_entities(self, entities: Iterator[dict[str, Any]]) -> dict[str, int]:
        """Keep the entities and count them by their kind."""
        self.db.execute("DELETE FROM entities")
        self.db.executemany(
            "INSERT INTO entities (kind, data) VALUES (?, ?)",
            ((one["kind"], json.dumps(one, ensure_ascii=False)) for one in entities),
        )
        return dict(
            self.db.execute("SELECT kind, count(*) FROM entities GROUP BY kind ORDER BY kind")
        )


def saved_entities(path: Path) -> Iterator[dict[str, Any]]:
    """The entities of a finished import: the runner reads them before it seals the package."""
    db = sqlite3.connect(path)
    try:
        for (data,) in db.execute("SELECT data FROM entities ORDER BY n"):
            yield json.loads(data)
    finally:
        db.close()


__all__ = ["ImportState", "saved_entities"]
