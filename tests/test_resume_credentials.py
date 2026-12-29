"""An interrupted capture goes on only with the credentials it was begun with (FR-JOB-06): two
accounts do not see the same. Nobody but the user knows whether a new label is the same account,
so the run stops and leaves the capture as it is."""

from __future__ import annotations

import gzip
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

from maruvan_core.credentials import CREDENTIALS_ENV, CredentialStore
from maruvan_core.errors import AccessDenied, Blocked
from maruvan_core.exitcodes import ExitCode
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import Capability, ResourceCandidate, RunOutput
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_strategies.web_site_http import Crawl
from test_resume_address import Notes, Runs, Stop, kept, state_of, texts

HERE = "https://example.org/"
ALICE, BOB = "credentials: [cookies:alice]\n", "credentials: [cookies:bob]\n"
HEADER = "network:\n  headers: {X-Session: '${SESSION}'}\n  mask_headers: [X-Session]\n"


class Members(Notes):
    """A source whose content is the login that opens it."""

    id: ClassVar[str] = "test.members"
    permissions: ClassVar[frozenset[str]] = frozenset({"network", "credentials:cookies"})
    ended: ClassVar[bool] = False
    """The login ends after the first file."""

    async def run(self, ctx: Any, candidate: ResourceCandidate, options: Any) -> RunOutput:
        login = " ".join(ctx.credentials.refs) or "guest"
        first = ctx.require_package().path("files/first.txt")
        if not first.exists():
            first.write_text(login, encoding="utf-8")
        if type(self).ended:
            error = AccessDenied("the login has ended")
            error.nothing_saved = False
            raise error
        if Notes.blocked:
            raise Blocked("HTTP 429: the source limits requests; try again later")
        ctx.require_package().path("files/second.txt").write_text(login, encoding="utf-8")
        return RunOutput()


class ClosedMembers(Members):
    """It cannot be resumed: only a package that has everything is closed by the next run."""

    id: ClassVar[str] = "test.closed_members"
    capabilities: ClassVar[frozenset[Capability]] = frozenset()


class KnowsMembers(Members):
    """It compares the source by itself, not the account."""

    id: ClassVar[str] = "test.knows_members"
    checks_source: ClassVar[bool] = True


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CredentialStore:
    monkeypatch.setenv(CREDENTIALS_ENV, str(tmp_path / "credentials"))
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    monkeypatch.setenv("SESSION", "secret-of-a-header")
    store = CredentialStore()
    for name in ("alice", "bob"):
        log_in(store, tmp_path, name)
    log_in(store, tmp_path, "files", host="files.example.net")
    return store


def log_in(store: CredentialStore, folder: Path, name: str, host: str = "") -> None:
    hosts = [host] if host else ["example.org", "127.0.0.1"]
    file = folder / "cookies.txt"
    lines = [f"{one}\tFALSE\t/\tFALSE\t0\tsid\tsecret-of-{name}\n" for one in hosts]
    file.write_text("# Netscape HTTP Cookie File\n" + "".join(lines), encoding="utf-8")
    store.add_cookies(name, file, hosts, replace=True)


@pytest.fixture
def runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: CredentialStore) -> Runs:
    return Runs(tmp_path, monkeypatch)


def tree(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    ("begun", "now", "said", "way_back"),
    [
        (ALICE, BOB, "with cookies:alice, and the project has cookies:bob", "put cookies:alice"),
        (ALICE, "", "with cookies:alice, and the project has no credentials", "put cookies:alice"),
        ("", BOB, "with no credentials, and the project has cookies:bob", "take cookies:bob out"),
        (ALICE, "credentials: [cookies:alice, cookies:files]\n",
         "has cookies:alice, cookies:files now", "put cookies:alice back"),
        ("", HEADER, "has header:x-session now", "take header:x-session out"),
    ],
)  # fmt: skip
def test_fr_job_06_other_credentials_stop_the_run(
    runs: Runs, begun: str, now: str, said: str, way_back: str
) -> None:
    storage = runs.folder / "storage"
    partial = runs.interrupt(Members, HERE, begun)
    before = tree(partial)
    result = runs(Members, HERE, more=now)
    assert result.exit_code == ExitCode.CONFLICT and result.error_class == "conflict"
    assert result.message and partial.stem.partition("-")[2] in result.message
    assert said in result.message and way_back in result.message and "--fresh" in result.message
    # nothing is lost, and it stops again as long as nobody decides
    assert runs(Members, HERE, more=now).exit_code == ExitCode.CONFLICT
    assert kept(storage, "partial") == [partial] and tree(partial) == before
    assert not kept(storage, "abandoned")

    result = runs(Members, HERE, more=begun)
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert result.capture_dir.name == partial.stem
    assert len(set(texts(result.capture_dir).values())) == 1


def test_fr_job_06_fresh_starts_a_new_capture_with_the_other_login(runs: Runs) -> None:
    partial = runs.interrupt(Members, HERE, ALICE)
    result = runs(Members, HERE, more=BOB, fresh=True)
    assert result.exit_code == 0, result.message
    assert set(texts(result.capture_dir).values()) == {"cookies:bob"}
    [abandoned] = kept(runs.folder / "storage", "abandoned")
    assert abandoned.stem == partial.stem and texts(abandoned) == {"first.txt": "cookies:alice"}


def test_fr_job_06_a_new_login_with_the_same_label_goes_on(
    runs: Runs, store: CredentialStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A login that ended in the middle (exit code 4) must not lose the capture."""
    with monkeypatch.context() as patch:
        patch.setattr(Members, "ended", True)
        assert runs(Members, HERE, more=ALICE).exit_code == ExitCode.NEEDS_ACCESS
    [partial] = kept(runs.folder / "storage", "partial")
    assert state_of(partial)["access"] == "cookies:alice"
    assert "secret-of" not in (partial / "maruvan-resume.json").read_text(encoding="utf-8")
    assert store.remove_cookies("alice")
    assert runs(Members, HERE, more=ALICE).exit_code == ExitCode.NEEDS_ACCESS  # not logged in
    log_in(store, runs.folder, "alice")
    result = runs(Members, HERE, more=ALICE)
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert result.capture_dir.name == partial.stem


def test_fr_job_06_the_order_of_the_credentials_does_not_matter(runs: Runs) -> None:
    partial = runs.interrupt(Members, HERE, "credentials: [cookies:alice, cookies:files]\n")
    result = runs(Members, HERE, more="credentials: [cookies:files, cookies:alice]\n")
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert result.capture_dir.name == partial.stem


def test_fr_job_06_another_address_sets_it_aside_whatever_the_login(runs: Runs) -> None:
    """There is nothing to decide: the capture could not go on with its login either."""
    runs.interrupt(Members, HERE, ALICE)
    result = runs(Members, f"{HERE}other", more=BOB)
    assert result.exit_code == 0, result.message
    assert set(texts(result.capture_dir).values()) == {"cookies:bob"}
    assert len(kept(runs.folder / "storage", "abandoned")) == 1


def test_fr_job_06_a_strategy_that_checks_the_source_does_not_check_the_account(
    runs: Runs,
) -> None:
    partial = runs.interrupt(KnowsMembers, HERE, ALICE)
    assert runs(KnowsMembers, f"{HERE}new", more=BOB).exit_code == ExitCode.CONFLICT
    result = runs(KnowsMembers, f"{HERE}new", more=ALICE)
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert result.capture_dir.name == partial.stem


@pytest.mark.parametrize("known", ["target", None])
def test_fr_job_06_a_capture_of_an_earlier_version_goes_on(runs: Runs, known: str | None) -> None:
    """Its state does not say with which credentials it was begun. From then on it does."""
    partial = runs.interrupt(Members, HERE, ALICE)
    state = state_of(partial)
    for name in {"target", "access"} - {known}:
        del state[name]
    (partial / "maruvan-resume.json").write_text(json.dumps(state), encoding="utf-8")
    assert runs.interrupt(Members, HERE, BOB) == partial
    assert any("did not note its credentials; it goes on with cookies:bob" in s for s in runs.said)
    assert state_of(partial)["access"] == "cookies:bob" and "target" in state_of(partial)
    assert runs(Members, HERE, more=ALICE).exit_code == ExitCode.CONFLICT


@pytest.mark.parametrize("cls", [Members, ClosedMembers, KnowsMembers])
def test_ac_04_a_capture_that_only_was_not_closed_keeps_its_credentials(
    runs: Runs, monkeypatch: pytest.MonkeyPatch, cls: type[Members]
) -> None:
    """The package gets the project file of the run that closes it, with the other login."""

    def killed(self: PackageWriter, **kwargs: Any) -> Path:
        raise Stop

    with monkeypatch.context() as patch:
        patch.setattr(PackageWriter, "finalize", killed)
        with pytest.raises(Stop):
            runs(cls, HERE, more=ALICE)
    assert runs(cls, HERE, more=BOB).exit_code == ExitCode.CONFLICT
    result = runs(cls, HERE, more=ALICE)
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert "cookies:alice" in (result.capture_dir / "project.yaml").read_text(encoding="utf-8")
    assert set(texts(result.capture_dir).values()) == {"cookies:alice"}


# --- a crawl ----------------------------------------------------------------------------------


@pytest.fixture
def forum() -> Iterator[tuple[str, list[str]]]:
    """A site whose pages say who reads them, and the paths that it was asked for."""
    asked: list[str] = []

    class Forum(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            asked.append(self.path)
            cookie = self.headers.get("Cookie", "")
            who = next((name for name in ("alice", "bob") if name in cookie), "guest")
            links = "".join(f"<a href='/topic/{n}'>{n}</a>" for n in range(1, 5))
            body = f"<title>{self.path}</title><p>seen by {who}</p>{links}".encode()
            self.send_response(404 if self.path == "/robots.txt" else 200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Forum)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/", asked
    server.shutdown()
    server.server_close()


def crawl(folder: Path, url: str, credentials: str, options: str = "", **more: Any) -> RunResult:
    path = folder / "forum.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: forum\ntitle: Forum\ndescription: Test.\n'
        f"target:\n  url: {url}\n{credentials}network:\n  per_host_rps: 1000\n"
        "strategy:\n  id: web.site.http\n  options:\n"
        f"    use_sitemaps: false\n    concurrency: 1\n{options}",
        encoding="utf-8",
    )
    more = {"storage_root": folder / "storage", **more}
    return run_project(RunRequest(path=path, http_backoff=0, **more))


def readers(capture: Path | None) -> set[str]:
    assert capture is not None
    saved = b"".join(gzip.decompress(p.read_bytes()) for p in capture.rglob("*.warc.gz"))
    return {who for who in ("alice", "bob", "guest") if f"seen by {who}".encode() in saved}


@pytest.mark.parametrize("now", [BOB, ""])
def test_fr_job_06_a_crawl_does_not_mix_two_logins(
    store: CredentialStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    forum: tuple[str, list[str]],
    now: str,
) -> None:
    url, asked = forum
    follow = Crawl._follow

    def stopping(self: Crawl, frontier: Any, item: Any, *args: Any) -> None:
        if "/topic/2" in item.url:
            raise Stop
        follow(self, frontier, item, *args)

    with monkeypatch.context() as patch:
        patch.setattr(Crawl, "_follow", stopping)
        with pytest.raises(Stop):
            crawl(tmp_path, url, ALICE)
    [partial] = kept(tmp_path / "storage", "partial")
    asked.clear()
    assert crawl(tmp_path, url, now).exit_code == ExitCode.CONFLICT
    assert not asked, "the site is not asked for anything"
    result = crawl(tmp_path, url, ALICE)
    assert result.exit_code == 0 and result.capture_dir, result.message
    assert result.capture_dir.name == partial.stem and readers(result.capture_dir) == {"alice"}


@pytest.mark.parametrize("stored", [True, False])
@pytest.mark.parametrize(("now", "who"), [(BOB, "bob"), ("", "guest"), (ALICE, "alice")])
def test_fr_job_08_continue_partial_takes_only_what_the_same_login_saw(
    store: CredentialStore,
    tmp_path: Path,
    forum: tuple[str, list[str]],
    now: str,
    who: str,
    stored: bool,
) -> None:
    url, _ = forum
    place: dict[str, Any] = {} if stored else {"output_dir": tmp_path / "captures"}
    first = crawl(tmp_path, url, ALICE, "    max_pages: 2\n", **place)
    assert first.exit_code == ExitCode.PARTIAL and first.manifest, first.message
    earlier = first.manifest["capture_id"] if now == ALICE else None
    options = "    continue_partial: true\n"

    planned = crawl(tmp_path, url, now, options, dry_run=True, **place)
    assert planned.plan is not None, planned.message
    assert (planned.plan.get("continues") or {}).get("capture_id") == earlier
    result = crawl(tmp_path, url, now, options, **place)
    assert result.exit_code == 0 and result.manifest, result.message
    assert result.manifest["parent_capture_id"] == earlier
    assert readers(result.capture_dir) == {who}
