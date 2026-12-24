"""What the shared fixtures of ``conftest.py`` promise to every test."""

from __future__ import annotations

import os

import pytest

from maruvan_cli.logfile import LOG_ENV
from maruvan_core.diskspace import RESERVE_ENV
from maruvan_core.pacing import PACING_ENV
from maruvan_core.settings import SETTINGS_ENV

NAMES = (RESERVE_ENV, PACING_ENV, SETTINGS_ENV, LOG_ENV, "PYTHON_KEYRING_BACKEND")


@pytest.fixture(scope="module")
def of_the_module() -> dict[str, str | None]:
    return {name: os.environ.get(name) for name in NAMES}


def test_fixtures_of_modules_are_kept_away_too(of_the_module: dict[str, str | None]) -> None:
    """They run before the fixtures of a test."""
    assert all(of_the_module.values()) and of_the_module[RESERVE_ENV] == "0"
    assert of_the_module[SETTINGS_ENV] != os.environ[SETTINGS_ENV]


def test_undo_keeps_a_test_away_from_the_files_of_the_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tests of interrupted captures call ``undo`` before they resume."""
    before = {name: os.environ[name] for name in NAMES}
    monkeypatch.setenv(SETTINGS_ENV, "/nowhere")
    monkeypatch.undo()
    assert {name: os.environ[name] for name in NAMES} == before
