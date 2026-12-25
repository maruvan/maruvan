"""The strategy choice card in the terminal (FR-CLI-12) and no questions without one (FR-CLI-02)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML
from typer.testing import CliRunner

import maruvan_cli.app as cli
from maruvan_cli.choice import card
from maruvan_core.drafts import AmbiguousChoice, choose
from maruvan_core.registry import discover_strategies

FIXTURES = Path(__file__).parent / "fixtures"


def detection(url: str = "https://example.org/2024/05/some-post/") -> dict[str, Any]:
    document = json.loads((FIXTURES / "detection-example.json").read_text(encoding="utf-8"))
    result: dict[str, Any] = copy.deepcopy(document)
    result["input"] = url
    return result


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """A person at the terminal; detection gives the WordPress site of the fixture."""
    monkeypatch.setattr(cli, "can_ask", lambda: True)
    monkeypatch.setattr(cli, "detect_sync", lambda url, **_: detection(url))
    monkeypatch.setenv("LANG", "en_US.UTF-8")


def new_project(tmp_path: Path, answers: str, *extra: str) -> tuple[Any, Path]:
    output = tmp_path / "project.yaml"
    result = CliRunner().invoke(
        cli.app,
        ["project", "new", "https://example.org/", "-o", str(output), *extra],
        input=answers,
    )
    return result, output


def strategy_of(path: Path) -> str:
    return str(YAML(typ="safe").load(path.read_text(encoding="utf-8"))["strategy"]["id"])


def test_fr_cli_12_the_card_shows_what_the_interface_shows() -> None:
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    document = detection()
    text = card(document, document["candidates"][0], strategies)
    lines = text.splitlines()
    assert lines[0] == "Detected: website.wordpress (site), Example Blog"
    assert "https://example.org/ · posts 1240 · pages 80 · media 3391" in text
    assert "from https://example.org/2024/05/some-post/" in text
    first = next(line for line in lines if line.startswith("  1. "))
    assert first.startswith("  1. cms.wordpress.api") and first.endswith("(recommended)")
    assert "     + Fast" in lines and "     - No page layout" in lines
    assert "     needs: tool:wparc" in lines
    assert "     estimate: requests 120, size 6.2 GB, time 40m00s" in lines
    assert any(line.startswith("  2. web.site.http") for line in lines)
    assert "     ! ~25 000 pages expected" in lines


def test_fr_str_16_the_card_does_not_repeat_the_numbers_of_the_resource() -> None:
    document = detection()
    candidate = document["candidates"][0]
    counted = {**candidate["estimate"], "requests": 57, "duration_s": 29}
    candidate["strategies"][0]["estimate"] = counted
    assert "     estimate: requests 57, time 29s" in card(document, candidate, {}).splitlines()


@pytest.mark.parametrize(
    ("locale", "language"),
    [("ru_RU.UTF-8", "ru"), ("en_US.UTF-8", "en"), ("hy_AM.UTF-8", "hy"), ("ja_JP.UTF-8", "en")],
)
def test_fr_str_15_the_commands_ask_for_the_language_of_the_locale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, locale: str, language: str
) -> None:
    asked: list[str] = []

    def one(url: str, **options: Any) -> dict[str, Any]:
        asked.append(options["language"])
        return detection(url)

    def many(urls: list[str], **options: Any) -> list[dict[str, Any]]:
        return [one(url, **options) for url in urls]

    monkeypatch.setattr(cli, "detect_sync", one)
    monkeypatch.setattr(cli, "detect_many_sync", many)
    for name in ("LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", locale)
    links = tmp_path / "links.txt"
    links.write_text("https://example.org/\n", encoding="utf-8")
    runner, policy = CliRunner(), ["--policy", "recommended"]
    for command in (
        ["detect", "https://example.org/", "--json"],
        ["project", "new", "https://example.org/", *policy, "-o", str(tmp_path / "p.yaml")],
        ["project", "new", "--from-file", str(links), *policy, "-o", str(tmp_path / "all")],
    ):
        result = runner.invoke(cli.app, command)
        assert result.exit_code == 0, result.output
    assert asked == [language] * 3


def test_fr_cli_12_project_new_asks_in_a_terminal(tmp_path: Path, terminal: None) -> None:
    result, output = new_project(tmp_path, "2\n")
    assert result.exit_code == 0, result.output
    assert strategy_of(output) == "web.site.http"
    assert "Detected: website.wordpress (site), Example Blog" in result.stderr
    assert "Choose a strategy, 1-2 or q to choose none [1]:" in result.stderr
    assert result.stdout.startswith("written:")  # the card does not mix with the result


def test_fr_cli_12_enter_takes_the_recommended_one(tmp_path: Path, terminal: None) -> None:
    result, output = new_project(tmp_path, "\n")
    assert result.exit_code == 0, result.output
    assert strategy_of(output) == "cms.wordpress.api"


def test_fr_cli_12_a_wrong_answer_is_asked_again(tmp_path: Path, terminal: None) -> None:
    result, output = new_project(tmp_path, "7\nnope\nweb.site.http\n")
    assert result.exit_code == 0, result.output
    assert result.stderr.count("answer a number from 1 to 2") == 2
    assert strategy_of(output) == "web.site.http"


@pytest.mark.parametrize("answers", ["q\n", ""])  # q, or the end of input
def test_fr_cli_12_no_choice_stops_with_the_list(
    tmp_path: Path, terminal: None, answers: str
) -> None:
    result, output = new_project(tmp_path, answers)
    assert result.exit_code == 2
    assert "several strategies apply to https://example.org/" in result.stderr
    assert not output.exists()


@pytest.mark.parametrize(
    "extra",
    [["--json"], ["--policy", "recommended"], ["--strategy", "web.site.http"]],
)
def test_fr_cli_12_no_questions_when_the_command_says_what_to_do(
    tmp_path: Path, terminal: None, extra: list[str]
) -> None:
    result, _ = new_project(tmp_path, "2\n", *extra)
    assert "Detected:" not in result.stderr
    assert "Choose a strategy" not in result.stderr


def test_fr_cli_02_no_questions_without_a_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "detect_sync", lambda url, **_: detection(url))
    result, output = new_project(tmp_path, "2\n")
    assert result.exit_code == 2
    assert "Detected:" not in result.stderr
    assert "choose one with --strategy or pass --policy recommended" in result.stderr
    assert not output.exists()


def test_fr_cli_12_policy_ask_asks_in_a_terminal(tmp_path: Path, terminal: None) -> None:
    result, output = new_project(tmp_path, "1\n", "--policy", "ask")
    assert result.exit_code == 0, result.output
    assert strategy_of(output) == "cms.wordpress.api"


def test_fr_cli_12_a_list_asks_for_each_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "can_ask", lambda: True)
    links = ["https://example.org/", "https://example.net/"]

    def fake(values: list[str], **_: object) -> list[dict[str, Any]]:
        return [detection(value) for value in values]

    monkeypatch.setattr(cli, "detect_many_sync", fake)
    source = tmp_path / "links.txt"
    source.write_text("\n".join(links) + "\n", encoding="utf-8")
    folder = tmp_path / "projects"
    result = CliRunner().invoke(
        cli.app,
        ["project", "new", "--from-file", str(source), "-o", str(folder)],
        input="2\ns\n",
    )
    assert result.exit_code == 2  # the skipped link still needs a choice
    assert result.stderr.count("Choose a strategy, 1-2 or s to skip this link") == 2
    [created] = sorted(folder.glob("*.yaml"))
    assert strategy_of(created) == "web.site.http"
    assert "1 created, 1 need a choice, 0 failed" in result.stderr


def test_fr_cli_12_choose_asks_only_when_nothing_else_picks() -> None:
    asked: list[str] = []

    def ask(_: dict[str, Any], candidate: dict[str, Any]) -> str | None:
        asked.append(candidate["canonical_url"])
        return "web.site.http"

    assert choose(detection(), ask=ask).strategy_id == "web.site.http"
    assert choose(detection(), policy="recommended", ask=ask).strategy_id == ("cms.wordpress.api")
    assert choose(detection(), strategy="cms.wordpress.api", ask=ask).strategy_id == (
        "cms.wordpress.api"
    )
    assert asked == ["https://example.org/"]
    with pytest.raises(AmbiguousChoice):  # an answer that is not one of the options
        choose(detection(), ask=lambda *_: "file.http")
