"""When a schedule is due: ``every``, ``cron`` and the window, on any clock (FR-SCH-01, ADR-0050).

Nothing here waits: every function gets the moment it is asked about."""

from __future__ import annotations

import datetime as dt
import random
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from maruvan_core.project import load_project, parse_project_text, validate_project
from maruvan_core.schedule import Every, Schedule, ScheduleError, set_schedule
from maruvan_strategies.file_http import FileHttp

BERLIN = ZoneInfo(
    "Europe/Berlin"
)  # 2026: forward on 29 March at 02:00, back on 25 October at 03:00
YEREVAN = ZoneInfo("Asia/Yerevan")  # never changes its clocks
UTC = dt.UTC


def at(text: str, zone: dt.tzinfo = UTC) -> dt.datetime:
    return dt.datetime.fromisoformat(text).replace(tzinfo=zone).astimezone(UTC)


def times(
    section: dict[str, Any], since: dt.datetime, count: int, zone: dt.tzinfo = UTC
) -> list[str]:
    """The next runs, as the clock on the wall shows them."""
    schedule, moment, found = Schedule.read(section), since, []
    for _ in range(count):
        moment = schedule.next_after(moment, since, zone)
        assert moment.tzinfo is UTC
        found.append(moment.astimezone(zone).strftime("%m-%d %H:%M"))
    return found


# --- every --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("every", "expected"),
    [
        ("90s", ["01-31 10:01", "01-31 10:03", "01-31 10:04"]),
        ("30m", ["01-31 10:30", "01-31 11:00", "01-31 11:30"]),
        ("6h", ["01-31 16:00", "01-31 22:00", "02-01 04:00"]),
        ("1d", ["02-01 10:00", "02-02 10:00", "02-03 10:00"]),
        ("2w", ["02-14 10:00", "02-28 10:00", "03-14 10:00"]),
        # the 31st is the last day of a shorter month, and the 31st again after it
        ("1mo", ["02-28 10:00", "03-31 10:00", "04-30 10:00"]),
        ("12mo", ["01-31 10:00", "01-31 10:00", "01-31 10:00"]),
    ],
)
def test_fr_sch_01_an_interval_counts_from_its_first_run(every: str, expected: list[str]) -> None:
    assert times({"every": every}, at("2026-01-31T10:00"), 3) == expected


def test_a_day_is_a_day_of_the_calendar_and_24_hours_are_not() -> None:
    since = at("2026-03-28T09:00", BERLIN)
    assert times({"every": "1d"}, since, 2, BERLIN) == ["03-29 09:00", "03-30 09:00"]
    assert times({"every": "24h"}, since, 2, BERLIN) == ["03-29 10:00", "03-30 10:00"]
    # a time that the change of the clocks leaves out comes an hour later, on that day only
    since = at("2026-03-28T02:30", BERLIN)
    assert times({"every": "1d"}, since, 2, BERLIN) == ["03-29 03:30", "03-30 02:30"]


def test_the_grid_of_an_interval_stays_whoever_asks_and_when() -> None:
    """A run that starts late moves none of those after it, in any zone, over years."""
    chance = random.Random(5)
    for _ in range(300):
        zone = chance.choice([BERLIN, YEREVAN, UTC])
        every = Every.parse(f"{chance.randint(1, 40)}{chance.choice(['h', 'd', 'w', 'mo'])}")
        since = at("2024-01-31T00:00") + dt.timedelta(minutes=chance.randint(0, 900_000))
        grid = [since]
        for _ in range(12):
            grid.append(every.next_after(grid[-1], since, zone))
        assert grid == sorted(set(grid))
        moment = since + dt.timedelta(
            seconds=chance.randint(0, int((grid[-1] - since).total_seconds()) - 1)
        )
        assert every.next_after(moment, since, zone) == min(one for one in grid if one > moment)


@pytest.mark.parametrize("every", ["0d", "30s", "1y", "d", "1 d", "-1d", "99999d", ""])
def test_an_interval_that_says_no_time_is_refused(every: str) -> None:
    with pytest.raises(ScheduleError) as refused:
        Schedule.read({"every": every})
    assert refused.value.field == "every"


# --- cron ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cron", "expected"),
    [
        ("0 3 * * *", ["01-31 03:00", "02-01 03:00"]),
        ("*/20 9-10 * * *", ["01-30 09:20", "01-30 09:40", "01-30 10:00", "01-30 10:20"]),
        ("5,50 9 * * *", ["01-30 09:05", "01-30 09:50", "01-31 09:05"]),
        ("0 0 1 * *", ["02-01 00:00", "03-01 00:00"]),
        ("0 12 * * mon-fri", ["01-30 12:00", "02-02 12:00", "02-03 12:00"]),
        ("0 12 * * 7", ["02-01 12:00", "02-08 12:00"]),
        ("0 12 * * 0", ["02-01 12:00", "02-08 12:00"]),
        ("0 12 * * fri-sun", ["01-30 12:00", "01-31 12:00", "02-01 12:00", "02-06 12:00"]),
        # crontab: with a day of the month and a day of the week, either is enough
        ("0 12 1 * mon", ["02-01 12:00", "02-02 12:00", "02-09 12:00"]),
        ("0 12 29 feb *", ["02-29 12:00", "02-29 12:00"]),
        ("30 8 31 JAN,dec *", ["01-31 08:30", "12-31 08:30"]),
    ],
)
def test_fr_sch_01_cron(cron: str, expected: list[str]) -> None:
    assert times({"cron": cron}, at("2026-01-30T09:00"), len(expected)) == expected


def test_cron_is_in_local_time_and_goes_over_the_change_of_the_clocks() -> None:
    since = at("2026-03-28T12:00", BERLIN)
    assert Schedule.read({"cron": "0 9 * * *"}).next_after(since, since, BERLIN) == at(
        "2026-03-29T07:00"
    )
    night = {"cron": "30 2 * * *"}
    assert times(night, since, 2, BERLIN) == ["03-29 03:30", "03-30 02:30"]  # no 02:30 that night
    since = at("2026-10-24T12:00", BERLIN)
    assert times(night, since, 2, BERLIN) == ["10-25 02:30", "10-26 02:30"]  # twice: runs once
    hourly = Schedule.read({"cron": "30 * * * *"})
    moment, found = at("2026-10-24T23:00"), []
    for _ in range(4):
        moment = hourly.next_after(moment, moment, BERLIN)
        found.append(moment.strftime("%H:%M"))
    assert found == ["23:30", "00:30", "01:30", "02:30"]  # every hour, also the repeated one


@pytest.mark.parametrize(
    ("cron", "words"),
    [
        ("0 3 * *", "five fields"),
        ("60 3 * * *", "the minute cannot be '60' (0-59)"),
        ("0 3 * * someday", "the day of the week cannot be 'someday'"),
        ("0 5-3 * * *", "goes backwards"),
        ("*/0 * * * *", "no step"),
        ("0 3 30 2 *", "no such day"),
        ("@daily", "five fields"),
    ],
)
def test_a_cron_that_says_no_time_is_refused(cron: str, words: str) -> None:
    with pytest.raises(ScheduleError) as refused:
        Schedule.read({"cron": cron})
    assert words in str(refused.value) and refused.value.field == "cron"


# --- the window ---------------------------------------------------------------------------


def test_fr_sch_01_the_window_says_when_a_run_may_start() -> None:
    night = Schedule.read({"every": "1d", "window": {"start": "22:00", "end": "06:00"}})
    noon, late, early = at("2026-05-01T12:00"), at("2026-05-01T23:00"), at("2026-05-02T05:59")
    assert [night.may_start(one, UTC) for one in (noon, late, early)] == [False, True, True]
    assert night.may_start(at("2026-05-01T22:00"), UTC)
    assert not night.may_start(at("2026-05-02T06:00"), UTC)
    assert night.opening(noon, UTC) == at("2026-05-01T22:00") and night.opening(late, UTC) == late
    assert night.closing(late, UTC) == night.closing(early, UTC) == at("2026-05-02T06:00")

    day = Schedule.read({"every": "1d", "window": {"start": "09:00", "end": "17:00"}})
    assert day.opening(at("2026-05-01T18:00"), UTC) == at("2026-05-02T09:00")
    assert day.opening(at("2026-05-01T18:00"), YEREVAN) == at("2026-05-02T05:00")

    always = Schedule.read({"every": "1d"})
    assert always.may_start(noon, UTC) and always.closing(noon, UTC) is None
    with pytest.raises(ScheduleError, match="empty"):
        Schedule.read({"every": "1d", "window": {"start": "09:00", "end": "09:00"}})


# --- in the project file ------------------------------------------------------------------

PROJECT = """\
maruvan: "1.0"
kind: project
name: report   # as in the archive
title: Annual report
description: A file.
target:
  url: https://example.org/report.pdf
  type: file
strategy:
  id: file.http
"""


def problems(text: str) -> list[tuple[str, str, str]]:
    strategies = {FileHttp.id: FileHttp}
    found = validate_project(parse_project_text(text), strategies)  # type: ignore[arg-type]
    return [(one.severity, one.path, one.message) for one in found]


@pytest.mark.parametrize(
    ("section", "severity", "path", "words"),
    [
        ("cron: '0 25 * * *'", "error", "schedule.cron", "the hour cannot be '25'"),
        ("every: 10s", "error", "schedule.every", "too often"),
        ("every: 1d\n  cron: '0 3 * * *'", "error", "schedule", ""),
        ("mode: full", "error", "schedule", ""),
        ("every: 1mo", "error", "schedule.every", "1.3"),
        ("every: 1d\n  mode: incremental", "warning", "schedule.mode", "file.http"),
        (
            "every: 1d\n  window: {start: '09:00', end: '09:00'}",
            "error",
            "schedule.window",
            "empty",
        ),
    ],
)
def test_a_wrong_schedule_is_a_problem_of_its_field(
    section: str, severity: str, path: str, words: str
) -> None:
    found = problems(PROJECT + f"schedule:\n  {section}\n")
    assert found and all(one[0] == severity for one in found), found
    assert any(one[1] == path and words in one[2] for one in found), found


def test_set_schedule_leaves_the_rest_of_the_file_alone() -> None:
    text = set_schedule(PROJECT, {"every": "1d", "window": {"start": "22:00", "end": "06:00"}})
    assert text.startswith(PROJECT)  # with its comment, and the format as it was
    assert 'start: "22:00"' in text  # YAML 1.1 takes 22:00 for a number
    assert problems(text) == []

    noted = text.replace("  every: 1d\n", "  every: 1d   # the owner agreed\n  x-who: me\n")
    changed = set_schedule(noted, {"every": "1d", "full_after": 5})
    assert "# the owner agreed" in changed and "x-who: me" in changed
    assert "window" not in changed and 'maruvan: "1.3"' in changed

    assert set_schedule(text, None) == PROJECT
    assert problems(set_schedule(PROJECT, {"every": "2mo"})) == []

    as_json = '{"maruvan": "1.0", "kind": "project", "name": "report"}'
    written = parse_project_text(set_schedule(as_json, {"window": {"start": "22:00"}})).data
    assert written["schedule"] == {"window": {"start": "22:00"}}


def test_the_example_of_the_specification_has_a_schedule(fixtures: Any) -> None:
    section = load_project(fixtures / "project-example.yaml").data["schedule"]
    assert Schedule.read(section).mode == "incremental"
