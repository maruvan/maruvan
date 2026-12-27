"""What a look at the schedules queues, with a clock that the test turns (AC-26: FR-SCH-01…03,
FR-VER-08, FR-JOB-07, FR-NET-08, ADR-0050). Nothing is downloaded here: a run is a job that is
taken and settled, and the folder of its capture. Real runs are in ``test_schedule_run.py``."""

from __future__ import annotations

import datetime as dt
import json
import os
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import update

from maruvan_core import scheduler as scheduler_module
from maruvan_core.catalog import (
    Catalog,
    claim,
    enqueue,
    get_job,
    list_jobs,
    request_pause,
    request_resume,
    settle,
)
from maruvan_core.catalog.schedules import progress_of
from maruvan_core.catalog.schema import jobs
from maruvan_core.ids import new_ulid
from maruvan_core.package import delete_tree
from maruvan_core.schedule import Schedule
from maruvan_core.scheduler import (
    Scheduler,
    change_schedule,
    go_on,
    overview,
    pause,
    switch,
)
from maruvan_core.transfer import InvalidProject

UTC = dt.UTC
WORKER = "host:1"
START = dt.datetime(2026, 5, 4, 10, 0, tzinfo=UTC)  # a Monday
MINUTE, HOUR, DAY = dt.timedelta(minutes=1), dt.timedelta(hours=1), dt.timedelta(days=1)


def id_of(name: str) -> str:
    """The id of a project: the letters of its name, those that an id may have."""
    letters = "".join(c for c in name.upper() if c in "0123456789ABCDEFGHJKMNPQRSTVWXYZ")
    return f"prj_{letters:0>26}"


class Archive:
    """A storage, its catalog and a clock."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.catalog = Catalog.open(root)
        self.now = START
        self.scheduler = Scheduler(root, zone=UTC)

    def project(self, name: str, schedule: str | None) -> Path:
        folder = self.root / "collections" / "default" / "projects" / name
        folder.mkdir(parents=True, exist_ok=True)
        text = (
            f'maruvan: "1.3"\nkind: project\nid: {id_of(name)}\nname: {name}\n'
            f"title: {name.title()}\n"
            "description: A file.\ntarget:\n  url: https://example.org/report.pdf\n  type: file\n"
        )
        path = folder / "project.yaml"
        path.write_text(text + (f"schedule: {schedule}\n" if schedule else ""), encoding="utf-8")
        # the state of a file is its time and size: two edits of a test may share both
        changed = START.timestamp() - random.uniform(1000, 100_000)
        os.utime(path, (changed, changed))
        return folder

    def capture(
        self, folder: Path, moment: dt.datetime | None = None, parent: str | None = None
    ) -> str:
        """The folder of a capture, incremental with a ``parent``."""
        capture_id = f"cap_{new_ulid()}"
        stamp = (moment or self.now).strftime("%Y%m%dT%H%M%SZ")
        made = folder / "captures" / f"{stamp}-{capture_id}"
        made.mkdir(parents=True)
        told: dict[str, Any] = {"capture_id": capture_id, "mode": "full"}
        if parent is not None:
            told |= {"mode": "incremental", "parent_capture_id": parent}
        (made / "maruvan.json").write_text(json.dumps(told), encoding="utf-8")
        return capture_id

    def look(self) -> list[str]:
        """The projects that a look queued."""
        return [job["project"] for job in self.scheduler.tick(self.catalog, self.now)]

    def take(self, **more: Any) -> dict[str, Any] | None:
        return claim(self.catalog, WORKER, limit=9, at=self.now, **more)

    def end(self, job: dict[str, Any], code: int = 0, **more: Any) -> dict[str, Any]:
        done = settle(
            self.catalog,
            job["job_id"],
            WORKER,
            exit_code=code,
            message=None,
            at=self.now,
            **more,
        )
        assert done is not None
        return done

    def run(self, folder: Path) -> dict[str, Any]:
        """Take the next job and finish it with a capture."""
        job = self.take()
        assert job is not None and job["project"] == folder.name
        self.capture(folder)
        return self.end(job)

    def jobs(self, name: str) -> list[dict[str, Any]]:
        """The jobs of a project, the oldest first."""
        found = [j for j in list_jobs(self.catalog, limit=500) if j["project"] == name]
        return found[::-1]

    def next_run(self, name: str) -> str | None:
        [item] = [
            i for i in overview(self.catalog, self.root, self.now, UTC) if i["project"] == name
        ]
        return item["next_run_at"]


@pytest.fixture
def archive(tmp_path: Path) -> Iterator[Archive]:
    made = Archive(tmp_path / "storage")
    yield made
    made.catalog.close()


# --- in time ------------------------------------------------------------------------------


def test_ac_26_a_project_runs_at_once_and_then_by_its_interval(archive: Archive) -> None:
    folder = archive.project("report", "{every: 1d}")
    archive.project("quiet", None)
    assert archive.next_run("report") == "2026-05-04T10:00:00Z"
    assert archive.look() == ["report"]
    [job] = archive.jobs("report")
    assert job["origin"] == "schedule" and job["state"] == "queued" and job["priority"] < 0
    assert job["options"] == {"target": str((folder / "project.yaml").resolve())}
    assert archive.look() == []  # once
    archive.run(folder)

    archive.now += 23 * HOUR + 59 * MINUTE
    assert archive.look() == [] and archive.next_run("report") == "2026-05-05T10:00:00Z"
    archive.now += 7 * MINUTE  # the look comes late
    assert archive.look() == ["report"]
    archive.run(folder)
    assert archive.next_run("report") == "2026-05-06T10:00:00Z"  # and that moves nothing


def test_an_interval_counts_from_the_last_capture(archive: Archive) -> None:
    """Whoever made it: a schedule that is added later does not save the same again at once."""
    folder = archive.project("report", "{every: 1d}")
    archive.capture(folder, START - 5 * HOUR)
    assert archive.look() == [] and archive.next_run("report") == "2026-05-05T05:00:00Z"
    old = archive.project("old", "{every: 1d}")
    archive.capture(old, START - 9 * DAY)
    assert archive.look() == ["old"]


def test_cron_waits_for_its_time(archive: Archive) -> None:
    folder = archive.project("report", "{cron: '30 10 * * *'}")
    assert archive.look() == []
    archive.now += 30 * MINUTE
    assert archive.look() == ["report"]
    archive.run(folder)
    assert archive.next_run("report") == "2026-05-05T10:30:00Z"


def test_ac_26_missed_runs_are_made_up_for_by_one(archive: Archive) -> None:
    """FR-SCH-03: the computer was off for ten days."""
    kept = archive.project("kept", "{every: 1d}")
    left = archive.project("left", "{every: 1d, catch_up: false}")
    assert sorted(archive.look()) == ["kept", "left"]
    while (job := archive.take()) is not None:
        archive.capture(archive.root / "collections/default/projects" / job["project"])
        archive.end(job)

    archive.now += 10 * DAY + 5 * HOUR
    archive.scheduler = Scheduler(archive.root, zone=UTC)  # another process
    assert archive.look() == ["kept"]
    archive.run(kept)
    assert archive.look() == []
    assert archive.next_run("kept") == archive.next_run("left") == "2026-05-15T10:00:00Z"
    assert len(archive.jobs("kept")) == 2 and len(archive.jobs("left")) == 1
    [note] = [
        i["note"]
        for i in overview(archive.catalog, archive.root, archive.now, UTC)
        if i["project"] == "left"
    ]
    assert note == "skipped: the run of 2026-05-05T10:00:00Z was missed"

    archive.now = START + 11 * DAY + 20 * MINUTE  # a little late is not missed
    assert sorted(archive.look()) == ["kept", "left"]
    assert left.is_dir()


# --- the window ---------------------------------------------------------------------------

NIGHT = "window: {start: '22:00', end: '06:00'}"


def test_ac_26_a_run_that_is_due_waits_for_the_window(archive: Archive) -> None:
    folder = archive.project("report", f"{{every: 6h, {NIGHT}}}")
    assert archive.look() == [] and archive.next_run("report") == "2026-05-04T22:00:00Z"
    archive.now = START.replace(hour=21, minute=59)
    assert archive.look() == []
    archive.now += MINUTE
    assert archive.look() == ["report"]
    archive.run(folder)
    assert archive.look() == []  # what was due at 16:00 and at 22:00 is one run
    archive.now += 6 * HOUR
    assert archive.look() == ["report"]


def test_a_late_job_waits_for_the_next_window(archive: Archive) -> None:
    folder = archive.project("report", f"{{every: 1d, {NIGHT}}}")
    archive.now = START.replace(hour=23)
    assert archive.look() == ["report"]
    archive.now = START + DAY  # its turn did not come at night
    assert archive.take() is None
    assert archive.look() == []
    [job] = archive.jobs("report")
    assert job["state"] == "queued" and job["not_before"] == "2026-05-05T22:00:00Z"
    assert job["not_after"] == "2026-05-06T06:00:00Z" and "window closed" in job["message"]
    archive.now = START.replace(day=5, hour=22, minute=1)
    assert archive.look() == []  # it is this one that runs, not a second
    archive.run(folder)
    assert len(archive.jobs("report")) == 1

    # a late job of a project whose schedule is gone does not wait for ever
    archive.now = START.replace(day=6, hour=23)
    assert archive.look() == ["report"]
    archive.project("report", None)
    archive.now += DAY / 2
    archive.look()
    assert archive.jobs("report")[-1]["state"] == "cancelled"


# --- one at a time ------------------------------------------------------------------------


def test_ac_26_captures_of_one_project_never_run_together(archive: Archive) -> None:
    folder = archive.project("report", "{every: 1h}")
    archive.look()
    job = archive.take()
    assert job is not None
    archive.now += 2 * HOUR
    assert archive.look() == []  # it still runs
    [item] = overview(archive.catalog, archive.root, archive.now, UTC)
    assert item["note"] == f"skipped: job {job['job_id']} is running"
    assert item["next_run_at"] == "2026-05-04T13:00:00Z"
    archive.capture(folder)
    archive.end(job)
    assert archive.look() == []  # the run that was skipped does not come back
    archive.now += HOUR
    assert archive.look() == ["report"]
    [item] = overview(archive.catalog, archive.root, archive.now, UTC)
    assert item["note"] is None


def test_a_paused_job_holds_the_schedule_and_one_that_waits_for_a_limit_does_not(
    archive: Archive,
) -> None:
    archive.project("report", "{every: 1h}")
    archive.look()
    job = archive.take()
    assert job is not None
    request_pause(archive.catalog, job["job_id"])
    assert archive.end(job, 130)["state"] == "paused"
    archive.now += HOUR
    assert archive.look() == []  # what the user paused stays so
    resumed = request_resume(archive.catalog, job["job_id"], archive.root)
    # a job of the user from now on, not one of the schedule
    assert resumed["origin"] == "queue" and resumed["not_before"] is None

    with archive.catalog.write() as conn:
        conn.execute(update(jobs).values(state="awaiting_input"))
    archive.now += HOUR
    assert archive.look() == ["report"]


def test_what_the_user_queues_goes_first_and_takes_the_place(archive: Archive) -> None:
    for name in ("one", "two"):
        archive.project(name, "{every: 1d}")
    assert len(archive.look()) == 2
    [waiting] = archive.jobs("two")

    def queue(name: str) -> dict[str, Any]:
        return enqueue(
            archive.catalog,
            project_id=id_of(name),
            project_name=name,
            collection="default",
            options={"target": f"/nowhere/{name}.yaml", "fresh": True},
        )

    mine, other = queue("two"), queue("three")
    replaced = get_job(archive.catalog, waiting["job_id"])
    assert replaced["state"] == "cancelled" and mine["job_id"] in replaced["message"]
    order = [archive.take() for _ in range(3)]
    assert [job and job["project"] for job in order] == ["two", "three", "one"]
    assert other["origin"] == "queue"


def test_two_processes_that_look_at_once_queue_a_run_once(archive: Archive) -> None:
    folder = archive.project("report", "{every: 1d}")
    other = Scheduler(archive.root, zone=UTC)
    seen = progress_of(archive.catalog)
    assert archive.look() == ["report"]
    # the other one read the progress a moment before
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(scheduler_module, "progress_of", lambda catalog: seen)
        assert other.tick(archive.catalog, archive.now) == []
    archive.run(folder)
    assert other.tick(archive.catalog, archive.now) == []
    assert len(archive.jobs("report")) == 1


# --- the mode -----------------------------------------------------------------------------


def test_fr_sch_02_a_full_capture_comes_after_so_many_incremental_ones(archive: Archive) -> None:
    folder = archive.project("report", "{every: 1d, mode: incremental, full_after: 2}")
    parent, modes = None, []
    for _ in range(7):
        assert archive.look() == ["report"]
        job = archive.take()
        assert job is not None
        modes.append(job["options"]["mode"])
        # `maruvan run --incremental` makes a full one when there is nothing to stand on
        wanted = parent if modes[-1] == "incremental" else None
        parent = archive.capture(folder, parent=wanted)
        archive.end(job)
        archive.now += DAY
    assert modes == ["incremental"] * 3 + ["full", "incremental", "incremental", "full"]


# --- errors -------------------------------------------------------------------------------


def test_fr_job_07_a_scheduled_run_tries_a_broken_network_again(archive: Archive) -> None:
    archive.project("report", "{every: 1d}")
    archive.look()
    waits = []
    for _ in range(2):
        job = archive.take()
        assert job is not None
        again = archive.end(job, 9, error_class="network")
        assert again["state"] == "queued" and archive.take() is None
        moment = dt.datetime.fromisoformat(again["not_before"])
        waits.append((moment - archive.now).total_seconds())
        archive.now = moment
    assert waits == [60, 600]
    job = archive.take()
    assert job is not None and job["attempts"] == 3
    assert archive.end(job, 9, error_class="network")["state"] == "failed"
    archive.now = START + DAY
    assert archive.look() == ["report"]  # the schedule goes on
    job = archive.take()
    assert job is not None
    assert archive.end(job, 5, error_class="invalid")["state"] == "failed"  # no use to repeat


def test_fr_net_08_without_a_network_a_job_waits_for_it(archive: Archive) -> None:
    job = enqueue(
        archive.catalog,
        project_id=id_of("mine"),
        project_name="mine",
        collection="default",
        options={"target": "/nowhere"},
    )
    assert archive.take(only=lambda options: False) is None
    for _ in range(5):  # as often as it takes: these are no attempts
        taken = archive.take()
        assert taken is not None and taken["attempts"] == 1
        back = archive.end(taken, 9, error_class="unreachable", offline=True)
        assert back["state"] == "queued" and "no network" in back["message"]
    taken = archive.take()
    assert taken is not None and taken["job_id"] == job["job_id"]
    # with a network, the user sees at once that their own job failed
    assert archive.end(taken, 9, error_class="unreachable")["state"] == "failed"


# --- changes ------------------------------------------------------------------------------


def test_another_time_starts_the_count_again_and_another_window_does_not(archive: Archive) -> None:
    folder = archive.project("report", "{every: 1d}")
    archive.look()
    archive.run(folder)
    archive.now += 3 * HOUR
    change_schedule(folder, {"every": "1d", "window": {"start": "09:00", "end": "17:00"}})
    archive.look()
    assert archive.next_run("report") == "2026-05-05T10:00:00Z"
    change_schedule(folder, {"every": "2h"})
    assert archive.look() == ["report"]  # two hours after the last capture was an hour ago
    change_schedule(folder, None)
    archive.look()
    assert progress_of(archive.catalog) == {}


def test_a_schedule_that_cannot_be_is_not_written(archive: Archive) -> None:
    folder = archive.project("report", "{every: 1d}")
    before = (folder / "project.yaml").read_bytes()
    for section in ({"cron": "0 25 * * *"}, {"every": "soon"}, {"every": "1d", "sometimes": True}):
        with pytest.raises(InvalidProject):
            change_schedule(folder, section)
    assert (folder / "project.yaml").read_bytes() == before


def test_a_pause_holds_and_what_was_due_meanwhile_is_not_missed(archive: Archive) -> None:
    folder = archive.project("report", "{cron: '0 12 * * *'}")
    archive.look()
    pause(folder)
    archive.now += 3 * DAY
    assert archive.look() == [] and archive.next_run("report") is None
    switch(archive.catalog, folder, paused=False)
    assert archive.look() == [] and archive.next_run("report") == "2026-05-07T12:00:00Z"

    # also when nobody looked during the pause
    switch(archive.catalog, folder, paused=True)
    archive.now += 3 * DAY
    go_on(archive.catalog, folder)
    assert archive.look() == [] and archive.next_run("report") == "2026-05-10T12:00:00Z"
    before = progress_of(archive.catalog)
    go_on(archive.catalog, folder)  # it is not paused: the count goes on
    assert progress_of(archive.catalog) == before


def test_a_clock_that_was_wrong_does_not_stop_a_schedule(archive: Archive) -> None:
    folder = archive.project("report", "{every: 1d}")
    archive.now = START + 3000 * DAY
    assert archive.look() == ["report"]
    job = archive.take()
    assert job is not None
    archive.end(job)
    archive.now = START  # the clock is right again
    assert archive.look() == []
    archive.now += DAY
    assert archive.look() == ["report"]
    assert folder.is_dir()


def test_a_broken_project_is_named_and_the_others_run(
    archive: Archive, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive.project("wrong", "{cron: '0 25 * * *'}")
    (archive.project("torn", "{every: 1d}") / "project.yaml").write_text(
        "schedule: [not a project\n", encoding="utf-8"
    )
    locked = archive.project("locked", "{every: 1d}")
    archive.project("good", "{every: 1d}")
    real = scheduler_module.capture_dirs

    def capture_dirs(folder: Path) -> list[Path]:
        if folder == locked:
            raise PermissionError(13, "not yours", str(folder))
        return real(folder)

    monkeypatch.setattr(scheduler_module, "capture_dirs", capture_dirs)
    assert archive.look() == ["good"]
    problems = archive.scheduler.problems
    assert set(problems) == {"default/wrong", "default/torn", "default/locked"}
    assert (
        "schedule.cron" in problems["default/wrong"] and "not yours" in problems["default/locked"]
    )
    listed = overview(archive.catalog, archive.root, archive.now, UTC)
    assert [i["project"] for i in listed if i["problem"] is None] == ["good"]
    assert all(i["next_run_at"] is None for i in listed if i["problem"])


def test_a_project_that_goes_and_comes_back_starts_to_count_again(archive: Archive) -> None:
    folder = archive.project("report", "{every: 1d}")
    archive.look()
    delete_tree(folder)
    archive.look()
    assert progress_of(archive.catalog) == {}


# --- how often it looks -------------------------------------------------------------------


def test_it_looks_every_minute_or_when_a_run_is_due(archive: Archive) -> None:
    folder = archive.project("report", "{cron: '0,30 * * * *'}")
    scheduler, now = archive.scheduler, START + 30 * dt.timedelta(seconds=1)
    assert scheduler.due(now)
    scheduler.tick(archive.catalog, now)
    second = dt.timedelta(seconds=1)
    assert not scheduler.due(now + 59 * second) and scheduler.due(now + MINUTE)
    scheduler.hurry()
    assert scheduler.due(now + second)
    now = START.replace(minute=29, second=50)
    scheduler.tick(archive.catalog, now)
    assert not scheduler.due(now + 9 * second) and scheduler.due(now + 10 * second)
    assert scheduler.due(now - HOUR)  # the clock was put back
    assert folder.is_dir()


def test_a_file_that_is_being_written_is_left_alone(archive: Archive) -> None:
    folder = archive.project("report", "{every: 1d}")
    path, seconds = folder / "project.yaml", archive.now.timestamp()
    patient = Scheduler(archive.root, zone=UTC, settled=5)
    os.utime(path, (seconds - 2, seconds - 2))
    assert patient.tick(archive.catalog, archive.now) == []
    later = archive.now + 4 * dt.timedelta(seconds=1)
    assert len(patient.tick(archive.catalog, later)) == 1


# --- a long life --------------------------------------------------------------------------


def test_ac_26_a_year_of_random_schedules(tmp_path: Path) -> None:
    """The rules together, over random schedules, computers that are off and runs that take
    long: every run starts in its window, none before its time, never two at once, and after
    a pause of the computer there is one."""
    chance = random.Random(26)
    for number in range(5):
        archive = Archive(tmp_path / str(number))
        every = chance.choice(["7h", "1d", "3d", "1w", "1mo"])
        hours = chance.choice([None, ("22:00", "06:00"), ("08:00", "19:30")])
        section: dict[str, Any] = {"every": every}
        if hours is not None:
            section["window"] = {"start": hours[0], "end": hours[1]}
        folder = archive.project("report", json.dumps(section))
        schedule = Schedule.read(section)
        starts: list[dt.datetime] = []
        running: tuple[dict[str, Any], dt.datetime] | None = None
        since = None
        while archive.now < START + 150 * DAY:
            archive.now += chance.choice([MINUTE * 10, HOUR, HOUR * 3])
            if chance.random() < 0.02:  # the computer is off
                archive.now += chance.uniform(0.5, 20) * DAY
            if running is not None and archive.now >= running[1]:
                archive.capture(folder, running[1])
                archive.end(running[0])
                running = None
            archive.look()
            job = archive.take()
            if job is None:
                continue
            assert running is None
            assert schedule.may_start(archive.now, UTC)
            if starts and since is not None:
                # not before the time that follows the one of the last run
                assert archive.now >= schedule.next_after(starts[-1], since, UTC)
            since = progress_of(archive.catalog)[id_of("report")].since
            starts.append(archive.now)
            running = (job, archive.now + chance.uniform(0.01, 30) * HOUR)
        assert len(starts) >= 4, (every, hours)
        assert len(archive.jobs("report")) - len(starts) in (0, 1)  # one may wait in the queue
        archive.catalog.close()
