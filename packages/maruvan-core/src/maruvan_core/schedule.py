"""When a project runs by itself: the ``schedule`` section of a project (FR-SCH-01, ADR-0050).

``every`` counts from an earlier run: seconds, minutes and hours by the clock, days, weeks and
months by the calendar, so a daily run keeps its hour when the clocks change. ``cron`` has the
five fields of crontab. Both, and the ``window`` in which a run may start, are in the local
time of the computer that runs the project.

Nothing here knows of the catalog or of the clock: every function gets the moment it is asked
about, and the zone, which is that of the computer when it is ``None``. The moments that go in
and come out are in UTC. :mod:`.scheduler` decides with it what to start.
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from .project_edit import rewrite

FULL_AFTER = 30
"""Incremental captures in a row before a full one, when the project does not say it: a chain
that grows without an end is read ever slower, and one damaged capture spoils all after it."""
SHORTEST = dt.timedelta(minutes=1)
UNITS = {"s": "second", "m": "minute", "h": "hour", "d": "day", "w": "week", "mo": "month"}
_EVERY = re.compile(r"^([0-9]+)(s|m|h|d|w|mo)$")
_CLOCK = {"s": 1, "m": 60, "h": 3600}
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
_FAR = 9 * 366
"""Days to look ahead for a time of ``cron``: 29 February may be eight years away."""
FORMAT = "1.3"
"""The project format that added ``full_after`` and months."""


class ScheduleError(ValueError):
    """A schedule that says no time. ``field`` is the key of the section to blame."""

    def __init__(self, message: str, field: str) -> None:
        super().__init__(message)
        self.field = field


# --- every --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Every:
    count: int
    unit: str

    @classmethod
    def parse(cls, text: str) -> Every:
        match = _EVERY.match(text)
        if match is None:
            raise ScheduleError(f"not an interval: {text!r} (use 6h, 1d, 2w, 1mo)", "every")
        every = cls(int(match[1]), match[2])
        if every.count == 0 or (every.unit in _CLOCK and every._step < SHORTEST):
            raise ScheduleError(f"{text} is too often: the shortest interval is 1m", "every")
        if every.count > 10_000:
            raise ScheduleError(f"{text} is too long", "every")
        return every

    @property
    def _step(self) -> dt.timedelta:
        return dt.timedelta(seconds=self.count * _CLOCK[self.unit])

    def next_after(self, moment: dt.datetime, since: dt.datetime, zone: dt.tzinfo | None) -> Any:
        """The first time after ``moment`` on the grid that has ``since`` on it."""
        if self.unit in _CLOCK:
            return since + ((moment - since) // self._step + 1) * self._step
        start, now = _wall(since, zone), _wall(moment, zone)
        if self.unit == "mo":
            step = (now.year - start.year) * 12 + now.month - start.month
        else:
            step = (now.date() - start.date()).days // (7 if self.unit == "w" else 1)
        number = step // self.count - 1
        while (found := _moment(self._place(start, number), zone)) <= moment:
            number += 1
        return found

    def _place(self, start: dt.datetime, number: int) -> dt.datetime:
        if self.unit != "mo":
            days = number * self.count * (7 if self.unit == "w" else 1)
            return start + dt.timedelta(days=days)
        months = start.year * 12 + start.month - 1 + number * self.count
        year, month = months // 12, months % 12 + 1
        # the 31st is the last day of a shorter month, and the 31st again in the next one
        return start.replace(
            year=year, month=month, day=min(start.day, calendar.monthrange(year, month)[1])
        )


# --- cron ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Cron:
    minutes: tuple[int, ...]
    hours: tuple[int, ...]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    """0 is Sunday, as in crontab."""
    any_hour: bool
    any_day: bool
    any_weekday: bool

    @classmethod
    def parse(cls, text: str) -> Cron:
        fields = text.split()
        if len(fields) != 5:
            raise ScheduleError(
                f"cron needs five fields (minute, hour, day, month, day of the week): {text!r}",
                "cron",
            )
        minute, hour, day, month, weekday = fields
        weekdays = {number % 7 for number in _field(weekday, 0, 7, "day of the week", _DAYS)}
        return cls(
            tuple(sorted(_field(minute, 0, 59, "minute"))),
            tuple(sorted(_field(hour, 0, 23, "hour"))),
            frozenset(_field(day, 1, 31, "day")),
            frozenset(_field(month, 1, 12, "month", _MONTHS)),
            frozenset(weekdays),
            hour.startswith("*"),
            day.startswith("*"),
            weekday.startswith("*"),
        )

    def _on(self, day: dt.date) -> bool:
        if day.month not in self.months:
            return False
        by_date, by_weekday = day.day in self.days, day.isoweekday() % 7 in self.weekdays
        # crontab: when both are given, either is enough
        if self.any_day or self.any_weekday:
            return by_date and by_weekday
        return by_date or by_weekday

    def next_after(self, moment: dt.datetime, zone: dt.tzinfo | None) -> dt.datetime | None:
        """The first time after ``moment``; None when there is none, as on 30 February. A time
        that a change of the clocks leaves out is the one an hour later, and one that comes
        twice counts once, unless the job runs in every hour."""
        today = _wall(moment, zone)
        early = today - dt.timedelta(hours=3)
        for number in range(-1, _FAR):
            day = today.date() + dt.timedelta(days=number)
            if not self._on(day):
                continue
            times = (
                dt.datetime.combine(day, dt.time(h, m)) for h in self.hours for m in self.minutes
            )
            found = [
                time
                for wall in times
                if wall >= early
                for time in self._moments(wall, zone)
                if time > moment
            ]
            if found:
                return min(found)
        return None

    def _moments(self, wall: dt.datetime, zone: dt.tzinfo | None) -> list[dt.datetime]:
        first = _moment(wall, zone)
        if not self.any_hour:
            return [first]
        again = _moment(wall, zone, fold=1)
        return [first, again] if again != first and _wall(again, zone) == wall else [first]


def _field(text: str, low: int, high: int, name: str, names: tuple[str, ...] = ()) -> set[int]:
    """The numbers of one field: lists, ranges and steps, with the names of months and days."""

    def number(word: str) -> int:
        if word.lower() in names:
            return names.index(word.lower()) + low
        if not re.fullmatch(r"[0-9]{1,2}", word) or not low <= int(word) <= high:
            raise ScheduleError(f"the {name} cannot be {word!r} ({low}-{high})", "cron")
        return int(word)

    found: set[int] = set()
    for part in text.split(","):
        span, slash, step = part.partition("/")
        if slash and (not re.fullmatch(r"[0-9]{1,2}", step) or int(step) == 0):
            raise ScheduleError(f"{part!r} has no step: {name} takes */N or A-B/N", "cron")
        first, dash, last = span.partition("-")
        if span == "*":
            start, end = low, high
        elif dash:
            start, end = number(first), number(last)
            if name == "day of the week" and end == 0:
                end = 7  # fri-sun
            if start > end:
                raise ScheduleError(f"{span!r} goes backwards: {name} takes A-B", "cron")
        else:
            start = number(first)
            end = high if slash else start
        found.update(range(start, end + 1, int(step) if slash else 1))
    return found


# --- the window ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Window:
    """The hours in which a run may start; it may end after them. ``22:00``-``06:00`` goes over
    midnight."""

    start: dt.time
    end: dt.time

    @classmethod
    def parse(cls, start: str, end: str) -> Window:
        window = cls(dt.time.fromisoformat(start), dt.time.fromisoformat(end))
        if window.start == window.end:
            raise ScheduleError(f"the window {start}-{end} is empty", "window")
        return window

    def has(self, moment: dt.datetime, zone: dt.tzinfo | None) -> bool:
        time = _wall(moment, zone).time()
        if self.start < self.end:
            return self.start <= time < self.end
        return time >= self.start or time < self.end

    def opening(self, moment: dt.datetime, zone: dt.tzinfo | None) -> dt.datetime:
        """``moment`` when it is in the window, else the next time the window opens."""
        return moment if self.has(moment, zone) else self._next(self.start, moment, zone)

    def closing(self, moment: dt.datetime, zone: dt.tzinfo | None) -> dt.datetime:
        """When the window that has ``moment`` in it closes."""
        return self._next(self.end, moment, zone)

    @staticmethod
    def _next(time: dt.time, moment: dt.datetime, zone: dt.tzinfo | None) -> dt.datetime:
        day = _wall(moment, zone).date()
        while (found := _moment(dt.datetime.combine(day, time), zone)) <= moment:
            day += dt.timedelta(days=1)
        return found


# --- the section --------------------------------------------------------------------------


@dataclass(frozen=True)
class Schedule:
    """The ``schedule`` section of a project, read."""

    timing: str
    """``every 1d`` or ``cron 0 3 * * *``: another one starts the count again."""
    times: Every | Cron
    mode: str | None = None
    window: Window | None = None
    catch_up: bool = True
    full_after: int = FULL_AFTER

    @classmethod
    def read(cls, section: Mapping[str, Any]) -> Schedule:
        """``ScheduleError`` when the section, valid against the schema, says no time."""
        times: Every | Cron
        if section.get("every") is not None:
            text = str(section["every"])
            timing, times = f"every {text}", Every.parse(text)
        elif section.get("cron") is not None:
            text = " ".join(str(section["cron"]).split())
            timing, times = f"cron {text}", Cron.parse(text)
            if times.next_after(dt.datetime(2024, 1, 1, tzinfo=dt.UTC), dt.UTC) is None:
                raise ScheduleError(f"there is no such day: {text!r}", "cron")
        else:
            raise ScheduleError("schedule needs every or cron", "every")
        window = section.get("window")
        full_after = section.get("full_after")
        return cls(
            timing,
            times,
            mode=str(section["mode"]) if section.get("mode") else None,
            window=Window.parse(str(window["start"]), str(window["end"])) if window else None,
            catch_up=section.get("catch_up") is not False,
            full_after=FULL_AFTER if full_after is None else int(full_after),
        )

    def next_after(
        self, moment: dt.datetime, since: dt.datetime, zone: dt.tzinfo | None = None
    ) -> dt.datetime:
        """The first time after ``moment``, whatever the window says."""
        if isinstance(self.times, Every):
            found = self.times.next_after(moment, since, zone)
        else:
            found = self.times.next_after(moment, zone)
        assert isinstance(found, dt.datetime)  # read() refuses a cron that never comes
        return found

    def may_start(self, moment: dt.datetime, zone: dt.tzinfo | None = None) -> bool:
        return self.window is None or self.window.has(moment, zone)

    def opening(self, moment: dt.datetime, zone: dt.tzinfo | None = None) -> dt.datetime:
        """The first moment from ``moment`` on at which a run may start."""
        return moment if self.window is None else self.window.opening(moment, zone)

    def closing(self, moment: dt.datetime, zone: dt.tzinfo | None = None) -> dt.datetime | None:
        """Until when a run may start that may start at ``moment``."""
        return None if self.window is None else self.window.closing(moment, zone)


def set_schedule(text: str, wanted: Mapping[str, Any] | None) -> str:
    """The text of a project file with another ``schedule``, or without one. The version of the
    format goes up when the section needs it."""

    def change(data: Any) -> None:
        if wanted is None:
            data.pop("schedule", None)
            return
        section = dict(wanted)
        if not text.lstrip().startswith("{") and section.get("window"):
            # YAML 1.1, which other programs read, takes 22:00 for a number
            quoted = {k: DoubleQuotedScalarString(v) for k, v in section["window"].items()}
            section["window"] = quoted
        current = data.get("schedule")
        if not isinstance(current, dict):
            current = data["schedule"] = {}
        for key in [key for key in current if key not in section and not key.startswith("x-")]:
            del current[key]
        for key, value in section.items():
            if current.get(key) != value:
                current[key] = value
        needs = "full_after" in section or str(section.get("every") or "").endswith("mo")
        if needs and _version(data.get("maruvan")) < _version(FORMAT):
            data["maruvan"] = FORMAT

    return rewrite(text, change)


def _version(text: Any) -> tuple[int, ...]:
    return tuple(int(part) for part in str(text).split("."))


# --- moments ------------------------------------------------------------------------------


def _wall(moment: dt.datetime, zone: dt.tzinfo | None) -> dt.datetime:
    """What the clock on the wall shows at a moment."""
    return moment.astimezone(zone).replace(tzinfo=None, fold=0)


def _moment(wall: dt.datetime, zone: dt.tzinfo | None, fold: int = 0) -> dt.datetime:
    """When the clock on the wall shows a time. The first time, when it does so twice; for a
    time it never shows, the one as long after the change of the clocks."""
    return wall.replace(tzinfo=zone, fold=fold).astimezone(dt.UTC)
