"""The history of a project in the runs, the commands and the catalog (ADR-0049).

FR-VER-02 (counts of changes), FR-VER-04 (``checked`` of a strategy in the package)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from typer.testing import CliRunner

import maruvan_schemas
from history_fixture import line, listing
from maruvan_cli import app as app_module
from maruvan_cli.app import app
from maruvan_core import runner as runner_module
from maruvan_core.catalog import Catalog, get_job
from maruvan_core.catalog import index as index_module
from maruvan_core.catalog.schema import captures
from maruvan_core.checked import CHECKED
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.history import HistoryUnavailable, history_paths
from maruvan_core.ids import new_ulid
from maruvan_core.normalize import NormalizeResult
from maruvan_core.plugin_api import Assessment, Capability, ResourceCandidate, RunOutput
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import read_id
from search_fixture import entity

SITE = "https://example.org"


class _Options(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Board:
    """A source that the tests change: ``pages`` are its pages by path and text, ``lines`` and
    ``areas`` what the strategy says it checked."""

    id: ClassVar[str] = "test.board"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {"en": "Board"}
    description: ClassVar[dict[str, str]] = {"en": "Test strategy"}
    resource_types: ClassVar[frozenset[str]] = frozenset({"website"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset()
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    Options: ClassVar[type[BaseModel]] = _Options

    pages: ClassVar[dict[str, str]]
    lines: ClassVar[list[Any] | None]
    areas: ClassVar[list[Any] | None]
    parent: ClassVar[str | None]
    mode: ClassVar[Any]
    known: ClassVar[set[tuple[str, str]] | None] = None
    """What the last run was told of the captures before it, when it asks for that."""

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        return Assessment(applicable=True, score=0.9)

    async def estimate(self, ctx: Any, candidate: ResourceCandidate, options: Any) -> Any:
        return {}

    async def run(self, ctx: Any, candidate: ResourceCandidate, options: Any) -> RunOutput:
        if self.known is not None:
            type(self).known = set(ctx.previous.known())
        rows = []
        for path, text in self.pages.items():
            row = entity(f"{SITE}{path}", text, title=path, kind="page", platform="web")
            rows.append({"id": f"ent_{new_ulid()}", **row})
        return RunOutput(
            entities=rows,
            coverage={"complete": True} | ({} if self.areas is None else {"checked": self.areas}),
            checked=None if self.lines is None else iter(self.lines),
            parent_capture_id=self.parent,
            mode=self.mode,
        )


class Site:
    def __init__(self, folder: Path) -> None:
        folder.mkdir(exist_ok=True)
        self.storage = folder / "storage"
        self.file = folder / "board.yaml"
        self.file.write_text(
            'maruvan: "1.0"\nkind: project\nname: board\ntitle: Board\ndescription: Test.\n'
            f"target:\n  url: {SITE}/\nstrategy:\n  id: {Board.id}\n",
            encoding="utf-8",
        )
        self.directory = self.storage / "collections/default/projects/board"
        self.events: list[dict[str, Any]] = []

    def set(self, *, lines: Any = None, areas: Any = None, **pages: str) -> None:
        Board.pages = {f"/{name}": text for name, text in pages.items()}
        Board.lines, Board.areas, Board.parent, Board.mode = lines, areas, None, None
        Board.known = None

    def run(self) -> RunResult:
        self.events.clear()
        return run_project(
            RunRequest(
                path=self.file,
                storage_root=self.storage,
                events=Emitter(self.events.append),
                strategies={Board.id: Board},  # type: ignore[dict-item]
            )
        )

    def cli(self, *args: str, code: int = 0) -> Any:
        result = CliRunner().invoke(app, [*args, "--storage", str(self.storage)])
        assert result.exit_code == code, result.output
        return result

    def counts(self) -> dict[str, dict[str, int] | None]:
        """What the catalog has of each capture: the counts that are not zero."""
        with Catalog.open(self.storage) as catalog, catalog.read() as conn:
            rows = conn.execute(select(captures.c.id, captures.c.changes_json)).all()
        return {
            capture_id: found and {name: count for name, count in found.items() if count}
            for capture_id, found in rows
        }

    @property
    def history(self) -> Path:
        project_id = read_id((self.directory / "project.yaml").read_text(encoding="utf-8"))
        assert project_id is not None
        return history_paths(self.storage, project_id)[0]

    def warnings(self) -> str:
        return " | ".join(e["message"] for e in self.events if e["event"] == "warning")


@pytest.fixture
def site(tmp_path: Path) -> Site:
    made = Site(tmp_path)
    made.set(a="one", b="one", c="one")
    return made


def id_of(result: RunResult) -> str:
    assert result.exit_code == 0 and result.manifest is not None, result.message
    return str(result.manifest["capture_id"])


def zeros(**counts: int) -> dict[str, int]:
    return {"new": 0, "changed": 0, "gone": 0, "returned": 0, "missing": 0} | counts


# --- the run ----------------------------------------------------------------------------


def test_fr_ver_02_a_run_tells_what_changed(site: Site) -> None:
    first = site.run()
    assert first.changes is None  # there is nothing to compare it with
    site.set(areas=[listing("page")], a="two", c="one", d="one")
    second = site.run()
    assert second.changes == zeros(new=1, changed=1, gone=1)
    assert second.to_dict()["changes"] == second.changes
    assert site.counts() == {
        id_of(first): {"new": 3},
        id_of(second): {"new": 1, "changed": 1, "gone": 1},
    }
    third = site.run()
    assert third.changes == zeros() and site.warnings() == ""


def test_fr_ver_02_the_line_in_the_terminal(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        runner_module, "discover_strategies", lambda: [SimpleNamespace(strategy=Board)]
    )
    assert "since the last capture" not in site.cli("run", str(site.file)).output
    assert "since the last capture: no changes\n" in site.cli("run", str(site.file)).output
    site.set(areas=[listing("page")], a="two")
    output = site.cli("run", str(site.file)).output
    assert "since the last capture: 1 changed, 2 gone\n" in output
    site.set(**{f"p{number}": "one" for number in range(30)})
    site.cli("run", str(site.file))
    site.set(areas=[listing("page")], new="one")
    output = site.cli("run", str(site.file)).output
    assert "since the last capture: 1 new; 31 not found, which is too many" in output
    quiet = site.cli("run", str(site.file), "--quiet").output
    assert "since the last capture" not in quiet
    document = json.loads(site.cli("run", str(site.file), "--json").stdout)
    assert document["changes"] == zeros()


def test_the_job_ends_before_the_comparison(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    """A long comparison, or Ctrl+C in it, does not leave a running job behind."""
    first = site.run()
    states: list[str] = []

    def stopped(catalog: Catalog, *args: Any, **kwargs: Any) -> Any:
        states.append(get_job(catalog, site.events[-1]["job_id"])["state"])
        raise KeyboardInterrupt

    monkeypatch.setattr(runner_module, "record_changes", stopped)
    second = site.run()
    assert states == ["completed"] and second.changes is None and second.capture_dir is not None
    assert "was not compared with the ones before: stopped" in site.warnings()
    assert site.counts()[id_of(second)] is None
    monkeypatch.undo()
    third = site.run()
    assert third.changes == zeros()
    assert site.counts() == {id_of(first): {"new": 3}, id_of(second): {}, id_of(third): {}}
    logs = [e["message"] for e in site.events if e["event"] == "log"]
    assert "comparing 2 captures of the project" in logs


def test_an_error_of_the_history_is_only_a_warning(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.run()

    def away(*args: Any, **kwargs: Any) -> Any:
        raise HistoryUnavailable("disk full")

    monkeypatch.setattr(index_module, "open_history", away)
    result = site.run()
    assert result.exit_code == 0 and result.changes is None and "disk full" in site.warnings()
    site.cli("captures", "delete", id_of(result))  # the commands too
    failed = json.loads(site.cli("reindex", "--json", code=int(ExitCode.PARTIAL)).stdout)
    assert failed["history"]["errors"] == [{"path": str(site.directory), "error": "disk full"}]


# --- what a strategy says of what it checked --------------------------------------------


def read_lines(result: RunResult) -> list[dict[str, Any]]:
    assert result.capture_dir is not None
    with gzip.open(result.capture_dir / "data" / CHECKED, "rt", encoding="utf-8") as fh:
        return [json.loads(text) for text in fh]


def test_fr_ver_04_the_package_has_what_was_checked(site: Site) -> None:
    lines = [
        line("page", f"{SITE}/big?token=secret", "present", "max_file_bytes"),
        {**line("page", f"{SITE}/b", "gone", "404"), "status": 404},
    ]
    site.set(lines=lines, areas=[listing("file", of=f"{SITE}/pub/?token=secret")], a="one")
    result = site.run()
    assert id_of(result)
    written = read_lines(result)
    assert [one["native_id"] for one in written] == [f"{SITE}/big?token=<masked>", f"{SITE}/b"]
    assert written[1]["status"] == 404
    validator = Draft202012Validator(maruvan_schemas.load("checked"))
    for one in written:
        validator.validate(one)
    manifest = result.manifest
    assert manifest is not None
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    assert manifest["maruvan_manifest_version"] == "1.2" and manifest["mode"] == "full"
    assert manifest["coverage"]["checked"] == [listing("file", of=f"{SITE}/pub/?token=<masked>")]
    [artifact] = [one for one in manifest["artifacts"] if one["path"] == f"data/{CHECKED}"]
    assert artifact["role"] == "normalized"
    assert artifact["schema"] == maruvan_schemas.load("checked")["$id"]
    assert "secret" not in json.dumps([manifest, written])


def test_fr_ver_04_nothing_said_and_nothing_left_out_differ(site: Site) -> None:
    before = site.run().manifest
    site.set(lines=[], a="one")
    after = site.run().manifest
    assert before is not None and "checked" not in before["coverage"]
    assert after is not None and after["coverage"]["checked"] == []
    assert not any(one["path"] == f"data/{CHECKED}" for one in after["artifacts"])


def test_fr_ver_04_lines_without_a_claim_to_be_all(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A strategy that could not ask about everything says what it knows, and no more."""
    site.set(a="one", b="two", c="three")
    site.run()
    site.set(lines=[line("page", f"{SITE}/b", "gone")], a="one")
    whole = Board.run

    async def not_all(self: Board, *args: Any) -> RunOutput:
        output = await whole(self, *args)
        output.coverage["checked"] = None
        return output

    monkeypatch.setattr(Board, "run", not_all)
    result = site.run()
    after = result.manifest
    assert after is not None and "checked" not in after["coverage"]
    assert any(one["path"] == f"data/{CHECKED}" for one in after["artifacts"])
    assert result.changes == zeros(gone=1) and "wrong account" not in str(site.warnings())


def test_fr_ver_04_a_run_knows_what_the_captures_before_saw(site: Site) -> None:
    """``ctx.previous`` (ADR-0049): what a strategy may ask the source about."""

    def known() -> str:
        """The pages that the run was told of, by the last letter."""
        Board.known = set()
        assert site.run().exit_code == 0
        assert all(kind == "page" for kind, _ in Board.known)
        return "".join(sorted(native_id[-1] for _, native_id in Board.known))

    site.set(**{name: name for name in "abc"})
    assert known() == ""  # the capture that runs is not among those before it
    assert known() == "abc"
    site.set(lines=[line("page", f"{SITE}/b", "gone")], a="a")  # nothing is said of /c
    assert known() == "abc"
    assert known() == "ac"
    # the numbers and the names of one site mean nothing on another
    text = site.file.read_text(encoding="utf-8")
    site.file.write_text(text.replace(f"{SITE}/", "https://example.net/"), encoding="utf-8")
    assert known() == ""


def test_fr_ver_04_a_capture_into_a_folder_has_none_before(site: Site, tmp_path: Path) -> None:
    site.set(a="one")
    site.run()
    Board.known = {("page", "not asked")}
    request = RunRequest(
        path=site.file,
        storage_root=site.storage,
        events=Emitter(None),
        strategies={Board.id: Board},  # type: ignore[dict-item]
        register=False,
        output_dir=tmp_path / "out",
    )
    assert run_project(request).exit_code == 0
    assert Board.known == set()


@pytest.mark.parametrize(
    ("lines", "areas", "kept", "reason"),
    [
        (["page"], [listing("page")], 0, "not a mapping"),
        ([line("page", "", "gone"), line("page", "x", "gone")], [], 1, "has no native_id"),
        ([line("page", "x", "deleted")], [], 0, "the state 'deleted'"),
        ([line("web page", "x", "gone")], [], 0, "the kind 'web page'"),
        ([], [{"kinds": [], "by": "listing"}], 0, "the kinds []"),
        ([], [{"kinds": ["page"], "by": "guess"}], 0, "checked by 'guess'"),
        ([], [{"kinds": ["page"], "by": "range", "from": 1, "to": 2}], 0, "needs of, from"),
        ([], [{"kinds": ["page"], "by": "listing", "except": "x"}], 0, "exceptions"),
        ([], ["page"], 0, "not a mapping"),
        ([], 5, 0, "not iterable"),
    ],
)
def test_fr_ver_04_a_wrong_account_costs_no_capture_and_proves_nothing(
    site: Site, lines: list[Any], areas: Any, kept: int, reason: str
) -> None:
    site.run()
    site.set(lines=lines, areas=areas, a="one")
    result = site.run()
    assert result.exit_code == 0 and result.changes == zeros()
    assert result.manifest is not None and "checked" not in result.manifest["coverage"]
    assert "shows no deletions" in site.warnings() and reason in site.warnings()
    if kept:
        assert len(read_lines(result)) == kept


def test_the_mode_of_a_capture(site: Site) -> None:
    parent = id_of(site.run())
    Board.parent = parent
    unknown = site.run().manifest
    Board.mode = "incremental"
    incremental = site.run().manifest
    assert unknown is not None and "mode" not in unknown
    assert incremental is not None and incremental["mode"] == "incremental"


# --- the commands -----------------------------------------------------------------------


def two(site: Site) -> tuple[str, str]:
    first = id_of(site.run())
    site.set(areas=[listing("page")], a="two", c="one")
    return first, id_of(site.run())


def test_the_trash_and_the_history(site: Site) -> None:
    first, second = two(site)
    before = site.counts()
    assert before == {first: {"new": 3}, second: {"changed": 1, "gone": 1}}
    site.cli("captures", "delete", first)
    assert site.counts() == {second: {"new": 2}}
    site.cli("trash", "restore", first)
    assert site.counts() == before
    site.cli("captures", "delete", first, second)
    assert site.counts() == {} and not site.history.exists()
    site.cli("trash", "restore", second, first, "--json")
    assert site.counts() == before
    path = site.history
    assert path.is_file()
    site.cli("project", "delete", "board")
    assert not path.exists()
    site.cli("trash", "restore", "board")
    assert site.counts() == before and path.is_file()


def test_a_renamed_project_keeps_its_history(site: Site) -> None:
    two(site)
    before = site.counts()
    site.cli("project", "rename", "board", "wall", "--file", str(site.file))
    assert site.counts() == before
    third = site.run()
    assert third.changes == zeros()


def test_imported_captures_are_compared(site: Site, tmp_path: Path) -> None:
    first, second = two(site)
    other = Site(tmp_path / "other")
    folders = [str(next(site.directory.glob(f"captures/*-{one}"))) for one in (second, first)]
    result = other.cli("import", folders[0])
    assert "imported" in result.output and other.counts() == {second: {"new": 2}}
    other.cli("import", *folders)
    assert other.counts() == site.counts()


def test_fr_ent_07_rebuilt_entities_are_compared_again(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = two(site)

    def normalize(capture: Path, *args: Any, dry_run: bool) -> NormalizeResult:
        if not dry_run:
            text = (capture / "data/normalized/entities.jsonl.gz").read_bytes()
            rows = [json.loads(row) for row in gzip.decompress(text).splitlines()]
            folder = site.storage / "normalized" / capture.name[-30:]
            folder.mkdir(parents=True, exist_ok=True)
            with gzip.open(folder / "entities.jsonl.gz", "wt", encoding="utf-8") as fh:
                fh.write("".join(json.dumps(row) + "\n" for row in rows[:1]))
            (folder / "maruvan-normalized.json").write_text(
                json.dumps({"entities": 1}), encoding="utf-8"
            )
        return NormalizeResult(capture, capture.name[-30:], Board.id, "rebuilt")

    monkeypatch.setattr(app_module, "normalize_capture", normalize)
    before = site.counts()
    site.cli("normalize", first, "--dry-run")
    assert site.counts() == before
    site.cli("normalize", first)
    assert site.counts() == {first: {"new": 1}, second: {"new": 1, "changed": 1}}


def test_fr_sto_08_reindex_finds_the_changes_again(site: Site) -> None:
    first, second = two(site)
    before = site.counts()
    stray = site.history.with_name("prj_01JDW8Z3K4Q9M2V7N5T6R1Y0XB.sqlite")
    stray.write_bytes(b"of a project that left")
    site.history.write_bytes(b"damaged")
    with Catalog.open(site.storage) as catalog, catalog.write() as conn:
        conn.execute(captures.delete())
    document = json.loads(site.cli("reindex", "--json").stdout)
    assert document["history"] == {"projects": 1, "captures": 2, "errors": []}
    assert site.counts() == before and not stray.exists()
    assert "history: 2 captures compared" in site.cli("reindex").output
    assert "history" not in json.loads(site.cli("reindex", "--search-only", "--json").stdout)

    [folder] = site.directory.glob(f"captures/*-{first}")
    damaged = folder / "data/normalized/entities.jsonl.gz"
    damaged.chmod(0o600)
    damaged.write_bytes(damaged.read_bytes()[:-20])
    result = site.cli("reindex", code=int(ExitCode.PARTIAL))
    assert f"not compared: {folder}" in result.output
    assert site.counts() == {first: None, second: {"new": 2}}
