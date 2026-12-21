"""Plugin API versions, plugin metadata and permissions (FR-PLG-02, FR-PLG-03, FR-PLG-04)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

import pytest
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

import maruvan_core.registry as registry
import maruvan_schemas
from conftest import DummyStrategy
from maruvan_cli.app import app
from maruvan_core.credentials import Credentials
from maruvan_core.describe import describe
from maruvan_core.errors import UsageError
from maruvan_core.events import Emitter
from maruvan_core.plugin_api import (
    OLDEST_PLUGIN_API,
    PLUGIN_API_VERSION,
    credential_kinds,
    permissions_of,
    plugin_api_problem,
)
from maruvan_core.runner import RunRequest, run_project


class Newer(DummyStrategy):
    id: ClassVar[str] = "test.newer"
    plugin_api: ClassVar[str] = "0.99"


class Older(DummyStrategy):
    id: ClassVar[str] = "test.older"
    plugin_api: ClassVar[str] = "0.0"


class Current(DummyStrategy):
    id: ClassVar[str] = "test.current"
    plugin_api: ClassVar[str] = PLUGIN_API_VERSION
    permissions: ClassVar[frozenset[str]] = frozenset({"network", "credentials:client_cert"})
    requires: ClassVar[tuple[str, ...]] = ()


class EntryPoint:
    def __init__(self, name: str, obj: object) -> None:
        self.name = name
        self.obj = obj

    def load(self) -> object:
        return self.obj


def broken() -> object:
    raise ImportError("no module named telethon2")


class Broken(EntryPoint):
    def load(self) -> object:
        return broken()


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Four strategy plugins: one usable, one too new, one too old, one that fails."""
    plugins = [
        EntryPoint("test.current", Current),
        EntryPoint("test.newer", Newer),
        EntryPoint("test.older", Older),
        Broken("test.broken", None),
    ]

    def entry_points(group: str) -> list[Any]:
        return plugins if group == "maruvan.strategies" else []

    monkeypatch.setattr(registry, "entry_points", entry_points)


def test_fr_plg_02_the_api_versions_a_plugin_may_be_written_for() -> None:
    assert (PLUGIN_API_VERSION, OLDEST_PLUGIN_API) == ("0.2", "0.1")
    assert plugin_api_problem(Current) is None
    assert plugin_api_problem(DummyStrategy) is None  # says nothing: written for 0.1
    newer = plugin_api_problem(Newer)
    assert newer is not None and "update maruvan" in newer
    older = plugin_api_problem(Older)
    assert older is not None and "update the plugin" in older and "0.1 to 0.2" in older

    class Odd:
        plugin_api = "two"

    assert "is not a version" in (plugin_api_problem(Odd) or "")


def test_fr_plg_02_an_incompatible_plugin_is_disabled_with_the_reason(installed: None) -> None:
    with pytest.warns(UserWarning) as warned:
        entries = registry.discover_strategies()
    assert [entry.strategy.id for entry in entries] == ["test.current"]
    messages = " | ".join(str(w.message) for w in warned)
    assert "'test.newer' written for plugin API 0.99" in messages
    assert "'test.older' written for plugin API 0.0" in messages
    assert "'test.broken' failed to load: no module named telethon2" in messages

    enabled, disabled = registry.plugin_report()
    assert [item["name"] for item in enabled] == ["test.current"]
    reasons = {plugin.name: plugin.reason for plugin in disabled}
    assert set(reasons) == {"test.newer", "test.older", "test.broken"}
    assert reasons["test.newer"].endswith("update maruvan")

    with pytest.warns(UserWarning):
        document = describe()
    Draft202012Validator(maruvan_schemas.load("describe")).validate(document)
    assert document["plugin_api_oldest"] == "0.1"
    assert {p["name"] for p in document["disabled_plugins"]} == set(reasons)
    [strategy] = document["strategies"]
    assert strategy["plugin_api"] == "0.2"
    assert strategy["permissions"] == ["credentials:client_cert", "network"]


def test_fr_plg_03_built_in_plugins_carry_their_metadata() -> None:
    result = CliRunner().invoke(app, ["plugins", "list", "--json"])
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["plugin_api"] == PLUGIN_API_VERSION and document["disabled"] == []
    by_name = {(p["group"], p["name"]): p for p in document["plugins"]}
    browser = by_name[("maruvan.strategies", "web.page.browser")]
    assert browser["distribution"]["name"] == "maruvan-strategies"
    assert browser["distribution"]["license"] and browser["distribution"]["url"]
    assert browser["permissions"] == [
        "browser",
        "credentials:browser_profile",
        "credentials:client_cert",
        "network",
    ]
    assert by_name[("maruvan.strategies", "import.mail")]["permissions"] == []  # offline
    assert ("maruvan.detectors", "wordpress") in by_name

    text = CliRunner().invoke(app, ["plugins", "list"])
    assert text.exit_code == 0
    assert "web.page.browser" in text.stdout and "permissions: browser" in text.stdout


def test_fr_plg_04_permissions_and_their_defaults() -> None:
    assert permissions_of(DummyStrategy) == frozenset({"network"})  # declares nothing
    assert credential_kinds(DummyStrategy) == frozenset()
    assert credential_kinds(Current) == frozenset({"client_cert"})
    credentials = Credentials(("browser_profile:work",), allowed=frozenset({"client_cert"}))
    with pytest.raises(UsageError, match="does not declare credentials:browser_profile"):
        credentials.browser_profile("browser_profile:work")


def test_fr_plg_04_a_project_cannot_give_a_strategy_undeclared_credentials(
    tmp_path: Path,
) -> None:
    project = tmp_path / "blog.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: blog\ntitle: Blog\ndescription: Test.\n'
        "target:\n  url: https://example.org/\n"
        f"strategy:\n  id: {Current.id}\n"
        "credentials:\n  - browser_profile:work\n  - cookies:site\n",
        encoding="utf-8",
    )
    result = run_project(
        RunRequest(
            path=project,
            storage_root=tmp_path / "storage",
            events=Emitter(None),
            strategies={Current.id: Current},  # type: ignore[dict-item]
        )
    )
    assert result.exit_code == 2
    assert result.message is not None
    assert "does not declare credentials:browser_profile" in result.message
    assert "cookies:site" not in result.message  # not a kind this release resolves
