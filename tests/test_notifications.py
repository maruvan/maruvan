"""What the user is told without having asked (FR-SCH-04, FR-STO-16, ADR-0051): the rules of a
project, what becomes a notification and what does not, and the list. Real runs of a worker are
in ``test_notifications_run.py``."""

from __future__ import annotations

import datetime as dt
import random
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import insert, select, update

from history_fixture import listing
from maruvan_core import notify as notify_module
from maruvan_core import runner as runner_module
from maruvan_core.catalog import (
    Catalog,
    claim,
    count_unread,
    enqueue,
    forget_project,
    page_notifications,
    read_notifications,
    rebuild,
    rebuild_changes,
    record_changes,
    request_resume,
    sync_project,
)
from maruvan_core.catalog.checks import record_check
from maruvan_core.catalog.db import utc_now
from maruvan_core.catalog.notifications import GRACE, Found, tell_changes
from maruvan_core.catalog.schema import captures, jobs, notifications, projects
from maruvan_core.compare import compare_captures
from maruvan_core.errors import MaruvanError, UsageError
from maruvan_core.ids import id_after
from maruvan_core.notify import Rules, change_rules, set_rules, stored_rules
from maruvan_core.project import Problem, parse_project_text, validate_project
from maruvan_core.storage import Storage
from maruvan_core.textdiff import difference
from maruvan_core.transfer import InvalidProject
from test_history_run import Site, id_of, site  # noqa: F401
from test_scheduler import DAY, Archive, archive  # noqa: F401
from test_scheduler import id_of as id_of_project

PROJECT = """\
maruvan: "1.0"
kind: project
name: board
title: Board   # what it is called
description: Test.
target:
  url: https://example.org/
strategy:
  id: web.site.http
"""
ANY = "{new: 1, changed: 1, gone: 1}"


def told(storage: Path, **options: Any) -> list[dict[str, Any]]:
    """The notifications of a storage, the oldest first."""
    with Catalog.open(storage) as catalog:
        items, after, _ = page_notifications(catalog, limit=200, **options)
    assert after is None
    return items[::-1]


def problems_of(text: str) -> list[Problem]:
    return [p for p in validate_project(parse_project_text(text)) if "notify" in p.path]


# --- the rules of a project ---------------------------------------------------------------


def test_fr_sch_04_the_rules_of_a_project_file() -> None:
    def rules(more: str) -> Rules:
        text = PROJECT.replace("1.0", "1.3") + more
        assert problems_of(text) == []
        return Rules.of(parse_project_text(text).data)

    assert rules("") == Rules()  # it runs when the user is there
    assert rules("schedule: {every: 1d}\n") == Rules(new=1, changed=1, gone=1)
    assert rules("schedule: {every: 1d}\nnotify: {gone: 3}\n") == Rules(gone=3)
    assert rules("notify: {changed: 2, text: 20%, failed: false}\n") == Rules(
        changed=2, text=20, failed=False
    )
    assert rules("notify: {x-note: mine}\n") == Rules()


@pytest.mark.parametrize(
    "section",
    [
        "{new: 0}",
        "{new: true}",
        "{changed: 1, text: 0.2}",
        "{changed: 1, text: 101%}",
        "{changed: 1, text: 0%}",
        "{changed: 1, text: 20}",
        "{old: 1}",
    ],
)
def test_fr_sch_04_wrong_rules_are_refused(section: str) -> None:
    found = problems_of(PROJECT.replace("1.0", "1.3") + f"notify: {section}\n")
    assert [p.severity for p in found] == ["error"]


def test_the_rules_need_the_format_1_3_and_something_to_count() -> None:
    [problem] = problems_of(PROJECT + "notify: {new: 1}\n")
    assert problem.severity == "error" and 'write maruvan: "1.3"' in problem.message
    assert problem.line == 10
    [problem] = problems_of(PROJECT.replace("1.0", "1.3") + "notify: {new: 1, text: 5%}\n")
    assert problem.severity == "warning" and problem.path == "notify.text"


def test_fr_prj_03_the_rules_are_written_into_the_file() -> None:
    text = set_rules(PROJECT, Rules(new=1, changed=5, text=20))
    assert 'maruvan: "1.3"' in text and "# what it is called" in text
    assert text.endswith("notify:\n  new: 1\n  changed: 5\n  text: 20%\n")
    assert Rules.of(parse_project_text(text).data) == Rules(new=1, changed=5, text=20)
    noted = text.replace("changed: 5", "changed: 5  # not every typo\n  x-mine: 1")
    changed = set_rules(noted, Rules(changed=5, failed=False))
    assert "changed: 5  # not every typo" in changed and "x-mine: 1" in changed
    assert "new:" not in changed and "text:" not in changed and "failed: false" in changed
    assert set_rules(text, None) == PROJECT.replace('"1.0"', '"1.3"')
    # one that says that nothing is told is not the same as none
    nothing = parse_project_text(set_rules(PROJECT + "schedule: {every: 1d}\n", Rules())).data
    assert Rules.of(nothing) == Rules()


def test_the_rules_of_a_stored_project(site: Site) -> None:  # noqa: F811
    site.run()
    assert stored_rules(site.directory) == (Rules(), False)
    assert change_rules(site.directory, Rules(gone=2)) == []
    assert stored_rules(site.directory) == (Rules(gone=2), True)
    [warning] = change_rules(site.directory, Rules(text=5))
    assert warning.path == "notify.text"
    with pytest.raises(InvalidProject):
        change_rules(site.directory, Rules(new=-1))
    assert stored_rules(site.directory) == (Rules(text=5), True)  # nothing was written
    change_rules(site.directory, None)
    assert stored_rules(site.directory) == (Rules(), False)


# --- what a capture found -----------------------------------------------------------------


def rule(site: Site, section: str) -> None:  # noqa: F811
    text = site.file.read_text(encoding="utf-8").replace('"1.0"', '"1.3"')
    kept = "".join(line for line in text.splitlines(True) if not line.startswith("notify"))
    site.file.write_text(kept + (f"notify: {section}\n" if section else ""), encoding="utf-8")
    if (site.directory / "project.yaml").exists():
        change_rules(site.directory, Rules.of(parse_project_text(site.file.read_text()).data))
        site.file.write_text((site.directory / "project.yaml").read_text(), encoding="utf-8")


def test_fr_sch_04_a_capture_tells_what_the_rules_name(site: Site) -> None:  # noqa: F811
    rule(site, "{new: 2, gone: 1}")
    site.run()
    assert told(site.storage) == []  # everything is new in a first capture, which is no news
    site.set(areas=[listing("page")], a="two", b="one", c="one", d="one")
    second = site.run()  # one new and one changed
    assert told(site.storage) == []
    site.set(areas=[listing("page")], a="two", b="one", c="one")
    third = site.run()
    [item] = told(site.storage)
    assert (item["kind"], item["capture_id"], item["before"]) == (
        "changes",
        id_of(third),
        id_of(second),
    )
    assert item["changes"] == third.changes and item["changes"]["gone"] == 1
    assert (item["project"], item["title"], item["collection"]) == ("board", "Board", "default")
    assert not item["read"] and item["job_id"] == third.job_id and item["counted"] is None
    site.run()  # nothing changed
    assert len(told(site.storage)) == 1
    # what no rule names is only in the whole list, the first capture is not
    whole = told(site.storage, every=True)
    assert [one["capture_id"] for one in whole] == [id_of(second), id_of(third)]
    assert [one["notification_id"] is None for one in whole] == [True, False]
    assert whole[0]["read"] and whole[0]["changes"]["changed"] == 1


def test_fr_sch_04_what_returned_is_new_and_what_is_missing_is_gone(site: Site) -> None:  # noqa: F811
    many = {f"p{number}": "one" for number in range(30)}
    rule(site, "{gone: 30}")
    site.set(areas=[listing("page")], **many)
    site.run()
    site.set(areas=[listing("page")], new="one")
    lost = site.run()
    assert lost.changes is not None and lost.changes["missing"] == 30
    rule(site, "{new: 30}")
    site.set(areas=[listing("page")], **many)
    site.set(areas=[listing("page")], **many)
    found = site.run()
    counts = [item["changes"] for item in told(site.storage)]
    # what was only missing is there again, which is no news
    assert counts == [lost.changes] and found.changes is not None
    assert found.changes["returned"] == 0


def test_fr_sch_04_small_changes_of_a_text_do_not_count(
    site: Site,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    words, other = (" ".join(f"{w}{n}" for n in range(20)) for w in ("word", "thing"))
    rule(site, "{changed: 2, text: 20%}")
    site.set(a=words, b=words, c=words)
    site.run()
    site.set(a=f"{words} more", b=words.replace("word1 ", "one "), c=other)
    assert site.run().changes == {"new": 0, "changed": 3, "gone": 0, "returned": 0, "missing": 0}
    assert told(site.storage) == []  # only one of the three is large
    site.set(a="all new", b="all new", c=f"{other} more")
    site.run()
    [item] = told(site.storage)
    assert item["changes"]["changed"] == 3 and item["counted"] == 2

    # what there is no time to compare counts
    monkeypatch.setattr(notify_module, "TEXT_SECONDS", -1.0)
    monkeypatch.setattr(notify_module, "TEXTS_AT_ONCE", 1)
    site.set(a="all new.", b="all new.", c=other)
    site.run()
    assert [item["counted"] for item in told(site.storage)][1:] in ([2], [3])

    # and so does everything when the texts cannot be read
    def broken(*args: Any, **more: Any) -> Any:
        raise MaruvanError("the disk is tired")

    monkeypatch.setattr(notify_module, "compare_captures", broken)
    site.set(a="all new", b="all new", c=other)
    result = site.run()
    assert result.exit_code == 0 and "every change counts" in site.warnings()
    assert told(site.storage)[-1]["counted"] is None


def test_the_share_of_a_text_that_changed(site: Site) -> None:  # noqa: F811
    assert difference("a b c d", "a b c d")[1] == 0 == difference("a b\nc d", "a b c d")[1]
    assert difference("a b c d", "e f g")[1] == 1 == difference("", "a")[1]
    assert difference("a b c d", "a b c e")[1] == pytest.approx(2 / 8)
    assert difference("a b c", "a b c d")[1] == pytest.approx(1 / 7)
    draw = random.Random(4)
    for _ in range(200):
        a, b = (" ".join(draw.choices("abcdef", k=draw.randint(0, 12))) for _ in "ab")
        places, share = difference(a, b)
        assert 0 <= share <= 1 and (share == 0) == (a == b) == (places == [])
    site.run()
    site.set(a="one more", b="one", c="one")
    site.run()
    found = compare_captures(Storage(site.storage), site.directory, texts=True)
    assert found["items"][0]["text_share"] == pytest.approx(1 / 3, abs=1e-3)


def test_a_capture_is_told_once_and_later_if_its_run_was_stopped(
    site: Site,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule(site, ANY)
    site.run()
    site.set(a="two", b="one", c="one")
    with monkeypatch.context() as patch:

        def stopped(*args: Any, **more: Any) -> Any:
            raise KeyboardInterrupt

        patch.setattr(runner_module, "record_changes", stopped)
        second = site.run()
    assert told(site.storage) == []
    site.set(a="three", b="one", c="one")
    third = site.run()
    assert [item["capture_id"] for item in told(site.storage)] == [id_of(second), id_of(third)]
    site.run()
    assert len(told(site.storage)) == 2


def test_old_captures_are_no_news(site: Site) -> None:  # noqa: F811
    """After an update of Maruvan, a reindex, an import or a deletion the captures are counted
    again: nobody wants to hear of all of them."""
    rule(site, ANY)
    for text in ("one", "two", "three", "four"):
        site.set(a=text)
        site.run()
    assert len(told(site.storage)) == 3
    with Catalog.open(site.storage) as catalog:
        with catalog.write() as conn:
            conn.execute(notifications.delete())
        rebuild(catalog, site.storage)
        rebuild_changes(catalog, site.storage)
        record_changes(catalog, site.storage, site.directory)
    assert told(site.storage) == []
    assert len(told(site.storage, every=True)) == 3
    with Catalog.open(site.storage) as catalog, catalog.write() as conn:
        conn.execute(update(captures).values(changes_json=None))  # as version 0.4 left them
    site.set(a="five")
    last = site.run()
    assert [item["capture_id"] for item in told(site.storage)] == [id_of(last)]


# --- runs that failed ---------------------------------------------------------------------


def failing(archive: Archive, name: str, code: int = 1, **more: Any) -> dict[str, Any]:  # noqa: F811
    """The run of a schedule that ends with this exit code."""
    archive.now += DAY * 1.01
    assert name in archive.look()
    job = archive.take()
    assert job is not None
    return archive.end(job, code, **more)


def test_fr_sch_04_failed_runs_of_a_schedule_are_told(archive: Archive) -> None:  # noqa: F811
    folder = archive.project("board", "{every: 1d}")
    sync_project(archive.catalog, archive.root, folder)
    archive.look()
    archive.run(folder)
    assert told(archive.root) == []
    first = failing(archive, "board")
    [item] = told(archive.root)
    assert (item["kind"], item["job_id"], item["state"]) == ("failed", first["job_id"], "failed")
    assert item["times"] == 1 and item["changes"] is None and item["before"] is None
    # until it is read, one failure after another is one notification
    second = failing(archive, "board")
    [again] = told(archive.root)
    assert again["notification_id"] == item["notification_id"]
    assert (again["times"], again["job_id"]) == (2, second["job_id"])
    assert again["since"] == item["since"]
    read_notifications(archive.catalog, [item["notification_id"]])
    failing(archive, "board")
    assert [one["times"] for one in told(archive.root)] == [2, 1]
    archive.now += DAY
    archive.look()
    archive.run(folder)
    assert len(told(archive.root)) == 2


def test_a_failure_that_the_user_sees_or_that_passes_is_not_told(archive: Archive) -> None:  # noqa: F811
    folder = archive.project("board", "{every: 1d}")
    quiet = archive.project("quiet", "{every: 1d}\nnotify: {new: 1, failed: false}")
    for one in (folder, quiet):
        sync_project(archive.catalog, archive.root, one)

    def take(name: str) -> dict[str, Any]:
        job = archive.take(only=lambda options: name in Path(options["target"]).parts)
        assert job is not None
        return job

    assert sorted(archive.look()) == ["board", "quiet"]
    for _ in range(2):  # the network comes back in time
        job = take("board")
        assert archive.end(job, 9, error_class="unreachable")["state"] == "queued"
        archive.now += DAY / 24
    assert told(archive.root) == []
    assert archive.end(take("board"), 9, error_class="unreachable")["state"] == "failed"
    [item] = told(archive.root)
    assert item["project"] == "board"
    job = take("quiet")
    assert job["options"]["quiet"] and archive.end(job, 1)["state"] == "failed"
    asked = {"target": str(folder / "project.yaml")}  # by the user, who looks at it
    about = {"project_id": id_of_project("board"), "project_name": "board"}
    enqueue(archive.catalog, **about, collection="default", options=asked)
    assert archive.end(take("board"), 1)["state"] == "failed"
    assert len(told(archive.root)) == 1


def test_a_run_that_waits_for_the_user_is_told_until_it_goes_on(archive: Archive) -> None:  # noqa: F811
    folder = archive.project("board", "{every: 1d}")
    sync_project(archive.catalog, archive.root, folder)
    archive.look()
    job = archive.take()
    assert job is not None
    with archive.catalog.write() as conn:  # as the run itself ends its job (FR-JOB-16)
        ended = {"state": "awaiting_input", "message": "the limit max_pages=5", "exit_code": 3}
        ended |= {"finished_at": utc_now(), "lease_owner": None, "lease_expires_at": None}
        conn.execute(update(jobs).where(jobs.c.id == job["job_id"]).values(**ended))
    assert told(archive.root) == []  # the worker says when it is over
    archive.end(job, 3)
    archive.end(job, 3)
    [item] = told(archive.root)
    assert item["state"] == "awaiting_input" and "max_pages" in item["message"]
    request_resume(archive.catalog, job["job_id"], archive.root)
    [item] = told(archive.root)
    assert item["read"] and count_unread(archive.catalog) == 0


def test_a_failure_without_its_worker_is_told_by_the_next(archive: Archive) -> None:  # noqa: F811
    folder = archive.project("board", "{every: 1d}")
    sync_project(archive.catalog, archive.root, folder)
    archive.look()
    job = archive.take()
    assert job is not None
    for age, count in ((GRACE / 2, 0), (GRACE * 2, 1)):
        with archive.catalog.write() as conn:
            ended = {"state": "failed", "finished_at": utc_now() - age, "lease_owner": None}
            conn.execute(update(jobs).where(jobs.c.id == job["job_id"]).values(**ended))
        for _ in range(2):
            assert claim(archive.catalog, "host:2", limit=1) is None
            assert len(told(archive.root)) == count


# --- damage -------------------------------------------------------------------------------


def test_fr_sto_16_damage_is_told_once(site: Site) -> None:  # noqa: F811
    result = site.run()
    assert result.capture_dir is not None
    path = str(result.capture_dir.relative_to(site.storage))
    bad = {"kind": "changed", "path": "data/a", "message": "the checksum differs"}

    def check(*problems: dict[str, Any]) -> list[dict[str, Any]]:
        with Catalog.open(site.storage) as catalog:
            record_check(catalog, id_of(result), path, files=1, size=1, problems=problems)
        return told(site.storage)

    assert check() == []
    [item] = check(bad, bad)
    assert (item["kind"], item["capture_id"]) == ("damaged", id_of(result))
    assert item["message"] == "changed: data/a: the checksum differs (and 1 more)"
    assert len(check(bad)) == 1  # it is still damaged
    assert len(check()) == 1  # the files were restored
    assert len(check(bad)) == 2


# --- the list -----------------------------------------------------------------------------


def test_the_list_in_pages_is_the_whole_list(tmp_path: Path) -> None:
    """Against a plain sort of random captures and notifications, many of the same second."""
    draw = random.Random(7)
    start = dt.datetime(2026, 5, 1, tzinfo=dt.UTC)
    with Catalog.open(tmp_path) as catalog:
        expected: list[tuple[dt.datetime, str, bool, str]] = []
        with catalog.write() as conn:
            conn.exec_driver_sql(
                "INSERT INTO collections (id, slug, created_at) "
                "VALUES ('default', 'default', '2026-01-01 00:00:00')"
            )
            for project in ("prj_a", "prj_b"):
                conn.execute(
                    insert(projects).values(
                        id=project,
                        collection_id="default",
                        name=project,
                        file_path=f"{project}/project.yaml",
                        file_sha256="",
                        updated_at=start,
                    )
                )
            for number in range(120):
                at = start + dt.timedelta(seconds=draw.randint(1, 40))
                project = draw.choice(("prj_a", "prj_b"))
                capture = f"cap_{number:03}"
                changes = draw.choice((None, {"new": 0}, {"new": 1}))
                conn.execute(
                    insert(captures).values(
                        id=capture,
                        project_id=project,
                        status="complete",
                        package_path=capture,
                        started_at=start if number < 2 else at,
                        finished_at=at,
                        changes_json=changes,
                    )
                )
                if draw.random() < 0.4:
                    name = f"ntf_{number:03}"
                    read = draw.choice((None, at))
                    conn.execute(
                        insert(notifications).values(
                            id=name,
                            kind="changes",
                            project_id=project,
                            capture_id=capture,
                            counts_json={"new": 1},
                            times=1,
                            since=at,
                            created_at=at,
                            read_at=read,
                        )
                    )
                    expected.append((at, name, read is None, project))
                elif changes and changes["new"] and at > start:
                    expected.append((at, capture, False, project))
        for every, unread, project in (
            (True, False, None),
            (False, True, None),
            (False, False, "prj_a"),
            (True, False, "prj_b"),
        ):
            wanted = [
                name
                for _, name, new, of in sorted(expected, reverse=True)
                if (every or name.startswith("ntf"))
                and (new or not unread)
                and project in (None, of)
            ]
            for limit in (1, 7, 200):
                got: list[str] = []
                cursor = None
                while True:
                    page, cursor, _ = page_notifications(
                        catalog,
                        every=every,
                        unread=unread,
                        project_id=project,
                        limit=limit,
                        cursor=cursor,
                    )
                    got += [one["notification_id"] or one["capture_id"] for one in page]
                    if cursor is None:
                        break
                assert got == wanted
        with pytest.raises(UsageError):
            page_notifications(catalog, cursor="yesterday")
        with pytest.raises(UsageError):
            read_notifications(catalog, ["ntf_none"])
        assert read_notifications(catalog) == count_of(expected) and count_unread(catalog) == 0


def test_what_is_told_in_one_second_keeps_its_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run can tell of an earlier capture and of its own in one millisecond, when the ids have
    no order of their own. Here each new id is lower than the one before."""
    now = dt.datetime(2026, 5, 1, tzinfo=dt.UTC)
    made = iter(f"ntf_01JTMAY{char}{'Z' * 18}" for char in "YXWVT")
    monkeypatch.setattr("maruvan_core.catalog.notifications.utc_now", lambda: now)
    monkeypatch.setattr("maruvan_core.catalog.notifications.new_id", lambda _prefix: next(made))
    names = [f"cap_{number}" for number in range(5)]
    with Catalog.open(tmp_path) as catalog:
        with catalog.write() as conn:
            conn.exec_driver_sql(
                "INSERT INTO collections (id, slug, created_at) "
                "VALUES ('default', 'default', '2026-01-01 00:00:00')"
            )
            conn.execute(
                insert(projects).values(
                    id="prj_a",
                    collection_id="default",
                    name="board",
                    file_path="board/project.yaml",
                    file_sha256="",
                    updated_at=now,
                )
            )
            for number, name in enumerate(names):
                conn.execute(
                    insert(captures).values(
                        id=name,
                        project_id="prj_a",
                        status="complete",
                        package_path=name,
                        started_at=now - dt.timedelta(hours=5 - number),
                    )
                )
        with catalog.write() as conn:  # one run tells of three captures, the next of two
            for name in names[:3]:
                tell_changes(conn, "prj_a", Found(name, {"new": 1}))
        with catalog.write() as conn:
            for name in names[3:]:
                tell_changes(conn, "prj_a", Found(name, {"new": 1}))
        for limit in (1, 2, 3, 5):  # every page but the last ends between two of one second
            got: list[str] = []
            cursor = None
            while True:
                page, cursor, _ = page_notifications(catalog, limit=limit, cursor=cursor)
                assert {item["at"] for item in page} == {"2026-05-01T00:00:00Z"}
                got += [item["capture_id"] for item in page]
                if cursor is None:
                    break
            assert got == names[::-1]


def test_the_id_after_another() -> None:
    assert id_after("ntf_01JTMAY0000000000000000000") == "ntf_01JTMAY0000000000000000001"
    assert id_after("ntf_01JTMAY00000000000000000HZ") == "ntf_01JTMAY00000000000000000J0"
    assert id_after(f"ntf_01JTMAY{'Z' * 19}") == f"ntf_01JTMAZ{'0' * 19}"


def count_of(expected: list[tuple[dt.datetime, str, bool, str]]) -> int:
    return sum(new for _, _, new, _ in expected)


def test_a_project_in_the_trash_has_nothing_to_tell(site: Site) -> None:  # noqa: F811
    rule(site, ANY)
    site.run()
    site.set(a="two")
    result = site.run()
    with Catalog.open(site.storage) as catalog:
        assert count_unread(catalog) == 1
        with catalog.read() as conn:
            project_id = conn.execute(select(projects.c.id)).scalar_one()
        forget_project(catalog, project_id)
        assert count_unread(catalog) == 0 and page_notifications(catalog)[0] == []
        sync_project(catalog, site.storage, site.directory)  # restored
        assert count_unread(catalog) == 1
        with catalog.write() as conn:  # the capture alone was deleted
            conn.execute(captures.delete().where(captures.c.id == id_of(result)))
        [item] = page_notifications(catalog)[0]
        assert item["capture_id"] is None and item["before"] is None and item["changes"]["changed"]
