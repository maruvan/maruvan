from __future__ import annotations

import os
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import keyring
import pytest
from keyring.backends.null import Keyring as NullKeyring
from pydantic import BaseModel, ConfigDict

from capture_contract import check_capture
from keyring_fixture import KEYRING_FILE_ENV, FileKeyring
from maruvan_cli.logfile import LOG_ENV
from maruvan_core import history as history_module
from maruvan_core import search as search_module
from maruvan_core.catalog import db as catalog_db
from maruvan_core.containers import ENGINE_ENV
from maruvan_core.diskspace import RESERVE_ENV
from maruvan_core.pacing import PACING_ENV
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import Assessment, Capability, ResourceCandidate, RunOutput
from maruvan_core.settings import SETTINGS_ENV
from maruvan_core.toolinstall import INDEX_ENV

FIXTURES = Path(__file__).parent / "fixtures"


class DummyOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    download_media: bool = True
    max_file_bytes: str = "500MB"
    web_include: list[str] = ["posts", "pages"]


class DummyStrategy:
    """Minimal strategy used to exercise the plugin API in tests."""

    id: ClassVar[str] = "cms.wordpress.hybrid"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {
        "en": "WordPress: API and web copy",
        "ru": "WordPress: API и веб-копия",
    }
    description: ClassVar[dict[str, str]] = {"en": "Test strategy"}
    resource_types: ClassVar[frozenset[str]] = frozenset({"website.wordpress"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"resumable", "warc_output"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ("tool:wparc",)
    Options: ClassVar[type[BaseModel]] = DummyOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        return Assessment(applicable=True, score=0.9)

    async def estimate(
        self, ctx: Any, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        return {"estimate": {"requests": 1}}

    async def run(self, ctx: Any, candidate: ResourceCandidate, options: BaseModel) -> RunOutput:
        return RunOutput()


def _keep_away(patch: pytest.MonkeyPatch, folder: Path) -> None:
    """Sets what keeps Maruvan, and the processes that a test starts, away from the user."""
    # the turns of hosts that processes share, never in the user's cache (FR-NET-15)
    patch.setenv(PACING_ENV, str(folder / "pacing.sqlite"))
    # not there at first, never the one of the user (FR-STO-14)
    patch.setenv(SETTINGS_ENV, str(folder / "maruvan" / "config.yaml"))
    # the log of ``maruvan serve`` (NFR-MAINT-07)
    patch.setenv(LOG_ENV, str(folder / "log"))
    # a tool whose newest version is asked for: never at PyPI (FR-TOOL-04)
    patch.setenv(INDEX_ENV, "http://127.0.0.1:9")
    # never the Docker of the user (FR-TOOL-06): a test that needs one has a fake
    patch.setenv(ENGINE_ENV, "maruvan-has-no-engine-in-tests")
    # never the keyring of the user (FR-AUTH-02)
    patch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    # captures do not pause on a nearly full disk of the machine; the tests of FR-JOB-09
    # remove this and give a disk of their own
    patch.setenv(RESERVE_ENV, "0")


def _check_captures(patch: pytest.MonkeyPatch) -> None:
    """Every capture that is finalized is checked against what its strategy declares:
    entity kinds, platform, the schema of ``extra``, raw formats (FR-ENT-08, FR-ENT-09)."""
    original = PackageWriter.finalize

    def finalize(self: PackageWriter, **kwargs: Any) -> Path:
        final = original(self, **kwargs)
        check_capture(final)
        return final

    patch.setattr(PackageWriter, "finalize", finalize)


@pytest.fixture(scope="session", autouse=True)
def _session_guards(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """For the fixtures of modules, which run before those of a test. The contract of captures
    is set only here, once for all tests, so no capture is checked twice."""
    with pytest.MonkeyPatch.context() as patch:
        _keep_away(patch, tmp_path_factory.mktemp("session"))
        _check_captures(patch)
        yield


@pytest.fixture(autouse=True)
def _guards(tmp_path_factory: pytest.TempPathFactory) -> Iterator[pytest.MonkeyPatch]:
    """The same for each test, with files of its own. This is not done with the fixture
    ``monkeypatch``: tests of interrupted captures undo that one before they resume."""
    with pytest.MonkeyPatch.context() as patch:
        _keep_away(patch, tmp_path_factory.mktemp("user"))
        yield patch


@pytest.fixture(autouse=True)
def _user_cache(tmp_path_factory: pytest.TempPathFactory, _guards: pytest.MonkeyPatch) -> Path:
    """Search indexes and catalogs of storages that cannot be written go to a temporary
    folder, never to the user's cache (ADR-0030, ADR-0032)."""
    folder = tmp_path_factory.mktemp("user-cache")
    _guards.setattr(search_module, "user_cache_root", lambda: folder)
    _guards.setattr(catalog_db, "user_cache_root", lambda: folder)
    _guards.setattr(history_module, "user_cache_root", lambda: folder)
    return folder


@pytest.fixture(autouse=True)
def _no_keyring() -> Iterator[None]:
    """Tests never see the keyring of the user (FR-AUTH-02): there is none, for the processes
    a test starts too. The fixture ``os_keyring`` gives one made of a file."""
    before = keyring.core._keyring_backend
    keyring.set_keyring(NullKeyring())
    yield
    keyring.core._keyring_backend = before


@pytest.fixture
def os_keyring(_no_keyring: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FileKeyring:
    """A keyring of the test, shared with the processes it starts."""
    monkeypatch.setenv(KEYRING_FILE_ENV, str(tmp_path / "os-keyring.json"))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring_fixture.FileKeyring")
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join([str(Path(__file__).parent), os.environ.get("PYTHONPATH", "")]),
    )
    fake = FileKeyring()
    keyring.set_keyring(fake)
    return fake


@pytest.fixture
def fixtures() -> Path:
    return FIXTURES


@pytest.fixture
def refused_port() -> int:
    """A local port with nothing listening: connections to it are refused."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port
