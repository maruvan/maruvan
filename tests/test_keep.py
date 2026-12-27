"""Which captures of a project stay (FR-SCH-06, FR-VER-08, ADR-0052).

The rules are tried on made captures (``history_fixture.py``) and, at the end, in real runs of
``maruvan run``, ``maruvan worker`` and the MCP server."""

# ruff: noqa: F811 -- the fixtures of the other files are parameters here

from __future__ import annotations

import datetime as dt
import json
import random
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import anyio
import pytest
from mcp import Client

from history_fixture import Past, file, line, listing, page
from maruvan_cli.mcp.server import build_server
from maruvan_cli.serve import Interface
from maruvan_cli.serve.events import Hub
from maruvan_core import storage as storage_module
from maruvan_core.catalog import (
    AnnotationTarget,
    Catalog,
    add_annotation,
    record_check,
    sync_project,
)
from maruvan_core.chain import whole_entities
from maruvan_core.errors import ConflictError
from maruvan_core.exitcodes import ExitCode
from maruvan_core.export import capture_dirs, iter_entities
from maruvan_core.keep import KeepRules, Plan, expired_note, move_out, plan_captures, set_keep
from maruvan_core.location import StorageWatch
from maruvan_core.previous import Previous
from maruvan_core.project import load_project, parse_project_text, validate_project
from maruvan_core.rebuilt import entities_path
from maruvan_core.storage import Storage, read_id
from maruvan_core.trash import list_trash, restore
from test_mcp_server import answer, call, config, failing
from test_notifications_run import Source, source  # noqa: F401
from test_schedule_run import DAY, Clocked, cli, folder_of, write
from test_serve import ask

UTC = dt.UTC


@pytest.fixture
def past(tmp_path: Path) -> Past:
    return Past(tmp_path)


def plan(past: Past, zone: dt.tzinfo = UTC, **rules: Any) -> Plan:
    with Catalog.open(past.storage) as catalog:
        return plan_captures(
            catalog, Storage(past.storage), past.directory, KeepRules(**rules), zone=zone
        )


def stays(past: Past, **rules: Any) -> dict[str, list[str]]:
    """Why which captures stay."""
    found = plan(past, **rules)
    return {one.capture_id: list(one.reasons) for one in found.captures if one not in found.goes}


def mark(past: Past, capture_id: str, **fields: Any) -> None:
    path = past.folder(capture_id) / "maruvan.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **fields}), encoding="utf-8")


# --- the section --------------------------------------------------------------------------


def project(section: str, version: str = "1.3") -> str:
    return (
        f'maruvan: "{version}"\nkind: project\nname: report\ntitle: Report\ndescription: A site.\n'
        f"target:\n  url: https://example.org/\nkeep: {section}\n"
    )


def problems(text: str) -> list[tuple[str, str]]:
    return [(one.severity, one.path) for one in validate_project(parse_project_text(text))]


def test_the_section_of_a_project() -> None:
    text = project("{last: 5, daily: 30, weekly: all, only_copies: false}")
    assert problems(text) == []
    rules = KeepRules.of(parse_project_text(text).data)
    assert rules == KeepRules(last=5, daily=30, weekly="all", only_copies=False)
    assert rules.words() == "the last 5, one a day for 30 days, one a week"
    few = KeepRules(last=1, monthly=1, yearly="all")
    assert few.words() == (
        "the last one, one a month for 1 month, one a year, those with the last copy of something"
    )
    assert KeepRules.of({}) is None
    assert ("error", "keep") in problems(project("{last: 5}", "1.2"))


@pytest.mark.parametrize("section", ["{last: 0}", "{last: all}", "{daily: every}", "{hourly: 1}"])
def test_wrong_rules_are_refused(section: str) -> None:
    assert [severity for severity, _ in problems(project(section))][:1] == ["error"]


@pytest.mark.parametrize("section", ["{}", "{only_copies: false}", "{x-why: disk}"])
def test_rules_that_keep_nothing_are_a_mistake_and_never_take_all(section: str) -> None:
    text = project(section)
    assert problems(text) == [("error", "keep")]
    assert KeepRules.of(parse_project_text(text).data) is None


def test_the_rules_are_written_with_the_comments_kept() -> None:
    text = project("{last: 5}", "1.0").replace("keep: {last: 5}", "")
    text = set_keep(text + "# the end\n", KeepRules(last=3, weekly="all"))
    assert "# the end" in text and 'maruvan: "1.3"' in text
    assert parse_project_text(text).data["keep"] == {"last": 3, "weekly": "all"}
    assert "keep" not in parse_project_text(set_keep(text, None)).data


# --- which captures stay ------------------------------------------------------------------


def test_fr_sch_06_the_last_ones_and_one_for_a_period(past: Past) -> None:
    """Two captures a day from Thursday, 1 January 2026, for six weeks."""
    ids = [past.capture([page("/")], hour=12 * n) for n in range(84)]
    assert list(stays(past, last=3)) == ids[:-4:-1]
    # the last capture of a day
    assert list(stays(past, daily=2)) == [ids[83], ids[81]]
    # weeks begin on Monday: 1 January is in the first one, which has four days
    weekly = stays(past, weekly="all")
    assert list(weekly) == [ids[83], *(ids[7 + 14 * n] for n in range(5, -1, -1))][: len(weekly)]
    assert len(weekly) == 7 and ids[7] in weekly
    # daily for ten days, then weekly
    thinned = stays(past, daily=10, weekly="all", monthly=1)
    assert thinned[ids[83]] == ["daily", "weekly", "monthly"]
    assert len(thinned) == 10 + 5
    assert list(stays(past, yearly="all")) == [ids[83]]
    everything = plan_all(past)
    assert [one.capture_id for one in everything.captures] == ids[::-1] and not everything.goes


def plan_all(past: Past) -> Plan:
    with Catalog.open(past.storage) as catalog:
        return plan_captures(catalog, Storage(past.storage), past.directory, None)


def test_fr_sch_06_a_day_is_that_of_the_clock_on_the_wall(past: Past) -> None:
    """22:30 and 23:30 UTC are two days in Yerevan... and one in UTC."""
    first, second = (past.capture([page("/")], hour=hour) for hour in (19, 21))
    assert list(stays(past, daily="all")) == [second]
    found = plan(past, zone=ZoneInfo("Asia/Yerevan"), daily="all")  # 23:00 and 01:00
    assert [one.capture_id for one in found.captures if one.stays] == [second, first]


def test_fr_sch_06_random_captures_against_the_words_of_the_rules(tmp_path: Path) -> None:
    dice = random.Random(6)
    for turn in range(6):
        past = Past(tmp_path / str(turn))
        hours = sorted(dice.sample(range(24 * 400), 60))
        made = [(past.capture([page("/")], hour=hour), hour) for hour in hours][::-1]
        when = {one: dt.datetime(2026, 1, 1) + dt.timedelta(hours=hour) for one, hour in made}
        rules = {
            "last": dice.choice([None, 1, 7]),
            "daily": dice.choice([None, 5, "all"]),
            "weekly": dice.choice([4, "all"]),
            "monthly": dice.choice([None, 3, "all"]),
        }
        wanted = set([one for one, _ in made][: rules["last"] or 0])
        for name, form in (("daily", "%Y-%m-%d"), ("weekly", "%G-%V"), ("monthly", "%Y-%m")):
            if (count := rules[name]) is not None:
                periods = sorted({when[one].strftime(form) for one in when}, reverse=True)
                for period in periods if count == "all" else periods[:count]:
                    of_it = [one for one in when if when[one].strftime(form) == period]
                    wanted.add(max(of_it, key=when.__getitem__))
        assert set(stays(past, **rules)) == wanted, rules


def test_a_partial_capture_never_takes_the_place_of_a_complete_one(past: Past) -> None:
    whole = [past.capture([page("/"), page("/a")]) for _ in range(3)]
    blocked = [past.capture([page("/")]) for _ in range(4)]
    for one in blocked:
        mark(past, one, status="partial")
    assert set(stays(past, last=2, only_copies=False)) == {*whole[-2:], *blocked[-2:]}
    # where every capture is partial, the rules thin them out as usual
    for one in whole:
        mark(past, one, status="partial")
    assert set(stays(past, last=2, only_copies=False)) == set(blocked[-2:])


def test_fr_sch_06_the_last_copy_of_something_stays(past: Past) -> None:
    whole = [listing("page", "file")]
    first = past.capture([page("/"), page("/old"), file("a.pdf")], areas=whole)
    second = past.capture([page("/"), page("/old", "edited"), file("a.pdf")], areas=whole)
    past.capture([page("/"), page("/new"), file("a.pdf")], areas=whole)
    # the last one only names the file, because it is too large now
    last = past.capture([page("/"), page("/new"), file("a.pdf", None)], areas=whole)
    third = past.capture([page("/"), page("/new")], [line("file", "a.pdf", "present")], whole)
    found = plan(past, last=1)
    reasons = {one.capture_id: (one.reasons, one.objects) for one in found.captures}
    [with_file] = {*reasons} - {first, second, last, third}
    assert reasons[third] == (("last",), 0)
    assert reasons[with_file] == (("only_copies",), 1)  # not that which only names it
    assert reasons[second] == (("only_copies",), 1) and reasons[first] == ((), 0)
    assert [one.capture_id for one in found.goes] == [last, first]
    # without them the one that found /old gone stays until the next capture says it too
    assert stays(past, last=1, only_copies=False) == {third: ["last"], with_file: ["proof"]}
    [gone] = Previous(past.storage, past.directory).gone()
    assert (gone["native_id"], gone["state"], gone["capture"]) == ("/old", "gone", with_file)
    fourth = past.capture([page("/"), page("/new")], [gone], whole)
    assert list(stays(past, last=1, only_copies=False)) == [fourth]


def test_fr_ver_08_what_an_incremental_capture_needs_stays(past: Past) -> None:
    made = [past.capture([page("/"), page("/a")]) for _ in range(3)]
    for number in range(1, 6):
        one = past.capture([page("/", str(number))], [line("page", "/a", "same", capture=made[2])])
        mark(past, one, mode="incremental", parent_capture_id=made[-1])
        made.append(one)
    found = stays(past, last=2)
    assert set(found) == {*made[2:]}
    assert found[made[3]] == ["needed"] == found[made[2]] or "only_copies" in found[made[2]]
    # a full capture ends the chain, and the whole of it may go
    made.append(past.capture([page("/", "x"), page("/a")]))
    assert list(stays(past, last=1)) == [made[-1]]
    # but not while an interrupted capture goes on from it
    parted = past.captures / f"20270101T000000Z-cap_{'0' * 26}.partial"
    parted.mkdir()
    state = {"capture_id": f"cap_{'0' * 26}", "mode": "incremental", "parent_capture_id": made[-2]}
    (parted / "maruvan-resume.json").write_text(json.dumps(state), encoding="utf-8")
    assert set(stays(past, last=1)) == {*made[2:]}


def test_fr_sch_06_a_chain_with_a_hole_keeps_what_its_lines_name(past: Past) -> None:
    full = past.capture([page("/"), page("/a")])
    parent = past.capture([page("/", "2")], [line("page", "/a", "same", capture=full)])
    mark(past, parent, mode="incremental", parent_capture_id=full)
    last = past.capture([page("/", "3")], [line("page", "/a", "same", capture=full)])
    mark(past, last, mode="incremental", parent_capture_id=f"cap_{'1' * 26}")
    assert set(stays(past, last=1, only_copies=False)) == {last, full}


def test_fr_sto_15_an_annotated_capture_stays(past: Past) -> None:
    ids = [past.capture([page("/")]) for _ in range(4)]
    with Catalog.open(past.storage) as catalog:
        for kind, target, capture_id in (
            ("capture", ids[0], ids[0]),
            ("entity", f"ent_{'0' * 26}", ids[1]),
            ("project", past.project_id, None),
        ):
            about = AnnotationTarget(kind, target, past.project_id, capture_id)
            add_annotation(catalog, about, "for the report")
    found = stays(past, last=1)
    assert found == {ids[3]: ["last"], ids[1]: ["annotated"], ids[0]: ["annotated"]}


def test_a_damaged_capture_leaves_all_of_them_alone(past: Past) -> None:
    ids = [past.capture([page("/")]) for _ in range(4)]
    assert len(plan(past, last=1).goes) == 3
    with Catalog.open(past.storage) as catalog:
        for valid in (False, True):
            path = past.folder(ids[2]).relative_to(past.storage).as_posix()
            wrong = [] if valid else [{"kind": "changed", "path": "data/a"}]
            record_check(catalog, ids[2], path, files=1, size=1, problems=wrong)
            found = plan(past, last=1)
            assert bool(found.goes) is valid and (found.blocked is None) is valid
    # what cannot be read says nothing of what it has
    entities = past.folder(ids[1]) / "data/normalized/entities.jsonl.gz"
    entities.write_bytes(entities.read_bytes()[:20])
    with past.history(fresh=True):
        found = plan(past, last=1)
    assert found.goes == () and "is damaged" in str(found.blocked)
    (past.folder(ids[0]) / "maruvan.json").write_text("{}", encoding="utf-8")
    assert "cannot be read" in str(plan(past, last=1).blocked)


@pytest.mark.parametrize("way", ["asks", "lists"])
@pytest.mark.parametrize("seed", range(4))
def test_fr_sch_06_a_thinned_out_project_knows_what_a_whole_one_knows(
    tmp_path: Path, way: str, seed: int
) -> None:
    """The same random source, saved by two projects: one keeps all captures, one a few. Both say
    the same of every object: whether it is there, since when it is gone, what a capture found, and
    its last version, which can be read. A strategy ``asks`` about every object that it does not
    find and does not know to be gone, like those of websites, or it ``lists`` the source."""
    dice = random.Random(f"{way} {seed}")
    rules = KeepRules(last=dice.choice([1, 2, 5]), weekly=dice.choice([None, 2]))
    whole, thin = (_Copy(tmp_path / name, way) for name in ("whole", "thin"))
    source = {f"/{n}": "0" for n in range(40)}
    went = 0
    for turn in range(28):
        everything = dice.random() < 0.1  # and it comes back, or not, in the next captures
        for name in [f"/{n}" for n in range(60)]:
            if everything or dice.random() < 0.05:
                source.pop(name, None)
            elif dice.random() < (0.05 if name in source else 0.1):
                source[name] = str(turn)
        full, looked = turn % 5 == 0, dice.random() < 0.85
        for copy in (whole, thin):
            copy.save(dict(source), hour=turn * 30, full=full, looked=looked)
        assert thin.past.changes(thin.last) == whole.past.changes(whole.last), turn
        found = plan(thin.past, last=rules.last, weekly=rules.weekly)
        went += len(found.goes)
        move_out(Storage(thin.past.storage), thin.past.directory, found)
        assert thin.tells() == whole.tells(), turn
        assert thin.reads() == whole.reads() == {} | source or not looked, turn
        assert thin.last_versions() == whole.last_versions(), turn
    assert went > 5 and len(capture_dirs(thin.past.directory)) < 28 - went + 1


class _Copy:
    """A project whose captures are those of a strategy with full and incremental ones."""

    def __init__(self, storage: Path, way: str) -> None:
        storage.mkdir()
        self.past, self.way, self.last = Past(storage), way, ""
        self.holders: dict[str, tuple[str, str]] = {}
        """The version and the capture of what an incremental one does not save again."""

    def save(self, source: dict[str, str], *, hour: int, full: bool, looked: bool) -> None:
        """``looked``: it did not end before it asked about what it did not find."""
        previous = Previous(
            self.past.storage, self.past.directory, "web.site.http", "", "https://example.org/"
        )
        known = {name for _, name in previous.known()}
        lines = [{"kind": "page", "native_id": one, "state": "gone"} for one in known - {*source}]
        lines = [*(lines if self.way == "asks" and looked else []), *previous.gone()]
        holders = {} if full else self.holders
        same = [one for one, text in source.items() if holders.get(one, ("",))[0] == text]
        lines += [line("page", one, "same", capture=holders[one][1]) for one in same]
        areas = [listing("page")] if self.way == "lists" and looked else []
        pages = [page(one, text) for one, text in source.items() if one not in same]
        made = self.past.capture(pages, lines, areas, hour=hour)
        if not full:
            mark(self.past, made, mode="incremental", parent_capture_id=self.last)
        self.holders = {
            one: (text, holders[one][1] if one in same else made) for one, text in source.items()
        }
        self.last = made

    def tells(self) -> dict[str, tuple[str, str | None]]:
        with self.past.history() as history:
            names = [name for _, name, _ in history.at(self.last)]
            told = {name: history.entity("page", name) for name in names}
        return {
            name: (one["state"], one["deleted_detected_at"])
            for name, one in told.items()
            if one is not None
        }

    def reads(self) -> dict[str, str]:
        """What a reader of the last capture sees."""
        entities = whole_entities(self.past.folder(self.last))
        return {one["native_id"]: one["text"] for one in entities}

    def last_versions(self) -> dict[str, str]:
        """The text of the last version of everything that was ever there."""
        found: dict[str, str] = {}
        for folder in capture_dirs(self.past.directory):
            if not entities_path(folder).exists():
                continue  # it saved nothing
            found |= {one["native_id"]: one["text"] for one in iter_entities(folder)}
        return found


def test_what_goes_is_in_the_trash_and_comes_back(past: Past) -> None:
    ids = [past.capture([page("/"), page(f"/{n}")]) for n in range(3)]
    storage = Storage(past.storage)
    assert move_out(storage, past.directory, plan(past, last=1)) == []  # each has a last copy
    moved = move_out(storage, past.directory, plan(past, last=1, only_copies=False))
    assert [one.capture_id for one in moved] == [ids[1], ids[0]]
    assert [one.name[-30:] for one in capture_dirs(past.directory)] == [ids[2]]
    kept = list_trash(storage)
    assert {one.reason for one in kept} == {"keep"} == {one.to_dict()["reason"] for one in kept}
    for item in kept:
        restore(storage, item)
    assert len(capture_dirs(past.directory)) == 3


def test_a_capture_that_came_meanwhile_and_needs_another_stops_the_move(past: Past) -> None:
    ids = [past.capture([page("/")]) for _ in range(3)]
    found = plan(past, last=1)
    late = past.capture([], [line("page", "/", "same", capture=ids[1])])
    mark(past, late, mode="incremental", parent_capture_id=ids[1])
    with pytest.raises(ConflictError, match="cannot be read as a whole"):
        move_out(Storage(past.storage), past.directory, found)
    assert len(capture_dirs(past.directory)) == 4


def test_fr_prj_14_a_run_waits_for_folders_that_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []

    def run() -> None:
        with Storage.lock(tmp_path):
            order.append("run")

    with Storage.lock(tmp_path, moving=True):
        waiting = threading.Thread(target=run)
        waiting.start()
        time.sleep(0.2)
        order.append("moved")
    waiting.join(10)
    assert order == ["moved", "run"] and not (tmp_path / ".lock").exists()

    with Storage.lock(tmp_path), pytest.raises(ConflictError), Storage.lock(tmp_path, moving=True):
        pass  # a run is not waited for
    monkeypatch.setattr(storage_module, "MOVE_WAIT", 0.1)
    with Storage.lock(tmp_path, moving=True), pytest.raises(ConflictError), Storage.lock(tmp_path):
        pass
    (tmp_path / ".lock").write_text("999999999 moving", encoding="utf-8")  # it was killed
    with Storage.lock(tmp_path):
        pass


# --- real runs ----------------------------------------------------------------------------


@pytest.fixture
def storage(tmp_path: Path, source: Source) -> Path:
    """A site that was saved three times; one page was there only in the first two."""
    storage = tmp_path / "storage"
    source.set("/boat.html", "<title>Boat</title>")
    home = source.pages["/"]
    source.set("/", f"{home[1]}<a href='/boat.html'>boat</a>")
    path = write(tmp_path, source.url, type="website", strategy="web.site.http")
    cli(storage, "run", str(path))
    cli(storage, "run", "report")
    source.pages["/"] = home
    del source.pages["/boat.html"]
    cli(storage, "run", "report")
    return storage


def ids_of(storage: Path) -> list[str]:
    return [path.name.partition("-")[2] for path in capture_dirs(folder_of(storage))]


def test_fr_sch_06_the_commands(storage: Path) -> None:
    first, second, third = ids_of(storage)
    keep = ("captures", "keep", "report")
    assert "report keeps: every capture" in cli(storage, *keep).output
    cli(storage, "captures", "prune", "report", code=ExitCode.USAGE)
    for wrong in (["--last", "0"], ["--daily", "few"], ["--all", "--last", "1"]):
        cli(storage, *keep, *wrong, code=ExitCode.USAGE)
    assert "keep" not in load_project(folder_of(storage) / "project.yaml").data

    shown = cli(storage, *keep, "--last", "1", "--weekly", "2").output
    assert "report keeps: the last one, one a week for 2 weeks, those with the last" in shown
    lines = [text.split() for text in shown.splitlines()[1:4]]
    assert [(one[0], one[3]) for one in lines] == [
        ("stays", third),
        ("stays", second),
        ("goes", first),
    ]
    assert "the last copy of 1 object" in shown and "`maruvan captures prune report`" in shown
    document = cli(storage, *keep, "--weekly", "0", "--json")
    assert document["rules"]["last"] == 1 and document["rules"]["weekly"] is None
    assert document["goes"] == [first] and document["blocked"] is None
    assert document["captures"][1]["reasons"] == ["only_copies"]
    assert ids_of(storage) == [first, second, third]  # nothing went yet

    assert first in cli(storage, "captures", "prune", "report", "--dry-run").output
    assert ids_of(storage) == [first, second, third]
    pruned = cli(storage, "captures", "prune", "report", "--json")
    assert [one["capture_id"] for one in pruned["trashed"]] == [first]
    assert ids_of(storage) == [second, third]
    [_, listed] = cli(storage, "captures", "list", "report", "--json")
    assert listed["capture_id"] == third
    assert "every capture stays" in cli(storage, "captures", "prune", "report").output
    assert "by the rules" in cli(storage, "trash", "list").output

    # the disk has its space back when the user empties the trash, and they are told
    assert expired_note(Storage(storage)) is None
    [record] = (storage / "trash").glob("*/maruvan-trash.json")
    about = json.loads(record.read_text(encoding="utf-8"))
    assert about["reason"] == "keep"
    record.write_text(json.dumps({**about, "deleted_at": "2026-01-01T00:00:00Z"}), encoding="utf-8")
    said = cli(storage, "captures", "prune", "report").output
    assert "from 30 days ago or earlier: `maruvan trash empty --expired`" in said

    # who brings it back is told how to keep it
    said = cli(storage, "trash", "restore", first).output
    assert f"maruvan annotations add {first}" in said
    cli(storage, "annotations", "add", first, "the first one")
    assert cli(storage, *keep, "--json")["goes"] == []
    assert "report keeps: every capture" in cli(storage, *keep, "--all").output
    assert "keep" not in load_project(folder_of(storage) / "project.yaml").data


def test_fr_sch_06_a_run_sends_the_others_to_the_trash(storage: Path, source: Source) -> None:
    first, second, third = ids_of(storage)
    cli(storage, "captures", "keep", "report", "--last", "2")
    source.set("/keeper.html", "<title>Keeper</title><p>Boris</p>")
    result = cli(storage, "run", "report", "--json")
    assert [one["capture_id"] for one in result["trashed"]] == [first]
    assert result["changes"]["changed"] == 1
    # the page that is gone is only in the second one
    assert ids_of(storage)[:2] == [second, third] and len(ids_of(storage)) == 3
    boat = ("captures", "history", "report", f"{source.url}boat.html", "--json")
    before = cli(storage, *boat)["object"]
    assert before["state"] == "gone" and before["deleted_detected_at"] is not None

    # the third one asked for the page and found it gone. It leaves, and nobody asks again
    source.asked.clear()
    said = cli(storage, "run", "report").output
    assert "/boat.html" not in source.asked
    assert "1 capture (" in said and "moved to the trash by the rules of the project" in said
    fourth, fifth = ids_of(storage)[1:]
    assert ids_of(storage) == [second, fourth, fifth]
    after = cli(storage, *boat)
    assert [one["event"] for one in after["events"]] == ["new", "gone"]
    assert after["events"][1]["capture_id"] == fourth
    assert after["object"]["deleted_detected_at"] == before["deleted_detected_at"]
    for _ in range(2):
        result = cli(storage, "run", "report", "--json")
        assert result["changes"] == dict.fromkeys(result["changes"], 0)
    assert "/boat.html" not in source.asked
    assert cli(storage, *boat)["object"] == after["object"] | {
        "last_seen_at": after["object"]["last_seen_at"]
    }


def test_ac_25_incremental_captures_go_as_a_whole_chain(tmp_path: Path, source: Source) -> None:
    storage = tmp_path / "chains"
    path = write(tmp_path, source.url, type="website", strategy="web.site.http")
    cli(storage, "run", str(path))
    cli(storage, "captures", "keep", "report", "--last", "1")
    for number in range(2):
        source.set("/keeper.html", f"<title>Keeper</title><p>{number}</p>")
        assert cli(storage, "run", "report", "--incremental", "--json")["trashed"] == []
    chain = ids_of(storage)
    assert len(chain) == 3
    result = cli(storage, "run", "report", "--full", "--json")
    assert sorted(one["capture_id"] for one in result["trashed"]) == sorted(chain)
    assert len(ids_of(storage)) == 1


def test_a_scheduled_project_is_thinned_out_by_the_worker(storage: Path) -> None:
    cli(storage, "captures", "keep", "report", "--last", "1", "--no-only-copies")
    cli(storage, "schedule", "set", "report", "--every", "1d")
    clocked = Clocked(storage)
    for _ in range(2):
        clocked.now += DAY * 1.01
        assert [job["state"] for job in clocked.work()] == ["completed"]
        assert len(ids_of(storage)) == 1
    assert len(cli(storage, "trash", "list", "--json")["items"]) == 4


def test_fr_agt_23_the_mcp_server_names_new_rules_in_its_question(
    tmp_path: Path, storage: Path, source: Source
) -> None:
    """A yes to one capture is a yes to what leaves after it only when the question says so."""
    asked: list[str] = []
    path = write(tmp_path / "work", source.url, type="website", strategy="web.site.http")
    path.write_text(path.read_text().replace('"1.0"', '"1.3"') + "keep: {last: 3}\n", "utf-8")
    settings = config(tmp_path, project_roots=(tmp_path / "work",))
    reply: Callable[..., Any] = answer("decline", asked=asked)

    async def go() -> None:
        async with Client(build_server(settings), elicitation_callback=reply) as c:
            plan = await call(c, "run_project", project=str(path), dry_run=True)
            await failing(c, "run_project", project=str(path), plan_id=plan["plan_id"])
            assert "keeps only the last 3" in asked[-1] and "go to the trash" in asked[-1]
        async with Client(build_server(settings)) as c:
            plan = await call(c, "run_project", project=str(path), dry_run=True)
            refused = await failing(c, "run_project", project=str(path), plan_id=plan["plan_id"])
            assert "keeps only the last 3" in refused["message"]
        # the rules are in the storage already: the user gave them
        cli(storage, "captures", "keep", "report", "--last", "3")
        async with Client(build_server(settings), elicitation_callback=reply) as c:
            plan = await call(c, "run_project", project=str(path), dry_run=True)
            await failing(c, "run_project", project=str(path), plan_id=plan["plan_id"])
            assert "keeps only" not in asked[-1]

    anyio.run(go)


def test_fr_api_01_the_rules_over_the_api(storage: Path) -> None:
    first, second, third = ids_of(storage)
    with Interface(storage, verify_every=0) as interface:
        project_id = read_id((folder_of(storage) / "project.yaml").read_text(encoding="utf-8"))
        path = f"/projects/{project_id}/keep"
        status, none = ask(interface, "GET", path)
        assert status == 200 and none["own"] is False and none["captures"] == []
        body = {"last": 1, "weekly": None, "only_copies": True}
        status, kept = ask(interface, "PUT", path, body)
        assert status == 200 and kept["own"] is True and kept["last"] == 1
        assert [(one["capture_id"], one["goes"], one["reasons"]) for one in kept["captures"]] == [
            (third, False, ["last"]),
            (second, False, ["only_copies"]),
            (first, True, []),
        ]
        assert kept["bytes"] > 0 and kept["blocked"] is None and len(ids_of(storage)) == 3
        assert ask(interface, "GET", path)[1] == kept
        assert ask(interface, "PUT", path, {"daily": "all"})[1]["daily"] == "all"
        for wrong, code in (({}, 400), ({"last": 0}, 422), ({"daily": "every"}, 422)):
            assert ask(interface, "PUT", path, wrong)[0] == code
        assert ask(interface, "DELETE", path)[1] == none
        assert ask(interface, "GET", "/projects/prj_none/keep")[0] == 404


def test_the_pages_see_every_change_of_a_project(past: Past) -> None:
    """Captures that go and come back within a second are two changes, not one."""
    for text in ("one", "two"):
        past.capture([page("a", text=text)])
    hub = Hub(Catalog.open(past.storage), StorageWatch(past.storage))
    stream = hub.open()
    assert stream is not None
    sync_project(hub.catalog, past.storage, past.directory)
    hub._catalog()
    seen = stream._queue.qsize()
    for _ in range(3):
        sync_project(hub.catalog, past.storage, past.directory)
        hub._catalog()
    assert stream._queue.qsize() == seen + 3
    hub._files = None
    hub._catalog()  # nothing was written
    assert stream._queue.qsize() == seen + 3


def test_fr_imp_06_an_import_says_that_a_project_does_not_keep_everything(
    storage: Path, tmp_path: Path
) -> None:
    cli(storage, "captures", "keep", "report", "--last", "2")
    cli(storage, "run", "report")
    package = tmp_path / "report.zip"
    cli(storage, "export", ids_of(storage)[-1], "--format", "bagit", "-o", str(package))
    other = tmp_path / "other"
    said = json.dumps(cli(other, "import", str(package), "--json"))
    assert "keeps only the last 2" in said and "maruvan captures keep report" in said
