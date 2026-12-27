from __future__ import annotations

from pathlib import Path

import pytest

from conftest import DummyStrategy
from maruvan_core.project import (
    ProjectFileError,
    interpolate_env,
    load_project,
    parse_project_text,
    validate_project,
)

MINIMAL = """\
maruvan: "1.0"
kind: project
name: example
title: Example
description: Example project
target:
  url: https://example.org/
"""


def errors(text: str, **kwargs: object) -> list[str]:
    return [
        p.message
        for p in validate_project(parse_project_text(text), **kwargs)
        if p.severity == "error"
    ]  # type: ignore[arg-type]


def test_minimal_project_is_valid() -> None:
    assert errors(MINIMAL) == []


def test_example_is_valid_with_strategy(fixtures: Path) -> None:
    project = load_project(fixtures / "project-example.yaml")
    problems = validate_project(project, {DummyStrategy.id: DummyStrategy})  # type: ignore[dict-item]
    # the sections of later releases are valid and kept, with a warning each; the limits
    # this strategy has no option for are not applied (FR-JOB-16), and it saves everything
    # each time (FR-VER-02)
    assert all(p.severity == "warning" for p in problems)
    assert [p.path for p in problems] == [
        "limits.max_bytes",
        "limits.max_duration",
        "schedule.mode",
        "export",
        "llm",
    ]
    assert "does not apply to strategy cms.wordpress.hybrid" in problems[0].message


def test_fr_str_05_not_applied_sections_and_tls_verify_warn() -> None:
    text = MINIMAL + "network:\n  tls_verify: false\nlimits:\n  max_bytes: 1GB\n"
    problems = validate_project(parse_project_text(text))
    # limits are applied now (FR-JOB-16): no warning without a strategy to check them
    assert [(p.severity, p.path) for p in problems] == [("warning", "network.tls_verify")]
    assert validate_project(parse_project_text(MINIMAL)) == []


def test_json_is_accepted() -> None:
    text = (
        '{"maruvan": "1.0", "kind": "project", "name": "example", "title": "T", '
        '"description": "D", "target": {"url": "https://example.org/"}}'
    )
    assert errors(text) == []


def test_unknown_field_reports_line() -> None:
    project = parse_project_text(MINIMAL + "colour: red\n")
    problems = validate_project(project)
    assert len(problems) == 1
    assert "colour" in problems[0].message
    assert problems[0].line == 1  # additionalProperties errors point at the parent mapping


def test_nested_error_points_to_field() -> None:
    project = parse_project_text(MINIMAL + "network:\n  robots_policy: always\n")
    [problem] = validate_project(project)
    assert problem.path == "network.robots_policy"
    assert problem.line == 9


def test_extension_fields_are_allowed() -> None:
    assert errors(MINIMAL + "x-campaign: test\n") == []


@pytest.mark.parametrize(
    ("snippet", "expected"),
    [
        ("anchor: &a 1\n", "anchors"),
        ("tags: !custom [a]\n", "custom YAML tag"),
    ],
)
def test_unsafe_yaml_is_rejected(snippet: str, expected: str) -> None:
    with pytest.raises(ProjectFileError) as info:
        parse_project_text(MINIMAL + snippet)
    assert expected in str(info.value)


def test_alias_is_rejected() -> None:
    text = MINIMAL + "x-a: &base {k: v}\nx-b: *base\n"
    with pytest.raises(ProjectFileError) as info:
        parse_project_text(text)
    assert "aliases" in str(info.value)


def test_duplicate_keys_are_rejected() -> None:
    with pytest.raises(ProjectFileError):
        parse_project_text(MINIMAL + "title: Again\n")


def test_secrets_are_rejected() -> None:
    text = (
        MINIMAL + "strategy:\n  id: telegram.channel.mtproto\n  options:\n    api_hash: deadbeef\n"
    )
    messages = errors(text)
    assert any("secrets are not allowed" in m for m in messages)


@pytest.mark.parametrize(
    ("option", "listed", "allowed"),
    [
        ("api_key: api_key:drive", "[api_key:drive]", True),
        ("api_key: api_key:drive", "[]", False),
        ("api_key: api_key:drive", "[api_key:other]", False),
        ("api_key: AIzaSyExample", "[api_key:drive]", False),
        ("token: api_key:drive", "[api_key:drive]", False),
    ],
)
def test_fr_prj_04_an_option_may_name_a_listed_credential(
    option: str, listed: str, allowed: bool
) -> None:
    text = (
        MINIMAL + f"strategy:\n  id: cloud.gdrive.public\n  options:\n    {option}\n"
        f"credentials: {listed}\n"
    )
    refused = any("secrets are not allowed" in message for message in errors(text))
    assert refused is not allowed


def test_a_reference_outside_the_options_is_still_a_secret() -> None:
    text = MINIMAL + "x-a:\n  api_key: api_key:drive\ncredentials: [api_key:drive]\n"
    assert any("secrets are not allowed" in message for message in errors(text))


def test_unknown_strategy_is_a_warning() -> None:
    text = MINIMAL + "strategy:\n  id: cms.unknown.api\n"
    problems = validate_project(parse_project_text(text), {})
    assert [p.severity for p in problems] == ["warning"]


def test_strategy_options_are_validated() -> None:
    text = (
        MINIMAL
        + "strategy:\n  id: cms.wordpress.hybrid\n  options:\n"
        + "    download_media: maybe\n    extra_option: 1\n"
    )
    problems = validate_project(parse_project_text(text), {DummyStrategy.id: DummyStrategy})  # type: ignore[dict-item]
    paths = sorted(p.path for p in problems)
    assert paths == ["strategy.options.download_media", "strategy.options.extra_option"]
    assert all(p.line is not None for p in problems)


def test_newer_minor_format_is_a_warning() -> None:
    problems = validate_project(parse_project_text(MINIMAL.replace('"1.0"', '"1.7"')))
    assert [p.severity for p in problems] == ["warning"]


def test_interpolate_env() -> None:
    data = {
        "name": "${NOT_TOUCHED}",
        "network": {
            "proxy": "${PROXY}",
            "ca_bundle": "${CA:-/etc/ca.pem}",
            "user_agent": "cost $$5",
        },
        "export": [{"to": "${OUT}/wacz"}],
    }
    resolved, problems = interpolate_env(data, {"PROXY": "socks5://127.0.0.1:9050"})
    assert resolved["name"] == "${NOT_TOUCHED}"
    assert resolved["network"] == {
        "proxy": "socks5://127.0.0.1:9050",
        "ca_bundle": "/etc/ca.pem",
        "user_agent": "cost $5",
    }
    assert [p.path for p in problems] == ["export[0].to"]
    assert data["network"]["proxy"] == "${PROXY}"  # input is not modified
