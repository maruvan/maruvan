"""What a capture of ``video.ytdlp`` knows of every video, and its durable state."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Self

FOLDER = "raw/yt-dlp"
VIDEOS = f"{FOLDER}/videos.jsonl"
LISTS = f"{FOLDER}/lists.jsonl"
State = Literal["queued", "saved", "same", "gone", "failed", "skipped"]
Role = Literal["video", "thumbnail", "subtitles", "captions"]
"""``subtitles`` somebody made, ``captions`` are automatic."""


@dataclass(frozen=True)
class File:
    """A file of a video."""

    role: Role
    path: str
    """``files/…``; of one that did not change, in the capture that has it."""
    name: str
    bytes: int
    mime: str | None
    sha256: str
    lang: str | None = None
    capture: str | None = None
    """Of one that did not change: the capture that has it."""

    def native_id(self, video: str) -> str:
        return f"{video}/{self.role}" + (f"/{self.lang}" if self.lang else "")

    def line(self) -> dict[str, Any]:
        return _without_none(self.__dict__)


@dataclass(frozen=True)
class Video:
    """A line of ``videos.jsonl``."""

    key: str
    url: str
    """Without secrets."""
    state: State = "queued"
    title: str | None = None
    created_at: str | None = None
    listed_in: str | None = None
    """``native_id`` of the list that names it first."""
    info: str | None = None
    """``raw/yt-dlp/…info.json``."""
    reason: str | None = None
    """Why it is not in the capture."""
    message: str | None = None
    """The words of yt-dlp for it."""
    files: tuple[File, ...] = ()
    missing: tuple[str, ...] = ()
    """Files that did not come: ``thumbnail``, ``subtitles/ru``."""
    capture: str | None = None
    """Of one that did not change: the capture that has it."""

    def but(self, state: State, **values: Any) -> Video:
        return replace(self, state=state, **values)

    def line(self) -> dict[str, Any]:
        line = _without_none({**self.__dict__, "files": None, "missing": None})
        if self.files:
            line["files"] = [file.line() for file in self.files]
        if self.missing:
            line["missing"] = list(self.missing)
        return line

    @classmethod
    def read(cls, line: Mapping[str, Any]) -> Self:
        known = {name: value for name, value in line.items() if name in cls.__dataclass_fields__}
        files = [
            File(
                **{name: value for name, value in one.items() if name in File.__dataclass_fields__}
            )
            for one in line.get("files") or []
        ]
        missing = tuple(line.get("missing") or ())
        return cls(**{**known, "files": tuple(files), "missing": missing})

    @property
    def bytes(self) -> int:
        return sum(file.bytes for file in self.files if file.capture is None)


@dataclass(frozen=True)
class Item:
    """A video in the queue."""

    id: int
    video: Video
    url: str
    """As yt-dlp gets it: it may have a secret."""
    index: int | None = None
    """Its number in the list at ``url``, when it has no page of its own."""
    depth: int = 0
    """In how many lists it is, one in the other; 0 is the address of the project."""
    part: str | None = None
    """Of a channel: the tab that it is in. A tab has the newest videos first."""


def _without_none(values: Mapping[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in values.items() if value is not None}


@dataclass
class VideoState:
    """The queue and the lists, in ``.tmp/``: an interrupted capture goes on from here."""

    path: Path
    db: sqlite3.Connection = field(init=False)

    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
        "CREATE TABLE IF NOT EXISTS lists (id INTEGER PRIMARY KEY, key TEXT UNIQUE, line TEXT)",
        "CREATE TABLE IF NOT EXISTS videos (id INTEGER PRIMARY KEY, key TEXT UNIQUE, url TEXT,"
        " number INTEGER, depth INTEGER, part TEXT, state TEXT, line TEXT)",
        "CREATE INDEX IF NOT EXISTS videos_state ON videos (state)",
    )

    def __post_init__(self) -> None:
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        for statement in self.SCHEMA:
            self.db.execute(statement)

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def together(self) -> Iterator[None]:
        """All of the changes in the block, or none of them."""
        self.db.execute("BEGIN")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def meta(self, key: str) -> Any:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else json.loads(row[0])

    def set_meta(self, key: str, value: Any) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, json.dumps(value))
        )

    def add_list(self, line: Mapping[str, Any]) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO lists (key, line) VALUES (?, ?)",
            (line["key"], json.dumps(line)),
        )

    def lists(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT line FROM lists ORDER BY id")
        return [json.loads(line) for (line,) in rows]

    def knows_list(self, key: str) -> bool:
        return self.db.execute("SELECT 1 FROM lists WHERE key = ?", (key,)).fetchone() is not None

    def add(
        self,
        video: Video,
        url: str,
        index: int | None = None,
        depth: int = 0,
        part: str | None = None,
    ) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO videos (key, url, number, depth, part, state, line) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (video.key, url, index, depth, part, video.state, json.dumps(video.line())),
        )

    def set(self, item: Item, video: Video) -> bool:
        """Note what became of a video. ``False``: another entry was the same video, which is
        seen only when its page was read; this one is not in the list any more."""
        try:
            self._set(item.id, video)
        except sqlite3.IntegrityError:
            self.drop(item)
            return False
        return True

    def _set(self, number: int, video: Video) -> None:
        self.db.execute(
            "UPDATE videos SET key = ?, state = ?, line = ? WHERE id = ?",
            (video.key, video.state, json.dumps(video.line()), number),
        )

    def drop(self, item: Item) -> None:
        self.db.execute("DELETE FROM videos WHERE id = ?", (item.id,))

    def other(self, item: Item, key: str) -> bool:
        """Whether another entry is this video."""
        row = self.db.execute("SELECT id FROM videos WHERE key = ?", (key,)).fetchone()
        return row is not None and row[0] != item.id

    def next(self) -> Item | None:
        row = self.db.execute(
            "SELECT id, line, url, number, depth, part FROM videos WHERE state = 'queued' "
            "ORDER BY id LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        return Item(row[0], Video.read(json.loads(row[1])), *row[2:])

    def taken_before(self, item: Item) -> int:
        """How many videos before this one are in the capture or in an earlier one."""
        row = self.db.execute(
            "SELECT count(*) FROM videos WHERE state IN ('saved', 'same') AND id < ?", (item.id,)
        ).fetchone()
        return int(row[0])

    def skip_part(self, part: str, reason: str) -> int:
        """Leave out what is still to come of a part of a channel."""
        rows = self.db.execute(
            "SELECT id, line FROM videos WHERE state = 'queued' AND part = ?", (part,)
        ).fetchall()
        with self.together():
            for number, line in rows:
                video = Video.read(json.loads(line)).but("skipped", reason=reason)
                self._set(number, video)
        return len(rows)

    def queue_again(self, reasons: Collection[str]) -> int:
        """Ask once more about the videos that failed for these reasons."""
        rows = self.db.execute("SELECT id, line FROM videos WHERE state = 'failed'").fetchall()
        videos = [(number, Video.read(json.loads(line))) for number, line in rows]
        wanted = [(number, video) for number, video in videos if video.reason in reasons]
        with self.together():
            for number, video in wanted:
                self._set(number, video.but("queued", reason=None, message=None))
        return len(wanted)

    def videos(self) -> Iterator[Video]:
        for (line,) in self.db.execute("SELECT line FROM videos ORDER BY id"):
            yield Video.read(json.loads(line))

    def left(self) -> int:
        row = self.db.execute("SELECT count(*) FROM videos WHERE state = 'queued'").fetchone()
        return int(row[0])


__all__ = ["FOLDER", "LISTS", "VIDEOS", "File", "Item", "Role", "State", "Video", "VideoState"]
