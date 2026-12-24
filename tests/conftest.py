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
from maruvan_core import search as search_module
from maruvan_core.catalog import db as catalog_db
from maruvan_core.diskspace import RESERVE_ENV
from maruvan_core.pacing import PACING_ENV
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import Assessment, Capability, ResourceCandidate, RunOutput
from maruvan_core.settings import SETTINGS_ENV

FIXTURES = Path(__file__).parent / "fixtures"


class DummyOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    download_media: bool = True
    max_media_bytes: str = "500MB"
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


@pytest.fixture(autouse=True)
def _capture_contract() -> Iterator[None]:
    """Every capture a test finalizes is checked against what its strategy declares:
    entity kinds, platform, the schema of ``extra``, raw formats (FR-ENT-08, FR-ENT-09).

    The patch is not one of the fixture ``monkeypatch``: tests of interrupted captures undo
    those before they resume."""
    original = PackageWriter.finalize

    def finalize(self: PackageWriter, **kwargs: Any) -> Path:
        final = original(self, **kwargs)
        check_capture(final)
        return final

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(PackageWriter, "finalize", finalize)
        yield


@pytest.fixture(autouse=True)
def _user_cache(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Search indexes and catalogs of storages that cannot be written go to a temporary
    folder, never to the user's cache (ADR-0030, ADR-0032)."""
    folder = tmp_path_factory.mktemp("user-cache")
    monkeypatch.setattr(search_module, "user_cache_root", lambda: folder)
    monkeypatch.setattr(catalog_db, "user_cache_root", lambda: folder)
    return folder


@pytest.fixture(autouse=True)
def _pacing_file(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The turns of hosts shared by Maruvan processes go to a file of the test, never to the
    user's cache (FR-NET-15); processes a test starts inherit it."""
    path = tmp_path_factory.mktemp("pacing") / "pacing.sqlite"
    monkeypatch.setenv(PACING_ENV, str(path))
    return path


@pytest.fixture(autouse=True)
def _settings_file(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """The settings file of a test, not there at first, never the one of the user
    (FR-STO-14); processes a test starts inherit it."""
    path = tmp_path_factory.mktemp("config") / "maruvan" / "config.yaml"
    monkeypatch.setenv(SETTINGS_ENV, str(path))
    return path


@pytest.fixture(autouse=True)
def _log_folder(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The log of ``maruvan serve`` goes to a folder of the test (NFR-MAINT-07)."""
    folder = tmp_path_factory.mktemp("log")
    monkeypatch.setenv(LOG_ENV, str(folder))
    return folder


@pytest.fixture(autouse=True)
def _no_keyring(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Tests never see the keyring of the user (FR-AUTH-02): there is none, for the processes
    a test starts too. The fixture ``os_keyring`` gives one made of a file."""
    before = keyring.core._keyring_backend
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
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


@pytest.fixture(autouse=True)
def _disk_reserve(monkeypatch: pytest.MonkeyPatch) -> None:
    """Captures in tests do not pause on a nearly full disk of the machine; the tests of
    FR-JOB-09 remove this and give a disk of their own."""
    monkeypatch.setenv(RESERVE_ENV, "0")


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
