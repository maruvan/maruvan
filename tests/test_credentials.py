"""Credentials of this computer: browser profiles and `maruvan auth` (FR-AUTH-05, ADR-0018).

These tests need no browser: the login itself is replaced. Browser tests are in
test_browser_profile.py.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from maruvan_cli import app as cli
from maruvan_core.credentials import (
    CREDENTIALS_ENV,
    BrowserProfile,
    Credentials,
    CredentialStore,
    parse_ref,
)
from maruvan_core.errors import AccessDenied, ConflictError, UsageError
from maruvan_core.exitcodes import ExitCode
from maruvan_strategies import browser as browsers
from maruvan_strategies.web_page_browser import WebPageBrowserOptions

runner = CliRunner()
posix_only = pytest.mark.skipif(os.name != "posix", reason="Windows has no POSIX modes")


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@posix_only
def test_profile_folder_only_for_the_user_fr_auth_05(tmp_path: Path) -> None:
    store = CredentialStore(tmp_path / "credentials")
    profile, created = store.create_browser_profile("work")
    assert created
    assert profile.ref == "browser_profile:work"
    for path in (store.root, store.profiles_dir, profile.path):
        assert mode(path) == 0o700, path
    profile.save_session_cookies([{"name": "sid", "value": "x", "expires": -1}])
    assert mode(profile.path / "maruvan-session-cookies.json") == 0o600
    assert mode(profile.path / "maruvan-profile.json") == 0o600

    profile.path.chmod(0o755)  # loosened by hand: tightened again before use
    Credentials(("browser_profile:work",), store).browser_profile("browser_profile:work")
    assert mode(profile.path) == 0o700


def test_profile_metadata_has_no_secrets(tmp_path: Path) -> None:
    store = CredentialStore(tmp_path)
    profile, _ = store.create_browser_profile("work")
    profile.save_session_cookies([{"name": "sid", "value": "secret-value", "expires": -1}])
    profile.update_info(browser="chrome", hosts=["example.org"])
    described = profile.describe()
    assert described["credential"] == "browser_profile:work"
    assert described["browser"] == "chrome"
    assert "secret-value" not in json.dumps(described)
    assert [p.name for p in store.browser_profiles()] == ["work"]
    assert store.remove_browser_profile("work")
    assert not store.remove_browser_profile("work")


def test_references_must_be_listed_in_credentials(tmp_path: Path) -> None:
    store = CredentialStore(tmp_path)
    store.create_browser_profile("work")
    with pytest.raises(UsageError, match="not listed in the project's credentials"):
        Credentials((), store).browser_profile("browser_profile:work")
    with pytest.raises(UsageError, match="not a credential of kind browser_profile"):
        Credentials(("telegram:work",), store).browser_profile("telegram:work")
    with pytest.raises(AccessDenied, match="maruvan auth login browser --label other") as info:
        Credentials(("browser_profile:other",), store).browser_profile("browser_profile:other")
    assert info.value.exit_code == ExitCode.NEEDS_ACCESS


@pytest.mark.parametrize("ref", ["browser_profile", "browser_profile:", "x:../up", "X:name"])
def test_bad_references(ref: str) -> None:
    with pytest.raises(UsageError):
        parse_ref(ref)


def test_profile_option_is_a_reference() -> None:
    assert WebPageBrowserOptions(profile="browser_profile:work").profile == "browser_profile:work"
    with pytest.raises(ValueError):
        WebPageBrowserOptions(profile="work")
    with pytest.raises(ValueError):
        WebPageBrowserOptions(profile="browser_profile:../other")


def test_profile_keeps_the_browser_it_was_created_in(tmp_path: Path) -> None:
    profile, _ = CredentialStore(tmp_path).create_browser_profile("work")
    assert browsers.profile_channel(profile, "auto") == "auto"
    profile.update_info(browser="msedge")
    assert browsers.profile_channel(profile, "auto") == "msedge"
    assert browsers.profile_channel(profile, "msedge") == "msedge"
    with pytest.raises(UsageError, match="created in msedge"):
        browsers.profile_channel(profile, "chrome")


@pytest.fixture
def credentials_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "credentials"
    monkeypatch.setenv(CREDENTIALS_ENV, str(root))
    monkeypatch.setenv("DISPLAY", ":0")  # Linux CI: the visible browser is replaced anyway
    return root


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["telegram"], "not available yet"),
        (["vk"], "unknown kind"),
        (["browser", "--label", "my profile"], "not a valid credentials name"),
        (["browser", "--url", "ftp://example.org/"], "http or https"),
        (["browser", "--browser", "firefox"], "--browser accepts only"),
    ],
)
def test_auth_login_usage_errors(credentials_dir: Path, args: list[str], message: str) -> None:
    result = runner.invoke(cli.app, ["auth", "login", *args, "--json"])
    assert result.exit_code == ExitCode.USAGE
    assert message in json.loads(result.stdout)["message"]
    assert not (credentials_dir / "browser_profiles").exists()


def test_auth_login_list_logout(credentials_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[tuple[str, str | None, str, float | None]] = []

    async def fake_login(
        profile: BrowserProfile,
        url: str | None,
        choice: str = "auto",
        *,
        timeout: float | None = None,
        headless: bool = False,
    ) -> browsers.LoginResult:
        opened.append((profile.ref, url, choice, timeout))
        profile.update_info(browser="chrome", hosts=["example.org"], last_login_at="now")
        return browsers.LoginResult(channel="chrome", closed_by_user=True, hosts=["example.org"])

    monkeypatch.setattr(cli.browsers, "login", fake_login)
    monkeypatch.setattr(cli.browsers, "require_playwright", lambda: None)
    result = runner.invoke(
        cli.app,
        ["auth", "login", "browser", "--label", "work", "--url", "https://example.org/", "--json"],
    )
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["credential"] == "browser_profile:work"
    assert document["created"] is True
    assert document["project"] == {
        "credentials": ["browser_profile:work"],
        "strategy_options": {"profile": "browser_profile:work"},
    }
    assert opened == [("browser_profile:work", "https://example.org/", "auto", 1800)]
    path = Path(document["path"])
    assert path == credentials_dir / "browser_profiles" / "work"
    if os.name == "posix":
        assert mode(path) == 0o700
    assert "Maruvan does not see the password" in result.stderr

    listed = runner.invoke(cli.app, ["auth", "list", "--json"])
    assert listed.exit_code == 0
    assert [item["credential"] for item in json.loads(listed.stdout)] == ["browser_profile:work"]

    removed = runner.invoke(cli.app, ["auth", "logout", "browser_profile:work", "--json"])
    assert removed.exit_code == 0
    assert json.loads(removed.stdout) == {"credential": "browser_profile:work", "removed": True}
    assert not path.exists()
    again = runner.invoke(cli.app, ["auth", "logout", "work"])
    assert again.exit_code == ExitCode.UNAVAILABLE


def test_auth_login_failure_removes_new_profile(
    credentials_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_browser(*args: object, **kwargs: object) -> browsers.LoginResult:
        raise browsers.BrowserMissing("no browser to record with")

    monkeypatch.setattr(cli.browsers, "login", no_browser)
    monkeypatch.setattr(cli.browsers, "require_playwright", lambda: None)
    result = runner.invoke(cli.app, ["auth", "login", "browser", "--json"])
    assert result.exit_code == ExitCode.NEEDS_ACCESS
    assert not (credentials_dir / "browser_profiles" / "main").exists()


def test_profile_lock_in_this_process(tmp_path: Path) -> None:
    store = CredentialStore(tmp_path / "credentials")
    profile, _ = store.create_browser_profile("work")
    with profile.lock():
        with pytest.raises(ConflictError, match="open in another browser window"), profile.lock():
            pass
        # logout while a capture or a login uses the profile is refused
        with pytest.raises(ConflictError):
            store.remove_browser_profile("work")
        assert profile.exists()
    with profile.lock():  # released
        pass
    assert store.remove_browser_profile("work")


def test_profile_lock_across_processes(tmp_path: Path) -> None:
    """The lock is the OS's: another Maruvan process sees it, as the second Chrome would not
    report it on Windows."""
    store = CredentialStore(tmp_path / "credentials")
    profile, _ = store.create_browser_profile("work")
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, time\n"
            "from pathlib import Path\n"
            "from maruvan_core.credentials import BrowserProfile\n"
            "with BrowserProfile('work', Path(sys.argv[1])).lock():\n"
            "    print('locked', flush=True)\n"
            "    time.sleep(30)\n",
            str(profile.path),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "locked"
        with pytest.raises(ConflictError), profile.lock():
            pass
    finally:
        holder.kill()
        holder.wait()
    # the OS frees the lock of a killed process; Windows does it a little later, "depending
    # upon available system resources" (LockFileEx), so the release is awaited
    deadline = time.monotonic() + 10
    while True:
        try:
            with profile.lock():
                break
        except ConflictError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.1)


def test_open_profile_takes_the_lock_before_the_browser(tmp_path: Path) -> None:
    """On Windows a second Chrome with the same profile quits and Playwright reports only
    "browser has been closed": the conflict must not depend on that message."""
    pytest.importorskip("playwright")
    import asyncio

    from playwright.async_api import Error

    launches: list[str] = []

    class Chromium:
        async def launch_persistent_context(self, path: str, **options: object) -> None:
            launches.append(path)
            raise Error(
                "BrowserType.launch_persistent_context: Target page, context or "
                "browser has been closed"
            )

    class Playwright:
        chromium = Chromium()

    store = CredentialStore(tmp_path / "credentials")
    profile, _ = store.create_browser_profile("busy")

    async def second_window() -> None:
        async with browsers.open_profile(Playwright(), profile, "auto", headless=True):  # type: ignore[arg-type]
            pass

    busy = pytest.raises(ConflictError, match="open in another browser window")
    with profile.lock(), busy:  # the first window holds the profile
        asyncio.run(second_window())
    assert launches == []  # the browser was not even started
