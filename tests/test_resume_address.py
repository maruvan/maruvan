"""An interrupted capture goes on only for the source it was begun with (FR-JOB-06): one that has
the address of one source and the content of another would say what is not true."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

import pytest
from pydantic import BaseModel

import test_import_mail as mail
import test_storage_s3 as s3
from http_server import serve
from maruvan_core.errors import Blocked
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import Assessment, Capability, ResourceCandidate, RunOutput
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_strategies.mail import storage as mail_storage
from maruvan_strategies.s3 import storage as s3_storage
from maruvan_strategies.web_site_http import Crawl
from s3_server import S3Config, S3Object, serve_s3


class Stop(BaseException):
    """Ends a run in the middle, as a kill does."""


class NoOptions(BaseModel):
    pass


class Notes:
    """A source whose content is its address. A run is blocked after the first file as long as
    ``blocked`` is set, and the next one saves the second file."""

    id: ClassVar[str] = "test.notes"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {"en": "Notes"}
    description: ClassVar[dict[str, str]] = {"en": "Test strategy"}
    resource_types: ClassVar[frozenset[str]] = frozenset({"website"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset({"resumable"})
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ()
    Options: ClassVar[type[BaseModel]] = NoOptions
    blocked: ClassVar[bool] = False

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        return Assessment(applicable=True, score=0.9)

    async def estimate(self, ctx: Any, candidate: ResourceCandidate, options: Any) -> Any:
        return {}

    async def run(self, ctx: Any, candidate: ResourceCandidate, options: Any) -> RunOutput:
        first = ctx.require_package().path("files/first.txt")
        if not first.exists():
            first.write_text(candidate.canonical_url, encoding="utf-8")
        if type(self).blocked:
            raise Blocked("HTTP 429: the source limits requests; try again later")
        second = ctx.require_package().path("files/second.txt")
        second.write_text(candidate.canonical_url, encoding="utf-8")
        return RunOutput()


class Closed(Notes):
    """It cannot be resumed: only a package that has everything is closed by the next run."""

    id: ClassVar[str] = "test.closed"
    capabilities: ClassVar[frozenset[Capability]] = frozenset()


class Knows(Notes):
    """It finds out by itself whether an address leads to the source that it knows."""

    id: ClassVar[str] = "test.knows"
    checks_source: ClassVar[bool] = True


class Runs:
    """Runs of one project whose address or another part of the file (``more``) changes."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folder, self.patch = tmp_path, monkeypatch
        self.said: list[str] = []

    def __call__(
        self,
        cls: type[Notes],
        address: str,
        *,
        blocked: bool = False,
        more: str = "",
        **request: Any,
    ) -> RunResult:
        path = self.folder / "notes.yaml"
        path.write_text(
            'maruvan: "1.2"\nkind: project\nname: notes\ntitle: Notes\ndescription: Test.\n'
            f"target:\n  url: {json.dumps(address)}\nstrategy:\n  id: {cls.id}\n{more}",
            encoding="utf-8",
        )
        self.said.clear()
        self.patch.setattr(Notes, "blocked", blocked)
        return run_project(
            RunRequest(
                path=path,
                storage_root=self.folder / "storage",
                events=Emitter(lambda event: self.said.append(str(event.get("message")))),
                strategies={cls.id: cls},  # type: ignore[dict-item]
                **request,
            )
        )

    def interrupt(self, cls: type[Notes], address: str, more: str = "") -> Path:
        assert self(cls, address, blocked=True, more=more).exit_code == ExitCode.BLOCKED
        [partial] = kept(self.folder / "storage", "partial")
        return partial


@pytest.fixture
def runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Runs:
    return Runs(tmp_path, monkeypatch)


def kept(storage: Path, suffix: str) -> list[Path]:
    return sorted(storage.glob(f"collections/*/projects/*/captures/*.{suffix}"))


def state_of(partial: Path) -> dict[str, Any]:
    state: dict[str, Any] = json.loads(
        (partial / "maruvan-resume.json").read_text(encoding="utf-8")
    )
    return state


def texts(capture: Path | None) -> dict[str, str]:
    assert capture is not None
    return {p.name: p.read_text(encoding="utf-8") for p in (capture / "data/files").iterdir()}


# --- built-in strategies ----------------------------------------------------------------------


def test_fr_job_06_another_bucket_starts_a_new_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = {"other.txt": S3Object(b"of the other bucket")}
    storage = tmp_path / "storage"
    original = s3_storage.S3Crawl._save
    calls = {"n": 0}

    async def failing_save(self: Any, *args: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            raise Stop
        await original(self, *args)

    with serve_s3(S3Config({"public": s3.make_bucket(), "other": other})) as server:
        with monkeypatch.context() as patch:
            patch.setattr(s3_storage.S3Crawl, "_save", failing_save)
            with pytest.raises(Stop):
                s3.run(s3.write_project(tmp_path, f"{server}/public/"), storage)
        [partial] = kept(storage, "partial")
        saved = s3.files_of(partial)
        assert len(saved) == 2

        events: list[dict[str, Any]] = []
        result = s3.run(s3.write_project(tmp_path, f"{server}/other/"), storage, events)
    assert result.exit_code == 0 and result.capture_dir and result.manifest, result.message
    assert result.manifest["project"]["canonical_url"] == f"{server}/other/"
    assert s3.files_of(result.capture_dir) == {"other.txt": b"of the other bucket"}
    # nothing is deleted, and a warning says why it does not go on
    [abandoned] = kept(storage, "abandoned")
    assert abandoned.stem == partial.stem and s3.files_of(abandoned) == saved
    [warning] = [event["message"] for event in events if event["event"] == "warning"]
    assert f"{abandoned.name} (its address was {server}/public/" in warning
    assert f"is {server}/other/ now); starting a new one" in warning


def test_fr_job_06_another_site_starts_a_new_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = tmp_path / "storage"

    def run(address: str) -> RunResult:
        path = tmp_path / "site.yaml"
        path.write_text(
            'maruvan: "1.0"\nkind: project\nname: site\ntitle: Site\ndescription: Test.\n'
            f"target:\n  url: {address}\nnetwork:\n  per_host_rps: 1000\n"
            "strategy:\n  id: web.site.http\n  options:\n"
            "    scope: prefix\n    use_sitemaps: false\n",
            encoding="utf-8",
        )
        return run_project(RunRequest(path=path, storage_root=storage, http_backoff=0))

    follow = Crawl._follow

    def stopping(self: Crawl, frontier: Any, item: Any, *args: Any) -> None:
        if "/site/page" in item.url:
            raise Stop
        follow(self, frontier, item, *args)

    with serve() as server:
        with monkeypatch.context() as patch:
            patch.setattr(Crawl, "_follow", stopping)
            with pytest.raises(Stop):
                run(f"{server}/site/")
        assert len(kept(storage, "partial")) == 1
        result = run(f"{server}/cont/")
    assert result.exit_code == 0 and result.capture_dir, result.message
    index = (result.capture_dir / "data/web/indexes/index.cdxj").read_text(encoding="utf-8")
    assert "/cont/" in index and "/site/" not in index
    assert len(kept(storage, "abandoned")) == 1


def test_fr_job_06_another_folder_starts_a_new_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The place of a file or a folder counts, not what the project file calls it."""
    storage = tmp_path / "storage"
    for name, letters in (("one", mail.messages()), ("two", mail.messages()[:1])):
        (tmp_path / name).mkdir()
        mail.write_mbox(tmp_path / name / "box.mbox", letters)
    original = mail_storage.MailImport._finish
    calls = {"n": 0}

    def failing_finish(self: Any, *args: Any, **kwargs: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            raise Stop
        original(self, *args, **kwargs)

    def interrupt(project: Path) -> None:
        calls["n"] = 0
        with monkeypatch.context() as patch:
            patch.setattr(mail_storage.MailImport, "_finish", failing_finish)
            with pytest.raises(Stop):
                mail.run(project, storage)

    # another way to write the same place goes on
    interrupt(mail.write_project(tmp_path / "one", "box.mbox"))
    [partial] = kept(storage, "partial")
    assert str(tmp_path) not in json.dumps(state_of(partial))
    result = mail.run(mail.write_project(tmp_path, "./one/box.mbox"), storage)
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert result.capture_dir.name == partial.stem and len(mail.mail_files(result.capture_dir)) == 4

    # the same words beside another project file are another place
    interrupt(mail.write_project(tmp_path / "one", "box.mbox"))
    events: list[dict[str, Any]] = []
    result = run_project(
        RunRequest(
            path=mail.write_project(tmp_path / "two", "box.mbox"),
            storage_root=storage,
            events=Emitter(events.append),
        )
    )
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert len(mail.mail_files(result.capture_dir)) == 1
    assert len(kept(storage, "abandoned")) == 1
    assert any(
        "its address leads to another place now" in str(one.get("message")) for one in events
    )


# --- the rule ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("begun", "now"),
    [
        ("https://example.org", "https://Example.ORG:443/"),
        ("https://example.org/a/#top", "https://example.org/a/"),
        ("https://пример.рф/новости/?год=2024", "https://xn--e1afmkfd.xn--p1ai/%D0%BD%D0%BE%D0%B2"
         "%D0%BE%D1%81%D1%82%D0%B8/?%D0%B3%D0%BE%D0%B4=2024"),
    ],
)  # fmt: skip
def test_fr_job_06_another_spelling_of_the_address_goes_on(
    runs: Runs, begun: str, now: str
) -> None:
    partial = runs.interrupt(Notes, begun)
    result = runs(Notes, now)
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert result.capture_dir.name == partial.stem
    assert texts(result.capture_dir) == {"first.txt": begun, "second.txt": now}


@pytest.mark.parametrize(
    ("begun", "now"),
    [
        ("https://example.org/data", "https://example.org/data/"),  # a prefix of keys in S3
        ("https://example.org/", "https://www.example.org/"),
        ("https://example.org/", "http://example.org/"),
        ("https://example.org/", "https://example.org:8443/"),
        ("https://example.org/?id=1", "https://example.org/?id=2"),
        ("https://example.org/?q=%CF%F0", "https://example.org/?q=%E0%E1"),  # not UTF-8
        ("https://example.org/#/news", "https://example.org/#/about"),
        ("ftp://example.org/a", "ftp://example.org/A"),
    ],
)
def test_fr_job_06_another_address_starts_a_new_capture(runs: Runs, begun: str, now: str) -> None:
    runs.interrupt(Notes, begun)
    result = runs(Notes, now)
    assert result.exit_code == 0, result.message
    assert texts(result.capture_dir) == {"first.txt": now, "second.txt": now}
    [abandoned] = kept(runs.folder / "storage", "abandoned")
    assert texts(abandoned) == {"first.txt": begun}
    assert any(f"its address was {begun} and is {now} now" in text for text in runs.said)


@pytest.mark.parametrize(
    "address", ["https://t.me/+{}", "https://t.me/joinchat/{}", "https://example.org/a?token={}"]
)
def test_fr_rec_02_a_secret_that_changed_is_noticed_and_not_kept(runs: Runs, address: str) -> None:
    first, second = address.format("FirstSecret01"), address.format("SecondSecret2")
    partial = runs.interrupt(Notes, first)
    assert "FirstSecret01" not in (partial / "maruvan-resume.json").read_text(encoding="utf-8")
    result = runs(Notes, second)
    assert result.exit_code == 0, result.message
    assert texts(result.capture_dir) == {"first.txt": second, "second.txt": second}
    assert len(kept(runs.folder / "storage", "abandoned")) == 1
    assert any("its address has another key or token now" in text for text in runs.said)
    assert not any("Secret" in text for text in runs.said)


def test_fr_job_06_another_password_goes_on(runs: Runs, monkeypatch: pytest.MonkeyPatch) -> None:
    """It opens the same source, and a short one could be guessed from its digest."""
    address = "https://reader:${NOTES_PASSWORD}@example.org/"
    monkeypatch.setenv("NOTES_PASSWORD", "first")
    partial = runs.interrupt(Notes, address)
    begun = state_of(partial)["target"]
    monkeypatch.setenv("NOTES_PASSWORD", "second")
    assert runs.interrupt(Notes, address) == partial
    assert state_of(partial)["target"] == begun
    runs.interrupt(Notes, address.replace("reader", "editor"))  # who may see something else
    assert len(kept(runs.folder / "storage", "abandoned")) == 1


def test_fr_job_06_a_capture_of_an_earlier_version_goes_on(runs: Runs) -> None:
    """Its state does not say which address it was begun with. From then on it does."""
    partial = runs.interrupt(Notes, "https://example.org/a")
    state = state_of(partial)
    del state["target"]
    (partial / "maruvan-resume.json").write_text(json.dumps(state), encoding="utf-8")
    assert runs.interrupt(Notes, "https://example.org/a") == partial
    assert state_of(partial)["target"]["address"] == "https://example.org/a"
    assert any("an earlier version" in text for text in runs.said)

    assert runs(Notes, "https://example.org/b").exit_code == 0
    assert len(kept(runs.folder / "storage", "abandoned")) == 1


@pytest.mark.parametrize("cls", [Notes, Closed])
def test_ac_04_a_capture_that_only_was_not_closed_keeps_its_address(
    runs: Runs, monkeypatch: pytest.MonkeyPatch, cls: type[Notes]
) -> None:
    def killed(self: PackageWriter, **kwargs: Any) -> Path:
        raise Stop

    with monkeypatch.context() as patch:
        patch.setattr(PackageWriter, "finalize", killed)
        with pytest.raises(Stop):
            runs(cls, "https://example.org/a")
    result = runs(cls, "https://example.org/b")
    assert result.exit_code == 0, result.message
    assert set(texts(result.capture_dir).values()) == {"https://example.org/b"}
    assert len(kept(runs.folder / "storage", "abandoned")) == 1


# --- a strategy that checks the source itself --------------------------------------------------


def test_fr_job_06_a_strategy_may_check_the_source_itself(runs: Runs) -> None:
    """Such as a chat that has another name: its number is the same."""
    partial = runs.interrupt(Knows, "https://example.org/old")
    result = runs(Knows, "https://example.org/new")
    assert result.exit_code == 0 and result.capture_dir and result.manifest, result.message
    assert result.capture_dir.name == partial.stem
    assert result.manifest["project"]["canonical_url"] == "https://example.org/new"
    assert texts(result.capture_dir) == {
        "first.txt": "https://example.org/old",
        "second.txt": "https://example.org/new",
    }
    said = "the address changed since the capture was interrupted: https://example.org/old -> "
    assert f"{said}https://example.org/new" in runs.said


def test_fr_job_06_a_strategy_that_checks_the_source_is_asked_before_the_package_is_closed(
    runs: Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the run before ended with says nothing about the new address."""

    def killed(self: PackageWriter, **kwargs: Any) -> Path:
        raise Stop

    with monkeypatch.context() as patch:
        patch.setattr(PackageWriter, "finalize", killed)
        with pytest.raises(Stop):
            runs(Knows, "https://example.org/old")
    result = runs(Knows, "https://example.org/new")
    assert result.exit_code == 0, result.message
    assert texts(result.capture_dir) == {
        "first.txt": "https://example.org/old",
        "second.txt": "https://example.org/new",
    }
