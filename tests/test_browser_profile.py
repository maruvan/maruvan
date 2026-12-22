"""web.page.browser with a login profile (FR-AUTH-05, ADR-0016, ADR-0018).

The local server opens /auth/private only with the session cookie set by /auth/login.
The tests need Playwright and a browser; without them they are skipped.
"""

from __future__ import annotations

import asyncio
import gzip
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from warcio.archiveiterator import ArchiveIterator

from http_server import REFRESHED_SECRET, SESSION_SECRET, serve
from maruvan_core.credentials import BrowserProfile, CredentialStore
from maruvan_core.errors import ConflictError
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_strategies import browser as browsers
from maruvan_strategies.web_page_browser import PROFILE_RISK

pytest.importorskip("playwright")

REF = "browser_profile:work"


def _browser_available() -> bool:
    from playwright.async_api import async_playwright

    async def probe() -> bool:
        async with async_playwright() as playwright:
            try:
                browser, _ = await browsers.launch(playwright, "auto", headless=True, proxy=None)
            except browsers.BrowserMissing:
                return False
            await browser.close()
            return True

    return asyncio.run(probe())


pytestmark = pytest.mark.skipif(not _browser_available(), reason="no browser for Playwright")


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory) -> CredentialStore:
    return CredentialStore(tmp_path_factory.mktemp("credentials"))


@pytest.fixture(scope="module")
def logged_in(store: CredentialStore, base_url: str) -> BrowserProfile:
    """The login of `maruvan auth login`, in a headless browser that the timeout closes."""
    profile, _ = store.create_browser_profile("work")
    result = asyncio.run(
        browsers.login(profile, f"{base_url}/auth/login", timeout=1, headless=True)
    )
    assert not result.closed_by_user
    assert result.hosts == ["127.0.0.1"]
    return profile


def project(tmp_path: Path, url: str, extra: str) -> Path:
    path = tmp_path / "private.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: private-page\ntitle: Private page\n'
        f"description: Login test.\ntarget:\n  url: {url}\n"
        "network:\n  per_host_rps: 1000\n" + extra,
        encoding="utf-8",
    )
    return path


WITH_PROFILE = (
    f"credentials: [{REF}]\nstrategy:\n  id: web.page.browser\n  options:\n"
    f"    profile: {REF}\n    screenshot: false\n"
)


def run(path: Path, tmp_path: Path, store: CredentialStore, **kwargs: Any) -> RunResult:
    return run_project(
        RunRequest(
            path=path,
            storage_root=tmp_path / "storage",
            credentials_root=store.root,
            http_backoff=0,
            **kwargs,
        )
    )


def records(capture: Path) -> list[dict[str, Any]]:
    found = []
    for warc in sorted((capture / "data/web/archive").glob("*.warc.gz")):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                headers = record.http_headers
                found.append(
                    {
                        "type": record.rec_type,
                        "uri": record.rec_headers.get_header("WARC-Target-URI"),
                        "headers": headers.headers if headers else [],
                        "body": record.content_stream().read(),
                    }
                )
    return found


def all_bytes(capture: Path) -> bytes:
    """Every file of the package, gzip members unpacked."""
    chunks = []
    for path in capture.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            chunks.append(gzip.decompress(data) if path.suffix == ".gz" else data)
    return b"\n".join(chunks)


def test_login_keeps_the_session_cookie_in_a_private_profile(logged_in: BrowserProfile) -> None:
    names = [cookie["name"] for cookie in logged_in.session_cookies()]
    assert names == ["sid"]
    info = logged_in.info()
    assert info["browser"] in browsers.CHANNELS
    assert info["hosts"] == ["127.0.0.1"]
    assert info["last_login_at"]
    if os.name == "posix":
        assert stat.S_IMODE(logged_in.path.stat().st_mode) == 0o700


def test_capture_behind_login_masks_cookies_fr_auth_05(
    tmp_path: Path, base_url: str, store: CredentialStore, logged_in: BrowserProfile
) -> None:
    path = project(tmp_path, f"{base_url}/auth/private", WITH_PROFILE)
    plan = run(path, tmp_path, store, dry_run=True).plan
    assert plan is not None and PROFILE_RISK in plan["warnings"]
    events: list[dict[str, Any]] = []
    result = run(path, tmp_path, store, events=Emitter(events.append))
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    capture = result.capture_dir
    # FR-STR-12: the account risk is said before the browser opens the profile
    assert PROFILE_RISK in [e["message"] for e in events if e["event"] == "warning"]

    found = records(capture)
    pages = {r["uri"]: r for r in found if r["type"] == "response"}
    private = pages[f"{base_url}/auth/private"]
    assert "Секретная страница".encode() in private["body"]
    assert f"{base_url}/auth/style.css" in pages  # a requisite sent with the cookie too
    requests = [r for r in found if r["type"] == "request" and "/auth/" in r["uri"]]
    assert requests
    for record in requests:
        assert ("Cookie", "<masked>") in [(k.title(), v) for k, v in record["headers"]]
    assert ("Set-Cookie", "<masked>") in [(k.title(), v) for k, v in private["headers"]]
    package = all_bytes(capture)
    assert SESSION_SECRET.encode() not in package
    assert REFRESHED_SECRET.encode() not in package

    manifest = result.manifest
    assert manifest is not None
    environment = manifest["environment"]
    assert {"cookie", "set-cookie"} <= set(environment["masked_headers"])
    assert environment["browser_profile"] == REF
    # the session survives the capture for the next one
    assert "sid" in [cookie["name"] for cookie in logged_in.session_cookies()]
    assert logged_in.info().get("last_used_at")


def test_without_profile_the_page_asks_to_log_in(
    tmp_path: Path, base_url: str, store: CredentialStore
) -> None:
    path = project(tmp_path, f"{base_url}/auth/private", "strategy:\n  id: web.page.browser\n")
    result = run(path, tmp_path, store)
    # HTTP 403: the page that asks to log in is not the page asked for (FR-JOB-15)
    assert result.exit_code == ExitCode.BLOCKED
    assert "want a login" in (result.message or "") and "network.proxy" in (result.message or "")


def test_profile_must_be_listed_in_credentials(
    tmp_path: Path, base_url: str, store: CredentialStore, logged_in: BrowserProfile
) -> None:
    options = WITH_PROFILE.split("\n", 1)[1]  # without the credentials line
    result = run(project(tmp_path, f"{base_url}/auth/private", options), tmp_path, store)
    assert result.exit_code == ExitCode.USAGE
    assert result.message is not None
    assert "credentials" in result.message


def test_missing_profile_needs_a_login(
    tmp_path: Path, base_url: str, store: CredentialStore
) -> None:
    extra = WITH_PROFILE.replace(REF, "browser_profile:nobody")
    path = project(tmp_path, f"{base_url}/auth/private", extra)
    result = run(path, tmp_path, store, dry_run=True)
    assert result.exit_code == ExitCode.NEEDS_ACCESS
    assert result.message is not None
    assert "maruvan auth login browser --label nobody" in result.message


def test_wait_closed_returns_when_the_last_window_closes(store: CredentialStore) -> None:
    from playwright.async_api import async_playwright

    async def scenario() -> tuple[bool, bool]:
        profile, _ = store.create_browser_profile("closing")
        async with (
            async_playwright() as playwright,
            browsers.open_profile(playwright, profile, "auto", headless=True) as opened,
        ):
            waiting = asyncio.ensure_future(browsers.wait_closed(opened.context, 30))
            await asyncio.sleep(0.3)
            still_open = not waiting.done()
            for page in opened.context.pages:
                await page.close()
            return still_open, await asyncio.wait_for(waiting, 10)

    assert asyncio.run(scenario()) == (True, True)


def test_profile_open_elsewhere_is_a_conflict(store: CredentialStore) -> None:
    from playwright.async_api import async_playwright

    async def scenario() -> None:
        profile, _ = store.create_browser_profile("busy")
        async with (
            async_playwright() as playwright,
            browsers.open_profile(playwright, profile, "auto", headless=True),
            browsers.open_profile(playwright, profile, "auto", headless=True),
        ):
            pass

    with pytest.raises(ConflictError, match="open in another browser window"):
        asyncio.run(scenario())
