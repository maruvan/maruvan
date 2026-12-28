"""Templates of projects and the upgrade of project files (FR-PRJ-11, FR-PRJ-13, AC-29,
ADR-0054)."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest
from jsonschema import Draft202012Validator
from mcp import Client
from typer.testing import CliRunner

import maruvan_schemas
import telegram_fixture as tg
from http_server import serve
from maruvan_cli.app import app
from maruvan_cli.mcp.server import build_server
from maruvan_core import PROJECT_FORMATS
from maruvan_core.batch import collect_project_files
from maruvan_core.catalog import Catalog, list_jobs
from maruvan_core.drafts import choose, draft_project
from maruvan_core.errors import ConflictError, UsageError
from maruvan_core.export import capture_dirs
from maruvan_core.keep import KeepRules
from maruvan_core.languages import LANGUAGES
from maruvan_core.project import load_project, parse_project_text, validate_project
from maruvan_core.registry import discover_strategies
from maruvan_core.scheduler import Scheduler, is_paused, pause, paused_by
from maruvan_core.storage import SYNC_FILE
from maruvan_core.templates import (
    InvalidTemplate,
    Template,
    all_templates,
    fill,
    find_template,
    from_project,
    named_template,
    read_template,
    save_template,
    templates_dir,
)
from maruvan_core.transfer import InvalidProject
from maruvan_core.upgrade import CURRENT, upgrade_file, upgraded
from test_mcp_server import answer, call, config, failing, wait_job
from test_schedule_run import DAY, Clocked, folder_of, jobs_of

runner = CliRunner()
BUILTIN = ["folder-daily", "page-daily", "site-weekly", "telegram-daily"]


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture
def storage(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture(autouse=True)
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A settings folder of this test, with room for its templates."""
    path = tmp_path / "settings" / "config.yaml"
    monkeypatch.setenv("MARUVAN_CONFIG", str(path))
    return path


def cli(*args: str, code: int = 0) -> Any:
    result = runner.invoke(app, list(args))
    assert result.exit_code == code, result.output
    return json.loads(result.stdout) if "--json" in args else result


def strategies() -> dict[str, Any]:
    return {entry.strategy.id: entry.strategy for entry in discover_strategies()}


def template(text: str, name: str = "mine") -> Template:
    head = "" if "maruvan" in text else 'maruvan: "1.0"\nkind: template\ntitle: Mine\n'
    return read_template(name, head + text, None, strategies())


def wrong(one: Template) -> list[tuple[str, int | None]]:
    return [(p.path, p.line) for p in one.problems if p.severity == "error"]


def found(
    url: str = "https://example.org/a.pdf",
    resource_type: str = "file",
    ids: tuple[str, ...] = ("file.http",),
    scope: str = "file",
) -> dict[str, Any]:
    offers = [
        {"strategy_id": one, "recommended": not number, "score": 0.9 - number / 10}
        for number, one in enumerate(ids)
    ]
    return {
        "input": url,
        "normalized_url": url,
        "candidates": [
            {
                "candidate_id": "cnd_01JDX0A1B2C3D4E5F6G7H8J9KM",
                "resource_type": resource_type,
                "scope": scope,
                "canonical_url": url,
                "title": "Report",
                "confidence": 0.9,
                "strategies": offers,
            }
        ],
    }


def drafted(one: Template, detection: dict[str, Any] | None = None, **more: Any) -> str:
    detection = detection or found()
    return draft_project(detection, choose(detection, template=one), template=one, **more)


def checked(text: str) -> dict[str, Any]:
    """A project file that `maruvan validate` passes without a word."""
    project = parse_project_text(text)
    assert validate_project(project, strategies()) == []
    return project.data


# --- what is built in ---------------------------------------------------------------------


@pytest.mark.parametrize("name", BUILTIN)
def test_fr_prj_11_the_built_in_templates_are_valid(name: str) -> None:
    one = named_template(name, strategies())
    assert one.builtin and one.problems == []
    Draft202012Validator(maruvan_schemas.load("template")).validate(one.data)
    assert len({one.text_of("title", language) for language in LANGUAGES}) == len(LANGUAGES)
    assert len({one.text_of("description", language) for language in LANGUAGES}) == len(LANGUAGES)
    # rules of `keep` would move captures to the trash without a word of the user
    assert "schedule" in one.project and "keep" not in one.project


@pytest.mark.parametrize(
    ("name", "resource_type", "strategy", "scope"),
    [
        ("telegram-daily", "telegram.channel", "telegram.channel.preview", "channel"),
        ("site-weekly", "website", "web.site.http", "site"),
        ("site-weekly", "website.wordpress", "cms.wordpress.api", "site"),
        ("site-weekly", "website.mediawiki", "wiki.mediawiki.api", "site"),
        ("folder-daily", "cloud.nextcloud", "cloud.nextcloud.public", "folder"),
        ("folder-daily", "ftp", "storage.ftp", "folder"),
        ("page-daily", "web.page", "web.page.browser", "page"),
    ],
)
def test_ac_29_a_project_of_a_built_in_template_is_valid(
    name: str, resource_type: str, strategy: str, scope: str
) -> None:
    one = named_template(name)
    url = "https://example.org/"
    text = drafted(one, found(url, resource_type, (strategy,), scope))
    data = checked(text)
    assert data["schedule"] == one.project["schedule"]
    assert data["target"]["url"] == url and data["strategy"]["id"] == strategy
    assert f"template {name}" in text.splitlines()[0] or f"template {name}" in text


def test_the_built_in_templates_suit_what_they_name() -> None:
    site = named_template("site-weekly")
    assert site.suits("website") and site.suits("website.wordpress")
    assert not site.suits("websites") and not site.suits("web.page")
    assert template("").suits("anything")


# --- the text of a project ----------------------------------------------------------------


def test_fr_prj_11_sections_keep_their_text_and_their_comments() -> None:
    one = template(
        "# the newsroom answers for it\noperator: Newsroom\n"
        "schedule:\n  every: 6h   # often enough\n"
        "# not more than the disk has\nlimits:\n  max_bytes: 2GB\n"
        "x-desk:\n  - a\n  - b\n"
    )
    text = drafted(one)
    for part in (
        "# the newsroom answers for it\noperator: Newsroom\n",
        "schedule:\n  every: 6h   # often enough\n",
        "# not more than the disk has\nlimits:\n  max_bytes: 2GB\n",
        "x-desk:\n  - a\n  - b\n",
    ):
        assert part in text
    keys = list(checked(text))
    order = ["operator", "target", "strategy", "limits", "schedule", "x-desk"]
    assert [key for key in keys if key in order] == order


def test_fr_prj_11_what_the_user_says_wins() -> None:
    one = template(
        "collection: news\nstrategy:\n  id: file.http\n"
        "  options:\n    max_bytes: 5MB  # small ones\n"
    )
    assert checked(drafted(one))["collection"] == "news"
    text = drafted(one, collection="other", options={"max_bytes": "1GB"})
    data = checked(text)
    assert data["collection"] == "other"
    assert data["strategy"]["options"]["max_bytes"] == "1GB"
    kept = checked(drafted(one, options={}))
    assert kept["strategy"]["options"]["max_bytes"] == "5MB"
    # a form shows all options, so the ones that are not in it are not wanted
    for none in ({}, None):
        only = checked(drafted(one, options=none, only_options=True))
        assert "options" not in only["strategy"]


def test_fr_prj_11_the_format_is_the_one_the_sections_need() -> None:
    assert checked(drafted(template("tags: [a]\n")))["maruvan"] == "1.0"
    newer = 'maruvan: "1.3"\nkind: template\ntitle: Mine\nkeep:\n  last: 3\n'
    data = checked(drafted(template(newer)))
    assert data["maruvan"] == "1.3" and KeepRules.of(data) is not None


def test_fr_prj_11_a_template_in_json() -> None:
    document = {
        "maruvan": "1.0",
        "kind": "template",
        "title": "Mine",
        "tags": ["a\u2028b", "yes"],
        "schedule": {"every": "1d"},
    }
    data = checked(drafted(template(json.dumps(document))))
    assert data["tags"] == ["a\u2028b", "yes"] and data["schedule"] == {"every": "1d"}


def test_fr_prj_11_a_section_without_a_line_end_and_with_windows_ends() -> None:
    assert checked(drafted(template("schedule: {every: 1d}")))["schedule"] == {"every": "1d"}
    text = "tags: [a]\r\n# often\r\nschedule:\r\n  every: 1d\r\n"
    data = checked(drafted(template(text)))
    assert data["tags"] == ["a"] and data["schedule"] == {"every": "1d"}


# --- which strategy and which resource ----------------------------------------------------


def test_fr_prj_11_the_strategy_of_the_template_is_taken() -> None:
    detection = found(ids=("file.http", "web.site.http"))
    with pytest.raises(UsageError, match="several strategies"):
        choose(detection)
    one = template("strategy:\n  id: web.site.http\n")
    assert choose(detection, template=one).strategy_id == "web.site.http"
    with pytest.raises(UsageError):
        choose(detection, strategy="file.http", template=one)
    with pytest.raises(UsageError):
        choose(found(), template=one)


def test_fr_prj_11_a_template_for_other_resources_is_refused() -> None:
    with pytest.raises(UsageError, match="telegram-daily"):
        choose(found(), template=named_template("telegram-daily"))


# --- what is wrong with a template --------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "path", "line"),
    [
        ("name: x\n", "name", 4),
        ("target:\n  url: https://example.org/\n", "target", 4),
        ("scope: everything\n", "scope", 4),
        ("schedule:\n  every: often\n", "schedule.every", 5),
        ("tags: [a]\nstrategy:\n  id: file.http\n  options:\n    speed: 9\n", None, 8),
        ("network:\n  headers:\n    Authorization: Bearer abcdef0123456789\n", None, None),
    ],
)
def test_fr_prj_11_an_error_has_its_place(text: str, path: str | None, line: int | None) -> None:
    one = template(text)
    assert not one.valid
    places = wrong(one)
    if path is not None:
        assert path in [place for place, _ in places]
    if line is not None:
        assert line in [number for _, number in places]
    assert "abcdef0123456789" not in json.dumps(one.to_dict("en")["problems"])


@pytest.mark.parametrize("text", ["", "- a\n", "maruvan: [\n", "just words\n"])
def test_fr_prj_11_a_file_that_is_no_template(text: str) -> None:
    assert not read_template("mine", text).valid


def test_a_secret_is_refused_as_in_a_project() -> None:
    one = template("strategy:\n  id: cloud.gdrive.public\n  options:\n    api_key: AIzaSyA1234\n")
    assert not one.valid


# --- the templates of the user ------------------------------------------------------------


def test_fr_prj_11_own_templates_are_beside_the_settings(settings: Path) -> None:
    assert templates_dir() == settings.parent / "templates"
    assert [one.name for one in all_templates()] == BUILTIN
    text = 'maruvan: "1.0"\nkind: template\ntitle: Mine\nschedule:\n  every: 2w\n'
    saved = save_template("site-weekly", text)
    assert saved.path == templates_dir() / "site-weekly.yaml"
    mine = named_template("site-weekly")
    assert not mine.builtin and mine.project == {"schedule": {"every": "2w"}}
    with pytest.raises(ConflictError):
        save_template("site-weekly", text)
    # a name is taken with any ending, and is there only once
    other = templates_dir() / "other.json"
    other.write_text(json.dumps({"maruvan": "1.0", "kind": "template", "title": "A"}), "utf-8")
    with pytest.raises(ConflictError):
        save_template("other", text)
    save_template("other", text, replace=True)
    assert not other.exists() and named_template("other").text == text


def test_fr_prj_11_a_broken_file_does_not_hide_the_others(settings: Path) -> None:
    templates_dir().mkdir(parents=True)
    (templates_dir() / "broken.yaml").write_text("maruvan: [\n", "utf-8")
    (templates_dir() / "bytes.yaml").write_bytes(b"\xff\xfe\x00")
    (templates_dir() / "Not A Name.yaml").write_text("x: 1\n", "utf-8")
    listed = {one.name: one.valid for one in all_templates()}
    assert listed == {**dict.fromkeys(BUILTIN, True), "broken": False, "bytes": False}
    with pytest.raises(InvalidTemplate, match="broken"):
        named_template("broken")
    with pytest.raises(UsageError, match="there are: "):
        named_template("nothing")
    document = cli("templates", "list", "--json")
    assert [one["name"] for one in document["templates"] if not one["valid"]] == ["broken", "bytes"]
    assert "broken.yaml" in cli("templates", "list").stderr


@pytest.mark.parametrize("name", ["../up", "Up", "a b", "", "x" * 101])
def test_a_template_name_is_no_path(name: str) -> None:
    with pytest.raises(UsageError):
        save_template(name, 'maruvan: "1.0"\nkind: template\ntitle: A\n')
    assert not templates_dir().exists()


def test_fr_prj_11_a_template_from_a_project() -> None:
    project = (
        '# my project\nmaruvan: "1.0"\nkind: project\nid: prj_01JDX0A1B2C3D4E5F6G7H8J9KM\n'
        "name: report\ntitle: Report\ndescription: A report.\n"
        "target:\n  url: https://example.org/a.pdf\n  type: file\n"
        "strategy:\n  id: file.http\n  options:\n    max_bytes: 5MB  # small ones\n"
        "# every night\nschedule:\n  cron: 0 3 * * *\n"
    )
    text = from_project(project, "Files", "What the desk reads")
    one = read_template("files", text, None, strategies())
    assert one.problems == [] and one.types == ("file",)
    assert "# every night\nschedule:\n  cron: 0 3 * * *\n" in text and "# small ones" in text
    assert "example.org" not in text and "prj_" not in text
    # and back: a project of it has the same sections
    data = checked(drafted(one))
    before = parse_project_text(project).data
    assert data["schedule"] == before["schedule"] and data["strategy"] == before["strategy"]


def test_fill_leaves_a_draft_alone_without_sections() -> None:
    detection = found()
    draft = draft_project(detection, choose(detection))
    assert parse_project_text(fill(draft, template(""))).data == parse_project_text(draft).data


# --- the commands -------------------------------------------------------------------------


def test_fr_prj_11_the_commands(tmp_path: Path, storage: Path, base_url: str) -> None:
    listed = cli("templates", "list", "--json")
    assert [one["name"] for one in listed["templates"]] == BUILTIN
    assert "every 1w" in cli("templates", "list").stdout
    shown = cli("templates", "show", "site-weekly")
    assert shown.stdout == named_template("site-weekly").text
    cli("templates", "show", "nothing", code=2)

    mine = tmp_path / "mine.yaml"
    mine.write_text(
        'maruvan: "1.0"\nkind: template\ntitle: Files\nfor: [file]\nschedule:\n  every: 1d\n',
        "utf-8",
    )
    out = tmp_path / "report.yaml"
    made = cli(
        "project", "new", f"{base_url}/file.bin", "--template", str(mine), "-o", str(out), "--json"
    )
    assert made["template"] == "mine"
    data = checked(out.read_text("utf-8"))
    assert data["schedule"] == {"every": "1d"}
    cli("project", "validate", str(out))
    # a template with an error makes nothing
    mine.write_text(mine.read_text("utf-8").replace("1d", "often"), "utf-8")
    failed = tmp_path / "failed.yaml"
    url = f"{base_url}/file.bin"
    cli("project", "new", url, "--template", str(mine), "-o", str(failed), code=5)
    cli("project", "new", url, "--template", "site-weekly", "-o", str(failed), code=2)
    assert not failed.exists()

    cli("project", "import", str(out), "--storage", str(storage))
    name = data["name"]
    saved = cli("templates", "save", "files", "--from", name, "--storage", str(storage), "--json")
    assert saved["name"] == "files" and saved["project"]["schedule"] == {"every": "1d"}
    cli("templates", "save", "files", "--from", str(out), code=6)
    cli("templates", "save", "files", "--from", str(out), "--force")
    assert find_template("files").project["strategy"]["id"] == "file.http"


def test_fr_prj_11_many_projects_of_one_template(tmp_path: Path, base_url: str) -> None:
    save_template("often", 'maruvan: "1.0"\nkind: template\ntitle: A\nschedule: {every: 6h}\n')
    links = tmp_path / "links.txt"
    links.write_text(f"{base_url}/file.bin\n{base_url}/file.bin?copy=2\n", "utf-8")
    folder = tmp_path / "projects"
    command = ("project", "new", "--from-file", str(links), "--template", "often")
    cli(*command, "--policy", "recommended", "-o", str(folder), "--json")
    made = sorted(folder.glob("*.yaml"))
    assert len(made) == 2
    assert all(load_project(path).data["schedule"] == {"every": "6h"} for path in made)


def test_ac_29_a_telegram_channel_of_the_template_runs_by_its_schedule(
    tmp_path: Path, storage: Path, base_url: str
) -> None:
    """The template of the box, from a link to the captures that the worker makes."""
    channel = found(
        f"{base_url}/{tg.CHANNEL}", "telegram.channel", ("telegram.channel.preview",), "channel"
    )
    text = drafted(named_template("telegram-daily"), channel, options={"page_delay": 0})
    checked(text)
    path = tmp_path / "channel.yaml"
    path.write_text(text + "network:\n  per_host_rps: 1000\n", "utf-8")
    cli("project", "validate", str(path))
    cli("project", "import", str(path), "--storage", str(storage))
    name = load_project(path).data["name"]
    folder = folder_of(storage, name)

    clocked = Clocked(storage)
    [first] = clocked.work()
    # the fake channel has three messages whose media the preview does not show
    assert first["state"] == "partial" and first["message"].startswith("3 messages have media")
    assert first["origin"] == "schedule"
    assert clocked.work() == []  # not before a day has gone by
    clocked.now += DAY * 1.01
    [second] = clocked.work()
    assert second["state"] == "partial" and len(capture_dirs(folder)) == 2
    assert {job["origin"] for job in jobs_of(storage)} == {"schedule"}


# --- MCP ----------------------------------------------------------------------------------


def test_fr_agt_23_a_schedule_of_an_agent_waits_for_the_user(
    tmp_path: Path, storage: Path, base_url: str
) -> None:
    """Storing a project is no yes to its runs: before, the next tick started it."""
    asked: list[str] = []
    settings = config(tmp_path)
    mine = 'maruvan: "1.3"\nkind: template\ntitle: A\nschedule: {every: 1d}\nkeep: {last: 2}\n'
    save_template("often", mine)

    def due() -> int:
        with Catalog.open(storage) as catalog:
            return len(Scheduler(storage).tick(catalog, now=now[0]))

    now = [dt.datetime.now(dt.UTC)]

    async def go() -> None:
        no: Any = answer("decline", asked=asked)
        async with Client(build_server(settings), elicitation_callback=no) as c:
            url = f"{base_url}/file.bin"
            refused = await failing(c, "create_project", url=url, template="../often")
            assert "there is no template" in refused["message"]
            await failing(c, "create_project", text="x", template="often")
            made = await call(c, "create_project", url=url, template="often", name="report")
            assert "schedule resume" in made["schedule_paused"]
            assert load_project(folder_of(storage) / "project.yaml").data["schedule"]
            assert paused_by(folder_of(storage)) == "agent" and due() == 0

            plan = await call(c, "run_project", project="report", dry_run=True)
            await failing(c, "run_project", project="report", plan_id=plan["plan_id"])
            assert "runs again by itself, every 1d" in asked[-1]
            assert "keeps only the last 2" in asked[-1]
            assert paused_by(folder_of(storage)) == "agent" and due() == 0
        yes: Any = answer("accept", asked=asked)
        async with Client(build_server(settings), elicitation_callback=yes) as c:
            plan = await call(c, "run_project", project="report", dry_run=True)
            run = await call(c, "run_project", project="report", plan_id=plan["plan_id"])
            assert not is_paused(folder_of(storage))
            assert (await wait_job(c, run["job_id"]))["state"] == "completed"

            # the user knows of it: the same file again changes nothing
            text = (folder_of(storage) / "project.yaml").read_text("utf-8")
            same = await call(c, "create_project", text=text, replace=True)
            assert "schedule_paused" not in same and not is_paused(folder_of(storage))
            # another schedule waits again, and other rules are only for the user
            other = text.replace("1d", "1h")
            again = await call(c, "create_project", text=other, replace=True)
            assert "schedule_paused" in again and paused_by(folder_of(storage)) == "agent"
            # neither may the runs that the user allowed get another source
            cli("schedule", "resume", "report", "--storage", str(storage))
            moved = other.replace("/file.bin", "/file.bin?all=1")
            again = await call(c, "create_project", text=moved, replace=True)
            assert "schedule_paused" in again and due() == 0
            fewer = moved.replace("last: 2", "last: 1")
            # what the user paused, no yes to a capture starts
            pause(folder_of(storage), "user")
            theirs = await call(c, "create_project", text=other, replace=True)
            assert "only the user" in theirs["schedule_paused"]
            assert paused_by(folder_of(storage)) == "user"
            refused = await failing(c, "create_project", text=fewer, replace=True)
            assert "captures keep report" in refused["message"]
        now[0] += DAY * 2
        assert due() == 0

    anyio.run(go)
    cli("schedule", "resume", "report", "--storage", str(storage))
    assert due() == 1


def test_fr_agt_23_a_queued_capture_keeps_the_project_of_the_question(
    tmp_path: Path, storage: Path, base_url: str
) -> None:
    """A job reads its project when it starts: until then an agent must not change it."""

    async def go() -> None:
        yes: Any = answer("accept")
        async with Client(build_server(config(tmp_path)), elicitation_callback=yes) as c:
            url = f"{base_url}/file.bin"
            await call(c, "create_project", url=url, name="report")
            text = (folder_of(storage) / "project.yaml").read_text("utf-8")
            wait = ("run", "report", "--queue", "--storage", str(storage))
            await anyio.to_thread.run_sync(lambda: cli(*wait))
            with Catalog.open(storage) as catalog:
                [job] = list_jobs(catalog, states=("queued",))
            other = text.replace("/file.bin", "/file.bin?all=1")
            refused = await failing(c, "create_project", text=other, replace=True)
            assert job["job_id"] in refused["message"] and "queued" in refused["message"]
            title = text.replace("title: ", "notes: a word\ntitle: ", 1)
            await call(c, "create_project", text=title, replace=True)
            await call(c, "cancel_job", job_id=job["job_id"])
            await call(c, "create_project", text=other, replace=True)

    anyio.run(go)


def test_fr_agt_23_a_project_that_is_not_stored_leaves_nothing(
    tmp_path: Path, storage: Path, base_url: str
) -> None:
    async def go() -> None:
        async with Client(build_server(config(tmp_path))) as c:
            head = 'maruvan: "1.0"\nkind: project\nname: report\ntitle: A\ndescription: B\n'
            target = f"target:\n  url: {base_url}/file.bin\n  type: file\n"
            unknown = "strategy: {id: file.http, options: {speed: 9}}\nschedule: {every: 1d}\n"
            await failing(c, "create_project", text=head + target + unknown)
            assert not folder_of(storage).exists()
            good = "strategy:\n  id: file.http\n"
            await call(c, "create_project", text=head + target + good)
            taken = head + target + good + "schedule: {every: 1d}\n"
            await failing(c, "create_project", text=taken)
            assert not is_paused(folder_of(storage))

    anyio.run(go)


# --- the upgrade --------------------------------------------------------------------------

OLD = (
    '# mine\nmaruvan: "1.0"   # the format\nkind: project\nname: report\ntitle: "Report"\n'
    "description: >-\n  maruvan: 1.0 is the format\ntarget:\n  url: {url}/file.bin\n"
    "  type: file\nstrategy: {{id: file.http}}\n"
)


def test_fr_prj_13_only_the_version_changes(tmp_path: Path) -> None:
    path = tmp_path / "report.yaml"
    before = OLD.format(url="https://example.org")
    path.write_text(before, "utf-8")
    assert upgrade_file(path, strategies(), dry_run=True).needed
    assert path.read_text("utf-8") == before and list(tmp_path.glob("report*")) == [path]
    done = upgrade_file(path, strategies())
    assert (done.old, done.new) == ("1.0", CURRENT) and PROJECT_FORMATS[-1] == CURRENT
    after = path.read_text("utf-8")
    assert after == before.replace('"1.0"', f'"{CURRENT}"')
    assert done.backup == tmp_path / "report.yaml.1.0.bak"
    assert done.backup.read_text("utf-8") == before
    again = upgrade_file(path, strategies())
    assert not again.needed and again.backup is None
    # an earlier copy stays: the next one gets a number
    path.write_text(before + "tags: [a]\n", "utf-8")
    assert upgrade_file(path, strategies()).backup == tmp_path / "report.yaml.1.0.bak2"
    assert done.backup.read_text("utf-8") == before


@pytest.mark.parametrize(
    ("line", "old"),
    [
        ("maruvan: '1.1'", "1.1"),
        ("maruvan: 1.0", "1.0"),
        ('maruvan : "1.2"', "1.2"),
        ("maruvan: 1.3", "1.3"),
    ],
)
def test_fr_prj_13_every_way_to_write_a_version(line: str, old: str) -> None:
    before, text = upgraded(f"{line}\nkind: project\nname: a\n", Path("a.yaml"))
    assert before == old
    assert parse_project_text(text).data["maruvan"] == CURRENT


def test_fr_prj_13_json_and_what_is_not_a_project() -> None:
    document = {"kind": "project", "maruvan": "1.0", "name": "a", "tags": ["é"]}
    _, text = upgraded(json.dumps(document), Path("a.json"))
    assert json.loads(text) == {**document, "maruvan": CURRENT} and "é" in text
    for other in ('maruvan: "9.0"\nkind: project\n', 'maruvan: "1.0"\nkind: template\n', "a: 1\n"):
        with pytest.raises(UsageError):
            upgraded(other, Path("a.yaml"))


def test_fr_prj_13_a_file_with_an_error_stays_as_it_is(tmp_path: Path) -> None:
    path = tmp_path / "report.yaml"
    before = OLD.format(url="https://example.org") + "speed: 9\n"
    path.write_text(before, "utf-8")
    with pytest.raises(InvalidProject):
        upgrade_file(path, strategies())
    assert path.read_text("utf-8") == before and list(tmp_path.glob("report*")) == [path]


def test_fr_prj_13_the_command(tmp_path: Path, storage: Path, base_url: str) -> None:
    mine = tmp_path / "work" / "report.yaml"
    mine.parent.mkdir()
    mine.write_text(OLD.format(url=base_url), "utf-8")
    where = ("--storage", str(storage))
    cli("run", str(mine), *where)
    stored = folder_of(storage) / "project.yaml"
    dry = cli("project", "upgrade", "--all", "--dry-run", "--json", *where)
    assert dry["dry_run"] and [one["changed"] for one in dry["files"]] == [True]
    assert load_project(stored).data["maruvan"] == "1.0"
    done = cli("project", "upgrade", "report", "--json", *where)
    assert done["files"][0]["from"] == "1.0" and done["files"][0]["to"] == CURRENT
    assert load_project(stored).data["maruvan"] == CURRENT
    assert (folder_of(storage) / SYNC_FILE).is_file()
    # the user's own file of the old format is no conflict, and neither is it upgraded
    cli("run", str(mine), *where)
    assert len(capture_dirs(folder_of(storage))) == 2
    cli("project", "upgrade", str(mine.parent), *where)
    assert load_project(mine).data["maruvan"] == CURRENT
    cli("run", str(mine), *where)
    # the copy beside it is no project
    assert sorted(one.name for one in mine.parent.iterdir()) == [
        "report.yaml",
        "report.yaml.1.0.bak",
    ]
    assert collect_project_files([mine.parent]) == ([mine], [])

    broken = mine.read_text("utf-8").replace(CURRENT, "1.0") + "speed: 9\n"
    (mine.parent / "broken.yaml").write_text(broken, "utf-8")
    mixed = cli("project", "upgrade", str(mine.parent), "--json", code=5)
    assert ["error" in one for one in mixed["files"]] == [True, False]
    cli("project", "upgrade", code=2)
    cli("project", "upgrade", "report", "--all", *where, code=2)
    cli("project", "upgrade", "nothing", *where, code=2)
