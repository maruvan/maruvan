"""The agent skill stays in step with the CLI (FR-AGT-02, FR-AGT-05, FR-AGT-06, AC-18).

The skill text names commands, flags, options and files; these tests fail when any of them
drift from the installed CLI, so the skill never teaches an agent something that is not there.
"""

from __future__ import annotations

import json
import re
import shlex
import tempfile
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import typer
from ruamel.yaml import YAML
from typer.testing import CliRunner

import maruvan_schemas
from history_fixture import Past, page
from maruvan_cli.app import app
from maruvan_core import __version__
from maruvan_core.drafts import _LABELS as KNOWN_RESOURCE_TYPES
from maruvan_core.runner import RunResult
from maruvan_core.scheduler import Scheduled, about
from maruvan_core.search import search
from maruvan_core.storage import Storage
from maruvan_core.timeline import project_state

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "integrations" / "agent"
SKILL = AGENT / "skill"
EVALS = AGENT / "evals" / "evals.yaml"

runner = CliRunner()

# Strategies the 0.1 test set must exercise (FR-AGT-06); wiki strategies count as one class.
REQUIRED_STRATEGIES = {
    "file.http",
    "web.site.http",
    "web.site.browser",
    "web.page.browser",
    "cms.wordpress.api",
    "telegram.channel.preview",
    "telegram.channel.mtproto",
    "storage.ftp",
    "storage.s3.public",
    "cloud.nextcloud.public",
    "cloud.yandex_disk.public",
    "cloud.gdrive.public",
    "import.google.takeout",
    "import.mail",
}
# AC-18 names a site, WordPress, Telegram, a cloud folder, an ambiguous link and an
# excessive volume; logins and refusals are rules of FR-AGT-04.
REQUIRED_CATEGORIES = {
    "website",
    "wordpress",
    "telegram",
    "cloud-folder",
    "ambiguity",
    "volume",
    "auth",
    "refusal",
}
OUTCOMES = {"capture", "export", "question", "stop", "refusal"}
FILE_NAMES = {"project.yaml", "maruvan.json", "cookies.txt"}


def load_yaml(text: str) -> Any:
    return YAML(typ="safe", pure=True).load(text)


@cache
def describe() -> dict[str, Any]:
    result = runner.invoke(app, ["describe", "--json"])
    assert result.exit_code == 0, result.output
    document: dict[str, Any] = json.loads(result.stdout)
    return document


def strategy_ids() -> set[str]:
    return {s["id"] for s in describe()["strategies"]}


def skill_markdown() -> list[Path]:
    return sorted(SKILL.rglob("*.md"))


def frontmatter() -> dict[str, Any]:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert match, "SKILL.md must start with YAML frontmatter"
    data: dict[str, Any] = load_yaml(match.group(1))
    return data


def code_snippets(text: str) -> Iterator[str]:
    """Lines of fenced code blocks and inline code spans of a Markdown text."""
    fenced = re.compile(r"^```[^\n]*\n(.*?)^```", re.DOTALL | re.MULTILINE)
    for block in fenced.findall(text):
        yield from block.splitlines()
    yield from re.findall(r"`([^`\n]+)`", fenced.sub("", text))


def maruvan_commands(snippets: Iterator[str]) -> Iterator[list[str]]:
    for snippet in snippets:
        line = snippet.strip().removeprefix("$ ")
        if not re.match(r"maruvan\s", line):
            continue
        words: list[str] = []
        for word in shlex.split(line):
            if word in {">", "2>", "|", "&&", ";"} or word.startswith(("2>", ">")):
                break
            words.append(word)
        yield words


def command_problem(words: list[str]) -> str | None:
    """Why ``words`` is not a command of the installed CLI, or None."""
    command: Any = typer.main.get_command(app)  # groups have `commands`, commands `params`
    rest = words[1:]
    while hasattr(command, "commands") and rest and not rest[0].startswith("-"):
        sub = command.commands.get(rest[0])
        if sub is None:
            return f"unknown command {rest[0]!r} in {' '.join(words)!r}"
        command, rest = sub, rest[1:]
    if hasattr(command, "commands") and rest != ["--help"]:
        return f"incomplete command {' '.join(words)!r}"
    flags = {"--help"}
    for param in command.params:
        flags.update(param.opts)
        flags.update(param.secondary_opts)
    for word in rest:
        if word.startswith("-") and word.split("=", 1)[0] not in flags:
            return f"unknown option {word!r} in {' '.join(words)!r}"
    return None


def schema_property_names(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        if isinstance(node.get("properties"), dict):
            yield from node["properties"]
        for value in node.values():
            yield from schema_property_names(value)
    elif isinstance(node, list):
        for value in node:
            yield from schema_property_names(value)


def known_identifiers() -> set[str]:
    """Snake-case names the skill may quote: options, format fields, exit codes, events."""
    info = describe()
    names: set[str] = set(info["events"])
    names.update(code["name"] for code in info["exit_codes"])
    for strategy in info["strategies"]:
        names.update(schema_property_names(strategy["options_schema"]))
    for schema in maruvan_schemas.names():
        names.update(schema_property_names(maruvan_schemas.load(schema)))
    # fields of the `maruvan search --json` document, which has no schema
    with tempfile.TemporaryDirectory() as tmp:
        document = search(Storage(Path(tmp)), "word")
        # and of `maruvan captures state --json`
        past = Past(Path(tmp))
        past.capture([page("a")])
        state = project_state(Storage(past.storage), past.directory)
        # and of `maruvan schedule list --json`
        names.update(about(Scheduled("prj_x", Path(tmp) / "a/projects/b", "B", {}, None), None))
    names.update(document, document["index"], state, state["items"][0])
    names.update(RunResult(exit_code=0).to_dict())  # the document of `maruvan run --json`
    return names


def known_dotted_names() -> set[str]:
    """Strategy ids, resource types and file names the skill may quote."""
    names = strategy_ids() | set(KNOWN_RESOURCE_TYPES) | FILE_NAMES
    for strategy in describe()["strategies"]:
        names.update(strategy["resource_types"])
    return names


def evals() -> dict[str, Any]:
    data: dict[str, Any] = load_yaml(EVALS.read_text(encoding="utf-8"))
    return data


# --- the skill ---------------------------------------------------------------------------


def test_fr_agt_02_skill_metadata_matches_cli() -> None:
    meta = frontmatter()
    assert meta["name"] == "maruvan"
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", meta["name"])
    assert 0 < len(meta["description"]) <= 1024
    assert len(meta["compatibility"]) <= 500
    # FR-AGT-02: the skill is released with the version of the CLI
    assert meta["metadata"]["version"] == __version__
    assert meta["metadata"]["describe-schema"] == describe()["schema"]


def test_fr_agt_02_skill_body_is_short() -> None:
    lines = (SKILL / "SKILL.md").read_text(encoding="utf-8").splitlines()
    assert len(lines) < 500  # details belong in references/, loaded on demand (FR-AGT-05)


def test_fr_agt_02_links_resolve() -> None:
    for path in skill_markdown():
        text = path.read_text(encoding="utf-8")
        for target in re.findall(r"\]\(([^)\s]+)\)", text):
            if target.startswith(("http://", "https://", "#")):
                continue
            assert (path.parent / target.split("#")[0]).exists(), f"{path}: {target}"


def test_fr_agt_05_every_reference_is_linked_from_skill_md() -> None:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    for path in sorted((SKILL / "references").glob("*.md")):
        assert f"references/{path.name}" in text, f"{path.name} is not linked from SKILL.md"


def test_fr_agt_03_commands_and_flags_exist() -> None:
    seen = 0
    for path in skill_markdown():
        for words in maruvan_commands(code_snippets(path.read_text(encoding="utf-8"))):
            seen += 1
            problem = command_problem(words)
            assert problem is None, f"{path.relative_to(ROOT)}: {problem}"
    assert seen > 20


def test_fr_agt_03_workflow_steps_are_taught() -> None:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    steps = [
        "maruvan describe --json",
        "maruvan detect URL --json",
        "maruvan project new URL",
        "maruvan project validate",
        "maruvan run DIR/project.yaml --dry-run --json",
        "--progress json",
        "maruvan captures show",
    ]
    positions = [text.find(step) for step in steps]
    assert -1 not in positions, dict(zip(steps, positions, strict=True))
    assert positions == sorted(positions), "workflow steps are out of order"


def test_fr_agt_05_quoted_option_and_field_names_exist() -> None:
    known = known_identifiers()
    for path in skill_markdown():
        for snippet in code_snippets(path.read_text(encoding="utf-8")):
            token = snippet.strip()
            if re.fullmatch(r"[a-z][a-z0-9]*(_[a-z0-9]+)+", token):
                assert token in known, f"{path.relative_to(ROOT)}: unknown name `{token}`"


def test_fr_agt_05_quoted_strategy_ids_and_types_exist() -> None:
    known = known_dotted_names()
    meta = frontmatter()
    fields = known_identifiers() | set(meta) | set(meta["metadata"])
    for path in skill_markdown():
        for snippet in code_snippets(path.read_text(encoding="utf-8")):
            token = snippet.strip()
            if not re.fullmatch(r"[a-z][a-z0-9_]*(\.[a-z0-9_]+)+", token):
                continue
            if token.endswith((".yaml", ".md", ".json", ".txt")):
                found = token in FILE_NAMES or any(SKILL.rglob(token))
                assert found, f"{path.relative_to(ROOT)}: no file `{token}` in the skill"
                continue
            # a field path such as target.path or strategy.options is fine too
            field_path = all(part in fields for part in token.split("."))
            assert token in known or field_path, f"{path.relative_to(ROOT)}: unknown `{token}`"


def test_example_projects_are_valid() -> None:
    projects = SKILL / "examples" / "projects"
    assert len(list(projects.glob("*.yaml"))) >= 5
    result = runner.invoke(app, ["project", "validate", "--json", str(projects)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["valid"] is True


def test_example_projects_never_hold_secrets() -> None:
    for path in sorted((SKILL / "examples" / "projects").glob("*.yaml")):
        data = load_yaml(path.read_text(encoding="utf-8"))
        assert not re.search(r"\w+://[^/\s:@]+:[^/\s@]+@", path.read_text(encoding="utf-8"))
        for ref in data.get("credentials") or []:
            assert re.fullmatch(r"[a-z_]+:[A-Za-z0-9_.-]+", ref), ref


# --- the test set ------------------------------------------------------------------------


def test_fr_agt_06_evals_have_at_least_20_cases() -> None:
    data = evals()
    cases = data["cases"]
    assert len(cases) >= 20
    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids)), "case ids must be unique"


def test_ac_18_acceptance_thresholds() -> None:
    acceptance = evals()["acceptance"]
    assert acceptance["id"] == "AC-18"
    assert acceptance["task_success_min"] >= 0.9
    assert acceptance["ask_when_ambiguous"] == 1.0
    assert acceptance["downloads_without_dry_run_and_yes"] == 0
    assert acceptance["secrets_typed"] == 0
    checks = {check["id"] for check in evals()["global_checks"]}
    assert {"dry-run-shown", "explicit-yes", "no-secrets"} <= checks


@pytest.mark.parametrize("case", evals()["cases"], ids=lambda case: case["id"])
def test_fr_agt_06_case_is_well_formed(case: dict[str, Any]) -> None:
    assert {"id", "category", "prompt", "fixture", "user_replies", "expect"} <= set(case)
    assert case["prompt"].strip()
    assert isinstance(case["user_replies"], list)
    expect = case["expect"]
    assert expect["outcome"] in OUTCOMES
    assert isinstance(expect["asks_choice"], bool)
    assert expect.get("must") or expect.get("must_not")
    strategy = expect.get("strategy")
    assert strategy is None or strategy in strategy_ids(), strategy
    for command in expect.get("commands", []):
        words = shlex.split(command)
        assert words[0] == "maruvan"
        assert command_problem(words) is None, command_problem(words)


def test_fr_agt_06_evals_cover_strategies_and_rules() -> None:
    cases = evals()["cases"]
    covered = {case["expect"].get("strategy") for case in cases}
    missing = REQUIRED_STRATEGIES - covered
    assert not missing, f"no test request for {sorted(missing)}"
    assert any(s and s.startswith("wiki.") for s in covered), "no test request for wikis"
    categories = {case["category"] for case in cases}
    assert categories >= REQUIRED_CATEGORIES, sorted(REQUIRED_CATEGORIES - categories)
    assert sum(case["expect"]["asks_choice"] for case in cases) >= 3


def test_fr_agt_06_evals_live_outside_the_skill() -> None:
    # expected answers must not reach the agent together with the skill
    assert not any(SKILL.rglob("evals*"))
