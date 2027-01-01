"""Strategy ``import.telegram_desktop``: a chat of an export (FR-IMP-03, ADR-0060).

The source is ``target.path``: the folder that Telegram Desktop exported or its ``result.json``.
One capture has one chat; of the export of an account the option ``chat`` names it, and nothing else
of the account goes into the package. The chat stays byte for byte as Telegram Desktop wrote it, and
the files that its messages name go to ``files/``. Nothing is sent over the network. An interrupted
import reads the messages again and copies only the files that are missing yet
(``.tmp/files.sqlite``).
"""

from __future__ import annotations

import datetime as dt
import itertools
import json
import re
import shutil
import sqlite3
import zoneinfo
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

from maruvan_core.context import JobContext
from maruvan_core.errors import UsageError
from maruvan_core.normalize import CaptureReader
from maruvan_core.package import sha256_file
from maruvan_core.plugin_api import (
    PLUGIN_API_VERSION,
    Assessment,
    Capability,
    Produces,
    Rating,
    ResourceCandidate,
    RunOutput,
)
from maruvan_core.warc import mask_url

from ..file_http import safe_filename
from ..formats import TELEGRAM_DESKTOP_FORMATS, extra_schema
from ..takeout.archive import safe_member_path
from ..webarchive.records import Hashing
from .entities import EXPORT, FILES, IMPORT, TelegramDesktopNormalizer, unsaved_files
from .export import CHUNK, Chat, Messages, chats_of, export_at
from .messages import (
    Clock,
    FileRef,
    Message,
    files_of,
    local_time,
    message_number,
    mime_of,
    moment,
    old_numbers,
    sender,
)

SPACE_MARGIN = 1_000_000_000
"""Free space kept on the disk besides the files themselves (FR-JOB-09)."""
LISTED_DAMAGE = 100
LISTED_CHATS = 30
MISSING = "missing"
"""The reason of a file that a message names and the folder does not have."""
_OFFSET = re.compile(r"([+-])(\d\d):(\d\d)")

Row = dict[str, Any]


class ImportTelegramDesktopOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chat: int | str | None = Field(
        default=None,
        description=(
            "Number or exact name of the chat, for the export of a whole account. The export of "
            "one chat needs none."
        ),
    )
    timezone: str | None = Field(
        default=None,
        description=(
            "Time zone of the computer that made an old export, such as Europe/Moscow or +03:00: "
            "its messages have no other time. Empty means that of this computer."
        ),
    )

    @field_validator("timezone")
    @classmethod
    def _known_zone(cls, value: str | None) -> str | None:
        if value:
            zone_of(value)
        return value or None


class ImportTelegramDesktop:
    id: ClassVar[str] = "import.telegram_desktop"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "ru": "Импорт из Telegram Desktop",
        "en": "Telegram Desktop import",
    }
    description: ClassVar[dict[str, str]] = {
        "ru": (
            "Импорт чата, который Telegram Desktop сохранил в JSON: сообщения, файлы, авторы, "
            "исходный result.json без изменений"
        ),
        "en": (
            "Import a chat that Telegram Desktop saved as JSON: messages, files, authors, the "
            "original result.json unchanged"
        ),
    }
    pros: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": (
            "Работает без аккаунта и без сети, в том числе для закрытых и удалённых каналов",
            "Лента и поиск те же, что у каналов, сохранённых из Telegram",
        ),
        "en": (
            "Works without an account and the network, for closed and deleted channels too",
            "The same view and search as for channels saved from Telegram",
        ),
    }
    cons: ClassVar[dict[str, tuple[str, ...]]] = {
        "ru": ("Только то, что попало в экспорт: нет просмотров, комментариев и части файлов",),
        "en": ("Only what the export has: no views, no comments, and not every file",),
    }
    resource_types: ClassVar[frozenset[str]] = frozenset({"export.telegram_desktop"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset()
    produces: ClassVar[Produces] = Produces(
        kinds=frozenset({"channel", "account", "message", "media"}),
        platform="telegram",
        extra_schema=extra_schema("import.telegram_desktop"),
        formats=TELEGRAM_DESKTOP_FORMATS,
    )
    Options: ClassVar[type[BaseModel]] = ImportTelegramDesktopOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        if candidate.resource_type != "export.telegram_desktop":
            return Assessment(applicable=False)
        return Assessment(
            applicable=True, rating=Rating(completeness=0.7, speed=1, reliability=0.95)
        )

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        opts = ImportTelegramDesktopOptions.model_validate(options.model_dump())
        file = export_at(_path(candidate))
        chat = choose(chats_of(file), opts.chat)
        found = Survey.of(file, chat)
        return {
            "chat": {"title": chat.title, "type": chat.type, "id": chat.number},
            "estimate": {
                "messages": found.messages,
                "files": found.files,
                "bytes": found.bytes + chat.size,
                "requests": 0,
            },
            "warnings": [*found.problems(), *found.warnings(opts.timezone)],
        }

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        opts = ImportTelegramDesktopOptions.model_validate(options.model_dump())
        file = export_at(_path(candidate))
        chats = chats_of(file)
        return DesktopImport(ctx, opts, candidate, file, chats).run()


def _path(candidate: ResourceCandidate) -> Path:
    path = candidate.attributes.get("path")
    if not path:
        raise UsageError(
            'import.telegram_desktop reads local files: set target.path (maruvan: "1.1") to the '
            "folder that Telegram Desktop exported"
        )
    return Path(str(path))


# --- the chat and its time zone --------------------------------------------------------------


class ChooseChat(UsageError):
    """The export has several chats, and nobody said which one is meant."""

    def __init__(self, message: str, chats: list[Chat]) -> None:
        shown = [f"  {line_of(chat)}" for chat in chats[:LISTED_CHATS]]
        if len(chats) > LISTED_CHATS:
            shown.append(f"  … and {len(chats) - LISTED_CHATS} more")
        super().__init__("\n".join([message, *shown]))
        self.chats = chats


def line_of(chat: Chat) -> str:
    return f"{chat.number if chat.number is not None else '-'}  {chat.title} ({chat.type})"


def choose(chats: list[Chat], wanted: int | str | None) -> Chat:
    """The chat of an export by its number or its exact name."""
    if wanted is None or wanted == "":
        if len(chats) == 1:
            return chats[0]
        raise ChooseChat(
            f"the export has {len(chats)} chats: choose by number or name, with --chat of "
            "`maruvan import` or the option chat of a project",
            chats,
        )
    text = str(wanted).strip()
    found = [chat for chat in chats if str(chat.number) == text]
    found = found or [chat for chat in chats if chat.title == text]
    if len(found) == 1:
        return found[0]
    if found:
        raise ChooseChat(f"{len(found)} chats are named {text!r}: give the number", found)
    raise ChooseChat(f"the export has no chat {text!r}, it has:", chats)


def zone_of(name: str) -> dt.tzinfo:
    """A time zone by its name or its distance from UTC."""
    match = _OFFSET.fullmatch(name)
    if match:
        distance = dt.timedelta(hours=int(match[2]), minutes=int(match[3]))
        if distance < dt.timedelta(hours=24):
            return dt.timezone(-distance if match[1] == "-" else distance)
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(
            f"{name!r} is not a time zone: give a name such as Europe/Moscow, or the distance "
            "from UTC such as +03:00"
        ) from None


def clock_between(first: dt.datetime, last: dt.datetime, zone: dt.tzinfo | None) -> Clock:
    """The distance of a time zone from UTC in a period; ``None`` is that of this computer."""

    def minutes(local: dt.datetime) -> int:
        aware = local.replace(tzinfo=zone) if zone is not None else local.astimezone()
        return round((aware.utcoffset() or dt.timedelta()).total_seconds() / 60)

    at, now = first, minutes(first)
    changes = [(at, now)]
    day, minute = dt.timedelta(days=1), dt.timedelta(minutes=1)
    while at < last:
        following = at + day
        later = minutes(following)
        if later != now:
            low, high = at, following
            while high - low > minute:
                middle = low + (high - low) / 2
                low, high = (middle, high) if minutes(middle) == now else (low, middle)
            changes.append((high.replace(second=0, microsecond=0), later))
            now = later
        at = following
    return Clock(changes)


# --- a first look ----------------------------------------------------------------------------


@dataclass
class Survey:
    """What the messages of a chat have, before a file is copied."""

    messages: int = 0
    repeated: int = 0
    accounts: int = 0
    files: int = 0
    bytes: int = 0
    lost: int = 0
    """Files that a message names and the folder does not have."""
    left_out: Counter[str] = field(default_factory=Counter)
    damage: list[int] = field(default_factory=list)
    end: int | None = None
    old_numbers: bool = False
    local: tuple[dt.datetime, dt.datetime] | None = None
    """The first and the last time without a time zone."""

    @classmethod
    def of(cls, file: Path, chat: Chat) -> Survey:
        found = cls()
        seen: set[int] = set()
        accounts: set[str] = set()
        sources: set[str] = set()
        with file.open("rb") as stream:
            messages = Messages(stream, chat)
            for _, message in messages:
                number = message_number(message)
                if number is None or number in seen:
                    found.repeated += 1
                    continue
                seen.add(number)
                found._look(message, file.parent, accounts, sources)
            found.end, found.damage = messages.end, messages.damage
        own = chat.info(old=found.old_numbers)
        found.messages = len(seen)
        found.accounts = len(accounts - {f"channel/{own.id}", f"group/{own.id}"})
        return found

    def _look(self, message: Message, folder: Path, accounts: set[str], sources: set[str]) -> None:
        self.old_numbers = self.old_numbers or old_numbers(message)
        peer, _ = sender(message)
        if peer is not None:
            accounts.add(peer.key)
        for name in ("date", "edited"):
            local = local_time(message, name)
            if local is not None:
                first, last = self.local or (local, local)
                self.local = (min(first, local), max(last, local))
        for ref in files_of(message):
            if ref.source is None:
                if ref.role == "media":
                    self.left_out[str(ref.reason)] += 1
            elif ref.source not in sources:
                sources.add(ref.source)
                path = packed_file(folder, ref.source)
                if path is None:
                    self.lost += 1
                else:
                    self.files += 1
                    self.bytes += path.stat().st_size

    def problems(self) -> list[str]:
        """What makes a capture partial."""
        found = []
        if self.end is None:
            found.append("the export ends early: the messages after that place are not there")
        elif self.damage:
            found.append(f"damaged places in the export: {len(self.damage)}")
        if self.lost:
            found.append(f"files that messages name and the export does not have: {self.lost}")
        return found

    def warnings(self, timezone: str | None) -> list[str]:
        found = []
        if self.local is not None and timezone is None:
            found.append(
                "the export has times without a time zone: they are read as times of this "
                "computer. Set the option timezone when it was made in another one"
            )
        if self.left_out:
            said = {
                "file_type": "left out by its settings",
                "file_size": "larger than its limit",
                "unavailable": "not given by Telegram",
            }
            parts = [
                f"{said.get(reason, reason)}: {count}"
                for reason, count in sorted(self.left_out.items())
            ]
            found.append(
                f"files that the export does not have: {self.left_out.total()} "
                f"({', '.join(parts)}). To have them, export the chat again with all kinds of "
                "files and a higher size limit"
            )
        return found


def packed_file(folder: Path, source: str) -> Path | None:
    """A file of the export by the path that a message names. Nothing outside the folder is
    taken, whatever the path or a link in the folder says."""
    name = safe_member_path(source)
    if name is None:
        return None
    path = folder / name
    try:
        inside = path.resolve().is_relative_to(folder.resolve())
        return path if inside and path.is_file() else None
    except (OSError, ValueError):
        return None


# --- the import ------------------------------------------------------------------------------


class CopiedFiles:
    """The files that are in the package already, for an import that goes on."""

    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS files (source TEXT PRIMARY KEY, path TEXT NOT NULL, "
            "name TEXT NOT NULL UNIQUE, size INTEGER NOT NULL, sha256 TEXT NOT NULL)"
        )

    def get(self, source: str) -> Row | None:
        row = self.db.execute(
            "SELECT path, size, sha256 FROM files WHERE source = ?", (source,)
        ).fetchone()
        return {"path": row[0], "size": row[1], "sha256": row[2]} if row else None

    def size(self) -> int:
        return int(self.db.execute("SELECT coalesce(sum(size), 0) FROM files").fetchone()[0])

    def free_name(self, name: str) -> str:
        """``name``, or one with a number when another file has it on a disk that takes upper
        and lower case for the same."""
        folder, slash, last = name.rpartition("/")
        for n in itertools.count():
            found = f"{folder}{slash}{n}-{last}" if n else name
            if not self.db.execute(
                "SELECT 1 FROM files WHERE name = ?", (found.lower(),)
            ).fetchone():
                return found
        raise AssertionError

    def add(self, source: str, path: str, size: int, sha256: str) -> Row:
        self.db.execute(
            "INSERT INTO files VALUES (?, ?, ?, ?, ?)",
            (source, path, path.removeprefix("data/").lower(), size, sha256),
        )
        return {"path": path, "size": size, "sha256": sha256}

    def close(self) -> None:
        self.db.close()


class DesktopImport:
    def __init__(
        self,
        ctx: JobContext,
        opts: ImportTelegramDesktopOptions,
        candidate: ResourceCandidate,
        file: Path,
        chats: list[Chat],
    ) -> None:
        self.ctx = ctx
        self.opts = opts
        self.candidate = candidate
        self.file = file
        self.chats = chats
        self.chat = choose(chats, opts.chat)
        self.package = ctx.require_package()
        self.saved = 0
        self.bytes = 0
        self.first: str | None = None
        self.last: str | None = None

    def run(self) -> RunOutput:
        self.ctx.events.emit(
            "log", level="info", message=f"reading the chat {self.chat.title} of {self.file.name}"
        )
        survey = Survey.of(self.file, self.chat)
        for warning in survey.warnings(self.opts.timezone):
            self.ctx.events.warning(warning)
        begin, end = self._part(survey)
        clock = Clock()
        if survey.local is not None:
            zone = zone_of(self.opts.timezone) if self.opts.timezone else None
            clock = clock_between(*survey.local, zone)
        with closing(CopiedFiles(self.package.tmp / "files.sqlite")) as copied:
            self._check_space(survey.bytes + end - begin, copied)
            self._save_export(begin, end)
            lost = self._save_files(survey, begin, clock, copied)
            self.bytes = end - begin + copied.size()
        self._save_about(survey, begin, clock)
        return self._output(survey, lost)

    def _part(self, survey: Survey) -> tuple[int, int]:
        """The bytes of the file that go into the package: all of the export of one chat, and
        only the chat itself of the export of an account."""
        with self.file.open("rb") as stream:
            before = stream.read(min(self.chat.start, CHUNK))
            size = stream.seek(0, 2)
        alone = len(self.chats) == 1 and not before.removeprefix(b"\xef\xbb\xbf").strip()
        if alone:
            return 0, size
        return self.chat.start, survey.end if survey.end is not None else self.chat.limit

    def _check_space(self, size: int, copied: CopiedFiles) -> None:
        free = shutil.disk_usage(self.package.data).free
        if size - copied.size() + SPACE_MARGIN > free:
            raise UsageError(
                f"the chat and its files have {size} bytes, but only {free} are free where the "
                "package is written; free some space or move the storage (FR-JOB-09)"
            )

    def _save_export(self, begin: int, end: int) -> None:
        def chunks() -> Iterator[bytes]:
            with self.file.open("rb") as stream:
                stream.seek(begin)
                left = end - begin
                while left > 0 and (data := stream.read(min(CHUNK, left))):
                    left -= len(data)
                    yield data

        self.package.save_file(EXPORT, chunks())
        self.package.register(EXPORT, "raw", "application/json")

    # --- files ------------------------------------------------------------------------------

    def _save_files(self, survey: Survey, begin: int, clock: Clock, copied: CopiedFiles) -> int:
        """Copy what the messages name, and write a line for each. Returns how many of those
        files the folder does not have."""
        lost: set[str] = set()
        seen: set[int] = set()
        emoji: set[str] = set()

        def rows() -> Iterator[bytes]:
            with self.file.open("rb") as stream:
                for offset, message in Messages(stream, self.chat):
                    number = message_number(message)
                    if number is None or number in seen:
                        continue
                    seen.add(number)
                    self._note_time(moment(message, clock))
                    for ref in files_of(message):
                        if ref.role == "emoji":
                            if ref.source in emoji:
                                continue
                            emoji.add(str(ref.source))
                        row = self._file_row(ref, copied)
                        if row["state"] == MISSING:
                            lost.add(str(ref.source))
                        line = {"message": number, "offset": offset - begin, **row}
                        yield json.dumps(line, ensure_ascii=False).encode() + b"\n"
                    if len(seen) % 500 == 0:
                        self.ctx.events.progress(
                            "import", done=len(seen), total=survey.messages, bytes_=self.bytes
                        )

        self.package.save_file(FILES, rows())
        self.package.register(FILES, "raw", "application/jsonl")
        survey.lost = len(lost)  # a file may have gone since the first look
        return len(lost)

    def _note_time(self, at: str | None) -> None:
        if at is not None:
            self.first = min(self.first or at, at)
            self.last = max(self.last or at, at)

    def _file_row(self, ref: FileRef, copied: CopiedFiles) -> Row:
        row: Row = {"role": ref.role}
        if ref.source is None:
            return {**row, "state": "skipped", "reason": ref.reason}
        row["source"] = ref.source
        known = copied.get(ref.source) or self._copy(ref, copied)
        if known is None:
            return {**row, "state": MISSING, "reason": MISSING}
        if ref.role == "media":
            self.saved += 1
        return {**row, "state": "saved", **known, "mime": mime_of(ref, ref.source)}

    def _copy(self, ref: FileRef, copied: CopiedFiles) -> Row | None:
        source = str(ref.source)
        path = packed_file(self.file.parent, source)
        if path is None:
            return None
        parts = str(safe_member_path(source)).split("/")
        local = copied.free_name("/".join(["files", *(safe_filename(part) for part in parts)]))
        try:
            stream = path.open("rb")
        except OSError:
            return None
        with stream:
            hashed = Hashing(stream)
            self.package.save_file(local, hashed.chunks())
        self.package.register(local, "file", mime_of(ref, source), sha256=hashed.sha256)
        self.bytes += hashed.size
        return copied.add(source, f"data/{local}", hashed.size, hashed.sha256)

    # --- what is written at the end ------------------------------------------------------------

    def _save_about(self, survey: Survey, begin: int, clock: Clock) -> None:
        doc = {
            "source": {
                "name": self.file.name,
                "bytes": self.file.stat().st_size,
                "sha256": sha256_file(self.file),
                "chats": len(self.chats),
                "offset": begin,
            },
            "chat": {
                "name": self.chat.name,
                "type": self.chat.type or None,
                "id": self.chat.number,
            },
            "old_numbers": survey.old_numbers,
            "timezone": self.opts.timezone,
            "utc_offsets": [
                {"from": at.isoformat(), "minutes": minutes} for at, minutes in clock.changes
            ],
            "damage": [at - begin for at in survey.damage[:LISTED_DAMAGE]],
        }
        text = json.dumps(doc, ensure_ascii=False, indent=2)
        self.package.save_file(IMPORT, [text.encode() + b"\n"])
        self.package.register(IMPORT, "raw", "application/json")

    def _output(self, survey: Survey, lost: int) -> RunOutput:
        def reader() -> CaptureReader:
            return CaptureReader.running(self.ctx, mask_url(self.candidate.canonical_url))

        reasons = Counter(survey.left_out)
        if lost:
            reasons[MISSING] = lost
        if survey.damage:
            reasons["damaged"] = len(survey.damage)
        notes = survey.problems()
        complete = not survey.damage and not lost
        chat = self.chat.info(old=survey.old_numbers)
        counts = {
            "channel": 1,
            "account": survey.accounts,
            "message": survey.messages,
            "media": self.saved,
        }
        return RunOutput(
            # read by the runner from the raw files above, after `run` has returned
            entities=TelegramDesktopNormalizer().normalize(reader()),
            checked=unsaved_files(reader()),
            stats={
                "entities": {kind: count for kind, count in sorted(counts.items()) if count},
                "messages": survey.messages,
                "media": self.saved,
                "bytes": self.bytes,
                "errors": lost + len(survey.damage),
            },
            coverage={
                "complete": complete,
                "chat": {
                    "type": self.chat.type or None,
                    "id": chat.id or None,
                },
                "messages": {"saved": survey.messages, "repeated": survey.repeated},
                **({"period": {"from": self.first, "to": self.last}} if self.first else {}),
                "media": {"saved": self.saved, "left_out": survey.left_out.total()},
                "skipped": [
                    {"reason": reason, "count": count} for reason, count in sorted(reasons.items())
                ],
                # an export may have only a period, and does not say so: nothing is gone
                # because it is not there
                "checked": [],
            },
            status="complete" if complete else "partial",
            message="; ".join(notes) or None,
        )


__all__ = [
    "ChooseChat",
    "DesktopImport",
    "ImportTelegramDesktop",
    "ImportTelegramDesktopOptions",
    "Survey",
    "choose",
    "line_of",
]
